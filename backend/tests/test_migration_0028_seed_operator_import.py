"""Round-trip for 0028_seed_operator_import (plan 80 §9.1).

The column lands ``NOT NULL DEFAULT false`` (existing rows unaffected) with
the scope/kind CHECK, and the downgrade removes both. Runs the real chain
against a scratch database, like the other migration tests.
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
PREVIOUS = "0027_coding_system"
NEW = "0028_seed_operator_import"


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
    name = f"neuronection_health_oi_{uuid.uuid4().hex[:8]}"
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


def test_0028_adds_operator_import_default_false_and_downgrades(scratch_db, scratch_url):
    _alembic("upgrade", PREVIOUS, scratch_url)

    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO seed_sources (kind, uri, priority, scope) "
                "VALUES ('git', 'https://example.com/existing.git', 100, 'system')"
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
                "WHERE table_name = 'seed_sources' AND column_name = 'operator_import'"
            )
            data_type, is_nullable, column_default = cur.fetchone()
            assert data_type == "boolean"
            assert is_nullable == "NO"
            assert "false" in (column_default or "")
            cur.execute("SELECT operator_import FROM seed_sources")
            assert cur.fetchone()[0] is False
            cur.execute(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'seed_sources'::regclass "
                "AND conname = 'ck_seed_sources_operator_import_scope_kind'"
            )
            assert cur.fetchone() is not None

            # The CHECK refuses a tenant/default combination at the boundary.
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(
                    "INSERT INTO seed_sources "
                    "(kind, uri, priority, scope, operator_import) "
                    "VALUES ('registry', 'https://example.com/refused.zip', 100, "
                    "'system', true)"
                )
        conn.rollback()
    finally:
        conn.close()

    _alembic("downgrade", PREVIOUS, scratch_url)

    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'seed_sources' AND column_name = 'operator_import'"
            )
            assert cur.fetchone() is None
        with conn.cursor() as cur:
            cur.execute("SELECT kind, uri FROM seed_sources")
            assert cur.fetchone() == ("git", "https://example.com/existing.git")
    finally:
        conn.close()
