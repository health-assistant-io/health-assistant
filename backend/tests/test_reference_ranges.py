"""C3.4 / BUG-015 — one reference-range resolver for the API and the UI.

The backend and the frontend used to resolve different ranges (the API used the
stratified catalog/definition range, the UI preferred ``lab_reference_range``),
so the same value could be Normal in one surface and High in the other. These
tests pin the single resolution order:

    printed lab range → stratified catalog row (sex, age, unit, applies_to)
    → default range

and prove that the resolved range (with its provenance) drives both the status
and the relative score.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition, BiomarkerReferenceRange
from app.models.enums import Gender
from app.services.biomarkers.reference_ranges import (
    ResolvedRange,
    coerce_reference_range,
    compute_relative_score,
    pick_reference_range,
    range_status,
    resolve_for_observation,
    resolve_for_patient,
)


def _bio(**kw) -> BiomarkerDefinition:
    base = {
        "id": uuid.uuid4(),
        "slug": "tsh",
        "name": "TSH",
        "coding_system": None,
        "aliases": [],
        "reference_range_min": 0.4,
        "reference_range_max": 4.0,
    }
    base.update(kw)
    base.setdefault(
        "scope",
        "tenant" if base.get("tenant_id") is not None else "system",
    )
    return BiomarkerDefinition(**base)


def _range(**kw) -> BiomarkerReferenceRange:
    return BiomarkerReferenceRange(**kw)


# ---------------------------------------------------------------------------
# Resolution order
# ---------------------------------------------------------------------------


def test_lab_printed_range_wins_over_stratified_and_default():
    """The result's own printed range describes that sample; it wins."""
    bio = _bio()
    rows = [
        _range(sex=Gender.MALE, low=0.5, high=5.0),
        _range(sex=None, low=0.4, high=4.0),
    ]
    res = pick_reference_range(
        bio,
        rows,
        sex=Gender.MALE,
        age=40,
        lab_range={"min": 1.0, "max": 2.0},
    )
    assert res == ResolvedRange(1.0, 2.0, None, "lab", unit_id=None)


def test_lab_printed_range_wins_even_without_a_mapped_biomarker():
    """An unmapped observation still resolves its printed range."""
    res = pick_reference_range(
        None,
        [],
        sex=None,
        age=None,
        lab_range=[{"low": {"value": 3.0}, "high": {"value": 7.0}}],
    )
    assert (res.low, res.high, res.source) == (3.0, 7.0, "lab")


def test_stratified_row_wins_over_default_without_a_lab_range():
    bio = _bio()
    rows = [_range(sex=Gender.MALE, low=0.5, high=5.0)]
    res = pick_reference_range(bio, rows, sex=Gender.MALE, age=40)
    assert (res.low, res.high, res.source) == (0.5, 5.0, "stratified")
    assert res.reference_range_id is None  # transient row is unsaved


def test_default_range_is_the_last_resort():
    res = pick_reference_range(_bio(), [], sex=Gender.MALE, age=40)
    assert res == ResolvedRange(0.4, 4.0, None, "default")


# ---------------------------------------------------------------------------
# Unit scoping
# ---------------------------------------------------------------------------


def test_unit_scoped_range_matches_only_with_the_right_unit():
    bio = _bio()
    unit_a, unit_b = uuid.uuid4(), uuid.uuid4()
    rows = [
        _range(unit_id=None, low=0.4, high=4.0),
        _range(unit_id=unit_a, low=1.0, high=10.0),
    ]
    match = pick_reference_range(bio, rows, unit_id=unit_a)
    assert (match.low, match.high, match.source) == (1.0, 10.0, "stratified")
    assert str(match.unit_id) == str(unit_a)

    mismatch = pick_reference_range(bio, rows, unit_id=unit_b)
    assert (mismatch.low, mismatch.high) == (0.4, 4.0)  # catch-all row


def test_unit_scoped_row_does_not_match_without_a_unit():
    bio = _bio()
    rows = [_range(unit_id=uuid.uuid4(), low=1.0, high=10.0)]
    res = pick_reference_range(bio, rows, unit_id=None)
    assert res.source == "default"


# ---------------------------------------------------------------------------
# applies_to (pregnancy / pediatric)
# ---------------------------------------------------------------------------


