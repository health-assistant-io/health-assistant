"""Round-trip for 0053_integration_paused_status."""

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
PREVIOUS = "0052_integration_catalog_model"
NEW = "0053_integration_paused_status"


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
        f"postgresql+psycopg2://{user}:{password}@"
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


@pytest.fixture(scope="module")
def scratch_db():
    name = f"neuronection_health_m53_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(**_admin_dsn())
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")
            if not cur.fetchone()[0]:
                pytest.skip("the database role cannot CREATE DATABASE")
            cur.execute(f'CREATE DATABASE "{name}"')
        try:
            yield name
        finally:
            with admin.cursor() as cur:
                cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        admin.close()


@pytest.fixture(scope="module")
def scratch_url(scratch_db):
    return _db_url(scratch_db)


def _connect(name: str):
    return psycopg2.connect(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        dbname=name,
    )


def _labels(conn) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT e.enumlabel FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid "
            "WHERE t.typname = 'integrationstatus'"
        )
        return {row[0] for row in cur.fetchall()}


def test_0053_adds_paused_and_downgrade_maps_rows(scratch_db, scratch_url):
    _alembic("upgrade", PREVIOUS, scratch_url)
    conn = _connect(scratch_db)
    try:
        assert "PAUSED" not in _labels(conn)
    finally:
        conn.close()

    _alembic("upgrade", NEW, scratch_url)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()
    conn = _connect(scratch_db)
    try:
        assert "PAUSED" in _labels(conn)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tenants (id, name, slug) VALUES (%s, 'Mig', %s)",
                (str(tenant_id), f"mig53-{tenant_id.hex[:8]}"),
            )
            cur.execute(
                "INSERT INTO users (id, email, tenant_id, role, is_active) "
                "VALUES (%s, %s, %s, 'USER', true)",
                (str(user_id), f"mig53-{user_id.hex[:6]}@test.local", str(tenant_id)),
            )
            cur.execute(
                "INSERT INTO fhir_patients (id, tenant_id, name, gender) "
                "VALUES (%s, %s, %s::jsonb, 'UNKNOWN')",
                (str(patient_id), str(tenant_id), '{"family": "Mig", "given": ["P"]}'),
            )
            cur.execute(
                "INSERT INTO user_integrations "
                "(id, tenant_id, user_id, patient_id, provider, status, is_debug_enabled) "
                "VALUES (%s, %s, %s, %s, 'withings', 'PAUSED'::integrationstatus, false)",
                (str(integration_id), str(tenant_id), str(user_id), str(patient_id)),
            )
        conn.commit()
    finally:
        conn.close()

    _alembic("downgrade", PREVIOUS, scratch_url)
    conn = _connect(scratch_db)
    try:
        assert "PAUSED" not in _labels(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status::text FROM user_integrations WHERE id = %s",
                (str(integration_id),),
            )
            assert cur.fetchone()[0] == "EXPIRED"
    finally:
        conn.close()
