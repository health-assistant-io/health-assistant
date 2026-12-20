"""Unit normalization at the observation write chokepoint (BUG-008).

The defect: the SDK set ``normalized_value = raw_value`` and the conversion table
covered only temperature, mass/length and glucose, so ``g/L`` versus ``g/dL``
charted as a factor of ten; OCR normalized the value but never the printed
range. The fix has one table (``app.services.biomarkers.unit_conversion``) and
one write chokepoint (``app.services.biomarkers.observation_normalizer``).

Pinned here:

1. the declared lab conversions — ``g/L`` ↔ ``g/dL``, per-analyte ``mg/dL`` ↔
   ``mmol/L``, ``µg/mL`` ↔ ``nmol/L``, ``mIU/L`` ↔ ``µIU/mL``;
2. the value AND the printed range are converted with the same factor;
3. no declared conversion → the row keeps its printed unit, is marked
   ``unit_unconverted`` in ``meta_data`` and is not scored;
4. a mixed-unit OCR document produces one normalized value + range per result;
5. the inbound funnel (``map_observations_to_biomarkers``) normalizes before
   persistence and keeps the raw pair as provenance.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from app.ai.pipeline.persistence import save_observation
from app.ai.schemas.nlp import KnownBiomarkerExtract
from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition, Unit
from app.models.enums import QuantityType
from app.models.fhir.patient import Observation, Patient
from app.models.tenant_model import TenantModel
from app.services.biomarkers.unit_conversion import (
    UNIT_UNCONVERTED,
    normalize_measurement,
)
from app.services.fhir.fhir_service import create_observation, map_observations_to_biomarkers

# ---------------------------------------------------------------------------
# 1. The declared conversion table
# ---------------------------------------------------------------------------


def test_gl_to_gdl_and_back():
    """Hemoglobin 14.2 g/dL is 142 g/L — the x10 defect."""
    up = normalize_measurement(value=14.2, unit="g/dL", preferred_unit="g/L")
    assert up.converted is True
    assert up.reason is None
    assert up.value == pytest.approx(142.0)
    assert up.unit == "g/L"

    down = normalize_measurement(value=142.0, unit="g/L", preferred_unit="g/dL")
    assert down.value == pytest.approx(14.2)
    assert down.unit == "g/dL"


def test_cholesterol_mgdl_to_mmoll_uses_the_analyte_molar_mass():
    """200 mg/dL total cholesterol is 5.17 mmol/L (38.67 mg/dL per mmol/L)."""
    result = normalize_measurement(
        value=200.0,
        unit="mg/dL",
        preferred_unit="mmol/L",
        analyte="cholesterol-total",
    )
    assert result.converted is True
    assert result.value == pytest.approx(5.172, rel=1e-3)
    assert result.unit == "mmol/L"

    back = normalize_measurement(
        value=5.172,
        unit="mmol/L",
        preferred_unit="mg/dL",
        analyte="cholesterol",
    )
    assert back.value == pytest.approx(200.0, rel=1e-3)


def test_glucose_keeps_its_exact_mass_molar_factor():
    """Glucose uses the 180.156 g/mol factor: 90 mg/dL ≈ 4.996 mmol/L (÷18.0156)."""
    result = normalize_measurement(
        value=90.0,
        unit="mg/dL",
        preferred_unit="mmol/L",
        analyte="glucose-fasting",
    )
    assert result.value == pytest.approx(90.0 / 18.0156, rel=1e-6)
    assert result.value == pytest.approx(4.996, rel=1e-3)


def test_ug_per_ml_to_nmol_per_l():
    """A µg/mL result converts to nmol/L through the analyte molar mass."""
    result = normalize_measurement(
        value=0.02,
        unit="µg/mL",
        preferred_unit="nmol/L",
        analyte="vitamin-d",
    )
    assert result.converted is True
    assert result.value == pytest.approx(49.92, rel=1e-3)

    back = normalize_measurement(
        value=49.92,
        unit="nmol/L",
        preferred_unit="µg/mL",
        analyte="vitamin-d",
    )
    assert back.value == pytest.approx(0.02, rel=1e-3)


def test_miu_per_l_and_micro_iu_per_ml_are_the_same_scale():
    assert normalize_measurement(
        value=2.5, unit="mIU/L", preferred_unit="µIU/mL"
    ).value == pytest.approx(2.5)
    assert normalize_measurement(
        value=2.5, unit="µIU/mL", preferred_unit="mIU/L"
    ).value == pytest.approx(2.5)


def test_range_is_converted_with_the_same_factor_as_the_value():
    result = normalize_measurement(
        value=14.2,
        unit="g/dL",
        preferred_unit="g/L",
        low=13.5,
        high=17.5,
    )
    assert result.value == pytest.approx(142.0)
    assert result.low == pytest.approx(135.0)
    assert result.high == pytest.approx(175.0)


def test_undeclared_pair_is_reported_not_guessed():
    result = normalize_measurement(value=5.0, unit="furlong/L", preferred_unit="g/L")
    assert result.converted is False
    assert result.value == 5.0
    assert result.reason == "conversion_undeclared"


def test_mass_to_molar_without_a_known_analyte_is_not_converted():
    result = normalize_measurement(value=100.0, unit="mg/dL", preferred_unit="mmol/L")
    assert result.converted is False
    assert result.reason == "analyte_unknown"


def test_missing_unit_is_flagged_when_the_catalog_declares_one():
    result = normalize_measurement(value=5.0, unit=None, preferred_unit="mg/dL")
    assert result.converted is False
    assert result.reason == "missing_unit"


def test_same_unit_needs_no_conversion():
    result = normalize_measurement(value=5.0, unit="mg/dl", preferred_unit="mg/dL")
    assert result.converted is False
    assert result.reason is None
    assert result.unit == "mg/dL"


# ---------------------------------------------------------------------------
# 2. OCR persistence calls the chokepoint
# ---------------------------------------------------------------------------


def _unit(unit_id, symbol):
    return SimpleNamespace(
        id=unit_id,
        symbol=symbol,
        conversion_multiplier=1.0,
        quantity_type=QuantityType.OTHER,
        name=symbol,
    )


def _biomarker(bio_id, slug, preferred_unit_id):
    return SimpleNamespace(
        id=bio_id,
        slug=slug,
        code=f"code-{bio_id}",
        name=slug,
        preferred_unit_id=preferred_unit_id,
        category=None,
        coding_system=None,
        class_concept=None,
    )


def _exam():
    return SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        patient_id=uuid.uuid4(),
        examination_date=None,
    )


def _extract(name, slug, value, unit, low=None, high=None, flag=None):
    return KnownBiomarkerExtract(
        name=name,
        matched_slug=slug,
        value=value,
        unit_symbol=unit,
        reference_range_min=low,
        reference_range_max=high,
        interpretation_flag=flag,
    )


def _added(db_mock) -> list[Observation]:
    return [call.args[0] for call in db_mock.add.call_args_list]


async def _save(b, target_bio, units):
    db = MagicMock()
    db.add = MagicMock()
    db.flush = AsyncMock()
    exam = _exam()
    await save_observation(
        db,
        b,
        target_bio=target_bio,
        units_by_symbol=units,
        exam=exam,
        patient_ref=f"Patient/{exam.patient_id}",
        effective_date=datetime.now(UTC),
    )
    added = _added(db)
    assert added, "save_observation did not add an Observation"
    return added[-1]


@pytest.mark.asyncio
async def test_bug008_ocr_gdl_hemoglobin_normalizes_value_and_printed_range():
    """A g/dL hemoglobin result lands in the g/L catalog with its range converted."""
    preferred_id = uuid.uuid4()
    units = {
        "g/l": _unit(preferred_id, "g/L"),
        "g/dl": _unit(uuid.uuid4(), "g/dL"),
    }
    obs = await _save(
        _extract("Hemoglobin", "hemoglobin", 14.2, "g/dL", low=13.5, high=17.5),
        _biomarker(uuid.uuid4(), "hemoglobin", preferred_id),
        units,
    )

    assert obs.normalized_value == pytest.approx(142.0)
    assert obs.value_quantity == {"value": pytest.approx(142.0), "unit": "g/L"}
    assert obs.raw_value == pytest.approx(14.2)
    assert obs.raw_unit_id is not None
    assert obs.lab_reference_range == {
        "min": pytest.approx(135.0),
        "max": pytest.approx(175.0),
    }
    assert obs.meta_data is None
    assert obs.relative_score is not None and 0.0 < obs.relative_score < 1.0


@pytest.mark.asyncio
async def test_bug008_ocr_cholesterol_mgdl_lands_in_mmoll():
    preferred_id = uuid.uuid4()
    units = {
        "mmol/l": _unit(preferred_id, "mmol/L"),
        "mg/dl": _unit(uuid.uuid4(), "mg/dL"),
    }
    obs = await _save(
        _extract("Cholesterol", "cholesterol-total", 200.0, "mg/dL", low=0.0, high=200.0),
        _biomarker(uuid.uuid4(), "cholesterol-total", preferred_id),
        units,
    )

    assert obs.normalized_value == pytest.approx(5.172, rel=1e-3)
    assert obs.value_quantity["unit"] == "mmol/L"
    assert obs.value_quantity["value"] == pytest.approx(5.172, rel=1e-3)
    assert obs.lab_reference_range["max"] == pytest.approx(5.172, rel=1e-3)


@pytest.mark.asyncio
async def test_bug008_ocr_tsh_miu_normalizes_against_micro_iu():
    preferred_id = uuid.uuid4()
    units = {
        "µiu/ml": _unit(preferred_id, "µIU/mL"),
        "miu/l": _unit(uuid.uuid4(), "mIU/L"),
    }
    obs = await _save(
        _extract("TSH", "tsh", 2.5, "mIU/L", low=0.4, high=4.0),
        _biomarker(uuid.uuid4(), "tsh", preferred_id),
        units,
    )

    assert obs.normalized_value == pytest.approx(2.5)
    assert obs.value_quantity["unit"] == "µIU/mL"


@pytest.mark.asyncio
async def test_bug008_unknown_unit_is_marked_and_not_scored():
    """No declared conversion → keep the printed unit, mark, never score."""
    preferred_id = uuid.uuid4()
    units = {
        "mg/dl": _unit(preferred_id, "mg/dL"),
        "furlong/l": _unit(uuid.uuid4(), "furlong/L"),
    }
    obs = await _save(
        _extract("Glucose", "glucose-fasting", 5.0, "furlong/L", low=1.0, high=10.0),
        _biomarker(uuid.uuid4(), "glucose-fasting", preferred_id),
        units,
    )

    assert obs.normalized_value is None
    assert obs.relative_score is None, "an unconverted unit is never scored"
    assert obs.value_quantity == {"value": 5.0, "unit": "furlong/L"}
    assert obs.meta_data[UNIT_UNCONVERTED] is True
    assert obs.meta_data["unit_unconverted_reason"] == "conversion_undeclared"
    assert obs.lab_reference_range == {"min": 1.0, "max": 10.0}


@pytest.mark.asyncio
async def test_bug008_mixed_unit_ocr_document_normalizes_each_result():
    """One document, two markers, two printed units → two normalized results."""
    hb_preferred = uuid.uuid4()
    chol_preferred = uuid.uuid4()
    units = {
        "g/l": _unit(hb_preferred, "g/L"),
        "g/dl": _unit(uuid.uuid4(), "g/dL"),
        "mmol/l": _unit(chol_preferred, "mmol/L"),
        "mg/dl": _unit(uuid.uuid4(), "mg/dL"),
    }

    db = MagicMock()
    db.add = MagicMock()
    db.flush = AsyncMock()
    exam = _exam()
    await save_observation(
        db,
        _extract("Hemoglobin", "hemoglobin", 14.2, "g/dL", low=13.5, high=17.5),
        _biomarker(uuid.uuid4(), "hemoglobin", hb_preferred),
        units,
        exam=exam,
        patient_ref=f"Patient/{exam.patient_id}",
        effective_date=datetime.now(UTC),
    )
    await save_observation(
        db,
        _extract("Cholesterol", "cholesterol-total", 200.0, "mg/dL", low=0.0, high=200.0),
        _biomarker(uuid.uuid4(), "cholesterol-total", chol_preferred),
        units,
        exam=exam,
        patient_ref=f"Patient/{exam.patient_id}",
        effective_date=datetime.now(UTC),
    )

    added = _added(db)
    assert len(added) == 2
    hemoglobin, cholesterol = added
    assert hemoglobin.value_quantity["unit"] == "g/L"
    assert hemoglobin.normalized_value == pytest.approx(142.0)
    assert hemoglobin.lab_reference_range == {
        "min": pytest.approx(135.0),
        "max": pytest.approx(175.0),
    }
    assert cholesterol.value_quantity["unit"] == "mmol/L"
    assert cholesterol.normalized_value == pytest.approx(5.172, rel=1e-3)
    assert cholesterol.lab_reference_range["max"] == pytest.approx(5.172, rel=1e-3)


# ---------------------------------------------------------------------------
# 3. The inbound funnel normalizes before persistence
# ---------------------------------------------------------------------------


async def _seed_patient() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    tenant_id, patient_id = uuid.uuid4(), uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Units T.", slug=f"units-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Test", "given": ["Units"]},
                gender="UNKNOWN",
            )
        )
        await db.commit()
    return tenant_id, patient_id, uuid.uuid4()


async def _get_or_create_unit(db, symbol: str, quantity_type: QuantityType) -> Unit:
    row = (await db.execute(select(Unit).where(Unit.symbol == symbol))).scalars().first()
    if row is None:
        row = Unit(symbol=symbol, name=symbol, quantity_type=quantity_type)
        db.add(row)
        await db.flush()
    return row


def _fhir_observation(tenant_id, patient_id, *, code, value, unit, low=None, high=None):
    lab_range = None
    if low is not None or high is not None:
        lab_range = {"min": low, "max": high}
    return Observation(
        tenant_id=tenant_id,
        patient_id=patient_id,
        status="final",
        code={"coding": [{"system": "http://loinc.org", "code": code}], "text": code},
        subject={"reference": f"Patient/{patient_id}"},
        effective_datetime=datetime(2026, 12, 9, 9, 0, tzinfo=UTC),
        value_quantity={"value": value, "unit": unit},
        lab_reference_range=lab_range,
    )


@pytest.mark.asyncio
async def test_bug008_funnel_converts_and_keeps_the_raw_pair():
    """map_observations_to_biomarkers is the one ingest chokepoint."""
    tenant_id, patient_id, bio_id = await _seed_patient()
    async with AsyncSessionLocal() as db:
        g_per_l = await _get_or_create_unit(db, "g/L", QuantityType.MASS_CONCENTRATION)
        await _get_or_create_unit(db, "g/dL", QuantityType.MASS_CONCENTRATION)
        code = f"9999{str(bio_id)[:4]}-8"
        db.add(
            BiomarkerDefinition(
                id=bio_id,
                slug=f"hemoglobin-c31-{str(bio_id)[:6]}",
                code=code,
                name=f"Hemoglobin C31 {str(bio_id)[:6]}",
                preferred_unit_id=g_per_l.id,
                tenant_id=None,
            )
        )
        await db.commit()

        obs = _fhir_observation(
            tenant_id,
            patient_id,
            code=code,
            value=14.2,
            unit="g/dL",
            low=13.5,
            high=17.5,
        )
        await map_observations_to_biomarkers(db, [obs])

        assert obs.biomarker_id == bio_id
        assert obs.normalized_value == pytest.approx(142.0)
        assert obs.value_quantity["unit"] == "g/L"
        assert obs.value_quantity["value"] == pytest.approx(142.0)
        assert obs.raw_value == pytest.approx(14.2)
        assert obs.raw_unit_id is not None
        raw_unit = await db.get(Unit, obs.raw_unit_id)
        assert raw_unit.symbol == "g/dL"
        assert obs.lab_reference_range == {
            "min": pytest.approx(135.0),
            "max": pytest.approx(175.0),
        }
        assert obs.meta_data is None

        db.add(obs)
        await db.commit()
        obs_id = obs.id

    async with AsyncSessionLocal() as db:
        stored = await db.get(Observation, obs_id)
        assert stored.normalized_value == pytest.approx(142.0)
        assert stored.value_quantity["unit"] == "g/L"
        assert stored.meta_data is None


@pytest.mark.asyncio
async def test_bug008_funnel_marks_an_undeclared_unit_and_leaves_it_unscored():
    tenant_id, patient_id, bio_id = await _seed_patient()
    async with AsyncSessionLocal() as db:
        mg_per_dl = await _get_or_create_unit(db, "mg/dL", QuantityType.MASS_CONCENTRATION)
        code = f"8888{str(bio_id)[:4]}-3"
        db.add(
            BiomarkerDefinition(
                id=bio_id,
                slug=f"glucose-c31-{str(bio_id)[:6]}",
                code=code,
                name=f"Glucose C31 {str(bio_id)[:6]}",
                preferred_unit_id=mg_per_dl.id,
                tenant_id=None,
            )
        )
        await db.commit()

        obs = _fhir_observation(tenant_id, patient_id, code=code, value=5.0, unit="furlong/L")
        await map_observations_to_biomarkers(db, [obs])
        await db.commit()

        assert obs.normalized_value is None
        assert obs.relative_score is None
        assert obs.value_quantity["unit"] == "furlong/L"
        assert obs.meta_data[UNIT_UNCONVERTED] is True


@pytest.mark.asyncio
async def test_bug008_manual_create_normalizes_to_the_catalog_unit():
    """Manual entry and accepted proposals share the same chokepoint."""
    tenant_id, patient_id, bio_id = await _seed_patient()
    async with AsyncSessionLocal() as db:
        g_per_l = await _get_or_create_unit(db, "g/L", QuantityType.MASS_CONCENTRATION)
        code = f"7777{str(bio_id)[:4]}-1"
        db.add(
            BiomarkerDefinition(
                id=bio_id,
                slug=f"hemoglobin-c31-{str(bio_id)[:6]}",
                code=code,
                name=f"Hemoglobin C31 {str(bio_id)[:6]}",
                preferred_unit_id=g_per_l.id,
                tenant_id=None,
            )
        )
        await db.commit()

    obs = await create_observation(
        {
            "code": {"coding": [{"system": "http://loinc.org", "code": code}]},
            "subject": {"reference": f"Patient/{patient_id}"},
            "value_quantity": {"value": 14.2, "unit": "g/dL"},
            "effective_datetime": "2026-12-09T09:00:00Z",
            "biomarker_id": str(bio_id),
        },
        tenant_id=str(tenant_id),
    )

    assert obs is not None
    assert obs.normalized_value == pytest.approx(142.0)
    assert obs.value_quantity["unit"] == "g/L"
    assert obs.raw_value == pytest.approx(14.2)
