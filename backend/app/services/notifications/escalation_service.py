"""Missed-dose escalation (W2.0c — plan W2.0.8 / W2.3.1 / H14).

A scheduled dose that has no recorded event is escalated **once** after a
**60-minute grace**. Next-occurrence scheduling is untouched: the recurring
``MEDICATION_REMINDER`` trigger is read, and the **scheduled occurrence** is
recomputed from its wall clock (``config["at"]`` + days + zone) rather than
borrowed from ``last_triggered`` — the fire stamp can be minutes late and is
not an identity.

Rules implemented here (the contract the app and caregiver surfaces rely on):

* **One per dose, durably.** The escalation carries the dedupe key
  ``medication:<id>:<scheduled_at>`` through
  :func:`app.services.notifications.notification_service.emit`, whose claim
  row makes a second (or concurrent) scheduler pass resolve to the row it
  already wrote — the sent marker *is* that claimed notification.
* **Never for PRN.** ``as_needed`` (up to 60 minutes late, the same grace the
  reminder allows) excludes the medication entirely, and the trigger sync no
  longer creates a trigger for PRN at all.
* **Snooze restarts the window.** The app's snooze is synced as
  ``snoozed_until`` on the dose row; the deadline becomes
  ``snoozed_until + grace`` and the same occurrence can never produce a second
  escalation.
* **A taken/skipped row recorded late still answers the dose**: matching looks
  at the stored ``scheduled_at`` *and* the action timestamps, not a narrow
  ±15-minute scheduled window.
* **Quiet hours suppress delivery, not the record.** Escalation emission flows
  through ``emit``, which keeps IN_APP and may drop PUSH/EMAIL.
* **Kill-switch.** ``NOTIFICATION_ESCALATION_ENABLED=false`` makes this pass
  a no-op (W2.0.10).

Caregiver targeting waits for the ``dose_log`` grant scope (W2.0.2 / H19,
BRG-013 scoping). Until then escalation goes to the patient's own owner
account only — the plan's declared fallback; the caregiver stays on the web.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.timezones import wall_clock_utc, zone_or_utc
from app.models.enums import (
    MedicationStatus,
    NotificationCategory,
    NotificationSeverity,
    NotificationSource,
    NotificationType,
    RecipientKind,
    TriggerType,
)
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Patient
from app.models.medication_dose_event import DoseEventStatus, MedicationDoseEvent
from app.models.notification import Notification, NotificationTrigger
from app.services.notifications.medication_timing import is_as_needed

#: Module-level settings object a caller (or test) can patch in place. It is
#: the *default* for the kill-switch only: an explicit ``enabled=`` argument
#: always wins, so a test never depends on which Settings instance
#: ``get_settings()`` hands out after another test clears its cache.
settings = get_settings()

#: H14 — a scheduled dose escalates after this grace window.
GRACE = timedelta(minutes=60)

#: How far back a pass looks for an occurrence it may have missed while the
#: worker was down. Also bounds the dedupe TTL (a pass can never look further
#: back than this).
LOOKBACK = timedelta(days=2)

#: Jitter tolerance around the scheduled occurrence (worker heartbeat + client
#: clock). A row recorded later than this is still matched by its action
#: timestamp — the window is not the only identity.
MATCH_WINDOW = timedelta(minutes=15)

_DAY_CODES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

ESCALATION_DEDUP_PREFIX = "medication:"


@dataclass(frozen=True)
class MissedDose:
    """One scheduled occurrence that has no dose event yet."""

    tenant_id: UUID
    patient_id: UUID
    medication_id: UUID
    trigger_id: UUID
    scheduled_at: datetime
    deadline: datetime


def _utc(value: datetime) -> datetime:
    """Normalise a (possibly naive) DB timestamp to aware UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def escalation_dedup_key(medication_id: UUID, scheduled_at: datetime) -> str:
    """``medication:<id>:<scheduled_at>``, compact enough for ``dedup_key``.

    ``notifications.dedup_key`` is ``varchar(64)``; a full ISO timestamp would
    overflow it. The compact UTC form keeps the key exact to the second and
    fits (11 + 36 + 1 + 16 = 64). It is computed from the **scheduled
    occurrence**, so a late-firing scheduler cannot mint a second key.
    """
    stamp = _utc(scheduled_at).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    key = f"{ESCALATION_DEDUP_PREFIX}{medication_id}:{stamp}"
    if len(key) > 64:  # pragma: no cover - defensive, the shape is fixed
        raise ValueError("escalation dedup key exceeds notifications.dedup_key")
    return key


