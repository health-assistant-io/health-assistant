"""Explicit ``seed_sources.retired`` marker (retired vs disabled).

``retire_source`` used to only flip ``enabled`` false, making a retired
source indistinguishable from a disabled one in the admin view and letting a
caller re-enable it. The column records the terminal state; existing rows
with a successful ``seed.source.retire`` audit event are backfilled.

Revision ID: 0052_seed_source_retired
Revises: 0051_seed_provenance_user_rows
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0052_seed_source_retired"
down_revision = "0051_seed_provenance_user_rows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "seed_sources",
        sa.Column("retired", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.execute(
        """
        UPDATE seed_sources s
        SET retired = true
        WHERE EXISTS (
            SELECT 1 FROM audit_events a
            WHERE a.action = 'seed.source.retire'
              AND a.resource_type = 'seed_source'
              AND a.outcome = 'ok'
              AND a.resource_id = s.id
        )
        """
    )


def downgrade() -> None:
    op.drop_column("seed_sources", "retired")
