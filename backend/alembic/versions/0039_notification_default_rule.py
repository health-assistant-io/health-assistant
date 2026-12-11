"""notification_rules: one seeded out-of-range default (W2.0.6)

Adds the partial unique index that makes the lazy default-rule ensure
idempotent: at most one wildcard (``biomarker_id IS NULL``)
``OUT_OF_NORMAL_RANGE`` rule per tenant/patient. The rule itself is created on
first observation ingest (see ``notification_rule_service.ensure_default_rule``)
so a fresh tenant gets an owner alert without a separate data backfill; this
index is the arbiter when two first ingests race.

The index does not apply to user-authored rules scoped to one biomarker, and a
disabled default stays the single row (re-enabling resumes alerts).

Downgrade drops the index only — no row is created or removed here.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0039_notification_default_rule"
down_revision = "0038_push_reminders_enabled"
branch_labels = None
depends_on = None

INDEX = "uq_notification_rule_default_out_of_range"
PREDICATE = (
    "rule_type = 'OUT_OF_NORMAL_RANGE' AND biomarker_id IS NULL AND patient_id IS NOT NULL"
)


def upgrade() -> None:
    op.create_index(
        INDEX,
        "notification_rules",
        ["tenant_id", "patient_id"],
        unique=True,
        postgresql_where=sa.text(PREDICATE),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="notification_rules")
