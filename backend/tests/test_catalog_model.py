"""Official catalog models, constraints and singleton state helpers (ADR-0089 D3/D4)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.database import AsyncSessionLocal
from app.models.enums import ExtensionConsentDecision, ExtensionVersionStatus
from app.models.extension_catalog_model import (
    CatalogEntryVersion,
    IntegrationCatalogState,
    catalog_entry_version_id,
    load_or_create_catalog_state,
)
from app.models.extension_source_model import (
    ExtensionConsent,
    ExtensionSource,
    ExtensionSourceVersion,
)


def _hex(seed: str) -> str:
    return seed * (64 // len(seed))


def test_catalog_entry_version_id_is_deterministic_uuid5():
    first = catalog_entry_version_id("withings", _hex("a"))
    again = catalog_entry_version_id("withings", _hex("a"))
    assert first == again
    assert first.version == 5
    assert first != catalog_entry_version_id("withings", _hex("b"))
    assert first != catalog_entry_version_id("dev-dummy", _hex("a"))


@pytest.mark.asyncio
async def test_catalog_entry_version_round_trip_and_constraints():
    extension_id = f"model-test-{uuid.uuid4().hex[:8]}"
    digest = _hex(uuid.uuid4().hex[:1])
    version_id = catalog_entry_version_id(extension_id, digest)
    async with AsyncSessionLocal() as db:
        row = CatalogEntryVersion(
            id=version_id,
            extension_id=extension_id,
            version="1.0.0",
            manifest_digest=digest,
            envelope={"id": extension_id, "version": "1.0.0", "capabilities": ["sync"]},
            contract_version="extension/v1",
            secret_declaration_digest=_hex("b"),
        )
        db.add(row)
        await db.flush()
        assert row.id == version_id
        assert row.created_at is not None and row.updated_at is not None
        assert row.to_dict()["extension_id"] == extension_id

        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(
                    CatalogEntryVersion(
                        extension_id=extension_id,
                        version="1.0.0",
                        manifest_digest=digest,
                        envelope={},
                        contract_version="extension/v1",
                        secret_declaration_digest=_hex("b"),
                    )
                )
                await db.flush()

        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                await db.execute(
                    text(
                        "INSERT INTO catalog_entry_versions "
                        "(id, extension_id, version, manifest_digest, envelope, "
                        "contract_version, secret_declaration_digest) "
                        "VALUES (:id, :ext, '1.0.0', :digest, '{}'::jsonb, "
                        "'extension/v1', :secret)"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "ext": extension_id + "-bad",
                        "digest": "A" * 64,
                        "secret": _hex("c"),
                    },
                )

        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                await db.execute(
                    text(
                        "INSERT INTO catalog_entry_versions "
                        "(id, extension_id, version, manifest_digest, envelope, "
                        "contract_version, secret_declaration_digest) "
                        "VALUES (:id, '', '1.0.0', :digest, '{}'::jsonb, "
                        "'extension/v1', :secret)"
                    ),
                    {"id": str(uuid.uuid4()), "digest": _hex("d"), "secret": _hex("e")},
                )


@pytest.mark.asyncio
async def test_catalog_state_singleton_default_row_and_jsonb_round_trip():
    async with AsyncSessionLocal() as db:
        first = await load_or_create_catalog_state(db)
        assert first.key == "default"
        assert isinstance(first, IntegrationCatalogState)
        second = await load_or_create_catalog_state(db, for_update=True)
        assert second.key == first.key
        assert second.source == {}
        assert second.state == {}
        assert second.created_at is not None


@pytest.mark.asyncio
async def test_consent_target_exactly_one_and_catalog_unique():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        await db.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:id, 'T', :slug)"),
            {"id": str(tenant_id), "slug": f"cat-{tenant_id.hex[:8]}"},
        )
        await db.execute(
            text(
                "INSERT INTO users (id, email, tenant_id, role, is_active) "
                "VALUES (:id, :email, :tenant, 'USER', true)"
            ),
            {
                "id": str(user_id),
                "email": f"cat-{user_id.hex[:6]}@test.local",
                "tenant": str(tenant_id),
            },
        )
        source = ExtensionSource(
            tenant_id=None,
            kind="git",
            uri=f"https://git.example.com/cat-{uuid.uuid4().hex[:8]}.git",
            ref_spec='{"strategy": "branch", "value": "main"}',
            trust_tier="T3",
            enabled=True,
        )
        db.add(source)
        await db.flush()
        imported = ExtensionSourceVersion(
            source_id=source.id,
            digest=_hex("1"),
            manifest_digest=_hex("2"),
            envelope={"id": "demo", "version": "1.0.0", "capabilities": ["sync"]},
            status=ExtensionVersionStatus.APPROVED,
            contract_version="extension/v1",
        )
        db.add(imported)
        official = CatalogEntryVersion(
            extension_id="demo",
            version="1.0.0",
            manifest_digest=_hex("3"),
            envelope={"id": "demo", "version": "1.0.0", "capabilities": ["sync"]},
            contract_version="extension/v1",
            secret_declaration_digest=_hex("4"),
        )
        db.add(official)
        await db.flush()

        valid = ExtensionConsent(
            tenant_id=tenant_id,
            user_id=user_id,
            catalog_entry_version_id=official.id,
            capability="sync",
            decision=ExtensionConsentDecision.GRANTED,
            scope_json={},
            decided_by=None,
        )
        db.add(valid)
        await db.flush()

        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(
                    ExtensionConsent(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        catalog_entry_version_id=official.id,
                        capability="sync",
                        decision=ExtensionConsentDecision.DENIED,
                        scope_json={},
                    )
                )
                await db.flush()

        both = ExtensionConsent(
            tenant_id=tenant_id,
            user_id=user_id,
            version_id=imported.id,
            catalog_entry_version_id=official.id,
            capability="sync",
            decision=ExtensionConsentDecision.GRANTED,
            scope_json={},
        )
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(both)
                await db.flush()

        neither = ExtensionConsent(
            tenant_id=tenant_id,
            user_id=user_id,
            capability="sync",
            decision=ExtensionConsentDecision.GRANTED,
            scope_json={},
        )
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(neither)
                await db.flush()

        await db.delete(official)
        await db.flush()
        remaining = (
            await db.execute(
                text(
                    "SELECT count(*) FROM extension_consents "
                    "WHERE user_id = :uid AND catalog_entry_version_id = :vid"
                ),
                {"uid": str(user_id), "vid": str(official.id)},
            )
        ).scalar_one()
        assert int(remaining) == 0
