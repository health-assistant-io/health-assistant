"""One-time official catalog baseline reconciliation under a locked transaction."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select, text

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.extensions.catalog.baseline import (
    BaselineExtension,
    BaselineSnapshot,
    baseline_snapshot_digest,
    load_baseline_snapshot,
)
from app.models.audit_model import AuditEvent
from app.models.enums import ExtensionConsentDecision
from app.models.extension_catalog_model import (
    CatalogEntryVersion,
    IntegrationCatalogState,
    catalog_entry_version_id,
)
from app.models.extension_source_model import ExtensionConsent
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.models.user_integration import IntegrationCredential, UserIntegration
from app.models.user_model import UserModel
from app.services.audit.audit_service import AuditWriteError
from app.services.integration import catalog_baseline_service as baseline
from app.services.integration.integration_credentials import (
    CATALOG_BINDING_KEY,
    CATALOG_BINDING_OFFICIAL_T1,
    CATALOG_MANIFEST_DIGEST_KEY,
    SECRET_DECLARATION_DIGEST_KEY,
    CredentialError,
    official_catalog_binding,
    read_credential,
    require_credentials,
    revoke_credential,
    seal_credential,
)


@pytest_asyncio.fixture(autouse=True)
async def _reset_catalog_state():
    async with AsyncSessionLocal() as db:
        await db.execute(text("DELETE FROM integration_catalog_state"))
        await db.execute(text("DELETE FROM catalog_entry_versions"))
        await db.commit()
    yield
    async with AsyncSessionLocal() as db:
        await db.execute(text("DELETE FROM integration_catalog_state"))
        await db.execute(text("DELETE FROM catalog_entry_versions"))
        await db.commit()


async def _make_pre_ledger(
    *,
    provider: str = "withings",
    config: dict | None = None,
    created_at: datetime | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, UserIntegration]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Base T.", slug=f"base-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"base-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Base", "given": ["Legacy"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        kwargs = {}
        if created_at is not None:
            kwargs = {"created_at": created_at, "updated_at": created_at}
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_id,
                provider=provider,
                status="ACTIVE",
                user_config=config or {"withings_client_id": "client-id"},
                **kwargs,
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    return tenant_id, user_id, integration_id, row


async def _credential(db, integration_id: uuid.UUID, kind: str = "oauth2") -> IntegrationCredential:
    return (
        await db.execute(
            select(IntegrationCredential).where(
                IntegrationCredential.user_integration_id == integration_id,
                IntegrationCredential.kind == kind,
            )
        )
    ).scalar_one()


async def _seal_pre_ledger_credential(
    db,
    integration: UserIntegration,
    kind: str,
    payload: dict,
    *,
    scopes: list[str] | None = None,
    access_expires_at: datetime | None = None,
    refresh_expires_at: datetime | None = None,
) -> IntegrationCredential:
    """Insert a pre-ledger credential row without the ``_catalog_*`` stamp."""
    from app.services.integration import integration_credentials as credential_helpers

    sealed_blob, kid = credential_helpers._seal(payload, context=str(integration.id))
    row = IntegrationCredential(
        tenant_id=integration.tenant_id,
        user_integration_id=integration.id,
        kind=kind,
        sealed_blob=sealed_blob,
        kid=kid,
        scopes=list(scopes or []),
        access_expires_at=access_expires_at,
        refresh_expires_at=refresh_expires_at,
    )
    db.add(row)
    await db.flush()
    return row


@pytest.mark.asyncio
async def test_legacy_withings_receives_baseline_grants_credential_stamp_and_marker():
    snapshot = load_baseline_snapshot()
    withings = snapshot.extensions["withings"]
    assert withings.version == "1.0.0"
    tenant_id, user_id, integration_id, integration = await _make_pre_ledger()
    access_exp = datetime.now(UTC) + timedelta(hours=2)
    refresh_exp = datetime.now(UTC) + timedelta(days=60)
    async with AsyncSessionLocal() as db:
        await _seal_pre_ledger_credential(
            db,
            integration,
            "oauth2",
            {"client_secret": "cs", "access_token": "at", "refresh_token": "rt"},
            scopes=["user.metrics"],
            access_expires_at=access_exp,
            refresh_expires_at=refresh_exp,
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        before = await _credential(db, integration_id)
        before_kid, before_blob = before.kid, before.sealed_blob

    async with AsyncSessionLocal() as db:
        result = await baseline.reconcile_official_catalog_baseline(db)
    assert result["status"] == "reconciled"
    assert result["reconciledAt"] and result["snapshotDigest"] == baseline_snapshot_digest()

    async with AsyncSessionLocal() as db:
        state = (
            await db.execute(
                select(IntegrationCatalogState).where(IntegrationCatalogState.key == "default")
            )
        ).scalar_one()
        marker = state.state["baseline"]
        assert marker["schemaVersion"] == 1
        assert marker["releaseVersion"] == settings.VERSION
        assert marker["snapshotDigest"] == baseline_snapshot_digest()
        assert any(
            item["extension_id"] == "withings"
            and item["version"] == "1.0.0"
            and item["manifest_digest"] == withings.manifest_digest
            for item in marker["manifests"]
        )
        marker_time = datetime.fromisoformat(marker["reconciledAt"])
        assert marker_time.tzinfo is not None

        baseline_version = (
            await db.execute(
                select(CatalogEntryVersion).where(
                    CatalogEntryVersion.extension_id == "withings",
                    CatalogEntryVersion.manifest_digest == withings.manifest_digest,
                )
            )
        ).scalar_one()
        assert baseline_version.id == catalog_entry_version_id("withings", withings.manifest_digest)
        assert baseline_version.version == "1.0.0"
        assert baseline_version.contract_version == "extension/v1"
        assert baseline_version.secret_declaration_digest == withings.secret_declaration_digest
        assert baseline_version.envelope == dict(withings.envelope)

        consents = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == user_id,
                        ExtensionConsent.catalog_entry_version_id == baseline_version.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert sorted(row.capability for row in consents) == sorted(withings.capabilities)
        assert all(row.decision is ExtensionConsentDecision.GRANTED for row in consents)
        assert all(row.decided_by is None and row.version_id is None for row in consents)
        assert all(row.tenant_id == tenant_id for row in consents)

        consent_audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.consent_baseline",
                        AuditEvent.resource_id == baseline_version.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert consent_audits and consent_audits[-1].outcome == "ok"

        after = await _credential(db, integration_id)
        assert after.kid == before_kid
        assert after.sealed_blob != before_blob
        assert list(after.scopes) == ["user.metrics"]
        assert after.access_expires_at == access_exp
        assert after.refresh_expires_at == refresh_exp
        assert after.rotated_at is None and after.revoked_at is None

        payload = await read_credential(db, integration, "oauth2")
        assert payload["client_secret"] == "cs"
        assert payload["access_token"] == "at"
        assert payload["refresh_token"] == "rt"
        assert payload[CATALOG_BINDING_KEY] == CATALOG_BINDING_OFFICIAL_T1
        assert payload[CATALOG_MANIFEST_DIGEST_KEY] == withings.manifest_digest
        assert payload[SECRET_DECLARATION_DIGEST_KEY] == withings.secret_declaration_digest

        stamp_audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.credential_baseline_stamp",
                        AuditEvent.resource_id == after.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert stamp_audits and stamp_audits[-1].outcome == "ok"
        assert stamp_audits[-1].new_value["outcome"] == "stamped"

        stamped_blob = after.sealed_blob
        audit_count = len((await db.execute(select(AuditEvent.id))).scalars().all())
        marker_before = marker["reconciledAt"]

        second = await baseline.reconcile_official_catalog_baseline(db)
        assert second["status"] == "already_reconciled"
        assert second["reconciledAt"] == marker_before
        await db.commit()

    async with AsyncSessionLocal() as db:
        assert len((await db.execute(select(IntegrationCatalogState))).scalars().all()) == 1
        assert (await _credential(db, integration_id)).sealed_blob == stamped_blob
        assert len((await db.execute(select(AuditEvent.id))).scalars().all()) == audit_count
        count = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == user_id,
                        ExtensionConsent.catalog_entry_version_id
                        == catalog_entry_version_id("withings", withings.manifest_digest),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(count) == len(withings.capabilities)


@pytest.mark.asyncio
async def test_capability_added_later_is_never_baseline_granted():
    extension = BaselineExtension(
        extension_id="withings",
        manifest_digest="a" * 64,
        version="1.0.0",
        contract_version="extension/v1",
        envelope={
            "id": "withings",
            "apiVersion": "extension/v1",
            "kindVersion": 1,
            "kind": "connector",
            "version": "1.0.0",
            "capabilities": ["sync"],
        },
        capabilities=("sync",),
        secret_declaration_digest="b" * 64,
    )
    snapshot = BaselineSnapshot(
        extensions=MappingProxyType({"withings": extension}),
        order=("withings",),
        raw_digest="c" * 64,
    )
    _tenant_id, user_id, _integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await seal_credential(db, integration, "oauth2", {"access_token": "at"})
        await db.commit()

    async with AsyncSessionLocal() as db:
        result = await baseline.reconcile_official_catalog_baseline(db, snapshot=snapshot)
    assert result["status"] == "reconciled"

    async with AsyncSessionLocal() as db:
        version_id = catalog_entry_version_id("withings", "a" * 64)
        rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == user_id,
                        ExtensionConsent.catalog_entry_version_id == version_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert [row.capability for row in rows] == ["sync"]
        assert "secrets" not in {row.capability for row in rows}


@pytest.mark.asyncio
async def test_explicit_existing_consent_rows_stay_untouched():
    snapshot = load_baseline_snapshot()
    withings = snapshot.extensions["withings"]
    version_id = catalog_entry_version_id("withings", withings.manifest_digest)
    tenant_id, user_id, integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        db.add(
            CatalogEntryVersion(
                id=version_id,
                extension_id="withings",
                version=withings.version,
                manifest_digest=withings.manifest_digest,
                envelope=dict(withings.envelope),
                contract_version=withings.contract_version,
                secret_declaration_digest=withings.secret_declaration_digest,
            )
        )
        await db.flush()
        db.add(
            ExtensionConsent(
                tenant_id=tenant_id,
                user_id=user_id,
                catalog_entry_version_id=version_id,
                capability="sync",
                decision=ExtensionConsentDecision.DENIED,
                scope_json={},
                decided_by=user_id,
            )
        )
        await seal_credential(db, integration, "oauth2", {"access_token": "at"})
        await db.commit()

    async with AsyncSessionLocal() as db:
        result = await baseline.reconcile_official_catalog_baseline(db)
    assert result["status"] == "reconciled"

    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == user_id,
                        ExtensionConsent.catalog_entry_version_id == version_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].decision is ExtensionConsentDecision.DENIED
        assert rows[0].decided_by == user_id
        audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.consent_baseline",
                        AuditEvent.resource_id == version_id,
                        AuditEvent.user_id == user_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert audits == []
        stamped = await _credential(db, integration_id)
        assert stamped is not None


@pytest.mark.asyncio
async def test_revoked_and_corrupt_credentials_are_audited_without_crash():
    _tenant_id, user_id, integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await seal_credential(db, integration, "api_key", {"api_key": "k-1"})
        await seal_credential(db, integration, "oauth2", {"access_token": "at"})
        await db.commit()
    async with AsyncSessionLocal() as db:
        api_key_row = await _credential(db, integration_id, "api_key")
        api_key_row.sealed_blob = "broken-ciphertext"
        await revoke_credential(db, integration, "oauth2")
        await db.commit()
        corrupt_id = api_key_row.id
        revoked = await _credential(db, integration_id, "oauth2")
        revoked_blob = revoked.sealed_blob
        revoked_at = revoked.revoked_at

    async with AsyncSessionLocal() as db:
        result = await baseline.reconcile_official_catalog_baseline(db)
    assert result["status"] == "reconciled"

    async with AsyncSessionLocal() as db:
        corrupt = (
            await db.execute(
                select(IntegrationCredential).where(IntegrationCredential.id == corrupt_id)
            )
        ).scalar_one()
        assert corrupt.sealed_blob == "broken-ciphertext"
        revoked_after = await _credential(db, integration_id, "oauth2")
        assert revoked_after.sealed_blob == revoked_blob
        assert revoked_after.revoked_at == revoked_at

        corrupt_audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.credential_baseline_stamp",
                        AuditEvent.resource_id == corrupt_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        revoked_audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.credential_baseline_stamp",
                        AuditEvent.resource_id == revoked_after.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert corrupt_audits and corrupt_audits[-1].outcome == "error"
        assert corrupt_audits[-1].new_value["outcome"] == "error"
        assert revoked_audits and revoked_audits[-1].outcome == "skipped_revoked"
        assert revoked_audits[-1].new_value["outcome"] == "skipped_revoked"

        grants = (
            (await db.execute(select(ExtensionConsent).where(ExtensionConsent.user_id == user_id)))
            .scalars()
            .all()
        )
        assert grants


@pytest.mark.asyncio
async def test_newer_instances_are_not_legacy_and_second_run_does_not_grant():
    _tenant_id, future_user_id, _future_integration_id, future_integration = await _make_pre_ledger(
        created_at=datetime.now(UTC) + timedelta(days=2)
    )
    async with AsyncSessionLocal() as db:
        await _seal_pre_ledger_credential(db, future_integration, "oauth2", {"access_token": "at"})
        await db.commit()
        future_credential = await _credential(db, _future_integration_id)
        future_blob = future_credential.sealed_blob

    async with AsyncSessionLocal() as db:
        result = await baseline.reconcile_official_catalog_baseline(db)
    assert result["status"] == "reconciled"

    async with AsyncSessionLocal() as db:
        assert (
            await db.execute(
                select(ExtensionConsent).where(ExtensionConsent.user_id == future_user_id)
            )
        ).scalars().all() == []
        assert (await _credential(db, _future_integration_id)).sealed_blob == future_blob
        with pytest.raises(CredentialError):
            await read_credential(db, future_integration, "oauth2")

    _tenant_id2, new_user_id, _new_integration_id, new_integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await seal_credential(db, new_integration, "oauth2", {"access_token": "at"})
        await db.commit()

    async with AsyncSessionLocal() as db:
        second = await baseline.reconcile_official_catalog_baseline(db)
    assert second["status"] == "already_reconciled"
    async with AsyncSessionLocal() as db:
        assert (
            await db.execute(
                select(ExtensionConsent).where(ExtensionConsent.user_id == new_user_id)
            )
        ).scalars().all() == []


@pytest.mark.asyncio
async def test_required_audit_failure_rolls_back_the_locked_transaction():
    snapshot = load_baseline_snapshot()
    withings = snapshot.extensions["withings"]
    _tenant_id, user_id, _integration_id, _integration = await _make_pre_ledger()

    async def _fail(*_args, **_kwargs):
        raise AuditWriteError("forced audit failure")

    with patch("app.services.audit.audit_service.log_audit_action", _fail):
        async with AsyncSessionLocal() as db:
            with pytest.raises(AuditWriteError):
                await baseline.reconcile_official_catalog_baseline(db)

    async with AsyncSessionLocal() as db:
        states = (await db.execute(select(IntegrationCatalogState))).scalars().all()
        assert states == []
        versions = (await db.execute(select(CatalogEntryVersion))).scalars().all()
        assert versions == []
        consents = (
            (await db.execute(select(ExtensionConsent).where(ExtensionConsent.user_id == user_id)))
            .scalars()
            .all()
        )
        assert consents == []
        version_id = catalog_entry_version_id("withings", withings.manifest_digest)
        own_audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.consent_baseline",
                        AuditEvent.resource_id == version_id,
                        AuditEvent.user_id == user_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert own_audits == []


@pytest.mark.asyncio
async def test_credential_restamp_audit_failure_rolls_back_whole_reconciliation():
    _tenant_id, user_id, integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await _seal_pre_ledger_credential(db, integration, "oauth2", {"access_token": "at"})
        await db.commit()
    async with AsyncSessionLocal() as db:
        before = await _credential(db, integration_id)
        before_blob, before_kid = before.sealed_blob, before.kid

    async def _fail(*_args, **_kwargs):
        raise AuditWriteError("forced credential audit failure")

    with patch.object(baseline, "log_audit_action", _fail):
        async with AsyncSessionLocal() as db:
            with pytest.raises(AuditWriteError):
                await baseline.reconcile_official_catalog_baseline(db)

    async with AsyncSessionLocal() as db:
        assert (await db.execute(select(IntegrationCatalogState))).scalars().all() == []
        assert (await db.execute(select(CatalogEntryVersion))).scalars().all() == []
        assert (
            await db.execute(select(ExtensionConsent).where(ExtensionConsent.user_id == user_id))
        ).scalars().all() == []
        assert (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.action == "integration.consent_baseline",
                    AuditEvent.user_id == user_id,
                )
            )
        ).scalars().all() == []
        after = await _credential(db, integration_id)
        assert after.sealed_blob == before_blob
        assert after.kid == before_kid
        with pytest.raises(CredentialError):
            await read_credential(db, integration, "oauth2")


@pytest.mark.asyncio
async def test_concurrent_replicas_serialize_and_second_returns_already_reconciled():
    snapshot = load_baseline_snapshot()
    withings = snapshot.extensions["withings"]
    _tenant_id, user_id, _integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await _seal_pre_ledger_credential(db, integration, "oauth2", {"access_token": "at"})
        await db.commit()

    entered = asyncio.Event()
    original_load = baseline.load_or_create_catalog_state

    async def _observed(db, *args, **kwargs):
        entered.set()
        return await original_load(db, *args, **kwargs)

    async def _second():
        async with AsyncSessionLocal() as db:
            return await baseline.reconcile_official_catalog_baseline(db)

    async with AsyncSessionLocal() as db1:
        first = await baseline.reconcile_official_catalog_baseline(db1, commit=False)
        assert first["status"] == "reconciled"
        task = None
        try:
            with patch.object(baseline, "load_or_create_catalog_state", _observed):
                task = asyncio.create_task(_second())
                await asyncio.wait_for(entered.wait(), timeout=2)
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), timeout=0.25)
                await db1.commit()
                second = await asyncio.wait_for(task, timeout=5)
        finally:
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    assert second["status"] == "already_reconciled"
    assert second["reconciledAt"] == first["reconciledAt"]
    async with AsyncSessionLocal() as db:
        states = (await db.execute(select(IntegrationCatalogState))).scalars().all()
        assert len(states) == 1
        assert "baseline" in states[0].state
        versions = (await db.execute(select(CatalogEntryVersion))).scalars().all()
        assert len(versions) == len(snapshot.extensions)
        consents = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == user_id,
                        ExtensionConsent.catalog_entry_version_id
                        == catalog_entry_version_id("withings", withings.manifest_digest),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert sorted(row.capability for row in consents) == sorted(withings.capabilities)
        audits = (
            (await db.execute(select(AuditEvent).where(AuditEvent.user_id == user_id)))
            .scalars()
            .all()
        )
        baseline_audits = [row for row in audits if row.action == "integration.consent_baseline"]
        stamp_audits = [
            row for row in audits if row.action == "integration.credential_baseline_stamp"
        ]
        assert len(baseline_audits) == 1
        assert len(stamp_audits) == 1
        payload = await read_credential(db, integration, "oauth2")
        assert payload[CATALOG_BINDING_KEY] == CATALOG_BINDING_OFFICIAL_T1


@pytest.mark.asyncio
async def test_credential_binding_backfill_stamps_pre_h2_rows_idempotently():
    _tenant_id, _user_id, integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await _seal_pre_ledger_credential(db, integration, "oauth2", {"access_token": "at"})
        await db.commit()
    async with AsyncSessionLocal() as db:
        before = await _credential(db, integration_id)
        before_blob = before.sealed_blob

    async with AsyncSessionLocal() as db:
        result = await baseline.backfill_official_credential_bindings(db)
    assert result["status"] == "completed"
    assert result["stamped"] >= 1
    current = official_catalog_binding("withings")
    async with AsyncSessionLocal() as db:
        after = await _credential(db, integration_id)
        assert after.sealed_blob != before_blob
        payload = await read_credential(db, integration, "oauth2")
        assert payload["access_token"] == "at"
        for key, value in current.items():
            assert payload[key] == value
        await require_credentials(db, integration)
        after_blob = after.sealed_blob
        own_audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.credential_binding_backfill",
                        AuditEvent.resource_id == after.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(own_audits) == 1

    async with AsyncSessionLocal() as db:
        second = await baseline.backfill_official_credential_bindings(db)
    assert second["stamped"] == 0
    assert second["unchanged"] >= 1
    async with AsyncSessionLocal() as db:
        assert (await _credential(db, integration_id)).sealed_blob == after_blob


@pytest.mark.asyncio
async def test_credential_binding_backfill_skips_revoked_and_unreadable_slots():
    _tenant_id, _user_id, integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await _seal_pre_ledger_credential(db, integration, "signed", {"secret": "s"})
        await _seal_pre_ledger_credential(db, integration, "oauth2", {"access_token": "at"})
        await _seal_pre_ledger_credential(db, integration, "api_key", {"api_key": "k"})
        await db.commit()
    async with AsyncSessionLocal() as db:
        api_key = await _credential(db, integration_id, "api_key")
        api_key.sealed_blob = "broken-ciphertext"
        await revoke_credential(db, integration, "oauth2")
        await db.commit()
        api_blob = api_key.sealed_blob
        oauth_blob = (await _credential(db, integration_id, "oauth2")).sealed_blob

    async with AsyncSessionLocal() as db:
        result = await baseline.backfill_official_credential_bindings(db)
    assert result["stamped"] >= 1
    assert result["skippedRevoked"] >= 1
    assert result["skippedUnreadable"] >= 1
    async with AsyncSessionLocal() as db:
        assert (await _credential(db, integration_id, "api_key")).sealed_blob == api_blob
        oauth_after = await _credential(db, integration_id, "oauth2")
        assert oauth_after.sealed_blob == oauth_blob
        assert oauth_after.revoked_at is not None
        assert (await read_credential(db, integration, "signed"))["secret"] == "s"


@pytest.mark.asyncio
async def test_credential_binding_backfill_preserves_baseline_restamped_rows():
    snapshot = load_baseline_snapshot()
    withings = snapshot.extensions["withings"]
    _tenant_id, _user_id, integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await _seal_pre_ledger_credential(db, integration, "oauth2", {"access_token": "at"})
        await db.commit()
    async with AsyncSessionLocal() as db:
        await baseline.reconcile_official_catalog_baseline(db)
    async with AsyncSessionLocal() as db:
        baseline_row = await _credential(db, integration_id)
        baseline_blob = baseline_row.sealed_blob
        payload = await read_credential(db, integration, "oauth2")
        assert payload[CATALOG_MANIFEST_DIGEST_KEY] == withings.manifest_digest

    async with AsyncSessionLocal() as db:
        result = await baseline.backfill_official_credential_bindings(db)
    assert result["stamped"] == 0
    assert result["unchanged"] >= 1
    async with AsyncSessionLocal() as db:
        baseline_after = await _credential(db, integration_id)
        assert baseline_after.sealed_blob == baseline_blob
        assert (await read_credential(db, integration, "oauth2"))[CATALOG_MANIFEST_DIGEST_KEY] == (
            withings.manifest_digest
        )
        own_audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.credential_binding_backfill",
                        AuditEvent.resource_id == baseline_after.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert own_audits == []


@pytest.mark.asyncio
async def test_boot_wrapper_backfills_under_system_scope():
    from app.core import boot

    _tenant_id, _user_id, _integration_id, integration = await _make_pre_ledger()
    async with AsyncSessionLocal() as db:
        await _seal_pre_ledger_credential(db, integration, "oauth2", {"access_token": "at"})
        await db.commit()
    result = await boot.backfill_official_credential_bindings()
    assert result["status"] == "completed"
    assert result["stamped"] >= 1
    async with AsyncSessionLocal() as db:
        payload = await read_credential(db, integration, "oauth2")
        assert payload["access_token"] == "at"
        assert (
            payload[CATALOG_MANIFEST_DIGEST_KEY]
            == official_catalog_binding("withings")[CATALOG_MANIFEST_DIGEST_KEY]
        )


@pytest.mark.asyncio
async def test_boot_wrapper_reconciles_under_system_scope():
    from app.core import boot

    result = await boot.reconcile_official_catalog_baseline()
    assert result["status"] == "reconciled"
    async with AsyncSessionLocal() as db:
        state = (
            await db.execute(
                select(IntegrationCatalogState).where(IntegrationCatalogState.key == "default")
            )
        ).scalar_one()
        assert "baseline" in state.state
