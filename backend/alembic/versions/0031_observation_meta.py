"""fhir_observations.meta_data: write-path flags (BUG-008 unit marker)

Revision ID: 0031_observation_meta
Revises: 0030_reminder_timezone
Create Date: 2026-12-09

The unit-normalization chokepoint needs somewhere to record that a result kept
its printed unit because no declared conversion reaches the catalog's preferred
unit (``unit_unconverted``). The FHIR resource must stay clean, so the flag
lives in a nullable JSONB column rather than in ``code``/``valueQuantity``.

Additive and nullable: existing rows keep NULL (treated as "no flag"). Downgrade
drops the column; nothing else reads it.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0031_observation_meta"
down_revision = "0030_reminder_timezone"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fhir_observations",
        sa.Column("meta_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("fhir_observations", "meta_data")
