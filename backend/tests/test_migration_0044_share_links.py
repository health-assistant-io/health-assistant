"""Migration 0044 — share links, round-trippable.

Upgrade creates the tenant-scoped table with a globally unique token hash and
the RLS policy; downgrade removes it.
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
BEFORE = "0043_visit_summary_cache"
TABLE = "share_links"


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
    name = f"neuronection_health_share_{uuid.uuid4().hex[:8]}"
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


def test_migration_creates_table_rls_and_round_trips(scratch_db):
    url = _db_url(scratch_db)
    _alembic("upgrade", BEFORE, url)
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert not _table_exists(cur, TABLE)

        _alembic("upgrade", "head", url)
        with conn.cursor() as cur:
            assert _table_exists(cur, TABLE)
            cur.execute(
                "SELECT relrowsecurity FROM pg_class WHERE relname = %s", (TABLE,)
            )
            assert cur.fetchone()[0] is True
            cur.execute(
                "SELECT polname FROM pg_policy WHERE polrelid = %s::regclass",
                (TABLE,),
            )
            assert cur.fetchone()[0] == "rls_tenant"
            cur.execute(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = %s::regclass AND contype = 'u'",
                (TABLE,),
            )
            assert any("token_hash" in row[0] for row in cur.fetchall())
            cur.execute(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_name = %s AND column_name = 'snapshot_html'",
                (TABLE,),
            )
            assert cur.fetchone()[0] == "YES"
        conn.commit()

        _alembic("downgrade", BEFORE, url)
        with conn.cursor() as cur:
            assert not _table_exists(cur, TABLE)
    finally:
        conn.close()
