"""W2 exit fixes: device timezone and the dedicated digest type.

* ``mobile_push_targets.timezone`` — the IANA zone the companion app
  schedules its local reminders in. Nullable: existing rows keep the
  user → tenant → UTC fallback until the app re-registers. Downgrade drops
  the column.
* ``notificationtype`` gains ``DIGEST`` so the weekly summary is a real
  notification type instead of overloading ``CUSTOM`` (which the app maps
  to the security channel). Postgres cannot drop an enum label, so the
  downgrade drops the column and leaves the label in place (the same
  documented doctrine as ``0019_session_metadata``); the upgrade uses
  ``IF NOT EXISTS`` so a round-trip stays clean.

Revision ID: 0040_w2_exit_escalation
Revises: 0039_notification_default_rule
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0040_w2_exit_escalation"
down_revision = "0039_notification_default_rule"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mobile_push_targets",
        sa.Column("timezone", sa.String(length=64), nullable=True),
    )
    op.execute("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'DIGEST'")


def downgrade() -> None:
    op.drop_column("mobile_push_targets", "timezone")
