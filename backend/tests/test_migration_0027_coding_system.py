"""Round-trip for 0027_coding_system (plan 80 §5.15 / P2.7).

The three enum columns widen to ``String(50)`` without changing their stored
values, and the downgrade restores the ``codingsystem`` enum.  Runs the real
chain against a scratch database, like the other migration tests.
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
PREVIOUS = "0026_default_seed_source_kind"
COLUMNS = (
    ("anatomy_structures", "standard_system"),
    ("biomarker_definitions", "coding_system"),
    ("clinical_events", "coding_system"),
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
    name = f"neuronection_health_cs_{uuid.uuid4().hex[:8]}"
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


def test_0027_widens_columns_preserves_values_and_downgrades(scratch_db, scratch_url):
    _alembic("upgrade", PREVIOUS, scratch_url)

    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO anatomy_structures "
                "(name, slug, scope, standard_system) "
                "VALUES ('Probe', 'probe', 'system', 'SNOMED')"
            )
        conn.commit()
    finally:
        conn.close()

    _alembic("upgrade", "0027_coding_system", scratch_url)

    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            for table, column in COLUMNS:
                cur.execute(
                    "SELECT data_type, character_maximum_length "
                    "FROM information_schema.columns "
                    "WHERE table_name = %s AND column_name = %s",
                    (table, column),
                )
                data_type, length = cur.fetchone()
                assert data_type == "character varying", (table, column, data_type)
                assert length == 50, (table, column, length)
            cur.execute("SELECT to_regtype('codingsystem') IS NULL")
            assert cur.fetchone()[0] is True
            cur.execute("SELECT standard_system FROM anatomy_structures WHERE slug = 'probe'")
            assert cur.fetchone()[0] == "SNOMED"
    finally:
        conn.close()

    _alembic("downgrade", PREVIOUS, scratch_url)

    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            for table, column in COLUMNS:
                cur.execute(
                    "SELECT data_type FROM information_schema.columns "
                    "WHERE table_name = %s AND column_name = %s",
                    (table, column),
                )
                assert cur.fetchone()[0] == "USER-DEFINED", (table, column)
            cur.execute("SELECT to_regtype('codingsystem') IS NOT NULL")
            assert cur.fetchone()[0] is True
            cur.execute("SELECT standard_system FROM anatomy_structures WHERE slug = 'probe'")
            assert cur.fetchone()[0] == "SNOMED"
    finally:
        conn.close()
