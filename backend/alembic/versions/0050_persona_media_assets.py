"""Content-addressed persona media assets (plan 253 Phase 1).

Adds ``ai_persona_media_assets``: one tenant-owned row per uploaded avatar or
tag logo, holding the canonical image metadata plus object-store keys for the
full re-encoded image and its thumbnail. Bytes are content addressed in the
configured object-store backend (``tenants/<tenant>/persona-media/...``), never
in a public bucket and never in the database.

RLS is tenant-scoped (read/write own tenant or the system actor) with four
named policies, mirroring the rest of the tenant tables. Downgrade drops the
policies and the table; persona JSON media references remain untouched (the
objects are reclaimed by reference-aware cleanup while the table exists).

Revision ID: 0050_persona_media_assets
Revises: 0049_persona_hardening
Create Date: 2026-12-15
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0050_persona_media_assets"
down_revision = "0049_persona_hardening"
branch_labels = None
depends_on = None

APP_ROLE = "neuronection_health_app"
_TENANT_CTX = "(SELECT NULLIF(current_setting('app.tenant_id', true), ''))::uuid"
_SYSTEM_CTX = "COALESCE((SELECT NULLIF(current_setting('app.system', true), ''))::boolean, false)"
_TENANT_ONLY = f"tenant_id = {_TENANT_CTX} OR {_SYSTEM_CTX}"
_TABLE = "ai_persona_media_assets"


def _role_exists(bind, role: str) -> bool:
    return (
        bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
        is not None
    )


def _policies() -> None:
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    for name in (
        f"rls_{_TABLE}_read",
        f"rls_{_TABLE}_insert",
        f"rls_{_TABLE}_update",
        f"rls_{_TABLE}_delete",
    ):
        op.execute(f"DROP POLICY IF EXISTS {name} ON {_TABLE}")
    op.execute(f"CREATE POLICY rls_{_TABLE}_read ON {_TABLE} FOR SELECT USING ({_TENANT_ONLY})")
    op.execute(
        f"CREATE POLICY rls_{_TABLE}_insert ON {_TABLE} FOR INSERT WITH CHECK ({_TENANT_ONLY})"
    )
    op.execute(
        f"CREATE POLICY rls_{_TABLE}_update ON {_TABLE} FOR UPDATE "
        f"USING ({_TENANT_ONLY}) WITH CHECK ({_TENANT_ONLY})"
    )
    op.execute(f"CREATE POLICY rls_{_TABLE}_delete ON {_TABLE} FOR DELETE USING ({_TENANT_ONLY})")


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "ai_persona_media_assets",
        sa.Column(
            "id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("asset_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("content_type", sa.String(length=32), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("object_key", sa.String(length=512), nullable=False),
        sa.Column("thumb_content_type", sa.String(length=32), nullable=False),
        sa.Column("thumb_width", sa.Integer(), nullable=False),
        sa.Column("thumb_height", sa.Integer(), nullable=False),
        sa.Column("thumb_bytes", sa.Integer(), nullable=False),
        sa.Column("thumb_sha256", sa.String(length=64), nullable=False),
        sa.Column("thumb_object_key", sa.String(length=512), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_persona_media_assets"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_ai_persona_media_assets_tenant_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_ai_persona_media_assets_created_by",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "asset_id",
            "kind",
            name="uq_ai_persona_media_assets_tenant_id_asset_id_kind",
        ),
        sa.CheckConstraint(
            "kind IN ('avatar', 'tag')",
            name="ck_ai_persona_media_assets_kind_allowed",
        ),
        sa.CheckConstraint(
            "length(asset_id) = 64",
            name="ck_ai_persona_media_assets_asset_id_length",
        ),
        sa.CheckConstraint(
            "bytes > 0 AND thumb_bytes > 0",
            name="ck_ai_persona_media_assets_bytes_positive",
        ),
        sa.CheckConstraint(
            "width > 0 AND height > 0 AND thumb_width > 0 AND thumb_height > 0",
            name="ck_ai_persona_media_assets_dimensions_positive",
        ),
    )
    if bind.dialect.name == "postgresql":
        _policies()
        if _role_exists(bind, APP_ROLE):
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO {APP_ROLE}")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for name in (
            f"rls_{_TABLE}_read",
            f"rls_{_TABLE}_insert",
            f"rls_{_TABLE}_update",
            f"rls_{_TABLE}_delete",
        ):
            op.execute(f"DROP POLICY IF EXISTS {name} ON {_TABLE}")
    op.drop_table(_TABLE)
