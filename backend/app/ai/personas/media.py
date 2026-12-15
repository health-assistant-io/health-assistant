"""Persona media validation, upload pipeline, flags and reclamation helpers.

Server-mediated persona media complements the portable ``data_url`` form: the
same decode/re-encode pipeline bounds dimensions/pixels, rejects animated or
non-PNG/JPEG/WebP input and strips EXIF/GPS before content-addressed storage.
Thumbnails are generated from the canonical bytes. All errors are typed
``MediaError`` codes translated to ``PersonaError`` by the service/route layer;
image bytes are never logged or placed in audit payloads.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.persona_model import (
    AIPersona,
    AIPersonaDraft,
    AIPersonaMediaAsset,
    AIPersonaVersion,
)
from app.models.user_model import UserModel
from app.storage.persona_media import PersonaMediaStorage, persona_media_key

AVATAR_MAX_BYTES = 98304
AVATAR_MAX_URL_LENGTH = 131095
AVATAR_LONG_EDGE = 512
AVATAR_THUMB_LONG_EDGE = 128
TAG_IMAGE_MAX_BYTES = 32768
TAG_IMAGE_MAX_URL_LENGTH = 43715
TAG_IMAGE_LONG_EDGE = 128
TAG_IMAGE_THUMB_LONG_EDGE = 64
MEDIA_MAX_DIMENSION = 4096
MEDIA_MAX_PIXELS = 4096 * 4096
MEDIA_RAW_MAX_BYTES = 5 * 1024 * 1024
MEDIA_AGGREGATE_MAX_BYTES = 350 * 1024

MEDIA_UPLOAD_ENABLED_SETTING = "ai.personas_media_upload_enabled"
MEDIA_ENABLED_SETTING = "ai.personas_media_enabled"

_ASSET_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_MEDIA_PATH_RE = re.compile(r"^/api/v1/personas/media/[0-9a-f]{64}(?:/thumb)?$")
_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$")
_FORMAT_BY_MIME = {
    "image/png": "png",
    "image/jpeg": "jpeg",
    "image/jpg": "jpeg",
    "image/pjpeg": "jpeg",
    "image/webp": "webp",
}
_FORMAT_BY_EXT = {"png": "png", "jpeg": "jpeg", "webp": "webp"}
_CONTENT_TYPE_BY_FORMAT = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}


class MediaError(Exception):
    """Typed persona media failure with a stable machine code."""

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        fields: list[dict[str, Any]] | None = None,
        status_code: int = 422,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.fields = list(fields or [])
        self.status_code = status_code


def _flag_bool(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "on", "yes"}:
            return True
        if normalized in {"0", "false", "off", "no"}:
            return False
    return default


async def persona_media_upload_enabled(db: AsyncSession) -> bool:
    from app.models.system_setting import SystemSetting

    value = await SystemSetting.get_value(db, MEDIA_UPLOAD_ENABLED_SETTING)
    return _flag_bool(value, default=True)


async def persona_media_enabled(db: AsyncSession) -> bool:
    from app.models.system_setting import SystemSetting

    value = await SystemSetting.get_value(db, MEDIA_ENABLED_SETTING)
    return _flag_bool(value, default=True)


def asset_id_valid(value: Any) -> bool:
    return isinstance(value, str) and bool(_ASSET_ID_RE.fullmatch(value))


def media_path_valid(value: Any) -> bool:
    return isinstance(value, str) and bool(_MEDIA_PATH_RE.fullmatch(value))


def media_url(asset_id: str, *, thumb: bool = False) -> str:
    suffix = "/thumb" if thumb else ""
    return f"/api/v1/personas/media/{asset_id}{suffix}"


def validate_media_reference_url(
    asset_id: str, url: Any, *, code: str, fields: list[dict[str, Any]]
) -> str:
    """Validate an optional client url and return the canonical full path."""
    if url is None:
        return media_url(asset_id)
    if not isinstance(url, str):
        raise MediaError(code, "Media url must be a same-origin media path.", fields=fields)
    trimmed = url.strip()
    if not trimmed:
        return media_url(asset_id)
    if not media_path_valid(trimmed):
        raise MediaError(
            code,
            "Media url must be a same-origin persona media path.",
            fields=fields,
        )
    if trimmed not in {media_url(asset_id), media_url(asset_id, thumb=True)}:
        raise MediaError(
            code,
            "Media url does not match the supplied asset_id.",
            fields=fields,
        )
    return media_url(asset_id)


def magic_matches(declared: str, decoded: bytes) -> bool:
    if declared == "png":
        return decoded.startswith(b"\x89PNG\r\n\x1a\n")
    if declared == "jpeg":
        return decoded.startswith(b"\xff\xd8\xff")
    if declared == "webp":
        return len(decoded) >= 12 and decoded[:4] == b"RIFF" and decoded[8:12] == b"WEBP"
    return False


def detect_image_format(decoded: bytes) -> str | None:
    for candidate in ("png", "jpeg", "webp"):
        if magic_matches(candidate, decoded):
            return candidate
    return None


def _flatten_rgb(image):
    if image.mode == "RGB":
        return image
    if image.mode in {"RGBA", "LA", "P"}:
        from PIL import Image

        canvas = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        canvas.paste(rgba, mask=rgba.split()[3])
        return canvas
    return image.convert("RGB")


def _canonicalize_image(decoded: bytes, declared: str, *, long_edge: int) -> tuple[bytes, int, int]:
    """Decode, bound, strip metadata and re-encode canonical pixel data."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(decoded)) as probe:
            width, height = probe.size
            if (
                width <= 0
                or height <= 0
                or width > MEDIA_MAX_DIMENSION
                or height > MEDIA_MAX_DIMENSION
                or width * height > MEDIA_MAX_PIXELS
            ):
                raise ValueError("dimension_bomb")
            if getattr(probe, "n_frames", 1) != 1:
                raise ValueError("animated")
            probe.verify()
        with Image.open(io.BytesIO(decoded)) as source:
            source.load()
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError("animated")
            oriented = ImageOps.exif_transpose(source)
            clean = oriented.copy()
            clean.info = {}
            longest = max(clean.size)
            if longest > long_edge:
                factor = long_edge / longest
                clean = clean.resize(
                    (
                        max(1, round(clean.size[0] * factor)),
                        max(1, round(clean.size[1] * factor)),
                    ),
                    Image.Resampling.LANCZOS,
                )
            buffer = io.BytesIO()
            if declared == "png":
                clean.save(buffer, format="PNG", optimize=True)
            elif declared == "jpeg":
                clean = _flatten_rgb(clean)
                clean.save(buffer, format="JPEG", quality=90, optimize=True)
            else:
                clean.save(buffer, format="WEBP", quality=90, method=4)
            return buffer.getvalue(), clean.size[0], clean.size[1]
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
    ) as exc:
        raise MediaError(
            "image_invalid",
            "Image could not be decoded or is not a single still image.",
        ) from exc


