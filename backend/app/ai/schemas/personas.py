"""Request/response bodies for the persona API and admin surface (plan 87c §4.8).

The service (`app.ai.personas.service`) owns validation with stable machine
codes; these models only shape the wire. ``extra="forbid"`` is deliberate: a
user request that carries ``scope``/``user_id``/``tenant_id`` is refused with
422 instead of silently widened, and a payload with provider/model/generation
keys the plan does not allow never reaches the service.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)

from app.models.persona_model import (
    AIPersona,
    AIPersonaDefault,
    AIPersonaDraft,
    AIPersonaLocale,
    AIPersonaVersion,
)

PersonaScope = Literal["system", "tenant", "user"]
ToolRuleMode = Literal["inherit", "allow", "deny"]
PersonaIcon = Literal[
    "sparkles",
    "compass",
    "briefcase",
    "graduation-cap",
    "heart-pulse",
    "search",
    "focus",
    "book-open",
    "message-circle",
    "wand",
]
PersonaAccent = Literal["primary", "ai", "success", "warning", "neutral"]
_LOCALE_PATTERN = r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class PersonaToolRuleIn(_StrictModel):
    tool_key: str = Field(min_length=1, max_length=128)
    mode: ToolRuleMode = "inherit"


class PersonaLocaleIn(_StrictModel):
    locale: str = Field(min_length=2, max_length=35, pattern=_LOCALE_PATTERN)
    name: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=120)
    language_notes: str = Field(default="", max_length=500)
    # Server-owned provenance: a client may only declare a generated row;
    # ``authored``/review/hash fields stay server-controlled (ADR-0087).
    source: Literal["machine"] | None = None


class PersonaSkillDefaultIn(_StrictModel):
    skill_key: str = Field(min_length=1, max_length=80)
    # The service owns the closed ``always|off`` vocabulary so an unsupported
    # value answers the named ``activation_unsupported`` code, not a generic
    # Pydantic 422.
    activation: str = "off"
    variables: dict[str, Any] = Field(default_factory=dict)
    priority: int = 0
    skill_version_id: UUID | None = None


class GenerationConfigIn(_StrictModel):
    """Server-validated bounded generation settings (stored, not applied in v1)."""

    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    max_tokens: int | None = Field(default=None, ge=1, le=65_536)
    stop: list[str] | None = Field(default=None, max_length=4)

    @field_validator("stop")
    @classmethod
    def _validate_stop(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        for item in value:
            if not isinstance(item, str) or not (1 <= len(item) <= 64):
                raise ValueError("stop items must be 1-64 characters")
        return value


class PersonaAvatar(_StrictModel):
    """Optional custom avatar image descriptor; validated by the service.

    ``max_length`` mirrors the vendored contract data-URL envelope ceiling
    (23-char header + base64 of the 96 KiB decoded cap). Uploaded assets use
    ``asset_id``/``url``; ``data_url`` remains portable/import fallback.
    """

    data_url: str | None = Field(default=None, min_length=1, max_length=131_095)
    asset_id: str | None = Field(default=None, min_length=64, max_length=64)
    url: str | None = Field(default=None, max_length=96)

    @model_serializer(mode="plain")
    def _serialize(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.data_url is not None:
            payload["data_url"] = self.data_url
        if self.asset_id is not None:
            payload["asset_id"] = self.asset_id
        if self.url is not None:
            payload["url"] = self.url
        return payload


class PersonaTag(_StrictModel):
    """Optional authored persona tag; validated and normalized by the service."""

    label: str = Field(min_length=1, max_length=32)
    icon: str | None = Field(default=None, max_length=16)
    image_url: str | None = Field(default=None, max_length=43_715)
    asset_id: str | None = Field(default=None, min_length=64, max_length=64)
    url: str | None = Field(default=None, max_length=96)

    @model_serializer(mode="plain")
    def _serialize(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"label": self.label}
        if self.icon is not None:
            payload["icon"] = self.icon
        if self.image_url is not None:
            payload["image_url"] = self.image_url
        if self.asset_id is not None:
            payload["asset_id"] = self.asset_id
        if self.url is not None:
            payload["url"] = self.url
        return payload


class PersonaCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=120)
    icon: PersonaIcon = "sparkles"
    accent: PersonaAccent = "neutral"
    avatar: PersonaAvatar | None = None
    tags: list[PersonaTag] | None = Field(default=None, max_length=8)
    prompt_template: str = Field(default="", max_length=8192)
    default_locale: str = Field(default="en", max_length=35, pattern=_LOCALE_PATTERN)
    response_language: str = Field(default="auto", max_length=35)
    language_notes: str = Field(default="", max_length=500)
    tool_rules: dict[str, ToolRuleMode] | None = None
    skill_defaults: list[PersonaSkillDefaultIn] | None = Field(default=None, max_length=20)
    locale_variants: list[PersonaLocaleIn] | None = Field(default=None, max_length=50)
    generation_config: GenerationConfigIn | None = None
    template_engine: str = "restricted"
    phi_attestation: bool = False

    @field_validator("response_language")
    @classmethod
    def _validate_response_language(cls, value: str) -> str:
        if value != "auto":
            import re

            if len(value) > 35 or not re.fullmatch(_LOCALE_PATTERN, value):
                raise ValueError("response_language must be 'auto' or a locale tag")
        return value

    @field_validator("locale_variants")
    @classmethod
    def _unique_locales(cls, value: list[PersonaLocaleIn] | None):
        if value:
            seen: set[str] = set()
            for item in value:
                folded = item.locale.casefold()
                if folded in seen:
                    from app.ai.personas.service import PersonaError

                    raise PersonaError(
                        "locale_duplicate",
                        "Locale codes must be unique.",
                        fields=[{"field": "locale_variants", "locale": item.locale}],
                    )
                seen.add(folded)
        return value

    @field_validator("skill_defaults")
    @classmethod
    def _unique_skills(cls, value: list[PersonaSkillDefaultIn] | None):
        if value:
            seen = [item.skill_key.casefold() for item in value]
            if len(seen) != len(set(seen)):
                raise ValueError("skill_defaults must have unique skill keys")
        return value


class PersonaUpdate(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    description: str | None = Field(default=None, max_length=120)
    icon: PersonaIcon | None = None
    accent: PersonaAccent | None = None
    avatar: PersonaAvatar | None = None
    tags: list[PersonaTag] | None = Field(default=None, max_length=8)
    prompt_template: str | None = Field(default=None, max_length=8192)
    default_locale: str | None = Field(default=None, max_length=35, pattern=_LOCALE_PATTERN)
    response_language: str | None = Field(default=None, max_length=35)
    language_notes: str | None = Field(default=None, max_length=500)
    tool_rules: dict[str, ToolRuleMode] | None = None
    skill_defaults: list[PersonaSkillDefaultIn] | None = Field(default=None, max_length=20)
    locale_variants: list[PersonaLocaleIn] | None = Field(default=None, max_length=50)
    generation_config: GenerationConfigIn | None = None
    # Accepted for wire compatibility with the existing editor payload but
    # server-assigned: only "restricted" is allowed and the stored engine is
    # never taken from the request (plan 247 §1).
    template_engine: str | None = None
    expected_draft_revision: int | None = Field(default=None, ge=0)
    phi_attestation: bool = False

    @field_validator("response_language")
    @classmethod
    def _validate_response_language(cls, value: str | None) -> str | None:
        if value is not None and value != "auto":
            import re

            if len(value) > 35 or not re.fullmatch(_LOCALE_PATTERN, value):
                raise ValueError("response_language must be 'auto' or a locale tag")
        return value

    @field_validator("locale_variants")
    @classmethod
    def _unique_locales(cls, value: list[PersonaLocaleIn] | None):
        if value:
            seen: set[str] = set()
            for item in value:
                folded = item.locale.casefold()
                if folded in seen:
                    from app.ai.personas.service import PersonaError

                    raise PersonaError(
                        "locale_duplicate",
                        "Locale codes must be unique.",
                        fields=[{"field": "locale_variants", "locale": item.locale}],
                    )
                seen.add(folded)
        return value

    @field_validator("skill_defaults")
    @classmethod
    def _unique_skills(cls, value: list[PersonaSkillDefaultIn] | None):
        if value:
            seen = [item.skill_key.casefold() for item in value]
            if len(seen) != len(set(seen)):
                raise ValueError("skill_defaults must have unique skill keys")
        return value


class PersonaToolRulesUpdate(_StrictModel):
    tool_rules: dict[str, ToolRuleMode]
    phi_attestation: bool = False


class PersonaLocalesUpdate(_StrictModel):
    locales: list[PersonaLocaleIn] = Field(max_length=50)
    phi_attestation: bool = False

    @model_validator(mode="after")
    def _unique_locales(self) -> PersonaLocalesUpdate:
        seen: set[str] = set()
        for item in self.locales:
            folded = item.locale.casefold()
            if folded in seen:
                from app.ai.personas.service import PersonaError

                raise PersonaError(
                    "locale_duplicate",
                    "Locale codes must be unique.",
                    fields=[{"field": "locales", "locale": item.locale}],
                )
            seen.add(folded)
        return self


class PersonaSkillsUpdate(_StrictModel):
    skills: list[PersonaSkillDefaultIn] = Field(max_length=20)
    phi_attestation: bool = False


class PersonaLocaleReviewRequest(_StrictModel):
    reviewed: bool = True


class LocalizeSource(_StrictModel):
    name: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=120)
    language_notes: str = Field(default="", max_length=500)


class PersonaLocalizeRequest(_StrictModel):
    """Stateless metadata-localization request (ADR-0087)."""

    source_locale: str = Field(min_length=2, max_length=35, pattern=_LOCALE_PATTERN)
    source: LocalizeSource
    target_locales: list[str] = Field(min_length=1, max_length=5)
    phi_attestation: bool = False
    persona_id: UUID | None = None


class PersonaLocalizationItem(BaseModel):
    locale: str
    name: str
    description: str = ""
    language_notes: str = ""
    source: Literal["machine"] = "machine"
    warnings: list[str] | None = None


class PersonaLocalizeResponse(BaseModel):
    localizations: list[PersonaLocalizationItem] = Field(default_factory=list)


class PersonaPreviewRequest(_StrictModel):
    values: dict[str, Any] = Field(default_factory=dict)
    locale: str | None = Field(default=None, max_length=20)


class PersonaPublishRequest(_StrictModel):
    version_id: UUID | None = None
    expected_hash: str | None = Field(default=None, max_length=64)
    expected_revision: int | None = Field(default=None, ge=0)
    # Persisted in the publish audit row (``changed``) — never prompt text.
    change_note: str | None = Field(default=None, max_length=500)


class PersonaRestoreRequest(_StrictModel):
    version_id: UUID


class PersonaDefaultUpdate(_StrictModel):
    persona_id: UUID


class PersonaDefaultLockRequest(_StrictModel):
    locked: bool = True
    persona_id: UUID | None = None


class PersonaDuplicateRequest(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    phi_attestation: bool = False


class ToolPolicyRuleIn(_StrictModel):
    tool_key: str = Field(min_length=1, max_length=128)
    decision: Literal["allow", "deny"]
    locked: bool = False
    config_profile_id: UUID | None = None


class ToolPolicyUpdate(_StrictModel):
    allowlist_mode: Literal["open", "closed"] = "open"
    rules: list[ToolPolicyRuleIn] = Field(default_factory=list)

    @field_validator("rules")
    @classmethod
    def _unique_rule_keys(cls, value: list[ToolPolicyRuleIn]) -> list[ToolPolicyRuleIn]:
        seen = [rule.tool_key for rule in value]
        if len(seen) != len(set(seen)):
            raise ValueError("Duplicate tool_key in tool policy rules")
        return value


class SessionPersonaSwitchRequest(_StrictModel):
    persona_id: UUID
    locale: str | None = Field(default=None, min_length=2, max_length=35)


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------


class PersonaToolRuleRead(BaseModel):
    tool_key: str
    mode: str


class PersonaSkillRead(BaseModel):
    skill_key: str
    activation: str
    variables: dict[str, Any] = Field(default_factory=dict)
    priority: int = 0
    skill_version_id: UUID | None = None


class PersonaVersionRead(BaseModel):
    id: UUID
    version: int
    default_locale: str
    prompt_template: str
    template_engine: str
    response_language: str
    language_notes: str
    variables_schema: dict[str, Any]
    generation_config: dict[str, Any]
    content_hash: str
    published_at: datetime | None = None
    created_at: datetime | None = None
    tool_rules: list[PersonaToolRuleRead] = Field(default_factory=list)
    skill_defaults: list[PersonaSkillRead] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class PersonaLocaleRead(BaseModel):
    id: UUID
    locale: str
    revision: int
    name: str
    description: str
    language_notes: str
    status: str
    source: str
    source_hash: str = ""
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    content_hash: str

    model_config = ConfigDict(from_attributes=True)


class SkillCatalogVersionRead(BaseModel):
    """One published skill-pack version the persona editor can pin."""

    id: UUID
    version: int
    activation: str
    capabilities: list[str] = Field(default_factory=list)
    instructions_template: str = ""


class SkillCatalogEntry(BaseModel):
    """A visible, published skill pack + its current published version."""

    id: UUID
    key: str
    name: str
    description: str = ""
    scope: str
    status: str
    version: SkillCatalogVersionRead
    current: bool = True


class PersonaMediaAssetRead(BaseModel):
    asset_id: str
    kind: Literal["avatar", "tag"]
    url: str
    thumb_url: str
    width: int
    height: int
    bytes: int
    content_type: str
    sha256: str


class PersonaRead(BaseModel):
    id: UUID
    key: str
    seed_key: str | None = None
    scope: str
    tenant_id: UUID | None = None
    user_id: UUID | None = None
    name: str
    description: str
    icon: str
    accent: str
    avatar: PersonaAvatar | None = None
    tags: list[PersonaTag] = Field(default_factory=list)
    default_locale: str = "en"
    status: str
    copyable: bool
    forked_from_id: UUID | None = None
    created_by: UUID | None = None
    source_description: str | None = None
    current_version_id: UUID | None = None
    has_draft: bool = False
    draft_revision: int | None = None
    draft_hash: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    current_version: PersonaVersionRead | None = None
    #: True when list/bootstrap projection omitted heavy avatar/tag image
    #: data URLs to keep the aggregate response within the media budget.
    media_omitted: bool = False


class PersonaDefaultRead(BaseModel):
    scope: str
    persona_id: UUID | None = None
    locked: bool = False


class PersonaToolRead(BaseModel):
    tool_key: str
    name: str
    description: str = ""
    category: str
    risk_class: str
    persona_selectable: bool
    always_on: bool
    available: bool
    locked: bool = False
    locked_decision: str | None = None


class PersonaBootstrapResponse(BaseModel):
    enabled: bool
    localize_available: bool = False
    localize_disabled_reason: Literal["disabled", "unassigned"] | None = None
    personas: list[PersonaRead] = Field(default_factory=list)
    default: PersonaDefaultRead | None = None
    pinned: PersonaDefaultRead | None = None
    pinned_persona_id: UUID | None = None
    pinned_status: str | None = None
    pinned_unavailable: bool = False
    pinned_locale: str | None = None
    tool_catalog: list[PersonaToolRead] = Field(default_factory=list)
    unavailable_tools: list[str] = Field(default_factory=list)


class PersonaToolsResponse(BaseModel):
    tools: list[PersonaToolRead] = Field(default_factory=list)
    rules: list[PersonaToolRuleRead] = Field(default_factory=list)
    unavailable_tools: list[str] = Field(default_factory=list)


class PersonaPreviewResponse(BaseModel):
    rendered: str
    language_notes: str = ""
    token_estimate: int
    unknown_variables: list[str] = Field(default_factory=list)


class PersonaDiffResponse(BaseModel):
    from_version: PersonaVersionRead | None = None
    to_version: PersonaVersionRead
    changed: list[str] = Field(default_factory=list)
    from_hash: str | None = None
    to_hash: str


class ToolPolicyRead(BaseModel):
    scope: str
    allowlist_mode: str
    rules: list[ToolPolicyRuleIn] = Field(default_factory=list)


class SessionPersonaSwitchResponse(BaseModel):
    session_id: UUID
    persona_id: UUID
    persona_locale: str | None = None
    persona: PersonaRead


# ---------------------------------------------------------------------------
# Model -> response helpers
# ---------------------------------------------------------------------------


def version_read(
    version: AIPersonaVersion,
    *,
    tool_rules: list[tuple[str, str]] | None = None,
    skill_defaults: list[PersonaSkillRead] | None = None,
) -> PersonaVersionRead:
    return PersonaVersionRead(
        id=version.id,
        version=version.version,
        default_locale=version.default_locale,
        prompt_template=version.prompt_template,
        template_engine=version.template_engine,
        response_language=version.response_language,
        language_notes=version.language_notes,
        variables_schema=dict(version.variables_schema or {}),
        generation_config=dict(version.generation_config or {}),
        content_hash=version.content_hash,
        published_at=version.published_at,
        created_at=version.created_at,
        tool_rules=[
            PersonaToolRuleRead(tool_key=key, mode=mode) for key, mode in (tool_rules or [])
        ],
        skill_defaults=list(skill_defaults or []),
    )


def _media_url(asset_id: str, *, thumb: bool) -> str:
    suffix = "/thumb" if thumb else ""
    return f"/api/v1/personas/media/{asset_id}{suffix}"


def _project_avatar(
    avatar: Any, *, thumb_media: bool, media_enabled: bool
) -> dict[str, Any] | None:
    if not isinstance(avatar, Mapping) or not media_enabled:
        return None
    if avatar.get("asset_id"):
        asset_id = str(avatar["asset_id"])
        return {"asset_id": asset_id, "url": _media_url(asset_id, thumb=thumb_media)}
    if avatar.get("data_url"):
        return {"data_url": str(avatar["data_url"])}
    return None


def _project_tags(tags: Any, *, thumb_media: bool, media_enabled: bool) -> list[dict[str, Any]]:
    projected: list[dict[str, Any]] = []
    for raw in tags or []:
        if not isinstance(raw, Mapping):
            continue
        item: dict[str, Any] = {"label": str(raw.get("label") or "")}
        if raw.get("icon") is not None:
            item["icon"] = raw["icon"]
        if media_enabled:
            if raw.get("asset_id"):
                asset_id = str(raw["asset_id"])
                item["asset_id"] = asset_id
                item["url"] = _media_url(asset_id, thumb=thumb_media)
            elif raw.get("image_url"):
                item["image_url"] = str(raw["image_url"])
        projected.append(item)
    return projected


def persona_read(
    persona: AIPersona,
    *,
    version: AIPersonaVersion | None = None,
    tool_rules: list[tuple[str, str]] | None = None,
    skill_defaults: list[PersonaSkillRead] | None = None,
    draft: AIPersonaDraft | None = None,
    media_enabled: bool = True,
    thumb_media: bool = False,
    source_description: str | None = None,
) -> PersonaRead:
    name = draft.name if draft is not None else persona.name
    description = draft.description if draft is not None else persona.description
    icon = draft.icon if draft is not None else persona.icon
    accent = draft.accent if draft is not None else persona.accent
    raw_avatar = draft.avatar if draft is not None else persona.avatar
    raw_tags = list((draft.tags if draft is not None else persona.tags) or [])
    avatar = _project_avatar(raw_avatar, thumb_media=thumb_media, media_enabled=media_enabled)
    tags = _project_tags(raw_tags, thumb_media=thumb_media, media_enabled=media_enabled)
    had_media = bool(raw_avatar) or any(
        isinstance(tag, Mapping) and (tag.get("image_url") or tag.get("asset_id"))
        for tag in raw_tags
    )
    default_locale = version.default_locale if version is not None else "en"
    return PersonaRead(
        id=persona.id,
        key=persona.key,
        seed_key=persona.seed_key,
        scope=persona.scope,
        tenant_id=persona.tenant_id,
        user_id=persona.user_id,
        name=name,
        description=description,
        icon=icon,
        accent=accent,
        avatar=avatar,
        tags=tags,
        default_locale=default_locale,
        status=persona.status,
        copyable=persona.copyable,
        forked_from_id=persona.forked_from_id,
        created_by=persona.created_by,
        source_description=source_description,
        current_version_id=persona.current_version_id,
        has_draft=draft is not None,
        draft_revision=draft.revision if draft is not None else None,
        draft_hash=(
            version.content_hash
            if draft is not None and version is not None and version.published_at is None
            else None
        ),
        created_at=persona.created_at,
        updated_at=persona.updated_at,
        media_omitted=bool(not media_enabled and had_media),
        current_version=(
            version_read(version, tool_rules=tool_rules, skill_defaults=skill_defaults)
            if version
            else None
        ),
    )


def locale_read(row: AIPersonaLocale) -> PersonaLocaleRead:
    return PersonaLocaleRead.model_validate(row)


def default_read(row: AIPersonaDefault | None) -> PersonaDefaultRead | None:
    if row is None:
        return None
    return PersonaDefaultRead(
        scope=row.scope,
        persona_id=row.persona_id,
        locked=bool(row.locked),
    )


__all__ = [
    "GenerationConfigIn",
    "LocalizeSource",
    "PersonaAvatar",
    "PersonaBootstrapResponse",
    "PersonaCreate",
    "PersonaDefaultLockRequest",
    "PersonaDefaultRead",
    "PersonaDefaultUpdate",
    "PersonaDiffResponse",
    "PersonaDuplicateRequest",
    "PersonaLocaleIn",
    "PersonaLocaleRead",
    "PersonaLocaleReviewRequest",
    "PersonaLocalesUpdate",
    "PersonaLocalizationItem",
    "PersonaLocalizeRequest",
    "PersonaLocalizeResponse",
    "PersonaMediaAssetRead",
    "PersonaPreviewRequest",
    "PersonaPreviewResponse",
    "PersonaPublishRequest",
    "PersonaRead",
    "PersonaRestoreRequest",
    "PersonaSkillDefaultIn",
    "PersonaSkillRead",
    "PersonaSkillsUpdate",
    "PersonaTag",
    "PersonaToolRead",
    "PersonaToolRuleIn",
    "PersonaToolRuleRead",
    "PersonaToolRulesUpdate",
    "PersonaToolsResponse",
    "PersonaUpdate",
    "PersonaVersionRead",
    "SessionPersonaSwitchRequest",
    "SessionPersonaSwitchResponse",
    "SkillCatalogEntry",
    "SkillCatalogVersionRead",
    "ToolPolicyRead",
    "ToolPolicyRuleIn",
    "ToolPolicyUpdate",
    "default_read",
    "locale_read",
    "persona_read",
    "version_read",
]
