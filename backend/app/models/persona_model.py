"""Scoped, versioned AI personas (plan 87c §4.2; ADR-0083).

A persona is an additive overlay on the code-owned base prompt, never a
replacement. Its identity row (``ai_personas``) carries the scope/owner
pair; its content lives in immutable ``ai_persona_versions`` rows. Publishing
moves ``current_version_id``; an edit creates a new version. Tool rules are
intent only — the vendor resolver intersects them with the caller's
entitlement and the scope policy.

Ownership shapes (also DB CHECKs):

* ``system`` — ``tenant_id`` and ``user_id`` NULL, writable only with
  ``app.system``;
* ``tenant`` — ``tenant_id`` set, ``user_id`` NULL;
* ``user``   — both set; owner-only through ``app.user_id`` RLS.

``deleted_at`` is the persona tombstone: delete is ``status='archived'`` plus
``deleted_at`` so old conversations keep resolving the last published
version. The hard-delete path is only the ``users``/``tenants`` cascade.
"""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from app.models.base import Base, SoftDeleteMixin, UUIDMixin
from app.models.persona_enums import (
    Activation,
    LocaleSource,
    LocaleStatus,
    MediaKind,
    PersonaAccent,
    PersonaIcon,
    PersonaScope,
    PersonaStatus,
    TemplateEngine,
    ToolMode,
    persona_enum,
)

_SCOPE_CHECK = "scope IN ('system', 'tenant', 'user')"
_SCOPE_OWNER_CHECK = (
    "(scope = 'system' AND tenant_id IS NULL AND user_id IS NULL) "
    "OR (scope = 'tenant' AND tenant_id IS NOT NULL AND user_id IS NULL) "
    "OR (scope = 'user' AND tenant_id IS NOT NULL AND user_id IS NOT NULL)"
)
ICON_VALUES = tuple(member.value for member in PersonaIcon)
ACCENT_VALUES = tuple(member.value for member in PersonaAccent)
_ICON_CHECK = "icon IN (" + ", ".join(f"'{value}'" for value in ICON_VALUES) + ")"
_ACCENT_CHECK = "accent IN (" + ", ".join(f"'{value}'" for value in ACCENT_VALUES) + ")"
_LOCALE_CODE_CHECK = "length(default_locale) BETWEEN 2 AND 35"
_LOCALE_PATTERN = r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$"


