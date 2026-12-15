"""Persona switch semantics (plan 87c T3 §4.5.3, A1/A9/A11/A23).

The switch route pins the conversation; a foreign session is hidden, a pending
card/interrupt blocks the change, a deleted persona is refused, and regenerate
must reuse the original turn's recorded snapshot.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.ai.assistance.service import AIAssistanceService
from app.ai.personas.resolve import resolve_turn_persona
from app.ai.personas.service import PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.enums import ProposalSource, ProposalStatus, Role
from app.models.proposal import Proposal, ProposalKind
from app.services.chat.chat_session_service import ChatSessionService
from tests._auth_helpers import auth_headers, create_user, make_user_headers


async def _new_session(user, title: str = "Switch") -> uuid.UUID:
    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            session = await ChatSessionService(db).create_session(
                user_id=user.id, tenant_id=user.tenant_id, title=title
            )
            return session.id


async def _create_persona(client: AsyncClient, headers: dict, name: str | None = None):
    response = await client.post(
        "/api/v1/personas",
        json={"name": name or f"Switch {uuid.uuid4().hex[:8]}", "prompt_template": "Be brief."},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_switch_pins_the_session_for_the_next_send(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    persona = await _create_persona(async_client, headers)
    session_id = await _new_session(user, "Pin me")

    response = await async_client.post(
        f"/api/v1/chat/sessions/{session_id}/persona",
        json={"persona_id": persona["id"], "locale": "en"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["persona_id"] == persona["id"]
    assert response.json()["persona_locale"] == "en"

    sessions = await async_client.get("/api/v1/chat/sessions", headers=headers)
    assert sessions.status_code == 200
    row = next(item for item in sessions.json() if item["id"] == str(session_id))
    assert row["persona_id"] == persona["id"]


@pytest.mark.asyncio
async def test_foreign_session_is_hidden(personas_on, async_client: AsyncClient):
    owner = await create_user(role=Role.USER)
    other = await create_user(role=Role.USER, tenant_id=owner.tenant_id)
    owner_headers = await auth_headers(owner)
    other_headers = await auth_headers(other)
    persona = await _create_persona(async_client, owner_headers)
    session_id = await _new_session(owner)

    response = await async_client.post(
        f"/api/v1/chat/sessions/{session_id}/persona",
        json={"persona_id": persona["id"]},
        headers=other_headers,
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_pending_hitl_blocks_switch(personas_on, async_client: AsyncClient):
    user, headers = await make_user_headers(role=Role.USER)
    persona = await _create_persona(async_client, headers)
    session_id = await _new_session(user, "Pending")

    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            service = ChatSessionService(db)
            message = await service.save_message(
                session_id=session_id,
                role="assistant",
                content={"text": "Proposing a write."},
                owner_user_id=user.id,
            )
            kind = (await db.execute(select(ProposalKind).limit(1))).scalars().first()
            assert kind is not None
            db.add(
                Proposal(
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                    source=ProposalSource.CHAT,
                    source_ref=message.id,
                    ordinal=0,
                    kind_id=kind.id,
                    status=ProposalStatus.PROPOSED,
                    payload={"kind": kind.code},
                )
            )
            await db.commit()

    response = await async_client.post(
        f"/api/v1/chat/sessions/{session_id}/persona",
        json={"persona_id": persona["id"]},
        headers=headers,
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "pending_hitl"


@pytest.mark.asyncio
async def test_deleted_and_archived_personas_are_refused(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    deleted = await _create_persona(async_client, headers)
    archived = await _create_persona(async_client, headers)
    session_id = await _new_session(user, "Unavailable")

    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            service = PersonaService(db)
            row = await service.get_visible(
                uuid.UUID(deleted["id"]), tenant_id=user.tenant_id, user_id=user.id
            )
            assert row is not None
            await service.archive(row, actor_id=user.id, tombstone=True)
            row = await service.get_visible(
                uuid.UUID(archived["id"]), tenant_id=user.tenant_id, user_id=user.id
            )
            assert row is not None
            await service.archive(row, actor_id=user.id)

    deleted_response = await async_client.post(
        f"/api/v1/chat/sessions/{session_id}/persona",
        json={"persona_id": deleted["id"]},
        headers=headers,
    )
    assert deleted_response.status_code == 409, deleted_response.text
    assert deleted_response.json()["detail"]["code"] == "persona_unavailable"

    archived_response = await async_client.post(
        f"/api/v1/chat/sessions/{session_id}/persona",
        json={"persona_id": archived["id"]},
        headers=headers,
    )
    assert archived_response.status_code == 409, archived_response.text
    assert archived_response.json()["detail"]["code"] == "persona_forbidden"


@pytest.mark.asyncio
async def test_regenerate_reuses_the_original_turn_snapshot(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    original = await _create_persona(async_client, headers, "Original")
    replacement = await _create_persona(async_client, headers, "Replacement")
    session_id = await _new_session(user, "Regenerate")

    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            service = ChatSessionService(db)
            user_message = await service.save_message(
                session_id=session_id,
                role="user",
                content={"text": "Explain the trend."},
                owner_user_id=user.id,
            )
            session = await service.get_owned_session(
                session_id, user.id, user.tenant_id
            )
            assert session is not None
            session.persona_id = uuid.UUID(original["id"])
            await db.commit()
            snapshot = await resolve_turn_persona(
                db, session=session, tenant_id=user.tenant_id, user_id=user.id
            )
            assert str(snapshot.persona_id) == original["id"]
            assistant = await service.save_message(
                session_id=session_id,
                role="assistant",
                content={"text": "Answer."},
                parent_id=user_message.id,
            )
            assistant.metadata_json = {"persona": snapshot.to_metadata()}
            session.persona_id = uuid.UUID(replacement["id"])
            await db.commit()

            snapshot_message = await service.turn_snapshot_message(user_message)
            assert snapshot_message is not None
            resolved = await AIAssistanceService(db)._resolve_persona(
                session=session,
                tenant_id=user.tenant_id,
                user_id=user.id,
                context={},
                metadata_json=snapshot_message.metadata_json,
            )
            assert resolved is not None
            assert str(resolved.persona_id) == original["id"]
            assert resolved.version_id == snapshot.version_id


@pytest.mark.asyncio
async def test_switch_is_idempotent_and_alias_still_answers(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    persona = await _create_persona(async_client, headers)
    session_id = await _new_session(user, "Idempotent switch")
    first = await async_client.post(
        f"/api/v1/chat/sessions/{session_id}/persona",
        json={"persona_id": persona["id"], "locale": "en"},
        headers=headers,
    )
    assert first.status_code == 200, first.text
    second = await async_client.post(
        f"/api/v1/chat/sessions/{session_id}/persona",
        json={"persona_id": persona["id"], "locale": "en"},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    assert second.json()["persona_id"] == persona["id"]
    assert second.json()["persona_locale"] == "en"

    # One explicit alias-coverage test for the deprecated /ai-assistance route.
    alias = await async_client.post(
        f"/api/v1/ai-assistance/sessions/{session_id}/persona",
        json={"persona_id": persona["id"], "locale": "en"},
        headers=headers,
    )
    assert alias.status_code == 200, alias.text
    assert alias.json()["persona_id"] == persona["id"]
