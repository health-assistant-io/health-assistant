"""W1.0a — per-row ``external_id``, ``value_codeable_concept``, outcome report.

Pins the ``/sync`` wire half of the android-health-data plan:

* a replayed record carrying ``external_id`` dedupes, and a corrected
  ``external_id`` updates its row instead of appending — both BP rows and
  every sample of a series;
* a categorical record's ``value_codeable_concept`` reaches a STATE biomarker
  (which rejects ``value_string``);
* the response's ``rejected``/``mapping_gaps``/``possible_duplicates`` are
  ``{code, count}`` only — never a display, timestamp or patient id.
"""

from __future__ import annotations

import json
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge import provider as bridge_mod
from app.extensions.builtin.health_assistant_bridge.provider import (
    ClientRecord,
    HealthAssistantBridgeProvider,
    SyncPayload,
)
from app.models.fhir import Observation
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.integration.integration_ingest import (
    IngestReport,
    MappingGap,
    PossibleDuplicate,
)

BP_SYSTOLIC = "8480-6"
BP_DIASTOLIC = "8462-4"
HEART_RATE = "8867-4"


@pytest_asyncio.fixture
async def ctx():
    from app.models.fhir.patient import Patient

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="W1 Wire", slug=f"w1wire-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"w1wire-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Wire", "given": ["Identity"]},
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
                instance_name="w1-wire",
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


def _record(code: str, name: str, value: float, external_id: str, when: str) -> ClientRecord:
    return ClientRecord(
        type="quantitative",
        code=code,
        coding_system="loinc",
        name=name,
        value=value,
        unit="unit",
        timestamp=when,
        external_id=external_id,
    )


def _sync_payload(records: list[ClientRecord]) -> SyncPayload:
    return SyncPayload(client_version="1.0", source_system="test", records=records)


async def _run(provider, integration, records, builder):
    report = IngestReport()
    written = await provider._process_and_save_sync_data(
        integration, _sync_payload(records), builder, report=report
    )
    return written, report


async def _observation_count(integration) -> int:
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Observation).where(Observation.tenant_id == integration.tenant_id)
            )
        ).scalars()
        return len(list(rows))


async def _telemetry_count(integration) -> int:
    from app.models.telemetry_model import TelemetryDataModel

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(TelemetryDataModel).where(
                    TelemetryDataModel.tenant_id == integration.tenant_id
                )
            )
        ).scalars()
        return len(list(rows))


@pytest.mark.asyncio
async def test_blood_pressure_pair_has_independent_identity_and_replay_dedupes(ctx):
    provider = HealthAssistantBridgeProvider()
    builder = provider.create_observation_builder(ctx)
    when = "2026-12-01T09:00:00+00:00"
    records = [
        _record(BP_SYSTOLIC, "Systolic", 120.0, "bp-1:systolic", when),
        _record(BP_DIASTOLIC, "Diastolic", 80.0, "bp-1:diastolic", when),
    ]

    written, report = await _run(provider, ctx, records, builder)
    assert written == 2
    assert report.written == 2
    assert report.updated == 0 and report.deduped == 0
    assert await _observation_count(ctx) == 2, "a shared id would collapse the pair to one row"

    written, replay = await _run(provider, ctx, records, builder)
    assert written == 0
    assert replay.written == 0
    assert replay.updated + replay.deduped == 2
    assert await _observation_count(ctx) == 2


@pytest.mark.asyncio
async def test_heart_rate_series_three_samples_distinct_ids_replay_dedupes(ctx):
    provider = HealthAssistantBridgeProvider()
    builder = provider.create_observation_builder(ctx)
    records = [
        _record(HEART_RATE, "Heart Rate", 70.0 + i, f"hr-1:{i}", f"2026-12-02T09:0{i}:00+00:00")
        for i in range(3)
    ]

    written, report = await _run(provider, ctx, records, builder)
    assert written == 3
    assert report.written == 3

    written, replay = await _run(provider, ctx, records, builder)
    assert written == 0
    assert replay.written == 0
    assert replay.updated + replay.deduped == 3
    assert await _telemetry_count(ctx) == 3


