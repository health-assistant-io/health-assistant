"""Weekly digest (W2.0c — plan W2.0.4 / W2.3.2 / H15 / H36).

Builds one Sunday digest per linked patient: **new results**, **out-of-range
items**, **upcoming doses**, **upcoming appointments** and **expiring
grants**, emitted as an in-app record (plus push) through the unified
notification service.

Content policy (H36 — the same rule the email channel states):

* The notification ``title``/``body`` carry **no clinical detail**; the
  ``payload`` carries **counts only** (no medication name, no value, no
  patient name). This matters because ``workers/tasks.py`` copies the
  title/body/payload verbatim into the push payload — push stays
  non-identifying until W2.0.11 lands its fixed-body contract.
* Email is **opt-in** (``notifications.channels.EMAIL``, default off) and
  **notice-only**: :func:`build_weekly_digest_message` says "sign in",
  never what changed.
* Quiet hours apply through ``emit`` (no EMAIL delivery is created inside a
  quiet window, so no mail is sent) — the in-app record always exists.
* ``NOTIFICATION_DIGEST_ENABLED=false`` is the server kill-switch (W2.0.10):
  the pass sends nothing.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.enums import (
    MedicationStatus,
    NotificationCategory,
    NotificationChannel,
    NotificationSeverity,
    NotificationSource,
    NotificationStatus,
    NotificationType,
    RecipientKind,
)
from app.models.examination_model import ExaminationModel
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Observation, Patient
from app.models.notification import Notification, NotificationDelivery
from app.models.user_model import UserModel
from app.services.notifications.medication_timing import (
    days_of_week,
    is_as_needed,
    times_of_day,
)

#: Module-level settings object a caller (or test) can patch in place. It is
#: the *default* for the kill-switch only: an explicit ``enabled=`` argument
#: always wins, so a test never depends on which Settings instance
#: ``get_settings()`` hands out after another test clears its cache.
settings = get_settings()

logger = logging.getLogger(__name__)

#: How far ahead the digest looks (and back, for "new results").
DIGEST_WINDOW = timedelta(days=7)

#: Hard cap on the upcoming-dose list so one dense schedule cannot bloat a
#: payload.
MAX_UPCOMING_DOSES = 50

DIGEST_DEDUP_PREFIX = "digest:"
DIGEST_TITLE = "Your weekly health summary is ready"
DIGEST_BODY = "Sign in to Health Assistant to see what changed this week."

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def digest_dedup_key(patient_id: UUID, now: datetime) -> str:
    """``digest:<patient>:<ISO year-Www>`` — one digest per patient per week."""
    iso = now.isocalendar()
    return f"{DIGEST_DEDUP_PREFIX}{patient_id}:{iso.year}-W{iso.week:02d}"


def _utcnow(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(UTC)


async def _new_results(
    session: AsyncSession, tenant_id: UUID, patient_id: UUID, now: datetime
) -> tuple[int, int]:
    """``(new_results, out_of_range)`` for the window ending at ``now``.

    Out-of-range reuses the analytics status seam
    (:func:`app.services.analytics._get_observation_status`) so the digest can
    never disagree with the dashboard badge.
    """
    from app.services.analytics import _get_observation_status

    rows = (
        await session.execute(
            select(Observation).where(
                Observation.tenant_id == tenant_id,
                Observation.patient_id == patient_id,
                Observation.deleted_at.is_(None),
                Observation.created_at >= now - DIGEST_WINDOW,
            )
        )
    ).scalars()
    new_results = 0
    out_of_range = 0
    for observation in rows:
        new_results += 1
        name = ""
        if isinstance(observation.code, dict):
            name = observation.code.get("text") or observation.code.get("display") or ""
        value = (
            observation.normalized_value
            if observation.normalized_value is not None
            else observation.raw_value
        )
        status = await _get_observation_status(name, value, observation)
        if status in ("Low", "High", "Abnormal", "Critical"):
            out_of_range += 1
    return new_results, out_of_range


async def _upcoming_doses(
    session: AsyncSession, tenant_id: UUID, patient_id: UUID, now: datetime
) -> int:
    """Count the scheduled (non-PRN) doses due in the next seven days."""
    rows = (
        await session.execute(
            select(Medication).where(
                Medication.tenant_id == tenant_id,
                Medication.patient_id == patient_id,
                Medication.deleted_at.is_(None),
                Medication.status == MedicationStatus.ACTIVE,
            )
        )
    ).scalars()
    count = 0
    today = now.date()
    for medication in rows:
        timing = medication.frequency or {}
        if is_as_needed(timing):
            continue
        times = times_of_day(timing)
        days = days_of_week(timing)
        day_filter = {day for day in days if day in _WEEKDAYS}
        for offset in range(7):
            day: date = today + timedelta(days=offset)
            if day_filter and _WEEKDAYS[day.weekday()] not in day_filter:
                continue
            for clock in times:
                try:
                    hour, minute = (int(part) for part in str(clock).split(":")[:2])
                    due = datetime.combine(day, time(hour=hour, minute=minute), tzinfo=UTC)
                except (TypeError, ValueError):
                    continue
                if due >= now:
                    count += 1
                    if count >= MAX_UPCOMING_DOSES:
                        return count
    return count


async def _upcoming_appointments(
    session: AsyncSession, tenant_id: UUID, patient_id: UUID, now: datetime
) -> int:
    """Examinations (the appointments stream) in the next seven days."""
    return (
        await session.execute(
            select(func.count())
            .select_from(ExaminationModel)
            .where(
                ExaminationModel.tenant_id == tenant_id,
                ExaminationModel.patient_id == patient_id,
                ExaminationModel.examination_date >= now.date(),
                ExaminationModel.examination_date <= (now + DIGEST_WINDOW).date(),
            )
        )
    ).scalar() or 0


async def _expiring_grants(
    session: AsyncSession, tenant_id: UUID, patient_id: UUID, now: datetime
) -> int:
    """Active grants that lapse inside the window."""
    from app.models.patient_access_grant import GrantStatus, PatientAccessGrant

    return (
        await session.execute(
            select(func.count())
            .select_from(PatientAccessGrant)
            .where(
                PatientAccessGrant.tenant_id == tenant_id,
                PatientAccessGrant.patient_id == patient_id,
                PatientAccessGrant.status == GrantStatus.ACTIVE,
                PatientAccessGrant.expires_at.is_not(None),
                PatientAccessGrant.expires_at >= now,
                PatientAccessGrant.expires_at <= now + DIGEST_WINDOW,
            )
        )
    ).scalar() or 0


async def build_digest(
    session: AsyncSession,
    tenant_id: UUID,
    patient_id: UUID,
    now: datetime,
) -> dict[str, int]:
    """The digest counts for one patient (all non-identifying)."""
    new_results, out_of_range = await _new_results(session, tenant_id, patient_id, now)
    return {
        "new_results": new_results,
        "out_of_range": out_of_range,
        "upcoming_doses": await _upcoming_doses(session, tenant_id, patient_id, now),
        "upcoming_appointments": await _upcoming_appointments(session, tenant_id, patient_id, now),
        "expiring_grants": await _expiring_grants(session, tenant_id, patient_id, now),
    }


def _is_empty(summary: dict[str, int]) -> bool:
    return not any(summary.values())


async def _send_opt_in_email(session: AsyncSession, notification_id: UUID) -> None:
    """Deliver the notice-only digest email for opted-in recipients.

    ``emit`` only creates an EMAIL delivery when the recipient's tiered
    preference opted in *and* quiet hours did not suppress it — so this
    function never sends to someone who did not ask for mail.
    """
    from app.models.user_model import UserModel
    from app.services.notifications.email_channel import (
        EmailChannel,
        EmailError,
    )

    rows = (
        await session.execute(
            select(NotificationDelivery, UserModel.email)
            .join(UserModel, UserModel.id == NotificationDelivery.user_id)
            .where(
                NotificationDelivery.notification_id == notification_id,
                NotificationDelivery.channel == NotificationChannel.EMAIL,
                NotificationDelivery.status == NotificationStatus.PENDING,
            )
        )
    ).all()
    if not rows:
        return

    from app.services.notifications.notification_service import resolve_notification_locale

    channel = EmailChannel.from_settings()
    now = datetime.now(UTC)
    for delivery, email in rows:
        if not channel.configured or not email:
            delivery.status = NotificationStatus.FAILED
            delivery.attempted_at = now
            delivery.error = "smtp_unconfigured" if not channel.configured else "no_recipient_email"
            continue
        locale = await resolve_notification_locale(session, delivery.user_id, delivery.tenant_id)
        try:
            await channel.send_weekly_digest(recipient=email, locale=locale)
            delivery.status = NotificationStatus.SENT
            delivery.attempted_at = now
            delivery.delivered_at = now
            delivery.error = None
        except EmailError as exc:
            delivery.status = NotificationStatus.FAILED
            delivery.attempted_at = now
            # Typed class name only — never the recipient or the message.
            delivery.error = f"email_failed:{type(exc).__name__}"
    await session.commit()


async def run_weekly_digest(
    session: AsyncSession,
    now: datetime | None = None,
    *,
    tenant_id: UUID | None = None,
    enabled: bool | None = None,
) -> list[Notification]:
    """Emit this week's digest for every linked patient with something to say.

    ``tenant_id`` narrows the pass (manual run / tests); the beat is unscoped.
    ``enabled`` overrides the operator kill-switch for one call (tests and a
    manual run) — the flag is read exactly once, here.
    """
    if not (settings.NOTIFICATION_DIGEST_ENABLED if enabled is None else enabled):
        return []

    from app.services.notifications.notification_kind_registry import DIGEST_PREFERENCE_KEY
    from app.services.notifications.notification_service import emit

    reference = _utcnow(now)
    sent: list[Notification] = []
    stmt = select(Patient).where(
        Patient.user_id.is_not(None),
        Patient.tenant_id.is_not(None),
    )
    if tenant_id is not None:
        stmt = stmt.where(Patient.tenant_id == tenant_id)
    patients = (await session.execute(stmt)).scalars()

    for patient in patients:
        # The digest is opt-in. Absent means off; only an explicit True in
        # the owner's settings lets the weekly pass build and send one.
        owner_settings = (
            await session.execute(
                select(UserModel.settings).where(UserModel.id == patient.user_id)
            )
        ).scalar_one_or_none() or {}
        if not owner_settings.get(DIGEST_PREFERENCE_KEY, False):
            continue
        summary = await build_digest(session, patient.tenant_id, patient.id, reference)
        if _is_empty(summary):
            continue
        notification = await emit(
            source=NotificationSource.SCHEDULED,
            type=NotificationType.DIGEST,
            category=NotificationCategory.SYSTEM,
            severity=NotificationSeverity.INFO,
            title=DIGEST_TITLE,
            body=DIGEST_BODY,
            patient_id=patient.id,
            tenant_id=patient.tenant_id,
            targets=[
                {"kind": RecipientKind.USER.value, "id": str(patient.user_id)},
            ],
            payload={
                "kind": "weekly_digest",
                "summary": summary,
                "i18n": {"key": "weekly_digest", "params": {}},
            },
            source_ref={"digest": "weekly"},
            channels=(
                NotificationChannel.IN_APP,
                NotificationChannel.PUSH,
                NotificationChannel.EMAIL,
            ),
            dedup_key=digest_dedup_key(patient.id, reference),
            dedup_ttl_seconds=int(DIGEST_WINDOW.total_seconds()),
            session=session,
        )
        if notification is None:
            continue
        sent.append(notification)
        await _send_opt_in_email(session, notification.id)
    return sent
