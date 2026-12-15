"""Persona API surface (plan 87c T3 §4.8).

Covers the user round trip (create/read/update/tools/locales/skills/preview/
default/delete), the typed validation failures and the hidden-404 rule for a
foreign or private row. Admin, step-up and the switch have their own suites.
"""

from __future__ import annotations

import base64
import uuid

import pytest
from httpx import AsyncClient

from app.models.enums import Role
from tests._auth_helpers import auth_headers, create_user, make_user_headers
from tests._persona_media import data_url as _media_url
from tests._persona_media import decode_data_url, image_bytes


def _name(prefix: str = "Persona") -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def _data_url(mime: str, raw: bytes) -> str:
    return f"data:image/{mime};base64,{base64.b64encode(raw).decode()}"


PNG_URL = _media_url("png")
JPEG_URL = _media_url("jpeg")
WEBP_URL = _media_url("webp")



async def _create(client: AsyncClient, headers: dict, **overrides) -> dict:
    body = {
        "name": _name(),
        "description": "A test persona",
        "prompt_template": "Be concise and factual.",
        **overrides,
    }
    response = await client.post("/api/v1/personas", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_skill_pack(*, user_id=None) -> uuid.UUID:
    from datetime import UTC, datetime

    from app.core import tenant_context
    from app.core.database import AsyncSessionLocal
    from app.models.skill_pack_model import AISkillPack, AISkillPackVersion

    pack_id = uuid.uuid4()
    version_id = uuid.uuid4()
    with tenant_context.system_scope("test"):
        async with AsyncSessionLocal() as db:
            db.add(
                AISkillPack(
                    id=pack_id,
                    key="triage",
                    scope="system",
                    tenant_id=None,
                    user_id=None,
                    name="Triage pack",
                    name_normalized="triage pack",
                    description="test",
                    status="published",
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
                    published_at=datetime.now(UTC),
                )
            )
            await db.commit()
    return version_id


@pytest.mark.asyncio
async def test_user_persona_round_trip(personas_on, async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER)
    created = await _create(async_client, headers, phi_attestation=True)

    assert created["scope"] == "user"
    assert created["status"] == "published"
    assert created["current_version"]["version"] == 1
    assert created["current_version"]["prompt_template"] == "Be concise and factual."
    persona_id = created["id"]

    listing = await async_client.get("/api/v1/personas", headers=headers)
    assert listing.status_code == 200, listing.text
    assert persona_id in {row["id"] for row in listing.json()}

    detail = await async_client.get(f"/api/v1/personas/{persona_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["name"] == created["name"]

    patched = await async_client.patch(
        f"/api/v1/personas/{persona_id}",
        json={"description": "Updated description"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["description"] == "Updated description"
    assert patched.json()["current_version"]["version"] == 2

    tools = await async_client.get(f"/api/v1/personas/{persona_id}/tools", headers=headers)
    assert tools.status_code == 200, tools.text
    catalog = {row["tool_key"]: row for row in tools.json()["tools"]}
    assert catalog["ask_user"]["always_on"] is True
    assert catalog["ask_user"]["persona_selectable"] is False

    put_tools = await async_client.put(
        f"/api/v1/personas/{persona_id}/tools",
        json={"tool_rules": {"search_catalogs": "allow"}},
        headers=headers,
    )
    assert put_tools.status_code == 200, put_tools.text
    assert {"tool_key": "search_catalogs", "mode": "allow"} in put_tools.json()["rules"]

    put_locales = await async_client.put(
        f"/api/v1/personas/{persona_id}/locales",
        json={
            "locales": [
                {"locale": "el", "name": "Βοηθός", "description": "Ελληνικά"}
            ]
        },
        headers=headers,
    )
    assert put_locales.status_code == 200, put_locales.text
    assert put_locales.json()[0]["locale"] == "el"

    await _seed_skill_pack(user_id=None)
    put_skills = await async_client.put(
        f"/api/v1/personas/{persona_id}/skills",
        json={"skills": [{"skill_key": "triage", "activation": "always"}]},
        headers=headers,
    )
    assert put_skills.status_code == 200, put_skills.text
    assert put_skills.json()[0]["skill_key"] == "triage"

    preview = await async_client.post(
        f"/api/v1/personas/{persona_id}/preview",
        json={"values": {}},
        headers=headers,
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["rendered"]
    assert preview.json()["unknown_variables"] == []

    default = await async_client.put(
        "/api/v1/personas/default",
        json={"persona_id": persona_id},
        headers=headers,
    )
    assert default.status_code == 200, default.text
    assert default.json()["persona_id"] == persona_id

    deleted = await async_client.delete(f"/api/v1/personas/{persona_id}", headers=headers)
    assert deleted.status_code == 200, deleted.text
    gone = await async_client.get(f"/api/v1/personas/{persona_id}", headers=headers)
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_user_payload_cannot_supply_scope_or_owner(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    response = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "scope": "system"},
        headers=headers,
    )
    assert response.status_code == 422, response.text

    response = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "user_id": str(uuid.uuid4())},
        headers=headers,
    )
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_unavailable_tool_and_duplicate_name_are_typed(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    bad_tool = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "tool_rules": {"ask_user": "allow"}},
        headers=headers,
    )
    assert bad_tool.status_code == 422, bad_tool.text
    assert bad_tool.json()["detail"]["code"] == "tool_unavailable"

    created = await _create(async_client, headers, phi_attestation=True)
    duplicate = await async_client.post(
        "/api/v1/personas",
        json={"name": created["name"]},
        headers=headers,
    )
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"]["code"] == "duplicate_name"


@pytest.mark.asyncio
async def test_foreign_and_private_rows_are_hidden(personas_on, async_client: AsyncClient):
    owner = await create_user(role=Role.USER)
    other = await create_user(role=Role.USER, tenant_id=owner.tenant_id)
    owner_headers = await auth_headers(owner)
    other_headers = await auth_headers(other)

    created = await _create(async_client, owner_headers, phi_attestation=True)
    persona_id = created["id"]

    for method, path in (
        ("GET", f"/api/v1/personas/{persona_id}"),
        ("PATCH", f"/api/v1/personas/{persona_id}"),
        ("DELETE", f"/api/v1/personas/{persona_id}"),
    ):
        response = await async_client.request(
            method, path, json={"description": "nope"}, headers=other_headers
        )
        assert response.status_code == 404, (method, response.text)

    # A SYSTEM_ADMIN gets no support read through the user surface either.
    _admin, admin_headers = await make_user_headers(role=Role.SYSTEM_ADMIN)
    response = await async_client.get(
        f"/api/v1/personas/{persona_id}", headers=admin_headers
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_skill_activation_is_typed(async_client: AsyncClient):
    user = await create_user(role=Role.USER)
    headers = await auth_headers(user)
    created = await _create(async_client, headers, phi_attestation=True)
    response = await async_client.put(
        f"/api/v1/personas/{created['id']}/skills",
        json={"skills": [{"skill_key": "triage", "activation": "available"}]},
        headers=headers,
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "activation_unsupported"


@pytest.mark.asyncio
async def test_generation_config_is_bounded_and_unknown_keys_are_refused(
    personas_on, async_client: AsyncClient
):
    user = await create_user(role=Role.USER)
    headers = await auth_headers(user)
    unknown = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "generation_config": {"model": "gpt-4o"}},
        headers=headers,
    )
    assert unknown.status_code == 422, unknown.text

    bounded = await async_client.post(
        "/api/v1/personas",
        json={
            "name": _name(),
            "generation_config": {"temperature": 0.4, "top_p": 0.9, "max_tokens": 512},
        },
        headers=headers,
    )
    assert bounded.status_code == 201, bounded.text
    assert bounded.json()["current_version"]["generation_config"] == {
        "temperature": 0.4,
        "top_p": 0.9,
        "max_tokens": 512,
    }

    out_of_range = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "generation_config": {"temperature": 3.5}},
        headers=headers,
    )
    assert out_of_range.status_code == 422, out_of_range.text

    top_level = await async_client.post(
        "/api/v1/personas",
        json={"name": _name(), "api_key": "secret"},
        headers=headers,
    )
    assert top_level.status_code == 422, top_level.text


