"""Request/response bodies for the persona API and admin surface (plan 87c §4.8).

The service (`app.ai.personas.service`) owns validation with stable machine
codes; these models only shape the wire. ``extra="forbid"`` is deliberate: a
user request that carries ``scope``/``user_id``/``tenant_id`` is refused with
422 instead of silently widened, and a payload with provider/model/generation
keys the plan does not allow never reaches the service.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from app.models.persona_model import (
    AIPersona,
    AIPersonaDefault,
    AIPersonaLocale,
    AIPersonaVersion,
)

PersonaScope = Literal["system", "tenant", "user"]
ToolRuleMode = Literal["inherit", "allow", "deny"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class PersonaToolRuleIn(_StrictModel):
    tool_key: str = Field(min_length=1, max_length=128)
    mode: ToolRuleMode = "inherit"


class PersonaLocaleIn(_StrictModel):
    locale: str = Field(min_length=2, max_length=20)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=160)
    language_notes: str = Field(default="", max_length=500)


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
    max_tokens: int | None = Field(default=None, ge=1, le=100_000)
    stop: list[str] | None = Field(default=None, max_length=4)


class PersonaAvatar(_StrictModel):
    """Optional custom avatar image descriptor; validated by the service."""

    data_url: str


class PersonaTag(_StrictModel):
    """Optional authored persona tag; validated and normalized by the service."""

    label: str
    icon: str | None = None
    image_url: str | None = None

    @model_serializer(mode="plain")
    def _serialize(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"label": self.label}
        if self.icon is not None:
            payload["icon"] = self.icon
        if self.image_url is not None:
            payload["image_url"] = self.image_url
        return payload


class PersonaCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=160)
    icon: str = Field(default="sparkles", max_length=40)
    accent: str = Field(default="neutral", max_length=20)
    avatar: PersonaAvatar | None = None
    tags: list[PersonaTag] | None = None
    prompt_template: str = ""
    response_language: str = Field(default="auto", max_length=20)
    language_notes: str = Field(default="", max_length=500)
    tool_rules: dict[str, ToolRuleMode] | None = None
    skill_defaults: list[PersonaSkillDefaultIn] | None = None
    locale_variants: list[PersonaLocaleIn] | None = None
    generation_config: GenerationConfigIn | None = None
    template_engine: str = "restricted"
    phi_attestation: bool = False


class PersonaUpdate(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=160)
    icon: str | None = Field(default=None, max_length=40)
    accent: str | None = Field(default=None, max_length=20)
    avatar: PersonaAvatar | None = None
    tags: list[PersonaTag] | None = None
    prompt_template: str | None = None
    response_language: str | None = Field(default=None, max_length=20)
    language_notes: str | None = Field(default=None, max_length=500)
    tool_rules: dict[str, ToolRuleMode] | None = None
    skill_defaults: list[PersonaSkillDefaultIn] | None = None
    locale_variants: list[PersonaLocaleIn] | None = None
    generation_config: GenerationConfigIn | None = None
    phi_attestation: bool = False


class PersonaToolRulesUpdate(_StrictModel):
    tool_rules: dict[str, ToolRuleMode]


class PersonaLocalesUpdate(_StrictModel):
    locales: list[PersonaLocaleIn]


class PersonaSkillsUpdate(_StrictModel):
    skills: list[PersonaSkillDefaultIn]


class PersonaPreviewRequest(_StrictModel):
    values: dict[str, Any] = Field(default_factory=dict)
    locale: str | None = Field(default=None, max_length=20)


class PersonaPublishRequest(_StrictModel):
    version_id: UUID | None = None
    expected_hash: str | None = Field(default=None, max_length=64)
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
    phi_attestation: bool = False


class ToolPolicyRuleIn(_StrictModel):
    tool_key: str = Field(min_length=1, max_length=128)
    decision: Literal["allow", "deny"]
    locked: bool = False
    config_profile_id: UUID | None = None


class ToolPolicyUpdate(_StrictModel):
    allowlist_mode: Literal["open", "closed"] = "open"
    rules: list[ToolPolicyRuleIn] = Field(default_factory=list)


class SessionPersonaSwitchRequest(_StrictModel):
    persona_id: UUID
    locale: str | None = Field(default=None, min_length=2, max_length=20)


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
    status: str
    copyable: bool
    forked_from_id: UUID | None = None
    current_version_id: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    current_version: PersonaVersionRead | None = None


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
    personas: list[PersonaRead] = Field(default_factory=list)
    default: PersonaDefaultRead | None = None
    pinned: PersonaDefaultRead | None = None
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


def persona_read(
    persona: AIPersona,
    *,
    version: AIPersonaVersion | None = None,
    tool_rules: list[tuple[str, str]] | None = None,
    skill_defaults: list[PersonaSkillRead] | None = None,
) -> PersonaRead:
    return PersonaRead(
        id=persona.id,
        key=persona.key,
        seed_key=persona.seed_key,
        scope=persona.scope,
        tenant_id=persona.tenant_id,
        user_id=persona.user_id,
        name=persona.name,
        description=persona.description,
        icon=persona.icon,
        accent=persona.accent,
        avatar=persona.avatar,
        tags=list(persona.tags or []),
        status=persona.status,
        copyable=persona.copyable,
        forked_from_id=persona.forked_from_id,
        current_version_id=persona.current_version_id,
        created_at=persona.created_at,
        updated_at=persona.updated_at,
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
    "PersonaLocalesUpdate",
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
