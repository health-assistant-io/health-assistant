"""The admin-driven catalog surface (plan 80 P2.9).

Pinned behaviours:

* ``GET /admin/seed-sources`` merges a **synthetic available tile** from the
  baked bundle (no DB row); an absent bundle produces no tile;
* ``POST /admin/seed-sources/install-default`` creates the ``default`` source
  and runs the normal sync → approve → apply lane;
* an absent baked bundle is a typed ``PACK_NOT_FOUND`` — never a fabricated
  pack;
* the empty-catalog gate returns 409 ``CATALOG_REQUIRED`` in production and
  warns/continues in dev; demo mode is exempt;
* a second catalog for the same item type in the same scope is refused with
  ``COMPOSITION_CONFLICT`` before the approval status flips (production).
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.core.seed_pack.manifest import content_digest
from app.models.audit_model import AuditEvent
from app.models.enums import SeedSourceKind, SeedSourceScope, SeedVersionStatus
from app.models.seed_source_model import SeedSource, SeedSourceVersion
from app.models.user_model import Role
from app.services.seed import catalog_admin_service
from app.services.seed.applier import SeedApplyError
from app.services.seed.default_source import DEFAULT_SOURCE_URI, load_baked_pack
from tests._auth_helpers import auth_headers, create_tenant, create_user


def _write_baked_bundle(
    base: Path,
    *,
    medications: list[dict] | None = None,
    body_parts: list[dict] | None = None,
    pack_id: str = "fixture-default-catalog",
    pack_version: str = "1.0.0",
    scope: str = "system",
    priority: int = 0,
    role: str | None = "catalog",
) -> dict:
    """Write a minimal, valid baked bundle (medications, optional body parts)."""
    base.mkdir(parents=True, exist_ok=True)
    rows = medications or [
        {"seed_key": "medication:fixture-default-med", "name": "Fixture Default Med"}
    ]
    payload = {"metadata": {"version": "1.0.0"}, "items": rows}
    data = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    items_dir = base / "items"
    items_dir.mkdir(exist_ok=True)
    (items_dir / "medications.json").write_bytes(data)
    item_files = [{"path": "items/medications.json", "sha256": content_digest(data)}]
    if body_parts is not None:
        body = {"metadata": {"version": "1.0.0"}, "items": body_parts}
        body_data = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
        (items_dir / "anatomy_structures.json").write_bytes(body_data)
        item_files.append(
            {"path": "items/anatomy_structures.json", "sha256": content_digest(body_data)}
        )
    manifest = {
        "id": pack_id,
        "schema_version": "1.0",
        "version": pack_version,
        "license": "CC0-1.0",
        "scope": scope,
        "priority": priority,
        "description": "Test fixture catalog",
        "item_files": item_files,
    }
    if role is not None:
        manifest["role"] = role
    (base / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
    )
    return manifest


async def _delete_default_source_rows() -> None:
    async with AsyncSessionLocal() as db:
        rows = (
            (await db.execute(select(SeedSource).where(SeedSource.kind == "default")))
            .scalars()
            .all()
        )
        for row in rows:
            await db.delete(row)
        await db.commit()


async def _cleanup_medication(seed_key: str) -> None:
    from app.models.fhir.medication import MedicationCatalog
    from app.models.seed_source_model import SeedItemProvenance

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(MedicationCatalog).where(MedicationCatalog.seed_key == seed_key)
            )
        ).scalar_one_or_none()
        if row is not None:
            prov = (
                await db.execute(
                    select(SeedItemProvenance).where(
                        SeedItemProvenance.entity_type == "medication",
                        SeedItemProvenance.entity_id == row.id,
                    )
                )
            ).scalar_one_or_none()
            if prov is not None:
                await db.delete(prov)
            await db.delete(row)
            await db.commit()


async def _cleanup_source(source_id: str) -> None:
    async with AsyncSessionLocal() as db:
        row = await db.get(SeedSource, uuid.UUID(source_id))
        if row is None:
            return
        row.current_version_id = None
        await db.flush()
        versions = (
            (
                await db.execute(
                    select(SeedSourceVersion).where(
                        SeedSourceVersion.source_id == uuid.UUID(source_id)
                    )
                )
            )
            .scalars()
            .all()
        )
        for version in versions:
            await db.delete(version)
        await db.flush()
        await db.delete(row)
        await db.commit()


def _json_item(key: str, name: str) -> bytes:
    return json.dumps(
        {
            "metadata": {"version": "1.0.0"},
            "items": [{"seed_key": f"medication:{key}", "name": name}],
        },
        sort_keys=True,
    ).encode("utf-8")


def _zip_pack_with_notice(key: str, notice: bytes) -> bytes:
    """A valid pack zip carrying one manifest-pinned ``NOTICE`` entry."""
    items = _json_item(key, "Notice Med")
    manifest = {
        "id": f"notice-pack-{uuid.uuid4().hex[:8]}",
        "schema_version": "1.0",
        "version": "1.0.0",
        "license": "CC0-1.0",
        "scope": "system",
        "priority": 100,
        "item_files": [{"path": "items/medications.json", "sha256": content_digest(items)}],
        "notices": [{"path": "NOTICE", "sha256": hashlib.sha256(notice).hexdigest()}],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, sort_keys=True))
        archive.writestr("items/medications.json", items)
        archive.writestr("NOTICE", notice)
    return buffer.getvalue()


async def _create_file_source(client, headers, **payload):
    body = {"kind": "file", "priority": 100, **payload}
    return await client.post("/api/v1/admin/seed-sources", headers=headers, json=body)


@pytest.mark.asyncio
async def test_list_merges_synthetic_available_tile(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    await _delete_default_source_rows()
    manifest = _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))

    response = await async_client.get("/api/v1/admin/seed-sources", headers=system_admin_headers)
    assert response.status_code == 200, response.text
    tiles = [s for s in response.json() if s.get("synthetic")]
    assert len(tiles) == 1
    tile = tiles[0]
    assert tile["kind"] == "default"
    assert tile["available"] is True
    assert tile["id"] is None, "the available tile is not a DB row"
    assert tile["pack_id"] == manifest["id"]
    assert tile["pack_version"] == "1.0.0"
    assert len(tile["digest"]) == 64
    assert tile["install_endpoint"].endswith("/install-default")


@pytest.mark.asyncio
async def test_available_tile_is_absent_without_a_baked_bundle_or_snapshot(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    await _delete_default_source_rows()
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "missing"))
    monkeypatch.setenv("HA_SEED_OFFICIAL_SNAPSHOT", str(tmp_path / "missing-snapshot.json"))

    response = await async_client.get("/api/v1/admin/seed-sources", headers=system_admin_headers)
    assert response.status_code == 200
    assert not any(s.get("synthetic") for s in response.json())


@pytest.mark.asyncio
async def test_tenant_admin_never_sees_the_system_available_tile(
    async_client: AsyncClient, tmp_path, monkeypatch
):
    await _delete_default_source_rows()
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)

    response = await async_client.get("/api/v1/admin/seed-sources", headers=headers)
    assert response.status_code == 200
    assert not any(s.get("synthetic") for s in response.json())


@pytest.mark.asyncio
async def test_install_default_creates_source_and_runs_the_lane(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    await _delete_default_source_rows()
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))

    response = await async_client.post(
        "/api/v1/admin/seed-sources/install-default",
        headers=system_admin_headers,
        json={"apply": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "installed"
    assert next(iter(body["statuses"].values())) == "ok"
    source = body["source"]
    assert source["kind"] == "default"
    assert source["scope"] == "system"
    assert source["priority"] == 0
    assert source["current_version_id"] == body["version_id"]

    async with AsyncSessionLocal() as db:
        version = await db.get(SeedSourceVersion, uuid.UUID(body["version_id"]))
        assert version is not None
        assert version.status.value == "approved"
        assert version.digest == body["digest"]

    status_resp = await async_client.get(
        "/api/v1/admin/catalogs/status", headers=system_admin_headers
    )
    assert status_resp.status_code == 200, status_resp.text
    assert status_resp.json()["empty"] is False
    assert status_resp.json()["catalogs"][0]["digest"] == body["digest"]

    pickers = await async_client.get("/api/v1/admin/catalogs/pickers", headers=system_admin_headers)
    assert pickers.status_code == 200, pickers.text
    assert pickers.json()["source"] == "baked"

    # Rerunning is a zero-write "up_to_date" + re-apply path, never a second row.
    again = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert again.status_code == 200, again.text
    assert again.json()["sync"]["status"] in {"up_to_date", "registered"}

    await _cleanup_medication("medication:fixture-default-med")
    await _cleanup_source(source["id"])


@pytest.mark.asyncio
async def test_install_default_preview_registers_pending_without_writing_catalog(
    tmp_path, monkeypatch
):
    """``apply=False`` is the preview: pending version + plan, no catalog row."""
    from app.core import tenant_context
    from app.models.fhir.medication import MedicationCatalog
    from app.services.seed import sources_service

    await _delete_default_source_rows()
    await _cleanup_medication("medication:fixture-default-med")
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    actor = SimpleNamespace(role=Role.SYSTEM_ADMIN, user_id=None, tenant_id=None)

    with tenant_context.system_scope("test:install-preview"):
        async with AsyncSessionLocal() as session:
            result = await sources_service.install_default(session, actor=actor, apply=False)
            await session.commit()

    assert result["status"] == "preview"
    assert result["version"]["status"] == "pending"
    assert result["version"]["digest"]
    assert result["plan"]["summary"]
    assert result["plan"]["stages"]
    async with AsyncSessionLocal() as db:
        version = await db.get(SeedSourceVersion, uuid.UUID(result["version"]["id"]))
        assert version is not None
        assert version.status is SeedVersionStatus.PENDING
        catalog = (
            await db.execute(
                select(MedicationCatalog).where(
                    MedicationCatalog.seed_key == "medication:fixture-default-med"
                )
            )
        ).scalar_one_or_none()
        assert catalog is None, "the preview wrote a catalog row"

    await _cleanup_source(result["source"]["id"])


@pytest.mark.asyncio
async def test_install_default_apply_rejects_a_stale_preview(tmp_path, monkeypatch):
    """A pack that moved between preview and apply is a typed refusal."""
    from app.core import tenant_context
    from app.services.seed import sources_service
    from app.services.seed.sources_service import SeedSourceError

    await _delete_default_source_rows()
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    actor = SimpleNamespace(role=Role.SYSTEM_ADMIN, user_id=None, tenant_id=None)

    with tenant_context.system_scope("test:install-preview"):
        async with AsyncSessionLocal() as session:
            preview = await sources_service.install_default(session, actor=actor, apply=False)
            await session.commit()

    version_id = preview["version"]["id"]
    digest = preview["version"]["digest"]
    with tenant_context.system_scope("test:install-mismatch"):
        async with AsyncSessionLocal() as session:
            with pytest.raises(SeedSourceError) as wrong_version:
                await sources_service.install_default(
                    session,
                    actor=actor,
                    apply=True,
                    version_id=str(uuid.uuid4()),
                    digest=digest,
                )
    assert wrong_version.value.code == "VERSION_MISMATCH"

    with tenant_context.system_scope("test:install-mismatch"):
        async with AsyncSessionLocal() as session:
            with pytest.raises(SeedSourceError) as drift:
                await sources_service.install_default(
                    session,
                    actor=actor,
                    apply=True,
                    version_id=version_id,
                    digest="0" * 64,
                )
    assert drift.value.code == "DIGEST_DRIFT"

    await _cleanup_source(preview["source"]["id"])


@pytest.mark.asyncio
async def test_install_default_apply_after_preview_installs(tmp_path, monkeypatch):
    """The preview's exact version/digest is what the apply installs."""
    from app.core import tenant_context
    from app.models.fhir.medication import MedicationCatalog
    from app.services.seed import sources_service

    await _delete_default_source_rows()
    await _cleanup_medication("medication:fixture-default-med")
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    actor = SimpleNamespace(role=Role.SYSTEM_ADMIN, user_id=None, tenant_id=None)

    with tenant_context.system_scope("test:install-preview"):
        async with AsyncSessionLocal() as session:
            preview = await sources_service.install_default(session, actor=actor, apply=False)
            await session.commit()

    with tenant_context.system_scope("test:install-apply"):
        async with AsyncSessionLocal() as session:
            installed = await sources_service.install_default(
                session,
                actor=actor,
                apply=True,
                version_id=preview["version"]["id"],
                digest=preview["version"]["digest"],
            )
            await session.commit()

    assert installed["status"] == "installed"
    assert next(iter(installed["statuses"].values())) == "ok"
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(MedicationCatalog).where(
                    MedicationCatalog.seed_key == "medication:fixture-default-med"
                )
            )
        ).scalar_one()
        assert row.name == "Fixture Default Med"

    await _cleanup_medication("medication:fixture-default-med")
    await _cleanup_source(preview["source"]["id"])


