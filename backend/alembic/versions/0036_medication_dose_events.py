"""medication dose events — the app's taken/skipped/snoozed ledger (W2.0a)

Creates ``medication_dose_events`` (see
:mod:`app.models.medication_dose_event`). Additive: one new table, no existing
row or column is touched.

Row laws as constraints/indexes:

* ``uq_medication_dose_events_tenant_client_uuid`` — the offline outbox
  identity: a replay resolves to the same row instead of duplicating it;
* ``ix_medication_dose_events_patient_scheduled_at`` — the adherence/list
  range scan per patient;
* ``ck_medication_dose_events_status_vocabulary`` — the closed action set
  (``taken`` / ``skipped`` / ``snoozed``);
* cascade FKs on tenant/patient/medication, ``SET NULL`` on the actor links so
  a deleted credential never erases the historical record.

``snoozed_until`` is a first-class column, not a local-only app flag: the
server's escalation grace window (W2.0c) reads it.

NOT-NULL tenant, so this revision owns the ``TENANT_ONLY`` RLS policy and the
runtime role's grants (0016 excludes post-0016 tables from its flavor map).

Downgrade drops the table, its indexes and its policy.

Revision ID: 0036_medication_dose_events
Revises: 0035_bridge_push_challenge
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.models.medication_dose_event import STATUSES, DoseEventStatus

revision = "0036_medication_dose_events"
down_revision = "0035_bridge_push_challenge"
branch_labels = None
depends_on = None

APP_ROLE = "neuronection_health_app"

_TENANT_CTX = "(SELECT NULLIF(current_setting('app.tenant_id', true), ''))::uuid"
_SYSTEM_CTX = "COALESCE((SELECT NULLIF(current_setting('app.system', true), ''))::boolean, false)"
TENANT_ONLY = f"tenant_id = {_TENANT_CTX} OR {_SYSTEM_CTX}"


def _enum_values(obj: object) -> list[str]:
    return [member.value for member in obj]


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.create_table(
        "medication_dose_events",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("patient_id", sa.UUID(), nullable=False),
        sa.Column("medication_id", sa.UUID(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                DoseEventStatus,
                native_enum=False,
                values_callable=_enum_values,
                length=16,
                create_constraint=False,
            ),
            nullable=False,
        ),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("skipped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("snoozed_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("actor_user_id", sa.UUID(), nullable=True),
        sa.Column("actor_integration_principal_id", sa.UUID(), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("client_uuid", sa.String(length=128), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.CheckConstraint(
            f"status IN ({_in(STATUSES)})",
            name=op.f("ck_medication_dose_events_status_vocabulary"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_medication_dose_events_tenant_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"],
            ["fhir_patients.id"],
            name=op.f("fk_medication_dose_events_patient_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["medication_id"],
            ["fhir_medications.id"],
            name=op.f("fk_medication_dose_events_medication_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_medication_dose_events_actor_user_id"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["actor_integration_principal_id"],
            ["integration_principals.id"],
            name=op.f("fk_medication_dose_events_actor_integration_principal_id"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_medication_dose_events")),
        sa.UniqueConstraint(
            "tenant_id",
            "client_uuid",
            name=op.f("uq_medication_dose_events_tenant_client_uuid"),
        ),
    )
    op.create_index(
        "ix_medication_dose_events_tenant_id",
        "medication_dose_events",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "ix_medication_dose_events_medication_id",
        "medication_dose_events",
        ["medication_id"],
        unique=False,
    )
    op.create_index(
        "ix_medication_dose_events_patient_scheduled_at",
        "medication_dose_events",
        ["patient_id", "scheduled_at"],
        unique=False,
    )
    op.create_index(
        "ix_medication_dose_events_created_at",
        "medication_dose_events",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_medication_dose_events_updated_at",
        "medication_dose_events",
        ["updated_at"],
        unique=False,
    )
    op.execute("ALTER TABLE medication_dose_events ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY rls_tenant ON medication_dose_events "
        f"USING ({TENANT_ONLY}) WITH CHECK ({TENANT_ONLY})"
    )
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": APP_ROLE}).scalar():
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON medication_dose_events TO {APP_ROLE}"
        )


def downgrade() -> None:
    op.drop_index("ix_medication_dose_events_updated_at", table_name="medication_dose_events")
    op.drop_index("ix_medication_dose_events_created_at", table_name="medication_dose_events")
    op.drop_index(
        "ix_medication_dose_events_patient_scheduled_at", table_name="medication_dose_events"
    )
    op.drop_index("ix_medication_dose_events_medication_id", table_name="medication_dose_events")
    op.drop_index("ix_medication_dose_events_tenant_id", table_name="medication_dose_events")
    op.drop_table("medication_dose_events")
