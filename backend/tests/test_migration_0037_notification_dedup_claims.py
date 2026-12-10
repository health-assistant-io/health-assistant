"""Migration 0037 — notification dedupe claims are created and reversible.

The durable dedupe marker must exist with its (tenant, key) uniqueness and RLS
policy, and the downgrade must remove all of it.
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
BEFORE = "0036_medication_dose_events"
HEAD = "0037_notification_dedup_claims"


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
    name = f"neuronection_health_dedup_{uuid.uuid4().hex[:8]}"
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


def test_migration_creates_and_downgrades_the_claim_table(scratch_db):
    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.notification_dedup_claims')")
            assert cur.fetchone()[0] is not None
            cur.execute(
                "SELECT count(*) FROM pg_constraint WHERE conname = "
                "'uq_notification_dedup_claims_tenant_key'"
            )
            assert cur.fetchone()[0] == 1
            cur.execute(
                "SELECT count(*) FROM pg_indexes WHERE tablename = "
                "'notification_dedup_claims' AND indexname = "
                "'ix_notification_dedup_claims_expires_at'"
            )
            assert cur.fetchone()[0] == 1
            # TimestampMixin declares both columns indexed; the model-metadata
            # drift gate requires the migration to create them too.
            cur.execute(
                "SELECT count(*) FROM pg_indexes WHERE tablename = "
                "'notification_dedup_claims' AND indexname IN ("
                "'ix_notification_dedup_claims_created_at', "
                "'ix_notification_dedup_claims_updated_at')"
            )
            assert cur.fetchone()[0] == 2
            cur.execute(
                "SELECT relrowsecurity FROM pg_class "
                "WHERE oid = 'notification_dedup_claims'::regclass"
            )
            assert cur.fetchone()[0] is True
    finally:
        conn.close()

    _alembic("downgrade", BEFORE, _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.notification_dedup_claims')")
            assert cur.fetchone()[0] is None
    finally:
        conn.close()
