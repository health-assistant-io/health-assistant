"""Medication reminder cadence (W2.0c review — real defect).

The scheduled trigger must follow the prescription's ``repeat.period`` /
``periodUnit``, not just ``timeOfDay``:

* ``1 per 2 days`` must not fire on the in-between day;
* ``1 per week`` fires once a week;
* ``2 per week`` without ``dayOfWeek`` creates no trigger (a wrong frequency
  is worse than none);
* ``2 per week`` with ``dayOfWeek`` expands the day list;
* hour/month periods create none; PRN creates none.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Patient
from app.models.notification import NotificationTrigger
from app.models.tenant_model import TenantModel
from app.services.notifications.medication_timing import Cadence, schedule_of
from app.services.notifications.notification_manager import NotificationManager


async def _seed_medical() -> dict:
    tenant_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    medication_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Cad", slug=f"cad-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Cadence"},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            Medication(
                id=medication_id,
                tenant_id=tenant_id,
                patient_id=patient_id,
                code={"text": "CadenceDrug"},
            )
        )
        await db.commit()
    return {
        "tenant_id": tenant_id,
        "patient_id": patient_id,
        "medication_id": medication_id,
    }


async def _sync(ctx: dict, timing: dict[str, Any]) -> list[NotificationTrigger]:
    await NotificationManager.sync_medication_triggers(
        patient_id=ctx["patient_id"],
        medication_id=ctx["medication_id"],
        medication_name="CadenceDrug",
        timing_data=timing,
        tenant_id=ctx["tenant_id"],
    )
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(NotificationTrigger).where(
                    NotificationTrigger.reference_id == ctx["medication_id"]
                )
            )
        ).scalars()
        return list(rows)


def _repeat(**overrides: Any) -> dict[str, Any]:
    repeat = {
        "frequency": 1,
        "period": 1,
        "periodUnit": "d",
        "timeOfDay": ["08:00"],
        "dayOfWeek": [],
    }
    repeat.update(overrides)
    return {"repeat": repeat}


# ---------------------------------------------------------------------------
# The cadence reader
# ---------------------------------------------------------------------------


def test_schedule_of_reads_the_prescription_period():
    assert schedule_of(_repeat(period=2, periodUnit="d")) == Cadence(
        kind="every_days", every_days=2
    )
    assert schedule_of(_repeat(period=1, periodUnit="wk")) == Cadence(
        kind="every_days", every_days=7
    )
    assert schedule_of(_repeat(dayOfWeek=["mon", "thu"])) == Cadence(
        kind="weekly_days", days=("mon", "thu")
    )


def test_schedule_of_refuses_cadences_it_cannot_express():
    assert schedule_of(_repeat(frequency=2, periodUnit="wk")).kind == "unsupported"
    assert schedule_of(_repeat(period=1, periodUnit="h")).kind == "unsupported"
    assert schedule_of(_repeat(period=1, periodUnit="mo")).kind == "unsupported"


# ---------------------------------------------------------------------------
# The trigger the scheduler actually creates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_per_two_days_does_not_fire_on_the_in_between_day():
    ctx = await _seed_medical()
    triggers = await _sync(ctx, _repeat(period=2, periodUnit="d"))
    assert len(triggers) == 1
    assert triggers[0].config["every_days"] == 2

    # Force it due, let the beat fire it, and read the next occurrence.
    async with AsyncSessionLocal() as db:
        trigger = await db.get(NotificationTrigger, triggers[0].id)
        trigger.next_trigger = datetime.now(UTC) - timedelta(minutes=1)
        await db.commit()
    await NotificationManager.process_due_triggers()

    async with AsyncSessionLocal() as db:
        trigger = await db.get(NotificationTrigger, triggers[0].id)
        next_local = trigger.next_trigger.astimezone(UTC)

    # Two days out (not tomorrow), at the prescribed wall clock.
    today = datetime.now(UTC).date()
    assert (next_local.date() - today).days == 2
    assert next_local.hour == 8


@pytest.mark.asyncio
async def test_one_per_week_fires_once():
    ctx = await _seed_medical()
    triggers = await _sync(ctx, _repeat(period=1, periodUnit="wk"))
    assert len(triggers) == 1
    assert triggers[0].config["every_days"] == 7

    async with AsyncSessionLocal() as db:
        trigger = await db.get(NotificationTrigger, triggers[0].id)
        trigger.next_trigger = datetime.now(UTC) - timedelta(minutes=1)
        await db.commit()
    await NotificationManager.process_due_triggers()

    async with AsyncSessionLocal() as db:
        trigger = await db.get(NotificationTrigger, triggers[0].id)
        next_local = trigger.next_trigger.astimezone(UTC)

    today = datetime.now(UTC).date()
    assert (next_local.date() - today).days == 7
    assert next_local.hour == 8


@pytest.mark.asyncio
async def test_two_per_week_without_day_of_week_creates_no_trigger(caplog):
    ctx = await _seed_medical()
    with caplog.at_level(logging.INFO):
        triggers = await _sync(ctx, _repeat(frequency=2, periodUnit="wk"))
    assert triggers == []
    assert any(
        "more than one dose per week" in record.getMessage() for record in caplog.records
    )


@pytest.mark.asyncio
async def test_two_per_week_with_day_of_week_expands_the_days():
    ctx = await _seed_medical()
    triggers = await _sync(ctx, _repeat(frequency=2, periodUnit="wk", dayOfWeek=["mon", "thu"]))
    assert len(triggers) == 1
    assert triggers[0].config["days"] == ["mon", "thu"]
    assert "every_days" not in triggers[0].config


@pytest.mark.asyncio
async def test_daily_prescription_stays_daily():
    ctx = await _seed_medical()
    triggers = await _sync(ctx, _repeat(period=1, periodUnit="d"))
    assert len(triggers) == 1
    assert "every_days" not in triggers[0].config
    assert triggers[0].config["days"] == []


@pytest.mark.asyncio
async def test_unsupported_period_units_create_no_trigger(caplog):
    ctx = await _seed_medical()
    with caplog.at_level(logging.INFO):
        hourly = await _sync(ctx, _repeat(period=1, periodUnit="h"))
        monthly = await _sync(ctx, _repeat(period=1, periodUnit="mo"))
    assert hourly == [] and monthly == []
    assert any("unsupported period unit" in record.getMessage() for record in caplog.records)
