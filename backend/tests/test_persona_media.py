"""Plan 253 Phase-1 backend persona media uploads/storage tests."""

from __future__ import annotations

import hashlib
import io
import random
import uuid
from uuid import UUID

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app.ai.personas.media import persona_media_key
from app.ai.personas.service import PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.enums import ErasureSubjectType, Role
from app.models.persona_model import AIPersona, AIPersonaMediaAsset
from app.models.system_setting import SystemSetting
from app.services.data_lifecycle.erasure import run_erasure
from app.storage.persona_media import PersonaMediaStorage
from tests._auth_helpers import auth_headers, create_tenant, create_user, make_user_headers
from tests._persona_media import data_url as _data_url
from tests._persona_media import image_bytes


def _name(prefix: str = "MediaPersona") -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def _noisy_png(width: int, height: int, seed: int = 7) -> bytes:
    rng = random.Random(seed)
    raw = rng.randbytes(width * height * 3)
    image = Image.frombytes("RGB", (width, height), raw)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def _upload(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    kind: str = "avatar",
    data: bytes | None = None,
    filename: str = "avatar.png",
    content_type: str = "image/png",
):
    return await client.post(
        "/api/v1/personas/media",
        params={"kind": kind},
        files={"file": (filename, data if data is not None else image_bytes("png"), content_type)},
        headers=headers,
    )


async def _set_flag(key: str, value: bool | None) -> None:
    async with AsyncSessionLocal() as db:
        if value is None:
            from sqlalchemy import delete as sa_delete

            await db.execute(sa_delete(SystemSetting).where(SystemSetting.key == key))
            await db.commit()
        else:
            await SystemSetting.set_value(db, key, value)


async def _tenant_admin(tenant_id: UUID | None = None):
    tenant_id = tenant_id or await create_tenant("Media Tenant")
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    return tenant_id, admin, await auth_headers(admin, step_up=True)