@pytest.mark.asyncio
async def test_install_default_apply_false_api_is_a_preview_without_catalog(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    from app.models.fhir.medication import MedicationCatalog

    await _delete_default_source_rows()
    await _cleanup_medication("medication:fixture-default-med")
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))

    response = await async_client.post(
        "/api/v1/admin/seed-sources/install-default",
        headers=system_admin_headers,
        json={"apply": False},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "preview"
    assert body["version"]["status"] == "pending"
    assert body["plan"]["summary"]
    async with AsyncSessionLocal() as db:
        catalog = (
            await db.execute(
                select(MedicationCatalog).where(
                    MedicationCatalog.seed_key == "medication:fixture-default-med"
                )
            )
        ).scalar_one_or_none()
        assert catalog is None, "the preview endpoint wrote a catalog row"

    await _cleanup_source(body["source"]["id"])


@pytest.mark.asyncio
async def test_install_default_seeds_the_anatomy_atlas(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    """A fresh default install populates the atlas, not just the catalog.

    The pack carries the body parts; the four figure WebPs are app-owned static
    assets under ``backend/data/anatomy_figures`` (never pack items), so the
    default apply must seed them too. The body-part markers reference the
    figure slugs the atlas renders.
    """
    from app.core.config import settings
    from app.models.anatomy_model import AnatomyFigure, AnatomyStructure

    await _delete_default_source_rows()
    monkeypatch.setattr(settings, "HA_UPLOAD_DIR", str(tmp_path / "uploads"))
    body_parts = [
        {
            "seed_key": "anatomy:atlas-test-organ",
            "slug": "atlas-test-organ",
            "name": "Atlas Test Organ",
            "display": {"map": {"markers": {"man-front": {"nx": 0.5, "ny": 0.4, "nr": 0.05}}}},
        }
    ]
    _write_baked_bundle(tmp_path / "bundle", body_parts=body_parts)
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))

    response = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "installed"
    assert next(iter(body["statuses"].values())) == "ok"
    source_id = body["source"]["id"]

    figure_slugs = {"man-front", "man-back", "woman-front", "woman-back"}
    try:
        async with AsyncSessionLocal() as db:
            figures = (
                (
                    await db.execute(
                        select(AnatomyFigure).where(AnatomyFigure.slug.in_(figure_slugs))
                    )
                )
                .scalars()
                .all()
            )
            assert {f.slug for f in figures} == figure_slugs, (
                "the default install must seed all four app-owned figure assets"
            )
            assert all(f.image_path and f.width and f.height for f in figures)

            part = (
                await db.execute(
                    select(AnatomyStructure).where(AnatomyStructure.slug == "atlas-test-organ")
                )
            ).scalar_one()
            assert part.tenant_id is None
            assert set(part.display["map"]["markers"]) <= figure_slugs, (
                "the seeded body part's atlas markers must reference seeded figures"
            )
    finally:
        await _cleanup_medication("medication:fixture-default-med")
        async with AsyncSessionLocal() as db:
            await db.execute(
                delete(AnatomyStructure).where(AnatomyStructure.slug == "atlas-test-organ")
            )
            await db.commit()
        await _cleanup_source(source_id)


