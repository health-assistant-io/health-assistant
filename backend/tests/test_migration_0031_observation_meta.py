"""Round-trip for 0031_observation_meta (BUG-008 unit marker).

Runs the real chain against a scratch database:

1. upgrade an empty database straight to head — ``fhir_observations.meta_data``
   exists as a nullable JSONB column;
2. downgrade to ``0030`` — the column is gone;
3. upgrade back to head — it returns (additive, no data rewrite).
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
BEFORE = "0030_reminder_timezone"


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


def _meta_data_column(cur) -> dict | None:
    cur.execute(
        "SELECT data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'fhir_observations' AND column_name = 'meta_data'"
    )
    row = cur.fetchone()
    return {"data_type": row[0], "is_nullable": row[1]} if row else None


@pytest.fixture(scope="module")
def scratch_db():
    name = f"neuronection_health_obsmeta_{uuid.uuid4().hex[:8]}"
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


def test_meta_data_is_added_and_downgrade_drops_it(scratch_db):
    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            column = _meta_data_column(cur)
            assert column == {"data_type": "jsonb", "is_nullable": "YES"}
    finally:
        conn.close()

    _alembic("downgrade", BEFORE, _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert _meta_data_column(cur) is None
    finally:
        conn.close()

    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert _meta_data_column(cur) is not None
    finally:
        conn.close()