@pytest.mark.asyncio
async def test_categorical_value_codeable_concept_reaches_a_state_biomarker(ctx):
    from app.models.biomarker_model import (
        BiomarkerAllowedState,
        BiomarkerDefinition,
        BiomarkerState,
    )
    from app.models.enums import BiomarkerValueType, CatalogScope, CodingSystem

    marker = uuid.uuid4().hex[:8]
    code = f"TEST-{marker}"
    state_code = f"POS-{marker}"
    state_system = "urn:uuid:health-assistant:test-state"

    async with AsyncSessionLocal() as db:
        bio = BiomarkerDefinition(
            tenant_id=ctx.tenant_id,
            slug=f"w1-state-{marker}",
            code=code,
            coding_system=CodingSystem.CUSTOM,
            name="W1 State Marker",
            aliases=[],
            is_telemetry=False,
            value_type=BiomarkerValueType.STATE,
            scope=CatalogScope.TENANT,
        )
        state = BiomarkerState(
            slug=f"w1-state-{marker}",
            code=state_code,
            system=state_system,
            display="Positive",
        )
        db.add_all([bio, state])
        await db.flush()
        db.add(
            BiomarkerAllowedState(
                biomarker_id=bio.id, state_id=state.id, is_normal=False, sort_order=0
            )
        )
        await db.commit()
        bio_id, state_id = bio.id, state.id
    try:
        provider = HealthAssistantBridgeProvider()
        builder = provider.create_observation_builder(ctx)

        # Free-text categorical keeps the legacy value_string shape.
        parsed = provider._parse_records(
            [ClientRecord(type="categorical", name="Free text", value_string="see report")],
            builder,
            str(ctx.id),
            ctx.instance_name,
        )
        assert parsed[0].value_string == "see report"
        assert parsed[0].value_codeable_concept is None
        assert parsed[0].external_id is None

        record = ClientRecord(
            type="categorical",
            code=code,
            coding_system="custom",
            name="W1 State Marker",
            value_codeable_concept={
                "coding": [{"system": state_system, "code": state_code, "display": "Positive"}]
            },
            timestamp="2026-12-03T09:00:00+00:00",
            external_id="state-1:positive",
        )
        written, report = await _run(provider, ctx, [record], builder)
        assert written == 1
        assert report.rejected == 0

        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(
                    select(Observation).where(
                        Observation.tenant_id == ctx.tenant_id,
                        Observation.external_id == "state-1:positive",
                    )
                )
            ).scalar_one()
            assert row.biomarker_id == bio_id, "the coded value must land on the STATE biomarker"
            assert row.value_codeable_concept["coding"][0]["code"] == state_code
            assert row.value_string is None

    finally:
        # The STATE vocabulary is global and the seed export bundles every row:
        # leaving this test's custom system behind makes the seed pack invalid
        # for later tests (and breaks the seed idempotency count).
        from sqlalchemy import delete

        from app.models.biomarker_model import (
            BiomarkerAllowedState,
            BiomarkerDefinition,
            BiomarkerState,
        )

        async with AsyncSessionLocal() as db:
            await db.execute(
                delete(Observation).where(
                    Observation.tenant_id == ctx.tenant_id,
                    Observation.external_id == "state-1:positive",
                )
            )
            await db.execute(
                delete(BiomarkerAllowedState).where(BiomarkerAllowedState.biomarker_id == bio_id)
            )
            await db.execute(delete(BiomarkerDefinition).where(BiomarkerDefinition.id == bio_id))
            await db.execute(delete(BiomarkerState).where(BiomarkerState.id == state_id))
            await db.commit()


@pytest.mark.asyncio
async def test_bad_record_is_rejected_and_an_unmapped_row_is_a_gap(ctx, monkeypatch):
    import app.services.fhir.fhir_helpers as fhir_helpers

    async def _no_mapping(db, observations, **_kwargs):
        return {"mapped": 0, "dropped_invalid": 0}

    monkeypatch.setattr(
        "app.services.fhir.fhir_service.map_observations_to_biomarkers", _no_mapping
    )

    real_assert = fhir_helpers.assert_valid_fhir

    def _reject_bad_code(obs):
        if fhir_helpers._observation_code(obs) == "bad-1":
            raise fhir_helpers.FhirSerializationError("synthetic invalid row")
        return real_assert(obs)

    monkeypatch.setattr(fhir_helpers, "assert_valid_fhir", _reject_bad_code)

    provider = HealthAssistantBridgeProvider()
    builder = provider.create_observation_builder(ctx)
    records = [
        ClientRecord(type="quantitative", code="bad-1", name="No value", timestamp=None),
        _record("gap-1", "Unmapped", 1.0, "gap-1:a", "2026-12-04T09:00:00+00:00"),
    ]

    _written, report = await _run(provider, ctx, records, builder)
    outcome = bridge_mod._sync_outcome(report)

    assert outcome["rejected"] == [{"code": "bad-1", "count": 1}]
    assert outcome["mapping_gaps"] == [{"code": "gap-1", "count": 1}]


def test_outcome_payload_carries_only_code_and_count():
    report = IngestReport(
        rejected=2,
        rejections=[
            {"code": "8867-4", "reason": "FhirSerializationError"},
            {"code": "8867-4", "reason": "FhirSerializationError"},
        ],
        mapping_gaps=[MappingGap(code="2711-0", display="Serum iron", patient_id="patient-123")],
        possible_duplicates=[
            PossibleDuplicate(
                code="2093-3",
                display="Cholesterol",
                patient_id="patient-123",
                effective_datetime="2026-01-01T00:00:00+00:00",
            )
        ],
    )

    payload = {"success": True, "metrics_synced": 1, **bridge_mod._sync_outcome(report)}

    assert payload["rejected"] == [{"code": "8867-4", "count": 2}]
    assert payload["mapping_gaps"] == [{"code": "2711-0", "count": 1}]
    assert payload["possible_duplicates"] == [{"code": "2093-3", "count": 1}]

    blob = json.dumps(payload)
    for forbidden in ("Serum iron", "Cholesterol", "patient-123", "2026-01-01T00:00:00"):
        assert forbidden not in blob


def test_rejected_without_reason_entries_buckets_under_null():
    outcome = bridge_mod._sync_outcome(IngestReport(rejected=1, rejections=[]))
    assert outcome["rejected"] == [{"code": None, "count": 1}]