def make_thumbnail(canonical: bytes, declared: str, *, long_edge: int) -> tuple[bytes, int, int]:
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(canonical)) as source:
            source.load()
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError("animated")
            oriented = ImageOps.exif_transpose(source)
            clean = oriented.copy()
            clean.info = {}
            longest = max(clean.size)
            if longest > long_edge:
                factor = long_edge / longest
                clean = clean.resize(
                    (
                        max(1, round(clean.size[0] * factor)),
                        max(1, round(clean.size[1] * factor)),
                    ),
                    Image.Resampling.LANCZOS,
                )
            buffer = io.BytesIO()
            if declared == "png":
                clean.save(buffer, format="PNG", optimize=True)
            elif declared == "jpeg":
                clean = _flatten_rgb(clean)
                clean.save(buffer, format="JPEG", quality=82, optimize=True)
            else:
                clean.save(buffer, format="WEBP", quality=82, method=4)
            return buffer.getvalue(), clean.size[0], clean.size[1]
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
    ) as exc:
        raise MediaError(
            "image_invalid",
            "Image could not be decoded or is not a single still image.",
        ) from exc


def normalize_data_url(
    raw: Any,
    *,
    max_bytes: int,
    max_length: int,
    code_prefix: str,
    fields: list[dict[str, Any]],
    long_edge: int,
) -> tuple[str, bytes, int, int]:
    if not isinstance(raw, str):
        raise MediaError(
            f"{code_prefix}_invalid",
            "Image must be a png, jpeg or webp base64 data URL.",
            fields=fields,
        )
    data_url = raw.strip()
    if len(data_url) > max_length:
        raise MediaError(f"{code_prefix}_too_large", "Image data URL is too large.", fields=fields)
    match = _DATA_URL_RE.fullmatch(data_url)
    if match is None:
        raise MediaError(
            f"{code_prefix}_invalid",
            "Image must be a png, jpeg or webp base64 data URL.",
            fields=fields,
        )
    declared = match.group(1)
    payload = data_url.split(",", 1)[1]
    approximate = (len(payload) * 3) // 4
    if approximate > max_bytes + 4:
        raise MediaError(
            f"{code_prefix}_too_large",
            f"Decoded image must be at most {max_bytes} bytes.",
            fields=fields,
        )
    try:
        decoded = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MediaError(
            f"{code_prefix}_invalid",
            "Image data URL contains invalid base64.",
            fields=fields,
        ) from exc
    if len(decoded) > max_bytes:
        raise MediaError(
            f"{code_prefix}_too_large",
            f"Decoded image must be at most {max_bytes} bytes.",
            fields=fields,
        )
    if not magic_matches(declared, decoded):
        raise MediaError(
            f"{code_prefix}_type_mismatch",
            "Image bytes do not match the declared media type.",
            fields=fields,
        )
    try:
        canonical, width, height = _canonicalize_image(decoded, declared, long_edge=long_edge)
    except MediaError as exc:
        raise MediaError(f"{code_prefix}_invalid", exc.detail, fields=fields) from exc
    if len(canonical) > max_bytes:
        raise MediaError(
            f"{code_prefix}_too_large",
            "Re-encoded image exceeds the decoded media cap.",
            fields=fields,
        )
    encoded = base64.b64encode(canonical).decode("ascii")
    return f"data:image/{declared};base64,{encoded}", canonical, width, height