def test_applies_to_pregnancy_requires_the_condition_context():
    bio = _bio()
    rows = [_range(applies_to="pregnant", low=0.1, high=0.5)]
    without = pick_reference_range(bio, rows, sex=Gender.FEMALE, age=30)
    assert without.source == "default"

    with_condition = pick_reference_range(
        bio, rows, sex=Gender.FEMALE, age=30, conditions={"pregnant"}
    )
    assert (with_condition.low, with_condition.high, with_condition.source) == (
        0.1,
        0.5,
        "stratified",
    )
    assert with_condition.applies_to == "pregnant"


def test_applies_to_pregnancy_alias_matches_active_journey_tag():
    """An active ``pregnancy`` journey normalises to the ``pregnant`` tag."""
    bio = _bio()
    rows = [_range(applies_to="pregnant", low=0.1, high=0.5)]
    res = pick_reference_range(bio, rows, sex=Gender.FEMALE, age=30, conditions={"pregnancy"})
    assert res.source == "stratified"


def test_applies_to_pediatric_is_derived_from_age():
    bio = _bio()
    rows = [_range(applies_to="pediatric", low=0.7, high=5.7)]
    child = pick_reference_range(bio, rows, age=10)
    adult = pick_reference_range(bio, rows, age=40)
    assert (child.low, child.high) == (0.7, 5.7)
    assert child.source == "stratified"
    assert adult.source == "default"


def test_applies_to_row_never_matches_an_unknown_condition():
    bio = _bio()
    rows = [_range(applies_to="lactating", low=1.0, high=2.0)]
    res = pick_reference_range(bio, rows, age=30)
    assert res.source == "default"


# ---------------------------------------------------------------------------
# Sex-at-birth (with documented gender fallback)
# ---------------------------------------------------------------------------


def test_resolve_for_observation_prefers_sex_at_birth_over_gender():
    bio = _bio()
    rows = [
        _range(sex=Gender.MALE, low=0.5, high=5.0),
        _range(sex=Gender.FEMALE, low=0.4, high=3.5),
    ]
    patient = SimpleNamespace(sex_at_birth=Gender.FEMALE, gender=Gender.MALE, age=30)
    observation = SimpleNamespace(
        lab_reference_range=None,
        reference_range=None,
        normalized_value=2.0,
        raw_unit_id=None,
        value_quantity={"value": 2.0, "unit": "mIU/L"},
    )
    res = resolve_for_observation(observation, bio, rows, patient=patient)
    assert (res.low, res.high) == (0.4, 3.5)


def test_resolve_for_observation_falls_back_to_gender_when_unset():
    bio = _bio()
    rows = [
        _range(sex=Gender.MALE, low=0.5, high=5.0),
        _range(sex=Gender.FEMALE, low=0.4, high=3.5),
    ]
    patient = SimpleNamespace(sex_at_birth=None, gender=Gender.MALE, age=30)
    observation = SimpleNamespace(
        lab_reference_range=None,
        reference_range=None,
        normalized_value=2.0,
        raw_unit_id=None,
        value_quantity={"value": 2.0, "unit": "mIU/L"},
    )
    res = resolve_for_observation(observation, bio, rows, patient=patient)
    assert (res.low, res.high) == (0.5, 5.0)


def test_resolve_for_observation_prefers_lab_range_over_catalog():
    bio = _bio()
    rows = [_range(sex=Gender.MALE, low=0.5, high=5.0)]
    patient = SimpleNamespace(sex_at_birth=Gender.MALE, gender=Gender.MALE, age=30)
    observation = SimpleNamespace(
        lab_reference_range={"min": 0.9, "max": 1.1},
        reference_range=None,
        normalized_value=1.0,
        raw_unit_id=None,
        value_quantity={"value": 1.0, "unit": "mIU/L"},
    )
    res = resolve_for_observation(observation, bio, rows, patient=patient)
    assert (res.low, res.high, res.source) == (0.9, 1.1, "lab")


# ---------------------------------------------------------------------------
# Status / relative score agree on the same resolved range
# ---------------------------------------------------------------------------


