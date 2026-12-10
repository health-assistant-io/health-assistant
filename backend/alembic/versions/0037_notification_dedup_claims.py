"""notification dedupe claims — the durable sent marker (W2.0c)

Creates ``notification_dedup_claims`` (see
:class:`app.models.notification.NotificationDedupClaim`). Additive: one new
table, no existing row or column is touched.

The pre-existing digest collapse in ``notification_service.emit`` was a
lookup-then-insert with no uniqueness, so two concurrent passes could both
insert. This table is the arbiter: one row per live ``(tenant_id, dedup_key)``,
claimed with ``INSERT … ON CONFLICT DO UPDATE … WHERE expires_at <= now()``.
An expired claim is re-claimable, which preserves the TTL semantics (the same
key may legitimately emit again after its window).

Row laws as constraints/indexes:

* ``uq_notification_dedup_claims_tenant_key`` — exactly one live claim per
  tenant + key (the concurrency gate);
* ``ix_notification_dedup_claims_expires_at`` — the purge scan (owners delete
  expired claims on each scheduled pass);
* cascade FK on the tenant, ``SET NULL`` on the notification link so an
  erased event never erases the claim history.

NOT-NULL tenant, so this revision owns the ``TENANT_ONLY`` RLS policy and the
runtime role's grants.

Downgrade drops the table, its indexes and its policy.

Revision ID: 0037_notification_dedup_claims
Revises: 0036_medication_dose_events
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0037_notification_dedup_claims"
down_revision = "0036_medication_dose_events"
branch_labels = None
depends_on = None

APP_ROLE = "neuronection_health_app"

_TENANT_CTX = "(SELECT NULLIF(current_setting('app.tenant_id', true), ''))::uuid"
_SYSTEM_CTX = "COALESCE((SELECT NULLIF(current_setting('app.system', true), ''))::boolean, false)"
TENANT_ONLY = f"tenant_id = {_TENANT_CTX} OR {_SYSTEM_CTX}"


def upgrade() -> None:
    op.create_table(
        "notification_dedup_claims",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("dedup_key", sa.String(length=64), nullable=False),
        sa.Column("notification_id", sa.UUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_notification_dedup_claims_tenant_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["notification_id"],
            ["notifications.id"],
            name=op.f("fk_notification_dedup_claims_notification_id"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_dedup_claims")),
        sa.UniqueConstraint(
            "tenant_id",
            "dedup_key",
            name=op.f("uq_notification_dedup_claims_tenant_key"),
        ),
    )
    op.create_index(
        "ix_notification_dedup_claims_expires_at",
        "notification_dedup_claims",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_notification_dedup_claims_tenant_id",
        "notification_dedup_claims",
        ["tenant_id"],
        unique=False,
    )
    # TimestampMixin declares both columns ``index=True``; the drift gate
    # compares model metadata to the database, so the migration must own the
    # indexes too (and drop them on downgrade).
    op.create_index(
        "ix_notification_dedup_claims_created_at",
        "notification_dedup_claims",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_notification_dedup_claims_updated_at",
        "notification_dedup_claims",
        ["updated_at"],
        unique=False,
    )
    op.execute("ALTER TABLE notification_dedup_claims ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY rls_tenant ON notification_dedup_claims "
        f"USING ({TENANT_ONLY}) WITH CHECK ({TENANT_ONLY})"
    )
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": APP_ROLE}).scalar():
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON notification_dedup_claims TO {APP_ROLE}"
        )


def downgrade() -> None:
    op.drop_index(
        "ix_notification_dedup_claims_updated_at", table_name="notification_dedup_claims"
    )
    op.drop_index(
        "ix_notification_dedup_claims_created_at", table_name="notification_dedup_claims"
    )
    op.drop_index(
        "ix_notification_dedup_claims_tenant_id", table_name="notification_dedup_claims"
    )
    op.drop_index(
        "ix_notification_dedup_claims_expires_at", table_name="notification_dedup_claims"
    )
    op.drop_table("notification_dedup_claims")
