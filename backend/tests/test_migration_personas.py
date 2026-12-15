"""Migration round-trip, partial uniques, seeds and persona erasure (plan 87c).

Runs the real chain against a scratch database, like
``test_migration_0016_rls``: upgrade to head, assert the eleven persona
tables carry RLS + named policies, exercise the partial uniques and the
idempotent seed, then downgrade/upgrade the two new revisions.

The RLS *behavior* matrix (tenant/user/system reads, child-insert denial) is
in ``test_rls_row_level_security.py`` — this file owns the DDL, uniqueness,
seed and cascade shapes.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg2
import pytest
from sqlalchemy import create_engine, inspect, text

from app.ai.personas.builtins import (
    BUILTIN_PERSONAS,
    PROPOSE_TOOL_KEYS,
    seed_builtins,
)
from app.core.config import settings

BACKEND = Path(__file__).resolve().parents[1]
BEFORE = "0041_document_search_trgm"

PERSONA_TABLES = (
    "ai_personas",
    "ai_persona_drafts",
    "ai_persona_versions",
    "ai_persona_locales",
    "ai_persona_tool_rules",
    "ai_persona_skill_defaults",
    "ai_persona_defaults",
    "ai_persona_media_assets",
    "ai_skill_packs",
    "ai_skill_pack_versions",
    "ai_skill_pack_locales",
    "ai_tool_policy_sets",
    "ai_tool_policies",
)


def _admin_dsn() -> dict:
    return {
        "host": settings.POSTGRES_HOST,
        "port": settings.POSTGRES_PORT,
        "user": settings.POSTGRES_USER,
        "password": settings.POSTGRES_PASSWORD,
        "dbname": "postgres",
    }


def _db_url(name: str, driver: str = "psycopg2") -> str:
    from tests._db_roles import db_url

    return db_url(name, driver=driver)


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
    name = f"neuronection_health_personas_{uuid.uuid4().hex[:8]}"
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


def _connect(name: str):
    return psycopg2.connect(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        dbname=name,
    )


def _upgrade_head(name: str) -> None:
    _alembic("upgrade", "head", _db_url(name))


def _scalar(name: str, sql: str, params: tuple | None = None):
    conn = _connect(name)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()[0]
    finally:
        conn.close()


def _table_rls(name: str, table: str) -> tuple[bool, int]:
    conn = _connect(name)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT c.relrowsecurity, count(p.polname) "
                "FROM pg_class c LEFT JOIN pg_policy p ON p.polrelid = c.oid "
                "WHERE c.relname = %s AND c.relnamespace = 'public'::regnamespace "
                "GROUP BY c.relrowsecurity",
                (table,),
            )
            row = cur.fetchone()
            return (bool(row[0]), int(row[1])) if row else (False, 0)
    finally:
        conn.close()


def _seed_tenant_user(name: str) -> tuple[str, str]:
    tenant_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    conn = _connect(name)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tenants (id, name, slug) VALUES (%s, %s, %s)",
                (tenant_id, f"persona-{tenant_id}", f"persona-{tenant_id}"),
            )
            cur.execute(
                "INSERT INTO users (id, email, tenant_id, role, is_active) "
                "VALUES (%s, %s, %s, 'USER', true)",
                (user_id, f"persona-{uuid.uuid4()}@test.local", tenant_id),
            )
        conn.commit()
    finally:
        conn.close()
    return tenant_id, user_id


def _insert_persona(
    conn,
    *,
    scope: str,
    key: str,
    tenant_id: str | None = None,
    user_id: str | None = None,
    name: str | None = None,
    created_by: str | None = None,
) -> str:
    persona_id = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO ai_personas (id, key, scope, tenant_id, user_id, name, "
            "name_normalized, description, copyable, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, '', true, %s)",
            (
                persona_id,
                key,
                scope,
                tenant_id,
                user_id,
                name or key,
                (name or key).casefold(),
                created_by,
            ),
        )
    conn.commit()
    return persona_id


def _expect_unique_violation(conn, sql: str, params: tuple) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()
    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        return
    except Exception:
        conn.rollback()
        raise
    raise AssertionError("expected a unique violation, insert succeeded")


def test_personas_round_trip_and_rls(scratch_db):
    _alembic("upgrade", BEFORE, _db_url(scratch_db))
    _alembic("upgrade", "head", _db_url(scratch_db))

    for table in PERSONA_TABLES:
        has_rls, policy_count = _table_rls(scratch_db, table)
        assert has_rls, f"{table} does not have RLS enabled"
        assert policy_count >= 4, f"{table} has {policy_count} policies, expected 4"

    # Additive columns exist.
    for table, column in (
        ("chat_sessions", "persona_id"),
        ("chat_sessions", "persona_locale"),
        ("chat_messages", "metadata_json"),
        ("ai_call_logs", "persona_id"),
        ("ai_call_logs", "bound_tool_keys"),
        ("ai_personas", "avatar"),
        ("ai_personas", "tags"),
        ("ai_persona_versions", "identity"),
        ("ai_persona_drafts", "revision"),
        ("ai_persona_drafts", "version_id"),
        ("ai_persona_drafts", "avatar"),
        ("ai_persona_drafts", "tags"),
    ):
        exists = _scalar(
            scratch_db,
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
            (table, column),
        )
        assert exists == 1, f"{table}.{column} missing"

    # 0049: contract widths + enum checks; existing personas have no draft row.
    assert _scalar(
        scratch_db,
        "SELECT character_maximum_length FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'ai_personas' "
        "AND column_name = 'name'",
    ) == 40
    assert _scalar(
        scratch_db,
        "SELECT character_maximum_length FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'ai_personas' "
        "AND column_name = 'description'",
    ) == 120
    assert _scalar(
        scratch_db,
        "SELECT character_maximum_length FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'ai_persona_locales' "
        "AND column_name = 'locale'",
    ) == 35
    assert _scalar(scratch_db, "SELECT count(*) FROM ai_persona_drafts") == 0

    # 0048 shapes: avatar is nullable JSONB; tags is NOT NULL JSONB default [].
    assert _scalar(
        scratch_db,
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'ai_personas' "
        "AND column_name = 'avatar' AND data_type = 'jsonb' AND is_nullable = 'YES'",
    ) == 1
    assert _scalar(
        scratch_db,
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'ai_personas' "
        "AND column_name = 'tags' AND data_type = 'jsonb' AND is_nullable = 'NO'",
    ) == 1

    # Seeds: three system personas and one system default.
    assert _scalar(scratch_db, "SELECT count(*) FROM ai_personas WHERE scope = 'system'") == len(
        BUILTIN_PERSONAS
    )
    assert (
        _scalar(scratch_db, "SELECT count(*) FROM ai_persona_defaults WHERE scope = 'system'") == 1
    )
    assert _scalar(
        scratch_db,
        "SELECT count(*) FROM ai_personas WHERE seed_key IS NOT NULL "
        "AND avatar IS NULL AND tags = '[]'::jsonb",
    ) == len(BUILTIN_PERSONAS)
    assert _scalar(
        scratch_db,
        "SELECT count(*) FROM ai_persona_tool_rules r "
        "JOIN ai_persona_versions v ON v.id = r.version_id "
        "JOIN ai_personas p ON p.id = v.persona_id "
        "WHERE p.seed_key = 'health-ward-handoff' AND r.mode = 'deny'",
    ) == len(PROPOSE_TOOL_KEYS)

    # 0048 downgrade drops the media/tags columns and keeps the seed rows.
    _alembic("downgrade", "0047_persona_builtins", _db_url(scratch_db))
    assert _scalar(
        scratch_db,
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'ai_personas' "
        "AND column_name IN ('avatar', 'tags')",
    ) == 0
    seeded = _scalar(scratch_db, "SELECT count(*) FROM ai_personas WHERE seed_key IS NOT NULL")
    assert seeded == len(BUILTIN_PERSONAS)
    _alembic("upgrade", "head", _db_url(scratch_db))
    assert _scalar(
        scratch_db,
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'ai_personas' "
        "AND column_name IN ('avatar', 'tags')",
    ) == 2

    # 0047 downgrade removes the seed rows; the tables remain.
    _alembic("downgrade", "0046_personas", _db_url(scratch_db))
    assert _scalar(scratch_db, "SELECT count(*) FROM ai_personas WHERE seed_key IS NOT NULL") == 0
    assert (
        _scalar(scratch_db, "SELECT count(*) FROM ai_persona_defaults WHERE scope = 'system'") == 0
    )
    _alembic("upgrade", "head", _db_url(scratch_db))
    assert _scalar(scratch_db, "SELECT count(*) FROM ai_personas WHERE scope = 'system'") == len(
        BUILTIN_PERSONAS
    )

    # 0048..0046 downgrade (head -> BEFORE) drops the media/tags columns, the
    # seed rows and then the tables/additive columns.
    _alembic("downgrade", BEFORE, _db_url(scratch_db))
    for table in PERSONA_TABLES:
        assert (
            _scalar(
                scratch_db,
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name = %s",
                (table,),
            )
            == 0
        ), f"{table} survived the downgrade"
    assert (
        _scalar(
            scratch_db,
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'chat_sessions' "
            "AND column_name = 'persona_id'",
        )
        == 0
    )
    _alembic("upgrade", "head", _db_url(scratch_db))


def test_partial_uniques_and_seed_idempotency(scratch_db):
    _upgrade_head(scratch_db)
    tenant_id, user_id = _seed_tenant_user(scratch_db)

    conn = _connect(scratch_db)
    try:
        persona_id = _insert_persona(conn, scope="system", key="unique-anchor")
        tenant_persona = _insert_persona(
            conn, scope="tenant", key="unique-tenant", tenant_id=tenant_id
        )
        user_persona = _insert_persona(
            conn,
            scope="user",
            key="unique-user",
            tenant_id=tenant_id,
            user_id=user_id,
        )

        # One key per scope (partial unique on deleted_at IS NULL).
        _expect_unique_violation(
            conn,
            "INSERT INTO ai_personas (id, key, scope, name, name_normalized, copyable) "
            "VALUES (%s, 'unique-anchor', 'system', 'Other', 'other', true)",
            (str(uuid.uuid4()),),
        )
        _expect_unique_violation(
            conn,
            "INSERT INTO ai_personas (id, key, scope, tenant_id, name, name_normalized, "
            "copyable) VALUES (%s, 'unique-tenant', 'tenant', %s, 'Other', 'other', true)",
            (str(uuid.uuid4()), tenant_id),
        )
        _expect_unique_violation(
            conn,
            "INSERT INTO ai_personas (id, key, scope, tenant_id, user_id, name, "
            "name_normalized, copyable) VALUES (%s, 'unique-user', 'user', %s, %s, "
            "'Other', 'other', true)",
            (str(uuid.uuid4()), tenant_id, user_id),
        )
        # One name per scope (case-folded normalized name).
        _expect_unique_violation(
            conn,
            "INSERT INTO ai_personas (id, key, scope, name, name_normalized, copyable) "
            "VALUES (%s, 'another-key', 'system', 'UNIQUE-ANCHOR', 'unique-anchor', true)",
            (str(uuid.uuid4()),),
        )
        # One default per scope. The system default is seeded; create the
        # tenant and user defaults first, then prove a second one fails.
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO ai_persona_defaults (id, scope, tenant_id, persona_id) "
                "VALUES (%s, 'tenant', %s, %s)",
                (str(uuid.uuid4()), tenant_id, tenant_persona),
            )
            cur.execute(
                "INSERT INTO ai_persona_defaults (id, scope, tenant_id, user_id, persona_id) "
                "VALUES (%s, 'user', %s, %s, %s)",
                (str(uuid.uuid4()), tenant_id, user_id, user_persona),
            )
        conn.commit()
        _expect_unique_violation(
            conn,
            "INSERT INTO ai_persona_defaults (id, scope, persona_id) VALUES (%s, 'system', %s)",
            (str(uuid.uuid4()), persona_id),
        )
        _expect_unique_violation(
            conn,
            "INSERT INTO ai_persona_defaults (id, scope, tenant_id, persona_id) "
            "VALUES (%s, 'tenant', %s, %s)",
            (str(uuid.uuid4()), tenant_id, tenant_persona),
        )
        _expect_unique_violation(
            conn,
            "INSERT INTO ai_persona_defaults (id, scope, tenant_id, user_id, persona_id) "
            "VALUES (%s, 'user', %s, %s, %s)",
            (str(uuid.uuid4()), tenant_id, user_id, user_persona),
        )
    finally:
        conn.close()

    # The seed is idempotent and never overwrites an edited row.
    engine = create_engine(_db_url(scratch_db))
    try:
        with engine.begin() as bind:
            result = seed_builtins(bind)
        assert result["inserted"] == []
        assert set(result["skipped"]) == {spec["seed_key"] for spec in BUILTIN_PERSONAS}

        with engine.begin() as bind:
            bind.execute(
                text(
                    "UPDATE ai_personas SET name = 'Edited by admin', "
                    "updated_by = NULL WHERE seed_key = 'health-general'"
                )
            )
            seed_builtins(bind)
        assert (
            _scalar(
                scratch_db,
                "SELECT name FROM ai_personas WHERE seed_key = 'health-general'",
            )
            == "Edited by admin"
        )
    finally:
        engine.dispose()


def test_persona_cascade_erasure(scratch_db):
    _upgrade_head(scratch_db)
    tenant_id, user_id = _seed_tenant_user(scratch_db)
    session_owner = str(uuid.uuid4())
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (id, email, tenant_id, role, is_active) "
                "VALUES (%s, %s, %s, 'USER', true)",
                (session_owner, f"persona-session-{uuid.uuid4()}@test.local", tenant_id),
            )
        conn.commit()

        user_persona = _insert_persona(
            conn,
            scope="user",
            key="erase-private",
            tenant_id=tenant_id,
            user_id=user_id,
            created_by=user_id,
        )
        tenant_persona = _insert_persona(
            conn,
            scope="tenant",
            key="erase-tenant",
            tenant_id=tenant_id,
            created_by=user_id,
        )
        # A chat session pinned to the tenant persona and owned by a *different*
        # user so the user-erasure cascade does not take it with it. Deleting
        # the persona must keep the session and null the pointer.
        session_id = str(uuid.uuid4())
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO chat_sessions (id, tenant_id, user_id, title, persona_id) "
                "VALUES (%s, %s, %s, 'pinned', %s)",
                (session_id, tenant_id, session_owner, tenant_persona),
            )
        conn.commit()

        # User erasure: the private persona cascades; the tenant row survives
        # with its creator anonymized (ON DELETE SET NULL).
        with conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()
        assert (
            _scalar(scratch_db, "SELECT count(*) FROM ai_personas WHERE id = %s", (user_persona,))
            == 0
        )
        assert (
            _scalar(scratch_db, "SELECT count(*) FROM ai_personas WHERE id = %s", (tenant_persona,))
            == 1
        )
        assert (
            _scalar(
                scratch_db,
                "SELECT created_by FROM ai_personas WHERE id = %s",
                (tenant_persona,),
            )
            is None
        )

        # Deleting the tenant persona keeps the chat session, pointer null.
        with conn.cursor() as cur:
            cur.execute("DELETE FROM ai_personas WHERE id = %s", (tenant_persona,))
        conn.commit()
        assert (
            _scalar(
                scratch_db,
                "SELECT count(*) FROM chat_sessions WHERE id = %s AND persona_id IS NULL",
                (session_id,),
            )
            == 1
        )
    finally:
        conn.close()


def test_persona_media_tags_migration_sqlite_round_trip():
    """0048-only SQLite smoke (not the full chain; full Postgres chain is above)."""
    path = BACKEND / "alembic" / "versions" / "0048_persona_media_tags.py"
    spec = importlib.util.spec_from_file_location("migration_0048_persona_media_tags", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE ai_personas ("
                    "id INTEGER PRIMARY KEY, key VARCHAR(80) NOT NULL)"
                )
            )
            conn.execute(
                text("INSERT INTO ai_personas (id, key) VALUES (1, 'probe')")
            )
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                migration.upgrade()
            columns = {col["name"]: col for col in inspect(conn).get_columns("ai_personas")}
            assert "avatar" in columns and "tags" in columns
            assert columns["avatar"]["nullable"] is True
            assert columns["tags"]["nullable"] is False
            row = conn.execute(
                text("SELECT avatar, tags FROM ai_personas WHERE id = 1")
            ).one()
            assert row[0] is None
            assert row[1] == "[]"
            with Operations.context(ctx):
                migration.downgrade()
            columns = {col["name"] for col in inspect(conn).get_columns("ai_personas")}
            assert "avatar" not in columns and "tags" not in columns
            with Operations.context(ctx):
                migration.upgrade()
            columns = {col["name"] for col in inspect(conn).get_columns("ai_personas")}
            assert "avatar" in columns and "tags" in columns
    finally:
        engine.dispose()


def test_persona_hardening_migration_normalizes_and_drafts():
    """0049 normalizes overlong/invalid rows, adds drafts+RLS, downgrades cleanly."""
    name = f"neuronection_health_personas_hard_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(**_admin_dsn())
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")
            if not cur.fetchone()[0]:
                pytest.skip("the database role cannot CREATE DATABASE")
            cur.execute(f'CREATE DATABASE "{name}"')
        url = _db_url(name)
        _alembic("upgrade", "0048_persona_media_tags", url)
        tenant_id, _user_id = _seed_tenant_user(name)
        conn = _connect(name)
        try:
            persona_id = str(uuid.uuid4())
            version_id = str(uuid.uuid4())
            long_name = "N" * 70
            long_desc = "D" * 150
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_personas (id, key, scope, tenant_id, name, "
                    "name_normalized, description, icon, accent, status, copyable) "
                    "VALUES (%s, %s, 'tenant', %s, %s, %s, %s, 'not-an-icon', "
                    "'not-an-accent', 'published', true)",
                    (
                        persona_id,
                        "hardening-seed",
                        tenant_id,
                        long_name,
                        long_name.casefold(),
                        long_desc,
                    ),
                )
                cur.execute(
                    "INSERT INTO ai_persona_versions (id, persona_id, version, "
                    "default_locale, prompt_template, template_engine, variables_schema, "
                    "response_language, language_notes, generation_config, content_hash) "
                    "VALUES (%s, %s, 1, 'en', '', 'restricted', '{}'::jsonb, 'auto', '', "
                    "'{}'::jsonb, %s)",
                    (version_id, persona_id, "a" * 64),
                )
                cur.execute(
                    "UPDATE ai_personas SET current_version_id = %s WHERE id = %s",
                    (version_id, persona_id),
                )
                cur.execute(
                    "INSERT INTO ai_persona_locales (id, version_id, locale, revision, "
                    "name, description, language_notes, status, source, source_hash, "
                    "content_hash) VALUES (%s, %s, 'en', 1, %s, %s, '', 'published', "
                    "'authored', %s, %s)",
                    (str(uuid.uuid4()), version_id, "L" * 70, "E" * 150, "b" * 64, "b" * 64),
                )
            conn.commit()
        finally:
            conn.close()
        _alembic("upgrade", "head", url)
        conn = _connect(name)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT name, description, icon, accent FROM ai_personas WHERE id = %s",
                    (persona_id,),
                )
                row = cur.fetchone()
                assert len(row[0]) == 40
                assert len(row[1]) == 120
                assert row[2] == "sparkles"
                assert row[3] == "neutral"
                cur.execute(
                    "SELECT length(name), length(description) FROM ai_persona_locales "
                    "WHERE version_id = %s",
                    (version_id,),
                )
                locale_row = cur.fetchone()
                assert locale_row[0] == 40
                assert locale_row[1] == 120
                cur.execute(
                    "SELECT identity FROM ai_persona_versions WHERE id = %s", (version_id,)
                )
                identity = cur.fetchone()[0]
                assert identity and identity["name"].startswith("N")
                assert identity["avatar"] is None and identity["tags"] == []
        finally:
            conn.close()
        has_rls, policies = _table_rls(name, "ai_persona_drafts")
        assert has_rls and policies >= 4
        _alembic("downgrade", "0048_persona_media_tags", url)
        assert (
            _scalar(
                name,
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name = 'ai_persona_drafts'",
            )
            == 0
        )
        assert (
            _scalar(
                name,
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'ai_persona_versions' "
                "AND column_name = 'identity'",
            )
            == 0
        )
        _alembic("upgrade", "head", url)
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()
