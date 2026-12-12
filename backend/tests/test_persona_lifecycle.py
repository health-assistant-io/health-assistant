"""Persona lifecycle: publish, archive, tombstone, default lock (plan 87c)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.ai.personas.resolve import PersonaUnavailable
from app.ai.personas.service import PersonaError, PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal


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