@pytest.mark.asyncio
async def test_install_default_without_a_baked_bundle_is_typed(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    await _delete_default_source_rows()
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "missing"))

    response = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "PACK_NOT_FOUND"


@pytest.mark.asyncio
async def test_default_update_available_offers_the_newer_baked_pack(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    """A newer baked bundle is an *offer*, never an auto-apply (plan 80 §5.10)."""
    await _delete_default_source_rows()
    bundle = tmp_path / "bundle"
    first_manifest = _write_baked_bundle(bundle, pack_version="1.0.0")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(bundle))

    installed = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert installed.status_code == 200, installed.text
    first = installed.json()

    second_manifest = _write_baked_bundle(
        bundle,
        pack_version="1.1.0",
        medications=[
            {"seed_key": "medication:fixture-default-med", "name": "Fixture Default Med"},
            {"seed_key": "medication:fixture-update-med", "name": "Fixture Update Med"},
        ],
    )
    from app.services.seed.default_source import load_baked_pack

    second_digest = load_baked_pack(bundle).digest
    assert second_digest != first["digest"]

    listing = await async_client.get("/api/v1/admin/seed-sources", headers=system_admin_headers)
    assert listing.status_code == 200, listing.text
    defaults = [s for s in listing.json() if s.get("kind") == "default"]
    assert len(defaults) == 1
    default = defaults[0]
    assert default.get("synthetic") is not True
    assert default["update_available"] == {
        "from": first_manifest["version"],
        "to": second_manifest["version"],
        "digest": second_digest,
    }

    # No auto-apply: the pointer and the catalog digest are still the old ones.
    assert default["current_version_id"] == first["version_id"]
    status = await async_client.get("/api/v1/admin/catalogs/status", headers=system_admin_headers)
    assert status.json()["empty"] is False
    assert status.json()["catalogs"][0]["digest"] == first["digest"]

    updated = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["digest"] == second_digest
    after = await async_client.get("/api/v1/admin/seed-sources", headers=system_admin_headers)
    default_after = next(s for s in after.json() if s.get("kind") == "default")
    assert default_after["update_available"] is None

    await _cleanup_medication("medication:fixture-default-med")
    await _cleanup_medication("medication:fixture-update-med")
    await _cleanup_source(first["source"]["id"])


