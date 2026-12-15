"""share links for the frozen visit-summary artifact (W3.4 / W3.0.10)

One tenant-scoped table. Only hashes are stored: ``token_hash`` is SHA-256 of
the 32-byte token delivered in the URL fragment, ``passcode_hash`` is bcrypt
of the one-time 6/8-digit code. ``snapshot_html`` is the artifact rendered at
creation and served unchanged by the public route.

The lockout counters live on the row (``attempt_count`` lifetime,
``window_attempts`` per rolling hour, ``locked_until``) so the cap is global
per link and cannot be bypassed by rotating source IPs.

RLS: tenant-only policy with the same system-actor escape every tenant table
uses (the public route resolves a token by hash inside a tight system scope,
then plants the row's tenant). Runtime grants are issued when the app role
exists.

Downgrade drops the table and its indexes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.models.share_link import ShareLinkStatus

revision = "0044_share_links"
down_revision = "0043_visit_summary_cache"
branch_labels = None
depends_on = None

APP_ROLE = "neuronection_health_app"

_TENANT_CTX = "(SELECT NULLIF(current_setting('app.tenant_id', true), ''))::uuid"
_SYSTEM_CTX = "COALESCE((SELECT NULLIF(current_setting('app.system', true), ''))::boolean, false)"
TENANT_ONLY = f"tenant_id = {_TENANT_CTX} OR {_SYSTEM_CTX}"

_STATUSES_IN = ", ".join(f"'{member.value}'" for member in ShareLinkStatus)


def upgrade() -> None:
    op.create_table(
        "share_links",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("patient_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("passcode_hash", sa.String(length=255), nullable=False),
        sa.Column("passcode_length", sa.Integer(), server_default=sa.text("6"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                ShareLinkStatus,
                native_enum=False,
                values_callable=lambda obj: [member.value for member in obj],
                length=16,
                create_constraint=False,
            ),
            server_default=sa.text(f"'{ShareLinkStatus.ACTIVE.value}'"),
            nullable=False,
        ),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("created_by_integration_id", sa.UUID(), nullable=True),
        sa.Column("snapshot_html", sa.Text(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("20"), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "window_started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("window_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.CheckConstraint(
            f"status IN ({_STATUSES_IN})",
            name=op.f("ck_share_links_status_vocabulary"),
        ),
        sa.CheckConstraint("max_attempts > 0", name=op.f("ck_share_links_max_attempts_positive")),
        sa.CheckConstraint(
            "passcode_length IN (6, 8)",
            name=op.f("ck_share_links_passcode_length_vocabulary"),
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND window_attempts >= 0",
            name=op.f("ck_share_links_attempt_counts_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_share_links_tenant_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"],
            ["fhir_patients.id"],
            name=op.f("fk_share_links_patient_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_share_links_created_by_user_id"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_integration_id"],
            ["user_integrations.id"],
            name=op.f("fk_share_links_created_by_integration_id"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_share_links")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_share_links_token_hash")),
    )

    op.create_index("ix_share_links_tenant_id", "share_links", ["tenant_id"], unique=False)
    op.create_index("ix_share_links_patient_id", "share_links", ["patient_id"], unique=False)
    op.create_index("ix_share_links_expires_at", "share_links", ["expires_at"], unique=False)
    op.create_index("ix_share_links_locked_until", "share_links", ["locked_until"], unique=False)
    op.create_index(
        "ix_share_links_created_by_user_id",
        "share_links",
        ["created_by_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_share_links_created_by_integration_id",
        "share_links",
        ["created_by_integration_id"],
        unique=False,
    )
    op.create_index("ix_share_links_created_at", "share_links", ["created_at"], unique=False)
    op.create_index("ix_share_links_updated_at", "share_links", ["updated_at"], unique=False)

    op.execute("ALTER TABLE share_links ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY rls_tenant ON share_links USING ({TENANT_ONLY}) WITH CHECK ({TENANT_ONLY})"
    )

    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": APP_ROLE}).scalar():
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON share_links TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_index("ix_share_links_updated_at", table_name="share_links")
    op.drop_index("ix_share_links_created_at", table_name="share_links")
    op.drop_index("ix_share_links_created_by_integration_id", table_name="share_links")
    op.drop_index("ix_share_links_created_by_user_id", table_name="share_links")
    op.drop_index("ix_share_links_locked_until", table_name="share_links")
    op.drop_index("ix_share_links_expires_at", table_name="share_links")
    op.drop_index("ix_share_links_patient_id", table_name="share_links")
    op.drop_index("ix_share_links_tenant_id", table_name="share_links")
    op.drop_table("share_links")
