"""visit summary cache + per-patient dirty watermark (W3.0.13 / W3.4)

Creates two tables:

* ``patient_summary_state`` — one row per patient carrying
  ``summary_dirty_at``. ``AFTER INSERT OR UPDATE OR DELETE`` triggers on every
  summary source table bump the watermark in the same transaction as the
  write, so a cached artifact can never outlive the record it projects.
* ``visit_summary_cache`` — the rendered HTML/PDF artifact, keyed by
  ``(tenant_id, patient_id, since, format, narrative_version)`` and retained
  for 24 hours by the service that reads it.

Both tables are tenant-scoped (``NOT NULL tenant_id``), so this revision owns
their ``TENANT_ONLY`` RLS policy and the runtime role's grants (0016 excludes
post-0016 tables from its flavor map).

The trigger function is deliberately not model-owned: autogenerate cannot see
triggers, and the drift gate covers the two tables' shape only.

Downgrade drops the triggers, the function and both tables.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.models.visit_summary import SummaryFormat

revision = "0043_visit_summary_cache"
down_revision = "0042_push_target_set_null"
branch_labels = None
depends_on = None

APP_ROLE = "neuronection_health_app"

_TENANT_CTX = "(SELECT NULLIF(current_setting('app.tenant_id', true), ''))::uuid"
_SYSTEM_CTX = "COALESCE((SELECT NULLIF(current_setting('app.system', true), ''))::boolean, false)"
TENANT_ONLY = f"tenant_id = {_TENANT_CTX} OR {_SYSTEM_CTX}"

#: Tables whose writes change what the visit summary projects. The reference
#: tables are covered too: a changed range or doctor name must not serve stale.
SOURCE_TABLES = (
    "fhir_observations",
    "examinations",
    "documents",
    "fhir_medications",
    "fhir_allergy_intolerances",
    "patient_immunizations",
    "clinical_events",
    "clinical_event_occurrences",
    "medication_dose_events",
)

REFERENCE_TABLES = (
    "biomarker_definitions",
    "biomarker_allowed_states",
    "doctors",
    "examination_doctors",
)

TRIGGER_TABLES = SOURCE_TABLES + REFERENCE_TABLES

_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION mark_patient_summary_dirty() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_patient_id uuid;
    v_tenant_id uuid;
BEGIN
    -- A reference-row edit changes every patient that projects it.
    IF TG_TABLE_NAME = 'biomarker_definitions' THEN
        IF TG_OP = 'DELETE' THEN
            UPDATE patient_summary_state SET summary_dirty_at = now()
            WHERE patient_id IN (
                SELECT DISTINCT patient_id FROM fhir_observations
                WHERE biomarker_id = OLD.id
            );
        ELSE
            UPDATE patient_summary_state SET summary_dirty_at = now()
            WHERE patient_id IN (
                SELECT DISTINCT patient_id FROM fhir_observations
                WHERE biomarker_id = NEW.id
            );
        END IF;
        RETURN NULL;
    ELSIF TG_TABLE_NAME = 'biomarker_allowed_states' THEN
        IF TG_OP = 'DELETE' THEN
            UPDATE patient_summary_state SET summary_dirty_at = now()
            WHERE patient_id IN (
                SELECT DISTINCT patient_id FROM fhir_observations
                WHERE biomarker_id = OLD.biomarker_id
            );
        ELSE
            UPDATE patient_summary_state SET summary_dirty_at = now()
            WHERE patient_id IN (
                SELECT DISTINCT patient_id FROM fhir_observations
                WHERE biomarker_id = NEW.biomarker_id
            );
        END IF;
        RETURN NULL;
    ELSIF TG_TABLE_NAME = 'doctors' THEN
        IF TG_OP = 'DELETE' THEN
            UPDATE patient_summary_state SET summary_dirty_at = now()
            WHERE patient_id IN (
                SELECT DISTINCT e.patient_id
                FROM examinations e
                JOIN examination_doctors ed ON ed.examination_id = e.id
                WHERE ed.doctor_id = OLD.id
            );
        ELSE
            UPDATE patient_summary_state SET summary_dirty_at = now()
            WHERE patient_id IN (
                SELECT DISTINCT e.patient_id
                FROM examinations e
                JOIN examination_doctors ed ON ed.examination_id = e.id
                WHERE ed.doctor_id = NEW.id
            );
        END IF;
        RETURN NULL;
    ELSIF TG_TABLE_NAME = 'examination_doctors' THEN
        IF TG_OP = 'DELETE' THEN
            UPDATE patient_summary_state SET summary_dirty_at = now()
            WHERE patient_id IN (
                SELECT patient_id FROM examinations WHERE id = OLD.examination_id
            );
        ELSE
            UPDATE patient_summary_state SET summary_dirty_at = now()
            WHERE patient_id IN (
                SELECT patient_id FROM examinations WHERE id = NEW.examination_id
            );
        END IF;
        RETURN NULL;
    END IF;

    IF TG_TABLE_NAME = 'clinical_event_occurrences' THEN
        IF TG_OP = 'DELETE' THEN
            SELECT patient_id, tenant_id INTO v_patient_id, v_tenant_id
            FROM clinical_events WHERE id = OLD.event_id;
        ELSE
            SELECT patient_id, tenant_id INTO v_patient_id, v_tenant_id
            FROM clinical_events WHERE id = NEW.event_id;
        END IF;
    ELSIF TG_OP = 'DELETE' THEN
        v_patient_id := OLD.patient_id;
        v_tenant_id := OLD.tenant_id;
    ELSE
        v_patient_id := NEW.patient_id;
        v_tenant_id := NEW.tenant_id;
    END IF;

    -- A cascade that removes the patient must not fail on the state row's FK:
    -- the parent is gone in this same command, so there is nothing to mark.
    IF TG_OP = 'DELETE' AND v_patient_id IS NOT NULL THEN
        IF NOT EXISTS (SELECT 1 FROM fhir_patients WHERE id = v_patient_id) THEN
            RETURN NULL;
        END IF;
    END IF;

    IF v_patient_id IS NOT NULL THEN
        INSERT INTO patient_summary_state (tenant_id, patient_id, summary_dirty_at)
        VALUES (v_tenant_id, v_patient_id, now())
        ON CONFLICT (patient_id)
        DO UPDATE SET summary_dirty_at = now();
    END IF;
    RETURN NULL;
END;
$$;
"""


