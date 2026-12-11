"""Migration 0040 — device timezone column and the DIGEST notification type.

``mobile_push_targets.timezone`` must be nullable and must disappear on the
downgrade. ``notificationtype`` gains ``DIGEST``; Postgres cannot drop an
enum label, so downgrade leaves it in place (documented) while removing the
column, and a re-upgrade is clean (``IF NOT EXISTS``).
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
BEFORE = "0039_notification_default_rule"
TABLE = "mobile_push_targets"
COLUMN = "timezone"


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
    name = f"neuronection_health_w2exit_{uuid.uuid4().hex[:8]}"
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


def _column(cur) -> tuple | None:
    cur.execute(
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = %s AND column_name = %s",
        (TABLE, COLUMN),
    )
    return cur.fetchone()


def _enum_labels(cur, type_name: str) -> set[str]:
    cur.execute(
        "SELECT e.enumlabel FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid "
        "WHERE t.typname = %s",
        (type_name,),
    )
    return {row[0] for row in cur.fetchall()}


def test_migration_adds_timezone_and_digest_and_is_round_trippable(scratch_db):
    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            shape = _column(cur)
            assert shape is not None
            assert shape[0] == "YES"
            assert "DIGEST" in _enum_labels(cur, "notificationtype")
    finally:
        conn.close()

    _alembic("downgrade", BEFORE, _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert _column(cur) is None
            # Postgres cannot drop an enum label; the documented downgrade
            # leaves DIGEST in place (harmless for older code).
            assert "DIGEST" in _enum_labels(cur, "notificationtype")
    finally:
        conn.close()

    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert _column(cur) is not None
    finally:
        conn.close()