def test_status_and_relative_score_agree_for_the_same_resolved_range():
    """The trends badge and the score both come from the resolved bounds."""
    low, high = 135.0, 175.0
    assert range_status(180.0, low, high) == "High"
    assert compute_relative_score(180.0, low, high) == 1.0
    assert range_status(155.0, low, high) == "Normal"
    assert compute_relative_score(155.0, low, high) == 0.5
    assert range_status(100.0, low, high) == "Low"
    assert compute_relative_score(100.0, low, high) == 0.0


def test_printed_text_range_is_coerced_to_bounds():
    assert coerce_reference_range("4.5 - 6.0") == ResolvedRange(4.5, 6.0, "4.5 - 6.0", "lab")
    assert coerce_reference_range("< 10") == ResolvedRange(None, 10.0, "< 10", "lab")
    assert coerce_reference_range("> 1.0") == ResolvedRange(1.0, None, "> 1.0", "lab")


# ---------------------------------------------------------------------------
# DB: the sex_at_birth column and patient-based resolution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_patients_table_has_nullable_sex_at_birth():
    async with AsyncSessionLocal() as session:
        row = (
            await session.execute(
                text(
                    "SELECT is_nullable FROM information_schema.columns "
                    "WHERE table_name = 'fhir_patients' AND column_name = 'sex_at_birth'"
                )
            )
        ).first()
    assert row is not None, "migration 0034_patient_sex_at_birth must add the column"
    assert row[0] == "YES"


async def _seed_bio_with_sex_rows(session, tenant_id):
    bio = BiomarkerDefinition(
        id=uuid.uuid4(),
        slug=f"tsh-{uuid.uuid4().hex[:6]}",
        name="TSH",
        coding_system=None,
        aliases=[],
        reference_range_min=0.4,
        reference_range_max=4.0,
        tenant_id=tenant_id,
        scope="tenant",
    )
    session.add(bio)
    await session.flush()
    session.add_all(
        [
            BiomarkerReferenceRange(biomarker_id=bio.id, sex=Gender.MALE, low=0.5, high=5.0),
            BiomarkerReferenceRange(biomarker_id=bio.id, sex=Gender.FEMALE, low=0.4, high=3.5),
        ]
    )
    await session.commit()
    return bio


@pytest.mark.asyncio
async def test_observations_response_exposes_resolved_range_and_source():
    """The API response, not the client, carries the resolved range."""
    from datetime import date

    from app.models.fhir import Observation, Patient
    from app.models.tenant_model import TenantModel
    from app.services.fhir.fhir_service import list_observations

    async with AsyncSessionLocal() as session:
        tenant = TenantModel(name=f"t-{uuid.uuid4().hex[:6]}", slug=f"t-{uuid.uuid4().hex[:6]}")
        session.add(tenant)
        await session.flush()
        bio = await _seed_bio_with_sex_rows(session, tenant.id)
        patient = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name=[{"text": "Test"}],
            gender=Gender.MALE,
            sex_at_birth=Gender.FEMALE,
            birth_date=date(1995, 1, 1),
        )
        session.add(patient)
        await session.flush()
        observation = Observation(
            tenant_id=tenant.id,
            patient_id=patient.id,
            status="final",
            code={"coding": [{"system": "http://loinc.org", "code": "3016-3"}], "text": "TSH"},
            subject={"reference": f"Patient/{patient.id}"},
            biomarker_id=bio.id,
            value_quantity={"value": 4.0, "unit": "mIU/L"},
            normalized_value=4.0,
        )
        session.add(observation)
        await session.commit()
        tenant_id, patient_id, observation_id = tenant.id, patient.id, observation.id

    result = await list_observations(tenant_id, patient_id=patient_id)
    item = result["items"][0]
    assert item["reference_range_source"] == "stratified"
    assert item["resolved_reference_range"] == {
        "min": 0.4,
        "max": 3.5,
        "text": None,
        "source": "stratified",
        "reference_range_id": item["resolved_reference_range"]["reference_range_id"],
        "unit_id": None,
        "unit": "mIU/L",
        "applies_to": None,
    }

    # The single-observation GET path serializes a detached row + resolves
    # from a fresh session; it must expose the same range.
    from app.services.fhir.fhir_service import enrich_observation_payload, get_observation

    observation = await get_observation(observation_id, tenant_id)
    async with AsyncSessionLocal() as db:
        payload = await enrich_observation_payload(db, observation)
    assert payload["reference_range_source"] == "stratified"
    resolved = payload["resolved_reference_range"]
    assert (resolved["min"], resolved["max"]) == (0.4, 3.5)


