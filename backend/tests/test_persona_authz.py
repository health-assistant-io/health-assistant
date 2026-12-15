"""Persona authorization matrix (plan 87c T3 §4.8.2/§4.8.4).

Covers the role floors (USER vs tenant/system admin), hidden-404 across
tenants, the copyable flag, step-up on the sensitive admin mutations, and the
no-support-read rule for a user-scope persona.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from app.core.database import AsyncSessionLocal
from app.models.enums import Role
from app.models.persona_model import AIPersona
from tests._auth_helpers import auth_headers, create_tenant, create_user
from tests._persona_media import data_url as _media_url


def _name() -> str:
    return f"Authz {uuid.uuid4().hex[:8]}"


async def _tenant_admin(step_up: bool = True):
    tenant_id = await create_tenant("Authz Tenant")
    user = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    return user, await auth_headers(user, step_up=step_up)


async def _system_admin(step_up: bool = True):
    user = await create_user(role=Role.SYSTEM_ADMIN)
    return user, await auth_headers(user, step_up=step_up)


async def _create_admin_persona(
    client: AsyncClient, headers: dict, prefix: str = "/api/v1/admin/personas"
) -> dict:
    response = await client.post(
        prefix,
        json={"name": _name(), "prompt_template": "Tenant overlay."},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_user_cannot_reach_admin_routes(async_client: AsyncClient):
    user = await create_user(role=Role.USER)
    headers = await auth_headers(user)
    for method, path in (
        ("GET", "/api/v1/admin/personas"),
        ("POST", "/api/v1/admin/personas"),
        ("GET", "/api/v1/admin/system/personas"),
        ("GET", "/api/v1/admin/personas/tool-policy"),
    ):
        response = await async_client.request(method, path, json={}, headers=headers)
        assert response.status_code == 403, (method, path, response.text)


@pytest.mark.asyncio
async def test_manager_holds_tenant_persona_routes(async_client: AsyncClient):
    tenant_id = await create_tenant("Manager Tenant")
    manager = await create_user(role=Role.MANAGER, tenant_id=tenant_id)
    headers = await auth_headers(manager)
    response = await async_client.get("/api/v1/admin/personas", headers=headers)
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_tenant_admin_lifecycle_and_step_up(async_client: AsyncClient):
    _admin, headers = await _tenant_admin()
    created = await _create_admin_persona(async_client, headers)
    persona_id = created["id"]
    assert created["scope"] == "tenant"

    listed = await async_client.get("/api/v1/admin/personas", headers=headers)
    assert listed.status_code == 200
    assert persona_id in {row["id"] for row in listed.json()}

    # A published tenant row becomes user-visible.
    publish = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish",
        json={"expected_hash": created["current_version"]["content_hash"]},
        headers=headers,
    )
    assert publish.status_code == 200, publish.text

    default = await async_client.put(
        "/api/v1/admin/personas/default",
        json={"persona_id": persona_id},
        headers=headers,
    )
    assert default.status_code == 200, default.text
    locked = await async_client.post(
        "/api/v1/admin/personas/default/lock",
        json={"locked": True},
        headers=headers,
    )
    assert locked.status_code == 200, locked.text
    assert locked.json()["locked"] is True

    archive = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/archive", headers=headers
    )
    assert archive.status_code == 200, archive.text
    assert archive.json()["status"] == "archived"

    delete = await async_client.delete(
        f"/api/v1/admin/personas/{persona_id}", headers=headers
    )
    assert delete.status_code == 200, delete.text


@pytest.mark.asyncio
async def test_step_up_is_required_for_sensitive_admin_mutations(async_client: AsyncClient):
    admin, headers = await _tenant_admin(step_up=True)
    created = await _create_admin_persona(async_client, headers)
    persona_id = created["id"]
    version_id = created["current_version"]["id"]
    # Same admin, a family with no step-up proof.
    headers = await auth_headers(admin, step_up=False)

    for method, path, body in (
        ("POST", "/api/v1/admin/personas", {"name": _name()}),
        ("PATCH", f"/api/v1/admin/personas/{persona_id}", {"description": "x"}),
        ("POST", f"/api/v1/admin/personas/{persona_id}/publish", {}),
        ("POST", f"/api/v1/admin/personas/{persona_id}/archive", None),
        ("POST", f"/api/v1/admin/personas/{persona_id}/restore", {"version_id": version_id}),
        ("DELETE", f"/api/v1/admin/personas/{persona_id}", None),
        ("PUT", "/api/v1/admin/personas/default", {"persona_id": persona_id}),
        (
            "POST",
            "/api/v1/admin/personas/default/lock",
            {"persona_id": persona_id, "locked": True},
        ),
        (
            "PUT",
            "/api/v1/admin/personas/tool-policy",
            {"allowlist_mode": "open", "rules": []},
        ),
    ):
        response = await async_client.request(
            method, path, json=body, headers=headers
        )
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["detail"]["code"] == "step_up_required"


@pytest.mark.asyncio
async def test_cross_tenant_admin_persona_is_hidden(async_client: AsyncClient):
    tenant_a = await create_tenant("Tenant A")
    tenant_b = await create_tenant("Tenant B")
    admin_a = await create_user(role=Role.ADMIN, tenant_id=tenant_a)
    admin_b = await create_user(role=Role.ADMIN, tenant_id=tenant_b)
    headers_a = await auth_headers(admin_a, step_up=True)
    headers_b = await auth_headers(admin_b, step_up=True)

    created = await _create_admin_persona(async_client, headers_a)
    persona_id = created["id"]

    for method, path in (
        ("GET", f"/api/v1/admin/personas/{persona_id}"),
        ("PATCH", f"/api/v1/admin/personas/{persona_id}"),
        ("DELETE", f"/api/v1/admin/personas/{persona_id}"),
    ):
        response = await async_client.request(
            method, path, json={"description": "nope"}, headers=headers_b
        )
        assert response.status_code == 404, (method, response.text)


@pytest.mark.asyncio
async def test_system_admin_cannot_read_a_user_persona(async_client: AsyncClient):
    tenant_id = await create_tenant("Support Tenant")
    owner = await create_user(role=Role.USER, tenant_id=tenant_id)
    owner_headers = await auth_headers(owner)
    created = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "prompt_template": "private prompt"},
        headers=owner_headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]

    _sysadmin, sys_headers = await _system_admin()
    for path in (
        f"/api/v1/personas/{persona_id}",
        f"/api/v1/admin/personas/{persona_id}",
        f"/api/v1/admin/system/personas/{persona_id}",
    ):
        response = await async_client.get(path, headers=sys_headers)
        assert response.status_code == 404, (path, response.text)


@pytest.mark.asyncio
async def test_system_admin_authors_only_system_rows(async_client: AsyncClient):
    _sysadmin, headers = await _system_admin()
    created = await _create_admin_persona(
        async_client, headers, prefix="/api/v1/admin/system/personas"
    )
    assert created["scope"] == "system"
    assert created["tenant_id"] is None

    listed = await async_client.get("/api/v1/admin/system/personas", headers=headers)
    assert listed.status_code == 200
    assert created["id"] in {row["id"] for row in listed.json()}


@pytest.mark.asyncio
async def test_copyable_false_duplicate_is_forbidden(async_client: AsyncClient):
    user = await create_user(role=Role.USER)
    headers = await auth_headers(user)
    created = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "prompt_template": "copy me"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(AIPersona)
            .where(AIPersona.id == uuid.UUID(persona_id))
            .values(copyable=False)
        )
        await db.commit()

    response = await async_client.post(
        f"/api/v1/personas/{persona_id}/duplicate", headers=headers
    )
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "persona_forbidden"


@pytest.mark.asyncio
async def test_system_draft_is_not_user_visible(async_client: AsyncClient):
    user = await create_user(role=Role.USER)
    headers = await auth_headers(user)
    _sysadmin, sys_headers = await _system_admin()
    draft = await _create_admin_persona(
        async_client, sys_headers, prefix="/api/v1/admin/system/personas"
    )

    response = await async_client.get(f"/api/v1/personas/{draft['id']}", headers=headers)
    assert response.status_code == 404, response.text
    listing = await async_client.get("/api/v1/personas", headers=headers)
    assert draft["id"] not in {row["id"] for row in listing.json()}


@pytest.mark.asyncio
async def test_tenant_admin_personas_carry_avatar_and_tags(async_client: AsyncClient):
    _admin, headers = await _tenant_admin()
    png_url = _media_url("png")
    webp_url = _media_url("webp")
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": _name(),
            "prompt_template": "Tenant media overlay.",
            "avatar": {"data_url": png_url},
            "tags": [{"label": "Cardiology", "image_url": webp_url}],
            "phi_attestation": True,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    row = created.json()
    persona_id = row["id"]
    assert row["avatar"]["data_url"].startswith("data:image/png;base64,")
    assert row["tags"][0]["label"] == "Cardiology"
    assert row["tags"][0]["image_url"].startswith("data:image/webp;base64,")

    patched = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={
            "avatar": None,
            "tags": [{"label": " Study ", "icon": "book"}],
            "phi_attestation": True,
        },
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["avatar"] is None
    assert patched.json()["tags"] == [{"label": "Study", "icon": "book"}]
    assert patched.json()["has_draft"] is True

    listed = await async_client.get("/api/v1/admin/personas", headers=headers)
    assert listed.status_code == 200, listed.text
    listed_row = next(item for item in listed.json() if item["id"] == persona_id)
    assert listed_row["avatar"] is None
    assert listed_row["tags"] == [{"label": "Study", "icon": "book"}]

    detail = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}", headers=headers
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["tags"] == [{"label": "Study", "icon": "book"}]


@pytest.mark.asyncio
async def test_system_admin_personas_carry_avatar_and_tags(async_client: AsyncClient):
    _sysadmin, headers = await _system_admin()
    jpeg_url = _media_url("jpeg")
    created = await async_client.post(
        "/api/v1/admin/system/personas",
        json={
            "name": _name(),
            "prompt_template": "System media overlay.",
            "avatar": {"data_url": jpeg_url},
            "tags": [{"label": "Oncology", "icon": "ribbon"}],
            "phi_attestation": True,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    row = created.json()
    persona_id = row["id"]
    assert row["avatar"]["data_url"].startswith("data:image/jpeg;base64,")
    assert row["tags"] == [{"label": "Oncology", "icon": "ribbon"}]

    patched = await async_client.patch(
        f"/api/v1/admin/system/personas/{persona_id}",
        json={
            "tags": [{"label": "Ward", "icon": "pulse"}],
            "phi_attestation": True,
        },
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["avatar"]["data_url"].startswith("data:image/jpeg;base64,")
    assert patched.json()["tags"] == [{"label": "Ward", "icon": "pulse"}]

    listed = await async_client.get("/api/v1/admin/system/personas", headers=headers)
    assert listed.status_code == 200, listed.text
    listed_row = next(item for item in listed.json() if item["id"] == persona_id)
    assert listed_row["avatar"]["data_url"].startswith("data:image/jpeg;base64,")
    assert listed_row["tags"] == [{"label": "Ward", "icon": "pulse"}]

    detail = await async_client.get(
        f"/api/v1/admin/system/personas/{persona_id}", headers=headers
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["tags"] == [{"label": "Ward", "icon": "pulse"}]
