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
import json
import re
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
    PERSONA_DUPLICATE,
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
from app.models.persona_model import (
    AIPersona,
    AIPersonaDefault,
    AIPersonaLocale,
    AIPersonaSkillDefault,
    AIPersonaToolRule,
    AIPersonaVersion,
)
from app.services.audit.audit_service import log_audit_action

SCOPES = frozenset({"system", "tenant", "user"})
SKILL_ACTIVATIONS = frozenset({"always", "off"})
UNSET: Any = object()

_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$")
_AVATAR_MAX_BYTES = 98304
_AVATAR_MAX_URL_LENGTH = 200000
_TAG_IMAGE_MAX_BYTES = 32768
_TAG_IMAGE_MAX_URL_LENGTH = 80000
_TAGS_MAX = 8
_TAG_LABEL_MAX = 32
_TAG_ICON_MAX = 16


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
    if not rules:
        return {}
    if isinstance(rules, Mapping):
        return {str(key): str(value) for key, value in rules.items()}
    result: dict[str, str] = {}
    for rule in rules:
        key = str(rule.get("tool_key") or "")
        mode = str(rule.get("mode") or "inherit")
        if not key:
            raise PersonaError("tool_rule_invalid", "A tool rule is missing tool_key.")
        if mode not in {"inherit", "allow", "deny"}:
            raise PersonaError("tool_rule_invalid", f"Invalid tool rule mode {mode!r}.")
        result[key] = mode
    return result