def data_url_decoded_size(value: str) -> int:
    try:
        return len(base64.b64decode(value.split(",", 1)[1], validate=True))
    except (ValueError, IndexError, binascii.Error):
        return 0


@dataclass(frozen=True)
class ProcessedMedia:
    kind: str
    asset_id: str
    sha256: str
    content_type: str
    canonical: bytes
    width: int
    height: int
    thumb: bytes
    thumb_width: int
    thumb_height: int
    thumb_sha256: str


def _prefix_for_kind(kind: str) -> str:
    return "avatar" if kind == "avatar" else "tag_image"


def process_upload(
    raw: bytes,
    *,
    kind: str,
    declared_content_type: str | None,
    fields: list[dict[str, Any]],
) -> ProcessedMedia:
    if kind not in {"avatar", "tag"}:
        raise MediaError("media_kind_invalid", "Media kind must be avatar or tag.", fields=fields)
    prefix = _prefix_for_kind(kind)
    max_bytes = AVATAR_MAX_BYTES if kind == "avatar" else TAG_IMAGE_MAX_BYTES
    long_edge = AVATAR_LONG_EDGE if kind == "avatar" else TAG_IMAGE_LONG_EDGE
    thumb_edge = AVATAR_THUMB_LONG_EDGE if kind == "avatar" else TAG_IMAGE_THUMB_LONG_EDGE
    if not raw:
        raise MediaError(f"{prefix}_invalid", "Uploaded file is empty.", fields=fields)
    if len(raw) > MEDIA_RAW_MAX_BYTES:
        raise MediaError(
            "media_too_large",
            "Image upload exceeds the 5 MiB raw limit.",
            fields=fields,
            status_code=413,
        )
    detected = detect_image_format(raw)
    if detected is None:
        raise MediaError(
            f"{prefix}_invalid",
            "Image must be a single still PNG, JPEG or WebP file.",
            fields=fields,
        )
    mime = (declared_content_type or "").split(";", 1)[0].strip().lower()
    if mime and mime != "application/octet-stream":
        expected = _FORMAT_BY_MIME.get(mime)
        if expected is None:
            raise MediaError(
                f"{prefix}_invalid",
                "Image must be PNG, JPEG or WebP.",
                fields=fields,
            )
        if expected != detected:
            raise MediaError(
                f"{prefix}_type_mismatch",
                "Uploaded file bytes do not match the declared media type.",
                fields=fields,
            )
    try:
        canonical, width, height = _canonicalize_image(raw, detected, long_edge=long_edge)
        thumb, thumb_width, thumb_height = make_thumbnail(canonical, detected, long_edge=thumb_edge)
    except MediaError as exc:
        raise MediaError(f"{prefix}_invalid", exc.detail, fields=fields) from exc
    if len(canonical) > max_bytes:
        raise MediaError(
            f"{prefix}_too_large",
            "Re-encoded image exceeds the media cap.",
            fields=fields,
        )
    digest = hashlib.sha256(canonical).hexdigest()
    thumb_digest = hashlib.sha256(thumb).hexdigest()
    return ProcessedMedia(
        kind=kind,
        asset_id=digest,
        sha256=digest,
        content_type=_CONTENT_TYPE_BY_FORMAT[detected],
        canonical=canonical,
        width=width,
        height=height,
        thumb=thumb,
        thumb_width=thumb_width,
        thumb_height=thumb_height,
        thumb_sha256=thumb_digest,
    )