@pytest.mark.asyncio
async def test_trends_expose_resolved_range_source_and_status():
    """The trends point carries the resolved bounds, source, status and score."""
    from datetime import date

    from app.models.fhir import Observation, Patient
    from app.models.tenant_model import TenantModel
    from app.services.analytics import get_biomarker_trends

    async with AsyncSessionLocal() as session:
        tenant = TenantModel(name=f"t-{uuid.uuid4().hex[:6]}", slug=f"t-{uuid.uuid4().hex[:6]}")
        session.add(tenant)
        await session.flush()
        bio = await _seed_bio_with_sex_rows(session, tenant.id)
        patient = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name=[{"text": "Test"}],
            gender=Gender.MALE,
            sex_at_birth=Gender.FEMALE,
            birth_date=date(1995, 1, 1),
        )
        session.add(patient)
        await session.flush()
        session.add(
            Observation(
                tenant_id=tenant.id,
                patient_id=patient.id,
                status="final",
                code={"coding": [{"system": "http://loinc.org", "code": "3016-3"}], "text": "TSH"},
                subject={"reference": f"Patient/{patient.id}"},
                biomarker_id=bio.id,
                value_quantity={"value": 4.0, "unit": "mIU/L"},
                normalized_value=4.0,
                relative_score=0.375,
            )
        )
        await session.commit()
        tenant_id, patient_id, slug = tenant.id, patient.id, bio.slug

    async with AsyncSessionLocal() as db:
        trends = await get_biomarker_trends(
            tenant_id=str(tenant_id),
            patient_id=str(patient_id),
            period="all-time",
            db=db,
        )
    point = trends["biomarkers"][slug][0]
    assert point["reference_range_source"] == "stratified"
    assert (point["reference_range_min"], point["reference_range_max"]) == (0.4, 3.5)
    assert point["status"] == "High"
    assert point["relative_score"] == 1.0


@pytest.mark.asyncio
async def test_resolve_for_patient_uses_sex_at_birth_over_gender():
    from datetime import date

    from app.models.fhir import Patient
    from app.models.tenant_model import TenantModel

    async with AsyncSessionLocal() as session:
        tenant = TenantModel(name=f"t-{uuid.uuid4().hex[:6]}", slug=f"t-{uuid.uuid4().hex[:6]}")
        session.add(tenant)
        await session.flush()
        bio = await _seed_bio_with_sex_rows(session, tenant.id)
        patient = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name=[{"text": "Test"}],
            gender=Gender.MALE,
            sex_at_birth=Gender.FEMALE,
            birth_date=date(1995, 1, 1),
        )
        session.add(patient)
        await session.commit()

        res = await resolve_for_patient(session, bio, patient)
        assert (res.low, res.high) == (0.4, 3.5)
        assert res.source == "stratified"


