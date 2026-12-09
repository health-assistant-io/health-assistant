"""BUG-003 regression: the extraction catalog is tenant-scoped.

Pre-fix contract: ``get_clinical_context`` and ``persist_results`` selected
every ``BiomarkerDefinition`` and ``MedicationCatalog`` row with no tenant
filter. Another tenant's names and aliases could reach the model prompt, and a
foreign slug/name could win the bind when the extraction was persisted.

Post-fix contract pinned here:
1. The prompt catalog contains the current tenant's rows plus global rows and
   never a foreign tenant's row.
2. ``persist_results`` resolves a suggested slug/name only against the current
   tenant's catalog plus global rows, so a foreign catalog row never binds.
"""

import uuid
from datetime import date
from types import SimpleNamespace

from sqlalchemy import select

from app.ai.pipeline.persistence import persist_results
from app.ai.pipeline.service import MedicalProcessingService
from app.ai.schemas.nlp import KnownBiomarkerExtract
from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, CodingSystem
from app.models.examination_model import ExaminationModel
from app.models.fhir.medication import Medication, MedicationCatalog
from app.models.fhir.patient import Observation, Patient
from app.models.tenant_model import TenantModel


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


async def _tenant(session, name: str) -> TenantModel:
    tenant = TenantModel(id=uuid.uuid4(), name=name, slug=_unique(name.lower()))
    session.add(tenant)
    await session.flush()
    return tenant


def _biomarker(tenant_id, slug: str, name: str) -> BiomarkerDefinition:
    return BiomarkerDefinition(
        slug=slug,
        name=name,
        aliases=[],
        coding_system=CodingSystem.LOINC,
        scope=CatalogScope.TENANT if tenant_id else CatalogScope.SYSTEM,
        tenant_id=tenant_id,
    )


def _medication(tenant_id, name: str) -> MedicationCatalog:
    return MedicationCatalog(
        name=name,
        scope=CatalogScope.TENANT if tenant_id else CatalogScope.SYSTEM,
        tenant_id=tenant_id,
    )


def _parsed(known_biomarkers=(), known_medications=()):
    return SimpleNamespace(
        known_biomarkers=list(known_biomarkers),
        unknown_biomarkers=[],
        known_medications=list(known_medications),
        unknown_medications=[],
    )


async def test_prompt_catalog_never_contains_another_tenant():
    async with AsyncSessionLocal() as session:
        tenant_a = await _tenant(session, "PromptA")
        tenant_b = await _tenant(session, "PromptB")

        own_bio = _biomarker(tenant_a.id, _unique("own-bio"), "Own Biomarker A")
        foreign_bio = _biomarker(tenant_b.id, _unique("foreign-bio"), "Foreign Biomarker B")
        global_bio = _biomarker(None, _unique("global-bio"), "Global Biomarker")
        own_med = _medication(tenant_a.id, "OwnDrugA")
        foreign_med = _medication(tenant_b.id, "ForeignDrugB")
        global_med = _medication(None, "GlobalDrug")
        session.add_all([own_bio, foreign_bio, global_bio, own_med, foreign_med, global_med])
        await session.commit()

        service = MedicalProcessingService(session)
        context = await service.get_clinical_context(
            SimpleNamespace(
                tenant_id=tenant_a.id,
                diagnoses=[],
                impressions="",
                medications=[],
                observations=[],
            )
        )

    bio_names = {entry["name"] for entry in context["biomarker_catalog"]}
    med_names = {entry["name"] for entry in context["medication_catalog"]}

    assert "Own Biomarker A" in bio_names
    assert "Global Biomarker" in bio_names
    assert "Foreign Biomarker B" not in bio_names, "foreign tenant name leaked into prompt"
    assert "OwnDrugA" in med_names
    assert "GlobalDrug" in med_names
    assert "ForeignDrugB" not in med_names, "foreign tenant name leaked into prompt"


async def test_persist_binds_only_the_current_tenant_catalog():
    async with AsyncSessionLocal() as session:
        tenant_a = await _tenant(session, "PersistA")
        tenant_b = await _tenant(session, "PersistB")
        patient = Patient(
            id=uuid.uuid4(),
            tenant_id=tenant_a.id,
            name={"family": "PersistA", "given": ["T"]},
            gender="UNKNOWN",
        )
        session.add(patient)
        await session.flush()
        exam = ExaminationModel(
            id=uuid.uuid4(),
            tenant_id=tenant_a.id,
            patient_id=patient.id,
            examination_date=date(2026, 12, 9),
        )
        session.add(exam)

        own_bio = _biomarker(tenant_a.id, "own-glucose", "Own Glucose")
        foreign_bio = _biomarker(tenant_b.id, "foreign-glucose", "Foreign Glucose")
        own_med = _medication(tenant_a.id, "OwnDrug")
        foreign_med = _medication(tenant_b.id, "ForeignDrug")
        session.add_all([own_bio, foreign_bio, own_med, foreign_med])
        await session.commit()

        parsed = _parsed(
            known_biomarkers=[
                KnownBiomarkerExtract(
                    name="Own Glucose",
                    matched_slug="own-glucose",
                    value=5.0,
                    unit_symbol="mg/dL-b003",
                ),
                KnownBiomarkerExtract(
                    name="Foreign Glucose",
                    matched_slug="foreign-glucose",
                    value=6.0,
                    unit_symbol="mg/dL-b003",
                ),
            ],
            known_medications=[
                SimpleNamespace(name="OwnDrug", dosage="1 tab", reason=None),
                SimpleNamespace(name="ForeignDrug", dosage="1 tab", reason=None),
            ],
        )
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

    by_text = {obs.code["text"]: obs for obs in observations}
    assert by_text["Own Glucose"].biomarker_id == own_bio.id
    assert by_text["Foreign Glucose"].biomarker_id is None, (
        "a foreign tenant's catalog row bound to an observation (BUG-003)"
    )
    assert by_text["Foreign Glucose"].biomarker_id != foreign_bio.id

    med_by_text = {med.code["text"]: med for med in medications}
    assert med_by_text["OwnDrug"].code["catalog_id"] == str(own_med.id)
    assert med_by_text["ForeignDrug"].code["catalog_id"] is None, (
        "a foreign tenant's medication catalog row bound to a medication (BUG-003)"
    )