# ------------------------------------------------------------------ shapes


def extract_asset_refs(avatar: Any, tags: Any) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    if isinstance(avatar, Mapping):
        asset_id = avatar.get("asset_id")
        if isinstance(asset_id, str) and _ASSET_ID_RE.fullmatch(asset_id):
            refs.append(("avatar", asset_id))
    elif hasattr(avatar, "asset_id"):
        asset_id = getattr(avatar, "asset_id", None)
        if isinstance(asset_id, str) and _ASSET_ID_RE.fullmatch(asset_id):
            refs.append(("avatar", asset_id))
    for tag in tags or ():
        if isinstance(tag, Mapping):
            asset_id = tag.get("asset_id")
        else:
            asset_id = getattr(tag, "asset_id", None)
        if isinstance(asset_id, str) and _ASSET_ID_RE.fullmatch(asset_id):
            refs.append(("tag", asset_id))
    return refs


def has_media(avatar: Any, tags: Any) -> bool:
    if avatar:
        if isinstance(avatar, Mapping):
            return bool(avatar.get("data_url") or avatar.get("asset_id"))
        return bool(getattr(avatar, "data_url", None) or getattr(avatar, "asset_id", None))
    for tag in tags or ():
        if isinstance(tag, Mapping):
            if tag.get("image_url") or tag.get("asset_id"):
                return True
        elif getattr(tag, "image_url", None) or getattr(tag, "asset_id", None):
            return True
    return False


def strip_media(avatar: Any, tags: Any) -> tuple[Any, list[dict[str, Any]]]:
    clean_tags: list[dict[str, Any]] = []
    for tag in tags or ():
        raw = (
            dict(tag)
            if isinstance(tag, Mapping)
            else (tag.model_dump() if hasattr(tag, "model_dump") else {})
        )
        raw.pop("image_url", None)
        raw.pop("asset_id", None)
        raw.pop("url", None)
        clean_tags.append(raw)
    return None, clean_tags