def _clock(config: dict) -> tuple[int, int] | None:
    """The trigger's ``"HH:MM"`` wall clock, or ``None`` for interval triggers."""
    raw = config.get("at")
    if not isinstance(raw, str):
        return None
    parts = raw.split(":")
    if len(parts) < 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    return hour, minute


def scheduled_occurrence(
    config: dict,
    last_triggered: datetime,
    timezone: str | None,
) -> datetime:
    """The occurrence a reminder fired for (the source of the dedupe key).

    Recomputes the wall-clock instant nearest to (and not materially after)
    ``last_triggered``, honouring the trigger's day filter. An interval
    trigger with no ``at`` has no wall clock, so its fire stamp is the
    occurrence.
    """
    clock = _clock(config or {})
    if clock is None:
        return _utc(last_triggered)
    reference = _utc(last_triggered)
    zone = zone_or_utc(timezone)
    local = reference.astimezone(zone)
    hour, minute = clock
    days = {
        str(day).lower()[:3]
        for day in (config.get("days") or [])
        if str(day).lower()[:3] in _DAY_CODES
    }
    # Scan back a week: the nearest candidate at or before the fire stamp wins.
    for offset in range(8):
        day: date = local.date() - timedelta(days=offset)
        if days and _DAY_CODES[day.weekday()] not in days:
            continue
        candidate = wall_clock_utc(day, hour, minute, zone)
        if candidate <= reference + MATCH_WINDOW:
            return candidate
    return reference


async def _find_due_candidates(
    session: AsyncSession, now: datetime, tenant_id: UUID | None = None
) -> list[tuple[NotificationTrigger, Medication, datetime, datetime]]:
    """Reminder triggers whose scheduled occurrence is past its grace."""
    from app.services.notifications.notification_manager import NotificationManager
    stmt = (
        select(NotificationTrigger, Medication)
        .join(
            Medication,
            and_(
                Medication.id == NotificationTrigger.reference_id,
                # The join is tenant-scoped: a trigger can never read (or
                # escalate) a medication from another tenant even if a bad row
                # names a foreign reference.
                Medication.tenant_id == NotificationTrigger.tenant_id,
            ),
        )
        .where(
            NotificationTrigger.notification_type == NotificationType.MEDICATION_REMINDER,
            NotificationTrigger.trigger_type == TriggerType.RECURRING,
            NotificationTrigger.enabled.is_(True),
            NotificationTrigger.patient_id.is_not(None),
            NotificationTrigger.last_triggered.is_not(None),
            NotificationTrigger.last_triggered >= now - LOOKBACK - GRACE,
            Medication.deleted_at.is_(None),
            Medication.status == MedicationStatus.ACTIVE,
        )
    )
    if tenant_id is not None:
        stmt = stmt.where(NotificationTrigger.tenant_id == tenant_id)

    due: list[tuple[NotificationTrigger, Medication, datetime, datetime]] = []
    for trigger, medication in (await session.execute(stmt)).all():
        config = trigger.config or {}
        # The occurrence lives on the trigger's wall clock in the resolved
        # zone (trigger → user → tenant → UTC) — the same chain the fire loop
        # uses, so a late fire stamp cannot move the occurrence.
        zone = await NotificationManager.resolve_timezone(
            config.get("timezone"), trigger.patient_id, trigger.tenant_id, session
        )
        occurrence = scheduled_occurrence(config, trigger.last_triggered, zone)
        if occurrence > now - GRACE:
            continue
        if occurrence < now - LOOKBACK:
            continue
        # The prescription window bounds every occurrence: a course that
        # ended (or a status edit that completed it) has no dose to miss.
        occurrence_local = occurrence.astimezone(zone_or_utc(zone)).date()
        if medication.start_date is not None and occurrence_local < medication.start_date:
            continue
        if medication.end_date is not None and occurrence_local > medication.end_date:
            continue
        due.append((trigger, medication, occurrence, occurrence + GRACE))
    return due


async def _dose_events_for_occurrence(
    session: AsyncSession,
    tenant_id: UUID,
    patient_id: UUID,
    medication_id: UUID,
    occurrence: datetime,
) -> list[MedicationDoseEvent]:
    """Dose rows that could answer one scheduled occurrence.

    The stored ``scheduled_at`` identifies the occurrence, but a client may
    write the *action* time there and a patient may record the dose late — so
    the action timestamps are matched too. The SQL range is deliberately wide;
    :func:`_deadline_for` applies the exact rule.
    """
    stmt = select(MedicationDoseEvent).where(
        MedicationDoseEvent.tenant_id == tenant_id,
        MedicationDoseEvent.patient_id == patient_id,
        MedicationDoseEvent.medication_id == medication_id,
        or_(
            MedicationDoseEvent.scheduled_at.between(
                occurrence - MATCH_WINDOW, occurrence + GRACE
            ),
            MedicationDoseEvent.taken_at.between(occurrence - MATCH_WINDOW, occurrence + GRACE),
            MedicationDoseEvent.skipped_at.between(occurrence - MATCH_WINDOW, occurrence + GRACE),
        ),
    )
    return list((await session.execute(stmt)).scalars().all())


