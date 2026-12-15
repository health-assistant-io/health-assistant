"""share-link snapshot PHI clearing (W3.4 security review)

``share_links.snapshot_html`` becomes nullable so a revoked or expired link
can erase the frozen PHI body while keeping its metadata row (id, dates,
status) for the owner's list and the neutral gone page.

Downgrade restores NOT NULL only when no null bodies remain; a downgrade with
cleared rows is refused rather than fabricating PHI. Existing rows in a
pre-review database are backfilled nowhere: only revoked/expired rows may be
null, and the application writes that state on revoke/sweep.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0045_share_link_phi_clear"
down_revision = "0044_share_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("share_links", "snapshot_html", existing_type=sa.Text(), nullable=True)


def downgrade() -> None:
    bind = op.get_bind()
    nulls = bind.execute(
        sa.text("SELECT count(*) FROM share_links WHERE snapshot_html IS NULL")
    ).scalar_one()
    if nulls:
        raise RuntimeError(
            "cannot restore NOT NULL: share_links rows with cleared PHI exist "
            f"({nulls}); keep the nullable column or delete those rows first"
        )
    op.alter_column("share_links", "snapshot_html", existing_type=sa.Text(), nullable=False)