def _coerce_skill_defaults(
    defaults: Iterable[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in defaults or []:
        activation = str(item.get("activation") or "off")
        if activation not in SKILL_ACTIVATIONS:
            raise PersonaError(
                "activation_unsupported",
                "Health v1 supports only activation 'always' or 'off'.",
            )
        result.append(
            {
                "skill_key": str(item.get("skill_key") or ""),
                "activation": activation,
                "variables": dict(item.get("variables") or {}),
                "priority": int(item.get("priority") or 0),
                "skill_version_id": item.get("skill_version_id"),
            }
        )
    return result


def _project_variables_schema(
    template: str, schema: Mapping[str, Any] | None
) -> dict[str, Any]:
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
        return (
            len(decoded) >= 12
            and decoded[:4] == b"RIFF"
            and decoded[8:12] == b"WEBP"
        )
    return False


def _validate_data_url(
    raw: Any,
    *,
    max_bytes: int,
    max_length: int,
    code_prefix: str,
    fields: list[dict[str, Any]],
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
    return data_url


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
                )
        normalized.append(item)
    return normalized


def _validate_metadata(
    *,
    name: str,
    description: str,
    language_notes: str,
    response_language: str,
    avatar: Any = None,
    tags: Any = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not name or len(name) > 80:
        raise PersonaError(
            "name_invalid",
            "Name must be 1-80 characters.",
            fields=[{"field": "name"}],
        )
    if len(description) > 160:
        raise PersonaError(
            "description_too_long",
            "Description must be at most 160 characters.",
            fields=[{"field": "description"}],
        )
    if len(language_notes) > 500:
        raise PersonaError(
            "language_notes_too_long",
            "Language notes must be at most 500 characters.",
            fields=[{"field": "language_notes"}],
        )
    if response_language != "auto" and not (2 <= len(response_language) <= 20):
        raise PersonaError(
            "response_language_invalid",
            "Response language must be 'auto' or a 2-20 character tag.",
            fields=[{"field": "response_language"}],
        )
    return _validate_avatar(avatar), _validate_tags(tags)


def _version_body(
    *,
    prompt_template: str,
    template_engine: str,
    variables_schema: Mapping[str, Any],
    response_language: str,
    language_notes: str,
    generation_config: Mapping[str, Any] | None,
    tool_rules: Mapping[str, str],
) -> dict[str, Any]:
    return {
        "prompt_template": prompt_template,
        "template_engine": template_engine,
        "variables_schema": dict(variables_schema),
        "response_language": response_language,
        "language_notes": language_notes,
        "generation_config": dict(generation_config or {}),
        "content_hash": version_content_hash(
            prompt_template=prompt_template,
            response_language=response_language,
            language_notes=language_notes,
            tool_rules=dict(tool_rules),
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
        result = await self.db.execute(
            stmt.order_by(AIPersona.scope, AIPersona.name_normalized)
        )
        return list(result.scalars().all())

    async def list_versions(self, persona_id: UUID) -> list[AIPersonaVersion]:
        result = await self.db.execute(
            select(AIPersonaVersion)
            .where(AIPersonaVersion.persona_id == persona_id)
            .order_by(AIPersonaVersion.version.desc())
        )
        return list(result.scalars().all())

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
        tenant_id: UUID,
        user_id: UUID,
        persona_id: UUID | None,
        name: str,
        description: str,
        prompt_template: str,
        language_notes: str,
        locale_variants: Iterable[Mapping[str, Any]] = (),
        skill_defaults: Iterable[Mapping[str, Any]] = (),
        phi_attestation: bool = False,
    ) -> None:
        """Apply the scoped save policy from plan 87c §4.7."""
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
        )
        if not verdict.blocked:
            return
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
    ) -> AIPersonaVersion:
        body = _version_body(
            prompt_template=prompt_template,
            template_engine=template_engine,
            variables_schema=variables_schema,
            response_language=response_language,
            language_notes=language_notes,
            generation_config=generation_config,
            tool_rules=tool_rules,
        )
        now = datetime.now(UTC)
        version = AIPersonaVersion(
            persona_id=persona.id,
            version=version_number,
            default_locale="en",
            prompt_template=prompt_template,
            template_engine=template_engine,
            variables_schema=dict(variables_schema),
            response_language=response_language,
            language_notes=language_notes,
            generation_config=dict(generation_config or {}),
            content_hash=body["content_hash"],
            published_at=now if publish else None,
            created_by=actor_id,
        )
        self.db.add(version)
        await self.db.flush()
        for tool_key, mode in sorted(tool_rules.items()):
            self.db.add(
                AIPersonaToolRule(version_id=version.id, tool_key=tool_key, mode=mode)
            )
        for item in skill_defaults:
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
        for variant in locale_variants:
            if variant.get("prompt_template"):
                raise PersonaError(
                    "localized_prompt_unsupported",
                    "Health v1 localizes metadata only, never the prompt.",
                )
            locale = str(variant.get("locale") or "")
            variant_name = str(variant.get("name") or name)
            variant_description = str(variant.get("description") or description)
            variant_notes = str(variant.get("language_notes") or "")
            if not locale:
                raise PersonaError("locale_invalid", "A locale variant needs a locale tag.")
            payload = {
                "name": variant_name,
                "description": variant_description,
                "language_notes": variant_notes,
            }
            self.db.add(
                AIPersonaLocale(
                    version_id=version.id,
                    locale=locale,
                    revision=1,
                    name=variant_name,
                    description=variant_description,
                    language_notes=variant_notes,
                    prompt_template=None,
                    status="published",
                    source="authored",
                    source_hash=hashlib.sha256(
                        json.dumps(payload, sort_keys=True).encode("utf-8")
                    ).hexdigest(),
                    content_hash=hashlib.sha256(
                        json.dumps(payload, sort_keys=True).encode("utf-8")
                    ).hexdigest(),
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
        response_language: str = "auto",
        language_notes: str = "",
        tool_rules: Mapping[str, str] | Iterable[Mapping[str, Any]] | None = None,
        skill_defaults: Iterable[Mapping[str, Any]] | None = None,
        locale_variants: Iterable[Mapping[str, Any]] | None = None,
        generation_config: Mapping[str, Any] | None = None,
        template_engine: str = "restricted",
        phi_attestation: bool = False,
        available_tool_keys: Iterable[str] | None = None,
    ) -> AIPersona:
        _scope_shape(scope, tenant_id, user_id)
        if template_engine != "restricted":
            raise PersonaError(
                "unsupported_engine",
                "Only the restricted template engine is accepted.",
                status_code=422,
            )
        normalized_avatar, normalized_tags = _validate_metadata(
            name=name,
            description=description,
            language_notes=language_notes,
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
        variants = list(locale_variants or [])
        await self.check_phi(
            scope=scope,
            tenant_id=tenant_id,  # type: ignore[arg-type]
            user_id=user_id,  # type: ignore[arg-type]
            persona_id=None,
            name=name,
            description=description,
            prompt_template=prompt_template,
            language_notes=language_notes,
            locale_variants=variants,
            skill_defaults=skills,
            phi_attestation=phi_attestation,
        )
        persona = AIPersona(
            key=normalize_name(name).replace(" ", "-")[:80] or "persona",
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
        name: str | None = None,
        description: str | None = None,
        icon: str | None = None,
        accent: str | None = None,
        avatar: Any = UNSET,
        tags: Any = UNSET,
        prompt_template: str | None = None,
        response_language: str | None = None,
        language_notes: str | None = None,
        tool_rules: Mapping[str, str] | Iterable[Mapping[str, Any]] | None = None,
        skill_defaults: Iterable[Mapping[str, Any]] | None = None,
        locale_variants: Iterable[Mapping[str, Any]] | None = None,
        generation_config: Mapping[str, Any] | None = None,
        phi_attestation: bool = False,
        available_tool_keys: Iterable[str] | None = None,
    ) -> AIPersonaVersion:
        versions = await self.list_versions(persona.id)
        latest = versions[0] if versions else None
        next_name = name if name is not None else persona.name
        next_description = description if description is not None else persona.description
        next_prompt = (
            prompt_template
            if prompt_template is not None
            else (latest.prompt_template if latest else "")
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
        next_avatar = persona.avatar if avatar is UNSET else avatar
        next_tags = list(persona.tags or []) if tags is UNSET else tags
        normalized_avatar, normalized_tags = _validate_metadata(
            name=next_name,
            description=next_description,
            language_notes=next_notes,
            response_language=next_language,
            avatar=next_avatar,
            tags=next_tags,
        )
        variables_schema = _project_variables_schema(
            next_prompt, dict(latest.variables_schema or {}) if latest else {}
        )
        if tool_rules is not None:
            rules = _coerce_tool_rules(tool_rules)
        elif latest is not None:
            rules = {
                rule.tool_key: rule.mode
                for rule in (
                    await self.db.execute(
                        select(AIPersonaToolRule).where(
                            AIPersonaToolRule.version_id == latest.id
                        )
                    )
                ).scalars().all()
            }
        else:
            rules = {}
        if available_tool_keys is not None:
            unavailable = sorted(set(rules) - set(available_tool_keys))
            if unavailable:
                raise PersonaError(
                    "tool_unavailable",
                    f"Tool '{unavailable[0]}' is not available to this persona.",
                    fields=[{"field": "tool_rules", "tool_key": unavailable[0]}],
                )
        skills = (
            _coerce_skill_defaults(skill_defaults)
            if skill_defaults is not None
            else []
        )
        variants = list(locale_variants or [])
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
            phi_attestation=phi_attestation,
        )
        before = {
            "name": persona.name,
            "description": persona.description,
            "prompt_template": latest.prompt_template if latest else "",
            "response_language": latest.response_language if latest else "auto",
            "language_notes": latest.language_notes if latest else "",
            "tool_rules": rules,
            "avatar": persona.avatar,
            "tags": list(persona.tags or []),
        }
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
            generation_config=generation_config,
            tool_rules=rules,
            locale_variants=variants,
            skill_defaults=skills,
            actor_id=actor_id,
            publish=persona.scope == "user",
        )
        persona.name = next_name
        persona.name_normalized = normalize_name(next_name)
        persona.description = next_description
        if icon is not None:
            persona.icon = icon
        if accent is not None:
            persona.accent = accent
        persona.avatar = normalized_avatar
        persona.tags = normalized_tags
        persona.updated_by = actor_id
        after = {
            "name": next_name,
            "description": next_description,
            "prompt_template": next_prompt,
            "response_language": next_language,
            "language_notes": next_notes,
            "tool_rules": rules,
            "avatar": normalized_avatar,
            "tags": normalized_tags,
        }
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
        change_note: str | None = None,
    ) -> AIPersonaVersion:
        stmt = select(AIPersonaVersion).where(AIPersonaVersion.persona_id == persona.id)
        if version_id is not None:
            stmt = stmt.where(AIPersonaVersion.id == version_id)
        else:
            stmt = stmt.order_by(AIPersonaVersion.version.desc()).limit(1)
        version = (await self.db.execute(stmt)).scalars().first()
        if version is None:
            raise PersonaError("version_not_found", "No version to publish.", status_code=404)
        if expected_hash is not None and version.content_hash != expected_hash:
            raise PersonaError(
                "diff_changed",
                "The persona changed since the diff was generated.",
                status_code=409,
            )
        version.published_at = datetime.now(UTC)
        persona.current_version_id = version.id
        persona.status = "published"
        persona.updated_by = actor_id
        changed = ["published_at", "current_version_id"]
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
        await self.db.commit()
        await self.db.refresh(persona)
        return version

    async def restore(
        self,
        persona: AIPersona,
        *,
        version_id: UUID,
        actor_id: UUID | None,
    ) -> AIPersonaVersion:
        """Copy a stored version's content into a new immutable version.

        The history is never rewritten: restore creates the next version and
        leaves the publish pointer alone (the admin publishes it explicitly).
        """
        target = (
            await self.db.execute(
                select(AIPersonaVersion).where(
                    AIPersonaVersion.id == version_id,
                    AIPersonaVersion.persona_id == persona.id,
                )
            )
        ).scalars().first()
        if target is None:
            raise PersonaError("version_not_found", "Version not found.", status_code=404)
        versions = await self.list_versions(persona.id)
        next_version = (versions[0].version + 1) if versions else 1
        rule_rows = (
            await self.db.execute(
                select(AIPersonaToolRule).where(AIPersonaToolRule.version_id == target.id)
            )
        ).scalars().all()
        rules = {row.tool_key: row.mode for row in rule_rows}
        locale_rows = (
            await self.db.execute(
                select(AIPersonaLocale).where(AIPersonaLocale.version_id == target.id)
            )
        ).scalars().all()
        variants = [
            {
                "locale": row.locale,
                "name": row.name,
                "description": row.description,
                "language_notes": row.language_notes,
            }
            for row in locale_rows
        ]
        skill_rows = (
            await self.db.execute(
                select(AIPersonaSkillDefault).where(
                    AIPersonaSkillDefault.version_id == target.id
                )
            )
        ).scalars().all()
        skills = [
            {
                "skill_key": row.skill_key,
                "skill_version_id": row.skill_version_id,
                "activation": row.activation,
                "variables": dict(row.variables or {}),
                "priority": row.priority,
            }
            for row in skill_rows
        ]
        created = await self._new_version(
            persona=persona,
            version_number=next_version,
            name=persona.name,
            description=persona.description,
            prompt_template=target.prompt_template,
            template_engine=target.template_engine,
            variables_schema=dict(target.variables_schema or {}),
            response_language=target.response_language,
            language_notes=target.language_notes,
            generation_config=dict(target.generation_config or {}),
            tool_rules=rules,
            locale_variants=variants,
            skill_defaults=skills,
            actor_id=actor_id,
            publish=persona.scope == "user",
        )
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
            changed=["restored", f"from_version:{target.version}"],
        )
        await self.db.commit()
        await self.db.refresh(created)
        return created

    async def archive(
        self, persona: AIPersona, *, actor_id: UUID | None, tombstone: bool = False
    ) -> AIPersona:
        persona.status = "archived"
        if tombstone:
            persona.deleted_at = datetime.now(UTC)
        persona.updated_by = actor_id
        await audit_persona(
            self.db,
            action=PERSONA_ARCHIVE,
            tenant_id=persona.tenant_id,
            user_id=actor_id,
            resource_id=persona.id,
            scope=persona.scope,
            changed=["status", "deleted_at"] if tombstone else ["status"],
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
        if (
            persona is None
            or persona.deleted_at is not None
            or persona.status != "published"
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
            raise PersonaError(
                "default_locked",
                "This default is locked by your organization.",
                status_code=409,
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
    ) -> tuple[AIPersona, list[str]]:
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
        rules = {
            rule.tool_key: rule.mode
            for rule in (
                await self.db.execute(
                    select(AIPersonaToolRule).where(AIPersonaToolRule.version_id == latest.id)
                )
            ).scalars().all()
        }
        dropped: list[str] = []
        if available_tool_keys is not None:
            allowed = set(available_tool_keys)
            dropped = sorted(key for key in rules if key not in allowed)
            rules = {key: mode for key, mode in rules.items() if key in allowed}
        copy_name = name or f"{persona.name} (copy)"
        created = await self.create(
            scope=scope,
            tenant_id=tenant_id,
            user_id=user_id,
            actor_id=actor_id,
            name=copy_name,
            description=persona.description,
            icon=persona.icon,
            accent=persona.accent,
            avatar=persona.avatar,
            tags=persona.tags,
            prompt_template=latest.prompt_template,
            response_language=latest.response_language,
            language_notes=latest.language_notes,
            tool_rules=rules,
            phi_attestation=phi_attestation,
        )
        created.forked_from_id = persona.id
        created.copyable = persona.copyable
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
