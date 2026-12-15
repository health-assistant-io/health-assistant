"""Personas: scoped identities, immutable versions, defaults, skills, ceiling.

Plan 87c §4.2/§4.3. Eleven new tables plus additive nullable columns on
``chat_sessions``/``chat_messages``/``ai_call_logs``. Every table is
tenant- or owner-scoped and RLS-enabled in this revision — the 0016 generic
inventory predates these tables and its child ``EXISTS(parent)`` form proves
existence, not writability, so each child policy repeats the parent's
**writable** predicate here.

Scope law enforced by CHECKs and policies:

* ``system`` — ``tenant_id``/``user_id`` NULL; readable by every tenant,
  writable only under ``app.system``;
* ``tenant`` — ``tenant_id`` set; readable by the tenant (and the system
  actor), writable by the tenant context (role checks live at the handler);
* ``user``   — both ids set; readable/writable only by that owner through the
  new ``app.user_id`` GUC. **No ``OR app.system`` branch** — the support
  read is prohibited (plan 87c H2).

Downgrade drops the additive columns, then the tables child→parent. The
tables are additive; rollback leaves existing prompts/chat rows untouched.

Revision ID: 0042_personas
Revises: 0041_document_search_trgm
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0046_personas"
down_revision = "0045_share_link_phi_clear"
branch_labels = None
depends_on = None

APP_ROLE = "neuronection_health_app"

_TENANT_CTX = "(SELECT NULLIF(current_setting('app.tenant_id', true), ''))::uuid"
_SYSTEM_CTX = "COALESCE((SELECT NULLIF(current_setting('app.system', true), ''))::boolean, false)"
_USER_CTX = "(SELECT NULLIF(current_setting('app.user_id', true), ''))::uuid"

#: Tables created here, in drop (child→parent) order.
TABLES: tuple[str, ...] = (
    "ai_tool_policies",
    "ai_tool_policy_sets",
    "ai_persona_defaults",
    "ai_persona_skill_defaults",
    "ai_skill_pack_locales",
    "ai_skill_pack_versions",
    "ai_skill_packs",
    "ai_persona_tool_rules",
    "ai_persona_locales",
    "ai_persona_versions",
    "ai_personas",
)

#: Direct-scope tables: they carry the scope/owner pair themselves.
DIRECT_TABLES: tuple[str, ...] = (
    "ai_personas",
    "ai_persona_defaults",
    "ai_skill_packs",
    "ai_tool_policy_sets",
)


def _scope_read(prefix: str = "") -> str:
    p = f"{prefix}." if prefix else ""
    return (
        f"(({p}scope = 'user' AND {p}tenant_id = {_TENANT_CTX} AND {p}user_id = {_USER_CTX}) "
        f"OR ({p}scope = 'tenant' AND ({p}tenant_id = {_TENANT_CTX} OR {_SYSTEM_CTX})) "
        f"OR ({p}scope = 'system' AND ({_TENANT_CTX} IS NOT NULL OR {_SYSTEM_CTX})))"
    )


def _scope_write(prefix: str = "") -> str:
    p = f"{prefix}." if prefix else ""
    return (
        f"(({p}scope = 'user' AND {p}tenant_id = {_TENANT_CTX} AND {p}user_id = {_USER_CTX}) "
        f"OR ({p}scope = 'tenant' AND {p}tenant_id = {_TENANT_CTX}) "
        f"OR ({p}scope = 'system' AND {_SYSTEM_CTX}))"
    )


def _parent_exists(child: str, fk: str, parent: str = "ai_personas") -> tuple[str, str]:
    read = f"EXISTS (SELECT 1 FROM {parent} p WHERE p.id = {child}.{fk} AND {_scope_read('p')})"
    write = f"EXISTS (SELECT 1 FROM {parent} p WHERE p.id = {child}.{fk} AND {_scope_write('p')})"
    return read, write


def _persona_version_child(child: str, fk: str) -> tuple[str, str]:
    read = (
        f"EXISTS (SELECT 1 FROM ai_persona_versions v JOIN ai_personas p "
        f"ON p.id = v.persona_id WHERE v.id = {child}.{fk} "
        f"AND {_scope_read('p')})"
    )
    write = (
        f"EXISTS (SELECT 1 FROM ai_persona_versions v JOIN ai_personas p "
        f"ON p.id = v.persona_id WHERE v.id = {child}.{fk} "
        f"AND {_scope_write('p')})"
    )
    return read, write


def _skill_version_child(child: str, fk: str) -> tuple[str, str]:
    read = (
        f"EXISTS (SELECT 1 FROM ai_skill_pack_versions v JOIN ai_skill_packs p "
        f"ON p.id = v.pack_id WHERE v.id = {child}.{fk} "
        f"AND {_scope_read('p')})"
    )
    write = (
        f"EXISTS (SELECT 1 FROM ai_skill_pack_versions v JOIN ai_skill_packs p "
        f"ON p.id = v.pack_id WHERE v.id = {child}.{fk} "
        f"AND {_scope_write('p')})"
    )
    return read, write


def _policy(table: str, read_expr: str, write_expr: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    for name in (
        f"rls_{table}_read",
        f"rls_{table}_insert",
        f"rls_{table}_update",
        f"rls_{table}_delete",
    ):
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
    op.execute(f"CREATE POLICY rls_{table}_read ON {table} FOR SELECT USING ({read_expr})")
    op.execute(f"CREATE POLICY rls_{table}_insert ON {table} FOR INSERT WITH CHECK ({write_expr})")
    op.execute(
        f"CREATE POLICY rls_{table}_update ON {table} FOR UPDATE "
        f"USING ({write_expr}) WITH CHECK ({write_expr})"
    )
    op.execute(f"CREATE POLICY rls_{table}_delete ON {table} FOR DELETE USING ({write_expr})")


def _drop_policies(table: str) -> None:
    for name in (
        f"rls_{table}_read",
        f"rls_{table}_insert",
        f"rls_{table}_update",
        f"rls_{table}_delete",
    ):
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")


def _role_exists(bind, role: str) -> bool:
    return (
        bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
        is not None
    )


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id",
        sa.UUID(),
        server_default=sa.text("gen_random_uuid()"),
        nullable=False,
    )


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )


def upgrade() -> None:
    op.create_table(
        "ai_personas",
        _uuid_pk(),
        sa.Column("key", sa.String(length=80), nullable=False),
        sa.Column("seed_key", sa.String(length=200), nullable=True),
        sa.Column("scope", sa.String(length=10), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("name_normalized", sa.String(length=120), nullable=False),
        sa.Column(
            "description", sa.String(length=160), server_default=sa.text("''"), nullable=False
        ),
        sa.Column(
            "icon", sa.String(length=40), server_default=sa.text("'sparkles'"), nullable=False
        ),
        sa.Column(
            "accent", sa.String(length=20), server_default=sa.text("'neutral'"), nullable=False
        ),
        sa.Column(
            "status", sa.String(length=12), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_version_id", sa.UUID(), nullable=True),
        sa.Column("forked_from_id", sa.UUID(), nullable=True),
        sa.Column("copyable", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_ai_personas"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_ai_personas_tenant_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_ai_personas_user_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["forked_from_id"],
            ["ai_personas.id"],
            name="fk_ai_personas_forked_from_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name="fk_ai_personas_created_by", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name="fk_ai_personas_updated_by", ondelete="SET NULL"
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'tenant', 'user')", name="ck_ai_personas_scope_allowed"
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND tenant_id IS NULL AND user_id IS NULL) "
            "OR (scope = 'tenant' AND tenant_id IS NOT NULL AND user_id IS NULL) "
            "OR (scope = 'user' AND tenant_id IS NOT NULL AND user_id IS NOT NULL)",
            name="ck_ai_personas_scope_owner_shape",
        ),
        sa.CheckConstraint(
            "key <> '' AND name_normalized <> ''", name="ck_ai_personas_key_name_nonempty"
        ),
    )
    op.create_index(
        "ix_ai_personas_tenant_scope_status",
        "ai_personas",
        ["tenant_id", "scope", "status"],
    )
    op.create_index("ix_ai_personas_user_status", "ai_personas", ["user_id", "status"])
    op.create_index("ix_ai_personas_deleted_at", "ai_personas", ["deleted_at"])
    op.create_index(
        "uq_ai_personas_system_key",
        "ai_personas",
        ["key"],
        unique=True,
        postgresql_where=sa.text("scope = 'system' AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_ai_personas_tenant_key",
        "ai_personas",
        ["tenant_id", "key"],
        unique=True,
        postgresql_where=sa.text("scope = 'tenant' AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_ai_personas_user_key",
        "ai_personas",
        ["tenant_id", "user_id", "key"],
        unique=True,
        postgresql_where=sa.text("scope = 'user' AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_ai_personas_system_name",
        "ai_personas",
        ["name_normalized"],
        unique=True,
        postgresql_where=sa.text("scope = 'system' AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_ai_personas_tenant_name",
        "ai_personas",
        ["tenant_id", "name_normalized"],
        unique=True,
        postgresql_where=sa.text("scope = 'tenant' AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_ai_personas_user_name",
        "ai_personas",
        ["tenant_id", "user_id", "name_normalized"],
        unique=True,
        postgresql_where=sa.text("scope = 'user' AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_ai_personas_seed_key",
        "ai_personas",
        ["seed_key"],
        unique=True,
        postgresql_where=sa.text("seed_key IS NOT NULL"),
    )

    op.create_table(
        "ai_persona_versions",
        _uuid_pk(),
        sa.Column("persona_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "default_locale", sa.String(length=20), server_default=sa.text("'en'"), nullable=False
        ),
        sa.Column("prompt_template", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "template_engine",
            sa.String(length=20),
            server_default=sa.text("'restricted'"),
            nullable=False,
        ),
        sa.Column(
            "variables_schema",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "response_language",
            sa.String(length=20),
            server_default=sa.text("'auto'"),
            nullable=False,
        ),
        sa.Column(
            "language_notes", sa.String(length=500), server_default=sa.text("''"), nullable=False
        ),
        sa.Column(
            "generation_config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_persona_versions"),
        sa.ForeignKeyConstraint(
            ["persona_id"],
            ["ai_personas.id"],
            name="fk_ai_persona_versions_persona_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_ai_persona_versions_created_by",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "persona_id", "version", name="uq_ai_persona_versions_persona_id_version"
        ),
        sa.CheckConstraint("version >= 1", name="ck_ai_persona_versions_version_positive"),
        sa.CheckConstraint(
            "template_engine IN ('restricted', 'jinja_sandboxed')",
            name="ck_ai_persona_versions_template_engine_allowed",
        ),
        sa.CheckConstraint(
            "response_language = 'auto' OR length(response_language) BETWEEN 2 AND 20",
            name="ck_ai_persona_versions_response_language_allowed",
        ),
    )

    op.create_table(
        "ai_persona_locales",
        _uuid_pk(),
        sa.Column("version_id", sa.UUID(), nullable=False),
        sa.Column("locale", sa.String(length=20), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column(
            "description", sa.String(length=160), server_default=sa.text("''"), nullable=False
        ),
        sa.Column(
            "language_notes", sa.String(length=500), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("prompt_template", sa.Text(), nullable=True),
        sa.Column(
            "status", sa.String(length=12), server_default=sa.text("'published'"), nullable=False
        ),
        sa.Column(
            "source", sa.String(length=10), server_default=sa.text("'authored'"), nullable=False
        ),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("reviewed_by", sa.UUID(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_persona_locales"),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["ai_persona_versions.id"],
            name="fk_ai_persona_locales_version_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name="fk_ai_persona_locales_reviewed_by",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "version_id",
            "locale",
            "revision",
            name="uq_ai_persona_locales_version_id_locale_revision",
        ),
        sa.CheckConstraint("revision >= 1", name="ck_ai_persona_locales_revision_positive"),
        sa.CheckConstraint(
            "source IN ('authored', 'machine')", name="ck_ai_persona_locales_source_allowed"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'superseded')",
            name="ck_ai_persona_locales_status_allowed",
        ),
    )
    op.create_index(
        "ix_ai_persona_locales_version_locale",
        "ai_persona_locales",
        ["version_id", "locale"],
    )

    op.create_table(
        "ai_persona_tool_rules",
        _uuid_pk(),
        sa.Column("version_id", sa.UUID(), nullable=False),
        sa.Column("tool_key", sa.String(length=128), nullable=False),
        sa.Column(
            "mode", sa.String(length=10), server_default=sa.text("'inherit'"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_persona_tool_rules"),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["ai_persona_versions.id"],
            name="fk_ai_persona_tool_rules_version_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "version_id", "tool_key", name="uq_ai_persona_tool_rules_version_id_tool_key"
        ),
        sa.CheckConstraint(
            "mode IN ('inherit', 'allow', 'deny')", name="ck_ai_persona_tool_rules_mode_allowed"
        ),
    )

    op.create_table(
        "ai_skill_packs",
        _uuid_pk(),
        sa.Column("key", sa.String(length=80), nullable=False),
        sa.Column("seed_key", sa.String(length=200), nullable=True),
        sa.Column("scope", sa.String(length=10), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("name_normalized", sa.String(length=120), nullable=False),
        sa.Column(
            "description", sa.String(length=160), server_default=sa.text("''"), nullable=False
        ),
        sa.Column(
            "status", sa.String(length=12), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_skill_packs"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_ai_skill_packs_tenant_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_ai_skill_packs_user_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name="fk_ai_skill_packs_created_by", ondelete="SET NULL"
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'tenant', 'user')", name="ck_ai_skill_packs_scope_allowed"
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND tenant_id IS NULL AND user_id IS NULL) "
            "OR (scope = 'tenant' AND tenant_id IS NOT NULL AND user_id IS NULL) "
            "OR (scope = 'user' AND tenant_id IS NOT NULL AND user_id IS NOT NULL)",
            name="ck_ai_skill_packs_scope_owner_shape",
        ),
        sa.CheckConstraint(
            "key <> '' AND name_normalized <> ''", name="ck_ai_skill_packs_key_name_nonempty"
        ),
    )
    op.create_index(
        "ix_ai_skill_packs_tenant_scope_status",
        "ai_skill_packs",
        ["tenant_id", "scope", "status"],
    )
    op.create_index(
        "uq_ai_skill_packs_system_key",
        "ai_skill_packs",
        ["key"],
        unique=True,
        postgresql_where=sa.text("scope = 'system'"),
    )
    op.create_index(
        "uq_ai_skill_packs_tenant_key",
        "ai_skill_packs",
        ["tenant_id", "key"],
        unique=True,
        postgresql_where=sa.text("scope = 'tenant'"),
    )
    op.create_index(
        "uq_ai_skill_packs_user_key",
        "ai_skill_packs",
        ["tenant_id", "user_id", "key"],
        unique=True,
        postgresql_where=sa.text("scope = 'user'"),
    )
    op.create_index(
        "uq_ai_skill_packs_system_name",
        "ai_skill_packs",
        ["name_normalized"],
        unique=True,
        postgresql_where=sa.text("scope = 'system'"),
    )
    op.create_index(
        "uq_ai_skill_packs_tenant_name",
        "ai_skill_packs",
        ["tenant_id", "name_normalized"],
        unique=True,
        postgresql_where=sa.text("scope = 'tenant'"),
    )
    op.create_index(
        "uq_ai_skill_packs_user_name",
        "ai_skill_packs",
        ["tenant_id", "user_id", "name_normalized"],
        unique=True,
        postgresql_where=sa.text("scope = 'user'"),
    )
    op.create_index(
        "uq_ai_skill_packs_seed_key",
        "ai_skill_packs",
        ["seed_key"],
        unique=True,
        postgresql_where=sa.text("seed_key IS NOT NULL"),
    )

    op.create_table(
        "ai_skill_pack_versions",
        _uuid_pk(),
        sa.Column("pack_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "default_locale", sa.String(length=20), server_default=sa.text("'en'"), nullable=False
        ),
        sa.Column("instructions_template", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "template_engine",
            sa.String(length=20),
            server_default=sa.text("'restricted'"),
            nullable=False,
        ),
        sa.Column(
            "variables_schema",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "activation", sa.String(length=10), server_default=sa.text("'off'"), nullable=False
        ),
        sa.Column(
            "tool_keys",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("risk_class", sa.String(length=20), nullable=True),
        sa.Column(
            "capabilities",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_skill_pack_versions"),
        sa.ForeignKeyConstraint(
            ["pack_id"],
            ["ai_skill_packs.id"],
            name="fk_ai_skill_pack_versions_pack_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_ai_skill_pack_versions_created_by",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("pack_id", "version", name="uq_ai_skill_pack_versions_pack_id_version"),
        sa.CheckConstraint("version >= 1", name="ck_ai_skill_pack_versions_version_positive"),
        sa.CheckConstraint(
            "template_engine IN ('restricted', 'jinja_sandboxed')",
            name="ck_ai_skill_pack_versions_template_engine_allowed",
        ),
        sa.CheckConstraint(
            "activation IN ('always', 'available', 'manual', 'off')",
            name="ck_ai_skill_pack_versions_activation_allowed",
        ),
    )

    op.create_table(
        "ai_skill_pack_locales",
        _uuid_pk(),
        sa.Column("version_id", sa.UUID(), nullable=False),
        sa.Column("locale", sa.String(length=20), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column(
            "description", sa.String(length=160), server_default=sa.text("''"), nullable=False
        ),
        sa.Column(
            "status", sa.String(length=12), server_default=sa.text("'published'"), nullable=False
        ),
        sa.Column(
            "source", sa.String(length=10), server_default=sa.text("'authored'"), nullable=False
        ),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("reviewed_by", sa.UUID(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_skill_pack_locales"),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["ai_skill_pack_versions.id"],
            name="fk_ai_skill_pack_locales_version_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name="fk_ai_skill_pack_locales_reviewed_by",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "version_id",
            "locale",
            "revision",
            name="uq_ai_skill_pack_locales_version_id_locale_revision",
        ),
        sa.CheckConstraint("revision >= 1", name="ck_ai_skill_pack_locales_revision_positive"),
        sa.CheckConstraint(
            "source IN ('authored', 'machine')", name="ck_ai_skill_pack_locales_source_allowed"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'superseded')",
            name="ck_ai_skill_pack_locales_status_allowed",
        ),
    )
    op.create_index(
        "ix_ai_skill_pack_locales_version_locale",
        "ai_skill_pack_locales",
        ["version_id", "locale"],
    )

    op.create_table(
        "ai_persona_skill_defaults",
        _uuid_pk(),
        sa.Column("version_id", sa.UUID(), nullable=False),
        sa.Column("skill_key", sa.String(length=80), nullable=False),
        sa.Column("skill_version_id", sa.UUID(), nullable=True),
        sa.Column(
            "activation", sa.String(length=10), server_default=sa.text("'off'"), nullable=False
        ),
        sa.Column(
            "variables",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_persona_skill_defaults"),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["ai_persona_versions.id"],
            name="fk_ai_persona_skill_defaults_version_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["skill_version_id"],
            ["ai_skill_pack_versions.id"],
            name="fk_ai_persona_skill_defaults_skill_version_id",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "version_id", "skill_key", name="uq_ai_persona_skill_defaults_version_id_skill_key"
        ),
        sa.CheckConstraint(
            "activation IN ('always', 'available', 'manual', 'off')",
            name="ck_ai_persona_skill_defaults_activation_allowed",
        ),
    )
    op.create_index(
        "ix_ai_persona_skill_defaults_version_priority",
        "ai_persona_skill_defaults",
        ["version_id", "priority"],
    )

    op.create_table(
        "ai_persona_defaults",
        _uuid_pk(),
        sa.Column("scope", sa.String(length=10), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("persona_id", sa.UUID(), nullable=False),
        sa.Column("locked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_persona_defaults"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_ai_persona_defaults_tenant_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_ai_persona_defaults_user_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["persona_id"],
            ["ai_personas.id"],
            name="fk_ai_persona_defaults_persona_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_ai_persona_defaults_created_by",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'tenant', 'user')", name="ck_ai_persona_defaults_scope_allowed"
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND tenant_id IS NULL AND user_id IS NULL) "
            "OR (scope = 'tenant' AND tenant_id IS NOT NULL AND user_id IS NULL) "
            "OR (scope = 'user' AND tenant_id IS NOT NULL AND user_id IS NOT NULL)",
            name="ck_ai_persona_defaults_scope_owner_shape",
        ),
    )
    op.create_index(
        "uq_ai_persona_defaults_user",
        "ai_persona_defaults",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("scope = 'user'"),
    )
    op.create_index(
        "uq_ai_persona_defaults_tenant",
        "ai_persona_defaults",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("scope = 'tenant'"),
    )
    op.create_index(
        "uq_ai_persona_defaults_system",
        "ai_persona_defaults",
        ["scope"],
        unique=True,
        postgresql_where=sa.text("scope = 'system'"),
    )

    op.create_table(
        "ai_tool_policy_sets",
        _uuid_pk(),
        sa.Column("scope", sa.String(length=10), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column(
            "allowlist_mode", sa.String(length=10), server_default=sa.text("'open'"), nullable=False
        ),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_tool_policy_sets"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_ai_tool_policy_sets_tenant_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_ai_tool_policy_sets_user_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name="fk_ai_tool_policy_sets_updated_by",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "scope IN ('system', 'tenant', 'user')", name="ck_ai_tool_policy_sets_scope_allowed"
        ),
        sa.CheckConstraint(
            "(scope = 'system' AND tenant_id IS NULL AND user_id IS NULL) "
            "OR (scope = 'tenant' AND tenant_id IS NOT NULL AND user_id IS NULL) "
            "OR (scope = 'user' AND tenant_id IS NOT NULL AND user_id IS NOT NULL)",
            name="ck_ai_tool_policy_sets_scope_owner_shape",
        ),
        sa.CheckConstraint(
            "allowlist_mode IN ('open', 'closed')",
            name="ck_ai_tool_policy_sets_allowlist_mode_allowed",
        ),
    )
    op.create_index(
        "uq_ai_tool_policy_sets_user",
        "ai_tool_policy_sets",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("scope = 'user'"),
    )
    op.create_index(
        "uq_ai_tool_policy_sets_tenant",
        "ai_tool_policy_sets",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("scope = 'tenant'"),
    )
    op.create_index(
        "uq_ai_tool_policy_sets_system",
        "ai_tool_policy_sets",
        ["scope"],
        unique=True,
        postgresql_where=sa.text("scope = 'system'"),
    )

    op.create_table(
        "ai_tool_policies",
        _uuid_pk(),
        sa.Column("policy_set_id", sa.UUID(), nullable=False),
        sa.Column("tool_key", sa.String(length=128), nullable=False),
        sa.Column("decision", sa.String(length=10), nullable=False),
        sa.Column("locked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("config_profile_id", sa.UUID(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_tool_policies"),
        sa.ForeignKeyConstraint(
            ["policy_set_id"],
            ["ai_tool_policy_sets.id"],
            name="fk_ai_tool_policies_policy_set_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name="fk_ai_tool_policies_updated_by",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "policy_set_id", "tool_key", name="uq_ai_tool_policies_policy_set_id_tool_key"
        ),
        sa.CheckConstraint(
            "decision IN ('allow', 'deny')", name="ck_ai_tool_policies_decision_allowed"
        ),
    )

    # -- additive chat/call-log columns ------------------------------------
    op.add_column("chat_sessions", sa.Column("persona_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_chat_sessions_persona_id",
        "chat_sessions",
        "ai_personas",
        ["persona_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("chat_sessions", sa.Column("persona_locale", sa.String(length=20), nullable=True))
    op.add_column(
        "chat_messages",
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    for column in (
        sa.Column("persona_id", sa.UUID(), nullable=True),
        sa.Column("persona_version_id", sa.UUID(), nullable=True),
        sa.Column("persona_locale_id", sa.UUID(), nullable=True),
        sa.Column("persona_locale", sa.String(length=20), nullable=True),
        sa.Column("prompt_hash", sa.String(length=64), nullable=True),
        sa.Column("skill_version_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("bound_tool_keys", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("tool_policy_hash", sa.String(length=64), nullable=True),
        sa.Column("fallback_from", sa.String(length=10), nullable=True),
        sa.Column("fallback_to", sa.String(length=10), nullable=True),
    ):
        op.add_column("ai_call_logs", column)

    # -- RLS ---------------------------------------------------------------
    for table in DIRECT_TABLES:
        _policy(table, _scope_read(), _scope_write())

    # ai_persona_versions: one FK hop to the persona.
    read, write = _parent_exists("ai_persona_versions", "persona_id")
    _policy("ai_persona_versions", read, write)

    # Version children: join the version chain to the persona.
    for child in ("ai_persona_locales", "ai_persona_tool_rules", "ai_persona_skill_defaults"):
        read, write = _persona_version_child(child, "version_id")
        _policy(child, read, write)

    # Skill-pack versions: one FK hop to the pack.
    read, write = _parent_exists("ai_skill_pack_versions", "pack_id", parent="ai_skill_packs")
    _policy("ai_skill_pack_versions", read, write)

    # Skill-pack locales: version -> pack.
    read, write = _skill_version_child("ai_skill_pack_locales", "version_id")
    _policy("ai_skill_pack_locales", read, write)

    # Tool policies: one FK hop to the policy set.
    read, write = _parent_exists("ai_tool_policies", "policy_set_id", parent="ai_tool_policy_sets")
    _policy("ai_tool_policies", read, write)

    bind = op.get_bind()
    if _role_exists(bind, APP_ROLE):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {', '.join(TABLES)} TO {APP_ROLE}")


def downgrade() -> None:
    for table in TABLES:
        _drop_policies(table)

    op.drop_constraint("fk_chat_sessions_persona_id", "chat_sessions", type_="foreignkey")
    op.drop_column("chat_sessions", "persona_locale")
    op.drop_column("chat_sessions", "persona_id")
    op.drop_column("chat_messages", "metadata_json")
    for name in (
        "persona_id",
        "persona_version_id",
        "persona_locale_id",
        "persona_locale",
        "prompt_hash",
        "skill_version_ids",
        "bound_tool_keys",
        "tool_policy_hash",
        "fallback_from",
        "fallback_to",
    ):
        op.drop_column("ai_call_logs", name)

    for table in TABLES:
        op.drop_table(table)
