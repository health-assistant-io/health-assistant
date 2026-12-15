"""Plan 247 §1 backend hardening regression tests.

Covers DTO caps/validation, tag/media PHI gates, transactional duplicate,
admin draft staging/publish/discard/restore, default_locale, skill-pack
validation, bootstrap pinned recovery, persona_name attribution, default
lifecycle, switched SYSTEM_ADMIN read-only rule and audit redaction.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.ai.personas.resolve import PersonaUnavailable, resolve_turn_persona
from app.ai.personas.service import PersonaError, PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.enums import Role
from app.models.persona_model import AIPersona
from app.models.skill_pack_model import AISkillPack, AISkillPackVersion
from app.services.audit.audit_service import AuditWriteError
from app.services.audit.redaction import REDACTED, redact_value
from app.services.chat.chat_session_service import ChatSessionService
from tests._auth_helpers import (
    auth_headers,
    create_tenant,
    create_user,
    make_user_headers,
)
from tests._persona_media import data_url as _media_url
from tests._persona_media import decode_data_url


@pytest.fixture
async def tolerant_client():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def _name(prefix: str = "Persona") -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


async def _tenant_admin(tenant_id: UUID | None = None, *, step_up: bool = True):
    tenant_id = tenant_id or await create_tenant("Hardening Tenant")
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin, step_up=step_up)
    return tenant_id, admin, headers


async def _seed_pack(
    *,
    scope: str = "system",
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    key: str = "triage",
    pack_status: str = "published",
    published: bool = True,
) -> tuple[UUID, UUID]:
    pack_id = uuid.uuid4()
    version_id = uuid.uuid4()
    if scope == "system":
        ctx = tenant_context.system_scope("test")
    elif scope == "tenant":
        ctx = tenant_context.tenant_scope(tenant_id)
    else:
        ctx = tenant_context.user_scope(tenant_id, user_id)
    with ctx:
        async with AsyncSessionLocal() as db:
            db.add(
                AISkillPack(
                    id=pack_id,
                    key=key,
                    scope=scope,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    name=f"Pack {key}",
                    name_normalized=f"pack {key}",
                    description="test pack",
                    status=pack_status,
                )
            )
            db.add(
                AISkillPackVersion(
                    id=version_id,
                    pack_id=pack_id,
                    version=1,
                    instructions_template="Do triage.",
                    content_hash="h",
                    activation="off",
                    capabilities=["triage"],
                    published_at=datetime.now(UTC) if published else None,
                )
            )
            await db.commit()
    return pack_id, version_id


def test_seed_identity_values_match_the_contract_vocabulary():
    from app.ai.personas.builtins import BUILTIN_PERSONAS
    from app.models.persona_model import ACCENT_VALUES, ICON_VALUES

    for spec in BUILTIN_PERSONAS:
        assert spec["icon"] in ICON_VALUES
        assert spec["accent"] in ACCENT_VALUES
    assert "book-open" in ICON_VALUES


@pytest.mark.asyncio
async def test_locale_clients_cannot_set_source_or_reviewed_fields(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    created = await async_client.post(
        "/api/v1/personas", json={"name": _name()}, headers=headers
    )
    persona_id = created.json()["id"]
    rejected = await async_client.put(
        f"/api/v1/personas/{persona_id}/locales",
        json={
            "locales": [
                {
                    "locale": "el",
                    "name": "Βοηθός",
                    "source": "machine",
                    "reviewed_by": str(uuid.uuid4()),
                }
            ]
        },
        headers=headers,
    )
    assert rejected.status_code == 422, rejected.text
    accepted = await async_client.put(
        f"/api/v1/personas/{persona_id}/locales",
        json={"locales": [{"locale": "el", "name": "Βοηθός"}]},
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    row = accepted.json()[0]
    assert row["source"] == "authored"
    assert row["reviewed_by"] is None
    assert row["reviewed_at"] is None
    assert row["source_hash"]


# ---------------------------------------------------------------------------
# DTO / schema caps and update payload contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dto_caps_and_enums_are_422(async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER)
    cases = [
        {"name": "x" * 41},
        {"name": _name(), "description": "d" * 121},
        {"name": _name(), "icon": "not-a-contract-icon"},
        {"name": _name(), "accent": "not-a-contract-accent"},
        {"name": _name(), "prompt_template": "p" * 8193},
        {"name": _name(), "response_language": "en--US"},
        {"name": _name(), "response_language": "x" * 36},
        {"name": _name(), "default_locale": "e"},
        {"name": _name(), "default_locale": "en--US"},
        {"name": _name(), "language_notes": "n" * 501},
        {"name": _name(), "tags": [{"label": f"Tag {i}"} for i in range(9)]},
        {"name": _name(), "tags": [{"label": "l" * 33}]},
        {"name": _name(), "tags": [{"label": "ok", "icon": "i" * 17}]},
        {"name": _name(), "tags": [{"label": "ok", "image_url": "x" * 80001}]},
        {"name": _name(), "avatar": {"data_url": "x" * 200001}},
        {"name": _name(), "locale_variants": [{"locale": "en--US", "name": "N"}]},
        {"name": _name(), "locale_variants": [{"locale": "en", "name": "N" * 41}]},
        {
            "name": _name(),
            "locale_variants": [
                {"locale": "en", "name": "Ok", "description": "d" * 121}
            ],
        },
        {
            "name": _name(),
            "locale_variants": [
                {"locale": "en", "name": "A"},
                {"locale": "EN", "name": "B"},
            ],
        },
        {
            "name": _name(),
            "skill_defaults": [
                {"skill_key": "triage", "activation": "always"},
                {"skill_key": "TRIAGE", "activation": "off"},
            ],
        },
        {"name": _name(), "generation_config": {"max_tokens": 65537}},
        {"name": _name(), "generation_config": {"stop": ["x" * 65]}},
        {"name": _name(), "generation_config": {"stop": [""]}},
        {"name": _name(), "generation_config": {"stop": ["a", "b", "c", "d", "e"]}},
    ]
    for body in cases:
        response = await async_client.post("/api/v1/personas", json=body, headers=headers)
        assert response.status_code == 422, (body, response.text)

    # Duplicate JSON keys (e.g. repeated tool rules) answer typed 422, not 500.
    raw = json.dumps(
        {
            "name": _name(),
            "tool_rules": {"search_catalogs": "allow"},
        }
    )
    raw = raw.replace(
        '"tool_rules": {"search_catalogs": "allow"}',
        '"tool_rules": {"search_catalogs": "allow", "search_catalogs": "deny"}',
    )
    duplicate = await async_client.post(
        "/api/v1/personas",
        content=raw,
        headers={**headers, "Content-Type": "application/json"},
    )
    assert duplicate.status_code == 422, duplicate.text
    assert duplicate.json()["detail"]["code"] == "duplicate_json_key"


@pytest.mark.asyncio
async def test_patch_accepts_exact_frontend_payload_and_engine_is_server_assigned(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    create_payload = {
        "name": _name(),
        "description": "Frontend shape",
        "icon": "sparkles",
        "accent": "ai",
        "prompt_template": "Be concise.",
        "response_language": "auto",
        "language_notes": "",
        "template_engine": "restricted",
        "phi_attestation": True,
    }
    created = await async_client.post(
        "/api/v1/personas", json=create_payload, headers=headers
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]

    # The current editor sends the same payload (incl. template_engine) on PATCH.
    update_payload = {**create_payload, "description": "Updated from editor"}
    patched = await async_client.patch(
        f"/api/v1/personas/{persona_id}", json=update_payload, headers=headers
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["description"] == "Updated from editor"
    assert patched.json()["current_version"]["template_engine"] == "restricted"

    bad_engine = await async_client.patch(
        f"/api/v1/personas/{persona_id}",
        json={"template_engine": "jinja_sandboxed"},
        headers=headers,
    )
    assert bad_engine.status_code == 422, bad_engine.text
    assert bad_engine.json()["detail"]["code"] == "unsupported_engine"


@pytest.mark.asyncio
async def test_name_whitespace_invalid_and_slug_is_deterministic(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    blank = await async_client.post(
        "/api/v1/personas", json={"name": "   "}, headers=headers
    )
    assert blank.status_code == 422, blank.text
    assert blank.json()["detail"]["code"] == "name_invalid"

    name = "  Café   Helper  "
    first = await async_client.post(
        "/api/v1/personas", json={"name": name}, headers=headers
    )
    assert first.status_code == 201, first.text
    assert first.json()["name"] == "Café Helper"
    assert first.json()["key"] == "cafe-helper"
    assert len(first.json()["key"]) <= 64


# ---------------------------------------------------------------------------
# PHI gate: tags and media attestation
# ---------------------------------------------------------------------------


def test_tag_phi_is_scanned_without_echoing_text():
    from app.ai.personas.phi import scan_persona_payload

    verdict = scan_persona_payload(
        name="Helper",
        tags=[
            {"label": "Patient MRN 1234567", "icon": "heart"},
            {"label": "Clean", "icon": "jane.doe@example.org"},
        ],
    )
    assert verdict.blocked
    assert "tags[0].label" in verdict.field_names
    assert "tags[1].icon" in verdict.field_names
    payload = str(verdict.as_dict())
    assert "1234567" not in payload
    assert "jane.doe" not in payload


@pytest.mark.asyncio
async def test_tag_and_media_phi_policy_and_audit_redaction(
    personas_on, persona_scope
):
    tenant_id, user = persona_scope
    mrn_tag = [{"label": "Patient MRN 1234567", "icon": "heart"}]
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            with pytest.raises(PersonaError) as exc:
                await svc.create(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                    name=_name("TagPhi"),
                    tags=mrn_tag,
                )
            assert exc.value.code == "phi_attestation_required"
            assert "1234567" not in str(exc.value.fields)

            saved = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name=_name("TagPhiOk"),
                tags=mrn_tag,
                phi_attestation=True,
            )
            assert saved.id is not None

            # Avatar/tag images need explicit attestation (pixels are not
            # text-scannable); the audit carries hashes/field names only.
            with pytest.raises(PersonaError) as media_exc:
                await svc.create(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                    name=_name("Media"),
                    avatar={"data_url": _media_url("jpeg", exif=True)},
                )
            assert media_exc.value.code == "phi_attestation_required"

            saved_media = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name=_name("MediaOk"),
                avatar={"data_url": _media_url("jpeg", exif=True)},
                phi_attestation=True,
            )
            # EXIF/GPS is stripped by canonical re-encode.
            raw = decode_data_url(saved_media.avatar["data_url"])
            assert b"SyntheticCamera" not in raw
            assert b"SyntheticModel" not in raw

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            with pytest.raises(PersonaError) as tenant_exc:
                await svc.create(
                    scope="tenant",
                    tenant_id=tenant_id,
                    user_id=None,
                    actor_id=user.id,
                    name=_name("TenantTagPhi"),
                    tags=mrn_tag,
                    phi_attestation=True,
                )
            assert tenant_exc.value.code == "phi_detected"

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(AuditEvent))).scalars().all()
            assert any(row.action == "persona.phi_attested" for row in rows)
            for row in rows:
                assert "1234567" not in str(row.new_value)
                assert "SyntheticCamera" not in str(row.new_value)


# ---------------------------------------------------------------------------
# Duplicate transaction / audit failure / copy fidelity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_duplicate_audit_failure_rolls_back_everything(
    personas_on, persona_scope, monkeypatch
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
                name=_name("DupSource"),
                prompt_template="source overlay",
            )
            source_id = source.id
            import app.services.audit.audit_service as audit_module

            async def _boom(*args, **kwargs):
                raise RuntimeError("audit chain unavailable")

            monkeypatch.setattr(audit_module, "_chain_append", _boom)
            with pytest.raises(AuditWriteError):
                await svc.duplicate(
                    source,
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                )
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            copies = (
                await db.execute(
                    select(AIPersona).where(
                        AIPersona.forked_from_id == source_id,
                        AIPersona.deleted_at.is_(None),
                    )
                )
            ).scalars().all()
            assert copies == []


@pytest.mark.asyncio
async def test_duplicate_copies_content_skills_locales_generation_media(
    personas_on, persona_scope
):
    tenant_id, user = persona_scope
    _pack_id, version_id = await _seed_pack(
        scope="user", tenant_id=tenant_id, user_id=user.id, key="triage"
    )
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            source = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Duplicate source",
                description="desc",
                prompt_template="v1",
                default_locale="el",
                response_language="el",
                language_notes="notes",
                locale_variants=[
                    {"locale": "el", "name": "Ελληνικά", "description": "Περιγραφή"}
                ],
                skill_defaults=[
                    {
                        "skill_key": "triage",
                        "activation": "always",
                        "skill_version_id": version_id,
                    }
                ],
                generation_config={"temperature": 0.2, "max_tokens": 256},
                tool_rules={"search_catalogs": "allow"},
                avatar={"data_url": _media_url("png")},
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
            assert dropped == []
            assert copy.forked_from_id == source.id
            assert copy.avatar == source.avatar
            assert copy.tags == source.tags
            version = (
                await db.execute(
                    select(AIPersona).where(AIPersona.id == copy.id)
                )
            ).scalars().first()
            assert version is not None
            latest = (await svc.list_versions(copy.id))[0]
            assert latest.prompt_template == "v1"
            assert latest.default_locale == "el"
            assert latest.generation_config == {"temperature": 0.2, "max_tokens": 256}
            skills = await svc._version_assets(latest)
            assert skills[1][0]["skill_key"] == "triage"
            assert skills[2][0]["locale"] == "el"
            assert latest.identity["avatar"] == copy.avatar


# ---------------------------------------------------------------------------
# Draft staging: identity/media/locales, publish CAS, discard, restore
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_draft_identity_locales_publish_discard_and_restore(
    personas_on, async_client: AsyncClient
):
    tenant_id, admin, admin_headers = await _tenant_admin()
    tenant_user = await create_user(role=Role.USER, tenant_id=tenant_id)
    user_headers = await auth_headers(tenant_user)
    avatar_url = _media_url("png")
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": "Published name",
            "description": "Published description",
            "prompt_template": "v1 prompt",
            "locale_variants": [
                {"locale": "el", "name": "Δημοσιευμένο", "description": "π"}
            ],
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    v1_id = created.json()["current_version"]["id"]
    published_v1 = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish",
        json={"expected_hash": created.json()["current_version"]["content_hash"]},
        headers=admin_headers,
    )
    assert published_v1.status_code == 200, published_v1.text

    patched = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={
            "name": "Draft name",
            "description": "Draft description",
            "icon": "compass",
            "accent": "ai",
            "avatar": {"data_url": avatar_url},
            "tags": [{"label": "Cardiology", "icon": "heart"}],
            "prompt_template": "v2 prompt",
            "default_locale": "el",
            "response_language": "el",
            "language_notes": "draft notes",
            "locale_variants": [
                {"locale": "el", "name": "Πρόχειρο", "description": "δ"}
            ],
            "generation_config": {"temperature": 0.3, "max_tokens": 512},
            "template_engine": "restricted",
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["name"] == "Draft name"
    assert body["has_draft"] is True
    assert body["draft_revision"] == 1
    assert body["current_version"]["default_locale"] == "el"
    assert body["draft_hash"] == body["current_version"]["content_hash"]

    # User-visible surfaces keep published identity/content/locales.
    user_detail = await async_client.get(
        f"/api/v1/personas/{persona_id}", headers=user_headers
    )
    assert user_detail.status_code == 200, user_detail.text
    assert user_detail.json()["name"] == "Published name"
    assert user_detail.json()["avatar"] is None
    assert user_detail.json()["current_version"]["version"] == 1
    assert user_detail.json()["has_draft"] is False
    user_locales = await async_client.get(
        f"/api/v1/personas/{persona_id}/locales", headers=user_headers
    )
    assert [row["name"] for row in user_locales.json()] == ["Δημοσιευμένο"]
    admin_locales = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}/locales",
        headers=admin_headers,
    )
    assert admin_locales.status_code == 200
    assert admin_locales.json()[0]["name"] == "Πρόχειρο"
    assert admin_locales.json()[0]["status"] == "draft"
    old_locales = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}/locales",
        params={"version_id": v1_id},
        headers=admin_headers,
    )
    assert old_locales.json()[0]["name"] == "Δημοσιευμένο"

    reviewed = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/locales/el/review",
        json={"reviewed": True},
        headers=admin_headers,
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["reviewed_by"] == str(admin.id)
    assert reviewed.json()["reviewed_at"] is not None

    # Consecutive draft update carries forward omitted content/locales/skills.
    second = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={"name": "Draft name 2", "expected_draft_revision": 1},
        headers=admin_headers,
    )
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["draft_revision"] == 2
    assert second_body["current_version"]["prompt_template"] == "v2 prompt"
    assert second_body["current_version"]["default_locale"] == "el"
    assert second_body["current_version"]["generation_config"] == {
        "temperature": 0.3,
        "max_tokens": 512,
    }
    assert second_body["avatar"] is not None
    assert second_body["tags"] == [{"label": "Cardiology", "icon": "heart"}]

    published_v2 = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish",
        json={
            "expected_hash": second_body["current_version"]["content_hash"],
            "expected_revision": 2,
        },
        headers=admin_headers,
    )
    assert published_v2.status_code == 200, published_v2.text
    assert published_v2.json()["version"] == 3
    assert published_v2.json()["published_at"] is not None
    detail = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}", headers=admin_headers
    )
    assert detail.json()["has_draft"] is False
    assert detail.json()["name"] == "Draft name 2"
    user_after = await async_client.get(
        f"/api/v1/personas/{persona_id}", headers=user_headers
    )
    assert user_after.json()["name"] == "Draft name 2"
    assert user_after.json()["current_version"]["version"] == 3
    locales_after = await async_client.get(
        f"/api/v1/personas/{persona_id}/locales", headers=user_headers
    )
    assert locales_after.json()[0]["status"] == "published"
    assert locales_after.json()[0]["reviewed_by"] == str(admin.id)

    diff = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}/diff",
        params={"from_version": v1_id},
        headers=admin_headers,
    )
    assert diff.status_code == 200, diff.text
    changed = diff.json()["changed"]
    assert {"name", "description", "avatar", "tags", "locales", "default_locale"} <= set(
        changed
    )

    # Discard clears a staged draft and reverts the admin view.
    staged = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={"name": "Discard me"},
        headers=admin_headers,
    )
    assert staged.status_code == 200 and staged.json()["has_draft"] is True
    discarded = await async_client.delete(
        f"/api/v1/admin/personas/{persona_id}/draft", headers=admin_headers
    )
    assert discarded.status_code == 200, discarded.text
    assert discarded.json()["has_draft"] is False
    assert discarded.json()["name"] == "Draft name 2"

    # Restore promotes a new published version with the old identity/media.
    restored = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/restore",
        json={"version_id": v1_id},
        headers=admin_headers,
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["version"] == 4
    restored_detail = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}", headers=admin_headers
    )
    assert restored_detail.json()["name"] == "Published name"
    assert restored_detail.json()["avatar"] is None
    assert restored_detail.json()["status"] == "published"


@pytest.mark.asyncio
async def test_draft_conflict_two_admin_race_and_publish_cas(
    personas_on, async_client: AsyncClient
):
    tenant_id, _admin_a, headers_a = await _tenant_admin()
    admin_b = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers_b = await auth_headers(admin_b, step_up=True)
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": "Race persona", "prompt_template": "v1"},
        headers=headers_a,
    )
    persona_id = created.json()["id"]
    await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=headers_a
    )

    first = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={"description": "admin A edit", "expected_draft_revision": 0},
        headers=headers_a,
    )
    assert first.status_code == 200, first.text
    assert first.json()["draft_revision"] == 1

    conflict = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={"description": "stale admin B edit", "expected_draft_revision": 0},
        headers=headers_b,
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "draft_conflict"

    stale_publish = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish",
        json={"expected_revision": 0},
        headers=headers_b,
    )
    assert stale_publish.status_code == 409, stale_publish.text
    assert stale_publish.json()["detail"]["code"] == "draft_conflict"

    # B can still read the draft and create the next revision explicitly.
    detail = await async_client.get(
        f"/api/v1/admin/personas/{persona_id}", headers=headers_b
    )
    assert detail.json()["has_draft"] is True
    assert detail.json()["draft_revision"] == 1
    second = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={"description": "admin B edit", "expected_draft_revision": 1},
        headers=headers_b,
    )
    assert second.status_code == 200, second.text
    assert second.json()["draft_revision"] == 2


@pytest.mark.asyncio
async def test_default_locale_round_trip(personas_on, async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER)
    created = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "default_locale": "el"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    assert created.json()["default_locale"] == "el"
    assert created.json()["current_version"]["default_locale"] == "el"
    patched = await async_client.patch(
        f"/api/v1/personas/{created.json()['id']}",
        json={"default_locale": "fr"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["default_locale"] == "fr"
    assert patched.json()["current_version"]["default_locale"] == "fr"


# ---------------------------------------------------------------------------
# Skill-pack validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_skill_defaults_validate_visible_published_packs(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    _pack, system_version = await _seed_pack(scope="system", key="hardentriage")
    other_tenant = await create_tenant("Foreign Skills")
    _foreign_pack, foreign_version = await _seed_pack(
        scope="tenant", tenant_id=other_tenant, key="foreignpack"
    )
    _draft_pack, draft_version = await _seed_pack(
        scope="tenant", tenant_id=user.tenant_id, key="draftpack", pack_status="draft"
    )
    _unpub_pack, unpublished_version = await _seed_pack(
        scope="tenant", tenant_id=user.tenant_id, key="unpubpack", published=False
    )

    for skill_key, version_id, expected_code in (
        ("foreignpack", foreign_version, "skill_unavailable"),
        ("draftpack", draft_version, "skill_unavailable"),
        ("unpubpack", unpublished_version, "skill_unavailable"),
    ):
        response = await async_client.post(
            "/api/v1/personas",
            json={
                "name": _name(),
                "skill_defaults": [
                    {
                        "skill_key": skill_key,
                        "activation": "always",
                        "skill_version_id": str(version_id),
                    }
                ],
            },
            headers=headers,
        )
        assert response.status_code == 422, (version_id, response.text)
        assert response.json()["detail"]["code"] == expected_code

    mismatch = await async_client.post(
        "/api/v1/personas",
        json={
            "name": _name(),
            "skill_defaults": [
                {
                    "skill_key": "other",
                    "activation": "always",
                    "skill_version_id": str(system_version),
                }
            ],
        },
        headers=headers,
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["detail"]["code"] == "skill_unavailable"

    valid = await async_client.post(
        "/api/v1/personas",
        json={
            "name": _name(),
            "skill_defaults": [
                {
                    "skill_key": "hardentriage",
                    "activation": "always",
                    "skill_version_id": str(system_version),
                }
            ],
        },
        headers=headers,
    )
    assert valid.status_code == 201, valid.text


# ---------------------------------------------------------------------------
# Bootstrap pinned recovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bootstrap_pinned_tombstoned_persona_is_explicit(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    created = await async_client.post(
        "/api/v1/personas",
        json={"name": _name("Pinned"), "prompt_template": "Be brief."},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            session = await ChatSessionService(db).create_session(
                user_id=user.id,
                tenant_id=user.tenant_id,
                title="Pinned",
                persona_id=UUID(persona_id),
            )
            session_id = session.id
    response = await async_client.get(
        "/api/v1/personas/bootstrap",
        params={"session_id": str(session_id)},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["pinned"]["persona_id"] == persona_id
    assert response.json()["pinned_unavailable"] is False

    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            row = await svc.get_visible(
                UUID(persona_id), tenant_id=user.tenant_id, user_id=user.id
            )
            assert row is not None
            await svc.archive(row, actor_id=user.id, tombstone=True)

    after = await async_client.get(
        "/api/v1/personas/bootstrap",
        params={"session_id": str(session_id)},
        headers=headers,
    )
    assert after.status_code == 200, after.text
    payload = after.json()
    assert payload["pinned"] is None
    assert payload["pinned_unavailable"] is True
    assert payload["pinned_persona_id"] == persona_id
    assert payload["pinned_status"] == "deleted"

    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            with pytest.raises(PersonaUnavailable):
                await resolve_turn_persona(
                    db,
                    session=SimpleNamespace(
                        id=session_id,
                        persona_id=UUID(persona_id),
                        persona_locale=None,
                    ),
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                    enabled=True,
                )


@pytest.mark.asyncio
async def test_bootstrap_pinned_inaccessible_persona_is_unavailable(
    personas_on, async_client: AsyncClient
):
    owner, owner_headers = await make_user_headers(role=Role.USER)
    other = await create_user(role=Role.USER, tenant_id=owner.tenant_id)
    other_headers = await auth_headers(other)
    foreign = await async_client.post(
        "/api/v1/personas",
        json={"name": _name("Foreign")},
        headers=other_headers,
    )
    assert foreign.status_code == 201, foreign.text
    with tenant_context.user_scope(owner.tenant_id, owner.id):
        async with AsyncSessionLocal() as db:
            session = await ChatSessionService(db).create_session(
                user_id=owner.id,
                tenant_id=owner.tenant_id,
                title="Foreign pinned",
                persona_id=UUID(foreign.json()["id"]),
            )
            session_id = session.id
    response = await async_client.get(
        "/api/v1/personas/bootstrap",
        params={"session_id": str(session_id)},
        headers=owner_headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["pinned"] is None
    assert payload["pinned_unavailable"] is True
    assert payload["pinned_status"] == "unavailable"


# ---------------------------------------------------------------------------
# Real persona_name attribution on a saved turn -> message list
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_saved_turn_metadata_has_persona_name_on_message_list(
    personas_on, async_client: AsyncClient
):
    from app.ai.personas.compose import write_turn_snapshot

    user, headers = await make_user_headers(role=Role.USER)
    created = await async_client.post(
        "/api/v1/personas",
        json={"name": "Attributed helper", "prompt_template": "Be exact."},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    persona_id = UUID(created.json()["id"])
    with tenant_context.user_scope(user.tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            chat = ChatSessionService(db)
            session = await chat.create_session(
                user_id=user.id,
                tenant_id=user.tenant_id,
                title="Attribution",
                persona_id=persona_id,
            )
            await chat.save_message(
                session_id=session.id,
                role="user",
                content={"text": "hello"},
                owner_user_id=user.id,
            )
            snapshot = await resolve_turn_persona(
                db,
                session=session,
                tenant_id=user.tenant_id,
                user_id=user.id,
                enabled=True,
            )
            assert snapshot.persona_name == "Attributed helper"
            assistant = await chat.save_message(
                session_id=session.id,
                role="assistant",
                content={"text": "answer"},
                owner_user_id=user.id,
            )
            await write_turn_snapshot(db, assistant, snapshot)
            session_id = session.id
    response = await async_client.get(
        f"/api/v1/chat/sessions/{session_id}/messages", headers=headers
    )
    assert response.status_code == 200, response.text
    rows = response.json()
    assistant_row = next(row for row in rows if row["role"] == "assistant")
    persona_meta = assistant_row["metadata_json"]["persona"]
    assert persona_meta["persona_name"] == "Attributed helper"
    assert "prompt_template" not in persona_meta
    assert "Be exact." not in str(assistant_row["metadata_json"])


# ---------------------------------------------------------------------------
# Archived / stale defaults
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_archived_and_stale_defaults_are_ignored_and_rejected(
    personas_on, async_client: AsyncClient
):
    tenant_id, _admin, admin_headers = await _tenant_admin()
    org = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("OrgDefault"), "prompt_template": "org"},
        headers=admin_headers,
    )
    persona_id = org.json()["id"]
    await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=admin_headers
    )
    await async_client.put(
        "/api/v1/admin/personas/default",
        json={"persona_id": persona_id},
        headers=admin_headers,
    )
    await async_client.post(
        "/api/v1/admin/personas/default/lock",
        json={"locked": True},
        headers=admin_headers,
    )
    await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/archive", headers=admin_headers
    )

    user = await create_user(role=Role.USER, tenant_id=tenant_id)
    headers = await auth_headers(user)
    listing = await async_client.get("/api/v1/personas", headers=headers)
    assert persona_id not in {row["id"] for row in listing.json()}
    default = await async_client.get("/api/v1/personas/default", headers=headers)
    # The archived org default is skipped (falls back to the seeded system default).
    assert default.status_code == 200
    assert default.json()["persona_id"] != persona_id

    # Stale locked default does not block a user's own default.
    own = await async_client.post(
        "/api/v1/personas",
        json={"name": _name("OwnDefault")},
        headers=headers,
    )
    chosen = await async_client.put(
        "/api/v1/personas/default",
        json={"persona_id": own.json()["id"]},
        headers=headers,
    )
    assert chosen.status_code == 200, chosen.text

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            other_tenant_persona = await PersonaService(db).create(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                actor_id=user.id,
                name=_name("Unpublished"),
            )
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            with pytest.raises(PersonaError) as exc:
                await PersonaService(db).set_default(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    persona_id=other_tenant_persona.id,
                    actor_id=user.id,
                )
            assert exc.value.code == "persona_unavailable"


# ---------------------------------------------------------------------------
# Switched SYSTEM_ADMIN rule
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_switched_system_admin_is_read_only_for_tenant_persona_writes(
    async_client: AsyncClient,
):
    home = await create_tenant("Switch Home")
    target = await create_tenant("Switch Target")
    admin = await create_user(role=Role.SYSTEM_ADMIN, tenant_id=home)
    switched = await auth_headers(
        admin,
        extra_claims={
            "tenant_id": str(target),
            "original_tenant_id": str(home),
            "original_user_id": str(admin.id),
            "switched": True,
        },
        step_up=True,
    )
    # Read target tenant personas is allowed.
    listing = await async_client.get("/api/v1/admin/personas", headers=switched)
    assert listing.status_code == 200, listing.text
    # Tenant writes are a typed 403, not an RLS 500.
    create = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("SwitchedWrite")},
        headers=switched,
    )
    assert create.status_code == 403, create.text
    assert create.json()["detail"]["code"] == "switched_admin_read_only"

    # Home-tenant writes remain allowed for the non-switched admin context.
    home_admin_headers = await auth_headers(admin, step_up=True)
    home_create = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("HomeWrite")},
        headers=home_admin_headers,
    )
    assert home_create.status_code == 201, home_create.text


# ---------------------------------------------------------------------------
# Audit redaction
# ---------------------------------------------------------------------------


def test_audit_redaction_masks_persona_and_provider_payloads():
    payload = {
        "prompt_template": "secret prompt",
        "description": "secret description",
        "tags": [{"label": "Secret tag"}],
        "locale_variants": [{"locale": "el", "name": "Secret locale"}],
        "avatar": {"data_url": "data:image/png;base64,AAAA"},
        "provider_payload": {"raw": "provider text"},
        "changed": ["name"],
        "version": 3,
    }
    redacted = redact_value(payload)
    assert redacted["prompt_template"] == REDACTED
    assert redacted["description"] == REDACTED
    assert redacted["tags"] == REDACTED
    assert redacted["locale_variants"] == REDACTED
    assert redacted["avatar"] == REDACTED
    assert redacted["provider_payload"] == REDACTED
    assert redacted["changed"] == ["name"]
    assert redacted["version"] == 3
    assert "secret" not in str(redacted).lower()


# ---------------------------------------------------------------------------
# Audit same-transaction for update / restore / tool-policy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_update_restore_and_tool_policy_audit_failure_rolls_back(
    personas_on, tolerant_client: AsyncClient, monkeypatch
):
    _tenant_id, _admin, admin_headers = await _tenant_admin()
    created = await tolerant_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("AuditTx"), "prompt_template": "v1"},
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    await tolerant_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=admin_headers
    )
    v1_id = created.json()["current_version"]["id"]

    import app.services.audit.audit_service as audit_module

    async def _boom(*args, **kwargs):
        raise RuntimeError("audit chain unavailable")

    monkeypatch.setattr(audit_module, "_chain_append", _boom)
    failed_update = await tolerant_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={"description": "should roll back"},
        headers=admin_headers,
    )
    assert failed_update.status_code == 500
    failed_restore = await tolerant_client.post(
        f"/api/v1/admin/personas/{persona_id}/restore",
        json={"version_id": v1_id},
        headers=admin_headers,
    )
    assert failed_restore.status_code == 500
    failed_policy = await tolerant_client.put(
        "/api/v1/admin/personas/tool-policy",
        json={
            "allowlist_mode": "closed",
            "rules": [{"tool_key": "search_catalogs", "decision": "deny"}],
        },
        headers=admin_headers,
    )
    assert failed_policy.status_code == 500
    monkeypatch.undo()

    detail = await tolerant_client.get(
        f"/api/v1/admin/personas/{persona_id}", headers=admin_headers
    )
    assert detail.json()["description"] != "should roll back"
    assert detail.json()["has_draft"] is False
    policy = await tolerant_client.get(
        "/api/v1/admin/personas/tool-policy", headers=admin_headers
    )
    assert policy.json()["rules"] == []
