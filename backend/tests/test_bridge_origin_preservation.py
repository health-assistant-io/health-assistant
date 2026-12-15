"""BUG-007 regression: bridge-supplied examination records survive re-extraction.

Pre-fix contract: ``_parse_records`` built ``ObservationCreate`` rows from
``client_exam.records`` that carried the model default ``origin = ai``. A later
re-extraction of that examination therefore deleted the client's own records
(``persist_results`` replaces only ``ai`` rows).

Post-fix contract pinned here: the bridge stamps ``ExtractionOrigin.MANUAL`` on
the persisted examination-record rows, so a full re-extraction preserves the
client record while genuinely AI-extracted rows are still replaced.
"""

import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.ai.pipeline.persistence import persist_results
from app.ai.schemas.nlp import KnownBiomarkerExtract
from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
    SyncPayload,
)
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, CodingSystem, ExtractionOrigin
from app.models.examination_model import ExaminationModel
from app.models.fhir.patient import Observation, Patient
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


@pytest_asyncio.fixture
async def bridge_ctx():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Bridge Origin", slug=_unique("bridge-origin")))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"bo-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Origin", "given": ["T"]},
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
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
            )
        )
        client_bio = BiomarkerDefinition(
            slug=_unique("client-marker"),
            name="Client Marker",
            aliases=[],
            coding_system=CodingSystem.LOINC,
            scope=CatalogScope.TENANT,
            tenant_id=tenant_id,
        )
        model_bio = BiomarkerDefinition(
            slug=_unique("model-marker"),
            name="Model Marker",
            aliases=[],
            coding_system=CodingSystem.LOINC,
            scope=CatalogScope.TENANT,
            tenant_id=tenant_id,
        )
        db.add_all([client_bio, model_bio])
        await db.commit()
        return {
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "integration_id": integration_id,
            "client_bio": client_bio,
            "model_bio": model_bio,
        }


@pytest.mark.asyncio
async def test_bridge_record_survives_reextraction(bridge_ctx):
    tenant_id = bridge_ctx["tenant_id"]
    patient_id = bridge_ctx["patient_id"]
    client_bio = bridge_ctx["client_bio"]
    model_bio = bridge_ctx["model_bio"]
    exam_external_id = f"bridge-exam-{uuid.uuid4().hex[:10]}"

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(
                select(UserIntegration).where(
                    UserIntegration.id == bridge_ctx["integration_id"]
                )
            )
        ).scalar_one()

    provider = HealthAssistantBridgeProvider()
    builder = provider.create_observation_builder(integration)
    payload = SyncPayload(
        client_version="1.0",
        source_system="test",
        examinations=[
            {
                "id": exam_external_id,
                "date": "2026-12-09T10:00:00Z",
                "records": [
                    {
                        "type": "quantitative",
                        "name": "Client Marker",
                        "biomarker_id": str(client_bio.id),
                        "code": "9999-9",
                        "coding_system": "custom",
                        "value": 42.0,
                        "unit": "mg/dL",
                        "timestamp": "2026-12-09T10:00:00Z",
                    }
                ],
            }
        ],
    )

    written = await provider._process_and_save_sync_data(integration, payload, builder)
    assert written == 1

    async with AsyncSessionLocal() as db:
        exam = (
            await db.execute(
                select(ExaminationModel).where(
                    ExaminationModel.tenant_id == tenant_id,
                    ExaminationModel.external_id == exam_external_id,
                )
            )
        ).scalar_one()
        client_rows = (
            (
                await db.execute(
                    select(Observation).where(Observation.examination_id == exam.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(client_rows) == 1
        client_obs = client_rows[0]
        client_obs_id = client_obs.id
        assert client_obs.origin == ExtractionOrigin.MANUAL, (
            "the bridge stored the client record with the AI default — a "
            "re-extraction would delete it (BUG-007)"
        )
        assert client_obs.raw_value == 42.0

        # Seed a genuine AI row from an earlier extraction pass.
        ai_obs = Observation(
            tenant_id=tenant_id,
            patient_id=patient_id,
            examination_id=exam.id,
            status="final",
            origin=ExtractionOrigin.AI,
            code={"text": "Model Marker"},
            subject={"reference": f"Patient/{patient_id}"},
            value_quantity={"value": 1.0, "unit": "mg/dL"},
            raw_value=1.0,
            biomarker_id=model_bio.id,
        )
        db.add(ai_obs)
        await db.commit()
        ai_obs_id = ai_obs.id

        parsed = SimpleNamespace(
            known_biomarkers=[
                KnownBiomarkerExtract(
                    name="Client Marker",
                    matched_slug=client_bio.slug,
                    value=7.0,
                    unit_symbol="mg/dL-b007b",
                ),
                KnownBiomarkerExtract(
                    name="Model Marker",
                    matched_slug=model_bio.slug,
                    value=8.0,
                    unit_symbol="mg/dL-b007b",
                ),
            ],
            unknown_biomarkers=[],
            known_medications=[],
            unknown_medications=[],
        )
        await persist_results(db, exam, parsed, [], {}, {})
        await db.commit()

        rows = (
            (
                await db.execute(
                    select(Observation).where(Observation.examination_id == exam.id)
                )
            )
            .scalars()
            .all()
        )

    by_bio: dict[uuid.UUID, list[Observation]] = {}
    for obs in rows:
        by_bio.setdefault(obs.biomarker_id, []).append(obs)

    assert client_obs_id in {obs.id for obs in by_bio[client_bio.id]}, (
        "re-extraction deleted the bridge-supplied client record (BUG-007)"
    )
    kept_client = next(obs for obs in by_bio[client_bio.id] if obs.id == client_obs_id)
    assert kept_client.origin == ExtractionOrigin.MANUAL
    assert kept_client.raw_value == 42.0, "re-extraction overwrote the client value"
    assert len(by_bio[client_bio.id]) == 1, "the client record was duplicated by AI"

    assert len(by_bio[model_bio.id]) == 1, "the AI row was not replaced cleanly"
    assert by_bio[model_bio.id][0].id != ai_obs_id, "a genuine AI row must still be replaced"
    assert by_bio[model_bio.id][0].origin == ExtractionOrigin.AI
    assert by_bio[model_bio.id][0].raw_value == 8.0
