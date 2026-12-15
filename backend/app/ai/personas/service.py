"""Persona domain service: CRUD, versions, PHI gate, audit and tool binding.

T3 owns the HTTP layer; this service is its contract. Every mutation writes a
same-transaction audit row before commit (``persona.*``) and every authored
text field passes the deterministic local PHI detector first. Tool rules are
intent only: :meth:`resolve_tools` intersects them with the caller's actual
tools and the tenant/system ceiling through the vendored resolver.

No prompt text, matched PHI or tool arguments ever enter an audit payload.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.personas import render
from app.ai.personas.audit import (
    PERSONA_ARCHIVE,
    PERSONA_CREATE,
    PERSONA_DEFAULT_LOCK,
    PERSONA_DEFAULT_SET,
    PERSONA_DRAFT_DISCARD,
    PERSONA_DUPLICATE,
    PERSONA_LOCALE_REVIEW,
    PERSONA_PHI_ATTESTED,
    PERSONA_PHI_BLOCKED,
    PERSONA_PUBLISH,
    PERSONA_UPDATE,
    PERSONA_VERSION_RESTORE,
    audit_persona,
)
from app.ai.personas.builtins import content_hash as version_content_hash
from app.ai.personas.builtins import normalize_name
from app.ai.personas.catalog import resolve_bound_tools
from app.ai.personas.phi import scan_persona_payload
from app.ai.personas.resolve import (
    HEALTH_PERSONA_VARIABLES,
    PersonaSnapshot,
    resolve_turn_persona,
)
from app.core.errors import DomainError
from app.core.i18n import t as _translate
from app.models.persona_model import (
    ACCENT_VALUES,
    ICON_VALUES,
    AIPersona,
    AIPersonaDefault,
    AIPersonaDraft,
    AIPersonaLocale,
    AIPersonaSkillDefault,
    AIPersonaToolRule,
    AIPersonaVersion,
)
from app.models.skill_pack_model import AISkillPack, AISkillPackVersion
from app.services.audit.audit_service import log_audit_action

SCOPES = frozenset({"system", "tenant", "user"})
SKILL_ACTIVATIONS = frozenset({"always", "off"})
UNSET: Any = object()

_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$")
_AVATAR_MAX_BYTES = 98304
# Contract envelope ceilings (23-char data-URL header + base64 of the decoded cap).
_AVATAR_MAX_URL_LENGTH = 131095
_TAG_IMAGE_MAX_BYTES = 32768
_TAG_IMAGE_MAX_URL_LENGTH = 43715
_TAGS_MAX = 8
_TAG_LABEL_MAX = 32
_TAG_ICON_MAX = 16
_NAME_MAX = 40
_DESCRIPTION_MAX = 120
_LOCALE_MAX = 35
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
_MEDIA_MAX_DIMENSION = 4096
_MEDIA_MAX_PIXELS = 4096 * 4096
_AVATAR_LONG_EDGE = 1024
_TAG_LONG_EDGE = 256
_SLUG_MAX = 64
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


def _truncate_codepoints(value: str, limit: int) -> str:
    """Truncate to ``limit`` characters without leaving a lone surrogate."""
    if len(value) <= limit:
        return value
    out: list[str] = []
    for char in value:
        if 0xD800 <= ord(char) <= 0xDFFF:
            continue
        if len(out) >= limit:
            break
        out.append(char)
    return "".join(out)


def _legal_name(value: str) -> str:
    cleaned = " ".join(str(value or "").split())
    if not cleaned or len(cleaned) > _NAME_MAX:
        raise PersonaError(
            "name_invalid",
            "Name must be 1-40 characters.",
            fields=[{"field": "name"}],
        )
    return cleaned


def slugify_key(name: str) -> str:
    """Deterministic contract slug within 2-64 chars (plan 87c §4.2)."""
    ascii_name = (
        unicodedata.normalize("NFKD", normalize_name(name))
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    base = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")
    base = _truncate_codepoints(base, _SLUG_MAX).strip("-")
    if len(base) < 2:
        base = f"{base or 'p'}-persona"
    base = _truncate_codepoints(base, _SLUG_MAX).strip("-")
    if len(base) < 2:
        base = "persona"
    if not _SLUG_RE.fullmatch(base):
        base = "persona"
    return base


def _validate_locale_code(value: str, *, code: str = "locale_invalid") -> str:
    locale = (value or "").strip()
    if len(locale) > _LOCALE_MAX or not _LOCALE_RE.fullmatch(locale):
        raise PersonaError(code, "Locale must be a 2-35 character language tag.")
    return locale


def _validate_icon_accent(icon: str, accent: str) -> None:
    if icon not in ICON_VALUES:
        raise PersonaError(
            "icon_invalid",
            "Unknown persona icon.",
            fields=[{"field": "icon"}],
        )
    if accent not in ACCENT_VALUES:
        raise PersonaError(
            "accent_invalid",
            "Unknown persona accent.",
            fields=[{"field": "accent"}],
        )


class PersonaError(DomainError):
    """Typed persona failure carrying a stable machine ``code``."""

    status_code = 422

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        status_code: int | None = None,
        fields: Sequence[Mapping[str, Any]] | None = None,
        meta: Mapping[str, Any] | None = None,
    ):
        super().__init__(detail)
        self.code = code
        self.fields = [dict(item) for item in (fields or [])]
        self.meta = dict(meta or {})
        if status_code is not None:
            self.status_code = status_code


def _scope_shape(scope: str, tenant_id: UUID | None, user_id: UUID | None) -> None:
    if scope not in SCOPES:
        raise PersonaError("scope_invalid", "Unknown persona scope.")
    if scope == "system" and (tenant_id is not None or user_id is not None):
        raise PersonaError("scope_invalid", "System personas carry no tenant or user.")
    if scope == "tenant" and (tenant_id is None or user_id is not None):
        raise PersonaError("scope_invalid", "Tenant personas require only a tenant.")
    if scope == "user" and (tenant_id is None or user_id is None):
        raise PersonaError("scope_invalid", "User personas require a tenant and owner.")


def _coerce_tool_rules(
    rules: Mapping[str, str] | Iterable[Mapping[str, Any]] | None,
) -> dict[str, str]:
    if rules is None:
        return {}
    if isinstance(rules, Mapping):
        result: dict[str, str] = {}
        for raw_key, raw_value in rules.items():
            key = str(raw_key)
            mode = str(raw_value)
            if not key:
                raise PersonaError(
                    "tool_rule_invalid",
                    "A tool rule is missing tool_key.",
                    fields=[{"field": "tool_rules"}],
                )
            if mode not in {"inherit", "allow", "deny"}:
                raise PersonaError(
                    "tool_rule_invalid",
                    f"Invalid tool rule mode {mode!r}.",
                    fields=[{"field": "tool_rules", "tool_key": key}],
                )
            if key in result:
                raise PersonaError(
                    "tool_rule_duplicate",
                    f"Duplicate tool rule for '{key}'.",
                    fields=[{"field": "tool_rules", "tool_key": key}],
                )
            result[key] = mode
        return result
    result = {}
    for rule in rules:
        key = str(rule.get("tool_key") or "")
        mode = str(rule.get("mode") or "inherit")
        if not key:
            raise PersonaError("tool_rule_invalid", "A tool rule is missing tool_key.")
        if mode not in {"inherit", "allow", "deny"}:
            raise PersonaError("tool_rule_invalid", f"Invalid tool rule mode {mode!r}.")
        if key in result:
            raise PersonaError(
                "tool_rule_duplicate",
                f"Duplicate tool rule for '{key}'.",
                fields=[{"field": "tool_rules", "tool_key": key}],
            )
        result[key] = mode
    return result


def _coerce_skill_defaults(
    defaults: Iterable[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in defaults or []:
        skill_key = str(item.get("skill_key") or "").strip()
        if not skill_key or len(skill_key) > 80:
            raise PersonaError(
                "skill_invalid",
                "A skill default needs a 1-80 character skill_key.",
                fields=[{"field": "skill_defaults"}],
            )
        if skill_key.casefold() in seen:
            raise PersonaError(
                "skill_duplicate",
                f"Duplicate skill default for '{skill_key}'.",
                fields=[{"field": "skill_defaults", "skill_key": skill_key}],
            )
        seen.add(skill_key.casefold())
        activation = str(item.get("activation") or "off")
        if activation not in SKILL_ACTIVATIONS:
            raise PersonaError(
                "activation_unsupported",
                "Health v1 supports only activation 'always' or 'off'.",
            )
        result.append(
            {
                "skill_key": skill_key,
                "activation": activation,
                "variables": dict(item.get("variables") or {}),
                "priority": int(item.get("priority") or 0),
                "skill_version_id": item.get("skill_version_id"),
            }
        )
    return result


def _project_variables_schema(template: str, schema: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate/project the server-owned ``variables_schema``.

    Unknown keys and unknown template tokens are 422; every token used by the
    template is projected into the schema so the renderer can substitute it.
    """
    provided = dict(schema or {})
    unknown = sorted(set(provided) - set(HEALTH_PERSONA_VARIABLES))
    if unknown:
        raise PersonaError(
            "unknown_variable",
            f"Unknown template variable '{unknown[0]}'.",
            fields=[{"field": "variables_schema", "categories": ["unknown_variable"]}],
        )
    try:
        render.validate_template(template, HEALTH_PERSONA_VARIABLES)
    except render.TemplateError as exc:
        raise PersonaError(exc.code, exc.message, meta={"token": exc.token}) from exc
    for match in render.TOKEN_RE.finditer(template):
        name = match.group(1)
        if name not in provided:
            provided[name] = {"required": False}
    return provided


