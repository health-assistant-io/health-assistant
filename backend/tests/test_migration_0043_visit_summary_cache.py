"""Migration 0043 — visit summary cache + dirty watermark, round-trippable.

Upgrade creates both tenant-scoped tables, their RLS policies and the
``AFTER INSERT OR UPDATE OR DELETE`` triggers on every summary source; a
write bumps ``patient_summary_state.summary_dirty_at`` in the same
transaction. Downgrade drops the triggers, the function and both tables.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import quote

import psycopg2
import pytest

from app.core.config import settings

BACKEND = Path(__file__).resolve().parents[1]
BEFORE = "0042_push_target_set_null"
TABLES = ("patient_summary_state", "visit_summary_cache")
TRIGGER_TABLES = (
    "fhir_observations",
    "examinations",
    "documents",
    "fhir_medications",
    "fhir_allergy_intolerances",
    "patient_immunizations",
    "clinical_events",
    "clinical_event_occurrences",
    "medication_dose_events",
    "biomarker_definitions",
    "biomarker_allowed_states",
    "doctors",
    "examination_doctors",
)


def _admin_dsn() -> dict:
    return {
        "host": settings.POSTGRES_HOST,
        "port": settings.POSTGRES_PORT,
        "user": settings.POSTGRES_USER,
        "password": settings.POSTGRES_PASSWORD,
        "dbname": "postgres",
    }


def _db_url(name: str) -> str:
    user = quote(settings.POSTGRES_USER, safe="")
    password = quote(settings.POSTGRES_PASSWORD or "", safe="")
    return (
        f"postgresql+asyncpg://{user}:{password}@"
        f"{settings.POSTGRES_HOST}:{settings.POSTGRES_PORT}/{name}"
    )


def _alembic(action: str, revision: str, url: str) -> None:
    env = {
        **os.environ,
        "HA_DATABASE_URL": url,
        "HA_APP_ENV": "test",
        "PYTHONPATH": str(BACKEND),
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", action, revision],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"alembic {action} {revision} failed:\n{result.stderr}"


def _connect(name: str):
    return psycopg2.connect(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        dbname=name,
    )


@pytest.fixture(scope="module")
def scratch_db():
    name = f"neuronection_health_summary_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(**_admin_dsn())
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")
            if not cur.fetchone()[0]:
                pytest.skip("the database role cannot CREATE DATABASE")
            cur.execute(f'CREATE DATABASE "{name}"')
        yield name
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _table_exists(cur, table: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{table}",))
    return cur.fetchone()[0]


def _trigger_names(cur) -> dict[str, list[str]]:
    cur.execute(
        "SELECT c.relname, t.tgname FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid "
        "WHERE NOT t.tgisinternal AND t.tgname LIKE 'trg_%_summary_dirty'"
    )
    out: dict[str, list[str]] = {}
    for table, trigger in cur.fetchall():
        out.setdefault(table, []).append(trigger)
    return out


def _seed_patient(cur) -> uuid.UUID:
    tenant_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    cur.execute(
        "INSERT INTO tenants (id, name, slug) VALUES (%s, %s, %s)",
        (tenant_id, "Summary migration", f"sm-{tenant_id.hex[:8]}"),
    )
    cur.execute(
        "INSERT INTO fhir_patients (id, tenant_id, name, gender) VALUES (%s, %s, %s, %s)",
        (patient_id, tenant_id, "{}", "UNKNOWN"),
    )
    return patient_id


def test_migration_creates_rls_and_triggers_and_round_trips(scratch_db):
    url = _db_url(scratch_db)
    _alembic("upgrade", BEFORE, url)
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert not _table_exists(cur, "patient_summary_state")
            assert not _table_exists(cur, "visit_summary_cache")

        _alembic("upgrade", "head", url)
        with conn.cursor() as cur:
            assert all(_table_exists(cur, table) for table in TABLES)

            cur.execute(
                "SELECT relname FROM pg_class WHERE relname = ANY(%s) AND relrowsecurity",
                (list(TABLES),),
            )
            assert {row[0] for row in cur.fetchall()} == set(TABLES)
            cur.execute(
                "SELECT tablename FROM pg_policies WHERE tablename = ANY(%s) "
                "AND policyname = 'rls_tenant'",
                (list(TABLES),),
            )
            assert {row[0] for row in cur.fetchall()} == set(TABLES)

            patient_id = _seed_patient(cur)
            cur.execute(
                "INSERT INTO fhir_observations "
                "(tenant_id, patient_id, status, code, subject, effective_datetime) "
                "SELECT tenant_id, id, 'final', jsonb_build_object('text', 'Probe'), "
                "jsonb_build_object('reference', 'Patient/' || id), now() "
                "FROM fhir_patients WHERE id = %s",
                (patient_id,),
            )
            cur.execute(
                "SELECT summary_dirty_at FROM patient_summary_state WHERE patient_id = %s",
                (patient_id,),
            )
            assert cur.fetchone()[0] is not None

            triggers = _trigger_names(cur)
            assert set(triggers) == set(TRIGGER_TABLES)
            for table, names in triggers.items():
                assert names == [f"trg_{table}_summary_dirty"]
        conn.commit()

        _alembic("downgrade", BEFORE, url)
        with conn.cursor() as cur:
            assert not _table_exists(cur, "patient_summary_state")
            assert not _table_exists(cur, "visit_summary_cache")
            assert _trigger_names(cur) == {}
            cur.execute("SELECT to_regprocedure('mark_patient_summary_dirty()')")
            assert cur.fetchone()[0] is None
    finally:
        conn.close()