@pytest.mark.asyncio
async def test_catalog_is_empty_is_a_real_database_fact(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    """Fresh → empty; after a real install → not empty (no stub)."""
    from app.services.seed.catalog_admin_service import catalog_is_empty

    await _delete_default_source_rows()
    async with AsyncSessionLocal() as db:
        assert await catalog_is_empty(db) is True

    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    installed = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert installed.status_code == 200, installed.text
    body = installed.json()
    async with AsyncSessionLocal() as db:
        assert await catalog_is_empty(db) is False

    await _cleanup_medication("medication:fixture-default-med")
    await _cleanup_source(body["source"]["id"])


def _request(method: str, path: str) -> SimpleNamespace:
    return SimpleNamespace(method=method, url=SimpleNamespace(path=path))


def _env(monkeypatch, env: str) -> None:
    monkeypatch.setattr(
        catalog_admin_service, "get_settings", lambda: SimpleNamespace(HA_APP_ENV=env)
    )


@pytest.mark.asyncio
async def test_catalog_gate_blocks_production_and_warns_in_dev(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.setattr(catalog_admin_service, "catalog_is_empty", AsyncMock(return_value=True))
    _env(monkeypatch, "production")

    from app.core import instance_state

    monkeypatch.setattr(instance_state, "demo_mode_enabled", AsyncMock(return_value=False))

    with pytest.raises(HTTPException) as excinfo:
        await catalog_admin_service.require_catalog(_request("POST", "/api/v1/patients"))
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["code"] == "CATALOG_REQUIRED"

    # Reads are never gated.
    await catalog_admin_service.require_catalog(_request("GET", "/api/v1/patients"))

    # Dev/test warns and continues.
    _env(monkeypatch, "test")
    await catalog_admin_service.require_catalog(_request("POST", "/api/v1/patients"))


@pytest.mark.asyncio
async def test_catalog_gate_is_wired_on_a_clinical_route(
    async_client: AsyncClient, system_admin_headers, monkeypatch
):
    """The dependency really runs on the catalog-dependent routers."""
    monkeypatch.setattr(catalog_admin_service, "catalog_is_empty", AsyncMock(return_value=True))
    _env(monkeypatch, "production")
    from app.core import instance_state

    monkeypatch.setattr(instance_state, "demo_mode_enabled", AsyncMock(return_value=False))

    response = await async_client.post("/api/v1/patients", headers=system_admin_headers, json={})
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "CATALOG_REQUIRED"


@pytest.mark.asyncio
async def test_catalog_gate_allows_when_a_catalog_is_active(monkeypatch):
    monkeypatch.setattr(catalog_admin_service, "catalog_is_empty", AsyncMock(return_value=False))
    _env(monkeypatch, "production")
    from app.core import instance_state

    monkeypatch.setattr(instance_state, "demo_mode_enabled", AsyncMock(return_value=False))
    await catalog_admin_service.require_catalog(_request("POST", "/api/v1/medications"))


@pytest.mark.asyncio
async def test_demo_mode_is_exempt_from_the_catalog_gate(monkeypatch):
    monkeypatch.setattr(catalog_admin_service, "catalog_is_empty", AsyncMock(return_value=True))
    _env(monkeypatch, "production")
    from app.core import instance_state

    monkeypatch.setattr(instance_state, "demo_mode_enabled", AsyncMock(return_value=True))
    await catalog_admin_service.require_catalog(_request("POST", "/api/v1/patients"))


@pytest.mark.asyncio
async def test_composition_conflict_refuses_a_second_catalog_in_production(
    async_client: AsyncClient, system_admin_headers, monkeypatch
):
    """One active catalog per item type per scope (approve-time, production)."""
    headers = system_admin_headers
    first = await _create_file_source(client=async_client, headers=headers)
    assert first.status_code == 201, first.text
    first_source = first.json()
    upload = await async_client.post(
        f"/api/v1/admin/seed-sources/{first_source['id']}/upload",
        headers=headers,
        files={
            "file": (
                "medications.json",
                _json_item("comp-first", "Comp First"),
                "application/json",
            )
        },
    )
    assert upload.status_code == 200, upload.text
    first_version = upload.json()
    approve = await async_client.post(
        f"/api/v1/admin/seed-sources/versions/{first_version['id']}/approve", headers=headers
    )
    assert approve.status_code == 200, approve.text
    apply = await async_client.post(
        f"/api/v1/admin/seed-sources/versions/{first_version['id']}/apply",
        headers=headers,
        json={"apply": True},
    )
    assert apply.status_code == 200, apply.text
    assert next(iter(apply.json()["statuses"].values())) == "ok"

    second = await _create_file_source(client=async_client, headers=headers)
    second_source = second.json()
    upload2 = await async_client.post(
        f"/api/v1/admin/seed-sources/{second_source['id']}/upload",
        headers=headers,
        files={
            "file": (
                "medications.json",
                _json_item("comp-second", "Comp Second"),
                "application/json",
            )
        },
    )
    second_version = upload2.json()

    _env(monkeypatch, "production")
    refused = await async_client.post(
        f"/api/v1/admin/seed-sources/versions/{second_version['id']}/approve", headers=headers
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "COMPOSITION_CONFLICT"
    async with AsyncSessionLocal() as db:
        second_row = await db.get(SeedSourceVersion, uuid.UUID(second_version["id"]))
        assert second_row is not None
        assert second_row.status.value == "pending", "the refusal must not flip the status"

    _env(monkeypatch, "test")
    await _cleanup_medication("medication:comp-first")
    await _cleanup_source(first_source["id"])
    await _cleanup_source(second_source["id"])


def test_typed_error_vocabulary_is_pinned():
    assert {
        "CATALOG_REQUIRED",
        "COMPOSITION_CONFLICT",
    } <= catalog_admin_service.APP_TYPED_ERROR_CODES


@pytest.mark.asyncio
async def test_anonymous_clinical_write_gets_auth_status_not_catalog(
    async_client: AsyncClient, monkeypatch
):
    monkeypatch.setattr(catalog_admin_service, "catalog_is_empty", AsyncMock(return_value=True))
    _env(monkeypatch, "production")
    from app.core import instance_state

    monkeypatch.setattr(instance_state, "demo_mode_enabled", AsyncMock(return_value=False))

    response = await async_client.post("/api/v1/patients", json={})
    assert response.status_code in {401, 403}, response.text
    assert response.json().get("detail") != "CATALOG_REQUIRED"


def test_catalog_dependent_write_matcher():
    check = catalog_admin_service.is_catalog_dependent_write
    assert check("POST", "/api/v1/patients")
    assert check("PATCH", "/api/v1/patients/abc")
    assert check("POST", "/api/v1/observations")
    assert check("POST", "/api/v1/medications")
    assert check("POST", "/api/v1/ai-assistance/sessions/s/tasks/t/resolve")
    assert check("POST", "/api/v1/chat/sessions/s/tasks/t/resolve")
    assert check("POST", "/api/v1/integrations/instance/i/proposals/p/resolve")
    # reads and setup administration are never gated
    assert not check("GET", "/api/v1/patients")
    assert not check("POST", "/api/v1/patients/abc/access")
    assert not check("POST", "/api/v1/patients/abc/layouts")
    assert not check("POST", "/api/v1/admin/seed-sources/install-default")
    assert not check("POST", "/api/v1/auth/login")


# -- tenant secret-slot gate (P0) --------------------------------------------


@pytest.mark.asyncio
async def test_tenant_admin_cannot_bind_a_deployment_secret_slot(
    async_client: AsyncClient,
):
    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)
    slot = f"l2-tenant-slot-{uuid.uuid4().hex[:8]}"
    payload = {
        "kind": "registry",
        "priority": 200,
        "uri": "https://reg.example.com/l2-secret.zip",
        "auth_secret_ref": slot,
    }

    refused = await async_client.post("/api/v1/admin/seed-sources", headers=headers, json=payload)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "FORBIDDEN_SECRET_SLOT"
    async with AsyncSessionLocal() as db:
        rows = (
            (await db.execute(select(SeedSource).where(SeedSource.auth_secret_ref == slot)))
            .scalars()
            .all()
        )
        assert rows == [], "the refused registration wrote no row"


@pytest.mark.asyncio
async def test_system_admin_may_bind_a_deployment_secret_slot(
    async_client: AsyncClient, system_admin_headers
):
    tenant_id = await create_tenant()
    slot = f"l2-system-slot-{uuid.uuid4().hex[:8]}"
    payload = {
        "kind": "registry",
        "priority": 200,
        "uri": "https://reg.example.com/l2-system-secret.zip",
        "auth_secret_ref": slot,
        "scope": "tenant",
        "tenant_id": str(tenant_id),
    }
    created = await async_client.post(
        "/api/v1/admin/seed-sources", headers=system_admin_headers, json=payload
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["auth_secret_ref"] == slot
    await _cleanup_source(body["id"])


@pytest.mark.asyncio
async def test_system_admin_creates_an_operator_import_source_and_audits_it(
    async_client: AsyncClient, system_admin_headers
):
    created = await _create_file_source(async_client, system_admin_headers, operator_import=True)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["operator_import"] is True
    try:
        async with AsyncSessionLocal() as db:
            audit = (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "seed.source.create",
                        AuditEvent.resource_id == uuid.UUID(body["id"]),
                    )
                )
            ).scalar_one()
            assert audit.new_value["operator_import"] is True
    finally:
        await _cleanup_source(body["id"])


@pytest.mark.asyncio
async def test_upload_view_exposes_the_declared_pack_license(
    async_client: AsyncClient, system_admin_headers
):
    created = await _create_file_source(async_client, system_admin_headers)
    assert created.status_code == 201, created.text
    body = created.json()
    try:
        upload = await async_client.post(
            f"/api/v1/admin/seed-sources/{body['id']}/upload",
            headers=system_admin_headers,
            params={"license": "MIT"},
            files={
                "file": (
                    "medications.json",
                    _json_item("license-view", "License View"),
                    "application/json",
                )
            },
        )
        assert upload.status_code == 200, upload.text
        assert upload.json()["pack_license"] == "MIT"
    finally:
        await _cleanup_source(body["id"])


@pytest.mark.asyncio
async def test_operator_import_refusals_are_typed(async_client: AsyncClient, system_admin_headers):
    registry = await async_client.post(
        "/api/v1/admin/seed-sources",
        headers=system_admin_headers,
        json={
            "kind": "registry",
            "priority": 100,
            "uri": "https://registry.example.com/acme.zip",
            "operator_import": True,
        },
    )
    assert registry.status_code == 403, registry.text
    assert registry.json()["detail"]["code"] == "FORBIDDEN_OPERATOR_IMPORT"

    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)
    tenant_refused = await _create_file_source(async_client, headers, operator_import=True)
    assert tenant_refused.status_code == 403, tenant_refused.text
    assert tenant_refused.json()["detail"]["code"] == "FORBIDDEN_OPERATOR_IMPORT"