def _magic_matches(declared: str, decoded: bytes) -> bool:
    if declared == "png":
        return decoded.startswith(b"\x89PNG\r\n\x1a\n")
    if declared == "jpeg":
        return decoded.startswith(b"\xff\xd8\xff")
    if declared == "webp":
        return len(decoded) >= 12 and decoded[:4] == b"RIFF" and decoded[8:12] == b"WEBP"
    return False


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


def _canonicalize_image(decoded: bytes, declared: str, *, long_edge: int) -> bytes:
    """Decode, bound, strip metadata and re-encode canonical pixel data."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(decoded)) as probe:
            width, height = probe.size
            if (
                width <= 0
                or height <= 0
                or width > _MEDIA_MAX_DIMENSION
                or height > _MEDIA_MAX_DIMENSION
                or width * height > _MEDIA_MAX_PIXELS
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
            return buffer.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise PersonaError(
            "avatar_invalid",
            "Image could not be decoded or is not a single still image.",
        ) from exc


def _validate_data_url(
    raw: Any,
    *,
    max_bytes: int,
    max_length: int,
    code_prefix: str,
    fields: list[dict[str, Any]],
    long_edge: int = _AVATAR_LONG_EDGE,
) -> str:
    if not isinstance(raw, str):
        raise PersonaError(
            f"{code_prefix}_invalid",
            "Image must be a png, jpeg or webp base64 data URL.",
            fields=fields,
        )
    data_url = raw.strip()
    if len(data_url) > max_length:
        raise PersonaError(
            f"{code_prefix}_too_large",
            "Image data URL is too large.",
            fields=fields,
        )
    match = _DATA_URL_RE.fullmatch(data_url)
    if match is None:
        raise PersonaError(
            f"{code_prefix}_invalid",
            "Image must be a png, jpeg or webp base64 data URL.",
            fields=fields,
        )
    declared = match.group(1)
    payload = data_url.split(",", 1)[1]
    # Pre-decode guard: reject obviously oversized payloads before allocating
    # the decoded buffer (plan 244 §A media contract).
    approximate = (len(payload) * 3) // 4
    if approximate > max_bytes + 4:
        raise PersonaError(
            f"{code_prefix}_too_large",
            f"Decoded image must be at most {max_bytes} bytes.",
            fields=fields,
        )
    try:
        decoded = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PersonaError(
            f"{code_prefix}_invalid",
            "Image data URL contains invalid base64.",
            fields=fields,
        ) from exc
    if len(decoded) > max_bytes:
        raise PersonaError(
            f"{code_prefix}_too_large",
            f"Decoded image must be at most {max_bytes} bytes.",
            fields=fields,
        )
    if not _magic_matches(declared, decoded):
        raise PersonaError(
            f"{code_prefix}_type_mismatch",
            "Image bytes do not match the declared media type.",
            fields=fields,
        )
    try:
        canonical = _canonicalize_image(decoded, declared, long_edge=long_edge)
    except PersonaError as exc:
        code = "avatar_invalid"
        if code_prefix != "avatar":
            code = f"{code_prefix}_invalid"
        raise PersonaError(code, str(exc), fields=fields) from exc
    if len(canonical) > max_bytes:
        raise PersonaError(
            f"{code_prefix}_too_large",
            "Re-encoded image exceeds the decoded media cap.",
            fields=fields,
        )
    encoded = base64.b64encode(canonical).decode("ascii")
    return f"data:image/{declared};base64,{encoded}"


def _validate_avatar(avatar: Any) -> dict[str, Any] | None:
    if avatar is None:
        return None
    if hasattr(avatar, "model_dump"):
        avatar = avatar.model_dump()
    if not isinstance(avatar, Mapping):
        raise PersonaError(
            "avatar_invalid",
            "Avatar must be an object with a data_url.",
            fields=[{"field": "avatar"}],
        )
    extra = sorted(set(avatar) - {"data_url"})
    if extra or "data_url" not in avatar:
        raise PersonaError(
            "avatar_invalid",
            "Avatar must contain only data_url.",
            fields=[{"field": "avatar"}],
        )
    data_url = _validate_data_url(
        avatar.get("data_url"),
        max_bytes=_AVATAR_MAX_BYTES,
        max_length=_AVATAR_MAX_URL_LENGTH,
        code_prefix="avatar",
        fields=[{"field": "avatar"}],
        long_edge=_AVATAR_LONG_EDGE,
    )
    return {"data_url": data_url}


def _validate_tags(tags: Any) -> list[dict[str, Any]]:
    if tags is None:
        return []
    if not isinstance(tags, (list, tuple)):
        raise PersonaError(
            "tags_invalid",
            "Tags must be a list.",
            fields=[{"field": "tags"}],
        )
    if len(tags) > _TAGS_MAX:
        raise PersonaError(
            "tags_too_many",
            f"At most {_TAGS_MAX} tags are allowed.",
            fields=[{"field": "tags"}],
        )
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(tags):
        fields: list[dict[str, Any]] = [{"field": "tags", "index": index}]
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump()
        if not isinstance(raw, Mapping):
            raise PersonaError(
                "tag_invalid",
                "Each tag must be an object with a label.",
                fields=fields,
            )
        extra = sorted(set(raw) - {"label", "icon", "image_url"})
        if extra:
            raise PersonaError(
                "tag_invalid",
                "Tag carries an unknown field.",
                fields=fields,
            )
        label = raw.get("label")
        if not isinstance(label, str):
            raise PersonaError(
                "tag_label_invalid",
                f"Tag label must be 1-{_TAG_LABEL_MAX} characters.",
                fields=fields,
            )
        trimmed_label = label.strip()
        if not trimmed_label or len(trimmed_label) > _TAG_LABEL_MAX:
            raise PersonaError(
                "tag_label_invalid",
                f"Tag label must be 1-{_TAG_LABEL_MAX} characters.",
                fields=fields,
            )
        folded = trimmed_label.casefold()
        if folded in seen:
            raise PersonaError(
                "tag_duplicate",
                "Tag labels must be unique case-insensitively.",
                fields=fields,
            )
        seen.add(folded)
        item: dict[str, Any] = {"label": trimmed_label}
        icon = raw.get("icon")
        if icon is not None:
            if not isinstance(icon, str):
                raise PersonaError(
                    "tag_invalid",
                    "Tag icon must be a string.",
                    fields=fields,
                )
            trimmed_icon = icon.strip()
            if trimmed_icon:
                if len(trimmed_icon) > _TAG_ICON_MAX:
                    raise PersonaError(
                        "tag_icon_too_long",
                        f"Tag icon must be at most {_TAG_ICON_MAX} characters.",
                        fields=fields,
                    )
                item["icon"] = trimmed_icon
        image_url = raw.get("image_url")
        if image_url is not None:
            trimmed_image = image_url.strip() if isinstance(image_url, str) else image_url
            if trimmed_image != "":
                item["image_url"] = _validate_data_url(
                    trimmed_image,
                    max_bytes=_TAG_IMAGE_MAX_BYTES,
                    max_length=_TAG_IMAGE_MAX_URL_LENGTH,
                    code_prefix="tag_image",
                    fields=fields,
                    long_edge=_TAG_LONG_EDGE,
                )
        normalized.append(item)
    return normalized


def _validate_metadata(
    *,
    name: str,
    description: str,
    language_notes: str,
    response_language: str,
    default_locale: str = "en",
    icon: str = "sparkles",
    accent: str = "neutral",
    avatar: Any = None,
    tags: Any = None,
    avatar_normalized: bool = False,
    tags_normalized: bool = False,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not name or len(name) > _NAME_MAX:
        raise PersonaError(
            "name_invalid",
            "Name must be 1-40 characters.",
            fields=[{"field": "name"}],
        )
    if len(description) > _DESCRIPTION_MAX:
        raise PersonaError(
            "description_too_long",
            "Description must be at most 120 characters.",
            fields=[{"field": "description"}],
        )
    if len(language_notes) > 500:
        raise PersonaError(
            "language_notes_too_long",
            "Language notes must be at most 500 characters.",
            fields=[{"field": "language_notes"}],
        )
    _validate_locale_code(default_locale, code="default_locale_invalid")
    if response_language != "auto":
        _validate_locale_code(response_language, code="response_language_invalid")
    _validate_icon_accent(icon, accent)
    normalized_avatar = avatar if avatar_normalized else _validate_avatar(avatar)
    normalized_tags = (
        [dict(tag) for tag in (tags or [])] if tags_normalized else _validate_tags(tags)
    )
    return normalized_avatar, normalized_tags


def _has_media(avatar: Any, tags: Any) -> bool:
    if avatar:
        return True
    for tag in tags or ():
        if isinstance(tag, Mapping) and tag.get("image_url"):
            return True
        if hasattr(tag, "image_url") and tag.image_url:
            return True
    return False


def _media_hash(avatar: Any, tags: Any) -> str:
    canonical = json.dumps(
        {"avatar": avatar, "tags": tags}, sort_keys=True, ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _identity_snapshot(
    *,
    name: str,
    description: str,
    icon: str,
    accent: str,
    avatar: Any,
    tags: Any,
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "icon": icon,
        "accent": accent,
        "avatar": dict(avatar) if isinstance(avatar, Mapping) else avatar,
        "tags": [dict(tag) for tag in (tags or []) if isinstance(tag, Mapping)],
    }


def _version_body(
    *,
    prompt_template: str,
    template_engine: str,
    variables_schema: Mapping[str, Any],
    response_language: str,
    language_notes: str,
    generation_config: Mapping[str, Any] | None,
    tool_rules: Mapping[str, str],
    default_locale: str = "en",
    skill_defaults: Sequence[Mapping[str, Any]] = (),
    locale_variants: Sequence[Mapping[str, Any]] = (),
    identity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "prompt_template": prompt_template,
        "template_engine": template_engine,
        "variables_schema": dict(variables_schema),
        "response_language": response_language,
        "language_notes": language_notes,
        "generation_config": dict(generation_config or {}),
        "default_locale": default_locale,
        "content_hash": version_content_hash(
            prompt_template=prompt_template,
            response_language=response_language,
            language_notes=language_notes,
            tool_rules=dict(tool_rules),
            generation_config=dict(generation_config or {}),
            default_locale=default_locale,
            skill_defaults=[dict(item) for item in skill_defaults],
            locale_variants=[dict(item) for item in locale_variants],
            identity=dict(identity) if identity is not None else None,
        ),
    }


def _changed_fields(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    return sorted(key for key, value in after.items() if before.get(key) != value)


class PersonaService:
    """Scoped persona CRUD and turn helpers (T3 calls this from the API)."""

    def __init__(self, db: AsyncSession):
        self.db = db

    # ------------------------------------------------------------------
    # Visibility / reads
    # ------------------------------------------------------------------

    @staticmethod
    def _visible_filter(tenant_id: UUID, user_id: UUID):
        return or_(
            and_(AIPersona.scope == "system"),
            and_(AIPersona.scope == "tenant", AIPersona.tenant_id == tenant_id),
            and_(
                AIPersona.scope == "user",
                AIPersona.tenant_id == tenant_id,
                AIPersona.user_id == user_id,
            ),
        )

    async def get_visible(
        self, persona_id: UUID, *, tenant_id: UUID, user_id: UUID, include_deleted: bool = False
    ) -> AIPersona | None:
        stmt = select(AIPersona).where(
            AIPersona.id == persona_id, self._visible_filter(tenant_id, user_id)
        )
        if not include_deleted:
            stmt = stmt.where(AIPersona.deleted_at.is_(None))
        result = await self.db.execute(stmt)
        return result.scalars().first()

    async def list_visible(
        self, *, tenant_id: UUID, user_id: UUID, include_archived: bool = True
    ) -> list[AIPersona]:
        stmt = select(AIPersona).where(
            AIPersona.deleted_at.is_(None), self._visible_filter(tenant_id, user_id)
        )
        if not include_archived:
            stmt = stmt.where(AIPersona.status != "archived")
        result = await self.db.execute(stmt.order_by(AIPersona.scope, AIPersona.name_normalized))
        return list(result.scalars().all())

    async def list_versions(self, persona_id: UUID) -> list[AIPersonaVersion]:
        result = await self.db.execute(
            select(AIPersonaVersion)
            .where(AIPersonaVersion.persona_id == persona_id)
            .order_by(AIPersonaVersion.version.desc())
        )
        return list(result.scalars().all())

    async def get_draft(self, persona_id: UUID) -> AIPersonaDraft | None:
        result = await self.db.execute(
            select(AIPersonaDraft).where(AIPersonaDraft.persona_id == persona_id)
        )
        return result.scalars().first()

    async def _version_assets(
        self, version: AIPersonaVersion | None
    ) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, Any]]]:
        if version is None:
            return {}, [], []
        rules = {
            row.tool_key: row.mode
            for row in (
                await self.db.execute(
                    select(AIPersonaToolRule).where(AIPersonaToolRule.version_id == version.id)
                )
            )
            .scalars()
            .all()
        }
        skills = [
            {
                "skill_key": row.skill_key,
                "skill_version_id": row.skill_version_id,
                "activation": row.activation,
                "variables": dict(row.variables or {}),
                "priority": row.priority,
            }
            for row in (
                await self.db.execute(
                    select(AIPersonaSkillDefault)
                    .where(AIPersonaSkillDefault.version_id == version.id)
                    .order_by(AIPersonaSkillDefault.priority, AIPersonaSkillDefault.skill_key)
                )
            )
            .scalars()
            .all()
        ]
        locales = [
            {
                "locale": row.locale,
                "name": row.name,
                "description": row.description,
                "language_notes": row.language_notes,
            }
            for row in (
                await self.db.execute(
                    select(AIPersonaLocale)
                    .where(AIPersonaLocale.version_id == version.id)
                    .order_by(AIPersonaLocale.locale, AIPersonaLocale.revision.desc())
                )
            )
            .scalars()
            .all()
        ]
        return rules, skills, locales

    async def _locale_provenance(
        self, version: AIPersonaVersion | None
    ) -> dict[str, dict[str, Any]]:
        if version is None:
            return {}
        rows = (
            (
                await self.db.execute(
                    select(AIPersonaLocale).where(AIPersonaLocale.version_id == version.id)
                )
            )
            .scalars()
            .all()
        )
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            result[row.locale] = {
                "source": row.source,
                "source_hash": row.source_hash,
                "content_hash": row.content_hash,
                "reviewed_by": row.reviewed_by,
                "reviewed_at": row.reviewed_at,
            }
        return result

    async def _validate_skill_defaults(
        self,
        skills: Sequence[Mapping[str, Any]],
        *,
        tenant_id: UUID | None,
        user_id: UUID | None,
    ) -> None:
        if not skills:
            return
        visible = or_(
            AISkillPack.scope == "system",
            and_(
                AISkillPack.scope == "tenant",
                AISkillPack.tenant_id == tenant_id,
            ),
            and_(
                AISkillPack.scope == "user",
                AISkillPack.tenant_id == tenant_id,
                AISkillPack.user_id == user_id,
            ),
        )
        for item in skills:
            skill_key = str(item.get("skill_key") or "")
            version_id = item.get("skill_version_id")
            stmt = (
                select(AISkillPack, AISkillPackVersion)
                .join(AISkillPackVersion, AISkillPackVersion.pack_id == AISkillPack.id)
                .where(
                    visible,
                    AISkillPack.status == "published",
                    AISkillPack.key == skill_key,
                    AISkillPackVersion.published_at.is_not(None),
                )
            )
            if version_id is not None:
                stmt = stmt.where(AISkillPackVersion.id == version_id)
            found = (await self.db.execute(stmt.limit(1))).first()
            if found is None:
                raise PersonaError(
                    "skill_unavailable",
                    f"Skill pack '{skill_key}' is not a visible published pack.",
                    fields=[
                        {
                            "field": "skill_defaults",
                            "skill_key": skill_key,
                            **(
                                {"skill_version_id": str(version_id)}
                                if version_id is not None
                                else {}
                            ),
                        }
                    ],
                )

    async def _lock_persona(self, persona: AIPersona) -> AIPersona:
        result = await self.db.execute(
            select(AIPersona).where(AIPersona.id == persona.id).with_for_update()
        )
        locked = result.scalars().first()
        return locked or persona

    def _stage_initial_draft(
        self,
        persona: AIPersona,
        version: AIPersonaVersion,
        *,
        name: str,
        description: str,
        icon: str,
        accent: str,
        avatar: Any,
        tags: Any,
        actor_id: UUID | None,
    ) -> None:
        """Stage the initial unpublished admin version as the persona draft.

        Admin create/duplicate produce an unpublished version 1; giving it a
        draft row keeps has_draft/revision/discard semantics consistent with
        every later admin edit (no orphan version 1 behind the first PATCH).
        """
        self.db.add(
            AIPersonaDraft(
                persona_id=persona.id,
                revision=1,
                base_version_id=None,
                version_id=version.id,
                name=name,
                description=description,
                icon=icon,
                accent=accent,
                avatar=avatar,
                tags=list(tags or []),
                created_by=actor_id,
                updated_by=actor_id,
            )
        )

    # ------------------------------------------------------------------
    # PHI gate
    # ------------------------------------------------------------------

    async def _audit_phi_blocked(
        self,
        *,
        scope: str,
        tenant_id: UUID,
        user_id: UUID,
        persona_id: UUID | None,
        verdict,
    ) -> None:
        await log_audit_action(
            tenant_id=tenant_id,
            user_id=user_id,
            action=PERSONA_PHI_BLOCKED,
            resource_type="persona",
            resource_id=persona_id,
            outcome="denied",
            new_value={
                "scope": scope,
                "fields": verdict.field_names,
                "categories": sorted(
                    {category for item in verdict.fields for category in item["categories"]}
                ),
                "content_hash": verdict.content_hash,
                "detector_version": verdict.detector_version,
            },
            required=False,
        )

    async def check_phi(
        self,
        *,
        scope: str,
        tenant_id: UUID | None,
        user_id: UUID | None,
        persona_id: UUID | None,
        name: str,
        description: str,
        prompt_template: str,
        language_notes: str,
        locale_variants: Iterable[Mapping[str, Any]] = (),
        skill_defaults: Iterable[Mapping[str, Any]] = (),
        tags: Iterable[Mapping[str, Any]] = (),
        avatar: Any = None,
        phi_attestation: bool = False,
        media_attestation_required: bool = True,
    ) -> None:
        """Apply the scoped save policy from plan 87c §4.7.

        Authored tag labels/icons are scanned like name/description. Avatar and
        tag image bytes cannot be scanned as text, so any media-bearing save
        requires ``phi_attestation`` explicitly covering image content and
        metadata (plan 247 §1).
        """
        tags_list = [dict(tag) for tag in (tags or ()) if isinstance(tag, Mapping)]
        skill_variables: dict[str, Any] = {}
        for item in skill_defaults:
            skill_key = str(item.get("skill_key") or "skill")
            skill_variables[skill_key] = dict(item.get("variables") or {})
        verdict = scan_persona_payload(
            name=name,
            description=description,
            prompt_template=prompt_template,
            language_notes=language_notes,
            locale_variants=locale_variants,
            skill_variables=skill_variables or None,
            tags=tags_list,
        )
        media_hash = None
        if _has_media(avatar, tags_list):
            media_hash = _media_hash(avatar, tags_list)
        if verdict.blocked:
            if scope in {"system", "tenant"}:
                await self._audit_phi_blocked(
                    scope=scope,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    persona_id=persona_id,
                    verdict=verdict,
                )
                raise PersonaError(
                    "phi_detected",
                    "This text may contain patient information and cannot be saved at this scope.",
                    fields=verdict.fields,
                    meta={
                        "detector_version": verdict.detector_version,
                        "content_hash": verdict.content_hash,
                    },
                )
            if not phi_attestation:
                await self._audit_phi_blocked(
                    scope=scope,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    persona_id=persona_id,
                    verdict=verdict,
                )
                raise PersonaError(
                    "phi_attestation_required",
                    "This looks like it may contain a patient identifier. Confirm to save anyway.",
                    fields=verdict.fields,
                    meta={
                        "detector_version": verdict.detector_version,
                        "content_hash": verdict.content_hash,
                    },
                )
            await audit_persona(
                self.db,
                action=PERSONA_PHI_ATTESTED,
                tenant_id=tenant_id,
                user_id=user_id,
                resource_id=persona_id,
                scope=scope,
                content_hash=verdict.content_hash,
                changed=verdict.field_names,
                required=True,
            )
        if media_hash is not None and media_attestation_required:
            if not phi_attestation:
                await self._audit_phi_blocked(
                    scope=scope,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    persona_id=persona_id,
                    verdict=verdict,
                )
                raise PersonaError(
                    "phi_attestation_required",
                    "Confirm that the avatar/tag image content and metadata "
                    "contain no patient information.",
                    fields=[
                        {"field": "avatar", "categories": ["media_content"]}
                        if avatar
                        else {"field": "tags", "categories": ["media_content"]}
                    ],
                    meta={
                        "detector_version": verdict.detector_version,
                        "content_hash": media_hash,
                    },
                )
            await audit_persona(
                self.db,
                action=PERSONA_PHI_ATTESTED,
                tenant_id=tenant_id,
                user_id=user_id,
                resource_id=persona_id,
                scope=scope,
                content_hash=media_hash,
                changed=["avatar", "tags"],
                required=True,
            )

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def _new_version(
        self,
        *,
        persona: AIPersona,
        version_number: int,
        name: str,
        description: str,
        prompt_template: str,
        template_engine: str,
        variables_schema: Mapping[str, Any],
        response_language: str,
        language_notes: str,
        generation_config: Mapping[str, Any] | None,
        tool_rules: Mapping[str, str],
        locale_variants: Iterable[Mapping[str, Any]],
        skill_defaults: Iterable[Mapping[str, Any]],
        actor_id: UUID | None,
        publish: bool,
        default_locale: str = "en",
        identity: Mapping[str, Any] | None = None,
        locale_sources: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> AIPersonaVersion:
        variants = [dict(v) for v in (locale_variants or [])]
        skills = [dict(s) for s in (skill_defaults or [])]
        body = _version_body(
            prompt_template=prompt_template,
            template_engine=template_engine,
            variables_schema=variables_schema,
            response_language=response_language,
            language_notes=language_notes,
            generation_config=generation_config,
            tool_rules=tool_rules,
            default_locale=default_locale,
            skill_defaults=skills,
            locale_variants=variants,
            identity=identity,
        )
        now = datetime.now(UTC)
        version = AIPersonaVersion(
            persona_id=persona.id,
            version=version_number,
            default_locale=default_locale,
            prompt_template=prompt_template,
            template_engine=template_engine,
            variables_schema=dict(variables_schema),
            response_language=response_language,
            language_notes=language_notes,
            generation_config=dict(generation_config or {}),
            identity=dict(identity) if identity is not None else None,
            content_hash=body["content_hash"],
            published_at=now if publish else None,
            created_by=actor_id,
        )
        self.db.add(version)
        await self.db.flush()
        for tool_key, mode in sorted(tool_rules.items()):
            self.db.add(AIPersonaToolRule(version_id=version.id, tool_key=tool_key, mode=mode))
        for item in skills:
            self.db.add(
                AIPersonaSkillDefault(
                    version_id=version.id,
                    skill_key=item["skill_key"],
                    skill_version_id=item.get("skill_version_id"),
                    activation=item["activation"],
                    variables=item.get("variables") or {},
                    priority=item.get("priority") or 0,
                )
            )
        seen_locales: set[str] = set()
        for variant in variants:
            if variant.get("prompt_template"):
                raise PersonaError(
                    "localized_prompt_unsupported",
                    "Health v1 localizes metadata only, never the prompt.",
                )
            locale = _validate_locale_code(str(variant.get("locale") or ""))
            if locale.casefold() in seen_locales:
                raise PersonaError(
                    "locale_duplicate",
                    "Locale codes must be unique.",
                    fields=[{"field": "locales", "locale": locale}],
                )
            seen_locales.add(locale.casefold())
            variant_name = _legal_name(str(variant.get("name") or name))
            raw_description = variant.get("description")
            variant_description = _truncate_codepoints(
                str(raw_description) if raw_description is not None else description,
                _DESCRIPTION_MAX,
            )
            variant_notes = str(variant.get("language_notes") or "")
            if len(variant_notes) > 500:
                raise PersonaError(
                    "language_notes_too_long",
                    "Language notes must be at most 500 characters.",
                    fields=[{"field": "locale_variants"}],
                )
            payload = {
                "name": variant_name,
                "description": variant_description,
                "language_notes": variant_notes,
            }
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
            previous = (locale_sources or {}).get(locale) or {}
            source = str(previous.get("source") or "authored")
            if source not in {"authored", "machine"}:
                source = "authored"
            # Provenance/review carry over only while the locale content (and
            # therefore its content hash) is byte-identical. Editing a reviewed
            # machine locale resets the review and records the new source hash
            # (origin provenance stays machine, review attestation is cleared).
            previous_digest = previous.get("content_hash") or previous.get("source_hash")
            unchanged = bool(previous) and previous_digest == digest
            if unchanged:
                source_hash = str(previous.get("source_hash") or digest)
                reviewed_by = previous.get("reviewed_by")
                reviewed_at = previous.get("reviewed_at")
            else:
                source_hash = digest
                reviewed_by = None
                reviewed_at = None
            self.db.add(
                AIPersonaLocale(
                    version_id=version.id,
                    locale=locale,
                    revision=1,
                    name=variant_name,
                    description=variant_description,
                    language_notes=variant_notes,
                    prompt_template=None,
                    status="published" if publish else "draft",
                    source=source,
                    source_hash=source_hash,
                    reviewed_by=reviewed_by,
                    reviewed_at=reviewed_at,
                    content_hash=digest,
                )
            )
        if publish:
            persona.current_version_id = version.id
            persona.status = "published"
        return version

    async def create(
        self,
        *,
        scope: str,
        tenant_id: UUID | None,
        user_id: UUID | None,
        actor_id: UUID | None,
        name: str,
        description: str = "",
        icon: str = "sparkles",
        accent: str = "neutral",
        avatar: Any = None,
        tags: Any = None,
        prompt_template: str = "",
        default_locale: str = "en",
        response_language: str = "auto",
        language_notes: str = "",
        tool_rules: Mapping[str, str] | Iterable[Mapping[str, Any]] | None = None,
        skill_defaults: Iterable[Mapping[str, Any]] | None = None,
        locale_variants: Iterable[Mapping[str, Any]] | None = None,
        generation_config: Mapping[str, Any] | None = None,
        template_engine: str = "restricted",
        phi_attestation: bool = False,
        available_tool_keys: Iterable[str] | None = None,
        media_attestation_required: bool = True,
    ) -> AIPersona:
        _scope_shape(scope, tenant_id, user_id)
        if template_engine != "restricted":
            raise PersonaError(
                "unsupported_engine",
                "Only the restricted template engine is accepted.",
                status_code=422,
            )
        name = _legal_name(name)
        if len(description) > _DESCRIPTION_MAX:
            raise PersonaError(
                "description_too_long",
                "Description must be at most 120 characters.",
                fields=[{"field": "description"}],
            )
        normalized_avatar, normalized_tags = _validate_metadata(
            name=name,
            description=description,
            language_notes=language_notes,
            default_locale=default_locale,
            icon=icon,
            accent=accent,
            response_language=response_language,
            avatar=avatar,
            tags=tags,
        )
        variables_schema = _project_variables_schema(prompt_template, {})
        rules = _coerce_tool_rules(tool_rules)
        if available_tool_keys is not None:
            unavailable = sorted(set(rules) - set(available_tool_keys))
            if unavailable:
                raise PersonaError(
                    "tool_unavailable",
                    f"Tool '{unavailable[0]}' is not available to this persona.",
                    fields=[{"field": "tool_rules", "tool_key": unavailable[0]}],
                )
        skills = _coerce_skill_defaults(skill_defaults)
        await self._validate_skill_defaults(skills, tenant_id=tenant_id, user_id=user_id)
        variants = [dict(item) for item in (locale_variants or [])]
        await self.check_phi(
            scope=scope,
            tenant_id=tenant_id,
            user_id=user_id,
            persona_id=None,
            name=name,
            description=description,
            prompt_template=prompt_template,
            language_notes=language_notes,
            locale_variants=variants,
            skill_defaults=skills,
            tags=normalized_tags,
            avatar=normalized_avatar,
            phi_attestation=phi_attestation,
            media_attestation_required=media_attestation_required,
        )
        identity = _identity_snapshot(
            name=name,
            description=description,
            icon=icon,
            accent=accent,
            avatar=normalized_avatar,
            tags=normalized_tags,
        )
        persona = AIPersona(
            key=slugify_key(name),
            scope=scope,
            tenant_id=tenant_id,
            user_id=user_id,
            name=name,
            name_normalized=normalize_name(name),
            description=description,
            icon=icon,
            accent=accent,
            avatar=normalized_avatar,
            tags=normalized_tags,
            status="draft",
            copyable=True,
            created_by=actor_id,
            updated_by=actor_id,
        )
        self.db.add(persona)
        try:
            await self.db.flush()
        except IntegrityError as exc:
            await self.db.rollback()
            raise PersonaError(
                "duplicate_name",
                "A persona with this name already exists in this scope.",
                status_code=409,
            ) from exc
        version = await self._new_version(
            persona=persona,
            version_number=1,
            name=name,
            description=description,
            prompt_template=prompt_template,
            template_engine=template_engine,
            variables_schema=variables_schema,
            response_language=response_language,
            language_notes=language_notes,
            generation_config=generation_config,
            tool_rules=rules,
            locale_variants=variants,
            skill_defaults=skills,
            actor_id=actor_id,
            publish=scope == "user",
            default_locale=default_locale,
            identity=identity,
        )
        if scope != "user":
            self._stage_initial_draft(
                persona,
                version,
                name=name,
                description=description,
                icon=icon,
                accent=accent,
                avatar=normalized_avatar,
                tags=normalized_tags,
                actor_id=actor_id,
            )
        await audit_persona(
            self.db,
            action=PERSONA_CREATE,
            tenant_id=tenant_id,
            user_id=actor_id,
            resource_id=persona.id,
            scope=scope,
            version=version.version,
            content_hash=version.content_hash,
            changed=["created"],
        )
        await self.db.commit()
        await self.db.refresh(persona)
        return persona

    async def update(
        self,
        persona: AIPersona,
        *,
        actor_id: UUID | None,
        template_engine: str | None = None,
        name: str | None = None,
        description: str | None = None,
        icon: str | None = None,
        accent: str | None = None,
        avatar: Any = UNSET,
        tags: Any = UNSET,
        prompt_template: str | None = None,
        default_locale: str | None = None,
        response_language: str | None = None,
        language_notes: str | None = None,
        tool_rules: Mapping[str, str] | Iterable[Mapping[str, Any]] | None = None,
        skill_defaults: Iterable[Mapping[str, Any]] | None = None,
        locale_variants: Iterable[Mapping[str, Any]] | None = None,
        generation_config: Mapping[str, Any] | None = None,
        phi_attestation: bool = False,
        available_tool_keys: Iterable[str] | None = None,
        expected_draft_revision: int | None = None,
        media_attestation_required: bool = True,
    ) -> AIPersonaVersion:
        if template_engine is not None and template_engine != "restricted":
            raise PersonaError(
                "unsupported_engine",
                "Only the restricted template engine is accepted.",
                status_code=422,
            )
        if persona.scope != "user":
            persona = await self._lock_persona(persona)
        versions = await self.list_versions(persona.id)
        latest = versions[0] if versions else None
        existing_draft = await self.get_draft(persona.id) if persona.scope != "user" else None
        if expected_draft_revision is not None:
            current_revision = existing_draft.revision if existing_draft is not None else 0
            if current_revision != expected_draft_revision:
                raise PersonaError(
                    "draft_conflict",
                    "The persona draft changed since it was loaded.",
                    status_code=409,
                    meta={"current_revision": current_revision},
                )
        base_name = existing_draft.name if existing_draft is not None else persona.name
        base_description = (
            existing_draft.description if existing_draft is not None else persona.description
        )
        base_icon = existing_draft.icon if existing_draft is not None else persona.icon
        base_accent = existing_draft.accent if existing_draft is not None else persona.accent
        base_avatar = existing_draft.avatar if existing_draft is not None else persona.avatar
        base_tags = (
            list(existing_draft.tags or [])
            if existing_draft is not None
            else list(persona.tags or [])
        )
        next_name = _legal_name(name) if name is not None else base_name
        next_description = description if description is not None else base_description
        next_icon = icon if icon is not None else base_icon
        next_accent = accent if accent is not None else base_accent
        next_prompt = (
            prompt_template
            if prompt_template is not None
            else (latest.prompt_template if latest else "")
        )
        next_default_locale = (
            default_locale
            if default_locale is not None
            else (latest.default_locale if latest else "en")
        )
        next_language = (
            response_language
            if response_language is not None
            else (latest.response_language if latest else "auto")
        )
        next_notes = (
            language_notes
            if language_notes is not None
            else (latest.language_notes if latest else "")
        )
        next_avatar = base_avatar if avatar is UNSET else avatar
        next_tags = base_tags if tags is UNSET else tags
        normalized_avatar, normalized_tags = _validate_metadata(
            name=next_name,
            description=next_description,
            language_notes=next_notes,
            default_locale=next_default_locale,
            icon=next_icon,
            accent=next_accent,
            response_language=next_language,
            avatar=next_avatar,
            tags=next_tags,
            avatar_normalized=avatar is UNSET,
            tags_normalized=tags is UNSET,
        )
        variables_schema = _project_variables_schema(
            next_prompt, dict(latest.variables_schema or {}) if latest else {}
        )
        latest_rules, latest_skills, latest_variants = await self._version_assets(latest)
        rules = _coerce_tool_rules(tool_rules) if tool_rules is not None else latest_rules
        if available_tool_keys is not None:
            unavailable = sorted(set(rules) - set(available_tool_keys))
            if unavailable:
                raise PersonaError(
                    "tool_unavailable",
                    f"Tool '{unavailable[0]}' is not available to this persona.",
                    fields=[{"field": "tool_rules", "tool_key": unavailable[0]}],
                )
        if skill_defaults is not None:
            skills = _coerce_skill_defaults(skill_defaults)
            await self._validate_skill_defaults(
                skills, tenant_id=persona.tenant_id, user_id=persona.user_id
            )
        else:
            skills = latest_skills
        variants = (
            [dict(item) for item in locale_variants]
            if locale_variants is not None
            else latest_variants
        )
        if generation_config is None:
            next_generation_config = dict(latest.generation_config or {}) if latest else {}
        else:
            next_generation_config = dict(generation_config)
        provenance = await self._locale_provenance(latest)
        new_avatar = (
            normalized_avatar if avatar is not UNSET and normalized_avatar != base_avatar else None
        )
        new_tags = normalized_tags if tags is not UNSET and normalized_tags != base_tags else None
        await self.check_phi(
            scope=persona.scope,
            tenant_id=persona.tenant_id,
            user_id=persona.user_id or actor_id,
            persona_id=persona.id,
            name=next_name,
            description=next_description,
            prompt_template=next_prompt,
            language_notes=next_notes,
            locale_variants=variants,
            skill_defaults=skills,
            tags=normalized_tags,
            avatar=normalized_avatar,
            phi_attestation=phi_attestation,
            media_attestation_required=(
                _has_media(new_avatar, new_tags) and media_attestation_required
            ),
        )
        identity = _identity_snapshot(
            name=next_name,
            description=next_description,
            icon=next_icon,
            accent=next_accent,
            avatar=normalized_avatar,
            tags=normalized_tags,
        )
        before = {
            "name": base_name,
            "description": base_description,
            "icon": base_icon,
            "accent": base_accent,
            "avatar": base_avatar,
            "tags": base_tags,
            "prompt_template": latest.prompt_template if latest else "",
            "default_locale": latest.default_locale if latest else "en",
            "response_language": latest.response_language if latest else "auto",
            "language_notes": latest.language_notes if latest else "",
            "generation_config": dict(latest.generation_config or {}) if latest else {},
            "tool_rules": latest_rules,
            "skill_defaults": latest_skills,
            "locale_variants": latest_variants,
        }
        after = {
            "name": next_name,
            "description": next_description,
            "icon": next_icon,
            "accent": next_accent,
            "avatar": normalized_avatar,
            "tags": normalized_tags,
            "prompt_template": next_prompt,
            "default_locale": next_default_locale,
            "response_language": next_language,
            "language_notes": next_notes,
            "generation_config": next_generation_config,
            "tool_rules": rules,
            "skill_defaults": skills,
            "locale_variants": variants,
        }
        publish_now = persona.scope == "user"
        if not publish_now and next_name.casefold() != persona.name.casefold():
            duplicate = (
                (
                    await self.db.execute(
                        select(AIPersona.id).where(
                            AIPersona.scope == persona.scope,
                            AIPersona.tenant_id == persona.tenant_id,
                            AIPersona.user_id == persona.user_id,
                            AIPersona.name_normalized == normalize_name(next_name),
                            AIPersona.deleted_at.is_(None),
                            AIPersona.id != persona.id,
                        )
                    )
                )
                .scalars()
                .first()
            )
            if duplicate is not None:
                raise PersonaError(
                    "duplicate_name",
                    "A persona with this name already exists in this scope.",
                    status_code=409,
                )
        try:
            version = await self._new_version(
                persona=persona,
                version_number=(latest.version + 1) if latest else 1,
                name=next_name,
                description=next_description,
                prompt_template=next_prompt,
                template_engine="restricted",
                variables_schema=variables_schema,
                response_language=next_language,
                language_notes=next_notes,
                generation_config=next_generation_config,
                tool_rules=rules,
                locale_variants=variants,
                skill_defaults=skills,
                actor_id=actor_id,
                publish=publish_now,
                default_locale=next_default_locale,
                identity=identity,
                locale_sources=provenance,
            )
        except IntegrityError as exc:
            await self.db.rollback()
            raise PersonaError(
                "duplicate_tool_key",
                "A tool or skill key is duplicated.",
                status_code=422,
            ) from exc
        if publish_now:
            persona.name = next_name
            persona.name_normalized = normalize_name(next_name)
            persona.description = next_description
            persona.icon = next_icon
            persona.accent = next_accent
            persona.avatar = normalized_avatar
            persona.tags = normalized_tags
            persona.updated_by = actor_id
        else:
            if existing_draft is None:
                draft = AIPersonaDraft(
                    persona_id=persona.id,
                    revision=1,
                    base_version_id=(
                        persona.current_version_id
                        or (latest.id if latest is not None and latest.published_at else None)
                    ),
                    version_id=version.id,
                    name=next_name,
                    description=next_description,
                    icon=next_icon,
                    accent=next_accent,
                    avatar=normalized_avatar,
                    tags=normalized_tags,
                    created_by=actor_id,
                    updated_by=actor_id,
                )
                self.db.add(draft)
            else:
                draft = existing_draft
                draft.revision = (draft.revision or 0) + 1
                if draft.base_version_id is None:
                    draft.base_version_id = persona.current_version_id
                draft.version_id = version.id
                draft.name = next_name
                draft.description = next_description
                draft.icon = next_icon
                draft.accent = next_accent
                draft.avatar = normalized_avatar
                draft.tags = normalized_tags
                draft.updated_by = actor_id
        await audit_persona(
            self.db,
            action=PERSONA_UPDATE,
            tenant_id=persona.tenant_id,
            user_id=actor_id,
            resource_id=persona.id,
            scope=persona.scope,
            version=version.version,
            content_hash=version.content_hash,
            changed=_changed_fields(before, after),
        )
        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise PersonaError(
                "duplicate_name",
                "A persona with this name already exists in this scope.",
                status_code=409,
            ) from exc
        await self.db.refresh(persona)
        return version

    async def publish(
        self,
        persona: AIPersona,
        *,
        actor_id: UUID | None,
        version_id: UUID | None = None,
        expected_hash: str | None = None,
        expected_revision: int | None = None,
        change_note: str | None = None,
    ) -> AIPersonaVersion:
        persona = await self._lock_persona(persona)
        draft_result = await self.db.execute(
            select(AIPersonaDraft).where(AIPersonaDraft.persona_id == persona.id).with_for_update()
        )
        draft = draft_result.scalars().first()
        if expected_revision is not None:
            # CAS is unconditional: a deleted draft is revision 0, so a stale
            # publisher that expected a draft revision can never republish the
            # latest version after another admin published/discarded it.
            current_revision = draft.revision if draft is not None else 0
            if current_revision != expected_revision:
                raise PersonaError(
                    "draft_conflict",
                    "The persona draft changed since it was loaded.",
                    status_code=409,
                    meta={"current_revision": current_revision},
                )
        if draft is not None:
            if version_id is not None and draft.version_id != version_id:
                raise PersonaError(
                    "draft_conflict",
                    "The requested version is not the current draft.",
                    status_code=409,
                )
            target_id = version_id or draft.version_id
        else:
            # With no draft row only the current pointer (or an explicit
            # current-version retry) may be published; arbitrary/unpublished
            # versions must never be promoted/resurrected.
            if version_id is not None and version_id != persona.current_version_id:
                raise PersonaError(
                    "draft_conflict",
                    "The requested version is not the current draft.",
                    status_code=409,
                )
            target_id = version_id or persona.current_version_id
        if target_id is None:
            raise PersonaError("version_not_found", "No version to publish.", status_code=404)
        stmt = select(AIPersonaVersion).where(
            AIPersonaVersion.persona_id == persona.id,
            AIPersonaVersion.id == target_id,
        )
        version = (await self.db.execute(stmt)).scalars().first()
        if version is None:
            raise PersonaError("version_not_found", "No version to publish.", status_code=404)
        if expected_hash is not None and version.content_hash != expected_hash:
            raise PersonaError(
                "diff_changed",
                "The persona changed since the diff was generated.",
                status_code=409,
            )
        changed = ["published_at", "current_version_id"]
        if draft is not None:
            before = {
                "name": persona.name,
                "description": persona.description,
                "icon": persona.icon,
                "accent": persona.accent,
                "avatar": persona.avatar,
                "tags": list(persona.tags or []),
            }
            after = {
                "name": draft.name,
                "description": draft.description,
                "icon": draft.icon,
                "accent": draft.accent,
                "avatar": draft.avatar,
                "tags": list(draft.tags or []),
            }
            changed.extend(_changed_fields(before, after))
            changed.extend(["locales", "skill_defaults", "generation_config", "draft"])
            persona.name = draft.name
            persona.name_normalized = normalize_name(draft.name)
            persona.description = draft.description
            persona.icon = draft.icon
            persona.accent = draft.accent
            persona.avatar = draft.avatar
            persona.tags = list(draft.tags or [])
        version.published_at = datetime.now(UTC)
        await self.db.execute(
            AIPersonaLocale.__table__.update()
            .where(AIPersonaLocale.version_id == version.id)
            .values(status="published")
        )
        persona.current_version_id = version.id
        persona.status = "published"
        persona.updated_by = actor_id
        if draft is not None:
            await self.db.delete(draft)
        # The editor's change note rides the publish audit row (career
        # reference: ``changed=change_note``); the existing field names stay.
        note = (change_note or "").strip()
        if note:
            changed.append(note)
        await audit_persona(
            self.db,
            action=PERSONA_PUBLISH,
            tenant_id=persona.tenant_id,
            user_id=actor_id,
            resource_id=persona.id,
            scope=persona.scope,
            version=version.version,
            content_hash=version.content_hash,
            changed=changed,
        )
        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise PersonaError(
                "duplicate_name",
                "A persona with this name already exists in this scope.",
                status_code=409,
            ) from exc
        await self.db.refresh(persona)
        return version

    async def restore(
        self,
        persona: AIPersona,
        *,
        version_id: UUID,
        actor_id: UUID | None,
    ) -> AIPersonaVersion:
        """Create a new published version from a stored version snapshot.

        Restore is append-only: it copies content/locales/skills/tool rules
        AND the version's identity/media snapshot when present, promotes it to
        published (moving the pointer), and clears any pending draft in the
        same transaction with an audit row (plan 247 §1).
        """
        persona = await self._lock_persona(persona)
        target = (
            (
                await self.db.execute(
                    select(AIPersonaVersion).where(
                        AIPersonaVersion.id == version_id,
                        AIPersonaVersion.persona_id == persona.id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if target is None:
            raise PersonaError("version_not_found", "Version not found.", status_code=404)
        rules, skills, variants = await self._version_assets(target)
        provenance = await self._locale_provenance(target)
        snapshot = target.identity if isinstance(target.identity, Mapping) else {}
        next_name = _legal_name(str(snapshot.get("name") or persona.name))
        next_description = str(snapshot.get("description", persona.description) or "")
        next_icon = str(snapshot.get("icon") or persona.icon)
        next_accent = str(snapshot.get("accent") or persona.accent)
        next_avatar = snapshot.get("avatar", persona.avatar)
        next_tags = snapshot.get("tags", list(persona.tags or []))
        _validate_icon_accent(next_icon, next_accent)
        identity = _identity_snapshot(
            name=next_name,
            description=next_description,
            icon=next_icon,
            accent=next_accent,
            avatar=next_avatar,
            tags=next_tags,
        )
        # Snapshot the source content before clearing staged versions so
        # restoring an unpublished staged version still copies its full data.
        target_version_number = target.version
        target_prompt = target.prompt_template
        target_engine = target.template_engine
        target_variables = dict(target.variables_schema or {})
        target_response_language = target.response_language
        target_language_notes = target.language_notes
        target_generation = dict(target.generation_config or {})
        target_default_locale = target.default_locale or "en"
        draft = await self.get_draft(persona.id)
        if draft is not None:
            await self.db.delete(draft)
        await self._delete_staged_versions(persona)
        await self.db.flush()
        versions = await self.list_versions(persona.id)
        next_version = (versions[0].version + 1) if versions else 1
        created = await self._new_version(
            persona=persona,
            version_number=next_version,
            name=next_name,
            description=next_description,
            prompt_template=target_prompt,
            template_engine=target_engine,
            variables_schema=target_variables,
            response_language=target_response_language,
            language_notes=target_language_notes,
            generation_config=target_generation,
            tool_rules=rules,
            locale_variants=variants,
            skill_defaults=skills,
            actor_id=actor_id,
            publish=True,
            default_locale=target_default_locale,
            identity=identity,
            locale_sources=provenance,
        )
        persona.name = next_name
        persona.name_normalized = normalize_name(next_name)
        persona.description = next_description
        persona.icon = next_icon
        persona.accent = next_accent
        persona.avatar = next_avatar
        persona.tags = list(next_tags or [])
        persona.status = "published"
        persona.current_version_id = created.id
        persona.updated_by = actor_id
        await audit_persona(
            self.db,
            action=PERSONA_VERSION_RESTORE,
            tenant_id=persona.tenant_id,
            user_id=actor_id,
            resource_id=persona.id,
            scope=persona.scope,
            version=created.version,
            content_hash=created.content_hash,
            changed=["restored", f"from_version:{target_version_number}"],
        )
        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise PersonaError(
                "duplicate_name",
                "A persona with this name already exists in this scope.",
                status_code=409,
            ) from exc
        await self.db.refresh(created)
        return created

    async def _delete_staged_versions(self, persona: AIPersona) -> None:
        """Delete unpublished staged versions while keeping the published pointer."""
        staged_rows = (
            (
                await self.db.execute(
                    select(AIPersonaVersion).where(
                        AIPersonaVersion.persona_id == persona.id,
                        AIPersonaVersion.published_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        for staged in staged_rows:
            if staged.id != persona.current_version_id:
                await self.db.delete(staged)

    async def discard_draft(self, persona: AIPersona, *, actor_id: UUID | None) -> AIPersona:
        """Clear the staged draft and drop all unpublished staged versions."""
        persona = await self._lock_persona(persona)
        draft = await self.get_draft(persona.id)
        if draft is None:
            return persona
        await self.db.delete(draft)
        # Every unpublished staged version belongs to this draft (each admin
        # PATCH stages a new one); remove all of them so discarded media,
        # locales and content can never reappear in admin reads or publish.
        await self._delete_staged_versions(persona)
        await audit_persona(
            self.db,
            action=PERSONA_DRAFT_DISCARD,
            tenant_id=persona.tenant_id,
            user_id=actor_id,
            resource_id=persona.id,
            scope=persona.scope,
            changed=["draft"],
        )
        await self.db.commit()
        await self.db.refresh(persona)
        return persona

    async def review_locale(
        self,
        persona: AIPersona,
        *,
        locale: str,
        reviewed_by: UUID | None,
        reviewed: bool = True,
    ) -> AIPersonaLocale:
        """Record a server-controlled review transition on the staged locale.

        Published locale rows are immutable; review transitions only touch the
        newest draft version's locale row (plan 247 §1 / plan 250 provenance).
        """
        persona = await self._lock_persona(persona)
        versions = await self.list_versions(persona.id)
        latest = versions[0] if versions else None
        if latest is None or latest.published_at is not None:
            raise PersonaError(
                "draft_required",
                "Locale review requires a staged draft version.",
                status_code=409,
            )
        row = (
            (
                await self.db.execute(
                    select(AIPersonaLocale).where(
                        AIPersonaLocale.version_id == latest.id,
                        AIPersonaLocale.locale == locale,
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            raise PersonaError("locale_not_found", "Locale variant not found.", status_code=404)
        if reviewed:
            row.reviewed_by = reviewed_by
            row.reviewed_at = datetime.now(UTC)
        else:
            row.reviewed_by = None
            row.reviewed_at = None
        await audit_persona(
            self.db,
            action=PERSONA_LOCALE_REVIEW,
            tenant_id=persona.tenant_id,
            user_id=reviewed_by,
            resource_id=persona.id,
            scope=persona.scope,
            version=latest.version,
            content_hash=row.content_hash,
            changed=[f"locale:{locale}:{'reviewed' if reviewed else 'unreviewed'}"],
        )
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def archive(
        self, persona: AIPersona, *, actor_id: UUID | None, tombstone: bool = False
    ) -> AIPersona:
        persona = await self._lock_persona(persona)
        persona.status = "archived"
        if tombstone:
            persona.deleted_at = datetime.now(UTC)
        # Media is cleared on archive/tombstone (plan 247 §1): retention keeps
        # the prose/tombstone proof, not patient-adjacent image payloads.
        persona.avatar = None
        persona.tags = []
        persona.updated_by = actor_id
        draft = await self.get_draft(persona.id)
        if draft is not None:
            await self.db.delete(draft)
        await self._delete_staged_versions(persona)
        versions = (
            (
                await self.db.execute(
                    select(AIPersonaVersion).where(AIPersonaVersion.persona_id == persona.id)
                )
            )
            .scalars()
            .all()
        )
        for version in versions:
            if isinstance(version.identity, Mapping):
                scrubbed = dict(version.identity)
                scrubbed["avatar"] = None
                scrubbed["tags"] = []
                version.identity = scrubbed
        await audit_persona(
            self.db,
            action=PERSONA_ARCHIVE,
            tenant_id=persona.tenant_id,
            user_id=actor_id,
            resource_id=persona.id,
            scope=persona.scope,
            changed=[
                "status",
                *(["deleted_at"] if tombstone else []),
                "media_cleared",
            ],
        )
        await self.db.commit()
        await self.db.refresh(persona)
        return persona

    async def set_default(
        self,
        *,
        scope: str,
        tenant_id: UUID | None,
        user_id: UUID | None,
        persona_id: UUID,
        actor_id: UUID | None,
        locked: bool | None = None,
    ) -> AIPersonaDefault:
        _scope_shape(scope, tenant_id, user_id)
        target = await self.db.execute(select(AIPersona).where(AIPersona.id == persona_id))
        persona = target.scalars().first()
        if persona is None or persona.deleted_at is not None or persona.status != "published":
            raise PersonaError(
                "persona_unavailable",
                "This persona is not available.",
                status_code=409,
            )
        # The target must be visible to the scope being defaulted.
        if persona.scope == "system":
            pass
        elif persona.scope == "tenant":
            if scope == "system" or persona.tenant_id != tenant_id:
                raise PersonaError(
                    "persona_unavailable",
                    "This persona is not available.",
                    status_code=409,
                )
        elif persona.scope == "user" and (
            scope != "user" or persona.tenant_id != tenant_id or persona.user_id != user_id
        ):
            raise PersonaError(
                "persona_unavailable",
                "This persona is not available.",
                status_code=409,
            )
        stmt = select(AIPersonaDefault).where(AIPersonaDefault.scope == scope)
        if scope == "tenant":
            stmt = stmt.where(AIPersonaDefault.tenant_id == tenant_id)
        elif scope == "user":
            stmt = stmt.where(
                AIPersonaDefault.tenant_id == tenant_id,
                AIPersonaDefault.user_id == user_id,
            )
        current = (await self.db.execute(stmt)).scalars().first()
        if current is not None and current.locked and current.persona_id != persona_id:
            current_persona = (
                (
                    await self.db.execute(
                        select(AIPersona).where(
                            AIPersona.id == current.persona_id,
                            AIPersona.deleted_at.is_(None),
                        )
                    )
                )
                .scalars()
                .first()
            )
            if current_persona is not None and current_persona.status == "published":
                raise PersonaError(
                    "default_locked",
                    "This default is locked by your organization.",
                    status_code=409,
                )
        replacing_stale_lock = bool(
            current is not None and current.locked and current.persona_id != persona_id
        )
        if current is None:
            current = AIPersonaDefault(
                scope=scope,
                tenant_id=tenant_id,
                user_id=user_id,
                persona_id=persona_id,
                locked=bool(locked),
                created_by=actor_id,
            )
            self.db.add(current)
        else:
            current.persona_id = persona_id
            if locked is not None:
                current.locked = locked
            elif replacing_stale_lock:
                # Replacing a stale locked default must not silently transfer
                # the lock to the new persona.
                current.locked = False
        await audit_persona(
            self.db,
            action=PERSONA_DEFAULT_LOCK if locked is not None else PERSONA_DEFAULT_SET,
            tenant_id=tenant_id,
            user_id=actor_id,
            resource_id=persona_id,
            scope=scope,
            changed=["default", "locked"] if locked is not None else ["default"],
        )
        await self.db.commit()
        await self.db.refresh(current)
        return current

    async def _unique_key_in_scope(
        self,
        *,
        scope: str,
        tenant_id: UUID | None,
        user_id: UUID | None,
        base_key: str,
    ) -> str:
        candidate = base_key
        index = 2
        while True:
            stmt = select(AIPersona.id).where(
                AIPersona.scope == scope,
                AIPersona.deleted_at.is_(None),
                AIPersona.key == candidate,
            )
            if scope == "tenant":
                stmt = stmt.where(AIPersona.tenant_id == tenant_id)
            elif scope == "user":
                stmt = stmt.where(
                    AIPersona.tenant_id == tenant_id,
                    AIPersona.user_id == user_id,
                )
            if (await self.db.execute(stmt.limit(1))).scalars().first() is None:
                return candidate
            suffix = f"-{index}"
            root = _truncate_codepoints(base_key, _SLUG_MAX - len(suffix)).rstrip("-") or "persona"
            candidate = f"{root}{suffix}"
            index += 1

    async def _exists_in_scope(
        self,
        *,
        scope: str,
        tenant_id: UUID | None,
        user_id: UUID | None,
        name: str,
    ) -> bool:
        stmt = select(AIPersona.id).where(
            AIPersona.scope == scope,
            AIPersona.deleted_at.is_(None),
            AIPersona.name_normalized == normalize_name(name),
        )
        if scope == "tenant":
            stmt = stmt.where(AIPersona.tenant_id == tenant_id)
        elif scope == "user":
            stmt = stmt.where(AIPersona.tenant_id == tenant_id, AIPersona.user_id == user_id)
        return (await self.db.execute(stmt.limit(1))).scalars().first() is not None

    async def duplicate(
        self,
        persona: AIPersona,
        *,
        tenant_id: UUID | None,
        user_id: UUID | None,
        actor_id: UUID | None,
        scope: str = "user",
        name: str | None = None,
        available_tool_keys: Iterable[str] | None = None,
        phi_attestation: bool = False,
        locale: str | None = None,
    ) -> tuple[AIPersona, list[str]]:
        _scope_shape(scope, tenant_id, user_id)
        if not persona.copyable:
            raise PersonaError(
                "persona_forbidden",
                "This persona cannot be duplicated.",
                status_code=403,
            )
        versions = await self.list_versions(persona.id)
        latest = next((v for v in versions if v.published_at is not None), None)
        if latest is None:
            raise PersonaError(
                "persona_unavailable",
                "This persona has no published version.",
                status_code=409,
            )
        rules, skills, variants = await self._version_assets(latest)
        await self._validate_skill_defaults(skills, tenant_id=tenant_id, user_id=user_id)
        dropped: list[str] = []
        if available_tool_keys is not None:
            allowed = set(available_tool_keys)
            dropped = sorted(key for key in rules if key not in allowed)
            rules = {key: mode for key, mode in rules.items() if key in allowed}
        if name is not None:
            copy_base = _legal_name(name)
            if await self._exists_in_scope(
                scope=scope, tenant_id=tenant_id, user_id=user_id, name=copy_base
            ):
                raise PersonaError(
                    "duplicate_name",
                    "A persona with this name already exists in this scope.",
                    status_code=409,
                )
            copy_name = copy_base
        else:
            suffix = _translate("persona.duplicate_suffix", locale)
            base = _truncate_codepoints(persona.name, _NAME_MAX - len(suffix)).strip() or "Persona"
            copy_name = f"{base}{suffix}"
            index = 2
            while await self._exists_in_scope(
                scope=scope, tenant_id=tenant_id, user_id=user_id, name=copy_name
            ):
                suffix = _translate("persona.duplicate_suffix_numbered", locale, index=index)
                base = (
                    _truncate_codepoints(persona.name, _NAME_MAX - len(suffix)).strip() or "Persona"
                )
                copy_name = f"{base}{suffix}"
                index += 1
        icon = persona.icon if persona.icon in ICON_VALUES else "sparkles"
        accent = persona.accent if persona.accent in ACCENT_VALUES else "neutral"
        normalized_avatar, normalized_tags = _validate_metadata(
            name=copy_name,
            description=persona.description,
            language_notes=latest.language_notes,
            default_locale=latest.default_locale or "en",
            icon=icon,
            accent=accent,
            response_language=latest.response_language,
            avatar=persona.avatar,
            tags=persona.tags,
            avatar_normalized=True,
            tags_normalized=True,
        )
        await self.check_phi(
            scope=scope,
            tenant_id=tenant_id,
            user_id=user_id,
            persona_id=None,
            name=copy_name,
            description=persona.description,
            prompt_template=latest.prompt_template,
            language_notes=latest.language_notes,
            locale_variants=variants,
            skill_defaults=skills,
            tags=normalized_tags,
            avatar=normalized_avatar,
            phi_attestation=phi_attestation,
            media_attestation_required=False,
        )
        identity = _identity_snapshot(
            name=copy_name,
            description=persona.description,
            icon=icon,
            accent=accent,
            avatar=normalized_avatar,
            tags=normalized_tags,
        )
        created = AIPersona(
            key=await self._unique_key_in_scope(
                scope=scope,
                tenant_id=tenant_id,
                user_id=user_id,
                base_key=slugify_key(copy_name),
            ),
            scope=scope,
            tenant_id=tenant_id,
            user_id=user_id,
            name=copy_name,
            name_normalized=normalize_name(copy_name),
            description=persona.description,
            icon=icon,
            accent=accent,
            avatar=normalized_avatar,
            tags=normalized_tags,
            status="draft",
            copyable=persona.copyable,
            forked_from_id=persona.id,
            created_by=actor_id,
            updated_by=actor_id,
        )
        self.db.add(created)
        try:
            await self.db.flush()
            version = await self._new_version(
                persona=created,
                version_number=1,
                name=copy_name,
                description=persona.description,
                prompt_template=latest.prompt_template,
                template_engine="restricted",
                variables_schema=dict(latest.variables_schema or {}),
                response_language=latest.response_language,
                language_notes=latest.language_notes,
                generation_config=dict(latest.generation_config or {}),
                tool_rules=rules,
                locale_variants=variants,
                skill_defaults=skills,
                actor_id=actor_id,
                publish=scope == "user",
                default_locale=latest.default_locale or "en",
                identity=identity,
            )
            if scope != "user":
                self._stage_initial_draft(
                    created,
                    version,
                    name=copy_name,
                    description=persona.description,
                    icon=icon,
                    accent=accent,
                    avatar=normalized_avatar,
                    tags=normalized_tags,
                    actor_id=actor_id,
                )
            await audit_persona(
                self.db,
                action=PERSONA_DUPLICATE,
                tenant_id=tenant_id,
                user_id=actor_id,
                resource_id=created.id,
                scope=scope,
                version=1,
                content_hash=latest.content_hash,
                changed=["duplicated", *[f"dropped:{key}" for key in dropped]],
            )
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise PersonaError(
                "duplicate_name",
                "A persona with this name already exists in this scope.",
                status_code=409,
            ) from exc
        await self.db.refresh(created)
        return created, dropped

    # ------------------------------------------------------------------
    # Turn helpers
    # ------------------------------------------------------------------

    async def resolve_turn(self, **kwargs: Any) -> PersonaSnapshot:
        return await resolve_turn_persona(self.db, **kwargs)

    async def resolve_tools(
        self,
        snapshot: PersonaSnapshot,
        *,
        tenant_id: UUID,
        tool_names: Iterable[str],
        granted: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        return await resolve_bound_tools(
            self.db,
            tenant_id=tenant_id,
            tool_names=tool_names,
            persona_rules=snapshot.tool_rules,
            granted=granted,
        )


__all__ = ["UNSET", "PersonaError", "PersonaService"]
