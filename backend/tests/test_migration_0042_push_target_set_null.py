"""Migration 0042 — push targets survive their integration (SET NULL).

The delete must clear ``mobile_push_targets.integration_id`` instead of
cascading the device row away: the revocation notice is delivered after the
delete, and the lost device must still be reachable. Downgrade restores the
previous ``ON DELETE CASCADE``.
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
BEFORE = "0041_document_search_trgm"
TABLE = "mobile_push_targets"
FK = "fk_mobile_push_targets_integration_id_user_integrations"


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
    name = f"neuronection_health_pushnull_{uuid.uuid4().hex[:8]}"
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


def _confdeltype(cur) -> str | None:
    cur.execute("SELECT confdeltype FROM pg_constraint WHERE conname = %s", (FK,))
    row = cur.fetchone()
    return row[0] if row else None


def _seed(cur) -> tuple[uuid.UUID, str]:
    tenant_id, user_id, patient_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    integration_id, target_id = uuid.uuid4(), uuid.uuid4()
    device_id = f"device-{target_id.hex[:8]}"
    cur.execute(
        "INSERT INTO tenants (id, name, slug) VALUES (%s, %s, %s)",
        (tenant_id, "Push null", f"pn-{tenant_id.hex[:8]}"),
    )
    cur.execute(
        "INSERT INTO users (id, email, tenant_id, role) VALUES (%s, %s, %s, %s)",
        (user_id, f"pn-{user_id.hex[:6]}@test.local", tenant_id, "USER"),
    )
    cur.execute(
        "INSERT INTO fhir_patients (id, tenant_id, user_id, name, gender) "
        "VALUES (%s, %s, %s, %s, %s)",
        (patient_id, tenant_id, user_id, "{}", "UNKNOWN"),
    )
    cur.execute(
        "INSERT INTO user_integrations "
        "(id, tenant_id, user_id, patient_id, provider, status, is_debug_enabled, user_config) "
        "VALUES (%s, %s, %s, %s, %s, %s, false, '{}')",
        (integration_id, tenant_id, user_id, patient_id, "health_assistant_bridge", "ACTIVE"),
    )
    cur.execute(
        "INSERT INTO mobile_push_targets "
        "(id, tenant_id, user_id, device_id, platform, endpoint_url, is_active, integration_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, true, %s)",
        (
            target_id,
            tenant_id,
            user_id,
            device_id,
            "unifiedpush",
            "https://ntfy.example.test/x",
            integration_id,
        ),
    )
    return integration_id, device_id


def _target_rows(cur, device_id: str) -> list[tuple]:
    cur.execute(
        "SELECT integration_id FROM mobile_push_targets WHERE device_id = %s", (device_id,)
    )
    return cur.fetchall()


def test_migration_is_set_null_and_round_trippable(scratch_db):
    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert _confdeltype(cur) == "n"  # ON DELETE SET NULL

            integration_id, device_id = _seed(cur)
            cur.execute("DELETE FROM user_integrations WHERE id = %s", (integration_id,))
            conn.commit()
            # The device row survives with its binding cleared.
            assert _target_rows(cur, device_id) == [(None,)]
    finally:
        conn.close()

    _alembic("downgrade", BEFORE, _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert _confdeltype(cur) == "c"  # back to ON DELETE CASCADE
            integration_id, device_id = _seed(cur)
            cur.execute("DELETE FROM user_integrations WHERE id = %s", (integration_id,))
            conn.commit()
            assert _target_rows(cur, device_id) == []
    finally:
        conn.close()