@pytest.mark.asyncio
async def test_sync_refuses_a_tenant_source_with_a_secret_slot_before_resolving(
    async_client: AsyncClient, monkeypatch
):
    from app.services.seed import sources_service

    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)
    slot = f"l2-legacy-slot-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        source = SeedSource(
            kind=SeedSourceKind.REGISTRY,
            uri="https://reg.example.com/l2-legacy.zip",
            priority=250,
            scope=SeedSourceScope.TENANT,
            tenant_id=tenant_id,
            enabled=True,
            auth_secret_ref=slot,
        )
        db.add(source)
        await db.commit()
        source_id = source.id

    resolved: list[str] = []
    monkeypatch.setattr(sources_service, "resolve_secret_slot", lambda name: resolved.append(name))
    try:
        refused = await async_client.post(
            f"/api/v1/admin/seed-sources/{source_id}/sync", headers=headers
        )
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"]["code"] == "FORBIDDEN_SECRET_SLOT"
        assert resolved == [], "the resolver must never run for a tenant-held slot"
    finally:
        await _cleanup_source(str(source_id))


# -- source cap + sync throttle (P2) -----------------------------------------


@pytest.mark.asyncio
async def test_tenant_source_cap_refuses_an_extra_overlay(async_client: AsyncClient, monkeypatch):
    from app.services.seed import sources_service

    monkeypatch.setattr(
        sources_service,
        "get_settings",
        lambda: SimpleNamespace(HA_SEED_TENANT_SOURCE_LIMIT=1),
    )
    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)

    first = await _create_file_source(async_client, headers, priority=200)
    assert first.status_code == 201, first.text
    second = await _create_file_source(async_client, headers, priority=200)
    assert second.status_code == 409, second.text
    assert second.json()["detail"]["code"] == "TENANT_SOURCE_LIMIT"
    await _cleanup_source(first.json()["id"])


