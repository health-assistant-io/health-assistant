"""BUG-016: a facade Observation write must map to a catalog biomarker or flag the gap.

A POST/PUT through the generic FHIR facade used to persist ``biomarker_id`` as
NULL and leave the row unattributed, so analytics silently bucketed it under
"Unknown". The write path now resolves the same way the integration funnel
does — LOINC exact first, then catalog name/alias, tenant override before the
global catalog — and records a visible ``meta_data['mapping_gap']`` flag when
nothing resolves. The row is always kept.

These tests exercise the real ``crud.create``/``crud.update`` dispatcher and a
real Postgres session (mapping is a DB lookup, so mocks would prove nothing).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.fhir import Observation
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.schemas.user import TokenData

FIXED_WHEN = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


def _ensure_registry() -> None:
    from app.facade.registry import RESOURCE_REGISTRY, register_all

    if RESOURCE_REGISTRY.get("Observation") is None:
        register_all()


async def _seed_tenant() -> tuple[uuid.UUID, uuid.UUID]:
    """Create one tenant + patient; return their ids."""
    tenant_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Facade Map", slug=f"facade-map-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Test", "given": ["Mapping"]},
                gender="UNKNOWN",
            )
        )
        await db.commit()
    return tenant_id, patient_id


@pytest_asyncio.fixture
async def world():
    return await _seed_tenant()


async def _add_biomarker(tenant_id: uuid.UUID | None, **fields) -> uuid.UUID:
    from app.models.enums import CatalogScope

    bio_id = uuid.uuid4()
    defaults = {
        "name": fields.pop("name", "Facade Marker"),
        "slug": fields.pop("slug", f"facade-marker-{bio_id.hex[:6]}"),
        # A tenant row must be TENANT scope; a global row must be SYSTEM scope.
        "scope": CatalogScope.TENANT if tenant_id is not None else CatalogScope.SYSTEM,
    }
    async with AsyncSessionLocal() as db:
        db.add(BiomarkerDefinition(id=bio_id, tenant_id=tenant_id, **defaults, **fields))
        await db.commit()
    return bio_id


def _user(tenant_id: uuid.UUID) -> TokenData:
    return TokenData(
        user_id=uuid.uuid4(),
        tenant_id=tenant_id,
        role="USER",
        sub="facade-mapping-test",
        token_kind="api",
        scope="system/*.*",
    )


async def _create(tenant_id: uuid.UUID, patient_id: uuid.UUID, code: dict) -> dict:
    from app.facade import crud
    from app.facade.registry import RESOURCE_REGISTRY

    _ensure_registry()
    entry = RESOURCE_REGISTRY.get("Observation")
    resource = {
        "resourceType": "Observation",
        "status": "final",
        "code": code,
        "subject": {"reference": f"Patient/{patient_id}"},
        "effectiveDateTime": FIXED_WHEN.isoformat(),
        "valueQuantity": {"value": 5.0, "unit": "mg/dL"},
    }
    async with AsyncSessionLocal() as db:
        return await crud.create(entry, resource, _user(tenant_id), db)


async def _load(obs_id: str) -> Observation:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(select(Observation).where(Observation.id == uuid.UUID(obs_id)))
        ).scalar_one()


def _meta(row: Observation) -> dict:
    return row.meta_data or {}


@pytest.mark.asyncio
async def test_known_loinc_lands_with_biomarker_id(world):
    tenant_id, patient_id = world
    loinc = "2093-3"
    bio_id = await _add_biomarker(tenant_id, code=loinc, name="Cholesterol Total")

    result = await _create(
        tenant_id,
        patient_id,
        {"coding": [{"system": "http://loinc.org", "code": loinc}], "text": "Cholesterol"},
    )
    row = await _load(result["id"])

    assert row.biomarker_id == bio_id
    assert "mapping_gap" not in _meta(row)


@pytest.mark.asyncio
async def test_text_alias_lands_mapped(world):
    tenant_id, patient_id = world
    bio_id = await _add_biomarker(
        tenant_id, code=None, name="Cholesterol (Total)", aliases=["Total Chol"]
    )

    result = await _create(
        tenant_id,
        patient_id,
        # A non-LOINC local code: only the alias can resolve this row.
        {
            "coding": [{"system": "http://example.org/local", "code": "CHOL-LOCAL"}],
            "text": "Total Chol",
        },
    )
    row = await _load(result["id"])

    assert row.biomarker_id == bio_id
    assert "mapping_gap" not in _meta(row)


@pytest.mark.asyncio
async def test_unknown_code_is_stored_and_flagged(world):
    tenant_id, patient_id = world

    result = await _create(
        tenant_id,
        patient_id,
        {
            "coding": [{"system": "http://loinc.org", "code": "99999-9"}],
            "text": "Not A Real Biomarker XYZ",
        },
    )
    row = await _load(result["id"])

    assert row.biomarker_id is None
    gap = _meta(row)["mapping_gap"]
    assert gap["code"] == "99999-9"
    assert gap["display"] == "Not A Real Biomarker XYZ"


@pytest.mark.asyncio
async def test_tenant_override_beats_global_for_same_loinc(world):
    tenant_id, patient_id = world
    loinc = "2345-7"
    # The global catalog and the tenant override share the code; the tenant
    # row must win so the tenant's own naming/ranges drive the series.
    await _add_biomarker(None, code=loinc, name="Global Glucose")
    tenant_bio = await _add_biomarker(tenant_id, code=loinc, name="Tenant Glucose")

    result = await _create(
        tenant_id,
        patient_id,
        {"coding": [{"system": "http://loinc.org", "code": loinc}], "text": "Glucose"},
    )
    row = await _load(result["id"])

    assert row.biomarker_id == tenant_bio


@pytest.mark.asyncio
async def test_other_tenants_mapping_does_not_win(world):
    tenant_a, patient_a = world
    tenant_b, _ = await _seed_tenant()
    loinc = "1111-1"
    # Only tenant B knows this code. Tenant A's write must NOT borrow it.
    await _add_biomarker(tenant_b, code=loinc, name="Tenant B Marker")

    result = await _create(
        tenant_a,
        patient_a,
        {"coding": [{"system": "http://loinc.org", "code": loinc}], "text": "Tenant B Marker"},
    )
    row = await _load(result["id"])

    assert row.biomarker_id is None
    assert _meta(row)["mapping_gap"]["code"] == loinc


@pytest.mark.asyncio
async def test_update_remaps_and_clears_the_gap_flag(world):
    tenant_id, patient_id = world
    loinc = "2093-3"
    bio_id = await _add_biomarker(tenant_id, code=loinc, name="Cholesterol Total")
    from app.facade import crud
    from app.facade.registry import RESOURCE_REGISTRY

    _ensure_registry()
    entry = RESOURCE_REGISTRY.get("Observation")
    created = await _create(
        tenant_id,
        patient_id,
        {
            "coding": [{"system": "http://loinc.org", "code": "99999-8"}],
            "text": "Unknown Marker",
        },
    )
    assert _meta(await _load(created["id"]))["mapping_gap"]

    resource = {
        "resourceType": "Observation",
        "status": "final",
        "code": {"coding": [{"system": "http://loinc.org", "code": loinc}], "text": "Cholesterol"},
        "subject": {"reference": f"Patient/{patient_id}"},
        "effectiveDateTime": FIXED_WHEN.isoformat(),
        "valueQuantity": {"value": 4.8, "unit": "mg/dL"},
    }
    async with AsyncSessionLocal() as db:
        await crud.update(entry, created["id"], resource, _user(tenant_id), db)

    row = await _load(created["id"])
    assert row.biomarker_id == bio_id
    assert "mapping_gap" not in _meta(row)


@pytest.mark.asyncio
async def test_trends_shows_mapped_series_not_unknown(world):
    from app.services.analytics import get_biomarker_trends

    tenant_id, patient_id = world
    loinc = "4548-4"
    slug = f"hba1c-facade-{uuid.uuid4().hex[:6]}"
    bio_id = await _add_biomarker(tenant_id, code=loinc, name="Hemoglobin A1c", slug=slug)

    await _create(
        tenant_id,
        patient_id,
        {"coding": [{"system": "http://loinc.org", "code": loinc}], "text": "HbA1c"},
    )

    async with AsyncSessionLocal() as db:
        trends = await get_biomarker_trends(
            tenant_id=str(tenant_id),
            patient_id=str(patient_id),
            period="all-time",
            db=db,
        )

    biomarkers = trends["biomarkers"]
    assert slug in biomarkers, f"mapped series missing; got {sorted(biomarkers)}"
    assert "unknown" not in biomarkers
    point = biomarkers[slug][0]
    assert point["biomarker_id"] == str(bio_id)
    assert point["name"] == "Hemoglobin A1c"
