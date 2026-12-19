"""Generalised digest-bound consent over imported and official catalog targets."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select, text

from app.core.database import AsyncSessionLocal
from app.extensions.errors import ExtensionError
from app.models.audit_model import AuditEvent
from app.models.enums import ExtensionConsentDecision, ExtensionVersionStatus
from app.models.extension_catalog_model import (
    CatalogEntryVersion,
    catalog_entry_version_id,
)
from app.models.extension_source_model import (
    ExtensionConsent,
    ExtensionSource,
    ExtensionSourceVersion,
)
from app.services.integration import extension_consent_service as consents


def _hex(seed: str) -> str:
    return seed * (64 // len(seed))


def _manifest(extension_id: str, version: str, capabilities: list[str]) -> dict:
    return {
        "apiVersion": "extension/v1",
        "kindVersion": 1,
        "entry": "extension.py",
        "mcp": {"transport": "stdio"},
        "kind": "connector",
        "supportsIncremental": True,
        "id": extension_id,
        "version": version,
        "author": "Example Corp",
        "license": "MIT",
        "repository": f"https://git.example.com/ext/{extension_id}",
        "capabilities": capabilities,
        "itemSchema": {"type": "object", "properties": {"external-id": {"type": "string"}}},
        "i18n": {
            "defaultLocale": "en",
            "locales": {"en": {"title": "Demo", "summary": "A demo external connector"}},
        },
    }


def _official(extension_id: str, version: str, capabilities: list[str], seed: str):
    digest = _hex(seed)
    return CatalogEntryVersion(
        id=catalog_entry_version_id(extension_id, digest),
        extension_id=extension_id,
        version=version,
        manifest_digest=digest,
        envelope=_manifest(extension_id, version, capabilities),
        contract_version="extension/v1",
        secret_declaration_digest=_hex("9"),
    )


async def _seed_identity(db) -> tuple[uuid.UUID, uuid.UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await db.execute(
        text("INSERT INTO tenants (id, name, slug) VALUES (:id, 'Consent', :slug)"),
        {"id": str(tenant_id), "slug": f"cons-{tenant_id.hex[:8]}"},
    )
    await db.execute(
        text(
            "INSERT INTO users (id, email, tenant_id, role, is_active) "
            "VALUES (:id, :email, :tenant, 'USER', true)"
        ),
        {
            "id": str(user_id),
            "email": f"cons-{user_id.hex[:6]}@test.local",
            "tenant": str(tenant_id),
        },
    )
    return tenant_id, user_id


async def _imported(db, extension_id: str, version: str, capabilities: list[str], seed: str):
    source = ExtensionSource(
        tenant_id=None,
        kind="git",
        uri=f"https://git.example.com/consent-{uuid.uuid4().hex[:8]}.git",
        ref_spec='{"strategy": "branch", "value": "main"}',
        trust_tier="T3",
        enabled=True,
    )
    db.add(source)
    await db.flush()
    digest = _hex(seed)
    row = ExtensionSourceVersion(
        source_id=source.id,
        digest=digest,
        manifest_digest=digest,
        envelope=_manifest(extension_id, version, capabilities),
        status=ExtensionVersionStatus.APPROVED,
        contract_version="extension/v1",
    )
    db.add(row)
    await db.flush()
    return row


@pytest.mark.asyncio
async def test_official_target_record_decide_delta_and_carry_over():
    extension_id = f"consent-official-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        tenant_id, user_id = await _seed_identity(db)
        v1 = _official(extension_id, "1.0.0", ["sync", "secrets"], "a")
        v2 = _official(extension_id, "1.1.0", ["sync", "push"], "b")
        db.add_all([v1, v2])
        await db.flush()

        with pytest.raises(ExtensionError) as excinfo:
            await consents.record_decisions(
                db,
                user_id=user_id,
                tenant_id=tenant_id,
                catalog_entry_version=v1,
                decisions={"sync": "granted"},
                decided_by=user_id,
                echo={
                    "digest": _hex("f"),
                    "capabilities": ["sync", "secrets"],
                    "version": "1.0.0",
                },
            )
        assert excinfo.value.code == "invalid"

        with pytest.raises(ExtensionError):
            await consents.record_decisions(
                db,
                user_id=user_id,
                tenant_id=tenant_id,
                catalog_entry_version=v1,
                decisions={"net": "granted"},
                decided_by=user_id,
            )

        rows = await consents.record_decisions(
            db,
            user_id=user_id,
            tenant_id=tenant_id,
            catalog_entry_version=v1,
            decisions={"sync": "granted", "secrets": "denied"},
            decided_by=user_id,
            echo={
                "digest": v1.manifest_digest,
                "capabilities": ["sync", "secrets"],
                "version": "1.0.0",
            },
        )
        assert all(row.version_id is None for row in rows)
        assert all(row.catalog_entry_version_id == v1.id for row in rows)
        assert await consents.granted_capabilities(
            db, user_id=user_id, catalog_entry_version=v1
        ) == {"sync"}
        assert await consents.granted_capabilities(db, user_id=user_id, version=v1) == {"sync"}

        delta = await consents.consent_delta(
            db, user_id=user_id, tenant_id=tenant_id, incoming=v2, running=v1
        )
        assert delta["incomingDigest"] == v2.manifest_digest
        assert delta["runningDigest"] == v1.manifest_digest
        assert delta["capabilitiesAdded"] == ["push"]
        assert delta["capabilitiesRemoved"] == ["secrets"]
        assert delta["capabilitiesUnchanged"] == ["sync"]
        assert delta["keptGrants"] == ["sync"]
        assert delta["requiresReConsent"] is True

        carried = await consents.carry_over_grants(
            db, user_id=user_id, tenant_id=tenant_id, running=v1, incoming=v2
        )
        assert [row.capability for row in carried] == ["sync"]
        assert carried[0].catalog_entry_version_id == v2.id
        assert carried[0].version_id is None
        assert carried[0].decided_by is None
        assert await consents.granted_capabilities(
            db, user_id=user_id, catalog_entry_version=v2
        ) == {"sync"}
        assert "push" not in await consents.granted_capabilities(
            db, user_id=user_id, catalog_entry_version=v2
        )

        audits = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.consent_recorded",
                        AuditEvent.resource_id == v2.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert audits and audits[-1].new_value["carriedOver"] == ["sync"]


@pytest.mark.asyncio
async def test_baseline_grants_are_audited_and_never_touch_explicit_rows():
    extension_id = f"consent-baseline-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        tenant_id, user_id = await _seed_identity(db)
        official = _official(extension_id, "1.0.0", ["sync", "secrets"], "c")
        db.add(official)
        await db.flush()

        created = await consents.create_baseline_grants(
            db,
            user_id=user_id,
            tenant_id=tenant_id,
            catalog_entry_version=official,
        )
        assert sorted(row.capability for row in created) == ["secrets", "sync"]
        assert all(row.decision is ExtensionConsentDecision.GRANTED for row in created)
        assert all(row.decided_by is None for row in created)
        assert await consents.granted_capabilities(
            db, user_id=user_id, catalog_entry_version=official
        ) == {"sync", "secrets"}

        audit = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.consent_baseline",
                        AuditEvent.resource_id == official.id,
                    )
                )
            )
            .scalars()
            .one()
        )
        assert audit.outcome == "ok"
        assert sorted(audit.new_value["capabilities"]) == ["secrets", "sync"]

        assert (
            await consents.create_baseline_grants(
                db,
                user_id=user_id,
                tenant_id=tenant_id,
                catalog_entry_version=official,
            )
            == []
        )

        second_user = uuid.uuid4()
        await db.execute(
            text(
                "INSERT INTO users (id, email, tenant_id, role, is_active) "
                "VALUES (:id, :email, :tenant, 'USER', true)"
            ),
            {
                "id": str(second_user),
                "email": f"cons-{second_user.hex[:6]}@test.local",
                "tenant": str(tenant_id),
            },
        )
        explicit = ExtensionConsent(
            tenant_id=tenant_id,
            user_id=second_user,
            catalog_entry_version_id=official.id,
            capability="sync",
            decision=ExtensionConsentDecision.DENIED,
            scope_json={},
            decided_by=second_user,
        )
        db.add(explicit)
        await db.flush()
        assert (
            await consents.create_baseline_grants(
                db,
                user_id=second_user,
                tenant_id=tenant_id,
                catalog_entry_version=official,
            )
            == []
        )
        rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == second_user,
                        ExtensionConsent.catalog_entry_version_id == official.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1 and rows[0].decision is ExtensionConsentDecision.DENIED


@pytest.mark.asyncio
async def test_imported_lane_unchanged_and_target_validation():
    extension_id = f"consent-imported-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        tenant_id, user_id = await _seed_identity(db)
        imported = await _imported(db, extension_id, "1.0.0", ["sync", "push"], "d")
        pending_version = await _imported(db, f"{extension_id}-pending", "1.0.0", ["sync"], "2")
        official = _official(extension_id, "1.0.0", ["sync"], "e")
        db.add(official)
        await db.flush()

        rows = await consents.record_decisions(
            db,
            user_id=user_id,
            tenant_id=tenant_id,
            version=imported,
            decisions={"sync": "granted"},
            decided_by=user_id,
        )
        assert rows[0].version_id == imported.id
        assert rows[0].catalog_entry_version_id is None
        assert await consents.granted_capabilities(db, user_id=user_id, version=imported) == {
            "sync"
        }
        delta = await consents.consent_delta(
            db, user_id=user_id, tenant_id=tenant_id, incoming=imported, running=None
        )
        assert delta["disclosureKey"] == "t3PerimeterDisclosure"

        with pytest.raises(ExtensionError):
            await consents.consent_delta(
                db, user_id=user_id, tenant_id=tenant_id, incoming=official, running=imported
            )
        with pytest.raises(ExtensionError):
            await consents.granted_capabilities(db, user_id=user_id)
        with pytest.raises(ExtensionError):
            await consents.granted_capabilities(
                db, user_id=user_id, version=imported, catalog_entry_version=official
            )
        with pytest.raises(ExtensionError):
            await consents.record_decisions(
                db,
                user_id=user_id,
                tenant_id=tenant_id,
                decisions={"sync": "granted"},
                decided_by=None,
            )

        pending = await consents.pending_consents(db, user_id=user_id, tenant_id=tenant_id)
        assert all(row["versionId"] != str(official.id) for row in pending)
        assert all(row["versionId"] != str(imported.id) for row in pending)
        assert any(row["versionId"] == str(pending_version.id) for row in pending)

        await db.delete(official)
        await db.flush()


@pytest.mark.asyncio
async def test_create_baseline_grants_concurrent_race_is_idempotent():
    extension_id = f"consent-race-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        tenant_id, user_id = await _seed_identity(db)
        official = _official(extension_id, "1.0.0", ["sync", "secrets"], "c")
        db.add(official)
        capabilities = sorted(official.envelope["capabilities"])
        await db.commit()
        official_id = official.id

    async def _attempt() -> int:
        async with AsyncSessionLocal() as db:
            version = await db.get(CatalogEntryVersion, official_id)
            assert version is not None
            rows = await consents.create_baseline_grants(
                db,
                user_id=user_id,
                tenant_id=tenant_id,
                catalog_entry_version=version,
            )
            await db.commit()
            return len(rows)

    first, second = await asyncio.wait_for(asyncio.gather(_attempt(), _attempt()), timeout=15)
    assert sorted((first, second)) == [0, len(capabilities)]

    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == user_id,
                        ExtensionConsent.catalog_entry_version_id == official_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert sorted(str(row.capability) for row in rows) == capabilities
        assert all(row.decision is ExtensionConsentDecision.GRANTED for row in rows)
        assert all(row.decided_by is None for row in rows)
        audit_count = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.consent_baseline",
                        AuditEvent.resource_id == official_id,
                        AuditEvent.user_id == user_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(audit_count) == 1
        await db.delete(await db.get(CatalogEntryVersion, official_id))
        await db.commit()