@pytest.mark.asyncio
async def test_tenant_sync_is_throttled_until_the_interval_passes(
    async_client: AsyncClient, monkeypatch
):
    from app.services.seed import sources_service
    from app.services.seed.transport import SeedTransportError

    monkeypatch.setattr(
        sources_service,
        "get_settings",
        lambda: SimpleNamespace(HA_SEED_SYNC_MIN_INTERVAL_SECONDS=60),
    )

    async def failing_fetch(source, **kwargs):
        raise SeedTransportError("NET_DENIED", "injected fetch failure")

    monkeypatch.setattr("app.services.seed.transport.fetch_pack", failing_fetch)
    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)
    created = await async_client.post(
        "/api/v1/admin/seed-sources",
        headers=headers,
        json={
            "kind": "registry",
            "priority": 200,
            "uri": "https://reg.example.com/l2-throttle.zip",
        },
    )
    assert created.status_code == 201, created.text
    source_id = created.json()["id"]
    try:
        first = await async_client.post(
            f"/api/v1/admin/seed-sources/{source_id}/sync", headers=headers
        )
        assert first.status_code == 409, first.text
        assert first.json()["detail"]["code"] == "NET_DENIED"

        throttled = await async_client.post(
            f"/api/v1/admin/seed-sources/{source_id}/sync", headers=headers
        )
        assert throttled.status_code == 429, throttled.text
        assert throttled.json()["detail"]["code"] == "THROTTLED"
        assert "second(s)" in throttled.json()["detail"]["message"]

        async with AsyncSessionLocal() as db:
            row = await db.get(SeedSource, uuid.UUID(source_id))
            assert row is not None
            row.last_check_at = datetime.now(UTC) - timedelta(seconds=120)
            await db.commit()

        after = await async_client.post(
            f"/api/v1/admin/seed-sources/{source_id}/sync", headers=headers
        )
        assert after.json()["detail"]["code"] == "NET_DENIED", after.text
    finally:
        await _cleanup_source(source_id)