class AIPersona(Base, UUIDMixin, SoftDeleteMixin):
    """One scoped persona identity row (content is in the version chain)."""

    __tablename__ = "ai_personas"
    __table_args__ = (
        CheckConstraint(_SCOPE_CHECK, name="scope_allowed"),
        CheckConstraint(_SCOPE_OWNER_CHECK, name="scope_owner_shape"),
        CheckConstraint("key <> '' AND name_normalized <> ''", name="key_name_nonempty"),
        CheckConstraint(_ICON_CHECK, name="icon_allowed"),
        CheckConstraint(_ACCENT_CHECK, name="accent_allowed"),
        CheckConstraint("length(name) BETWEEN 1 AND 40", name="name_length"),
        CheckConstraint("length(description) <= 120", name="description_length"),
        Index("ix_ai_personas_tenant_scope_status", "tenant_id", "scope", "status"),
        Index("ix_ai_personas_user_status", "user_id", "status"),
        Index(
            "uq_ai_personas_system_key",
            "key",
            unique=True,
            postgresql_where=text("scope = 'system' AND deleted_at IS NULL"),
        ),
        Index(
            "uq_ai_personas_tenant_key",
            "tenant_id",
            "key",
            unique=True,
            postgresql_where=text("scope = 'tenant' AND deleted_at IS NULL"),
        ),
        Index(
            "uq_ai_personas_user_key",
            "tenant_id",
            "user_id",
            "key",
            unique=True,
            postgresql_where=text("scope = 'user' AND deleted_at IS NULL"),
        ),
        Index(
            "uq_ai_personas_system_name",
            "name_normalized",
            unique=True,
            postgresql_where=text("scope = 'system' AND deleted_at IS NULL"),
        ),
        Index(
            "uq_ai_personas_tenant_name",
            "tenant_id",
            "name_normalized",
            unique=True,
            postgresql_where=text("scope = 'tenant' AND deleted_at IS NULL"),
        ),
        Index(
            "uq_ai_personas_user_name",
            "tenant_id",
            "user_id",
            "name_normalized",
            unique=True,
            postgresql_where=text("scope = 'user' AND deleted_at IS NULL"),
        ),
        Index(
            "uq_ai_personas_seed_key",
            "seed_key",
            unique=True,
            postgresql_where=text("seed_key IS NOT NULL"),
        ),
    )

    key = Column(String(64), nullable=False)
    seed_key = Column(String(200), nullable=True)
    scope = Column(persona_enum(PersonaScope, 10), nullable=False)
    tenant_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=True,
    )
    user_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    name = Column(String(40), nullable=False)
    name_normalized = Column(String(120), nullable=False)
    description = Column(String(120), nullable=False, server_default=text("''"))
    icon = Column(persona_enum(PersonaIcon, 40), nullable=False, server_default=text("'sparkles'"))
    accent = Column(
        persona_enum(PersonaAccent, 20), nullable=False, server_default=text("'neutral'")
    )
    avatar = Column(JSONB, nullable=True)
    tags = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    status = Column(persona_enum(PersonaStatus, 12), nullable=False, server_default=text("'draft'"))
    current_version_id = Column(PG_UUID(as_uuid=True), nullable=True)
    forked_from_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_personas.id", ondelete="SET NULL"),
        nullable=True,
    )
    copyable = Column(Boolean, nullable=False, server_default=text("true"))
    created_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class AIPersonaVersion(Base, UUIDMixin):
    """Immutable persona content; a publish only moves the persona pointer."""

    __tablename__ = "ai_persona_versions"
    __table_args__ = (
        UniqueConstraint("persona_id", "version", name="uq_ai_persona_versions_persona_id_version"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "template_engine IN ('restricted', 'jinja_sandboxed')",
            name="template_engine_allowed",
        ),
        CheckConstraint(
            "response_language = 'auto' OR length(response_language) BETWEEN 2 AND 35",
            name="response_language_allowed",
        ),
        CheckConstraint(
            "length(default_locale) BETWEEN 2 AND 35",
            name="default_locale_allowed",
        ),
    )

    persona_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_personas.id", ondelete="CASCADE"),
        nullable=False,
    )
    version = Column(Integer, nullable=False)
    default_locale = Column(String(35), nullable=False, server_default=text("'en'"))
    prompt_template = Column(Text, nullable=False, server_default=text("''"))
    template_engine = Column(
        persona_enum(TemplateEngine, 20), nullable=False, server_default=text("'restricted'")
    )
    variables_schema = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    response_language = Column(String(35), nullable=False, server_default=text("'auto'"))
    language_notes = Column(String(500), nullable=False, server_default=text("''"))
    generation_config = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    #: Identity/media snapshot for diff/restore/publish (plan 244 §B).
    identity = Column(JSONB, nullable=True)
    content_hash = Column(String(64), nullable=False)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AIPersonaLocale(Base, UUIDMixin):
    """Immutable localized metadata (name/description/notes; never a prompt)."""

    __tablename__ = "ai_persona_locales"
    __table_args__ = (
        UniqueConstraint(
            "version_id",
            "locale",
            "revision",
            name="uq_ai_persona_locales_version_id_locale_revision",
        ),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("source IN ('authored', 'machine')", name="source_allowed"),
        CheckConstraint(
            "status IN ('draft', 'published', 'superseded')",
            name="status_allowed",
        ),
        Index("ix_ai_persona_locales_version_locale", "version_id", "locale"),
    )

    version_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_persona_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    locale = Column(String(35), nullable=False)
    revision = Column(Integer, nullable=False, server_default=text("1"))
    name = Column(String(40), nullable=False)
    description = Column(String(120), nullable=False, server_default=text("''"))
    language_notes = Column(String(500), nullable=False, server_default=text("''"))
    prompt_template = Column(Text, nullable=True)
    status = Column(
        persona_enum(LocaleStatus, 12), nullable=False, server_default=text("'published'")
    )
    source = Column(
        persona_enum(LocaleSource, 10), nullable=False, server_default=text("'authored'")
    )
    source_hash = Column(String(64), nullable=False)
    reviewed_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    content_hash = Column(String(64), nullable=False)


class AIPersonaToolRule(Base, UUIDMixin):
    """Persona tool intent (``inherit|allow|deny``) — never authority."""

    __tablename__ = "ai_persona_tool_rules"
    __table_args__ = (
        UniqueConstraint(
            "version_id", "tool_key", name="uq_ai_persona_tool_rules_version_id_tool_key"
        ),
        CheckConstraint("mode IN ('inherit', 'allow', 'deny')", name="mode_allowed"),
    )

    version_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_persona_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    tool_key = Column(String(128), nullable=False)
    mode = Column(persona_enum(ToolMode, 10), nullable=False, server_default=text("'inherit'"))


