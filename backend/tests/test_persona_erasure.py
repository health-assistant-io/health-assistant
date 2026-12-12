"""Account erasure: user personas cascade, tenant/system authors anonymize."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from app.ai.personas.service import PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.persona_model import AIPersona
from app.models.user_model import UserModel


@pytest.mark.asyncio
async def test_user_persona_rows_cascade_with_the_user(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Private prompt",
                prompt_template="private",
            )
            persona_id = persona.id

    # The users FK cascade runs as the table owner's RI trigger, below RLS.
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            await db.execute(delete(UserModel).where(UserModel.id == user.id))
            await db.commit()

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(select(AIPersona).where(AIPersona.id == persona_id))
            ).scalars().all()
            assert rows == []
