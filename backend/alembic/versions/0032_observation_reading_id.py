"""fhir_observations.reading_id: group the rows of one blood-pressure reading

Revision ID: 0032_observation_reading_id
Revises: 0031_observation_meta
Create Date: 2026-12-09

BUG-013: a blood pressure reading can arrive as one FHIR panel row
(``85354-9`` with ``component[]``) or as separate systolic/diastolic
observations. The latter must share one reading identity and one timestamp
without merging or deleting either source row. ``reading_id`` is that nullable
grouping key; a panel row gets one too so a duplicated panel + components can
be de-duplicated on read.

Additive and nullable: existing rows keep NULL. Downgrade drops the index and
column; no row is touched, so row counts and values are intact.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0032_observation_reading_id"
down_revision = "0031_observation_meta"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fhir_observations",
        sa.Column("reading_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        "ix_observation_reading_id",
        "fhir_observations",
        ["reading_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_observation_reading_id", table_name="fhir_observations")
    op.drop_column("fhir_observations", "reading_id")
