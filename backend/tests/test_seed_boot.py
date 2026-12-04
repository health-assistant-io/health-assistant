"""Boot is boring: system vocabularies only, no catalog writes (plan 80 §5.10).

A fresh, non-demo database must boot with **zero** catalog rows: the default
catalog is an admin-installed ``default`` source, not a boot apply. These
tests run the real boot steps against a fresh scratch database (migrated to
head) so a reintroduced boot apply fails here.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import quote

import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import boot
from app.core.config import settings

BACKEND = Path(__file__).resolve().parents[1]
MAIN_PY = BACKEND / "app" / "main.py"
#: Catalog appliers the lifespan must never call (boot writes no catalog).
LIFESPAN_CATALOG_CALLS = frozenset(
    {"apply_bundled_seed_pack", "seed_all", "seed_catalog", "seed_bundled"}
)
CATALOG_TABLES = (
    "concepts",
    "concept_edges",
    "medication_catalog",
    "vaccine_catalog",
    "clinical_event_types",
    "allergy_catalog",
    "anatomy_structures",
    "units",
    "biomarker_definitions",
    "biomarker_states",
)


def _db_url(name: str, *, driver: str = "asyncpg") -> str:
    user = quote(settings.POSTGRES_USER, safe="")
    password = quote(settings.POSTGRES_PASSWORD or "", safe="")
    return (
        f"postgresql+{driver}://{user}:{password}@"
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
    admin = psycopg2.connect(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        dbname="postgres",
    )
    admin.autocommit = True
    name = f"neuronection_health_boottest_{uuid.uuid4().hex[:8]}"
    try:
        with admin.cursor() as cur:
            cur.execute('CREATE DATABASE "' + name + '"')
        try:
            _alembic("upgrade", "head", _db_url(name, driver="psycopg2"))
            yield name
        finally:
            with admin.cursor() as cur:
                cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        admin.close()


@pytest.fixture
def boot_db(scratch_db, monkeypatch):
    engine = create_async_engine(_db_url(scratch_db), poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("app.core.database.AsyncSessionLocal", factory)
    monkeypatch.setattr("app.core.database.engine", engine)
    yield factory
    import asyncio

    asyncio.run(engine.dispose())


async def _count(factory, table: str) -> int:
    async with factory() as session:
        return int((await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one())


async def _constraint_def(factory, name: str) -> str:
    async with factory() as session:
        return (
            await session.execute(
                text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :n"),
                {"n": name},
            )
        ).scalar_one()


@pytest.mark.asyncio
async def test_fresh_boot_writes_no_catalog_rows(boot_db):
    """Non-demo boot: instance facts + system vocabularies + setup token only."""
    await boot.initialize_instance_state()
    stats = await boot.seed_system_vocabularies()
    await boot.prepare_first_run_setup_token()

    assert set(stats) == {"retention_policies", "proposal_kinds", "ai_task_defs"}
    for name, stage_stats in stats.items():
        assert stage_stats["errors"] == 0, f"{name}: {stage_stats}"

    for table in CATALOG_TABLES:
        assert await _count(boot_db, table) == 0, f"boot wrote catalog rows into {table}"
    assert await _count(boot_db, "seed_sources") == 0, "boot registered a seed source"
    assert await _count(boot_db, "seed_source_versions") == 0
    assert await _count(boot_db, "seed_import_runs") == 0


def _callee_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return ""


def test_main_lifespan_applies_no_catalog():
    """The lifespan must not call a catalog applier.

    The runtime test above proves the boot functions write no catalog rows; this
    source-level pin proves ``main.py`` itself never re-adds a catalog seed, so a
    reintroduced ``seed_all``/``seed_catalog`` in the lifespan fails here even
    when the database steps cannot be observed.
    """
    tree = ast.parse(MAIN_PY.read_text(encoding="utf-8"))
    lifespan = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "lifespan"
    )
    offenders = sorted(
        _callee_name(call)
        for call in ast.walk(lifespan)
        if isinstance(call, ast.Call) and _callee_name(call) in LIFESPAN_CATALOG_CALLS
    )
    assert not offenders, f"main.lifespan applies catalog content: {offenders}"


@pytest.mark.asyncio
async def test_demo_data_refuses_before_catalog_seeding(monkeypatch):
    """The §13 target guard runs before the demo catalog is committed.

    A ``demo_mode=true`` instance pointed at a non-``*_demo`` database used to
    receive catalog rows before ``seed_demo`` refused. The guard must fire first,
    so this pins the ordering without touching the database.
    """
    from scripts import seed_demo

    called: list[str] = []

    def _refuse(url: str) -> str:
        raise seed_demo.Refusal(f"{url} is not a demo database")

    class _RecordingSeedService:
        async def seed_catalog(self, *args, **kwargs):
            called.append("catalog")

    monkeypatch.setattr(seed_demo, "ensure_demo_target", _refuse)
    monkeypatch.setattr("app.services.seed.service.SeedService", _RecordingSeedService)

    with pytest.raises(seed_demo.Refusal):
        await boot.seed_demo_data(database_url="postgresql+asyncpg://u:p@db/not_demo")

    assert called == [], "the catalog was seeded before the §13 target guard"


@pytest.mark.asyncio
async def test_seed_system_keeps_the_three_vocabularies(boot_db):
    """The three app-only stages run idempotently and never touch the catalog."""
    from app.services.seed.service import SeedService

    async with boot_db() as session:
        first = await SeedService().seed_system(session)
        await session.commit()
    assert set(first) == {"retention_policies", "proposal_kinds", "ai_task_defs"}
    assert first["retention_policies"]["errors"] == 0
    assert first["proposal_kinds"]["errors"] == 0
    assert first["ai_task_defs"]["errors"] == 0
    assert await _count(boot_db, "retention_policies") > 0
    assert await _count(boot_db, "proposal_kinds") > 0
    assert await _count(boot_db, "ai_task_defs") > 0
    for table in CATALOG_TABLES:
        assert await _count(boot_db, table) == 0

    async with boot_db() as session:
        second = await SeedService().seed_system(session)
        await session.commit()
    assert all(stats["errors"] == 0 for stats in second.values())
    for table in CATALOG_TABLES:
        assert await _count(boot_db, table) == 0


@pytest.mark.asyncio
async def test_default_kind_is_in_the_migrated_check_constraint(boot_db):
    definition = await _constraint_def(boot_db, "ck_seed_sources_seed_source_kind")
    assert "'default'" in definition


@pytest.mark.asyncio
async def test_default_source_kind_is_system_only_and_priority_zero(boot_db):
    from app.models.enums import Role
    from app.services.seed.sources_service import SeedSourceError, create_source

    class _SysAdmin:
        user_id = uuid.uuid4()
        tenant_id = None
        role = Role.SYSTEM_ADMIN

    async with boot_db() as session:
        with pytest.raises(SeedSourceError) as tenant_scope:
            await create_source(
                session,
                kind="default",
                priority=200,
                scope="tenant",
                actor=_SysAdmin(),
                tenant_id=uuid.uuid4(),
            )
        assert tenant_scope.value.code == "INVALID_SCOPE"

        with pytest.raises(SeedSourceError) as wrong_priority:
            await create_source(
                session, kind="default", priority=100, scope="system", actor=_SysAdmin()
            )
        assert wrong_priority.value.code == "INVALID_PRIORITY"

        source = await create_source(
            session, kind="default", priority=0, scope="system", actor=_SysAdmin()
        )
        assert source.kind.value == "default"
        assert source.uri == "app://default/seed-bundle"
        await session.rollback()


def test_default_kind_migration_round_trip():
    """The CHECK widens on upgrade and the downgrade removes the kind + rows."""
    name = f"neuronection_health_kind_mig_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        dbname="postgres",
    )
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute('CREATE DATABASE "' + name + '"')
        url = _db_url(name, driver="psycopg2")
        _alembic("upgrade", "head", url)

        conn = psycopg2.connect(
            host=settings.POSTGRES_HOST,
            port=settings.POSTGRES_PORT,
            user=settings.POSTGRES_USER,
            password=settings.POSTGRES_PASSWORD,
            dbname=name,
        )
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO seed_sources (id, kind, uri, priority, scope) "
                    "VALUES (%s, 'default', 'app://default/seed-bundle', 0, 'system')",
                    (str(uuid.uuid4()),),
                )
            conn.commit()
        finally:
            conn.close()

        _alembic("downgrade", "0025_document_object_key", url)
        conn = psycopg2.connect(
            host=settings.POSTGRES_HOST,
            port=settings.POSTGRES_PORT,
            user=settings.POSTGRES_USER,
            password=settings.POSTGRES_PASSWORD,
            dbname=name,
        )
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM seed_sources WHERE kind = 'default'")
                assert cur.fetchone()[0] == 0, "the downgrade removes default rows"
                cur.execute(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_seed_sources_seed_source_kind'"
                )
                assert "'default'" not in cur.fetchone()[0]
        finally:
            conn.close()

        _alembic("upgrade", "head", url)
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()