class AIPersonaSkillDefault(Base, UUIDMixin):
    """Persona-to-skill default (health v1 accepts ``always|off`` only)."""

    __tablename__ = "ai_persona_skill_defaults"
    __table_args__ = (
        UniqueConstraint(
            "version_id",
            "skill_key",
            name="uq_ai_persona_skill_defaults_version_id_skill_key",
        ),
        CheckConstraint(
            "activation IN ('always', 'available', 'manual', 'off')",
            name="activation_allowed",
        ),
        Index("ix_ai_persona_skill_defaults_version_priority", "version_id", "priority"),
    )

    version_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_persona_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    skill_key = Column(String(80), nullable=False)
    skill_version_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_skill_pack_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    activation = Column(persona_enum(Activation, 10), nullable=False, server_default=text("'off'"))
    variables = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    priority = Column(Integer, nullable=False, server_default=text("0"))


class AIPersonaDefault(Base, UUIDMixin):
    """One default per user / tenant / system (partial uniques)."""

    __tablename__ = "ai_persona_defaults"
    __table_args__ = (
        CheckConstraint(_SCOPE_CHECK, name="scope_allowed"),
        CheckConstraint(_SCOPE_OWNER_CHECK, name="scope_owner_shape"),
        Index(
            "uq_ai_persona_defaults_user",
            "user_id",
            unique=True,
            postgresql_where=text("scope = 'user'"),
        ),
        Index(
            "uq_ai_persona_defaults_tenant",
            "tenant_id",
            unique=True,
            postgresql_where=text("scope = 'tenant'"),
        ),
        Index(
            "uq_ai_persona_defaults_system",
            "scope",
            unique=True,
            postgresql_where=text("scope = 'system'"),
        ),
    )

    scope = Column(persona_enum(PersonaScope, 10), nullable=False)
    tenant_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=True,
    )
    user_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    persona_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_personas.id", ondelete="CASCADE"),
        nullable=False,
    )
    locked = Column(Boolean, nullable=False, server_default=text("false"))
    created_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AIPersonaMediaAsset(Base, UUIDMixin):
    """One content-addressed uploaded persona media asset (avatar or tag).

    The canonical bytes and thumbnail live in the configured object store;
    this row owns tenant/kind ownership, metadata and the exact keys to use
    for serving and reference-aware reclamation.
    """

    __tablename__ = "ai_persona_media_assets"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "asset_id",
            "kind",
            name="uq_ai_persona_media_assets_tenant_id_asset_id_kind",
        ),
        CheckConstraint("kind IN ('avatar', 'tag')", name="kind_allowed"),
        CheckConstraint("length(asset_id) = 64", name="asset_id_length"),
        CheckConstraint("bytes > 0 AND thumb_bytes > 0", name="bytes_positive"),
        CheckConstraint(
            "width > 0 AND height > 0 AND thumb_width > 0 AND thumb_height > 0",
            name="dimensions_positive",
        ),
    )

    tenant_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    asset_id = Column(String(64), nullable=False)
    kind = Column(persona_enum(MediaKind, 16), nullable=False)
    content_type = Column(String(32), nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    bytes = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    object_key = Column(String(512), nullable=False)
    thumb_content_type = Column(String(32), nullable=False)
    thumb_width = Column(Integer, nullable=False)
    thumb_height = Column(Integer, nullable=False)
    thumb_bytes = Column(Integer, nullable=False)
    thumb_sha256 = Column(String(64), nullable=False)
    thumb_object_key = Column(String(512), nullable=False)
    created_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AIPersonaDraft(Base, UUIDMixin):
    """Per-persona staged identity/media/locales draft (plan 244 §B).

    One row per persona at most. The staged content/locales live in the
    immutable draft version pointed to by ``version_id`` (``published_at IS
    NULL``); this row stages the identity/media overlay and the compare-and-swap
    ``revision`` used by concurrent admin edits/publish.
    """

    __tablename__ = "ai_persona_drafts"
    __table_args__ = (
        UniqueConstraint("persona_id", name="uq_ai_persona_drafts_persona_id"),
        CheckConstraint(_ICON_CHECK, name="icon_allowed"),
        CheckConstraint(_ACCENT_CHECK, name="accent_allowed"),
        CheckConstraint("length(name) BETWEEN 1 AND 40", name="name_length"),
        CheckConstraint("length(description) <= 120", name="description_length"),
    )

    persona_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_personas.id", ondelete="CASCADE"),
        nullable=False,
    )
    revision = Column(Integer, nullable=False, server_default=text("1"))
    base_version_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_persona_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    version_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_persona_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    name = Column(String(40), nullable=False)
    description = Column(String(120), nullable=False, server_default=text("''"))
    icon = Column(persona_enum(PersonaIcon, 40), nullable=False, server_default=text("'sparkles'"))
    accent = Column(
        persona_enum(PersonaAccent, 20), nullable=False, server_default=text("'neutral'")
    )
    avatar = Column(JSONB, nullable=True)
    tags = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    created_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