@pytest.mark.asyncio
async def test_trends_resolve_unit_scoped_rows_against_the_normalized_unit():
    """A unit-scoped stratified row must match the unit trends compares in.

    The compared value is ``normalized_value`` (converted to the catalog's
    preferred unit), but trends used to pass the *raw* unit id, so a
    unit-scoped row matched in the observations API and not in trends — the
    same value then read Normal in one place and High in the other (BUG-015).
    """
    from datetime import date

    from app.models.biomarker_model import Unit
    from app.models.fhir import Observation, Patient
    from app.models.tenant_model import TenantModel
    from app.services.analytics import get_biomarker_trends

    async with AsyncSessionLocal() as session:
        tenant = TenantModel(name=f"t-{uuid.uuid4().hex[:6]}", slug=f"t-{uuid.uuid4().hex[:6]}")
        session.add(tenant)
        await session.flush()
        preferred = Unit(symbol=f"mgdl-{uuid.uuid4().hex[:5]}", name="mg/dL")
        raw = Unit(symbol=f"mmol-{uuid.uuid4().hex[:5]}", name="mmol/L")
        session.add_all([preferred, raw])
        await session.flush()
        bio = BiomarkerDefinition(
            id=uuid.uuid4(),
            slug=f"glu-{uuid.uuid4().hex[:6]}",
            name="Glucose",
            aliases=[],
            reference_range_min=0.4,
            reference_range_max=4.0,
            preferred_unit_id=preferred.id,
            tenant_id=tenant.id,
            scope="tenant",
        )
        session.add(bio)
        await session.flush()
        session.add(
            BiomarkerReferenceRange(
                biomarker_id=bio.id, unit_id=preferred.id, low=100.0, high=200.0
            )
        )
        patient = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name=[{"text": "Test"}],
            gender=Gender.MALE,
            birth_date=date(1995, 1, 1),
        )
        session.add(patient)
        await session.flush()
        session.add(
            Observation(
                tenant_id=tenant.id,
                patient_id=patient.id,
                status="final",
                code={
                    "coding": [{"system": "http://loinc.org", "code": "2339-0"}],
                    "text": "Glucose",
                },
                subject={"reference": f"Patient/{patient.id}"},
                biomarker_id=bio.id,
                value_quantity={"value": 150.0, "unit": preferred.symbol},
                normalized_value=150.0,
                raw_unit_id=raw.id,
            )
        )
        await session.commit()
        tenant_id, patient_id, slug = tenant.id, patient.id, bio.slug

    async with AsyncSessionLocal() as db:
        trends = await get_biomarker_trends(
            tenant_id=str(tenant_id), patient_id=str(patient_id), period="all-time", db=db
        )
    point = trends["biomarkers"][slug][0]
    assert point["reference_range_source"] == "stratified"
    assert (point["reference_range_min"], point["reference_range_max"]) == (100.0, 200.0)
    assert point["status"] == "Normal"


@pytest.mark.asyncio
async def test_trends_use_interpretation_when_the_range_has_no_bounds():
    """A text-only range must not force ``Normal``.

    ``referenceRange: [{text: ...}]`` can resolve to a range with no numeric
    bounds. ``range_status`` then has nothing to compare and returned Normal,
    while the UI falls back to the recorded interpretation — a High value
    could read Normal in trends.
    """
    from datetime import date

    from app.models.fhir import Observation, Patient
    from app.models.tenant_model import TenantModel
    from app.services.analytics import get_biomarker_trends

    async with AsyncSessionLocal() as session:
        tenant = TenantModel(name=f"t-{uuid.uuid4().hex[:6]}", slug=f"t-{uuid.uuid4().hex[:6]}")
        session.add(tenant)
        await session.flush()
        bio = BiomarkerDefinition(
            id=uuid.uuid4(),
            slug=f"lab-{uuid.uuid4().hex[:6]}",
            name="Lab Marker",
            aliases=[],
            reference_range_min=None,
            reference_range_max=None,
            tenant_id=tenant.id,
            scope="tenant",
        )
        session.add(bio)
        await session.flush()
        patient = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name=[{"text": "Test"}],
            gender=Gender.MALE,
            birth_date=date(1995, 1, 1),
        )
        session.add(patient)
        await session.flush()
        session.add(
            Observation(
                tenant_id=tenant.id,
                patient_id=patient.id,
                status="final",
                code={
                    "coding": [{"system": "http://loinc.org", "code": "9999-9"}],
                    "text": "Marker",
                },
                subject={"reference": f"Patient/{patient.id}"},
                biomarker_id=bio.id,
                value_quantity={"value": 42.0, "unit": "u"},
                normalized_value=42.0,
                lab_reference_range=[{"text": "target varies"}],
                interpretation=[
                    {
                        "coding": [
                            {
                                "system": (
                                    "http://terminology.hl7.org/CodeSystem/"
                                    "v3-ObservationInterpretation"
                                ),
                                "code": "H",
                            }
                        ]
                    }
                ],
            )
        )
        await session.commit()
        tenant_id, patient_id, slug = tenant.id, patient.id, bio.slug

    async with AsyncSessionLocal() as db:
        trends = await get_biomarker_trends(
            tenant_id=str(tenant_id), patient_id=str(patient_id), period="all-time", db=db
        )
    point = trends["biomarkers"][slug][0]
    assert point["reference_range_min"] is None
    assert point["reference_range_max"] is None
    assert point["reference_range_source"] == "lab"
    assert point["status"] == "High"
