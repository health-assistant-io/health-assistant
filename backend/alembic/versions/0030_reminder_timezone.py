"""users/tenants.timezone: IANA zone for reminder wall-clock times (BUG-004)

Revision ID: 0030_reminder_timezone
Revises: 0029_extraction_origin
Create Date: 2026-12-09

Reminder triggers stored only a wall-clock time (``"09:00"``) and the
scheduler interpreted it in UTC, so a 09:00 dose fired at 11:00 in Athens
and 01:00 in California. The resolution chain is now trigger config →
user → tenant → UTC; these two nullable columns supply the user and
tenant links. NULL means "not set", so existing rows keep the UTC
behaviour until someone opts in.

Downgrade drops both columns; nothing else reads them.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0030_reminder_timezone"
down_revision = "0029_extraction_origin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("timezone", sa.String(length=64), nullable=True))
    op.add_column("tenants", sa.Column("timezone", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("tenants", "timezone")
    op.drop_column("users", "timezone")
