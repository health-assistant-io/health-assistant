"""Add the PAUSED lifecycle status to integrationstatus (plan 0020 W2).

User-initiated pause needs a distinct persisted status so the sync beat,
machine routes and overlay all derive "paused" from the same column
(``user_integrations.status``): the beat already selects ``status = ACTIVE``,
so a paused instance stops syncing without any parallel flag.

Upgrade widens the native PostgreSQL enum ``integrationstatus`` with
``PAUSED``. Downgrade recreates the enum without the label and maps any
paused rows to ``EXPIRED`` (the closest pre-existing non-active state) so old
code can still read every row.

Revision ID: 0053_integration_paused_status
Revises: 0052_integration_catalog_model
Create Date: 2026-12-20
"""

from __future__ import annotations

from alembic import op

revision = "0053_integration_paused_status"
down_revision = "0052_integration_catalog_model"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE integrationstatus ADD VALUE IF NOT EXISTS 'PAUSED'")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute("UPDATE user_integrations SET status = 'EXPIRED' WHERE status::text = 'PAUSED'")
    op.execute("ALTER TYPE integrationstatus RENAME TO integrationstatus_old")
    op.execute("CREATE TYPE integrationstatus AS ENUM ('PENDING', 'ACTIVE', 'EXPIRED', 'ERROR')")
    op.execute(
        "ALTER TABLE user_integrations ALTER COLUMN status TYPE integrationstatus "
        "USING status::text::integrationstatus"
    )
    op.execute("DROP TYPE integrationstatus_old")