# -- revoke ordering (P2) ----------------------------------------------------


@pytest.mark.asyncio
async def test_revoke_failure_leaves_the_version_approved(
    async_client: AsyncClient, system_admin_headers, monkeypatch
):
    from app.services.seed import sources_service

    headers = system_admin_headers
    add = await _create_file_source(async_client, headers)
    source = add.json()

    async def _upload_and_apply(key: str, name: str) -> dict:
        upload = await async_client.post(
            f"/api/v1/admin/seed-sources/{source['id']}/upload",
            headers=headers,
            files={"file": ("medications.json", _json_item(key, name), "application/json")},
        )
        assert upload.status_code == 200, upload.text
        version = upload.json()
        approve = await async_client.post(
            f"/api/v1/admin/seed-sources/versions/{version['id']}/approve", headers=headers
        )
        assert approve.status_code == 200, approve.text
        applied = await async_client.post(
            f"/api/v1/admin/seed-sources/versions/{version['id']}/apply",
            headers=headers,
            json={"apply": True},
        )
        assert applied.status_code == 200, applied.text
        return version

    try:
        await _upload_and_apply("revoke-first", "Revoke First")
        second = await _upload_and_apply("revoke-second", "Revoke Second")

        monkeypatch.setattr(
            sources_service.SeedPackApplier,
            "apply",
            AsyncMock(side_effect=SeedApplyError("INJECTED", "injected apply failure")),
        )
        refused = await async_client.post(
            f"/api/v1/admin/seed-sources/versions/{second['id']}/revoke", headers=headers
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "REVOKE_APPLY_FAILED"

        async with AsyncSessionLocal() as db:
            version_row = await db.get(SeedSourceVersion, uuid.UUID(second["id"]))
            source_row = await db.get(SeedSource, uuid.UUID(source["id"]))
            assert version_row is not None and source_row is not None
            assert version_row.status is SeedVersionStatus.APPROVED
            assert source_row.current_version_id == uuid.UUID(second["id"])
    finally:
        await _cleanup_medication("medication:revoke-first")
        await _cleanup_medication("medication:revoke-second")
        await _cleanup_source(source["id"])


# -- reinstalling the revoked sole default version (P2) ----------------------


@pytest.mark.asyncio
async def test_install_default_reactivates_the_revoked_matching_digest(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    await _delete_default_source_rows()
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))

    installed = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert installed.status_code == 200, installed.text
    body = installed.json()
    version_id = body["version_id"]
    source_id = body["source"]["id"]

    revoked = await async_client.post(
        f"/api/v1/admin/seed-sources/versions/{version_id}/revoke",
        headers=system_admin_headers,
    )
    assert revoked.status_code == 200, revoked.text
    async with AsyncSessionLocal() as db:
        revoked_row = await db.get(SeedSourceVersion, uuid.UUID(version_id))
        assert revoked_row is not None
        assert revoked_row.status is SeedVersionStatus.REVOKED

    again = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert again.status_code == 200, again.text
    reinstalled = again.json()
    assert reinstalled["status"] == "installed"
    assert reinstalled["version_id"] == version_id
    assert reinstalled["source"]["current_version_id"] == version_id

    async with AsyncSessionLocal() as db:
        version_row = await db.get(SeedSourceVersion, uuid.UUID(version_id))
        assert version_row is not None
        assert version_row.status is SeedVersionStatus.APPROVED
        approvals = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "seed.version.approve",
                        AuditEvent.resource_id == uuid.UUID(version_id),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert any((event.old_value or {}).get("status") == "revoked" for event in approvals), [
            (event.old_value, event.new_value) for event in approvals
        ]

    await _cleanup_medication("medication:fixture-default-med")
    await _cleanup_source(source_id)