def _drop_triggers() -> None:
    for table in TRIGGER_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_summary_dirty ON {table}")


def upgrade() -> None:
    op.create_table(
        "patient_summary_state",
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("patient_id", sa.UUID(), nullable=False),
        sa.Column(
            "summary_dirty_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_patient_summary_state_tenant_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"],
            ["fhir_patients.id"],
            name=op.f("fk_patient_summary_state_patient_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("patient_id", name=op.f("pk_patient_summary_state")),
    )
    op.create_index(
        "ix_patient_summary_state_tenant_id",
        "patient_summary_state",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "ix_patient_summary_state_created_at",
        "patient_summary_state",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_patient_summary_state_updated_at",
        "patient_summary_state",
        ["updated_at"],
        unique=False,
    )

    op.create_table(
        "visit_summary_cache",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("patient_id", sa.UUID(), nullable=False),
        sa.Column("since", sa.Date(), nullable=False),
        sa.Column(
            "format",
            sa.Enum(
                SummaryFormat,
                native_enum=False,
                values_callable=lambda obj: [member.value for member in obj],
                length=8,
                create_constraint=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "narrative_version",
            sa.String(length=32),
            server_default=sa.text("'deterministic-v1'"),
            nullable=False,
        ),
        sa.Column("rendered_text", sa.Text(), nullable=True),
        sa.Column("rendered_bytes", sa.LargeBinary(), nullable=True),
        sa.Column(
            "cached_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.CheckConstraint(
            "format IN ('html', 'pdf')",
            name=op.f("ck_visit_summary_cache_format_vocabulary"),
        ),
        sa.CheckConstraint(
            "(format = 'html' AND rendered_text IS NOT NULL AND rendered_bytes IS NULL) "
            "OR (format = 'pdf' AND rendered_bytes IS NOT NULL AND rendered_text IS NULL)",
            name=op.f("ck_visit_summary_cache_render_payload_matches_format"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_visit_summary_cache_tenant_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"],
            ["fhir_patients.id"],
            name=op.f("fk_visit_summary_cache_patient_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visit_summary_cache")),
        sa.UniqueConstraint(
            "tenant_id",
            "patient_id",
            "since",
            "format",
            "narrative_version",
            name="uq_visit_summary_cache_key",
        ),
    )
    op.create_index(
        "ix_visit_summary_cache_tenant_id",
        "visit_summary_cache",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "ix_visit_summary_cache_patient_id",
        "visit_summary_cache",
        ["patient_id"],
        unique=False,
    )
    op.create_index(
        "ix_visit_summary_cache_created_at",
        "visit_summary_cache",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_visit_summary_cache_updated_at",
        "visit_summary_cache",
        ["updated_at"],
        unique=False,
    )

    for table in ("patient_summary_state", "visit_summary_cache"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY rls_tenant ON {table} USING ({TENANT_ONLY}) WITH CHECK ({TENANT_ONLY})"
        )

    op.execute(_TRIGGER_FUNCTION)
    for table in TRIGGER_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_summary_dirty "
            f"AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION mark_patient_summary_dirty()"
        )

    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": APP_ROLE}).scalar():
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON patient_summary_state TO {APP_ROLE}")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON visit_summary_cache TO {APP_ROLE}")


def downgrade() -> None:
    _drop_triggers()
    op.execute("DROP FUNCTION IF EXISTS mark_patient_summary_dirty()")
    op.drop_index("ix_visit_summary_cache_updated_at", table_name="visit_summary_cache")
    op.drop_index("ix_visit_summary_cache_created_at", table_name="visit_summary_cache")
    op.drop_index("ix_visit_summary_cache_patient_id", table_name="visit_summary_cache")
    op.drop_index("ix_visit_summary_cache_tenant_id", table_name="visit_summary_cache")
    op.drop_table("visit_summary_cache")
    op.drop_index("ix_patient_summary_state_updated_at", table_name="patient_summary_state")
    op.drop_index("ix_patient_summary_state_created_at", table_name="patient_summary_state")
    op.drop_index("ix_patient_summary_state_tenant_id", table_name="patient_summary_state")
    op.drop_table("patient_summary_state")
