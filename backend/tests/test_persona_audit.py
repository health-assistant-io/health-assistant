"""Persona audit rows: same transaction, ids/reasons/hashes only."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.ai.personas.service import PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.enums import Role
from app.models.persona_model import AIPersona
from app.services.audit.audit_service import AuditWriteError
from tests._auth_helpers import auth_headers, create_tenant, create_user


@pytest.mark.asyncio
async def test_mutations_write_redacted_audit_rows(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Audited",
                prompt_template="Secret persona overlay text.",
            )
            await svc.update(
                persona, actor_id=user.id, prompt_template="Updated secret overlay."
            )
            rows = (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.resource_id == persona.id,
                        AuditEvent.resource_type == "persona",
                    )
                )
            ).scalars().all()
            actions = {row.action for row in rows}
            assert {"persona.create", "persona.update"} <= actions
            for row in rows:
                payload = str(row.new_value)
                assert "Secret persona overlay" not in payload
                assert "Updated secret overlay" not in payload
                assert "scope" in row.new_value
                assert "content_hash" in row.new_value


@pytest.mark.asyncio
async def test_audit_failure_rolls_the_mutation_back(
    personas_on, persona_scope, monkeypatch
):
    tenant_id, user = persona_scope
    import app.services.audit.audit_service as audit_module

    async def _boom(*args, **kwargs):
        raise RuntimeError("audit chain unavailable")

    monkeypatch.setattr(audit_module, "_chain_append", _boom)
    name = f"Rollback {uuid.uuid4().hex[:8]}"
    with tenant_context.user_scope(tenant_id, user.id), pytest.raises(AuditWriteError):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name=name,
            )
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(select(AIPersona).where(AIPersona.name == name))
            ).scalars().all()
            assert rows == []


@pytest.mark.asyncio
async def test_admin_mutations_and_switch_audit_ids_only(async_client, personas_on):
    tenant_id = await create_tenant("Audit Tenant")
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin, step_up=True)
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": "Audited tenant", "prompt_template": "secret tenant prompt"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    published = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=headers
    )
    assert published.status_code == 200, published.text
    await async_client.put(
        "/api/v1/admin/personas/default",
        json={"persona_id": persona_id},
        headers=headers,
    )
    await async_client.post(
        "/api/v1/admin/personas/default/lock",
        json={"locked": True},
        headers=headers,
    )
    await async_client.post(f"/api/v1/admin/personas/{persona_id}/archive", headers=headers)

    user = await create_user(role=Role.USER, tenant_id=tenant_id)
    user_headers = await auth_headers(user)
    live = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": "Audited live", "prompt_template": "live overlay"},
        headers=headers,
    )
    assert live.status_code == 201, live.text
    live_id = live.json()["id"]
    await async_client.post(
        f"/api/v1/admin/personas/{live_id}/publish", headers=headers
    )
    async with AsyncSessionLocal() as db:
        from app.services.chat.chat_session_service import ChatSessionService

        with tenant_context.user_scope(tenant_id, user.id):
            session = await ChatSessionService(db).create_session(
                user_id=user.id, tenant_id=tenant_id, title="Audit switch"
            )
            session_id = session.id
    switch = await async_client.post(
        f"/api/v1/ai-assistance/sessions/{session_id}/persona",
        json={"persona_id": live_id},
        headers=user_headers,
    )
    assert switch.status_code == 200, switch.text

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.resource_type == "persona",
                    AuditEvent.resource_id.in_(
                        [uuid.UUID(persona_id), uuid.UUID(live_id)]
                    ),
                )
            )
        ).scalars().all()
        actions = {row.action for row in rows}
        assert {
            "persona.create",
            "persona.publish",
            "persona.default.set",
            "persona.default.lock",
            "persona.archive",
            "persona.switch",
        } <= actions
        for row in rows:
            payload = str(row.new_value)
            assert "secret tenant prompt" not in payload
            assert "live overlay" not in payload
            assert "scope" in row.new_value
            assert "content_hash" in row.new_value or row.action in {
                "persona.archive",
                "persona.default.set",
                "persona.default.lock",
                "persona.switch",
            }


@pytest.mark.asyncio
async def test_admin_audit_failure_rolls_publish_back(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                actor_id=user.id,
                name="Publish rollback",
                prompt_template="v1",
            )

    import app.services.audit.audit_service as audit_module

    async def _boom(*args, **kwargs):
        raise RuntimeError("audit chain unavailable")

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.get_visible(persona.id, tenant_id=tenant_id, user_id=user.id)
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(audit_module, "_chain_append", _boom)
                with pytest.raises(AuditWriteError):
                    await svc.publish(persona, actor_id=user.id)

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(select(AIPersona).where(AIPersona.id == persona.id))
            ).scalars().first()
            assert row is not None
            assert row.status == "draft"
            assert row.current_version_id is None
