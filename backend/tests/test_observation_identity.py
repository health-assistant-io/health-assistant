"""Observation source identity (BUG-014): corrected results update, replays don't.

Pins the defect fix:

* a connector that supplies ``external_id`` gets a stable
  ``(tenant, patient, source_integration_id, external_id)`` identity, so a
  corrected result **updates** its row instead of appending a duplicate;
* a replay of the same payload writes zero rows;
* two legitimate same-instant readings with different values (and different
  identities, or no identity at all) are both kept and flagged as a
  ``possible_duplicate`` — never silently dropped or silently duplicated;
* the partial unique index actually rejects a duplicate identity;
* migration 0033 upgrades and downgrades cleanly.

Real Postgres rows are used (the partial index is the thing under test).
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import psycopg2
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.fhir import Observation
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.integration import integration_ingest as funnel

LOINC = "http://loinc.org"
CODE = {
    "coding": [{"system": LOINC, "code": "2093-3"}],
    "text": "Cholesterol",
}


@pytest_asyncio.fixture
async def ctx():
    from app.models.fhir.patient import Patient

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Obs Id.", slug=f"obsid-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"obsid-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Test", "given": ["Identity"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_id,
                provider="dev_dummy",
                instance_name="obs-identity-1",
                status="ACTIVE",
                user_config={},
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
        yield integration


def _fhir_observation(integration, *, resource_id=None, value, when):
    resource = {
        "resourceType": "Observation",
        "status": "final",
        "code": CODE,
        "subject": {"reference": f"Patient/{integration.patient_id}"},
        "effectiveDateTime": when.isoformat(),
        "valueQuantity": {"value": value, "unit": "mg/dL"},
    }
    if resource_id is not None:
        resource["id"] = resource_id
    return resource


def _create(integration, resource):
    from app.extensions.sdk.fhir import fhir_observation_to_create

    created = fhir_observation_to_create(
        resource,
        tenant_id=integration.tenant_id,
        patient_id=integration.patient_id,
    )
    assert created is not None
    return created


async def _load_observations(integration) -> list[Observation]:
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(Observation).where(Observation.tenant_id == integration.tenant_id)
                )
            )
            .scalars()
            .all()
        )
        return list(rows)


@pytest.mark.asyncio
async def test_corrected_result_updates_the_row_instead_of_duplicating(ctx):
    when = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    first_value = _create(
        ctx, _fhir_observation(ctx, resource_id="lab-res-1", value=180.0, when=when)
    )
    assert first_value.external_id == "lab-res-1"

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == ctx.id))
        ).scalar_one()
        first = await funnel.ingest_observations(db, integration, [first_value])
        await db.commit()
        assert first.written == 1 and first.updated == 0 and first.deduped == 0

        corrected_at = datetime(2026, 10, 20, 11, 30, tzinfo=UTC)
        corrected = _create(
            ctx,
            _fhir_observation(ctx, resource_id="lab-res-1", value=175.0, when=corrected_at),
        )
        second = await funnel.ingest_observations(db, integration, [corrected])
        await db.commit()
        assert second.written == 0, "a correction must not append a row"
        assert second.updated == 1
        assert second.deduped == 0

    rows = await _load_observations(ctx)
    assert len(rows) == 1, "the corrected result replaced the value on the same row"
    row = rows[0]
    assert row.external_id == "lab-res-1"
    assert row.source_integration_id == ctx.id
    assert row.value_quantity["value"] == 175.0
    assert row.effective_datetime == corrected_at


@pytest.mark.asyncio
async def test_replay_of_an_identified_row_adds_nothing(ctx):
    when = datetime(2026, 10, 21, 9, 0, tzinfo=UTC)
    payload = _create(
        ctx, _fhir_observation(ctx, resource_id="lab-res-replay", value=90.0, when=when)
    )

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == ctx.id))
        ).scalar_one()
        first = await funnel.ingest_observations(db, integration, [payload])
        await db.commit()
        assert first.written == 1

        replay = _create(
            ctx, _fhir_observation(ctx, resource_id="lab-res-replay", value=90.0, when=when)
        )
        second = await funnel.ingest_observations(db, integration, [replay])
        await db.commit()
        assert second.written == 0
        assert second.updated == 0
        assert second.deduped == 1

    async with AsyncSessionLocal() as db:
        count = (
            await db.execute(
                select(func.count())
                .select_from(Observation)
                .where(Observation.tenant_id == ctx.tenant_id)
            )
        ).scalar_one()
    assert count == 1
    assert second.summary().startswith("received=1 written=0")


@pytest.mark.asyncio
async def test_two_legitimate_same_instant_readings_are_kept_and_flagged(ctx):
    when = datetime(2026, 10, 22, 9, 0, tzinfo=UTC)
    left = _create(ctx, _fhir_observation(ctx, resource_id="lab-a", value=180.0, when=when))
    right = _create(ctx, _fhir_observation(ctx, resource_id="lab-b", value=182.0, when=when))

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == ctx.id))
        ).scalar_one()
        report = await funnel.ingest_observations(db, integration, [left, right])
        await db.commit()

        assert report.written == 2, "distinct identities at the same instant are two readings"
        assert report.deduped == 0
        assert report.has_possible_duplicates
        assert len(report.possible_duplicates) == 1
        assert report.possible_duplicates[0].code == "2093-3"
        assert report.status == "partial"
        assert "possible_duplicates=1" in report.summary()

    rows = await _load_observations(ctx)
    assert len(rows) == 2
    assert {r.value_quantity["value"] for r in rows} == {180.0, 182.0}


@pytest.mark.asyncio
async def test_identityless_same_instant_rows_are_kept_and_flagged(ctx):
    when = datetime(2026, 10, 23, 9, 0, tzinfo=UTC)

    def _plain(value):
        return Observation(
            tenant_id=ctx.tenant_id,
            patient_id=ctx.patient_id,
            status="final",
            code=CODE,
            subject={"reference": f"Patient/{ctx.patient_id}"},
            effective_datetime=when,
            value_quantity={"value": value, "unit": "mg/dL"},
        )

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == ctx.id))
        ).scalar_one()
        report = await funnel.ingest_observations(db, integration, [_plain(180.0), _plain(181.0)])
        await db.commit()
        assert report.written == 2
        assert len(report.possible_duplicates) == 1

        # An exact replay of one of the rows is still deduped, not flagged.
        replay = await funnel.ingest_observations(db, integration, [_plain(180.0)])
        await db.commit()
        assert replay.written == 0 and replay.deduped == 1
        assert not replay.has_possible_duplicates

    assert len(await _load_observations(ctx)) == 2


@pytest.mark.asyncio
async def test_partial_unique_index_rejects_a_duplicate_identity(ctx):
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == ctx.id))
        ).scalar_one()

        def _row():
            return Observation(
                tenant_id=ctx.tenant_id,
                patient_id=ctx.patient_id,
                source_integration_id=integration.id,
                external_id="dup-identity",
                status="final",
                code=CODE,
                subject={"reference": f"Patient/{ctx.patient_id}"},
                effective_datetime=datetime(2026, 10, 24, 9, 0, tzinfo=UTC),
                value_quantity={"value": 1.0, "unit": "mg/dL"},
            )

        db.add(_row())
        await db.flush()
        db.add(_row())
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()

    async with AsyncSessionLocal() as db:
        # Rows without an external_id bypass the partial index (existing data
        # and UI entry keep both rows).
        for _ in range(2):
            db.add(
                Observation(
                    tenant_id=ctx.tenant_id,
                    patient_id=ctx.patient_id,
                    status="final",
                    code=CODE,
                    subject={"reference": f"Patient/{ctx.patient_id}"},
                    effective_datetime=datetime(2026, 10, 24, 9, 0, tzinfo=UTC),
                    value_quantity={"value": 1.0, "unit": "mg/dL"},
                )
            )
        await db.commit()


# ---------------------------------------------------------------------------
# Migration 0033 upgrade/downgrade
# ---------------------------------------------------------------------------

_BACKEND = Path(__file__).resolve().parents[1]
_BEFORE = "0032_observation_reading_id"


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
        "PYTHONPATH": str(_BACKEND),
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", action, revision],
        cwd=_BACKEND,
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


def _identity_columns(cur) -> dict:
    cur.execute(
        "SELECT column_name, data_type, is_nullable, character_maximum_length "
        "FROM information_schema.columns WHERE table_name = 'fhir_observations' "
        "AND column_name IN ('source_integration_id', 'external_id')"
    )
    return {row[0]: row[1:] for row in cur.fetchall()}


def _dedup_index(cur) -> str | None:
    cur.execute(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'fhir_observations' "
        "AND indexname = 'uq_observation_integration_dedup'"
    )
    row = cur.fetchone()
    return row[0] if row else None


@pytest.fixture(scope="module")
def scratch_db():
    name = f"neuronection_health_obsident_{uuid.uuid4().hex[:8]}"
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


def test_migration_0033_upgrades_and_downgrades(scratch_db):
    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert _identity_columns(cur) == {
                "source_integration_id": ("uuid", "YES", None),
                "external_id": ("character varying", "YES", 255),
            }
            index_def = _dedup_index(cur)
            assert index_def is not None
            assert "UNIQUE" in index_def.upper()
            assert "external_id IS NOT NULL" in index_def
    finally:
        conn.close()

    _alembic("downgrade", _BEFORE, _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert _identity_columns(cur) == {}
            assert _dedup_index(cur) is None
    finally:
        conn.close()

    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            assert set(_identity_columns(cur)) == {"source_integration_id", "external_id"}
    finally:
        conn.close()
