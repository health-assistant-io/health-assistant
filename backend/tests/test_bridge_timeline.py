"""W3.0.6 — the merged, cursor-paginated bridge timeline.

Covers the merge across the five sources, newest-first ordering on equal
timestamps, cursor stability across an insert, the ``type`` / ``from`` / ``to``
filters, tenant/patient scoping (a foreign bound patient is a hidden 404), the
kill-switch, and the PHI-free log contract (a document filename and an
observation value never reach ``caplog``).
"""

import datetime
import logging
import uuid
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
)
from app.extensions.sdk import BridgeError
from app.models.clinical_event import ClinicalEvent, ClinicalEventOccurrence
from app.models.document_model import DocumentModel
from app.models.enums import ImmunizationStatus
from app.models.examination_model import ExaminationModel
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Observation, Patient
from app.models.fhir.vaccine import PatientImmunization
from app.models.medication_dose_event import DoseEventStatus, MedicationDoseEvent
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel


def _ts(day: int, hour: int = 9) -> datetime.datetime:
    return datetime.datetime(2026, 10, day, hour, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def _enable_timeline(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_TIMELINE_ENABLED", True)


def _post_request(payload: dict | None = None) -> AsyncMock:
    req = AsyncMock()
    req.json = AsyncMock(return_value=payload or {})
    req.query_params = {}
    return req


@pytest_asyncio.fixture
async def bridge_ctx():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_a = uuid.uuid4()
    patient_b = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Timeline", slug=f"tl-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"tl-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add_all(
            [
                Patient(
                    id=patient_a,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    name={"family": "A", "given": ["Bound"]},
                    gender="UNKNOWN",
                ),
                Patient(
                    id=patient_b,
                    tenant_id=tenant_id,
                    user_id=None,
                    name={"family": "B", "given": ["Other"]},
                    gender="UNKNOWN",
                ),
            ]
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                patient_id=patient_a,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_a": patient_a,
        "patient_b": patient_b,
        "integration": integration,
    }


async def _seed_observation(ctx, *, when, text="Serum Iron", value=62.0):
    async with AsyncSessionLocal() as db:
        db.add(
            Observation(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_a"],
                status="final",
                code={"text": text},
                subject={"reference": f"Patient/{ctx['patient_a']}"},
                effective_datetime=when,
                value_quantity={"value": value, "unit": "ug/dL"},
            )
        )
        await db.commit()


async def _seed_examination(ctx, *, when):
    async with AsyncSessionLocal() as db:
        db.add(
            ExaminationModel(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_a"],
                examination_date=when.date(),
            )
        )
        await db.commit()


async def _seed_document(ctx, *, when, filename="panel.pdf"):
    async with AsyncSessionLocal() as db:
        db.add(
            DocumentModel(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_a"],
                owner_id=ctx["owner_id"],
                filename=filename,
                file_path="/tmp/panel.pdf",
                created_at=when,
            )
        )
        await db.commit()


async def _seed_clinical_event(ctx, *, when, title="Migraine"):
    async with AsyncSessionLocal() as db:
        db.add(
            ClinicalEvent(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_a"],
                title=title,
                status="ACTIVE",
                onset_date=when,
            )
        )
        await db.commit()


async def _seed_dose(ctx, *, when):
    async with AsyncSessionLocal() as db:
        medication = Medication(
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_a"],
            code={"text": "Ferrous sulfate"},
        )
        db.add(medication)
        await db.flush()
        db.add(
            MedicationDoseEvent(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_a"],
                medication_id=medication.id,
                scheduled_at=when,
                status=DoseEventStatus.TAKEN,
                taken_at=when,
                client_uuid=f"dose-{uuid.uuid4().hex}",
            )
        )
        await db.commit()


async def _seed_vaccine(ctx, *, when, text="Influenza"):
    async with AsyncSessionLocal() as db:
        db.add(
            PatientImmunization(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_a"],
                status=ImmunizationStatus.COMPLETED,
                vaccine_code={"text": text},
                administered_at=when,
            )
        )
        await db.commit()


async def _seed_medication(ctx, *, start, end, text="Ferrous sulfate"):
    async with AsyncSessionLocal() as db:
        db.add(
            Medication(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_a"],
                code={"text": text},
                start_date=start,
                end_date=end,
            )
        )
        await db.commit()


async def _seed_occurrence(ctx, *, when, title="Migraine episode"):
    async with AsyncSessionLocal() as db:
        event = ClinicalEvent(
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_a"],
            title="Migraine",
            status="ACTIVE",
            onset_date=_ts(10),
        )
        db.add(event)
        await db.flush()
        db.add(
            ClinicalEventOccurrence(
                event_id=event.id,
                occurred_at=when,
                title=title,
                severity="moderate",
            )
        )
        await db.commit()


async def _timeline(ctx, payload=None):
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        integration=ctx["integration"],
        path="timeline",
        method="POST",
        request=_post_request(payload),
    )


_ALL_KINDS = {
    "observation",
    "examination",
    "document",
    "clinical_event",
    "clinical_event_occurrence",
    "medication_start",
    "medication_stop",
    "vaccine",
    "dose",
}


