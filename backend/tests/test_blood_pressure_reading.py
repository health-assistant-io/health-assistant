"""BUG-013: blood pressure has ONE reading representation, not two.

Covers the shared representation at three seams:

* the grouping pass gives a systolic/diastolic pair one ``reading_id`` and a
  single timestamp while keeping both source rows;
* a FHIR panel (``85354-9`` + ``component[]``) renders both markers in trends;
* a duplicated panel + component rows does not double count;
* the ``reading_id`` migration downgrades without touching row counts/values.

The Withings connector end-to-end assertion lives in
``test_withings_connector.py`` (same acceptance set).
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import psycopg2
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import BiomarkerValueType, CatalogScope, CodingSystem
from app.models.fhir.patient import Observation, Patient
from app.models.tenant_model import TenantModel
from app.services.biomarkers.blood_pressure import group_blood_pressure_readings

BACKEND = Path(__file__).resolve().parents[1]
BEFORE = "0031_observation_meta"

SYSTOLIC = "8480-6"
DIASTOLIC = "8462-4"
PANEL = "85354-9"
LOINC = "http://loinc.org"


def _obs(*, code: str, value: float, ts: datetime, patient_id="p1", component=None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        patient_id=patient_id,
        reading_id=None,
        code={"coding": [{"system": LOINC, "code": code}], "text": code},
        value_quantity={"value": value, "unit": "mmHg"},
        effective_datetime=ts,
        component=component,
    )


# ---------------------------------------------------------------------------
# Grouping: one reading id + one timestamp, both rows kept
# ---------------------------------------------------------------------------


def test_pair_becomes_one_reading_with_one_timestamp():
    base = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    systolic = _obs(code=SYSTOLIC, value=140, ts=base)
    diastolic = _obs(code=DIASTOLIC, value=70, ts=base + timedelta(minutes=5))

    grouped = group_blood_pressure_readings([systolic, diastolic])

    assert grouped == 1
    assert systolic.reading_id is not None
    assert systolic.reading_id == diastolic.reading_id
    assert systolic.effective_datetime == diastolic.effective_datetime == base
    # No destructive merge: values are untouched.
    assert systolic.value_quantity["value"] == 140
    assert diastolic.value_quantity["value"] == 70


def test_a_lone_marker_is_not_a_reading():
    lone = _obs(code=SYSTOLIC, value=140, ts=datetime(2026, 10, 20, 9, 0, tzinfo=UTC))
    assert group_blood_pressure_readings([lone]) == 0
    assert lone.reading_id is None


def test_rows_far_apart_are_not_merged():
    base = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    systolic = _obs(code=SYSTOLIC, value=140, ts=base)
    diastolic = _obs(code=DIASTOLIC, value=70, ts=base + timedelta(minutes=40))
    assert group_blood_pressure_readings([systolic, diastolic]) == 0
    assert systolic.reading_id is None and diastolic.reading_id is None


# ---------------------------------------------------------------------------
# Trends: grouped rows and panel components both render per marker
# ---------------------------------------------------------------------------


async def _seed_bp_world():
    async with AsyncSessionLocal() as session:
        tenant = TenantModel(id=uuid.uuid4(), name="BP", slug=f"bp-{uuid.uuid4().hex[:8]}")
        session.add(tenant)
        await session.flush()
        patient = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name={"family": "BP", "given": ["Reading"]},
            gender="UNKNOWN",
        )
        session.add(patient)
        # Tenant-scoped overrides, never global rows: a global insert here
        # would leak into every other tenant and every later test in this
        # module (the code map is first-wins, so duplicates make the chart
        # order-dependent).
        systolic_def = BiomarkerDefinition(
            slug=f"systolic-bp-{uuid.uuid4().hex[:6]}",
            coding_system=CodingSystem.LOINC,
            code=SYSTOLIC,
            name="Systolic Blood Pressure",
            aliases=[],
            value_type=BiomarkerValueType.QUANTITY,
            scope=CatalogScope.TENANT,
            tenant_id=tenant.id,
        )
        diastolic_def = BiomarkerDefinition(
            slug=f"diastolic-bp-{uuid.uuid4().hex[:6]}",
            coding_system=CodingSystem.LOINC,
            code=DIASTOLIC,
            name="Diastolic Blood Pressure",
            aliases=[],
            value_type=BiomarkerValueType.QUANTITY,
            scope=CatalogScope.TENANT,
            tenant_id=tenant.id,
        )
        session.add_all([systolic_def, diastolic_def])
        await session.commit()
        return tenant.id, patient.id, systolic_def.slug, diastolic_def.slug


async def _trends(tenant_id, patient_id, biomarker_codes=None):
    from app.services.analytics import get_biomarker_trends

    async with AsyncSessionLocal() as session:
        return await get_biomarker_trends(
            tenant_id=str(tenant_id),
            patient_id=str(patient_id),
            biomarker_codes=biomarker_codes,
            period="all-time",
            db=session,
        )


@pytest.mark.asyncio
async def test_grouped_rows_show_both_trends_at_one_date():
    tenant_id, patient_id, sys_slug, dia_slug = await _seed_bp_world()
    reading_id = uuid.uuid4()
    base = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    async with AsyncSessionLocal() as session:
        sys_def = (
            await session.execute(
                select(BiomarkerDefinition).where(
                    BiomarkerDefinition.code == SYSTOLIC,
                    BiomarkerDefinition.tenant_id == tenant_id,
                )
            )
        ).scalars().first()
        dia_def = (
            await session.execute(
                select(BiomarkerDefinition).where(
                    BiomarkerDefinition.code == DIASTOLIC,
                    BiomarkerDefinition.tenant_id == tenant_id,
                )
            )
        ).scalars().first()
        session.add_all(
            [
                Observation(
                    tenant_id=tenant_id,
                    patient_id=patient_id,
                    status="final",
                    code={"coding": [{"system": LOINC, "code": SYSTOLIC}]},
                    subject={"reference": f"Patient/{patient_id}"},
                    biomarker_id=sys_def.id,
                    value_quantity={"value": 140, "unit": "mmHg"},
                    effective_datetime=base,
                    reading_id=reading_id,
                ),
                Observation(
                    tenant_id=tenant_id,
                    patient_id=patient_id,
                    status="final",
                    code={"coding": [{"system": LOINC, "code": DIASTOLIC}]},
                    subject={"reference": f"Patient/{patient_id}"},
                    biomarker_id=dia_def.id,
                    value_quantity={"value": 70, "unit": "mmHg"},
                    effective_datetime=base,
                    reading_id=reading_id,
                ),
            ]
        )
        await session.commit()

    bm = (await _trends(tenant_id, patient_id))["biomarkers"]
    assert len(bm[sys_slug]) == 1 and bm[sys_slug][0]["value"] == 140
    assert len(bm[dia_slug]) == 1 and bm[dia_slug][0]["value"] == 70
    assert bm[sys_slug][0]["date"] == bm[dia_slug][0]["date"]


@pytest.mark.asyncio
async def test_fhir_panel_renders_both_markers():
    from app.extensions.sdk.fhir import fhir_observation_to_create
    from app.services.fhir.fhir_helpers import coerce_observation_patient_ids

    tenant_id, patient_id, sys_slug, dia_slug = await _seed_bp_world()
    panel = {
        "resourceType": "Observation",
        "status": "final",
        "code": {"coding": [{"system": LOINC, "code": PANEL}], "text": "Blood pressure"},
        "subject": {"reference": f"Patient/{patient_id}"},
        "effectiveDateTime": "2026-10-20T09:00:00+00:00",
        "component": [
            {
                "code": {
                    "coding": [{"system": LOINC, "code": SYSTOLIC}],
                    "text": "Systolic blood pressure",
                },
                "valueQuantity": {"value": 140, "unit": "mmHg", "code": "mmHg"},
            },
            {
                "code": {
                    "coding": [{"system": LOINC, "code": DIASTOLIC}],
                    "text": "Diastolic blood pressure",
                },
                "valueQuantity": {"value": 70, "unit": "mmHg", "code": "mmHg"},
            },
        ],
    }
    created = fhir_observation_to_create(panel, tenant_id=tenant_id, patient_id=patient_id)
    assert created is not None and created.component
    orm = Observation(**created.model_dump(exclude_unset=True))
    coerce_observation_patient_ids([orm])
    async with AsyncSessionLocal() as session:
        session.add(orm)
        await session.commit()

    bm = (await _trends(tenant_id, patient_id))["biomarkers"]
    assert len(bm[sys_slug]) == 1 and bm[sys_slug][0]["value"] == 140
    assert len(bm[dia_slug]) == 1 and bm[dia_slug][0]["value"] == 70

    # A per-marker filter (the detail page asks for one biomarker at a time)
    # must still reach the panel row through its component[].
    filtered = (await _trends(tenant_id, patient_id, biomarker_codes=sys_slug))["biomarkers"]
    assert len(filtered[sys_slug]) == 1 and filtered[sys_slug][0]["value"] == 140


@pytest.mark.asyncio
async def test_tenant_scope_keeps_foreign_bp_definition_out():
    """BUG-003/BUG-013: same LOINC code in two tenants must not cross over."""
    base = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    async with AsyncSessionLocal() as session:
        tenant_a = TenantModel(id=uuid.uuid4(), name="A", slug=f"bp-a-{uuid.uuid4().hex[:8]}")
        tenant_b = TenantModel(id=uuid.uuid4(), name="B", slug=f"bp-b-{uuid.uuid4().hex[:8]}")
        session.add_all([tenant_a, tenant_b])
        await session.flush()
        patient_a = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant_a.id,
            name={"family": "A", "given": ["BP"]},
            gender="UNKNOWN",
        )
        session.add(patient_a)

        def bp_def(tenant, slug, code, name):
            return BiomarkerDefinition(
                slug=slug,
                coding_system=CodingSystem.LOINC,
                code=code,
                name=name,
                aliases=[],
                value_type=BiomarkerValueType.QUANTITY,
                scope=CatalogScope.TENANT,
                tenant_id=tenant.id,
            )

        a_sys = bp_def(tenant_a, "a-systolic", SYSTOLIC, "A Systolic")
        a_dia = bp_def(tenant_a, "a-diastolic", DIASTOLIC, "A Diastolic")
        b_sys = bp_def(tenant_b, "b-systolic", SYSTOLIC, "B Systolic")
        session.add_all([a_sys, a_dia, b_sys])
        await session.flush()

        # Grouped rows use A's definitions directly.
        session.add_all(
            [
                Observation(
                    tenant_id=tenant_a.id,
                    patient_id=patient_a.id,
                    status="final",
                    code={"coding": [{"system": LOINC, "code": SYSTOLIC}]},
                    subject={"reference": f"Patient/{patient_a.id}"},
                    biomarker_id=a_sys.id,
                    value_quantity={"value": 140, "unit": "mmHg"},
                    effective_datetime=base,
                    reading_id=uuid.uuid4(),
                ),
                Observation(
                    tenant_id=tenant_a.id,
                    patient_id=patient_a.id,
                    status="final",
                    code={"coding": [{"system": LOINC, "code": DIASTOLIC}]},
                    subject={"reference": f"Patient/{patient_a.id}"},
                    biomarker_id=a_dia.id,
                    value_quantity={"value": 70, "unit": "mmHg"},
                    effective_datetime=base,
                    reading_id=uuid.uuid4(),
                ),
                # A panel resolves its markers through the LOINC code map —
                # the path where B's definition used to win.
                Observation(
                    tenant_id=tenant_a.id,
                    patient_id=patient_a.id,
                    status="final",
                    code={"coding": [{"system": LOINC, "code": PANEL}]},
                    subject={"reference": f"Patient/{patient_a.id}"},
                    value_quantity=None,
                    effective_datetime=base + timedelta(days=30),
                    component=[
                        {
                            "code": {"coding": [{"system": LOINC, "code": SYSTOLIC}]},
                            "valueQuantity": {"value": 135, "unit": "mmHg"},
                        },
                        {
                            "code": {"coding": [{"system": LOINC, "code": DIASTOLIC}]},
                            "valueQuantity": {"value": 68, "unit": "mmHg"},
                        },
                    ],
                ),
            ]
        )
        await session.commit()
        tenant_a_id, patient_a_id = tenant_a.id, patient_a.id

    bm = (await _trends(tenant_a_id, patient_a_id))["biomarkers"]
    assert set(bm) == {"a-systolic", "a-diastolic"}, "no foreign tenant slug leaks in"
    assert [p["value"] for p in bm["a-systolic"]] == [140, 135]
    assert [p["value"] for p in bm["a-diastolic"]] == [70, 68]


@pytest.mark.asyncio
async def test_duplicate_panel_and_components_do_not_double_count():
    from app.extensions.sdk.fhir import fhir_observation_to_create
    from app.services.fhir.fhir_helpers import coerce_observation_patient_ids

    tenant_id, patient_id, sys_slug, dia_slug = await _seed_bp_world()
    reading_id = uuid.uuid4()
    base = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    panel = {
        "resourceType": "Observation",
        "status": "final",
        "code": {"coding": [{"system": LOINC, "code": PANEL}], "text": "Blood pressure"},
        "subject": {"reference": f"Patient/{patient_id}"},
        "effectiveDateTime": base.isoformat(),
        "component": [
            {
                "code": {"coding": [{"system": LOINC, "code": SYSTOLIC}]},
                "valueQuantity": {"value": 140, "unit": "mmHg"},
            },
            {
                "code": {"coding": [{"system": LOINC, "code": DIASTOLIC}]},
                "valueQuantity": {"value": 70, "unit": "mmHg"},
            },
        ],
    }
    created = fhir_observation_to_create(panel, tenant_id=tenant_id, patient_id=patient_id)
    orm_panel = Observation(**created.model_dump(exclude_unset=True))
    orm_panel.reading_id = reading_id
    coerce_observation_patient_ids([orm_panel])

    async with AsyncSessionLocal() as session:
        sys_def = (
            await session.execute(
                select(BiomarkerDefinition).where(
                    BiomarkerDefinition.code == SYSTOLIC,
                    BiomarkerDefinition.tenant_id == tenant_id,
                )
            )
        ).scalars().first()
        dia_def = (
            await session.execute(
                select(BiomarkerDefinition).where(
                    BiomarkerDefinition.code == DIASTOLIC,
                    BiomarkerDefinition.tenant_id == tenant_id,
                )
            )
        ).scalars().first()
        session.add_all(
            [
                orm_panel,
                Observation(
                    tenant_id=tenant_id,
                    patient_id=patient_id,
                    status="final",
                    code={"coding": [{"system": LOINC, "code": SYSTOLIC}]},
                    subject={"reference": f"Patient/{patient_id}"},
                    biomarker_id=sys_def.id,
                    value_quantity={"value": 140, "unit": "mmHg"},
                    effective_datetime=base,
                    reading_id=reading_id,
                ),
                Observation(
                    tenant_id=tenant_id,
                    patient_id=patient_id,
                    status="final",
                    code={"coding": [{"system": LOINC, "code": DIASTOLIC}]},
                    subject={"reference": f"Patient/{patient_id}"},
                    biomarker_id=dia_def.id,
                    value_quantity={"value": 70, "unit": "mmHg"},
                    effective_datetime=base,
                    reading_id=reading_id,
                ),
            ]
        )
        await session.commit()

    bm = (await _trends(tenant_id, patient_id))["biomarkers"]
    assert len(bm[sys_slug]) == 1, "the panel component and the systolic row are one point"
    assert len(bm[dia_slug]) == 1, "the panel component and the diastolic row are one point"
    assert bm[sys_slug][0]["date"] == bm[dia_slug][0]["date"]


# ---------------------------------------------------------------------------
# Backfill helper: reversible, dry-run first
# ---------------------------------------------------------------------------


def test_backfill_apply_and_revert_keeps_both_rows():
    from scripts.backfill_blood_pressure_reading_ids import _apply, _cluster, _revert

    base = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    systolic = Observation(
        tenant_id=uuid.uuid4(),
        patient_id=uuid.uuid4(),
        status="final",
        code={"coding": [{"system": LOINC, "code": SYSTOLIC}]},
        subject={"reference": "Patient/x"},
        value_quantity={"value": 140, "unit": "mmHg"},
        effective_datetime=base,
    )
    diastolic = Observation(
        tenant_id=systolic.tenant_id,
        patient_id=systolic.patient_id,
        status="final",
        code={"coding": [{"system": LOINC, "code": DIASTOLIC}]},
        subject={"reference": "Patient/x"},
        value_quantity={"value": 70, "unit": "mmHg"},
        effective_datetime=base + timedelta(minutes=5),
    )
    clusters = _cluster([systolic, diastolic])
    assert len(clusters) == 1
    _apply(clusters[0])
    assert systolic.reading_id is not None and diastolic.reading_id == systolic.reading_id
    assert diastolic.effective_datetime == base

    _revert(systolic)
    _revert(diastolic)
    assert systolic.reading_id is None and diastolic.reading_id is None
    assert diastolic.effective_datetime == base + timedelta(minutes=5)
    assert systolic.value_quantity["value"] == 140
    assert diastolic.value_quantity["value"] == 70


# ---------------------------------------------------------------------------
# Migration: downgrade drops the column, never the rows/values
# ---------------------------------------------------------------------------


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


@pytest.fixture()
def scratch_db():
    name = f"neuronection_health_bpreading_{uuid.uuid4().hex[:8]}"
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


def test_migration_downgrade_keeps_rows_and_values(scratch_db):
    _alembic("upgrade", "head", _db_url(scratch_db))
    tenant_id = uuid.uuid4()
    obs_id = uuid.uuid4()
    reading_id = uuid.uuid4()
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tenants (id, name, slug) VALUES (%s, 'BP', %s)",
                (str(tenant_id), f"bp-{tenant_id.hex[:8]}"),
            )
            cur.execute(
                "INSERT INTO fhir_observations "
                "(id, tenant_id, status, code, subject, value_quantity, reading_id, "
                " effective_datetime) "
                "VALUES (%s, %s, 'final', %s::jsonb, %s::jsonb, %s::jsonb, %s, now())",
                (
                    str(obs_id),
                    str(tenant_id),
                    '{"coding":[{"system":"http://loinc.org","code":"8480-6"}]}',
                    '{"reference":"Patient/x"}',
                    '{"value":140,"unit":"mmHg"}',
                    str(reading_id),
                ),
            )
        conn.commit()
    finally:
        conn.close()

    _alembic("downgrade", BEFORE, _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'fhir_observations' AND column_name = 'reading_id'"
            )
            assert cur.fetchone() is None, "the column is gone"
            cur.execute("SELECT count(*) FROM fhir_observations")
            assert cur.fetchone()[0] == 1, "no row was deleted"
            cur.execute(
                "SELECT value_quantity->>'value', code->'coding'->0->>'code' "
                "FROM fhir_observations WHERE id = %s",
                (str(obs_id),),
            )
            value, code = cur.fetchone()
            assert value == "140" and code == SYSTOLIC, "values are intact"
    finally:
        conn.close()

    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM fhir_observations WHERE reading_id IS NULL"
            )
            assert cur.fetchone()[0] == 1, "the column returns with existing rows intact"
    finally:
        conn.close()


def test_two_systolic_measurements_are_not_merged_into_one_reading():
    """Two readings of the same marker stay two readings.

    The cluster used to absorb every row inside the 15-minute window once both
    markers were present, so two systolic measurements ten minutes apart got
    one ``reading_id`` and one timestamp — and the trend dedup then dropped
    one of them.
    """
    base = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
    first_sys = _obs(code=SYSTOLIC, value=140, ts=base)
    second_sys = _obs(code=SYSTOLIC, value=155, ts=base + timedelta(minutes=5))
    dia = _obs(code=DIASTOLIC, value=70, ts=base + timedelta(minutes=7))

    grouped = group_blood_pressure_readings([first_sys, second_sys, dia])

    # The diastolic pairs with the nearest systolic, not with both.
    assert grouped == 1
    assert second_sys.reading_id is not None
    assert second_sys.reading_id == dia.reading_id
    assert first_sys.reading_id is None, "the earlier systolic is its own reading"
