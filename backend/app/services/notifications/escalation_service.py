"""Missed-dose escalation (W2.0c — plan W2.0.8 / W2.3.1 / H14).

A scheduled dose that has no recorded event is escalated **once** after a
**60-minute grace**. Next-occurrence scheduling is untouched: the recurring
``MEDICATION_REMINDER`` trigger's ``last_triggered`` *is* the scheduled
occurrence the app's reminder fired for, and this module only reads it.

Rules implemented here (the contract the app and caregiver surfaces rely on):

* **One per dose.** The escalation carries the dedupe key
  ``medication:<id>:<scheduled_at>`` through
  :func:`app.services.notifications.notification_service.emit`, so a second
  scheduler pass (or a retried beat) resolves to the row it already wrote —
  the sent marker *is* that notification row.
* **Never for PRN.** ``as_needed`` in the medication's timing JSONB excludes
  the medication from escalation entirely.
* **Snooze restarts the window.** The app's snooze is synced as
  ``snoozed_until`` on the dose row; the deadline becomes
  ``snoozed_until + grace`` and the same ``scheduled_at`` can never produce a
  second escalation.
* **Quiet hours suppress delivery, not the record.** Escalation emission
  flows through ``emit``, which keeps IN_APP and may drop PUSH/EMAIL.
* **Kill-switch.** ``NOTIFICATION_ESCALATION_ENABLED=false`` makes this pass
  a no-op (W2.0.10).

Caregiver targeting waits for the ``dose_log`` grant scope (W2.0.2 / H19,
BRG-013 scoping). Until then escalation goes to the patient's own owner
account only — the plan's declared fallback; the caregiver stays on the web.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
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

#: H14 — a scheduled dose escalates after this grace window.
GRACE = timedelta(minutes=60)

#: How far back a pass looks for an occurrence it may have missed while the
#: worker was down. Also bounds the dedupe TTL (a pass can never look further
#: back than this).
LOOKBACK = timedelta(days=2)

#: Jitter tolerance between the trigger's fire instant and the app's
#: ``scheduled_at`` for the same dose.
MATCH_WINDOW = timedelta(minutes=15)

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
    fits (11 + 36 + 1 + 16 = 64).
    """
    stamp = _utc(scheduled_at).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    key = f"{ESCALATION_DEDUP_PREFIX}{medication_id}:{stamp}"
    if len(key) > 64:  # pragma: no cover - defensive, the shape is fixed
        raise ValueError("escalation dedup key exceeds notifications.dedup_key")
    return key


def is_as_needed(frequency: dict | None) -> bool:
    """True for a PRN medication (``as_needed`` in the timing JSONB)."""
    return bool((frequency or {}).get("as_needed"))


async def _find_due_candidates(
    session: AsyncSession, now: datetime, tenant_id: UUID | None = None
) -> list[tuple[NotificationTrigger, Medication]]:
    """Enabled medication-reminder triggers whose grace window has elapsed."""
    stmt = (
        select(NotificationTrigger, Medication)
        .join(Medication, Medication.id == NotificationTrigger.reference_id)
        .where(
            NotificationTrigger.notification_type == NotificationType.MEDICATION_REMINDER,
            NotificationTrigger.trigger_type == TriggerType.RECURRING,
            NotificationTrigger.enabled.is_(True),
            NotificationTrigger.patient_id.is_not(None),
            NotificationTrigger.last_triggered.is_not(None),
            NotificationTrigger.last_triggered <= now - GRACE,
            NotificationTrigger.last_triggered >= now - LOOKBACK,
            Medication.deleted_at.is_(None),
            Medication.status == MedicationStatus.ACTIVE,
        )
    )
    if tenant_id is not None:
        stmt = stmt.where(NotificationTrigger.tenant_id == tenant_id)
    rows = (await session.execute(stmt)).all()
    return [(trigger, medication) for trigger, medication in rows]


async def _dose_events_for_occurrence(
    session: AsyncSession,
    tenant_id: UUID,
    patient_id: UUID,
    medication_id: UUID,
    scheduled_at: datetime,
) -> list[MedicationDoseEvent]:
    """Dose rows that answer for one scheduled occurrence."""
    stmt = select(MedicationDoseEvent).where(
        MedicationDoseEvent.tenant_id == tenant_id,
        MedicationDoseEvent.patient_id == patient_id,
        MedicationDoseEvent.medication_id == medication_id,
        MedicationDoseEvent.scheduled_at >= scheduled_at - MATCH_WINDOW,
        MedicationDoseEvent.scheduled_at <= scheduled_at + MATCH_WINDOW,
    )
    return list((await session.execute(stmt)).scalars().all())


def _deadline_for(scheduled_at: datetime, events: list[MedicationDoseEvent]) -> datetime | None:
    """The escalation deadline for an occurrence, or ``None`` when answered.

    Another scheduler pass for the same ``scheduled_at`` must never escalate:
    a taken/skipped row answers the dose outright; a synced snooze pushes the
    deadline out to ``snoozed_until + grace``.
    """
    deadline = scheduled_at + GRACE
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
    the beat calls it unscoped and the query is still tenant-safe because
    every escalation carries its trigger's own tenant and patient.
    """
    reference = _utc(now) if now is not None else datetime.now(UTC)
    missed: list[MissedDose] = []
    for trigger, medication in await _find_due_candidates(session, reference, tenant_id):
        if is_as_needed(medication.frequency):
            continue
        scheduled_at = _utc(trigger.last_triggered)
        events = await _dose_events_for_occurrence(
            session,
            trigger.tenant_id,
            trigger.patient_id,
            medication.id,
            scheduled_at,
        )
        deadline = _deadline_for(scheduled_at, events)
        if deadline is None or reference < deadline:
            continue
        missed.append(
            MissedDose(
                tenant_id=trigger.tenant_id,
                patient_id=trigger.patient_id,
                medication_id=medication.id,
                trigger_id=trigger.id,
                scheduled_at=scheduled_at,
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
) -> list[Notification]:
    """Emit one escalation per missed scheduled dose; returns what it sent.

    The kill-switch is checked here as well as at the beat entry so any
    caller (task, test, future scheduler) gets the same off-state.
    ``tenant_id`` narrows the pass (manual run / tests); the beat is unscoped.
    """
    settings = get_settings()
    if not settings.NOTIFICATION_ESCALATION_ENABLED:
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