@pytest.mark.asyncio
async def test_bootstrap_returns_catalog_and_pin(personas_on, async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER)
    created = await _create(async_client, headers, phi_attestation=True)

    response = await async_client.get("/api/v1/personas/bootstrap", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["enabled"] is True
    assert created["id"] in {row["id"] for row in payload["personas"]}
    assert any(row["tool_key"] == "ask_user" for row in payload["tool_catalog"])
    assert payload["default"] is not None


@pytest.mark.asyncio
async def test_preview_rejects_unknown_template_variables(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    created = await _create(async_client, headers, phi_attestation=True)
    # A stored template is validated at save; an explicitly unknown preview
    # value is merged but still cannot widen the render allowlist.
    response = await async_client.post(
        f"/api/v1/personas/{created['id']}/preview",
        json={"values": {"env": {"SECRET": "x"}}},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert "SECRET" not in response.json()["rendered"]


@pytest.mark.asyncio
async def test_user_persona_avatar_and_tags_round_trip(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    created = await _create(
        async_client,
        headers,
        phi_attestation=True,
        avatar={"data_url": PNG_URL},
        tags=[
            {"label": "  Cardiology ", "icon": "  heart  ", "image_url": WEBP_URL},
            {"label": "Study", "icon": "   "},
        ],
    )
    persona_id = created["id"]
    # Media is canonicalized/re-encoded by the server (metadata stripped).
    assert decode_data_url(created["avatar"]["data_url"]).startswith(b"\x89PNG")
    assert created["tags"][0]["label"] == "Cardiology"
    assert created["tags"][0]["icon"] == "heart"
    assert decode_data_url(created["tags"][0]["image_url"]).startswith(b"RIFF")
    assert created["tags"][1] == {"label": "Study"}

    listing = await async_client.get("/api/v1/personas", headers=headers)
    assert listing.status_code == 200, listing.text
    listed = next(row for row in listing.json() if row["id"] == persona_id)
    created_avatar = created["avatar"]
    assert listed["avatar"] == created_avatar
    assert listed["tags"] == created["tags"]

    detail = await async_client.get(f"/api/v1/personas/{persona_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["avatar"] == created_avatar
    assert detail.json()["tags"] == created["tags"]

    bootstrap = await async_client.get("/api/v1/personas/bootstrap", headers=headers)
    assert bootstrap.status_code == 200, bootstrap.text
    boot_row = next(
        row for row in bootstrap.json()["personas"] if row["id"] == persona_id
    )
    assert boot_row["avatar"] == created_avatar
    assert boot_row["tags"] == created["tags"]

    # Omitting the fields leaves them intact.
    patched = await async_client.patch(
        f"/api/v1/personas/{persona_id}",
        json={"description": "Still has media"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["avatar"] == created_avatar
    assert patched.json()["tags"] == created["tags"]

    # tags replaces the stored list.
    replaced = await async_client.patch(
        f"/api/v1/personas/{persona_id}",
        json={"tags": [{"label": "Radiology", "icon": "scan"}]},
        headers=headers,
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["tags"] == [{"label": "Radiology", "icon": "scan"}]
    assert replaced.json()["avatar"] == created_avatar

    # avatar=null clears the avatar and leaves tags untouched.
    cleared = await async_client.patch(
        f"/api/v1/personas/{persona_id}",
        json={"avatar": None},
        headers=headers,
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["avatar"] is None
    assert cleared.json()["tags"] == [{"label": "Radiology", "icon": "scan"}]

    # Setting a new avatar works and clearing tags replaces with [].
    reset = await async_client.patch(
        f"/api/v1/personas/{persona_id}",
        json={"avatar": {"data_url": JPEG_URL}, "tags": [], "phi_attestation": True},
        headers=headers,
    )
    assert reset.status_code == 200, reset.text
    assert decode_data_url(reset.json()["avatar"]["data_url"]).startswith(b"\xff\xd8\xff")
    assert reset.json()["tags"] == []


@pytest.mark.asyncio
async def test_duplicate_copies_avatar_and_tags(personas_on, async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER)
    source = await _create(
        async_client,
        headers,
        phi_attestation=True,
        avatar={"data_url": PNG_URL},
        tags=[{"label": "Cardiology", "icon": "heart", "image_url": WEBP_URL}],
    )
    duplicate = await async_client.post(
        f"/api/v1/personas/{source['id']}/duplicate",
        headers=headers,
    )
    assert duplicate.status_code == 200, duplicate.text
    copied = duplicate.json()
    assert copied["id"] != source["id"]
    assert copied["avatar"] == source["avatar"]
    assert copied["tags"] == source["tags"]
    assert copied["name"].endswith("(copy)")
    assert len(copied["name"]) <= 40


@pytest.mark.asyncio
async def test_persona_media_validation_is_typed_422(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    oversize_avatar = _data_url(
        "png", b"\x89PNG\r\n\x1a\n" + b"a" * (98304 - 8 + 1)
    )
    oversize_tag_image = _data_url(
        "png", b"\x89PNG\r\n\x1a\n" + b"a" * (32768 - 8 + 1)
    )
    cases = [
        (
            {"avatar": {"data_url": "data:image/gif;base64,R0lGODlh"}},
            "avatar_invalid",
        ),
        (
            {"avatar": {"data_url": "data:image/png;base64,@@@@"}},
            "avatar_invalid",
        ),
        (
            {
                "avatar": {
                    "data_url": _data_url(
                        "png", image_bytes("jpeg")
                    )
                }
            },
            "avatar_type_mismatch",
        ),
        (
            # 98305 decoded bytes encode past the contract 131095-char
            # envelope, so the DTO rejects it before runtime decode.
            {"avatar": {"data_url": oversize_avatar}},
            "schema",
        ),
        (
            {
                "avatar": {
                    "data_url": _data_url(
                        "png", image_bytes("png", size=(5000, 1))
                    )
                }
            },
            "avatar_invalid",
        ),
        (
            {
                "avatar": {
                    "data_url": _data_url("webp", image_bytes("webp", frames=2))
                }
            },
            "avatar_invalid",
        ),
        (
            {
                "tags": [
                    {
                        "label": "PHI tag",
                        "image_url": _data_url(
                            "png", image_bytes("png")
                        ),
                    }
                ]
            },
            "phi_attestation_required",
        ),
        (
            {"tags": [{"label": "   "}]},
            "tag_label_invalid",
        ),
        (
            {"tags": [{"label": "Cardiology"}, {"label": "cardiology"}]},
            "tag_duplicate",
        ),
        (
            {"tags": [{"label": f"Tag {index}"} for index in range(9)]},
            "schema",
        ),
        (
            {"tags": [{"label": "Long icon", "icon": "x" * 17}]},
            "schema",
        ),
        (
            {"tags": [{"label": "Big image", "image_url": oversize_tag_image}]},
            "tag_image_too_large",
        ),
        (
            {
                "tags": [
                    {
                        "label": "Mismatch",
                        "image_url": _data_url(
                            "png", image_bytes("jpeg")
                        ),
                    }
                ]
            },
            "tag_image_type_mismatch",
        ),
        (
            {"tags": [{"label": "Patient MRN 1234567"}]},
            "phi_attestation_required",
        ),
    ]
    for overrides, code in cases:
        response = await async_client.post(
            "/api/v1/personas",
            json={"name": _name(), **overrides},
            headers=headers,
        )
        assert response.status_code == 422, (overrides, response.text)
        detail = response.json()["detail"]
        if code == "schema":
            assert isinstance(detail, list), (overrides, response.json())
        else:
            assert detail["code"] == code, (overrides, response.json())

    created = await _create(
        async_client, headers, phi_attestation=True, tags=[{"label": "Keep"}]
    )
    bad_update = await async_client.patch(
        f"/api/v1/personas/{created['id']}",
        json={"tags": [{"label": "a"}, {"label": "A"}]},
        headers=headers,
    )
    assert bad_update.status_code == 422, bad_update.text
    assert bad_update.json()["detail"]["code"] == "tag_duplicate"
    unchanged = await async_client.get(
        f"/api/v1/personas/{created['id']}", headers=headers
    )
    assert unchanged.json()["tags"] == [{"label": "Keep"}]
