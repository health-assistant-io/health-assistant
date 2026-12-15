"""Persona language placement and locale fallback (plan 87c §4.5.4)."""

from __future__ import annotations

import pytest

from app.ai.agents.prompts import BASE_STREAM
from app.ai.personas.catalog import DEFAULT_CHAT_TOOL_KEYS
from app.ai.personas.compose import compose_system_prompt, prompt_hash
from app.ai.personas.service import PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal


@pytest.mark.asyncio
async def test_explicit_response_language_lands_in_the_same_system_message(
    personas_on, persona_scope
):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Greek helper",
                prompt_template="Be calm and concise.",
                response_language="el",
            )
            await svc.set_default(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                persona_id=persona.id,
                actor_id=user.id,
            )
            snapshot = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            assert snapshot.persona_id == persona.id
            prompt = compose_system_prompt(
                task="chat",
                snapshot=snapshot,
                bound_tool_keys=DEFAULT_CHAT_TOOL_KEYS,
                full_tool_keys=DEFAULT_CHAT_TOOL_KEYS,
            )
            assert prompt.startswith(BASE_STREAM)
            assert "[PERSONA OVERLAY" in prompt
            assert "Be calm and concise." in prompt
            assert "[RESPONSE LANGUAGE]" in prompt
            assert "Reply in el." in prompt
            # Health keeps one system message: the language lives in the same text.
            assert prompt.count("You are Health Assistant AI") == 1


@pytest.mark.asyncio
async def test_auto_response_language_adds_no_block(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Auto helper",
                prompt_template="Be brief.",
            )
            # create() does not set a default; make this the personal default.
            visible = await svc.list_visible(tenant_id=tenant_id, user_id=user.id)
            auto = next(row for row in visible if row.name == "Auto helper")
            await svc.set_default(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                persona_id=auto.id,
                actor_id=user.id,
            )
            snapshot = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            prompt = compose_system_prompt(
                task="chat",
                snapshot=snapshot,
                bound_tool_keys=DEFAULT_CHAT_TOOL_KEYS,
                full_tool_keys=DEFAULT_CHAT_TOOL_KEYS,
            )
            assert "[RESPONSE LANGUAGE]" not in prompt


@pytest.mark.asyncio
async def test_locale_variant_used_then_canonical_fallback(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Localized",
                locale_variants=[
                    {"locale": "el", "name": "Ελληνικός βοηθός", "description": "Ελληνικά"}
                ],
            )
            await svc.set_default(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                persona_id=persona.id,
                actor_id=user.id,
            )
            greek = await svc.resolve_turn(
                session=None,
                tenant_id=tenant_id,
                user_id=user.id,
                request_locale="el",
            )
            assert greek.persona_name == "Ελληνικός βοηθός"
            assert greek.locale == "el"

            french = await svc.resolve_turn(
                session=None,
                tenant_id=tenant_id,
                user_id=user.id,
                request_locale="fr",
            )
            # No French metadata: canonical source text, never a raw key.
            assert french.persona_name == persona.name
            assert french.locale == "en"


def test_prompt_hash_is_stable_and_does_not_embed_the_prompt():
    first = prompt_hash("system", "hello")
    second = prompt_hash("system", "hello")
    assert first == second
    assert len(first) == 64
    assert "system" not in first


@pytest.mark.asyncio
async def test_snapshot_metadata_round_trips_without_prompt_text(personas_on, persona_scope):
    tenant_id, user = persona_scope
    from app.ai.personas.resolve import rehydrate_snapshot

    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Resume snapshot",
                prompt_template="Resume overlay {{user.first_name}}.",
            )
            await svc.set_default(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                persona_id=persona.id,
                actor_id=user.id,
            )
            snapshot = await svc.resolve_turn(
                session=None, tenant_id=tenant_id, user_id=user.id
            )
            metadata = {"persona": snapshot.to_metadata()}
            assert "prompt_template" not in metadata["persona"]
            assert metadata["persona"]["persona_name"] == "Resume snapshot"
            assert "Resume overlay" not in str(metadata)

            resumed = await rehydrate_snapshot(
                db, metadata, tenant_id=tenant_id, user_id=user.id
            )
            assert resumed is not None
            assert resumed.persona_id == persona.id
            assert resumed.version_id == snapshot.version_id
            assert resumed.persona_name == "Resume snapshot"
            assert resumed.variable_snapshot == snapshot.variable_snapshot


def test_flag_off_and_full_binding_are_byte_identical():
    from app.ai.agents.prompts import (
        build_chat_system_prompt,
        build_general_chat_system_prompt,
        build_resume_system_prompt,
    )
    from app.ai.personas.resolve import PersonaSnapshot

    context = {"examination_id": "abc", "current_tab": "biomarkers"}
    disabled = PersonaSnapshot(enabled=False)
    assert (
        compose_system_prompt(task="chat", snapshot=disabled, context=context)
        == build_chat_system_prompt(context)
    )
    assert (
        compose_system_prompt(task="general", snapshot=disabled, context=context)
        == build_general_chat_system_prompt(context)
    )
    assert (
        compose_system_prompt(task="resume", snapshot=disabled)
        == build_resume_system_prompt()
    )
    full = DEFAULT_CHAT_TOOL_KEYS
    assert (
        compose_system_prompt(
            task="chat",
            snapshot=disabled,
            context=None,
            bound_tool_keys=full,
            full_tool_keys=full,
        )
        == build_chat_system_prompt({})
    )


def test_general_chat_gets_defense_preamble_only_when_flag_on():
    from app.ai.agents.prompts import (
        BASE_GENERAL,
        BASE_GENERAL_FLAG_OFF,
        build_general_chat_system_prompt,
    )
    from app.ai.personas.resolve import PersonaSnapshot
    from app.utils.prompt_guard import DEFENSE_PREAMBLE

    enabled = PersonaSnapshot(enabled=True)
    disabled = PersonaSnapshot(enabled=False)
    flag_on = compose_system_prompt(task="general", snapshot=enabled)
    assert flag_on.startswith(DEFENSE_PREAMBLE)
    assert BASE_GENERAL.startswith(DEFENSE_PREAMBLE)
    # Flag-off stays byte-identical to the legacy prompt.
    assert build_general_chat_system_prompt({}) == BASE_GENERAL_FLAG_OFF
    assert (
        compose_system_prompt(task="general", snapshot=disabled)
        == build_general_chat_system_prompt({})
    )
    assert not compose_system_prompt(task="general", snapshot=disabled).startswith(
        DEFENSE_PREAMBLE
    )