@pytest.mark.asyncio
async def test_upload_serve_assets_list_and_detail_round_trip(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    # Large but highly structured image: canonical upload must downscale to
    # <=512 px and thumbnail to <=128 px.
    avatar_raw = image_bytes("png", size=(1024, 1024))
    avatar = await _upload(
        async_client, headers, kind="avatar", data=avatar_raw, content_type="image/png"
    )
    assert avatar.status_code == 200, avatar.text
    avatar_body = avatar.json()
    assert avatar_body["kind"] == "avatar"
    assert avatar_body["content_type"] == "image/png"
    assert avatar_body["asset_id"] == avatar_body["sha256"]
    assert avatar_body["width"] <= 512 and avatar_body["height"] <= 512
    assert avatar_body["bytes"] <= 96 * 1024
    assert avatar_body["url"] == f"/api/v1/personas/media/{avatar_body['asset_id']}"
    assert avatar_body["thumb_url"] == (f"/api/v1/personas/media/{avatar_body['asset_id']}/thumb")
    assert avatar_body["bytes"] > 0

    tag = await _upload(
        async_client,
        headers,
        kind="tag",
        data=image_bytes("jpeg", size=(300, 300), exif=True),
        filename="tag.jpg",
        content_type="image/jpeg",
    )
    assert tag.status_code == 200, tag.text
    tag_body = tag.json()
    assert tag_body["kind"] == "tag"
    assert tag_body["content_type"] == "image/jpeg"
    assert tag_body["width"] <= 128 and tag_body["height"] <= 128
    assert tag_body["bytes"] <= 32 * 1024

    created = await async_client.post(
        "/api/v1/personas",
        json={
            "name": _name(),
            "avatar": {"asset_id": avatar_body["asset_id"], "url": avatar_body["url"]},
            "tags": [
                {
                    "label": "Cardiology",
                    "asset_id": tag_body["asset_id"],
                    "url": tag_body["thumb_url"],
                }
            ],
            "phi_attestation": True,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["avatar"] == {
        "asset_id": avatar_body["asset_id"],
        "url": avatar_body["url"],
    }
    assert body["tags"][0]["asset_id"] == tag_body["asset_id"]
    assert body["tags"][0]["url"] == tag_body["url"]
    assert "data_url" not in body["avatar"]
    persona_id = body["id"]

    detail = await async_client.get(f"/api/v1/personas/{persona_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["avatar"]["url"] == avatar_body["url"]

    listing = await async_client.get("/api/v1/personas", headers=headers)
    assert listing.status_code == 200, listing.text
    row = next(item for item in listing.json() if item["id"] == persona_id)
    assert row["avatar"] == {
        "asset_id": avatar_body["asset_id"],
        "url": avatar_body["thumb_url"],
    }
    assert row["tags"][0]["asset_id"] == tag_body["asset_id"]
    assert row["tags"][0]["url"] == tag_body["thumb_url"]
    assert "data_url" not in row["avatar"]

    bootstrap = await async_client.get("/api/v1/personas/bootstrap", headers=headers)
    assert bootstrap.status_code == 200, bootstrap.text
    boot_row = next(item for item in bootstrap.json()["personas"] if item["id"] == persona_id)
    assert boot_row["avatar"]["url"] == avatar_body["thumb_url"]

    served = await async_client.get(avatar_body["url"], headers=headers)
    assert served.status_code == 200, served.text
    assert served.headers["content-type"].startswith("image/png")
    assert served.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert served.headers["etag"]
    assert hashlib.sha256(served.content).hexdigest() == avatar_body["asset_id"]

    thumb = await async_client.get(avatar_body["thumb_url"], headers=headers)
    assert thumb.status_code == 200, thumb.text
    with Image.open(io.BytesIO(thumb.content)) as image:
        assert image.width <= 128 and image.height <= 128
    not_modified = await async_client.get(
        avatar_body["url"],
        headers={**headers, "If-None-Match": served.headers["etag"]},
    )
    assert not_modified.status_code == 304

    tag_served = await async_client.get(tag_body["url"], headers=headers)
    assert tag_served.status_code == 200, tag_served.text
    assert b"SyntheticCamera" not in tag_served.content
    assert b"SyntheticModel" not in tag_served.content

    assert (await async_client.get(avatar_body["url"])).status_code == 401
    unknown = await async_client.get(f"/api/v1/personas/media/{'0' * 64}", headers=headers)
    assert unknown.status_code == 404
    malformed = await async_client.get("/api/v1/personas/media/not-a-sha", headers=headers)
    assert malformed.status_code == 404

    other = await create_user(role=Role.USER, tenant_id=user.tenant_id)
    other_headers = await auth_headers(other)
    # Same tenant, different user: tenant-scoped media remains readable.
    same_tenant = await async_client.get(avatar_body["url"], headers=other_headers)
    assert same_tenant.status_code == 200, same_tenant.text

    foreign_tenant = await create_tenant("Foreign Media")
    foreign_user = await create_user(role=Role.USER, tenant_id=foreign_tenant)
    foreign_headers = await auth_headers(foreign_user)
    cross = await async_client.get(avatar_body["url"], headers=foreign_headers)
    assert cross.status_code == 404


@pytest.mark.asyncio
async def test_upload_rejects_malformed_animation_bombs_caps_and_bad_content(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    oversized_raw = b"\x89PNG\r\n\x1a\n" + (b"0" * (5 * 1024 * 1024 + 1))
    cases = [
        ({"data": b"not an image", "content_type": "image/png"}, 422, "avatar_invalid"),
        (
            {
                "data": b'<svg xmlns="http://www.w3.org/2000/svg"></svg>',
                "content_type": "image/svg+xml",
            },
            422,
            "avatar_invalid",
        ),
        (
            {"data": b"GIF89a\x01\x00\x01\x00", "content_type": "image/gif"},
            422,
            "avatar_invalid",
        ),
        (
            {"data": image_bytes("webp", frames=2), "content_type": "image/webp"},
            422,
            "avatar_invalid",
        ),
        (
            {"data": image_bytes("png", size=(5000, 1)), "content_type": "image/png"},
            422,
            "avatar_invalid",
        ),
        (
            {"data": image_bytes("png"), "content_type": "image/jpeg"},
            422,
            "avatar_type_mismatch",
        ),
        (
            {"data": oversized_raw, "content_type": "image/png"},
            413,
            "media_too_large",
        ),
    ]
    for kwargs, expected_status, code in cases:
        response = await _upload(async_client, headers, **kwargs)
        assert response.status_code == expected_status, (kwargs, response.text)
        assert response.json()["detail"]["code"] == code, (kwargs, response.text)

    bad_kind = await _upload(async_client, headers, kind="banner", data=image_bytes("png"))
    assert bad_kind.status_code == 422, bad_kind.text
    assert bad_kind.json()["detail"]["code"] == "media_kind_invalid"

    noisy_avatar = await _upload(
        async_client,
        headers,
        kind="avatar",
        data=_noisy_png(512, 512),
        content_type="image/png",
    )
    assert noisy_avatar.status_code == 422, noisy_avatar.text
    assert noisy_avatar.json()["detail"]["code"] == "avatar_too_large"

    noisy_tag = await _upload(
        async_client,
        headers,
        kind="tag",
        data=_noisy_png(128, 128, seed=11),
        content_type="image/png",
    )
    assert noisy_tag.status_code == 422, noisy_tag.text
    assert noisy_tag.json()["detail"]["code"] == "tag_image_too_large"


@pytest.mark.asyncio
async def test_upload_rate_limit_and_operator_flags(
    personas_on, async_client: AsyncClient, monkeypatch
):
    from app.core import rate_limit as rl_mod
    from tests.test_audit_a2_rate_limit import FakeRedis

    _user, headers = await make_user_headers(role=Role.USER)
    uploaded = await _upload(async_client, headers)
    assert uploaded.status_code == 200, uploaded.text
    asset = uploaded.json()

    fake = FakeRedis()
    monkeypatch.setattr(rl_mod, "redis_client", fake)
    monkeypatch.setattr(rl_mod, "_ceiling", lambda bucket, fallback: 1)
    _limited_user, limited_headers = await make_user_headers(role=Role.USER)
    first = await _upload(async_client, limited_headers)
    assert first.status_code == 200, first.text
    second = await _upload(async_client, limited_headers)
    assert second.status_code == 429, second.text

    monkeypatch.setattr(rl_mod, "_ceiling", lambda bucket, fallback: fallback)
    try:
        await _set_flag("ai.personas_media_upload_enabled", False)
        disabled = await _upload(async_client, headers)
        assert disabled.status_code == 503, disabled.text
        assert disabled.json()["detail"]["code"] == "media_upload_disabled"
        # Existing asset refs stay readable; data_url writes still work.
        assert (await async_client.get(asset["url"], headers=headers)).status_code == 200
        data_url_persona = await async_client.post(
            "/api/v1/personas",
            json={
                "name": _name("DataUrl"),
                "avatar": {"data_url": _data_url("png")},
                "phi_attestation": True,
            },
            headers=headers,
        )
        assert data_url_persona.status_code == 201, data_url_persona.text

        await _set_flag("ai.personas_media_upload_enabled", True)
        await _set_flag("ai.personas_media_enabled", False)
        hidden = await async_client.get(asset["url"], headers=headers)
        assert hidden.status_code == 404
        upload_off = await _upload(async_client, headers)
        assert upload_off.status_code == 503, upload_off.text
        assert upload_off.json()["detail"]["code"] == "media_disabled"
        blocked = await async_client.post(
            "/api/v1/personas",
            json={
                "name": _name("BlockedMedia"),
                "avatar": {"asset_id": asset["asset_id"], "url": asset["url"]},
                "phi_attestation": True,
            },
            headers=headers,
        )
        assert blocked.status_code == 422, blocked.text
        assert blocked.json()["detail"]["code"] == "media_disabled"
        hidden_list = await async_client.get("/api/v1/personas", headers=headers)
        assert hidden_list.status_code == 200
        rows = [row for row in hidden_list.json() if row.get("avatar")]
        assert all(
            row["avatar"].get("data_url") is None and row["avatar"].get("asset_id") is None
            for row in rows
        )
    finally:
        await _set_flag("ai.personas_media_upload_enabled", None)
        await _set_flag("ai.personas_media_enabled", None)


@pytest.mark.asyncio
async def test_asset_references_admin_draft_publish_duplicate_restore_and_validation(
    personas_on, async_client: AsyncClient
):
    _tenant_id, _admin, admin_headers = await _tenant_admin()
    uploaded = await _upload(async_client, admin_headers, kind="avatar")
    assert uploaded.status_code == 200, uploaded.text
    asset = uploaded.json()
    tag_upload = await _upload(
        async_client,
        admin_headers,
        kind="tag",
        data=image_bytes("webp"),
        filename="tag.webp",
        content_type="image/webp",
    )
    assert tag_upload.status_code == 200, tag_upload.text
    tag_asset = tag_upload.json()

    # Unknown/mismatched/remote URLs are typed 422s.
    unknown = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": _name("UnknownAsset"),
            "avatar": {"asset_id": "a" * 64},
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert unknown.status_code == 422, unknown.text
    assert unknown.json()["detail"]["code"] == "media_asset_not_found"
    kind_mismatch = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": _name("KindMismatch"),
            "avatar": {
                "asset_id": tag_asset["asset_id"],
                "url": tag_asset["url"],
            },
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert kind_mismatch.status_code == 422, kind_mismatch.text
    assert kind_mismatch.json()["detail"]["code"] == "media_asset_kind_mismatch"
    remote = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": _name("RemoteUrl"),
            "avatar": {
                "asset_id": asset["asset_id"],
                "url": "https://evil.example/x.png",
            },
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert remote.status_code == 422, remote.text

    created = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": "Media Draft Base",
            "prompt_template": "v1",
            "avatar": {"asset_id": asset["asset_id"], "url": asset["url"]},
            "tags": [{"label": "Card", "asset_id": tag_asset["asset_id"]}],
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    v1_id = created.json()["current_version"]["id"]
    published = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=admin_headers
    )
    assert published.status_code == 200, published.text

    admin_list = await async_client.get("/api/v1/admin/personas", headers=admin_headers)
    assert admin_list.status_code == 200, admin_list.text
    listed = next(item for item in admin_list.json() if item["id"] == persona_id)
    assert listed["avatar"]["url"] == asset["thumb_url"]

    # Draft edit replaces with a data_url avatar, keeping the old asset in the
    # published version snapshot for restore.
    patched = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={
            "avatar": {"data_url": _data_url("png")},
            "tags": [{"label": "Card", "icon": "heart"}],
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert patched.status_code == 200, patched.text
    second = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/publish", headers=admin_headers
    )
    assert second.status_code == 200, second.text
    assert (await async_client.get(asset["url"], headers=admin_headers)).status_code == 200

    restored = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/restore",
        json={"version_id": v1_id},
        headers=admin_headers,
    )
    assert restored.status_code == 200, restored.text
    detail = await async_client.get(f"/api/v1/admin/personas/{persona_id}", headers=admin_headers)
    assert detail.json()["avatar"]["asset_id"] == asset["asset_id"]
    assert (await async_client.get(asset["url"], headers=admin_headers)).status_code == 200

    duplicated = await async_client.post(
        f"/api/v1/admin/personas/{persona_id}/duplicate",
        json={},
        headers=admin_headers,
    )
    assert duplicated.status_code == 200, duplicated.text
    copy = duplicated.json()
    assert copy["avatar"]["asset_id"] == asset["asset_id"]
    assert copy["tags"][0]["asset_id"] == tag_asset["asset_id"]
    # A shared asset survives reclaim while either persona references it.
    deleted = await async_client.delete(
        f"/api/v1/admin/personas/{persona_id}", headers=admin_headers
    )
    assert deleted.status_code == 200, deleted.text
    assert (await async_client.get(asset["url"], headers=admin_headers)).status_code == 200

    # System admin upload + system persona carries the reference.
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN)
    sys_headers = await auth_headers(sysadmin, step_up=True)
    sys_upload = await _upload(async_client, sys_headers, kind="avatar")
    assert sys_upload.status_code == 200, sys_upload.text
    sys_asset = sys_upload.json()
    sys_created = await async_client.post(
        "/api/v1/admin/system/personas",
        json={
            "name": _name("SystemMedia"),
            "avatar": {
                "asset_id": sys_asset["asset_id"],
                "url": sys_asset["url"],
            },
            "phi_attestation": True,
        },
        headers=sys_headers,
    )
    assert sys_created.status_code == 201, sys_created.text
    sys_list = await async_client.get("/api/v1/admin/system/personas", headers=sys_headers)
    sys_row = next(item for item in sys_list.json() if item["id"] == sys_created.json()["id"])
    assert sys_row["avatar"]["url"] == sys_asset["thumb_url"]
    foreign = await create_tenant("Sys Foreign")
    foreign_user = await create_user(role=Role.USER, tenant_id=foreign)
    foreign_headers = await auth_headers(foreign_user)
    assert (await async_client.get(sys_asset["url"], headers=foreign_headers)).status_code == 404


@pytest.mark.asyncio
async def test_reference_aware_reclaim_on_archive_discard_and_erasure(
    personas_on, async_client: AsyncClient
):
    tenant_id, _admin, admin_headers = await _tenant_admin()

    # Draft discard reclaims an asset that only the staged draft referenced.
    created = await async_client.post(
        "/api/v1/admin/personas",
        json={"name": _name("ReclaimDraft"), "prompt_template": "v1"},
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    persona_id = created.json()["id"]
    await async_client.post(f"/api/v1/admin/personas/{persona_id}/publish", headers=admin_headers)
    draft_asset = (await _upload(async_client, admin_headers, kind="avatar")).json()
    staged = await async_client.patch(
        f"/api/v1/admin/personas/{persona_id}",
        json={
            "avatar": {
                "asset_id": draft_asset["asset_id"],
                "url": draft_asset["url"],
            },
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert staged.status_code == 200, staged.text
    discarded = await async_client.delete(
        f"/api/v1/admin/personas/{persona_id}/draft", headers=admin_headers
    )
    assert discarded.status_code == 200, discarded.text
    async with AsyncSessionLocal() as db:
        from app.models.persona_model import AIPersonaDraft, AIPersonaVersion

        versions = (
            (
                await db.execute(
                    select(AIPersonaVersion).where(AIPersonaVersion.persona_id == UUID(persona_id))
                )
            )
            .scalars()
            .all()
        )
        drafts = (
            (
                await db.execute(
                    select(AIPersonaDraft).where(AIPersonaDraft.persona_id == UUID(persona_id))
                )
            )
            .scalars()
            .all()
        )
        assert drafts == []
        assert len(versions) == 1, [(v.version, v.published_at, v.identity) for v in versions]
        row = (
            (
                await db.execute(
                    select(AIPersonaMediaAsset).where(
                        AIPersonaMediaAsset.tenant_id == tenant_id,
                        AIPersonaMediaAsset.asset_id == draft_asset["asset_id"],
                    )
                )
            )
            .scalars()
            .first()
        )
        assert row is None
    storage = PersonaMediaStorage()
    assert storage.get(persona_media_key(tenant_id, draft_asset["asset_id"])) is None

    # Archive/tombstone clears media and reclaims the unreferenced asset blob.
    archive_asset = (await _upload(async_client, admin_headers, kind="avatar")).json()
    archived_persona = await async_client.post(
        "/api/v1/admin/personas",
        json={
            "name": _name("ReclaimArchive"),
            "avatar": {
                "asset_id": archive_asset["asset_id"],
                "url": archive_asset["url"],
            },
            "phi_attestation": True,
        },
        headers=admin_headers,
    )
    assert archived_persona.status_code == 201, archived_persona.text
    await async_client.post(
        f"/api/v1/admin/personas/{archived_persona.json()['id']}/publish",
        headers=admin_headers,
    )
    deleted = await async_client.delete(
        f"/api/v1/admin/personas/{archived_persona.json()['id']}",
        headers=admin_headers,
    )
    assert deleted.status_code == 200, deleted.text
    async with AsyncSessionLocal() as db:
        row = (
            (
                await db.execute(
                    select(AIPersonaMediaAsset).where(
                        AIPersonaMediaAsset.tenant_id == tenant_id,
                        AIPersonaMediaAsset.asset_id == archive_asset["asset_id"],
                    )
                )
            )
            .scalars()
            .first()
        )
        assert row is None
    assert storage.get(persona_media_key(tenant_id, archive_asset["asset_id"])) is None

    # User erasure clears authored tenant-persona media and reclaims the asset.
    erasure_tenant = await create_tenant("Erasure Media")
    author = await create_user(role=Role.USER, tenant_id=erasure_tenant)
    author_headers = await auth_headers(author)
    erasure_asset = (await _upload(async_client, author_headers, kind="avatar")).json()
    with tenant_context.tenant_scope(erasure_tenant):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="tenant",
                tenant_id=erasure_tenant,
                user_id=None,
                actor_id=author.id,
                name="Erasure Media Persona",
                prompt_template="v1",
                avatar={
                    "asset_id": erasure_asset["asset_id"],
                    "url": erasure_asset["url"],
                },
                phi_attestation=True,
            )
            await svc.publish(persona, actor_id=author.id)
            persona_id_erasure = persona.id
    async with AsyncSessionLocal() as db:
        erased = await run_erasure(
            db,
            subject_type=ErasureSubjectType.USER,
            subject_id=author.id,
            requested_by=author.id,
            dry_run=False,
        )
        assert erased.status.value == "done"
    async with AsyncSessionLocal() as db:
        row = (
            (
                await db.execute(
                    select(AIPersonaMediaAsset).where(
                        AIPersonaMediaAsset.tenant_id == erasure_tenant,
                        AIPersonaMediaAsset.asset_id == erasure_asset["asset_id"],
                    )
                )
            )
            .scalars()
            .first()
        )
        assert row is None
        persona_row = await db.get(AIPersona, persona_id_erasure)
        assert persona_row is not None
        assert persona_row.avatar is None
        assert persona_row.tags == []
    assert storage.get(persona_media_key(erasure_tenant, erasure_asset["asset_id"])) is None


@pytest.mark.asyncio
async def test_data_url_fallback_remains_supported_with_asset_rows_absent(
    personas_on, async_client: AsyncClient
):
    _user, headers = await make_user_headers(role=Role.USER)
    created = await async_client.post(
        "/api/v1/personas",
        json={
            "name": _name("LegacyData"),
            "avatar": {"data_url": _data_url("png")},
            "tags": [{"label": "Legacy", "image_url": _data_url("webp")}],
            "phi_attestation": True,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["avatar"]["data_url"].startswith("data:image/png;base64,")
    assert body["tags"][0]["image_url"].startswith("data:image/webp;base64,")
    assert "asset_id" not in body["avatar"]
