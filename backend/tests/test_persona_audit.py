"""Persona audit rows: same transaction, ids/reasons/hashes only."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.ai.personas.service import PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.persona_model import AIPersona
from app.services.audit.audit_service import AuditWriteError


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
