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

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.seed_pack.manifest import content_digest
from app.models.seed_source_model import SeedSource, SeedSourceVersion
from app.models.user_model import Role
from app.services.seed import catalog_admin_service
from tests._auth_helpers import auth_headers, create_tenant, create_user


def _write_baked_bundle(
    base: Path,
    *,
    medications: list[dict] | None = None,
    pack_id: str = "fixture-default-catalog",
    pack_version: str = "1.0.0",
    scope: str = "system",
    priority: int = 0,
    role: str | None = "catalog",
) -> dict:
    """Write a minimal, valid baked bundle (one medications item file)."""
    base.mkdir(parents=True, exist_ok=True)
    rows = medications or [
        {"seed_key": "medication:fixture-default-med", "name": "Fixture Default Med"}
    ]
    payload = {"metadata": {"version": "1.0.0"}, "items": rows}
    data = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    items_dir = base / "items"
    items_dir.mkdir(exist_ok=True)
    (items_dir / "medications.json").write_bytes(data)
    manifest = {
        "id": pack_id,
        "schema_version": "1.0",
        "version": pack_version,
        "license": "CC0-1.0",
        "scope": scope,
        "priority": priority,
        "description": "Test fixture catalog",
        "item_files": [{"path": "items/medications.json", "sha256": content_digest(data)}],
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
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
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
    assert check("POST", "/api/v1/integrations/instance/i/proposals/p/resolve")
    # reads and setup administration are never gated
    assert not check("GET", "/api/v1/patients")
    assert not check("POST", "/api/v1/patients/abc/access")
    assert not check("POST", "/api/v1/patients/abc/layouts")
    assert not check("POST", "/api/v1/admin/seed-sources/install-default")
    assert not check("POST", "/api/v1/auth/login")