async def referenced_asset_ids(db: AsyncSession, tenant_id: UUID) -> set[str]:
    """Asset ids still referenced by any persona/draft/version in this tenant."""
    refs: set[str] = set()
    tenant_user_ids = select(UserModel.id).where(UserModel.tenant_id == tenant_id)
    persona_filter = or_(
        AIPersona.tenant_id == tenant_id,
        and_(AIPersona.scope == "system", AIPersona.created_by.in_(tenant_user_ids)),
    )
    persona_rows = (
        await db.execute(select(AIPersona.avatar, AIPersona.tags).where(persona_filter))
    ).all()
    for avatar, tags in persona_rows:
        refs.update(asset_id for _kind, asset_id in extract_asset_refs(avatar, tags))
    draft_rows = (
        await db.execute(
            select(AIPersonaDraft.avatar, AIPersonaDraft.tags)
            .join(AIPersona, AIPersona.id == AIPersonaDraft.persona_id)
            .where(persona_filter)
        )
    ).all()
    for avatar, tags in draft_rows:
        refs.update(asset_id for _kind, asset_id in extract_asset_refs(avatar, tags))
    version_rows = (
        await db.execute(
            select(AIPersonaVersion.identity)
            .join(AIPersona, AIPersona.id == AIPersonaVersion.persona_id)
            .where(persona_filter)
        )
    ).all()
    for (identity,) in version_rows:
        if isinstance(identity, Mapping):
            refs.update(
                asset_id
                for _kind, asset_id in extract_asset_refs(
                    identity.get("avatar"), identity.get("tags")
                )
            )
    return refs


async def cleanup_asset_rows(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    candidate_ids: Iterable[str] | None = None,
) -> list[tuple[str, str]]:
    """Delete unreferenced asset rows in ``db``; return (full, thumb) keys."""
    refs = await referenced_asset_ids(db, tenant_id)
    stmt = select(AIPersonaMediaAsset).where(AIPersonaMediaAsset.tenant_id == tenant_id)
    if candidate_ids is not None:
        wanted = {asset_id for asset_id in candidate_ids if asset_id}
        if not wanted:
            return []
        stmt = stmt.where(AIPersonaMediaAsset.asset_id.in_(wanted))
    rows = (await db.execute(stmt)).scalars().all()
    keys: list[tuple[str, str]] = []
    for row in rows:
        if row.asset_id in refs:
            continue
        keys.append((row.object_key, row.thumb_object_key))
        await db.delete(row)
    return keys


def delete_stored_keys(
    keys: Iterable[tuple[str, str]], *, storage: PersonaMediaStorage | None = None
) -> int:
    store = storage or PersonaMediaStorage()
    removed = 0
    for full_key, thumb_key in keys:
        if store.delete(full_key):
            removed += 1
        if store.delete(thumb_key):
            removed += 1
    return removed


async def reclaim_unreferenced_assets(
    tenant_id: UUID | None,
    candidate_ids: Iterable[str] | None = None,
    *,
    storage: PersonaMediaStorage | None = None,
) -> int:
    """Reference-aware reclaim in a system-scoped session (post-commit)."""
    if tenant_id is None:
        return 0
    from app.core import tenant_context
    from app.core.database import AsyncSessionLocal

    with tenant_context.system_scope("persona-media-reclaim"):
        async with AsyncSessionLocal() as db:
            keys = await cleanup_asset_rows(db, tenant_id=tenant_id, candidate_ids=candidate_ids)
            await db.commit()
    delete_stored_keys(keys, storage=storage)
    return len(keys)


