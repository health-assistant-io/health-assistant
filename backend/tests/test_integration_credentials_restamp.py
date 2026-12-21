"""restamp_credential and official `_catalog_*` credential binding helpers (ADR-0089 D3)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.catalog.baseline import secret_declaration_digest
from app.extensions.catalog.parse_catalog import load_bundled_manifests
from app.extensions.errors import ExtensionError
from app.models.enums import IntegrationCredentialKind
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.models.user_integration import IntegrationCredential, UserIntegration
from app.models.user_model import UserModel
from app.services.integration import integration_credentials as credentials
from app.services.integration.integration_credentials import (
    CATALOG_BINDING_KEY,
    CATALOG_BINDING_OFFICIAL_T1,
    CATALOG_MANIFEST_DIGEST_KEY,
    SECRET_DECLARATION_DIGEST_KEY,
    CredentialError,
    RestampOutcome,
    official_catalog_binding,
    official_catalog_binding_for_integration,
    read_credential,
    read_credential_for_reauthorization,
    require_credentials,
    restamp_credential,
    revoke_credential,
    seal_credential,
)

SECRET = {"access_token": "at-123", "refresh_token": "rt-456"}
EXTRA = {
    CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
    CATALOG_MANIFEST_DIGEST_KEY: "a" * 64,
    SECRET_DECLARATION_DIGEST_KEY: "b" * 64,
}


async def _make_integration(
    *, provider: str = "withings", config: dict | None = None
) -> tuple[uuid.UUID, UserIntegration]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Restamp T.", slug=f"restamp-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"restamp-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Restamp", "given": ["Test"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_id,
                provider=provider,
                status="ACTIVE",
                user_config=config or {},
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    return integration_id, row


async def _load_credential(integration_id: uuid.UUID) -> IntegrationCredential:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(
                select(IntegrationCredential).where(
                    IntegrationCredential.user_integration_id == integration_id
                )
            )
        ).scalar_one()


@pytest.mark.asyncio
async def test_restamp_merges_and_preserves_non_payload_columns():
    integration_id, integration = await _make_integration(provider="test_restamp")
    access_exp = datetime.now(UTC) + timedelta(hours=1)
    refresh_exp = datetime.now(UTC) + timedelta(days=30)
    async with AsyncSessionLocal() as db:
        await seal_credential(
            db,
            integration,
            IntegrationCredentialKind.OAUTH2,
            SECRET,
            scopes=["patient/*.read"],
            access_expires_at=access_exp,
            refresh_expires_at=refresh_exp,
        )
        await db.commit()
    before = await _load_credential(integration_id)
    assert before.rotated_at is None

    async with AsyncSessionLocal() as db:
        outcome = await restamp_credential(db, integration, "oauth2", EXTRA)
        await db.commit()
        assert outcome is RestampOutcome.STAMPED

    after = await _load_credential(integration_id)
    assert after.sealed_blob != before.sealed_blob
    assert after.kid == before.kid
    assert list(after.scopes) == ["patient/*.read"]
    assert after.access_expires_at == access_exp
    assert after.refresh_expires_at == refresh_exp
    assert after.rotated_at == before.rotated_at
    assert after.revoked_at == before.revoked_at

    async with AsyncSessionLocal() as db:
        payload = await read_credential(db, integration, "oauth2")
        assert payload == {**SECRET, **EXTRA}
        unchanged = await restamp_credential(db, integration, "oauth2", EXTRA, skip_if_stamped=True)
        assert unchanged is RestampOutcome.UNCHANGED
        await db.commit()
    assert (await _load_credential(integration_id)).sealed_blob == after.sealed_blob


@pytest.mark.asyncio
async def test_restamp_skips_revoked_and_reports_decrypt_failure_without_mutation():
    integration_id, integration = await _make_integration(provider="test_restamp")
    async with AsyncSessionLocal() as db:
        await seal_credential(db, integration, "oauth2", SECRET)
        await revoke_credential(db, integration, "oauth2")
        await db.commit()
    revoked = await _load_credential(integration_id)

    async with AsyncSessionLocal() as db:
        outcome = await restamp_credential(db, integration, "oauth2", EXTRA)
        await db.commit()
        assert outcome is RestampOutcome.SKIPPED_REVOKED
    after_revoked = await _load_credential(integration_id)
    assert after_revoked.sealed_blob == revoked.sealed_blob
    assert after_revoked.kid == revoked.kid
    assert after_revoked.revoked_at == revoked.revoked_at

    corrupt_id, corrupt_integration = await _make_integration(provider="test_restamp")
    async with AsyncSessionLocal() as db:
        await seal_credential(db, corrupt_integration, "api_key", {"api_key": "k-1"})
        await db.commit()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(IntegrationCredential).where(
                    IntegrationCredential.user_integration_id == corrupt_id
                )
            )
        ).scalar_one()
        row.sealed_blob = "not-json"
        await db.commit()
    async with AsyncSessionLocal() as db:
        outcome = await restamp_credential(db, corrupt_integration, "api_key", EXTRA)
        await db.commit()
        assert outcome is RestampOutcome.ERROR
    assert (await _load_credential(corrupt_id)).sealed_blob == "not-json"

    async with AsyncSessionLocal() as db:
        assert (
            await restamp_credential(db, corrupt_integration, "signed", EXTRA)
            is RestampOutcome.MISSING
        )


def test_official_catalog_binding_matches_bundled_manifest():
    bundles = load_bundled_manifests()
    withings = bundles["withings"]
    extra = official_catalog_binding("withings")
    assert extra == {
        CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
        CATALOG_MANIFEST_DIGEST_KEY: withings.manifest_digest,
        SECRET_DECLARATION_DIGEST_KEY: secret_declaration_digest(withings.envelope),
    }
    bridge = bundles["health-assistant-bridge"]
    assert official_catalog_binding("health_assistant_bridge") == {
        CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
        CATALOG_MANIFEST_DIGEST_KEY: bridge.manifest_digest,
        SECRET_DECLARATION_DIGEST_KEY: secret_declaration_digest(bridge.envelope),
    }
    with pytest.raises(ExtensionError) as excinfo:
        official_catalog_binding("not-a-bundled-provider")
    assert excinfo.value.code == "invalid"


@pytest.mark.asyncio
async def test_reauthorization_read_skips_only_binding_and_fails_closed_otherwise():
    integration_id, integration = await _make_integration(provider="withings")
    async with AsyncSessionLocal() as db:
        with pytest.raises(CredentialError):
            await read_credential_for_reauthorization(db, integration, "oauth2")
        await seal_credential(db, integration, "oauth2", SECRET)
        await db.commit()

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(IntegrationCredential).where(
                    IntegrationCredential.user_integration_id == integration_id
                )
            )
        ).scalar_one()
        row.sealed_blob, row.kid = credentials._seal(SECRET, context=str(integration.id))
        await db.commit()
    async with AsyncSessionLocal() as db:
        with pytest.raises(CredentialError):
            await read_credential(db, integration, "oauth2")
        assert await read_credential_for_reauthorization(db, integration, "oauth2") == SECRET

    async with AsyncSessionLocal() as db:
        await revoke_credential(db, integration, "oauth2")
        await db.commit()
    async with AsyncSessionLocal() as db:
        with pytest.raises(CredentialError):
            await read_credential_for_reauthorization(db, integration, "oauth2")

    corrupt_id, corrupt = await _make_integration(provider="withings")
    async with AsyncSessionLocal() as db:
        await seal_credential(db, corrupt, "oauth2", SECRET)
        await db.commit()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(IntegrationCredential).where(
                    IntegrationCredential.user_integration_id == corrupt_id
                )
            )
        ).scalar_one()
        row.sealed_blob = "not-json"
        await db.commit()
    async with AsyncSessionLocal() as db:
        with pytest.raises(CredentialError):
            await read_credential_for_reauthorization(db, corrupt, "oauth2")


@pytest.mark.asyncio
async def test_official_binding_helper_accepts_integration_instance():
    _id, integration = await _make_integration(provider="withings")
    assert official_catalog_binding_for_integration(integration) == official_catalog_binding(
        "withings"
    )


@pytest.mark.asyncio
async def test_seal_stamps_official_binding_and_non_official_passes_through():
    _id, official = await _make_integration(provider="withings")
    binding = official_catalog_binding("withings")
    async with AsyncSessionLocal() as db:
        await seal_credential(db, official, "oauth2", SECRET)
        await db.commit()
        payload = await read_credential(db, official, "oauth2")
        assert payload == {**SECRET, **binding}
        await require_credentials(db, official)

    _id, dummy = await _make_integration(provider="test_dummy_provider")
    async with AsyncSessionLocal() as db:
        await seal_credential(db, dummy, "oauth2", SECRET)
        await db.commit()
        assert await read_credential(db, dummy, "oauth2") == SECRET


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tamper",
    ["unstamped", "missing_key", "manifest_digest", "secret_digest", "binding_kind"],
)
async def test_unstamped_or_stale_official_slot_is_refused(tamper: str):
    integration_id, integration = await _make_integration(provider="withings")
    binding = official_catalog_binding("withings")
    async with AsyncSessionLocal() as db:
        await seal_credential(db, integration, "oauth2", SECRET)
        await db.commit()

    if tamper == "unstamped":
        payload = dict(SECRET)
    elif tamper == "missing_key":
        payload = {**SECRET, **binding}
        payload.pop(CATALOG_MANIFEST_DIGEST_KEY)
    elif tamper == "manifest_digest":
        payload = {**SECRET, **binding, CATALOG_MANIFEST_DIGEST_KEY: "f" * 64}
    elif tamper == "secret_digest":
        payload = {**SECRET, **binding, SECRET_DECLARATION_DIGEST_KEY: "e" * 64}
    else:
        payload = {**SECRET, **binding, CATALOG_BINDING_KEY: "imported-t3"}

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(IntegrationCredential).where(
                    IntegrationCredential.user_integration_id == integration_id
                )
            )
        ).scalar_one()
        row.sealed_blob, row.kid = credentials._seal(payload, context=str(integration.id))
        await db.commit()
    async with AsyncSessionLocal() as db:
        with pytest.raises(CredentialError):
            await read_credential(db, integration, "oauth2")
        with pytest.raises(CredentialError):
            await require_credentials(db, integration)


@pytest.mark.asyncio
async def test_baseline_restamp_stamps_pre_ledger_unstamped_slot_and_reads():
    from app.extensions.catalog.baseline import load_baseline_snapshot

    integration_id, integration = await _make_integration(provider="withings")
    baseline = load_baseline_snapshot().extensions["withings"]
    snapshot_binding = {
        CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
        CATALOG_MANIFEST_DIGEST_KEY: baseline.manifest_digest,
        SECRET_DECLARATION_DIGEST_KEY: baseline.secret_declaration_digest,
    }
    async with AsyncSessionLocal() as db:
        await seal_credential(db, integration, "oauth2", SECRET)
        await db.commit()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(IntegrationCredential).where(
                    IntegrationCredential.user_integration_id == integration_id
                )
            )
        ).scalar_one()
        row.sealed_blob, row.kid = credentials._seal(SECRET, context=str(integration.id))
        await db.commit()
    async with AsyncSessionLocal() as db:
        with pytest.raises(CredentialError):
            await read_credential(db, integration, "oauth2")
        outcome = await restamp_credential(db, integration, "oauth2", snapshot_binding)
        await db.commit()
        assert outcome is RestampOutcome.STAMPED
        payload = await read_credential(db, integration, "oauth2")
        assert payload == {**SECRET, **snapshot_binding}


@pytest.mark.asyncio
async def test_baseline_binding_is_superseded_by_rotation_current_binding():
    from app.extensions.catalog.baseline import load_baseline_snapshot

    integration_id, integration = await _make_integration(provider="withings")
    baseline = load_baseline_snapshot().extensions["withings"]
    current = official_catalog_binding("withings")
    snapshot_binding = {
        CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
        CATALOG_MANIFEST_DIGEST_KEY: baseline.manifest_digest,
        SECRET_DECLARATION_DIGEST_KEY: baseline.secret_declaration_digest,
    }
    assert current[CATALOG_MANIFEST_DIGEST_KEY] != baseline.manifest_digest
    async with AsyncSessionLocal() as db:
        await seal_credential(db, integration, "oauth2", SECRET)
        await db.commit()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(IntegrationCredential).where(
                    IntegrationCredential.user_integration_id == integration_id
                )
            )
        ).scalar_one()
        row.sealed_blob, row.kid = credentials._seal(SECRET, context=str(integration.id))
        await db.commit()
    async with AsyncSessionLocal() as db:
        assert await restamp_credential(db, integration, "oauth2", snapshot_binding) is (
            RestampOutcome.STAMPED
        )
        await db.commit()
        payload = await read_credential(db, integration, "oauth2")
        assert payload[CATALOG_MANIFEST_DIGEST_KEY] == baseline.manifest_digest

    async with AsyncSessionLocal() as db:
        await seal_credential(db, integration, "oauth2", {"access_token": "rotated"})
        await db.commit()
        rotated = await read_credential(db, integration, "oauth2")
    for key, value in current.items():
        assert rotated[key] == value
    assert rotated[CATALOG_MANIFEST_DIGEST_KEY] != baseline.manifest_digest


@pytest.mark.asyncio
async def test_withings_provider_refresh_preserves_catalog_binding_keys():
    from app.extensions.builtin.withings import oauth
    from app.extensions.builtin.withings.provider import WithingsProvider

    integration_id, integration = await _make_integration(
        provider="withings", config={"withings_client_id": "client-id"}
    )
    binding = official_catalog_binding("withings")
    expired_at = datetime.now(UTC) - timedelta(minutes=10)
    async with AsyncSessionLocal() as db:
        await seal_credential(
            db,
            integration,
            "oauth2",
            {
                "client_secret": "client-secret",
                "access_token": "stale",
                "refresh_token": "refresh-1",
                **binding,
            },
            access_expires_at=expired_at,
        )
        await db.commit()

    refreshed = {
        "userid": 363,
        "access_token": "fresh-token",
        "refresh_token": "refresh-2",
        "scope": "user.metrics,user.activity",
        "expires_in": 10800,
    }
    provider = WithingsProvider()
    provider._http_client = None
    with patch.object(oauth, "refresh_tokens", AsyncMock(return_value=refreshed)):
        token = await provider._live_token(integration)
    assert token == "fresh-token"

    async with AsyncSessionLocal() as db:
        payload = await read_credential(db, integration, "oauth2")
        assert payload["access_token"] == "fresh-token"
        assert payload["refresh_token"] == "refresh-2"
        for key, value in binding.items():
            assert payload[key] == value, f"{key} must survive provider reseal"
    assert (await _load_credential(integration_id)).revoked_at is None
