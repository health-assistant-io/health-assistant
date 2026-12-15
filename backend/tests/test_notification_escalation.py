"""Missed-dose escalation (W2.0c — plan W2.0.8 / W2.3.1 / H14).

Pins the escalation contract with a fake clock:

* one escalation per missed scheduled dose after the 60-minute grace, keyed
  from the **scheduled occurrence** (not the fire stamp);
* a second — and a concurrent — scheduler pass does not duplicate;
* a PRN (``as_needed``) medication never escalates, and the flag survives the
  web write path it actually comes from;
* a synced snooze restarts the grace window; a skipped or late-recorded dose
  answers it;
* the trigger↔medication join is tenant-scoped;
* the kill-switch off state sends nothing.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.database import AsyncSessionLocal
from app.models.enums import MedicationStatus, NotificationType, TriggerType
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Patient
from app.models.medication_dose_event import DoseEventStatus, MedicationDoseEvent
from app.models.notification import (
    MobilePushTarget,
    Notification,
    NotificationRecipient,
    NotificationTrigger,
)
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.schemas.medication import (
    MedicationRecordCreate,
    MedicationRecordUpdate,
    MedicationTiming,
)
from app.schemas.user import TokenData
from app.services.clinical.medication_service import (
    add_patient_medication,
    update_patient_medication,
)
from app.services.notifications.escalation_service import (
    GRACE,
    check_missed_doses,
    escalation_dedup_key,
    find_missed_doses,
    is_as_needed,
    scheduled_occurrence,
)

CLOCK = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
# The occurrence the trigger's wall clock names on CLOCK's day.
OCCURRENCE = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)


def _scheduled_timing(times: list[str] | None = None) -> dict:
    """The exact shape the medication service stores for the web form."""
    return {"repeat": {"timeOfDay": times or ["08:00"], "dayOfWeek": []}}


def _prn_timing() -> dict:
    """What the service stores for a PRN medication (flag beside ``repeat``)."""
    timing = _scheduled_timing()
    timing["as_needed"] = True
    return timing


async def _seed(
    *,
    frequency: dict | None = None,
    last_triggered: datetime | None = None,
    with_owner: bool = True,
    medication_tenant: uuid.UUID | None = None,
    end_date: date | None = None,
    at_time: str = "08:00",
    device_timezone: str | None = None,
) -> dict:
    """Tenant + owner + patient + active medication + one reminder trigger.

    ``frequency`` is the stored column value (production shape). The trigger
    fires one minute after the wall-clock occurrence, as the beat does.
    ``device_timezone`` registers a confirmed, patient-bound push target that
    reports the app's IANA zone.
    """
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    medication_id = uuid.uuid4()
    trigger_id = uuid.uuid4()
    integration_id = uuid.uuid4() if device_timezone else None

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Esc", slug=f"esc-{tenant_id.hex[:8]}"))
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
                tenant_id=medication_tenant or tenant_id,
                patient_id=patient_id,
                code={"text": "Lisinopril"},
                frequency=frequency if frequency is not None else _scheduled_timing(),
                end_date=end_date,
            )
        )
        await db.flush()
        if integration_id is not None:
            db.add(
                UserIntegration(
                    id=integration_id,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    patient_id=patient_id,
                    provider="health_assistant_bridge",
                    status="ACTIVE",
                    user_config={},
                )
            )
            await db.flush()
            db.add(
                MobilePushTarget(
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    integration_id=integration_id,
                    device_id=f"esc-zone-{uuid.uuid4().hex[:8]}",
                    platform="unifiedpush",
                    endpoint_url="https://ntfy.example.test/zone",
                    is_active=True,
                    challenge_id=None,
                    reminders_enabled=True,
                    timezone=device_timezone,
                    last_seen_at=datetime.now(UTC),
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
                config={"at": at_time},
                title="Time for your dose",
                enabled=True,
                reference_id=medication_id,
                last_triggered=last_triggered or (OCCURRENCE + timedelta(minutes=1)),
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
    }


def _actor(ctx: dict) -> TokenData:
    return TokenData(
        user_id=ctx["owner_id"],
        tenant_id=ctx["tenant_id"],
        role="USER",
        sub=str(ctx["owner_id"]),
    )


async def _trigger_count(medication_id) -> int:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(
                select(func.count())
                .select_from(NotificationTrigger)
                .where(NotificationTrigger.reference_id == medication_id)
            )
        ).scalar_one()


async def _notifications(tenant_id) -> list[Notification]:
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Notification).where(
                    Notification.tenant_id == tenant_id,
                    Notification.dedup_key.like("medication:%"),
                )
            )
        ).scalars()
        return list(rows)


async def _add_dose(ctx: dict, **overrides) -> None:
    values = {
        "tenant_id": ctx["tenant_id"],
        "patient_id": ctx["patient_id"],
        "medication_id": ctx["medication_id"],
        "scheduled_at": OCCURRENCE,
        "status": DoseEventStatus.TAKEN,
        "taken_at": OCCURRENCE + timedelta(minutes=3),
        "client_uuid": f"outbox-{uuid.uuid4()}",
        "source": "app",
    }
    values.update(overrides)
    async with AsyncSessionLocal() as db:
        db.add(MedicationDoseEvent(**values))
        await db.commit()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_dedup_key_shape_and_length():
    med = uuid.uuid4()
    key = escalation_dedup_key(med, OCCURRENCE)
    assert key == f"medication:{med}:20261210T080000Z"
    assert len(key) <= 64  # notifications.dedup_key is varchar(64)


def test_is_as_needed_reads_the_stored_and_legacy_shapes():
    assert is_as_needed(_prn_timing()) is True
    assert is_as_needed({"asNeededBoolean": True}) is True
    assert is_as_needed(_scheduled_timing()) is False
    assert is_as_needed(None) is False
    assert is_as_needed({}) is False


def test_scheduled_occurrence_is_the_wall_clock_not_the_fire_stamp():
    late_fire = OCCURRENCE + timedelta(minutes=9)
    assert scheduled_occurrence({"at": "08:00"}, late_fire, "UTC") == OCCURRENCE
    # A day filter still resolves the matching day.
    assert scheduled_occurrence({"at": "08:00", "days": ["thu"]}, late_fire, "UTC") == OCCURRENCE


# ---------------------------------------------------------------------------
# PRN: the write path must keep the flag, and the trigger sync must skip it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prn_flag_is_persisted_from_the_web_payload_and_creates_no_trigger():
    """The web form sends ``frequency.as_needed``; the stored row must keep it."""
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Prn", slug=f"prn-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"prn-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Prn", "given": ["Test"]},
                gender="UNKNOWN",
            )
        )
        await db.commit()

    ctx = {"tenant_id": tenant_id, "owner_id": owner_id, "patient_id": patient_id}
    async with AsyncSessionLocal() as db:
        record = await add_patient_medication(
            db,
            _actor(ctx),
            MedicationRecordCreate(
                patient_id=patient_id,
                code={"text": "Paracetamol"},
                frequency=MedicationTiming(as_needed=True, time_of_day=["08:00"]),
            ),
        )

    async with AsyncSessionLocal() as db:
        stored = await db.get(Medication, record.id)
        trigger_count = (
            await db.execute(
                select(func.count())
                .select_from(NotificationTrigger)
                .where(NotificationTrigger.reference_id == record.id)
            )
        ).scalar_one()

    assert stored.frequency["as_needed"] is True
    assert stored.frequency["repeat"]["timeOfDay"] == ["08:00"]
    assert trigger_count == 0, "a PRN medication gets no scheduled reminder trigger"

    # The non-FHIR flag must not leak into the FHIR projection; PRN belongs on
    # dosage[].asNeededBoolean (and the write-time gate must still pass).
    from app.services.fhir.fhir_helpers import assert_valid_fhir

    fhir = assert_valid_fhir(stored)
    assert fhir["dosage"][0]["asNeededBoolean"] is True
    assert "as_needed" not in fhir["dosage"][0]["timing"]


@pytest.mark.asyncio
async def test_prn_update_removes_the_existing_trigger():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Prn2", slug=f"prn2-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"prn2-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Prn2"},
                gender="UNKNOWN",
            )
        )
        await db.commit()

    ctx = {"tenant_id": tenant_id, "owner_id": owner_id, "patient_id": patient_id}
    async with AsyncSessionLocal() as db:
        record = await add_patient_medication(
            db,
            _actor(ctx),
            MedicationRecordCreate(
                patient_id=patient_id,
                code={"text": "Ibuprofen"},
                frequency=MedicationTiming(time_of_day=["08:00"]),
            ),
        )
    async with AsyncSessionLocal() as db:
        before = (
            await db.execute(
                select(func.count())
                .select_from(NotificationTrigger)
                .where(NotificationTrigger.reference_id == record.id)
            )
        ).scalar_one()
    assert before == 1

    async with AsyncSessionLocal() as db:
        from app.schemas.medication import MedicationRecordUpdate

        await update_patient_medication(
            db,
            record.id,
            _actor(ctx),
            MedicationRecordUpdate(
                frequency=MedicationTiming(as_needed=True, time_of_day=["08:00"])
            ),
        )
    async with AsyncSessionLocal() as db:
        after = (
            await db.execute(
                select(func.count())
                .select_from(NotificationTrigger)
                .where(NotificationTrigger.reference_id == record.id)
            )
        ).scalar_one()
    assert after == 0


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
    assert row.dedup_key == escalation_dedup_key(ctx["medication_id"], OCCURRENCE)
    assert row.payload["scheduled_at"] == OCCURRENCE.isoformat()
    # One in-app record; no medication name in the push-visible body.
    assert "Lisinopril" not in (row.title or "")
    assert "Lisinopril" not in (row.body or "")
    assert row.payload["kind"] == "dose_escalation"

    async with AsyncSessionLocal() as db:
        recipients = (
            await db.execute(
                select(func.count())
                .select_from(NotificationRecipient)
                .where(NotificationRecipient.notification_id == row.id)
            )
        ).scalar_one()
    assert recipients == 1


@pytest.mark.asyncio
async def test_prescription_ended_yesterday_never_escalates():
    """A finished course (end_date before the occurrence) has no dose to miss."""
    ctx = await _seed(end_date=CLOCK.date() - timedelta(days=1))
    async with AsyncSessionLocal() as db:
        assert await find_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_prescription_ending_tomorrow_still_escalates():
    ctx = await _seed(end_date=CLOCK.date() + timedelta(days=1))
    async with AsyncSessionLocal() as db:
        sent = await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"])
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_ending_a_course_resyncs_and_removes_the_trigger_immediately():
    ctx = await _seed()
    assert await _trigger_count(ctx["medication_id"]) == 1

    async with AsyncSessionLocal() as db:
        await update_patient_medication(
            db,
            ctx["medication_id"],
            _actor(ctx),
            MedicationRecordUpdate(end_date=CLOCK.date() - timedelta(days=1)),
        )
    assert await _trigger_count(ctx["medication_id"]) == 0

    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_completing_a_medication_resyncs_and_removes_the_trigger():
    ctx = await _seed()
    assert await _trigger_count(ctx["medication_id"]) == 1

    async with AsyncSessionLocal() as db:
        await update_patient_medication(
            db,
            ctx["medication_id"],
            _actor(ctx),
            MedicationRecordUpdate(status=MedicationStatus.COMPLETED),
        )
    assert await _trigger_count(ctx["medication_id"]) == 0


@pytest.mark.asyncio
async def test_device_zone_resolves_the_local_occurrence_and_grace():
    """An Athens patient's local 09:00 is 07:00 UTC in December.

    A dose recorded at the local 09:00 answers that occurrence, and the
    60-minute grace starts from the local occurrence — not from 09:00 UTC.
    """
    athens_occurrence = datetime(2026, 12, 10, 7, 0, tzinfo=UTC)  # 09:00 EET
    ctx = await _seed(
        at_time="09:00",
        device_timezone="Europe/Athens",
        last_triggered=athens_occurrence + timedelta(minutes=1),
    )
    await _add_dose(
        ctx,
        scheduled_at=athens_occurrence,
        taken_at=athens_occurrence + timedelta(minutes=2),
    )
    async with AsyncSessionLocal() as db:
        assert (
            await check_missed_doses(
                db,
                now=athens_occurrence + timedelta(minutes=61),
                tenant_id=ctx["tenant_id"],
            )
            == []
        )
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_device_zone_escalates_after_the_local_grace():
    athens_occurrence = datetime(2026, 12, 10, 7, 0, tzinfo=UTC)  # 09:00 EET
    ctx = await _seed(
        at_time="09:00",
        device_timezone="Europe/Athens",
        last_triggered=athens_occurrence + timedelta(minutes=1),
    )
    async with AsyncSessionLocal() as db:
        missed = await find_missed_doses(
            db, now=athens_occurrence + timedelta(minutes=61), tenant_id=ctx["tenant_id"]
        )
    assert [m.scheduled_at for m in missed] == [athens_occurrence]
    assert missed[0].deadline == athens_occurrence + GRACE


@pytest.mark.asyncio
async def test_app_bound_patient_still_receives_escalation():
    """Suppression is opt-in: the escalation emitter never opts in."""
    ctx = await _seed()
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=ctx["tenant_id"],
                user_id=ctx["owner_id"],
                patient_id=ctx["patient_id"],
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
            )
        )
        await db.flush()
        db.add(
            MobilePushTarget(
                tenant_id=ctx["tenant_id"],
                user_id=ctx["owner_id"],
                integration_id=integration_id,
                device_id=f"esc-device-{uuid.uuid4().hex[:8]}",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/escalation",
                is_active=True,
                challenge_id=None,
                reminders_enabled=True,
                last_seen_at=datetime.now(UTC),
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        sent = await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"])

    assert len(sent) == 1
    assert sent[0].type == NotificationType.MEDICATION_REMINDER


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
    assert len(await _notifications(ctx["tenant_id"])) == 1


@pytest.mark.asyncio
async def test_concurrent_scheduler_passes_produce_one_notification():
    """The durable claim row arbitrates two passes racing on one occurrence."""
    ctx = await _seed()

    async def _pass():
        async with AsyncSessionLocal() as db:
            return await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"])

    first, second = await asyncio.gather(_pass(), _pass())
    ids = {row.id for batch in (first, second) for row in batch}
    assert len(ids) == 1, "both passes must resolve to the same notification"
    rows = await _notifications(ctx["tenant_id"])
    assert len(rows) == 1, "exactly one notification row must exist"


@pytest.mark.asyncio
async def test_before_grace_nothing_is_sent():
    ctx = await _seed()
    before = OCCURRENCE + timedelta(minutes=30)
    async with AsyncSessionLocal() as db:
        assert await find_missed_doses(db, now=before, tenant_id=ctx["tenant_id"]) == []
        assert await check_missed_doses(db, now=before, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_prn_medication_never_escalates_even_with_a_legacy_trigger():
    """Legacy rows may still carry a trigger; the stored PRN flag excludes it."""
    ctx = await _seed(frequency=_prn_timing())
    async with AsyncSessionLocal() as db:
        assert await find_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_taken_event_answers_the_dose():
    ctx = await _seed()
    await _add_dose(ctx)
    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_late_recorded_taken_event_still_answers_the_dose():
    """A dose recorded 40 minutes late (and 30 min off the schedule) counts."""
    ctx = await _seed()
    await _add_dose(
        ctx,
        scheduled_at=OCCURRENCE + timedelta(minutes=30),
        taken_at=OCCURRENCE + timedelta(minutes=40),
    )
    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_skipped_event_cancels_the_escalation():
    ctx = await _seed()
    await _add_dose(
        ctx,
        status=DoseEventStatus.SKIPPED,
        taken_at=None,
        skipped_at=OCCURRENCE + timedelta(minutes=5),
    )
    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_synced_snooze_restarts_the_grace_window():
    ctx = await _seed()
    snoozed_until = CLOCK + timedelta(minutes=30)
    await _add_dose(
        ctx,
        status=DoseEventStatus.SNOOZED,
        taken_at=None,
        snoozed_until=snoozed_until,
    )

    # The original deadline has passed, but the snooze pushes it out.
    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
        assert await _notifications(ctx["tenant_id"]) == []

    # Once snoozed_until + grace has elapsed the escalation fires — still once.
    later = snoozed_until + GRACE + timedelta(minutes=1)
    async with AsyncSessionLocal() as db:
        sent = await check_missed_doses(db, now=later, tenant_id=ctx["tenant_id"])
    assert len(sent) == 1
    assert sent[0].dedup_key == escalation_dedup_key(ctx["medication_id"], OCCURRENCE)


@pytest.mark.asyncio
async def test_snooze_after_send_does_not_emit_a_second_escalation():
    ctx = await _seed()
    async with AsyncSessionLocal() as db:
        assert len(await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"])) == 1

    await _add_dose(
        ctx,
        status=DoseEventStatus.SNOOZED,
        taken_at=None,
        snoozed_until=CLOCK + timedelta(minutes=30),
    )
    async with AsyncSessionLocal() as db:
        again = await check_missed_doses(
            db, now=CLOCK + timedelta(hours=2), tenant_id=ctx["tenant_id"]
        )
    rows = await _notifications(ctx["tenant_id"])
    assert len(rows) == 1, "the dedupe claim blocks a second escalation"
    assert [row.id for row in again] == [rows[0].id]


@pytest.mark.asyncio
async def test_unlinked_patient_is_not_escalated():
    ctx = await _seed(with_owner=False)
    async with AsyncSessionLocal() as db:
        assert await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_trigger_medication_join_is_tenant_scoped():
    """A trigger cannot read a medication that belongs to another tenant."""
    other_tenant = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=other_tenant, name="Other", slug=f"oth-{other_tenant.hex[:8]}"))
        await db.commit()
    ctx = await _seed(medication_tenant=other_tenant)
    async with AsyncSessionLocal() as db:
        assert await find_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"]) == []
    assert await _notifications(ctx["tenant_id"]) == []


# ---------------------------------------------------------------------------
# Kill-switch (W2.0.10)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_kill_switch_off_sends_nothing(monkeypatch):
    ctx = await _seed()
    from app.services.notifications import escalation_service

    # Patch the object the service reads, and pass the switch directly so the
    # test cannot depend on which Settings instance is current (a suite-wide
    # get_settings.cache_clear() makes the module singleton and get_settings()
    # diverge).
    monkeypatch.setattr(escalation_service.settings, "NOTIFICATION_ESCALATION_ENABLED", False)
    async with AsyncSessionLocal() as db:
        assert (
            await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"], enabled=False) == []
        )
    assert await _notifications(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_kill_switch_on_keeps_current_behaviour(monkeypatch):
    ctx = await _seed()
    from app.services.notifications import escalation_service

    monkeypatch.setattr(escalation_service.settings, "NOTIFICATION_ESCALATION_ENABLED", True)
    async with AsyncSessionLocal() as db:
        assert (
            len(await check_missed_doses(db, now=CLOCK, tenant_id=ctx["tenant_id"], enabled=True))
            == 1
        )
    assert len(await _notifications(ctx["tenant_id"])) == 1