@pytest.mark.asyncio
async def test_install_default_refuses_a_revoked_non_matching_digest(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    await _delete_default_source_rows()
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    baked = load_baked_pack(tmp_path / "bundle")

    async with AsyncSessionLocal() as db:
        source = SeedSource(
            kind=SeedSourceKind.DEFAULT,
            uri=DEFAULT_SOURCE_URI,
            priority=0,
            scope=SeedSourceScope.SYSTEM,
            enabled=True,
        )
        db.add(source)
        await db.flush()
        baked_version = SeedSourceVersion(
            source_id=source.id,
            digest=baked.digest,
            manifest=baked.manifest,
            contract_version="1.0",
            status=SeedVersionStatus.PENDING,
            created_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        revoked_version = SeedSourceVersion(
            source_id=source.id,
            digest="b" * 64,
            manifest={},
            contract_version="1.0",
            status=SeedVersionStatus.REVOKED,
            created_at=datetime.now(UTC),
        )
        db.add_all([baked_version, revoked_version])
        await db.commit()

    refused = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "VERSION_NOT_APPROVED"

    async with AsyncSessionLocal() as db:
        baked_row = await db.get(SeedSourceVersion, baked_version.id)
        revoked_row = await db.get(SeedSourceVersion, revoked_version.id)
        assert baked_row is not None and revoked_row is not None
        assert baked_row.status is SeedVersionStatus.PENDING
        assert revoked_row.status is SeedVersionStatus.REVOKED

    await _delete_default_source_rows()


# -- persisted notices in the pack cache (lane 3 handoff) --------------------


@pytest.mark.asyncio
async def test_uploaded_notice_is_stored_and_re_read_from_the_cache(
    async_client: AsyncClient, system_admin_headers
):
    from app.services.seed import sources_service, transport

    add = await _create_file_source(async_client, system_admin_headers)
    source = add.json()
    notice = b"Third-party notices for the fixture pack.\n"
    try:
        upload = await async_client.post(
            f"/api/v1/admin/seed-sources/{source['id']}/upload",
            headers=system_admin_headers,
            files={
                "file": (
                    "pack.zip",
                    _zip_pack_with_notice("notice-med", notice),
                    "application/zip",
                )
            },
        )
        assert upload.status_code == 200, upload.text
        version = upload.json()

        cached = sources_service.read_pack_cache(uuid.UUID(source["id"]), version["digest"])
        assert cached is not None, "the upload must persist the pack cache"
        manifest, files, notices = transport.split_archive_with_notices(cached)
        assert manifest["notices"] == [
            {"path": "NOTICE", "sha256": hashlib.sha256(notice).hexdigest()}
        ]
        assert notices["NOTICE"] == notice
        assert "NOTICE" not in files
    finally:
        await _cleanup_source(source["id"])


@pytest.mark.asyncio
async def test_retire_api_marks_retired_and_enable_is_refused(
    async_client: AsyncClient, system_admin_headers
):
    created = await async_client.post(
        "/api/v1/admin/seed-sources",
        headers=system_admin_headers,
        json={
            "kind": "git",
            "priority": 100,
            "scope": "system",
            "uri": "https://github.com/org/retire-api-test.git",
            "ref_spec": "v1.0.0",
            "subpath": "packs/core",
        },
    )
    assert created.status_code == 201, created.text
    source_id = created.json()["id"]
    try:
        retired = await async_client.post(
            f"/api/v1/admin/seed-sources/{source_id}/retire",
            headers=system_admin_headers,
        )
        assert retired.status_code == 200, retired.text
        body = retired.json()
        assert body["source"]["retired"] is True
        assert body["source"]["enabled"] is False

        enabled = await async_client.post(
            f"/api/v1/admin/seed-sources/{source_id}/enable",
            headers=system_admin_headers,
        )
        assert enabled.status_code == 409, enabled.text
        assert enabled.json()["detail"]["code"] == "SOURCE_RETIRED"
    finally:
        await _cleanup_source(source_id)


@pytest.mark.asyncio
async def test_install_default_preview_keeps_retired_default_and_apply_restores(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    from app.core import tenant_context
    from app.models.fhir.medication import MedicationCatalog
    from app.services.seed import sources_service
    from app.services.seed.default_source import ensure_default_source

    await _delete_default_source_rows()
    await _cleanup_medication("medication:fixture-default-med")
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    actor = SimpleNamespace(role=Role.SYSTEM_ADMIN, user_id=None, tenant_id=None)

    with tenant_context.system_scope("test:retired-default-setup"):
        async with AsyncSessionLocal() as session:
            source = await ensure_default_source(session)
            source.retired = True
            source.enabled = False
            await session.commit()
            source_id = str(source.id)

    try:
        with tenant_context.system_scope("test:retired-default-preview"):
            async with AsyncSessionLocal() as session:
                preview = await sources_service.install_default(session, actor=actor, apply=False)
                await session.commit()
        assert preview["status"] == "preview"
        assert preview["source"]["retired"] is True
        assert preview["source"]["enabled"] is False
        async with AsyncSessionLocal() as db:
            row = await db.get(SeedSource, uuid.UUID(source_id))
            assert row is not None and row.retired is True and row.enabled is False

        listed = await async_client.get("/api/v1/admin/seed-sources", headers=system_admin_headers)
        assert listed.status_code == 200, listed.text
        assert any(
            item.get("synthetic") and item.get("installable") is True for item in listed.json()
        ), "a retired default must expose the installable tile again"

        with tenant_context.system_scope("test:retired-default-apply"):
            async with AsyncSessionLocal() as session:
                installed = await sources_service.install_default(
                    session,
                    actor=actor,
                    apply=True,
                    version_id=preview["version"]["id"],
                    digest=preview["version"]["digest"],
                )
                await session.commit()
        assert installed["status"] == "installed"
        async with AsyncSessionLocal() as db:
            row = await db.get(SeedSource, uuid.UUID(source_id))
            assert row is not None
            assert row.retired is False and row.enabled is True
            med = (
                await db.execute(
                    select(MedicationCatalog).where(
                        MedicationCatalog.seed_key == "medication:fixture-default-med"
                    )
                )
            ).scalar_one_or_none()
            assert med is not None
    finally:
        await _cleanup_medication("medication:fixture-default-med")
        await _cleanup_source(source_id)


@pytest.mark.asyncio
async def test_install_default_refuses_a_nonzero_baked_priority(tmp_path, monkeypatch):
    from app.core import tenant_context
    from app.services.seed import sources_service
    from app.services.seed.sources_service import SeedSourceError

    await _delete_default_source_rows()
    _write_baked_bundle(tmp_path / "bundle", priority=5, role=None)
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    actor = SimpleNamespace(role=Role.SYSTEM_ADMIN, user_id=None, tenant_id=None)

    with tenant_context.system_scope("test:default-priority"):
        async with AsyncSessionLocal() as session:
            with pytest.raises(SeedSourceError) as exc:
                await sources_service.install_default(session, actor=actor, apply=False)
            await session.rollback()
    assert exc.value.code == "PRIORITY_MISMATCH"
    await _delete_default_source_rows()