def _deadline_for(
    occurrence: datetime, events: list[MedicationDoseEvent]
) -> datetime | None:
    """The escalation deadline for an occurrence, or ``None`` when answered.

    A taken/skipped row answers the dose outright (even when it was recorded
    late — that is why the query above matches action timestamps too). A
    synced snooze pushes the deadline out to ``snoozed_until + grace``.
    """
    deadline = occurrence + GRACE
    for event in events:
        if event.status in (DoseEventStatus.TAKEN, DoseEventStatus.SKIPPED):
            return None
        if event.status == DoseEventStatus.SNOOZED and event.snoozed_until is not None:
            deadline = max(deadline, _utc(event.snoozed_until) + GRACE)
    return deadline


async def find_missed_doses(
    session: AsyncSession,
    now: datetime | None = None,
    *,
    tenant_id: UUID | None = None,
) -> list[MissedDose]:
    """Every scheduled occurrence past its grace with no answering event.

    ``tenant_id`` narrows the pass to one tenant (a manual run and tests);
    the beat calls it unscoped and every escalation still carries its
    trigger's own tenant and patient.
    """
    reference = _utc(now) if now is not None else datetime.now(UTC)
    missed: list[MissedDose] = []
    for trigger, medication, occurrence, _grace_deadline in await _find_due_candidates(
        session, reference, tenant_id
    ):
        if is_as_needed(medication.frequency):
            continue
        events = await _dose_events_for_occurrence(
            session,
            trigger.tenant_id,
            trigger.patient_id,
            medication.id,
            occurrence,
        )
        deadline = _deadline_for(occurrence, events)
        if deadline is None or reference < deadline:
            continue
        missed.append(
            MissedDose(
                tenant_id=trigger.tenant_id,
                patient_id=trigger.patient_id,
                medication_id=medication.id,
                trigger_id=trigger.id,
                scheduled_at=occurrence,
                deadline=deadline,
            )
        )
    return missed


async def _owner_user_id(
    session: AsyncSession, tenant_id: UUID, patient_id: UUID
) -> UUID | None:
    """The patient's own login account (caregivers wait for W2.0.2/H19)."""
    return (
        await session.execute(
            select(Patient.user_id).where(
                Patient.id == patient_id,
                Patient.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()


async def check_missed_doses(
    session: AsyncSession,
    now: datetime | None = None,
    *,
    tenant_id: UUID | None = None,
    enabled: bool | None = None,
) -> list[Notification]:
    """Emit one escalation per missed scheduled dose; returns what it sent.

    The kill-switch is read exactly once, here (an explicit ``enabled`` wins),
    so any caller — task, manual run, test — gets the same off-state without
    depending on which ``Settings`` instance is current.
    ``tenant_id`` narrows the pass (manual run / tests); the beat is unscoped.
    """
    if not (settings.NOTIFICATION_ESCALATION_ENABLED if enabled is None else enabled):
        return []

    from app.services.notifications.notification_service import emit

    sent: list[Notification] = []
    for missed in await find_missed_doses(session, now, tenant_id=tenant_id):
        owner_id = await _owner_user_id(session, missed.tenant_id, missed.patient_id)
        if owner_id is None:
            # An unlinked record has no inbox to escalate to.
            continue
        notification = await emit(
            source=NotificationSource.SCHEDULED,
            type=NotificationType.MEDICATION_REMINDER,
            category=NotificationCategory.REMINDER,
            severity=NotificationSeverity.WARNING,
            title="A scheduled dose was not recorded",
            body="Open Health Assistant to review your medication schedule.",
            patient_id=missed.patient_id,
            tenant_id=missed.tenant_id,
            targets=[{"kind": RecipientKind.USER.value, "id": str(owner_id)}],
            payload={
                "kind": "dose_escalation",
                "medication_id": str(missed.medication_id),
                "scheduled_at": missed.scheduled_at.isoformat(),
                "i18n": {"key": "missed_dose", "params": {}},
            },
            source_ref={
                "escalation": "missed_dose",
                "trigger_id": str(missed.trigger_id),
            },
            dedup_key=escalation_dedup_key(missed.medication_id, missed.scheduled_at),
            dedup_ttl_seconds=int(LOOKBACK.total_seconds()),
            session=session,
        )
        if notification is not None:
            sent.append(notification)
    return sent
