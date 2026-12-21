"""Round-trip for 0052_seed_source_retired.

Adds the NOT NULL ``retired`` boolean (default false), backfills rows that
have a successful ``seed.source.retire`` audit event, and drops the column on
downgrade. Runs the real chain against a scratch database.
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
PREVIOUS = "0051_seed_provenance_user_rows"
NEW = "0052_seed_source_retired"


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
    name = f"neuronection_health_ret_{uuid.uuid4().hex[:8]}"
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


def test_0052_adds_retired_default_false_backfills_audit_and_downgrades(scratch_db, scratch_url):
    _alembic("upgrade", PREVIOUS, scratch_url)

    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO seed_sources (id, kind, uri, priority, scope, enabled) "
                "VALUES (%s, 'git', 'https://example.com/retired.git', 100, 'system', false)",
                (uuid.uuid4(),),
            )
            retired_id = cur.execute(
                "SELECT id FROM seed_sources WHERE uri = "
                "'https://example.com/retired.git'"
            )
            retired_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO seed_sources (id, kind, uri, priority, scope, enabled) "
                "VALUES (%s, 'git', 'https://example.com/active.git', 100, 'system', true)",
                (uuid.uuid4(),),
            )
            cur.execute(
                "INSERT INTO audit_events (action, resource_type, resource_id, outcome, "
                "chain_key, seq, prev_hash, entry_hash) "
                "VALUES ('seed.source.retire', 'seed_source', %s, 'ok', 'test', 1, 'p', 'e')",
                (retired_id,),
            )
        conn.commit()
    finally:
        conn.close()

    _alembic("upgrade", NEW, scratch_url)

    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT data_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_name = 'seed_sources' AND column_name = 'retired'"
            )
            data_type, is_nullable, column_default = cur.fetchone()
            assert data_type == "boolean"
            assert is_nullable == "NO"
            assert "false" in (column_default or "")
            cur.execute(
                "SELECT uri, retired FROM seed_sources ORDER BY uri"
            )
            rows = dict(cur.fetchall())
        assert rows["https://example.com/retired.git"] is True
        assert rows["https://example.com/active.git"] is False
    finally:
        conn.close()

    _alembic("downgrade", PREVIOUS, scratch_url)
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'seed_sources' AND column_name = 'retired'"
            )
            assert cur.fetchone() is None
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM seed_sources")
            assert cur.fetchone()[0] == 2
    finally:
        conn.close()
