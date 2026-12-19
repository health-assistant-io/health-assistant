"""Official integration catalog model and unified consent target (ADR-0089 D3/D4).

Creates the immutable ``catalog_entry_versions`` sibling table and the
instance-scope singleton ``integration_catalog_state`` table, and generalises
``extension_consents`` to bind to either an imported-lane version
(``version_id``) or an official catalog content version
(``catalog_entry_version_id``) through the same digest-bound consent ledger.

Both new tables have no tenant column (instance-scope rows): no RLS policy is
created and the runtime role receives the guarded explicit grant. The
``extension_consents`` change is additive and old-code compatible during the
deploy window (``version_id`` stays supplied by old code; the new column is
nullable with a CHECK enforcing exactly one non-null target).

Downgrade removes the new tables and restores the imported-lane-only consent
shape; catalog-target consent rows cannot satisfy the restored NOT NULL and
are deleted (old code cannot interpret them).

Revision ID: 0052_integration_catalog_model
Revises: 0051_seed_provenance_user_rows
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0052_integration_catalog_model"
down_revision = "0051_seed_provenance_user_rows"
branch_labels = None
depends_on = None

APP_ROLE = "neuronection_health_app"
CATALOG_TABLE = "catalog_entry_versions"
STATE_TABLE = "integration_catalog_state"
CONSENTS_TABLE = "extension_consents"


def _role_exists(bind, role: str) -> bool:
    return (
        bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
        is not None
    )


def upgrade() -> None:
    bind = op.get_bind()
    json_type = postgresql.JSONB(astext_type=sa.Text())

    op.create_table(
        "catalog_entry_versions",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("extension_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("manifest_digest", sa.String(length=64), nullable=False),
        sa.Column("envelope", json_type, nullable=False),
        sa.Column("contract_version", sa.String(length=32), nullable=False),
        sa.Column("secret_declaration_digest", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_catalog_entry_versions"),
        sa.UniqueConstraint(
            "extension_id",
            "manifest_digest",
            name="uq_catalog_entry_versions_extension_manifest",
        ),
        sa.CheckConstraint(
            "manifest_digest ~ '^[0-9a-f]{64}$'",
            name="ck_catalog_entry_versions_manifest_digest_hex",
        ),
        sa.CheckConstraint(
            "length(extension_id) > 0",
            name="ck_catalog_entry_versions_extension_not_empty",
        ),
    )
    op.create_index(
        "ix_catalog_entry_versions_created_at",
        CATALOG_TABLE,
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_catalog_entry_versions_updated_at",
        CATALOG_TABLE,
        ["updated_at"],
        unique=False,
    )

    op.create_table(
        "integration_catalog_state",
        sa.Column(
            "key",
            sa.String(length=64),
            server_default=sa.text("'default'"),
            nullable=False,
        ),
        sa.Column(
            "source",
            json_type,
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "state",
            json_type,
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("key", name="pk_integration_catalog_state"),
    )
    op.create_index(
        "ix_integration_catalog_state_created_at",
        STATE_TABLE,
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_integration_catalog_state_updated_at",
        STATE_TABLE,
        ["updated_at"],
        unique=False,
    )

    op.alter_column(CONSENTS_TABLE, "version_id", existing_type=sa.UUID(), nullable=True)
    op.add_column(
        CONSENTS_TABLE,
        sa.Column("catalog_entry_version_id", sa.UUID(), nullable=True),
    )
    op.create_foreign_key(
        "fk_extension_consents_catalog_entry_version_id",
        CONSENTS_TABLE,
        CATALOG_TABLE,
        ["catalog_entry_version_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_extension_consents_catalog_entry_version_id",
        CONSENTS_TABLE,
        ["catalog_entry_version_id"],
        unique=False,
    )
    op.create_check_constraint(
        "ck_extension_consents_consent_target_exactly_one",
        CONSENTS_TABLE,
        "num_nonnulls(version_id, catalog_entry_version_id) = 1",
    )
    op.create_unique_constraint(
        "uq_extension_consents_user_catalog_cap",
        CONSENTS_TABLE,
        ["user_id", "catalog_entry_version_id", "capability"],
    )

    if bind.dialect.name == "postgresql" and _role_exists(bind, APP_ROLE):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {CATALOG_TABLE} TO {APP_ROLE}")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {STATE_TABLE} TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_constraint(
        "uq_extension_consents_user_catalog_cap",
        CONSENTS_TABLE,
        type_="unique",
    )
    op.drop_constraint(
        "ck_extension_consents_consent_target_exactly_one",
        CONSENTS_TABLE,
        type_="check",
    )
    op.drop_index("ix_extension_consents_catalog_entry_version_id", table_name=CONSENTS_TABLE)
    op.drop_constraint(
        "fk_extension_consents_catalog_entry_version_id",
        CONSENTS_TABLE,
        type_="foreignkey",
    )
    op.drop_column(CONSENTS_TABLE, "catalog_entry_version_id")
    op.execute(f"DELETE FROM {CONSENTS_TABLE} WHERE version_id IS NULL")
    op.alter_column(CONSENTS_TABLE, "version_id", existing_type=sa.UUID(), nullable=False)

    op.drop_index("ix_integration_catalog_state_updated_at", table_name=STATE_TABLE)
    op.drop_index("ix_integration_catalog_state_created_at", table_name=STATE_TABLE)
    op.drop_table(STATE_TABLE)
    op.drop_index("ix_catalog_entry_versions_updated_at", table_name=CATALOG_TABLE)
    op.drop_index("ix_catalog_entry_versions_created_at", table_name=CATALOG_TABLE)
    op.drop_table(CATALOG_TABLE)
