"""mobile_push_targets: endpoint challenge handshake

Revision ID: 0035_bridge_push_challenge
Revises: 0034_patient_sex_at_birth
Create Date: 2026-12-10

The bridge registers a UnifiedPush/FCM endpoint through the machine credential,
which a leaked ``api_secret`` could otherwise redirect to an attacker. The
endpoint is now registered *pending* and bound to the registering integration
(``integration_id``); the server pushes a one-time ``challenge_id`` to it and
only a caller that received that push can confirm it (clearing the challenge and
activating the row). Delivery forwards to active (confirmed) rows only.

Additive and nullable: existing rows keep ``integration_id``/``challenge_id``
NULL and stay active — they were registered through the same credential before
the handshake, so nothing is rewritten. Downgrade drops the two columns and the
lookup index.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0035_bridge_push_challenge"
down_revision = "0034_patient_sex_at_birth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mobile_push_targets",
        sa.Column("integration_id", sa.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "mobile_push_targets",
        sa.Column("challenge_id", sa.String(length=64), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_mobile_push_targets_integration_id_user_integrations"),
        "mobile_push_targets",
        "user_integrations",
        ["integration_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        op.f("ix_mobile_push_targets_integration_id"),
        "mobile_push_targets",
        ["integration_id"],
        unique=False,
    )
    op.create_index(
        "ix_mobile_push_targets_integration_challenge",
        "mobile_push_targets",
        ["integration_id", "challenge_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_mobile_push_targets_integration_challenge", table_name="mobile_push_targets")
    op.drop_index(
        op.f("ix_mobile_push_targets_integration_id"), table_name="mobile_push_targets"
    )
    op.drop_constraint(
        op.f("fk_mobile_push_targets_integration_id_user_integrations"),
        "mobile_push_targets",
        type_="foreignkey",
    )
    op.drop_column("mobile_push_targets", "challenge_id")
    op.drop_column("mobile_push_targets", "integration_id")