@pytest.mark.asyncio
async def test_timeline_merges_every_kind_newest_first_across_a_page(bridge_ctx):
    """One feed carries every source, correctly ordered and pageable.

    Seeds one of each kind on a distinct day, then pages across the middle of
    the feed: no row repeats or disappears at the cursor boundary.
    """
    await _seed_observation(bridge_ctx, when=_ts(1))
    await _seed_examination(bridge_ctx, when=_ts(2))
    await _seed_document(bridge_ctx, when=_ts(3))
    await _seed_clinical_event(bridge_ctx, when=_ts(4))
    await _seed_dose(bridge_ctx, when=_ts(5))
    await _seed_vaccine(bridge_ctx, when=_ts(6))
    await _seed_medication(
        bridge_ctx,
        start=_ts(7).date(),
        end=_ts(8).date(),
    )
    await _seed_occurrence(bridge_ctx, when=_ts(9))

    first = await _timeline(bridge_ctx, {"limit": "4"})
    second = await _timeline(bridge_ctx, {"limit": "6", "cursor": first["cursor"]})

    items = first["data"] + second["data"]
    assert len(first["data"]) == 4
    assert len(second["data"]) == 6
    assert {item["type"] for item in items} == _ALL_KINDS
    # The occurrence's parent event is a real clinical event, so it is in the
    # feed too: 9 seeded kinds + that parent = 10 items.
    assert len(items) == 10

    dates = [item["date"] for item in items]
    assert dates == sorted(dates, reverse=True)
    assert len(dates) == len(set(dates))


@pytest.mark.asyncio
async def test_timeline_orders_equal_timestamps_stably(bridge_ctx):
    same = _ts(7)
    await _seed_observation(bridge_ctx, when=same)
    await _seed_document(bridge_ctx, when=same)
    await _seed_clinical_event(bridge_ctx, when=same)

    first = await _timeline(bridge_ctx)
    second = await _timeline(bridge_ctx)

    assert [i["id"] for i in first["data"]] == [i["id"] for i in second["data"]]


@pytest.mark.asyncio
async def test_timeline_cursor_is_stable_across_an_insert(bridge_ctx):
    await _seed_observation(bridge_ctx, when=_ts(4), text="four")
    await _seed_observation(bridge_ctx, when=_ts(3), text="three")
    await _seed_observation(bridge_ctx, when=_ts(2), text="two")
    await _seed_observation(bridge_ctx, when=_ts(1), text="one")

    page1 = await _timeline(bridge_ctx, {"limit": "2"})
    assert [i["title"] for i in page1["data"]] == ["four", "three"]
    assert page1["cursor"]

    # A row inserted between pages sorts *before* the cursor: page 2 must not
    # shift, duplicate, or skip the original rows.
    await _seed_observation(bridge_ctx, when=_ts(5), text="inserted")

    page2 = await _timeline(bridge_ctx, {"limit": "2", "cursor": page1["cursor"]})
    assert [i["title"] for i in page2["data"]] == ["two", "one"]
    ids = [i["id"] for i in page1["data"]] + [i["id"] for i in page2["data"]]
    assert len(ids) == len(set(ids))
    assert "inserted" not in [i["title"] for i in page2["data"]]


@pytest.mark.asyncio
async def test_timeline_type_filter(bridge_ctx):
    await _seed_observation(bridge_ctx, when=_ts(1))
    await _seed_document(bridge_ctx, when=_ts(2))

    result = await _timeline(bridge_ctx, {"type": "document"})

    assert [item["type"] for item in result["data"]] == ["document"]


@pytest.mark.asyncio
async def test_timeline_medication_filter_covers_start_and_stop(bridge_ctx):
    await _seed_medication(
        bridge_ctx,
        start=_ts(2).date(),
        end=_ts(3).date(),
    )

    result = await _timeline(bridge_ctx, {"type": "medication"})

    assert {item["type"] for item in result["data"]} == {
        "medication_start",
        "medication_stop",
    }


@pytest.mark.asyncio
async def test_timeline_from_to_filter(bridge_ctx):
    await _seed_observation(bridge_ctx, when=_ts(1), text="before")
    await _seed_observation(bridge_ctx, when=_ts(3), text="inside")
    await _seed_observation(bridge_ctx, when=_ts(5), text="after")

    result = await _timeline(
        bridge_ctx,
        {
            "from": _ts(2).isoformat(),
            "to": _ts(4).isoformat(),
        },
    )

    assert [item["title"] for item in result["data"]] == ["inside"]


@pytest.mark.asyncio
async def test_timeline_unknown_cursor_is_400(bridge_ctx):
    await _seed_observation(bridge_ctx, when=_ts(1))
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="timeline",
            method="POST",
            request=_post_request({"cursor": "not-a-cursor"}),
        )
    assert (exc.value.status_code, exc.value.code) == (400, "validation")


@pytest.mark.asyncio
async def test_timeline_foreign_patient_is_404(bridge_ctx):
    from app.core.errors import NotFoundError

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(
                select(UserIntegration).where(
                    UserIntegration.id == bridge_ctx["integration"].id
                )
            )
        ).scalar_one()
        integration.patient_id = bridge_ctx["patient_b"]
        await db.commit()
        await db.refresh(integration)

    provider = HealthAssistantBridgeProvider()
    with pytest.raises(NotFoundError) as exc:
        await provider.handle_api_request(
            integration=integration,
            path="timeline",
            method="POST",
            request=_post_request(),
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_timeline_flag_off_404(bridge_ctx, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_TIMELINE_ENABLED", False)
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="timeline",
            method="POST",
            request=_post_request(),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_timeline_logs_no_filename_or_observation_value(bridge_ctx, caplog):
    caplog.set_level(logging.DEBUG)
    filename = f"zebra-{uuid.uuid4().hex}.pdf"
    marker = f"value-{uuid.uuid4().hex}"
    await _seed_document(bridge_ctx, when=_ts(2), filename=filename)
    await _seed_observation(bridge_ctx, when=_ts(1), text=marker, value=123.4)

    caplog.clear()
    result = await _timeline(bridge_ctx)
    titles = [item["title"] for item in result["data"]]
    assert filename in titles and marker in titles

    assert filename not in caplog.text
    assert marker not in caplog.text
