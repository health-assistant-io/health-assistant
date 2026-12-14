"""Persona resolution, defaults, versions and duplication (plan 87c T2)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.ai.personas.service import PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.persona_model import AIPersonaToolRule


@pytest.mark.asyncio
async def test_resolution_ladder_user_then_tenant_then_system(
    personas_on, persona_scope
):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            system_snapshot = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            assert system_snapshot.persona_scope == "system"
            assert system_snapshot.persona_key == "health-general"

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            tenant_persona = await svc.create(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                actor_id=user.id,
                name="Ward team",
                description="Tenant default",
            )
            await svc.publish(tenant_persona, actor_id=user.id)
            await svc.set_default(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                persona_id=tenant_persona.id,
                actor_id=user.id,
            )

    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            snapshot = await svc.resolve_turn(session=None, tenant_id=tenant_id, user_id=user.id)
            assert snapshot.persona_scope == "tenant"
            assert snapshot.persona_name == "Ward team"

            user_persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="My assistant",
                description="Personal default",
            )
            await svc.set_default(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                persona_id=user_persona.id,
                actor_id=user.id,
            )
            personal = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            assert personal.persona_scope == "user"
            assert personal.persona_name == "My assistant"


@pytest.mark.asyncio
async def test_pinned_persona_wins_and_uses_current_version(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Pinned",
                prompt_template="Be concise.",
            )
            session = SimpleNamespace(
                id=uuid.uuid4(), persona_id=persona.id, persona_locale=None
            )
            first = await svc.resolve_turn(
                session=session, tenant_id=tenant_id, user_id=user.id
            )
            assert first.persona_id == persona.id
            assert first.version_number == 1

            await svc.update(
                persona,
                actor_id=user.id,
                prompt_template="Be very concise.",
            )
            second = await svc.resolve_turn(
                session=session, tenant_id=tenant_id, user_id=user.id
            )
            assert second.persona_id == persona.id
            assert second.version_number == 2


@pytest.mark.asyncio
async def test_create_personal_persona_visible_under_yours(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Mine",
            )
            visible = await svc.list_visible(tenant_id=tenant_id, user_id=user.id)
            ids = {row.id for row in visible}
            assert persona.id in ids
            assert any(row.scope == "system" for row in visible)


@pytest.mark.asyncio
async def test_duplicate_drops_unavailable_tools_and_names_them(
    personas_on, persona_scope
):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            source = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Source",
                tool_rules={"search_catalogs": "allow", "removed_tool": "allow"},
                avatar={
                    "data_url": (
                        "data:image/png;base64,"
                        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
                        "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
                    )
                },
                tags=[{"label": "Cardiology", "icon": "heart"}],
                phi_attestation=True,
            )
            copy, dropped = await svc.duplicate(
                source,
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                available_tool_keys={"search_catalogs"},
            )
            assert dropped == ["removed_tool"]
            assert copy.forked_from_id == source.id
            assert copy.avatar == source.avatar
            assert copy.tags == source.tags

            rules = {
                rule.tool_key: rule.mode
                for rule in (
                    await db.execute(
                        select(AIPersonaToolRule).where(
                            AIPersonaToolRule.version_id == copy.current_version_id
                        )
                    )
                ).scalars().all()
            }
            assert rules == {"search_catalogs": "allow"}
