"""Health's skill-pack store (plan 87c §4.2, family contract shape).

Health ships the table set so a persona can reference a skill and the family
persona pack can round-trip, but v1 exposes no chat skill loader: only
``activation='always'|'off'`` is accepted by the service, and the skills
section stays hidden while the product has no chat skill. The tables are
still tenant/owner scoped and immutable-by-version so the reserved API shape
can land later without a schema rewrite.
"""

from __future__ import annotations

from sqlalchemy import (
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

from app.models.base import Base, UUIDMixin
from app.models.persona_enums import (
    Activation,
    LocaleSource,
    LocaleStatus,
    PersonaScope,
    TemplateEngine,
    persona_enum,
)

_SCOPE_CHECK = "scope IN ('system', 'tenant', 'user')"
_SCOPE_OWNER_CHECK = (
    "(scope = 'system' AND tenant_id IS NULL AND user_id IS NULL) "
    "OR (scope = 'tenant' AND tenant_id IS NOT NULL AND user_id IS NULL) "
    "OR (scope = 'user' AND tenant_id IS NOT NULL AND user_id IS NOT NULL)"
)


class AISkillPack(Base, UUIDMixin):
    """One scoped skill-pack identity row."""

    __tablename__ = "ai_skill_packs"
    __table_args__ = (
        CheckConstraint(_SCOPE_CHECK, name="scope_allowed"),
        CheckConstraint(_SCOPE_OWNER_CHECK, name="scope_owner_shape"),
        CheckConstraint("key <> '' AND name_normalized <> ''", name="key_name_nonempty"),
        Index("ix_ai_skill_packs_tenant_scope_status", "tenant_id", "scope", "status"),
        Index(
            "uq_ai_skill_packs_system_key",
            "key",
            unique=True,
            postgresql_where=text("scope = 'system'"),
        ),
        Index(
            "uq_ai_skill_packs_tenant_key",
            "tenant_id",
            "key",
            unique=True,
            postgresql_where=text("scope = 'tenant'"),
        ),
        Index(
            "uq_ai_skill_packs_user_key",
            "tenant_id",
            "user_id",
            "key",
            unique=True,
            postgresql_where=text("scope = 'user'"),
        ),
        Index(
            "uq_ai_skill_packs_system_name",
            "name_normalized",
            unique=True,
            postgresql_where=text("scope = 'system'"),
        ),
        Index(
            "uq_ai_skill_packs_tenant_name",
            "tenant_id",
            "name_normalized",
            unique=True,
            postgresql_where=text("scope = 'tenant'"),
        ),
        Index(
            "uq_ai_skill_packs_user_name",
            "tenant_id",
            "user_id",
            "name_normalized",
            unique=True,
            postgresql_where=text("scope = 'user'"),
        ),
        Index(
            "uq_ai_skill_packs_seed_key",
            "seed_key",
            unique=True,
            postgresql_where=text("seed_key IS NOT NULL"),
        ),
    )

    key = Column(String(80), nullable=False)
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
    name = Column(String(80), nullable=False)
    name_normalized = Column(String(120), nullable=False)
    description = Column(String(160), nullable=False, server_default=text("''"))
    status = Column(persona_enum(LocaleStatus, 12), nullable=False, server_default=text("'draft'"))
    created_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class AISkillPackVersion(Base, UUIDMixin):
    """Immutable skill-pack content version."""

    __tablename__ = "ai_skill_pack_versions"
    __table_args__ = (
        UniqueConstraint("pack_id", "version", name="uq_ai_skill_pack_versions_pack_id_version"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "template_engine IN ('restricted', 'jinja_sandboxed')",
            name="template_engine_allowed",
        ),
        CheckConstraint(
            "activation IN ('always', 'available', 'manual', 'off')",
            name="activation_allowed",
        ),
    )

    pack_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_skill_packs.id", ondelete="CASCADE"),
        nullable=False,
    )
    version = Column(Integer, nullable=False)
    default_locale = Column(String(20), nullable=False, server_default=text("'en'"))
    instructions_template = Column(Text, nullable=False, server_default=text("''"))
    template_engine = Column(
        persona_enum(TemplateEngine, 20), nullable=False, server_default=text("'restricted'")
    )
    variables_schema = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    activation = Column(persona_enum(Activation, 10), nullable=False, server_default=text("'off'"))
    tool_keys = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    risk_class = Column(String(20), nullable=True)
    capabilities = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    priority = Column(Integer, nullable=False, server_default=text("0"))
    content_hash = Column(String(64), nullable=False)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AISkillPackLocale(Base, UUIDMixin):
    """Immutable localized skill-pack metadata."""

    __tablename__ = "ai_skill_pack_locales"
    __table_args__ = (
        UniqueConstraint(
            "version_id",
            "locale",
            "revision",
            name="uq_ai_skill_pack_locales_version_id_locale_revision",
        ),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("source IN ('authored', 'machine')", name="source_allowed"),
        CheckConstraint(
            "status IN ('draft', 'published', 'superseded')",
            name="status_allowed",
        ),
        Index("ix_ai_skill_pack_locales_version_locale", "version_id", "locale"),
    )

    version_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_skill_pack_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    locale = Column(String(20), nullable=False)
    revision = Column(Integer, nullable=False, server_default=text("1"))
    name = Column(String(80), nullable=False)
    description = Column(String(160), nullable=False, server_default=text("''"))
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
