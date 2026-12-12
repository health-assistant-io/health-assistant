"""Restricted template validation for persona saves (plan 87c §4.7)."""

from __future__ import annotations

import uuid

import pytest

from app.ai.personas.service import PersonaError, PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal


def _name() -> str:
    return f"Template {uuid.uuid4().hex[:8]}"


@pytest.mark.asyncio
async def test_allowlisted_tokens_are_projected_into_the_schema(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name=_name(),
                prompt_template="Hello {{user.first_name}}, today is {{today}}.",
            )
            version = (await svc.list_versions(persona.id))[0]
            assert set(version.variables_schema) == {"user.first_name", "today"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "template,code",
    [
        ("{{env.SECRET}}", "unknown_variable"),
        ("{{conversation.title}}", "unknown_variable"),
        ("{{page.route}}", "unknown_variable"),
        ("{{__class__}}", "unknown_variable"),
        ("{% include 'x' %}", "unsupported_syntax"),
    ],
)
async def test_unsafe_templates_are_422(personas_on, persona_scope, template, code):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            with pytest.raises(PersonaError) as exc:
                await svc.create(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                    name=_name(),
                    prompt_template=template,
                )
            assert exc.value.code == code
            assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_oversized_template_is_422(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            with pytest.raises(PersonaError) as exc:
                await svc.create(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                    name=_name(),
                    prompt_template="x" * (8 * 1024 + 1),
                )
            assert exc.value.code == "template_too_large"


@pytest.mark.asyncio
async def test_jinja_engine_and_localized_prompt_are_rejected(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            with pytest.raises(PersonaError) as engine_exc:
                await svc.create(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                    name=_name(),
                    template_engine="jinja_sandboxed",
                )
            assert engine_exc.value.code == "unsupported_engine"

            with pytest.raises(PersonaError) as locale_exc:
                await svc.create(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                    name=_name(),
                    locale_variants=[
                        {"locale": "el", "name": "Βοηθός", "prompt_template": "μυστικό"}
                    ],
                )
            assert locale_exc.value.code == "localized_prompt_unsupported"
