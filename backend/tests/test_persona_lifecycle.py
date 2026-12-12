"""Persona lifecycle: publish, archive, tombstone, default lock (plan 87c)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from httpx import AsyncClient

from app.ai.personas.resolve import PersonaUnavailable
from app.ai.personas.service import PersonaError, PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.enums import Role
from tests._auth_helpers import auth_headers, create_tenant, create_user


@pytest.mark.asyncio
async def test_publish_v2_next_reply_uses_v2_past_keeps_v1(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                actor_id=user.id,
                name="Versioned",
                prompt_template="v1 overlay",
            )
            await svc.publish(persona, actor_id=user.id)
            await svc.set_default(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                persona_id=persona.id,
                actor_id=user.id,
            )

    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            first = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            assert first.version_number == 1

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.get_visible(
                persona.id, tenant_id=tenant_id, user_id=user.id
            )
            await svc.update(persona, actor_id=user.id, prompt_template="v2 overlay")

    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            still_v1 = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            assert still_v1.version_number == 1

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.get_visible(
                persona.id, tenant_id=tenant_id, user_id=user.id
            )
            await svc.publish(persona, actor_id=user.id)

    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            after_publish = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            assert after_publish.version_number == 2


@pytest.mark.asyncio
async def test_archive_hides_new_and_keeps_existing(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Archivable",
                prompt_template="Keep existing turns.",
            )
            await svc.set_default(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                persona_id=persona.id,
                actor_id=user.id,
            )
            session = SimpleNamespace(
                id=uuid.uuid4(), persona_id=persona.id, persona_locale=None
            )
            await svc.archive(persona, actor_id=user.id)

            # Existing conversation keeps the last published version.
            existing = await svc.resolve_turn(
                session=session, tenant_id=tenant_id, user_id=user.id
            )
            assert existing.persona_id == persona.id
            assert existing.version_number == 1

            # A new chat skips the archived default and continues down the ladder.
            fresh = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            assert fresh.persona_id != persona.id


@pytest.mark.asyncio
async def test_delete_tombstone_blocks_the_next_send(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Tombstone",
            )
            session = SimpleNamespace(
                id=uuid.uuid4(), persona_id=persona.id, persona_locale=None
            )
            await svc.archive(persona, actor_id=user.id, tombstone=True)
            with pytest.raises(PersonaUnavailable):
                await svc.resolve_turn(
                    session=session, tenant_id=tenant_id, user_id=user.id
                )


@pytest.mark.asyncio
async def test_locked_user_default_cannot_be_replaced(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            first = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Locked default",
            )
            second = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Other",
            )
            await svc.set_default(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                persona_id=first.id,
                actor_id=user.id,
                locked=True,
            )
            with pytest.raises(PersonaError) as exc:
                await svc.set_default(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    persona_id=second.id,
                    actor_id=user.id,
                )
            assert exc.value.code == "default_locked"
            assert exc.value.status_code == 409


async def _tenant_admin():
    tenant_id = await create_tenant("Lifecycle Tenant")
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    return tenant_id, admin, await auth_headers(admin, step_up=True)


@pytest.mark.asyncio
async def test_admin_versions_diff_publish_and_restore(async_client: AsyncClient):
    _tenant_id, _admin, headers = await _tenant_admin()
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": "Versioned tenant", "prompt_template": "v1 overlay"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]

    published_v1 = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=headers
    )
    assert published_v1.status_code == 200, published_v1.text
    v1_id = published_v1.json()["id"]

    patched = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={"prompt_template": "v2 overlay"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["current_version"]["version"] == 2
    v2_hash = patched.json()["current_version"]["content_hash"]

    versions = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}/versions", headers=headers
    )
    assert versions.status_code == 200
    assert [row["version"] for row in versions.json()] == [2, 1]

    diff = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}/diff",
        params={"from_version": v1_id},
        headers=headers,
    )
    assert diff.status_code == 200, diff.text
    assert "prompt_template" in diff.json()["changed"]

    stale = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish",
        json={"expected_hash": "0" * 64},
        headers=headers,
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "diff_changed"

    published_v2 = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish",
        json={"expected_hash": v2_hash},
        headers=headers,
    )
    assert published_v2.status_code == 200, published_v2.text

    restored = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/restore",
        json={"version_id": v1_id},
        headers=headers,
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["version"] == 3
    assert restored.json()["prompt_template"] == "v1 overlay"


@pytest.mark.asyncio
async def test_locked_tenant_default_blocks_user_override(async_client: AsyncClient):
    tenant_id, _admin, admin_headers = await _tenant_admin()
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": "Org default", "prompt_template": "org overlay"},
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=admin_headers
    )
    default = await async_client.put(
        "/api/v1/admin/personas/default",
        json={"persona_id": persona_id},
        headers=admin_headers,
    )
    assert default.status_code == 200, default.text
    locked = await async_client.post(
        "/api/v1/admin/personas/default/lock",
        json={"locked": True},
        headers=admin_headers,
    )
    assert locked.status_code == 200, locked.text

    user = await create_user(role=Role.USER, tenant_id=tenant_id)
    headers = await auth_headers(user)
    visible = await async_client.get("/api/v1/personas", headers=headers)
    assert visible.status_code == 200, visible.text
    other = next(row for row in visible.json() if row["id"] != persona_id)
    response = await async_client.put(
        "/api/v1/personas/default",
        json={"persona_id": other["id"]},
        headers=headers,
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "default_locked"


@pytest.mark.asyncio
async def test_tenant_tool_ceiling_is_visible_to_users(async_client: AsyncClient):
    tenant_id, _admin, admin_headers = await _tenant_admin()
    policy = await async_client.put(
        "/api/v1/admin/personas/tool-policy",
        json={
            "allowlist_mode": "open",
            "rules": [
                {"tool_key": "search_catalogs", "decision": "deny", "locked": True}
            ],
        },
        headers=admin_headers,
    )
    assert policy.status_code == 200, policy.text

    user = await create_user(role=Role.USER, tenant_id=tenant_id)
    headers = await auth_headers(user)
    response = await async_client.get("/api/v1/personas/tools", headers=headers)
    assert response.status_code == 200, response.text
    row = next(
        item for item in response.json()["tools"] if item["tool_key"] == "search_catalogs"
    )
    assert row["locked"] is True
    assert row["locked_decision"] == "deny"
