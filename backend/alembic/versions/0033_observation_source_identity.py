"""fhir_observations source identity: corrected results update, replays dedup

Revision ID: 0033_observation_source_identity
Revises: 0032_observation_reading_id
Create Date: 2026-12-09

BUG-014: observations carried no stable source identity, so a corrected lab
result arrived as a second row and a re-sync only deduped on the value-shaped
natural key. They now carry the same ``source_integration_id`` +
``external_id`` pair as documents/examinations/clinical events, enforced by the
partial unique index ``uq_observation_integration_dedup``.

Additive and nullable: existing rows keep NULL and are not backfilled (their
upstream identity is unknown), so they bypass the partial index. Downgrade
drops the index and both columns; no row is touched.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0033_observation_source_identity"
down_revision = "0032_observation_reading_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fhir_observations",
        sa.Column("source_integration_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "fhir_observations",
        sa.Column("external_id", sa.String(length=255), nullable=True),
    )
    op.create_foreign_key(
        "fk_fhir_observations_source_integration_id",
        "fhir_observations",
        "user_integrations",
        ["source_integration_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_fhir_observations_source_integration_id",
        "fhir_observations",
        ["source_integration_id"],
    )
    op.create_index(
        "ix_fhir_observations_external_id",
        "fhir_observations",
        ["external_id"],
    )
    op.create_index(
        "uq_observation_integration_dedup",
        "fhir_observations",
        ["tenant_id", "patient_id", "source_integration_id", "external_id"],
        unique=True,
        postgresql_where=sa.text("external_id IS NOT NULL"),
        sqlite_where=sa.text("external_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_observation_integration_dedup", table_name="fhir_observations")
    op.drop_index("ix_fhir_observations_external_id", table_name="fhir_observations")
    op.drop_index(
        "ix_fhir_observations_source_integration_id", table_name="fhir_observations"
    )
    op.drop_constraint(
        "fk_fhir_observations_source_integration_id",
        "fhir_observations",
        type_="foreignkey",
    )
    op.drop_column("fhir_observations", "external_id")
    op.drop_column("fhir_observations", "source_integration_id")
