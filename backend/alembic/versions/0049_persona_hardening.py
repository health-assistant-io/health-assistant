"""Persona contract hardening + draft staging (plan 244 §B / plan 247 §1).

Adds the per-persona draft table with RLS and a version identity/media
snapshot, aligns the persona/locale column caps and icon/accent vocabularies
with the vendored contract, and normalizes existing rows before narrowing the
columns:

* names/descriptions over 40/120 are truncated (code points);
* icons outside the contract enum become ``sparkles``; accents become
  ``neutral``;
* locale/response language codes are truncated to 35 characters and an
  overlong timestamp-free locale field follows the 40/120/500 caps.

The draft table is additive; existing personas have no draft row (the admin
detail falls back to published values). Downgrade drops the draft table and
restores the pre-hardening widths. The migration is Postgres-first; the
0048-only SQLite smoke test is explicitly scoped and does not claim this full
chain.

Revision ID: 0049_persona_hardening
Revises: 0048_persona_media_tags
Create Date: 2026-12-15
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0049_persona_hardening"
down_revision = "0048_persona_media_tags"
branch_labels = None
depends_on = None

APP_ROLE = "neuronection_health_app"

ICONS = (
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
)
ACCENTS = ("primary", "ai", "success", "warning", "neutral")


def _json_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.JSONB(astext_type=sa.Text())
    return sa.JSON()


def _in_list(values: tuple[str, ...]) -> str:
    return ", ".join("'" + value.replace("'", "''") + "'" for value in values)


def _truncate_sql(bind, table: str, column: str, limit: int) -> None:
    if bind.dialect.name == "postgresql":
        op.execute(
            f"UPDATE {table} SET {column} = left({column}, {limit}) "
            f"WHERE length({column}) > {limit}"
        )
    else:
        op.execute(
            f"UPDATE {table} SET {column} = substr({column}, 1, {limit}) "
            f"WHERE length({column}) > {limit}"
        )


def _normalize_existing(bind) -> None:
    _truncate_sql(bind, "ai_personas", "key", 64)
    _truncate_sql(bind, "ai_personas", "name", 40)
    _truncate_sql(bind, "ai_personas", "description", 120)
    _truncate_sql(bind, "ai_persona_versions", "default_locale", 35)
    _truncate_sql(bind, "ai_persona_versions", "response_language", 35)
    _truncate_sql(bind, "ai_persona_locales", "locale", 35)
    _truncate_sql(bind, "ai_persona_locales", "name", 40)
    _truncate_sql(bind, "ai_persona_locales", "description", 120)
    _truncate_sql(bind, "ai_persona_locales", "language_notes", 500)
    op.execute(
        f"UPDATE ai_personas SET icon = 'sparkles' "
        f"WHERE icon IS NULL OR icon NOT IN ({_in_list(ICONS)})"
    )
    op.execute(
        f"UPDATE ai_personas SET accent = 'neutral' "
        f"WHERE accent IS NULL OR accent NOT IN ({_in_list(ACCENTS)})"
    )


def _backfill_identity(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        """
        UPDATE ai_persona_versions v
        SET identity = jsonb_build_object(
            'name', p.name,
            'description', p.description,
            'icon', p.icon,
            'accent', p.accent,
            'avatar', p.avatar,
            'tags', p.tags
        )
        FROM ai_personas p
        WHERE p.id = v.persona_id AND v.identity IS NULL
        """
    )


def _draft_policies() -> None:
    tenant = "(SELECT NULLIF(current_setting('app.tenant_id', true), ''))::uuid"
    system = "COALESCE((SELECT NULLIF(current_setting('app.system', true), ''))::boolean, false)"
    user = "(SELECT NULLIF(current_setting('app.user_id', true), ''))::uuid"
    read = (
        f"EXISTS (SELECT 1 FROM ai_personas p WHERE p.id = ai_persona_drafts.persona_id "
        f"AND ((p.scope = 'user' AND p.tenant_id = {tenant} AND p.user_id = {user}) "
        f"OR (p.scope = 'tenant' AND (p.tenant_id = {tenant} OR {system})) "
        f"OR (p.scope = 'system' AND ({tenant} IS NOT NULL OR {system}))))"
    )
    write = (
        f"EXISTS (SELECT 1 FROM ai_personas p WHERE p.id = ai_persona_drafts.persona_id "
        f"AND ((p.scope = 'user' AND p.tenant_id = {tenant} AND p.user_id = {user}) "
        f"OR (p.scope = 'tenant' AND p.tenant_id = {tenant}) "
        f"OR (p.scope = 'system' AND {system})))"
    )
    op.execute("ALTER TABLE ai_persona_drafts ENABLE ROW LEVEL SECURITY")
    for name in (
        "rls_ai_persona_drafts_read",
        "rls_ai_persona_drafts_insert",
        "rls_ai_persona_drafts_update",
        "rls_ai_persona_drafts_delete",
    ):
        op.execute(f"DROP POLICY IF EXISTS {name} ON ai_persona_drafts")
    op.execute(
        f"CREATE POLICY rls_ai_persona_drafts_read ON ai_persona_drafts FOR SELECT USING ({read})"
    )
    op.execute(
        f"CREATE POLICY rls_ai_persona_drafts_insert ON ai_persona_drafts "
        f"FOR INSERT WITH CHECK ({write})"
    )
    op.execute(
        f"CREATE POLICY rls_ai_persona_drafts_update ON ai_persona_drafts "
        f"FOR UPDATE USING ({write}) WITH CHECK ({write})"
    )
    op.execute(
        f"CREATE POLICY rls_ai_persona_drafts_delete ON ai_persona_drafts "
        f"FOR DELETE USING ({write})"
    )


def _role_exists(bind, role: str) -> bool:
    return (
        bind.execute(
            sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
        ).scalar()
        is not None
    )


def upgrade() -> None:
    bind = op.get_bind()
    json_type = _json_type(bind)
    _normalize_existing(bind)

    op.alter_column(
        "ai_personas",
        "key",
        type_=sa.String(length=64),
        existing_type=sa.String(length=80),
        existing_nullable=False,
    )
    op.alter_column(
        "ai_personas",
        "name",
        type_=sa.String(length=40),
        existing_type=sa.String(length=80),
        existing_nullable=False,
    )
    op.alter_column(
        "ai_personas",
        "description",
        type_=sa.String(length=120),
        existing_type=sa.String(length=160),
        existing_nullable=False,
        existing_server_default=sa.text("''"),
    )
    op.create_check_constraint(
        "ck_ai_personas_icon_allowed",
        "ai_personas",
        f"icon IN ({_in_list(ICONS)})",
    )
    op.create_check_constraint(
        "ck_ai_personas_accent_allowed",
        "ai_personas",
        f"accent IN ({_in_list(ACCENTS)})",
    )
    op.create_check_constraint(
        "ck_ai_personas_name_length",
        "ai_personas",
        "length(name) BETWEEN 1 AND 40",
    )
    op.create_check_constraint(
        "ck_ai_personas_description_length",
        "ai_personas",
        "length(description) <= 120",
    )

    op.alter_column(
        "ai_persona_versions",
        "default_locale",
        type_=sa.String(length=35),
        existing_type=sa.String(length=20),
        existing_nullable=False,
        existing_server_default=sa.text("'en'"),
    )
    op.alter_column(
        "ai_persona_versions",
        "response_language",
        type_=sa.String(length=35),
        existing_type=sa.String(length=20),
        existing_nullable=False,
        existing_server_default=sa.text("'auto'"),
    )
    op.drop_constraint(
        "ck_ai_persona_versions_response_language_allowed",
        "ai_persona_versions",
        type_="check",
    )
    op.create_check_constraint(
        "ck_ai_persona_versions_response_language_allowed",
        "ai_persona_versions",
        "response_language = 'auto' OR length(response_language) BETWEEN 2 AND 35",
    )
    op.create_check_constraint(
        "ck_ai_persona_versions_default_locale_allowed",
        "ai_persona_versions",
        "length(default_locale) BETWEEN 2 AND 35",
    )
    op.add_column(
        "ai_persona_versions",
        sa.Column("identity", json_type, nullable=True),
    )
    _backfill_identity(bind)

    op.alter_column(
        "ai_persona_locales",
        "locale",
        type_=sa.String(length=35),
        existing_type=sa.String(length=20),
        existing_nullable=False,
    )
    op.alter_column(
        "ai_persona_locales",
        "name",
        type_=sa.String(length=40),
        existing_type=sa.String(length=80),
        existing_nullable=False,
    )
    op.alter_column(
        "ai_persona_locales",
        "description",
        type_=sa.String(length=120),
        existing_type=sa.String(length=160),
        existing_nullable=False,
        existing_server_default=sa.text("''"),
    )

    op.create_table(
        "ai_persona_drafts",
        sa.Column(
            "id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("persona_id", sa.UUID(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("base_version_id", sa.UUID(), nullable=True),
        sa.Column("version_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column(
            "description", sa.String(length=120), server_default=sa.text("''"), nullable=False
        ),
        sa.Column(
            "icon", sa.String(length=40), server_default=sa.text("'sparkles'"), nullable=False
        ),
        sa.Column(
            "accent", sa.String(length=20), server_default=sa.text("'neutral'"), nullable=False
        ),
        sa.Column("avatar", json_type, nullable=True),
        sa.Column(
            "tags",
            json_type,
            server_default=sa.text("'[]'::jsonb" if bind.dialect.name == "postgresql" else "'[]'"),
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_ai_persona_drafts"),
        sa.ForeignKeyConstraint(
            ["persona_id"],
            ["ai_personas.id"],
            name="fk_ai_persona_drafts_persona_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["base_version_id"],
            ["ai_persona_versions.id"],
            name="fk_ai_persona_drafts_base_version_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["ai_persona_versions.id"],
            name="fk_ai_persona_drafts_version_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_ai_persona_drafts_created_by",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name="fk_ai_persona_drafts_updated_by",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("persona_id", name="uq_ai_persona_drafts_persona_id"),
        sa.CheckConstraint(
            f"icon IN ({_in_list(ICONS)})", name="ck_ai_persona_drafts_icon_allowed"
        ),
        sa.CheckConstraint(
            f"accent IN ({_in_list(ACCENTS)})", name="ck_ai_persona_drafts_accent_allowed"
        ),
        sa.CheckConstraint(
            "length(name) BETWEEN 1 AND 40", name="ck_ai_persona_drafts_name_length"
        ),
        sa.CheckConstraint(
            "length(description) <= 120",
            name="ck_ai_persona_drafts_description_length",
        ),
    )
    if bind.dialect.name == "postgresql":
        _draft_policies()
        if _role_exists(bind, APP_ROLE):
            op.execute(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ai_persona_drafts TO {APP_ROLE}"
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS rls_ai_persona_drafts_read ON ai_persona_drafts")
        op.execute("DROP POLICY IF EXISTS rls_ai_persona_drafts_insert ON ai_persona_drafts")
        op.execute("DROP POLICY IF EXISTS rls_ai_persona_drafts_update ON ai_persona_drafts")
        op.execute("DROP POLICY IF EXISTS rls_ai_persona_drafts_delete ON ai_persona_drafts")
    op.drop_table("ai_persona_drafts")

    op.drop_column("ai_persona_versions", "identity")
    op.drop_constraint(
        "ck_ai_persona_versions_default_locale_allowed",
        "ai_persona_versions",
        type_="check",
    )
    op.drop_constraint(
        "ck_ai_persona_versions_response_language_allowed",
        "ai_persona_versions",
        type_="check",
    )
    _truncate_sql(bind, "ai_persona_versions", "default_locale", 20)
    _truncate_sql(bind, "ai_persona_versions", "response_language", 20)
    op.alter_column(
        "ai_persona_versions",
        "default_locale",
        type_=sa.String(length=20),
        existing_type=sa.String(length=35),
        existing_nullable=False,
        existing_server_default=sa.text("'en'"),
    )
    op.alter_column(
        "ai_persona_versions",
        "response_language",
        type_=sa.String(length=20),
        existing_type=sa.String(length=35),
        existing_nullable=False,
        existing_server_default=sa.text("'auto'"),
    )
    op.create_check_constraint(
        "ck_ai_persona_versions_response_language_allowed",
        "ai_persona_versions",
        "response_language = 'auto' OR length(response_language) BETWEEN 2 AND 20",
    )

    _truncate_sql(bind, "ai_persona_locales", "locale", 20)
    _truncate_sql(bind, "ai_persona_locales", "name", 80)
    _truncate_sql(bind, "ai_persona_locales", "description", 160)
    op.alter_column(
        "ai_persona_locales",
        "locale",
        type_=sa.String(length=20),
        existing_type=sa.String(length=35),
        existing_nullable=False,
    )
    op.alter_column(
        "ai_persona_locales",
        "name",
        type_=sa.String(length=80),
        existing_type=sa.String(length=40),
        existing_nullable=False,
    )
    op.alter_column(
        "ai_persona_locales",
        "description",
        type_=sa.String(length=160),
        existing_type=sa.String(length=120),
        existing_nullable=False,
        existing_server_default=sa.text("''"),
    )

    op.drop_constraint("ck_ai_personas_description_length", "ai_personas", type_="check")
    op.drop_constraint("ck_ai_personas_name_length", "ai_personas", type_="check")
    op.drop_constraint("ck_ai_personas_accent_allowed", "ai_personas", type_="check")
    op.drop_constraint("ck_ai_personas_icon_allowed", "ai_personas", type_="check")
    _truncate_sql(bind, "ai_personas", "name", 80)
    _truncate_sql(bind, "ai_personas", "description", 160)
    op.alter_column(
        "ai_personas",
        "key",
        type_=sa.String(length=80),
        existing_type=sa.String(length=64),
        existing_nullable=False,
    )
    op.alter_column(
        "ai_personas",
        "name",
        type_=sa.String(length=80),
        existing_type=sa.String(length=40),
        existing_nullable=False,
    )
    op.alter_column(
        "ai_personas",
        "description",
        type_=sa.String(length=160),
        existing_type=sa.String(length=120),
        existing_nullable=False,
        existing_server_default=sa.text("''"),
    )
