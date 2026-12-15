"""mobile_push_targets.integration_id: ON DELETE SET NULL, not CASCADE.

W3 exit (revocation delivery). Deleting an integration used to cascade-delete
the device's push target, so the ``access_revoked`` notice emitted on that
delete had nowhere to go: the lost phone kept cached PHI until the app was
opened by hand.

The row is a per-device registration owned by the user; ``integration_id``
only scopes the registration challenge, and delivery resolves by owner. On
integration deletion the binding is cleared (``SET NULL``) and the device
stays reachable; unbound rows age out under the existing
``mobile_push_targets`` retention policy.

Reversible: downgrade restores ``ON DELETE CASCADE`` (already-unbound rows
stay NULL and are valid under either rule).

Revision ID: 0042_push_target_set_null
Revises: 0041_document_search_trgm
Create Date: 2026-12-11
"""

from __future__ import annotations

from alembic import op

revision = "0042_push_target_set_null"
down_revision = "0041_document_search_trgm"
branch_labels = None
depends_on = None

TABLE = "mobile_push_targets"
FK = "fk_mobile_push_targets_integration_id_user_integrations"


def upgrade() -> None:
    op.drop_constraint(FK, TABLE, type_="foreignkey")
    op.create_foreign_key(
        FK,
        TABLE,
        "user_integrations",
        ["integration_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(FK, TABLE, type_="foreignkey")
    op.create_foreign_key(
        FK,
        TABLE,
        "user_integrations",
        ["integration_id"],
        ["id"],
        ondelete="CASCADE",
    )