async def assets_with_bytes(
    db: AsyncSession, *, tenant_id: UUID, avatar: Any, tags: Any
) -> dict[tuple[str, str], AIPersonaMediaAsset]:
    """Load and validate every asset reference; return rows keyed by (kind, id)."""
    refs = extract_asset_refs(avatar, tags)
    if not refs:
        return {}
    found: dict[tuple[str, str], AIPersonaMediaAsset] = {}
    for kind, asset_id in refs:
        row = (
            (
                await db.execute(
                    select(AIPersonaMediaAsset).where(
                        AIPersonaMediaAsset.tenant_id == tenant_id,
                        AIPersonaMediaAsset.asset_id == asset_id,
                        AIPersonaMediaAsset.kind == kind,
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            other = (
                (
                    await db.execute(
                        select(AIPersonaMediaAsset.kind).where(
                            AIPersonaMediaAsset.tenant_id == tenant_id,
                            AIPersonaMediaAsset.asset_id == asset_id,
                        )
                    )
                )
                .scalars()
                .first()
            )
            if other is not None:
                raise MediaError(
                    "media_asset_kind_mismatch",
                    "Media asset kind does not match this reference.",
                    fields=[{"field": "avatar" if kind == "avatar" else "tags"}],
                )
            raise MediaError(
                "media_asset_not_found",
                "Media asset was not found in this tenant.",
                fields=[{"field": "avatar" if kind == "avatar" else "tags"}],
            )
        found[(kind, asset_id)] = row
    return found


async def find_asset(
    db: AsyncSession, *, tenant_id: UUID, asset_id: str, kind: str | None = None
) -> AIPersonaMediaAsset | None:
    if not asset_id_valid(asset_id):
        return None
    stmt = select(AIPersonaMediaAsset).where(
        AIPersonaMediaAsset.tenant_id == tenant_id,
        AIPersonaMediaAsset.asset_id == asset_id,
    )
    if kind is not None:
        stmt = stmt.where(AIPersonaMediaAsset.kind == kind)
    return (await db.execute(stmt)).scalars().first()


async def find_any_asset_for_kinds(
    db: AsyncSession, *, tenant_id: UUID, asset_id: str
) -> list[AIPersonaMediaAsset]:
    if not asset_id_valid(asset_id):
        return []
    result = await db.execute(
        select(AIPersonaMediaAsset)
        .where(
            AIPersonaMediaAsset.tenant_id == tenant_id,
            AIPersonaMediaAsset.asset_id == asset_id,
        )
        .order_by(AIPersonaMediaAsset.kind)
    )
    return list(result.scalars().all())


async def create_or_get_asset(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID | None,
    processed: ProcessedMedia,
) -> tuple[AIPersonaMediaAsset, bool]:
    existing = await find_asset(
        db, tenant_id=tenant_id, asset_id=processed.asset_id, kind=processed.kind
    )
    if existing is not None:
        return existing, False
    storage = PersonaMediaStorage()
    full_key = persona_media_key(tenant_id, processed.asset_id)
    thumb_key = persona_media_key(tenant_id, processed.asset_id, thumb=True, kind=processed.kind)
    storage.put(full_key, processed.canonical, content_type=processed.content_type)
    storage.put(thumb_key, processed.thumb, content_type=processed.content_type)
    row = AIPersonaMediaAsset(
        tenant_id=tenant_id,
        asset_id=processed.asset_id,
        kind=processed.kind,
        content_type=processed.content_type,
        width=processed.width,
        height=processed.height,
        bytes=len(processed.canonical),
        sha256=processed.sha256,
        object_key=full_key,
        thumb_content_type=processed.content_type,
        thumb_width=processed.thumb_width,
        thumb_height=processed.thumb_height,
        thumb_bytes=len(processed.thumb),
        thumb_sha256=processed.thumb_sha256,
        thumb_object_key=thumb_key,
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except Exception:
        delete_stored_keys([(full_key, thumb_key)], storage=storage)
        raise
    return row, True


def read_asset_bytes(
    asset: AIPersonaMediaAsset, *, thumb: bool = False, storage: PersonaMediaStorage | None = None
) -> bytes | None:
    store = storage or PersonaMediaStorage()
    key = asset.thumb_object_key if thumb else asset.object_key
    data = store.get(key)
    if data is None:
        return None
    expected = asset.thumb_sha256 if thumb else asset.sha256
    if hashlib.sha256(data).hexdigest() != expected:
        return None
    return data


def asset_read_payload(asset: AIPersonaMediaAsset) -> dict[str, Any]:
    return {
        "asset_id": asset.asset_id,
        "kind": asset.kind,
        "url": media_url(asset.asset_id),
        "thumb_url": media_url(asset.asset_id, thumb=True),
        "width": asset.width,
        "height": asset.height,
        "bytes": asset.bytes,
        "content_type": asset.content_type,
        "sha256": asset.sha256,
    }
