"""mobile_push_targets: app medication-reminder capability (W2.0.7)

The companion app reports whether its local medication reminders are on. The
server may only let a bound app own a patient's reminders while the app says
it schedules them; ``reminders_enabled=false`` (the default, and what an older
app that omits the field registers) restores server reminders.

Additive and non-null with a false default: existing rows keep receiving
server reminders until the app re-registers with ``true``. No backfill.

Downgrade drops the column.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0038_push_reminders_enabled"
down_revision = "0037_notification_dedup_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mobile_push_targets",
        sa.Column(
            "reminders_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("mobile_push_targets", "reminders_enabled")
