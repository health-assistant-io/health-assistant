"""BUG-007 regression: re-extraction preserves user corrections.

Pre-fix contract: ``persist_results`` deleted every observation and medication
attached to the examination and recreated them from the model output, so a
user's manual correction was lost and a rejected suggestion came back.

Post-fix contract pinned here:
1. A ``manual`` observation keeps its id and value across a full re-extraction.
2. A ``rejected`` observation is kept and the same biomarker is not suggested
   again (no duplicate AI row).
3. A ``verified`` row is likewise preserved.
4. Only ``ai`` rows are replaced; the fresh extraction value lands on the model
   row.
5. Medications follow the same merge (manual kept, model row replaced).
"""

import uuid
from datetime import date

from sqlalchemy import select

from app.ai.pipeline.persistence import persist_results
from app.ai.schemas.nlp import KnownBiomarkerExtract
from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, CodingSystem, ExtractionOrigin, MedicationStatus
from app.models.examination_model import ExaminationModel
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Observation, Patient
from app.models.tenant_model import TenantModel


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _observation(exam, patient_id, biomarker_id, text, origin, value):
    return Observation(
        tenant_id=exam.tenant_id,
        patient_id=patient_id,
        examination_id=exam.id,
        status="final",
        origin=origin,
        code={"text": text},
        subject={"reference": f"Patient/{patient_id}"},
        value_quantity={"value": value, "unit": "mg/dL"},
        raw_value=value,
        biomarker_id=biomarker_id,
    )


def _medication(exam, patient_id, text, origin):
    return Medication(
        tenant_id=exam.tenant_id,
        patient_id=patient_id,
        examination_id=exam.id,
        status=MedicationStatus.ACTIVE,
        origin=origin,
        code={"text": text},
        subject={"reference": f"Patient/{patient_id}"},
    )


async def test_reextraction_preserves_manual_and_rejected_rows():
    async with AsyncSessionLocal() as session:
        tenant = TenantModel(id=uuid.uuid4(), name="ReExtract", slug=_unique("reextract"))
        session.add(tenant)
        await session.flush()
        patient = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name={"family": "ReExtract", "given": ["T"]},
            gender="UNKNOWN",
        )
        session.add(patient)
        await session.flush()
        exam = ExaminationModel(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            patient_id=patient.id,
            examination_date=date(2026, 12, 9),
        )
        session.add(exam)
        await session.flush()

        def _bio(slug):
            return BiomarkerDefinition(
                slug=slug,
                name=slug,
                aliases=[],
                coding_system=CodingSystem.LOINC,
                scope=CatalogScope.TENANT,
                tenant_id=tenant.id,
            )

        bio_manual = _bio(_unique("manual"))
        bio_rejected = _bio(_unique("rejected"))
        bio_verified = _bio(_unique("verified"))
        bio_model = _bio(_unique("model"))
        session.add_all([bio_manual, bio_rejected, bio_verified, bio_model])
        await session.flush()

        manual_obs = _observation(
            exam, patient.id, bio_manual.id, "Manual Bio", ExtractionOrigin.MANUAL, 9.9
        )
        rejected_obs = _observation(
            exam, patient.id, bio_rejected.id, "Rejected Bio", ExtractionOrigin.REJECTED, 3.3
        )
        verified_obs = _observation(
            exam, patient.id, bio_verified.id, "Verified Bio", ExtractionOrigin.VERIFIED, 2.2
        )
        model_obs = _observation(
            exam, patient.id, bio_model.id, "Model Bio", ExtractionOrigin.AI, 1.0
        )
        manual_med = _medication(exam, patient.id, "ManualDrug", ExtractionOrigin.MANUAL)
        model_med = _medication(exam, patient.id, "ModelDrug", ExtractionOrigin.AI)
        session.add_all([manual_obs, rejected_obs, verified_obs, model_obs, manual_med, model_med])
        await session.commit()

        parsed = type(
            "Parsed",
            (),
            {
                "known_biomarkers": [
                    KnownBiomarkerExtract(
                        name="Manual Bio",
                        matched_slug=bio_manual.slug,
                        value=5.0,
                        unit_symbol="mg/dL-b007",
                    ),
                    KnownBiomarkerExtract(
                        name="Rejected Bio",
                        matched_slug=bio_rejected.slug,
                        value=4.0,
                        unit_symbol="mg/dL-b007",
                    ),
                    KnownBiomarkerExtract(
                        name="Verified Bio",
                        matched_slug=bio_verified.slug,
                        value=6.0,
                        unit_symbol="mg/dL-b007",
                    ),
                    KnownBiomarkerExtract(
                        name="Model Bio",
                        matched_slug=bio_model.slug,
                        value=7.0,
                        unit_symbol="mg/dL-b007",
                    ),
                ],
                "unknown_biomarkers": [],
                "known_medications": [
                    type("Med", (), {"name": "ManualDrug", "dosage": "1 tab", "reason": None})(),
                    type("Med", (), {"name": "ModelDrug", "dosage": "1 tab", "reason": None})(),
                ],
                "unknown_medications": [],
            },
        )()

        await persist_results(session, exam, parsed, [], {}, {})
        await session.commit()

        observations = (
            (
                await session.execute(
                    select(Observation).where(Observation.examination_id == exam.id)
                )
            )
            .scalars()
            .all()
        )
        medications = (
            (await session.execute(select(Medication).where(Medication.examination_id == exam.id)))
            .scalars()
            .all()
        )

    obs_by_bio: dict[uuid.UUID, list[Observation]] = {}
    for obs in observations:
        obs_by_bio.setdefault(obs.biomarker_id, []).append(obs)

    assert manual_obs.id in {obs.id for obs in obs_by_bio[bio_manual.id]}
    kept_manual = next(obs for obs in obs_by_bio[bio_manual.id] if obs.id == manual_obs.id)
    assert kept_manual.raw_value == 9.9, "the manual correction was overwritten"
    assert kept_manual.origin == ExtractionOrigin.MANUAL
    assert len(obs_by_bio[bio_manual.id]) == 1, "the manual row was duplicated"

    assert len(obs_by_bio[bio_rejected.id]) == 1
    assert obs_by_bio[bio_rejected.id][0].id == rejected_obs.id
    assert obs_by_bio[bio_rejected.id][0].origin == ExtractionOrigin.REJECTED

    assert len(obs_by_bio[bio_verified.id]) == 1
    assert obs_by_bio[bio_verified.id][0].id == verified_obs.id
    assert obs_by_bio[bio_verified.id][0].origin == ExtractionOrigin.VERIFIED

    assert len(obs_by_bio[bio_model.id]) == 1, "the model row was not replaced cleanly"
    assert obs_by_bio[bio_model.id][0].id != model_obs.id
    assert obs_by_bio[bio_model.id][0].origin == ExtractionOrigin.AI
    assert obs_by_bio[bio_model.id][0].raw_value == 7.0

    meds_by_text: dict[str, list[Medication]] = {}
    for med in medications:
        meds_by_text.setdefault(med.code["text"], []).append(med)

    assert len(meds_by_text["ManualDrug"]) == 1
    assert meds_by_text["ManualDrug"][0].id == manual_med.id
    assert meds_by_text["ManualDrug"][0].origin == ExtractionOrigin.MANUAL
    assert len(meds_by_text["ModelDrug"]) == 1
    assert meds_by_text["ModelDrug"][0].id != model_med.id
    assert meds_by_text["ModelDrug"][0].origin == ExtractionOrigin.AI
