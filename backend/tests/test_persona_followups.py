"""Plan 89 health persona follow-ups.

Covers the six follow-ups: mixed-history metadata, first-message persona
pinning, publish change notes, admin duplicate, admin draft locale reads and
the visible skill-pack catalog.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.ai.assistance.service import AIAssistanceService
from app.ai.providers.service import AIProviderService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.chat_model import ChatSession
from app.models.enums import Role
from app.models.skill_pack_model import AISkillPack, AISkillPackVersion
from app.services.chat.chat_session_service import ChatSessionService
from tests._auth_helpers import auth_headers, create_tenant, create_user, make_user_headers


def _name(prefix: str = "Persona") -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


async def _tenant_admin():
    tenant_id = await create_tenant("Followup Tenant")
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    return tenant_id, admin, await auth_headers(admin, step_up=True)


async def _create_user_persona(client: AsyncClient, headers: dict, **overrides) -> dict:
    response = await client.post(
        "/api/v1/personas",
        json={
            "name": _name(),
            "prompt_template": "Be concise.",
            "phi_attestation": True,
            **overrides,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------------------
# 1. Mixed-history persona snapshot on the message list
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_message_list_returns_persona_metadata(personas_on, async_client: AsyncClient):
    user, headers = await make_user_headers(role=Role.USER)
    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            session = await ChatSessionService(db).create_session(
                user_id=user.id, tenant_id=user.tenant_id, title="History"
            )
            first = await ChatSessionService(db).save_message(
                session_id=session.id,
                role="assistant",
                content={"text": "old turn"},
                owner_user_id=user.id,
            )
            first.metadata_json = {
                "persona": {"persona_id": str(uuid.uuid4()), "persona_name": "Old persona"}
            }
            await db.commit()
            session_id = session.id

    response = await async_client.get(
        f"/api/v1/chat/sessions/{session_id}/messages", headers=headers
    )
    assert response.status_code == 200, response.text
    rows = response.json()
    assert rows[0]["metadata_json"]["persona"]["persona_name"] == "Old persona"


# ---------------------------------------------------------------------------
# 2. First-message persona
# ---------------------------------------------------------------------------


def _patch_stream(monkeypatch) -> dict:
    captured: dict = {}

    async def _fake_llm(self, task_type, tenant_id, user_id):
        return object()

    async def _fake_chat_stream(
        self,
        llm,
        user_input,
        context,
        tenant_id,
        user_id,
        images=None,
        branch=None,
        persona_id=None,
    ):
        captured["persona_id"] = persona_id
        yield 'data: {"event": "flow_finished"}\n\n'

    monkeypatch.setattr(AIProviderService, "get_llm", _fake_llm)
    monkeypatch.setattr(AIAssistanceService, "_chat_stream", _fake_chat_stream)
    return captured


@pytest.mark.asyncio
async def test_new_session_receives_the_first_message_persona(
    personas_on, async_client: AsyncClient, monkeypatch
):
    """Exercise the real ``_chat_stream`` auto-create path (only LLM/engine mocked)."""
    user, headers = await make_user_headers(role=Role.USER)
    persona = await _create_user_persona(async_client, headers)

    class _FakeLLM:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return type("R", (), {"content": "New chat"})()

    async def _fake_get_llm(self, task_type, tenant_id, user_id):
        return _FakeLLM()

    async def _fake_engine(*args, **kwargs):
        yield {"event": "delta", "text": "hello back"}
        yield {"event": "done", "reached_max": False}

    monkeypatch.setattr(AIProviderService, "get_llm", _fake_get_llm)
    monkeypatch.setattr(
        "app.ai.assistance.service.chat_engine_iter", _fake_engine
    )

    response = await async_client.post(
        "/api/v1/chat/stream",
        json={"task_type": "chat", "user_input": "hello", "persona_id": persona["id"]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert '"event": "session"' in response.text

    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            session = (
                await db.execute(
                    select(ChatSession)
                    .where(ChatSession.user_id == user.id)
                    .order_by(ChatSession.created_at.desc())
                    .limit(1)
                )
            ).scalars().first()
            assert session is not None
            assert session.persona_id == UUID(persona["id"])


@pytest.mark.asyncio
async def test_existing_session_is_not_switched_by_the_request(
    personas_on, async_client: AsyncClient, monkeypatch
):
    user, headers = await make_user_headers(role=Role.USER)
    persona = await _create_user_persona(async_client, headers)
    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            session = await ChatSessionService(db).create_session(
                user_id=user.id, tenant_id=user.tenant_id, title="Existing"
            )
            session_id = session.id
    captured = _patch_stream(monkeypatch)

    response = await async_client.post(
        "/api/v1/chat/stream",
        json={
            "task_type": "chat",
            "user_input": "hello",
            "persona_id": persona["id"],
            "context": {"session_id": str(session_id)},
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    # The explicit switch endpoint is the only path for an existing session.
    assert captured["persona_id"] is None


@pytest.mark.asyncio
async def test_draft_deleted_and_foreign_personas_are_refused(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    deleted = await _create_user_persona(async_client, headers)

    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            from app.ai.personas.service import PersonaService

            row = await PersonaService(db).get_visible(
                UUID(deleted["id"]), tenant_id=user.tenant_id, user_id=user.id
            )
            assert row is not None
            await PersonaService(db).archive(row, actor_id=user.id, tombstone=True)

    deleted_response = await async_client.post(
        "/api/v1/chat/stream",
        json={"task_type": "chat", "user_input": "hi", "persona_id": deleted["id"]},
        headers=headers,
    )
    assert deleted_response.status_code == 409, deleted_response.text
    assert deleted_response.json()["detail"]["code"] == "persona_unavailable"

    # A tenant-admin draft persona is visible but not published.
    tenant_id, _admin, admin_headers = await _tenant_admin()
    draft = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("Draft"), "prompt_template": "Draft overlay"},
        headers=admin_headers,
    )
    assert draft.status_code == 201, draft.text
    tenant_user = await create_user(role=Role.USER, tenant_id=tenant_id)
    tenant_headers = await auth_headers(tenant_user)
    draft_response = await async_client.post(
        "/api/v1/chat/stream",
        json={"task_type": "chat", "user_input": "hi", "persona_id": draft.json()["id"]},
        headers=tenant_headers,
    )
    assert draft_response.status_code == 409, draft_response.text
    assert draft_response.json()["detail"]["code"] == "persona_forbidden"

    # Another user's private persona is a hidden 404.
    _other, other_headers = await make_user_headers(role=Role.USER, tenant_id=tenant_id)
    foreign = await _create_user_persona(async_client, other_headers)
    foreign_response = await async_client.post(
        "/api/v1/chat/stream",
        json={"task_type": "chat", "user_input": "hi", "persona_id": foreign["id"]},
        headers=tenant_headers,
    )
    assert foreign_response.status_code == 404, foreign_response.text


# ---------------------------------------------------------------------------
# 3. Publish change note
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_publish_change_note_lands_in_the_audit_row(async_client: AsyncClient):
    _tenant_id, _admin, headers = await _tenant_admin()
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("Noted"), "prompt_template": "v1"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]

    published = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish",
        json={"change_note": "Clarified the handoff tone"},
        headers=headers,
    )
    assert published.status_code == 200, published.text

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.resource_type == "persona",
                    AuditEvent.resource_id == UUID(persona_id),
                    AuditEvent.action == "persona.publish",
                )
            )
        ).scalars().all()
    assert rows
    changed = rows[-1].new_value["changed"]
    assert "Clarified the handoff tone" in changed
    assert "published_at" in changed


# ---------------------------------------------------------------------------
# 4. Admin duplicate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tenant_admin_duplicate_within_scope(async_client: AsyncClient):
    from tests._persona_media import data_url as _media_url

    tenant_id, _admin, headers = await _tenant_admin()
    avatar = {"data_url": _media_url("png")}
    tags = [{"label": "Cardiology", "icon": "heart", "image_url": _media_url("webp")}]
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": _name("Source"),
            "prompt_template": "Source overlay",
            "avatar": avatar,
            "tags": tags,
            "phi_attestation": True,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    created_avatar = created.json()["avatar"]
    created_tags = created.json()["tags"]
    assert (
        await async_client.post(
            f"/api/v1/admin/personas/{persona_id}/publish", headers=headers
        )
    ).status_code == 200

    duplicated = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate",
        json={},
        headers=headers,
    )
    assert duplicated.status_code == 200, duplicated.text
    copy = duplicated.json()
    assert copy["scope"] == "tenant"
    assert copy["tenant_id"] == str(tenant_id)
    assert copy["user_id"] is None
    assert copy["forked_from_id"] == persona_id
    assert copy["avatar"] == created_avatar
    assert copy["tags"] == created_tags
    assert copy["has_draft"] is True
    assert copy["draft_revision"] == 1

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.action == "persona.duplicate",
                    AuditEvent.resource_id == UUID(copy["id"]),
                )
            )
        ).scalars().all()
    assert rows and rows[-1].new_value["scope"] == "tenant"


@pytest.mark.asyncio
async def test_system_admin_duplicate_within_scope(async_client: AsyncClient):
    admin = await create_user(role=Role.SYSTEM_ADMIN)
    headers = await auth_headers(admin, step_up=True)
    created = await async_client.post(
        "/api/v1/admin/system/personas",
        json={"name": _name("System"), "prompt_template": "System overlay"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    assert (
        await async_client.post(
            f"/api/v1/admin/system/personas/{persona_id}/publish", headers=headers
        )
    ).status_code == 200

    duplicated = await async_client.post(
        f"/api/v1/admin/system/personas/{persona_id}/duplicate",
        json={},
        headers=headers,
    )
    assert duplicated.status_code == 200, duplicated.text
    copy = duplicated.json()
    assert copy["scope"] == "system"
    assert copy["tenant_id"] is None
    assert copy["user_id"] is None


@pytest.mark.asyncio
async def test_admin_duplicate_foreign_hidden_and_non_admin_forbidden(
    async_client: AsyncClient,
):
    _tenant_id, _admin, headers = await _tenant_admin()
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("Hidden"), "prompt_template": "Hidden overlay"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]

    other_tenant = await create_tenant("Other Tenant")
    other_admin = await create_user(role=Role.ADMIN, tenant_id=other_tenant)
    other_headers = await auth_headers(other_admin, step_up=True)
    foreign = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate",
        json={},
        headers=other_headers,
    )
    assert foreign.status_code == 404, foreign.text

    plain_user = await create_user(role=Role.USER, tenant_id=_tenant_id)
    user_headers = await auth_headers(plain_user)
    forbidden = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate",
        json={},
        headers=user_headers,
    )
    assert forbidden.status_code == 403, forbidden.text


@pytest.mark.asyncio
async def test_admin_duplicate_names_stay_legal_and_unique(async_client: AsyncClient):
    _tenant_id, _admin, headers = await _tenant_admin()
    long_name = "Conflict " + "x" * 31
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": long_name, "prompt_template": "v1"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    await async_client.post(f"/api/v1/admin/personas/{persona_id}/publish", headers=headers)
    first = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate", json={}, headers=headers
    )
    assert first.status_code == 200, first.text
    assert len(first.json()["name"]) <= 40
    assert first.json()["name"].endswith("(copy)")

    second = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate", json={}, headers=headers
    )
    assert second.status_code == 200, second.text
    assert second.json()["name"] != first.json()["name"]
    assert len(second.json()["name"]) <= 40

    explicit = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate",
        json={"name": "Explicit Copy"},
        headers=headers,
    )
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["name"] == "Explicit Copy"
    duplicate_explicit = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate",
        json={"name": "Explicit Copy"},
        headers=headers,
    )
    assert duplicate_explicit.status_code == 409, duplicate_explicit.text
    assert duplicate_explicit.json()["detail"]["code"] == "duplicate_name"


# ---------------------------------------------------------------------------
# 5. Admin draft locale read
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_reads_a_specific_draft_version_locales(async_client: AsyncClient):
    _tenant_id, _admin, headers = await _tenant_admin()
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": _name("Locales"),
            "prompt_template": "v1",
            "locale_variants": [{"locale": "el", "name": "Βοηθός"}],
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    v1_id = created.json()["current_version"]["id"]

    patched = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={
            "prompt_template": "v2",
            "locale_variants": [{"locale": "de", "name": "Helfer"}],
        },
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    v2_id = patched.json()["current_version"]["id"]
    assert v2_id != v1_id

    v1_locales = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}/locales",
        params={"version_id": v1_id},
        headers=headers,
    )
    assert v1_locales.status_code == 200, v1_locales.text
    assert [row["locale"] for row in v1_locales.json()] == ["el"]

    v2_locales = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}/locales",
        headers=headers,
    )
    assert v2_locales.status_code == 200, v2_locales.text
    assert [row["locale"] for row in v2_locales.json()] == ["de"]

    # A version that belongs to a different persona is a hidden 404.
    other = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("Other"), "prompt_template": "x"},
        headers=headers,
    )
    assert other.status_code == 201, other.text
    wrong = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}/locales",
        params={"version_id": other.json()["current_version"]["id"]},
        headers=headers,
    )
    assert wrong.status_code == 404, wrong.text


@pytest.mark.asyncio
async def test_user_locales_path_is_unchanged(personas_on, async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER)
    created = await _create_user_persona(async_client, headers)
    response = await async_client.get(
        f"/api/v1/personas/{created['id']}/locales", headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json() == []


# ---------------------------------------------------------------------------
# 6. Skill-pack catalog
# ---------------------------------------------------------------------------


async def _seed_skill_pack(
    *,
    scope: str,
    tenant_id: UUID | None,
    user_id: UUID | None,
    published: bool = True,
    pack_status: str = "published",
    key: str | None = None,
) -> tuple[UUID, UUID]:
    pack_id = uuid.uuid4()
    version_id = uuid.uuid4()
    pack_key = key or f"pack-{pack_id.hex[:8]}"
    if scope == "system":
        ctx = tenant_context.system_scope()
    elif scope == "tenant":
        ctx = tenant_context.tenant_scope(tenant_id)
    else:
        ctx = tenant_context.user_scope(tenant_id, user_id)
    with ctx:
        async with AsyncSessionLocal() as db:
            db.add(
                AISkillPack(
                    id=pack_id,
                    key=pack_key,
                    scope=scope,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    name=f"Pack {pack_id.hex[:6]}",
                    name_normalized=f"pack {pack_id.hex[:8]}",
                    description="Test pack",
                    status=pack_status,
                )
            )
            db.add(
                AISkillPackVersion(
                    id=version_id,
                    pack_id=pack_id,
                    version=1,
                    instructions_template="Do the thing.",
                    content_hash="h",
                    activation="off",
                    capabilities=["triage"],
                    published_at=datetime.now(UTC) if published else None,
                )
            )
            await db.commit()
    return pack_id, version_id


@pytest.mark.asyncio
async def test_skill_catalog_is_published_and_visible_only(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    tenant_id = user.tenant_id
    other_tenant = await create_tenant("Foreign Skill Tenant")
    other_user = await create_user(role=Role.USER, tenant_id=tenant_id)

    _system_pack, system_version = await _seed_skill_pack(
        scope="system", tenant_id=None, user_id=None
    )
    _tenant_pack, tenant_version = await _seed_skill_pack(
        scope="tenant", tenant_id=tenant_id, user_id=None
    )
    _own_pack, own_version = await _seed_skill_pack(
        scope="user", tenant_id=tenant_id, user_id=user.id, key="triage"
    )
    # Not visible: foreign tenant, foreign user, a draft pack, and an
    # unpublished version of a published pack.
    excluded: set[str] = set()
    _pack, version = await _seed_skill_pack(
        scope="tenant", tenant_id=other_tenant, user_id=None
    )
    excluded.add(str(version))
    _pack, version = await _seed_skill_pack(
        scope="user", tenant_id=tenant_id, user_id=other_user.id
    )
    excluded.add(str(version))
    _pack, version = await _seed_skill_pack(
        scope="tenant", tenant_id=tenant_id, user_id=None, pack_status="draft"
    )
    excluded.add(str(version))
    _pack, version = await _seed_skill_pack(
        scope="tenant", tenant_id=tenant_id, user_id=None, published=False
    )
    excluded.add(str(version))

    response = await async_client.get("/api/v1/personas/skills/catalog", headers=headers)
    assert response.status_code == 200, response.text
    versions = {row["version"]["id"] for row in response.json()}
    assert {
        str(system_version),
        str(tenant_version),
        str(own_version),
    } <= versions
    assert versions & excluded == set()

    # Version pin round trip: choose a catalog version on a user persona.
    persona = await _create_user_persona(async_client, headers)
    pinned = await async_client.put(
        f"/api/v1/personas/{persona['id']}/skills",
        json={
            "skills": [
                {
                    "skill_key": "triage",
                    "activation": "always",
                    "skill_version_id": str(own_version),
                }
            ]
        },
        headers=headers,
    )
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()[0]["skill_version_id"] == str(own_version)

    reread = await async_client.get(
        f"/api/v1/personas/{persona['id']}/skills", headers=headers
    )
    assert reread.status_code == 200, reread.text
    assert reread.json()[0]["skill_version_id"] == str(own_version)


@pytest.mark.asyncio
async def test_admin_create_and_discard_keep_version_one_draft_consistent(
    personas_on, async_client: AsyncClient
):
    _tenant_id, _admin, headers = await _tenant_admin()
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("InitialDraft"), "prompt_template": "v1"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    assert created.json()["has_draft"] is True
    assert created.json()["draft_revision"] == 1
    assert created.json()["current_version"]["version"] == 1

    discarded = await async_client.delete(
        f"/api/v1/admin/personas/{persona_id}/draft", headers=headers
    )
    assert discarded.status_code == 200, discarded.text
    assert discarded.json()["has_draft"] is False
    assert discarded.json()["current_version"] is None

    patched = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={"description": "fresh draft"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["has_draft"] is True
    assert patched.json()["draft_revision"] == 1
    # No orphan version 2: the discarded version 1 was removed first.
    assert patched.json()["current_version"]["version"] == 1

    published = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=headers
    )
    assert published.status_code == 200, published.text
    assert published.json()["version"] == 1


@pytest.mark.asyncio
async def test_duplicate_suffix_follows_accept_language(async_client: AsyncClient):
    _tenant_id, _admin, headers = await _tenant_admin()
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("Localized"), "prompt_template": "v1"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=headers
    )
    greek_headers = {**headers, "Accept-Language": "el-GR,en;q=0.8"}
    first = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate",
        json={},
        headers=greek_headers,
    )
    assert first.status_code == 200, first.text
    assert first.json()["name"].endswith(" (αντίγραφο)")
    assert len(first.json()["name"]) <= 40
    second = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate",
        json={},
        headers=greek_headers,
    )
    assert second.status_code == 200, second.text
    assert second.json()["name"].endswith(" (αντίγραφο 2)")
    assert len(second.json()["name"]) <= 40


@pytest.mark.asyncio
async def test_replacing_stale_locked_default_clears_lock(async_client: AsyncClient):
    _tenant_id, _admin, headers = await _tenant_admin()
    first = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("StaleDefault"), "prompt_template": "v1"},
        headers=headers,
    )
    second = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("Replacement"), "prompt_template": "v1"},
        headers=headers,
    )
    assert first.status_code == 201 and second.status_code == 201
    first_id = first.json()["id"]
    second_id = second.json()["id"]
    for pid in (first_id, second_id):
        published = await async_client.post(
            f"/api/v1/admin/personas/{pid}/publish", headers=headers
        )
        assert published.status_code == 200, published.text
    await async_client.put(
        "/api/v1/admin/personas/default",
        json={"persona_id": first_id},
        headers=headers,
    )
    locked = await async_client.post(
        "/api/v1/admin/personas/default/lock",
        json={"locked": True},
        headers=headers,
    )
    assert locked.status_code == 200 and locked.json()["locked"] is True
    archived = await async_client.post(
        f"/api/v1/admin/personas/{first_id}/archive", headers=headers
    )
    assert archived.status_code == 200, archived.text

    replaced = await async_client.put(
        "/api/v1/admin/personas/default",
        json={"persona_id": second_id},
        headers=headers,
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["persona_id"] == second_id
    assert replaced.json()["locked"] is False
