"""Missed-dose escalation (W2.0c — plan W2.0.8 / W2.3.1 / H14).

Pins the escalation contract with a fake clock:

* one escalation per missed scheduled dose after the 60-minute grace;
* a second scheduler pass does not duplicate (dedupe key + sent marker);
* a PRN (``as_needed``) medication never escalates;
* a synced snooze restarts the grace window;
* the kill-switch off state sends nothing;
* a taken event answers the dose.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.enums import (
    NotificationType,
    TriggerType,
)
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Patient
from app.models.medication_dose_event import DoseEventStatus, MedicationDoseEvent
from app.models.notification import Notification, NotificationRecipient, NotificationTrigger
from app.models.tenant_model import TenantModel
from app.models.user_model import UserModel
from app.services.notifications.escalation_service import (
    GRACE,
    check_missed_doses,
    escalation_dedup_key,
    find_missed_doses,
    is_as_needed,
)

CLOCK = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


async def _seed(
    *,
    frequency: dict | None = None,
    last_triggered: datetime | None = None,
    with_owner: bool = True,
) -> dict:
    """Tenant + owner + patient + active medication + one reminder trigger."""
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    medication_id = uuid.uuid4()
    trigger_id = uuid.uuid4()
    scheduled_at = last_triggered or (CLOCK - GRACE - timedelta(minutes=30))

    async with AsyncSessionLocal() as db:
        db.add(
            TenantModel(id=tenant_id, name="Esc", slug=f"esc-{tenant_id.hex[:8]}")
        )
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"esc-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id if with_owner else None,
                name={"family": "Escalation", "given": ["Test"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            Medication(
                id=medication_id,
                tenant_id=tenant_id,
                patient_id=patient_id,
                code={"text": "Lisinopril"},
                frequency=frequency if frequency is not None else {"time_of_day": ["08:00"]},
            )
        )
        await db.flush()
        db.add(
            NotificationTrigger(
                id=trigger_id,
                tenant_id=tenant_id,
                patient_id=patient_id,
                notification_type=NotificationType.MEDICATION_REMINDER,
                trigger_type=TriggerType.RECURRING,
                config={"at": "08:00"},
                title="Time for your dose",
                enabled=True,
                reference_id=medication_id,
                last_triggered=scheduled_at,
                next_trigger=CLOCK + timedelta(days=1),
            )
        )
        await db.commit()

    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_id": patient_id,
        "medication_id": medication_id,
        "trigger_id": trigger_id,
        "scheduled_at": scheduled_at,
    }


async def _notifications(tenant_id, dedup_prefix: str = "medication:") -> list[Notification]:
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Notification).where(
                    Notification.tenant_id == tenant_id,
                    Notification.dedup_key.like(f"{dedup_prefix}%"),
                )
            )
        ).scalars()
        return list(rows)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_dedup_key_shape_and_length():
    med = uuid.uuid4()
    key = escalation_dedup_key(med, CLOCK)
    assert key == f"medication:{med}:20261210T120000Z"
    assert len(key) <= 64  # notifications.dedup_key is varchar(64)


def test_is_as_needed_reads_timing_jsonb():
    assert is_as_needed({"as_needed": True}) is True
    assert is_as_needed({"as_needed": False}) is False
    assert is_as_needed(None) is False
    assert is_as_needed({}) is False


# ---------------------------------------------------------------------------
# The escalation itself
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missed_dose_escalates_once_after_grace():
    ctx = await _seed()
    async with AsyncSessionLocal() as db:
        sent = await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"])

    assert len(sent) == 1
    row = sent[0]
    assert row.dedup_key == escalation_dedup_key(ctx["medication_id"], ctx["scheduled_at"])
    # One in-app record; no medication name in the push-visible body.
    assert "Lisinopril" not in (row.title or "")
    assert "Lisinopril" not in (row.body or "")
    assert row.payload["kind"] == "dose_escalation"

    async with AsyncSessionLocal() as db:
        owner_recipient = (
            await db.execute(
                select(func.count())
                .select_from(NotificationRecipient)
                .where(NotificationRecipient.notification_id == row.id)
            )
        ).scalar_one()
    assert owner_recipient == 1


@pytest.mark.asyncio
async def test_second_scheduler_pass_does_not_duplicate():
    ctx = await _seed()
    async with AsyncSessionLocal() as db:
        first = await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"])
    # A second beat a few minutes later: same occurrence, same dedupe key.
    async with AsyncSessionLocal() as db:
        second = await check_missed_doses(
            db, now=CLOCK + timedelta(minutes=5), tenant_id=ctx["tenant_id"]
        )

    assert len(first) == 1
    assert len(second) == 1  # emit returned the existing row, not a new one
    assert second[0].id == first[0].id

    rows = await _notifications(ctx["tenant_id"])
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_before_grace_nothing_is_sent():
    ctx = await _seed(last_triggered=CLOCK - GRACE + timedelta(minutes=1))
    async with AsyncSessionLocal() as db:
        assert await find_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_prn_medication_never_escalates():
    ctx = await _seed(frequency={"as_needed": True, "time_of_day": ["08:00"]})
    async with AsyncSessionLocal() as db:
        assert await find_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_taken_event_answers_the_dose():
    ctx = await _seed()
    async with AsyncSessionLocal() as db:
        db.add(
            MedicationDoseEvent(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_id"],
                medication_id=ctx["medication_id"],
                scheduled_at=ctx["scheduled_at"],
                status=DoseEventStatus.TAKEN,
                taken_at=ctx["scheduled_at"] + timedelta(minutes=3),
                client_uuid=f"outbox-{uuid.uuid4()}",
                source="app",
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_synced_snooze_restarts_the_grace_window():
    ctx = await _seed()
    snoozed_until = ctx["scheduled_at"] + timedelta(minutes=45)
    async with AsyncSessionLocal() as db:
        db.add(
            MedicationDoseEvent(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_id"],
                medication_id=ctx["medication_id"],
                scheduled_at=ctx["scheduled_at"],
                status=DoseEventStatus.SNOOZED,
                snoozed_until=snoozed_until,
                client_uuid=f"outbox-{uuid.uuid4()}",
                source="app",
            )
        )
        await db.commit()

    # The original deadline has passed, but the snooze pushes it out.
    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
        assert await _notifications(ctx["tenant_id"]) == []

    # Once snoozed_until + grace has elapsed the escalation fires — still once.
    later = snoozed_until + GRACE + timedelta(minutes=1)
    async with AsyncSessionLocal() as db:
        sent = await check_missed_doses(db, now=later, tenant_id=ctx["tenant_id"])
    assert len(sent) == 1
    assert sent[0].dedup_key == escalation_dedup_key(
        ctx["medication_id"], ctx["scheduled_at"]
    )


@pytest.mark.asyncio
async def test_unlinked_patient_is_not_escalated():
    ctx = await _seed(with_owner=False)
    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


# ---------------------------------------------------------------------------
# Kill-switch (W2.0.10)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_kill_switch_off_sends_nothing(monkeypatch):
    ctx = await _seed()
    monkeypatch.setattr(settings, "NOTIFICATION_ESCALATION_ENABLED", False)
    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_kill_switch_on_keeps_current_behaviour(monkeypatch):
    ctx = await _seed()
    monkeypatch.setattr(settings, "NOTIFICATION_ESCALATION_ENABLED", True)
    async with AsyncSessionLocal() as db:
        assert len(await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"])) == 1
    assert len(await _notifications(ctx["tenant_id"])) == 1
