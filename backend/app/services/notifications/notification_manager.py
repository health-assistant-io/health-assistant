"""Scheduled/recurring notification trigger orchestration.

The trigger framework (TIME / RECURRING schedules) remains here. The
firing path now delegates to :mod:`app.services.notifications.notification_service.emit`
so every emitted notification flows through the unified fan-out model
(recipients + per-channel deliveries) rather than hand-rolled rows.

Event-style triggers (``TriggerType.EVENT``) and the
``biomarker_update`` event hook have been removed — event-driven biomarker
checks now live in :mod:`app.services.notifications.notification_rule_service`.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import DATABASE_AVAILABLE, AsyncSessionLocal
from app.core.timezones import DEFAULT_TIMEZONE, valid_timezone, wall_clock_utc, zone_or_utc
from app.models.enums import (
    NotificationCategory,
    NotificationSeverity,
    NotificationSource,
    NotificationType,
    RecipientKind,
    TriggerType,
)
from app.models.notification import (
    NotificationSubscription,
    NotificationTrigger,
)
from app.services.notifications.medication_timing import (
    is_as_needed,
    repeat_of,
    schedule_of,
    times_of_day,
)

logger = logging.getLogger(__name__)


def _as_date(value: Any) -> date | None:
    """Coerce a date/datetime/ISO string to a date, or ``None``."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _config_date(config: dict[str, Any], key: str) -> date | None:
    """Read a prescription-window bound stored on a trigger config."""
    return _as_date((config or {}).get(key))


class NotificationManager:
    """Orchestrates the trigger lifecycle (schedule → fire)."""

    @staticmethod
    def calculate_next_occurrence(
        at_time_str: str,
        days: list[str] | None = None,
        timezone: str | None = None,
        now: datetime | None = None,
    ) -> datetime:
        """The next UTC instant for a wall-clock ``"HH:MM"`` in ``timezone``.

        ``days`` restricts the scan to weekdays of the *local* calendar
        (``mon``..``sun``). ``now`` is injectable for tests and for the
        trigger loop, which recomputes from its own clock; it defaults to
        the current UTC time.

        DST is handled by :func:`app.core.timezones.wall_clock_utc`: an
        ambiguous fall-back time fires once (first occurrence) and a
        nonexistent spring-forward time is shifted forward on the same
        day, so a transition can neither double-fire nor skip a day.
        """
        reference = now or datetime.now(UTC)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        else:
            reference = reference.astimezone(UTC)
        zone = zone_or_utc(timezone)
        try:
            parts = [int(piece) for piece in at_time_str.split(":")]
            hour, minute = parts[0], parts[1]
            if not (0 <= hour < 24 and 0 <= minute < 60):
                raise ValueError(f"wall clock out of range: {at_time_str}")
            target_days: set[int] = set()
            if days:
                day_map = {
                    "mon": 0,
                    "tue": 1,
                    "wed": 2,
                    "thu": 3,
                    "fri": 4,
                    "sat": 5,
                    "sun": 6,
                }
                target_days = {day_map[d.lower()[:3]] for d in days if d.lower()[:3] in day_map}
            local_today = reference.astimezone(zone).date()
            horizon = 8 if target_days else 2
            for offset in range(horizon):
                day = local_today + timedelta(days=offset)
                if target_days and day.weekday() not in target_days:
                    continue
                candidate = wall_clock_utc(day, hour, minute, zone)
                if candidate > reference:
                    return candidate
            return reference + timedelta(days=1)
        except Exception as e:
            logger.error("Error calculating next occurrence for %s: %s", at_time_str, e)
            return reference + timedelta(days=1)

    @staticmethod
    def _interval_occurrence(
        now: datetime,
        at_time_str: str,
        every_days: int,
        timezone: str | None,
    ) -> datetime:
        """The next ``"HH:MM"`` occurrence ``every_days`` after ``now``.

        Anchored on the *local calendar day of the fire* so a ``1 per 2
        days`` prescription is reminded on days 0, 2, 4 — not daily — and a
        ``1 per week`` prescription keeps its wall clock across the interval.
        """
        zone = zone_or_utc(timezone)
        hour, minute = (int(piece) for piece in at_time_str.split(":")[:2])
        local_today = now.astimezone(zone).date()
        return wall_clock_utc(
            local_today + timedelta(days=every_days), hour, minute, zone
        )

    @classmethod
    async def resolve_timezone(
        cls,
        explicit: str | None,
        patient_id: str | UUID | None,
        tenant_id: str | UUID | None,
        session: AsyncSession | None,
    ) -> str:
        """Resolve the zone for a reminder: trigger → device → user → tenant → UTC.

        ``explicit`` is the trigger's configured zone; an invalid or
        missing value falls through instead of failing the reminder. A
        registered device bound to this patient contributes its reported
        IANA zone next (the app schedules in that zone; the server must
        resolve the same occurrence), then the user, tenant and UTC.
        """
        zone = valid_timezone(explicit)
        if zone:
            return zone
        if session is not None and patient_id:
            from app.models.enums import IntegrationStatus
            from app.models.fhir.patient import Patient
            from app.models.notification import MobilePushTarget
            from app.models.user_integration import UserIntegration
            from app.models.user_model import UserModel

            patient_uuid = UUID(str(patient_id))
            device_stmt = (
                select(MobilePushTarget.timezone)
                .join(Patient, Patient.user_id == MobilePushTarget.user_id)
                .join(UserIntegration, UserIntegration.id == MobilePushTarget.integration_id)
                .where(
                    Patient.id == patient_uuid,
                    UserIntegration.patient_id == Patient.id,
                    UserIntegration.status == IntegrationStatus.ACTIVE,
                    MobilePushTarget.is_active.is_(True),
                    MobilePushTarget.challenge_id.is_(None),
                    MobilePushTarget.timezone.is_not(None),
                )
                .order_by(MobilePushTarget.last_seen_at.desc().nullslast())
                .limit(1)
            )
            if tenant_id:
                tenant_uuid = UUID(str(tenant_id))
                device_stmt = device_stmt.where(
                    Patient.tenant_id == tenant_uuid,
                    MobilePushTarget.tenant_id == tenant_uuid,
                    UserIntegration.tenant_id == tenant_uuid,
                )
            zone = valid_timezone(
                (await session.execute(device_stmt)).scalar_one_or_none()
            )
            if zone:
                return zone

            stmt = (
                select(UserModel.timezone)
                .select_from(UserModel)
                .join(Patient, Patient.user_id == UserModel.id)
                .where(Patient.id == patient_uuid)
            )
            if tenant_id:
                stmt = stmt.where(Patient.tenant_id == UUID(str(tenant_id)))
            zone = valid_timezone((await session.execute(stmt)).scalar_one_or_none())
            if zone:
                return zone
        if session is not None and tenant_id:
            from app.models.tenant_model import TenantModel

            tenant_zone = (
                await session.execute(
                    select(TenantModel.timezone).where(TenantModel.id == UUID(str(tenant_id)))
                )
            ).scalar_one_or_none()
            zone = valid_timezone(tenant_zone)
            if zone:
                return zone
        return DEFAULT_TIMEZONE

    @classmethod
    async def create_trigger(
        cls,
        patient_id: str | UUID,
        notification_type: NotificationType,
        trigger_type: TriggerType,
        config: dict[str, Any],
        title: str,
        body: str | None = None,
        tenant_id: str | UUID | None = None,
        reference_id: str | UUID | None = None,
        enabled: bool = True,
        timezone: str | None = None,
    ) -> NotificationTrigger | None:
        """Creates a new notification trigger rule.

        Only an *explicit* zone survives on the trigger: the config's
        ``timezone`` or the ``timezone`` argument. When neither is present
        the zone is resolved from the patient's user, then the tenant, then
        UTC for the first occurrence, but it is **not** written back — the
        fire loop re-resolves at fire time so a later user/tenant change is
        honoured.
        """
        if not DATABASE_AVAILABLE:
            return None

        config = dict(config or {})
        explicit_zone = valid_timezone(config.get("timezone") or timezone)
        async with AsyncSessionLocal() as session:
            resolved_zone = await cls.resolve_timezone(
                explicit_zone or config.get("timezone") or timezone,
                patient_id,
                tenant_id,
                session,
            )
            if explicit_zone:
                config["timezone"] = explicit_zone
            else:
                config.pop("timezone", None)

            next_trigger = None
            if trigger_type == TriggerType.TIME:
                at_str = config.get("at")
                if at_str:
                    try:
                        next_trigger = datetime.fromisoformat(at_str.replace("Z", "+00:00"))
                    except ValueError:
                        next_trigger = cls.calculate_next_occurrence(at_str, timezone=resolved_zone)
            elif trigger_type == TriggerType.RECURRING:
                at_str = config.get("at")
                if at_str:
                    next_trigger = cls.calculate_next_occurrence(
                        at_str, config.get("days"), timezone=resolved_zone
                    )
                else:
                    interval_mins = config.get("interval_minutes", 1440)
                    next_trigger = datetime.now(UTC) + timedelta(minutes=interval_mins)

            new_trigger = NotificationTrigger(
                patient_id=UUID(str(patient_id)) if patient_id else None,
                notification_type=notification_type,
                trigger_type=trigger_type,
                config=config,
                title=title,
                body=body,
                tenant_id=UUID(str(tenant_id)) if tenant_id else None,
                reference_id=UUID(str(reference_id)) if reference_id else None,
                enabled=enabled,
                next_trigger=next_trigger,
            )

            session.add(new_trigger)
            await session.commit()
            await session.refresh(new_trigger)
            return new_trigger

    @staticmethod
    async def subscribe_user(
        user_id: str | UUID,
        subscription_data: dict[str, Any],
        tenant_id: str | UUID,
        device_id: str | None = None,
        user_agent: str | None = None,
    ) -> NotificationSubscription:
        """Saves or updates a Web Push subscription (upsert by device/endpoint)."""
        if not DATABASE_AVAILABLE:
            from sqlalchemy.exc import SQLAlchemyError

            raise SQLAlchemyError("database unavailable")

        endpoint = subscription_data.get("endpoint")
        async with AsyncSessionLocal() as session:
            query = select(NotificationSubscription).where(
                NotificationSubscription.user_id == UUID(str(user_id))
            )
            if device_id:
                query = query.where(NotificationSubscription.device_id == device_id)
            elif endpoint:
                query = query.where(
                    NotificationSubscription.subscription_data["endpoint"].astext == endpoint
                )
            result = await session.execute(query)
            existing = result.scalar_one_or_none()

            if existing:
                existing.subscription_data = subscription_data
                existing.user_agent = user_agent
                existing.is_active = True
                await session.commit()
                return existing

            new_sub = NotificationSubscription(
                user_id=UUID(str(user_id)),
                tenant_id=UUID(str(tenant_id)),
                subscription_data=subscription_data,
                device_id=device_id,
                user_agent=user_agent,
            )
            session.add(new_sub)
            await session.commit()
            await session.refresh(new_sub)
            return new_sub

    @staticmethod
    async def delete_triggers_by_reference(reference_id: str | UUID) -> bool:
        """Deletes all triggers associated with a specific resource ID."""
        if not DATABASE_AVAILABLE:
            return False
        from sqlalchemy import delete

        async with AsyncSessionLocal() as session:
            await session.execute(
                delete(NotificationTrigger).where(
                    NotificationTrigger.reference_id == UUID(str(reference_id))
                )
            )
            await session.commit()
            return True

    @staticmethod
    async def list_triggers_for_patient(
        patient_id: str | UUID, tenant_id: str | UUID
    ) -> list[dict]:
        """List all enabled/disabled triggers for a patient (tenant-scoped)."""
        if not DATABASE_AVAILABLE:
            return []
        async with AsyncSessionLocal() as session:
            stmt = select(NotificationTrigger).where(
                and_(
                    NotificationTrigger.patient_id == UUID(str(patient_id)),
                    NotificationTrigger.tenant_id == UUID(str(tenant_id)),
                )
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [t.to_dict() for t in rows]

    @staticmethod
    async def list_triggers_for_tenant(
        tenant_id: str | UUID,
    ) -> list[dict]:
        """List all triggers for a tenant (used by the global Notification Center)."""
        if not DATABASE_AVAILABLE:
            return []
        async with AsyncSessionLocal() as session:
            stmt = select(NotificationTrigger).where(
                NotificationTrigger.tenant_id == UUID(str(tenant_id))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [t.to_dict() for t in rows]

    @staticmethod
    async def list_triggers_for_user(tenant_id: str | UUID, user_id: str | UUID) -> list[dict]:
        """List triggers a USER may see: created by them, or targeting a
        patient linked to them (audit 2026-08 M4 — previously tenant-wide)."""
        if not DATABASE_AVAILABLE:
            return []
        from sqlalchemy import or_
        from sqlalchemy import select as sa_select

        from app.models.fhir.patient import Patient

        async with AsyncSessionLocal() as session:
            own_patients = sa_select(Patient.id).where(
                Patient.tenant_id == UUID(str(tenant_id)),
                Patient.user_id == UUID(str(user_id)),
            )
            stmt = select(NotificationTrigger).where(
                NotificationTrigger.tenant_id == UUID(str(tenant_id)),
                or_(
                    NotificationTrigger.created_by == UUID(str(user_id)),
                    NotificationTrigger.patient_id.in_(own_patients),
                ),
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [t.to_dict() for t in rows]

    @staticmethod
    async def delete_trigger(trigger_id: UUID, tenant_id: str | UUID) -> dict:
        """Delete a single trigger by id (tenant-scoped; cross-tenant = no-op)."""
        if not DATABASE_AVAILABLE:
            return {"status": "error", "message": "database unavailable"}
        from sqlalchemy import delete as sa_delete

        async with AsyncSessionLocal() as session:
            await session.execute(
                sa_delete(NotificationTrigger).where(
                    and_(
                        NotificationTrigger.id == trigger_id,
                        NotificationTrigger.tenant_id == UUID(str(tenant_id)),
                    )
                )
            )
            await session.commit()
        return {"status": "success"}

    @classmethod
    async def fire_trigger_by_id(cls, trigger_id: UUID, tenant_id: str | UUID) -> bool:
        """Load a tenant-scoped trigger and fire it immediately. False if missing."""
        if not DATABASE_AVAILABLE:
            return False
        async with AsyncSessionLocal() as session:
            stmt = select(NotificationTrigger).where(
                and_(
                    NotificationTrigger.id == trigger_id,
                    NotificationTrigger.tenant_id == UUID(str(tenant_id)),
                )
            )
            trigger = (await session.execute(stmt)).scalar_one_or_none()
        if trigger is None:
            return False
        await cls.fire_notification(trigger)
        return True

    @classmethod
    async def sync_medication_triggers(
        cls,
        patient_id: str | UUID,
        medication_id: str | UUID,
        medication_name: str,
        timing_data: dict[str, Any],
        tenant_id: str | UUID,
        *,
        start_date: Any = None,
        end_date: Any = None,
        status: Any = None,
    ):
        """Synchronizes notification triggers with the latest medication timing.

        The trigger follows the **prescription cadence**, read through
        :mod:`app.services.notifications.medication_timing` (W2.0c review):
        ``repeat.period``/``periodUnit`` decide the interval, an explicit
        ``dayOfWeek`` list is the schedule, and a cadence that cannot be
        expressed safely creates no trigger at all.

        The prescription window is honoured too (W2 exit): a non-ACTIVE
        medication, or one whose ``end_date`` is before today, gets **no**
        trigger. A still-open window is stored on the trigger config so the
        fire loop and the escalation pass never emit an occurrence outside
        ``[start_date, end_date]``.
        """
        await cls.delete_triggers_by_reference(medication_id)
        if not timing_data:
            return

        if status is not None and getattr(status, "value", status) != "ACTIVE":
            return
        end = _as_date(end_date)
        if end is not None and end < datetime.now(UTC).date():
            return
        start = _as_date(start_date)

        # PRN (``as_needed``) has no scheduled dose: creating a daily trigger
        # would both remind the patient wrongly and hand the escalation pass a
        # candidate it must then exclude (W2.0c review). No trigger at all.
        if is_as_needed(timing_data):
            return

        window_config: dict[str, Any] = {}
        if start is not None:
            window_config["start_date"] = start.isoformat()
        if end is not None:
            window_config["end_date"] = end.isoformat()

        if repeat_of(timing_data):
            cadence = schedule_of(timing_data)
            if cadence.kind == "unsupported":
                logger.info(
                    "No reminder trigger for medication %s: %s",
                    medication_id,
                    cadence.reason,
                )
                return
            times = times_of_day(timing_data)
            if not times:
                logger.info(
                    "No reminder trigger for medication %s: cadence has no timeOfDay",
                    medication_id,
                )
                return
            for at_time in times:
                clean_time = at_time[:5] if len(at_time) >= 5 else at_time
                config: dict[str, Any] = {
                    "at": clean_time,
                    "days": list(cadence.days),
                    "medication_name": medication_name,
                    **window_config,
                }
                if cadence.kind == "every_days" and cadence.every_days > 1:
                    config["every_days"] = cadence.every_days
                await cls.create_trigger(
                    patient_id=patient_id,
                    notification_type=NotificationType.MEDICATION_REMINDER,
                    trigger_type=TriggerType.RECURRING,
                    config=config,
                    title=f"Time to take your {medication_name}",
                    body=f"Please take your scheduled dose of {medication_name}.",
                    tenant_id=tenant_id,
                    reference_id=medication_id,
                )
            return

        # Legacy flat timing (``time_of_day`` / ``frequency``) — kept for
        # callers that predate the FHIR Timing shape.
        flat_times = timing_data.get("time_of_day", [])
        frequency = timing_data.get("frequency")
        flat_days = timing_data.get("days_of_week", [])

        if not isinstance(flat_times, list):
            flat_times = [flat_times]
        if not isinstance(flat_days, list):
            flat_days = [flat_days]

        if flat_times:
            for at_time in flat_times:
                clean_time = at_time[:5] if len(at_time) >= 5 else at_time
                await cls.create_trigger(
                    patient_id=patient_id,
                    notification_type=NotificationType.MEDICATION_REMINDER,
                    trigger_type=TriggerType.RECURRING,
                    config={
                        "at": clean_time,
                        "days": flat_days,
                        "medication_name": medication_name,
                        **window_config,
                    },
                    title=f"Time to take your {medication_name}",
                    body=f"Please take your scheduled dose of {medication_name}.",
                    tenant_id=tenant_id,
                    reference_id=medication_id,
                )
        elif frequency:
            await cls.create_trigger(
                patient_id=patient_id,
                notification_type=NotificationType.MEDICATION_REMINDER,
                trigger_type=TriggerType.RECURRING,
                config={
                    "interval_minutes": int(1440 / frequency),
                    "medication_name": medication_name,
                    **window_config,
                },
                title=f"Time to take your {medication_name}",
                body=f"Please take your scheduled dose of {medication_name}.",
                tenant_id=tenant_id,
                reference_id=medication_id,
            )

    @classmethod
    async def process_due_triggers(cls, session: AsyncSession | None = None):
        """Finds and processes all triggers that are due for execution.

        ``session`` lets the Celery periodic task inject a worker-scoped
        session bound to the ``NullPool`` engine.
        """
        if not DATABASE_AVAILABLE:
            return
        if session is None:
            async with AsyncSessionLocal() as own:
                await cls._run_due_triggers(own)
            return
        await cls._run_due_triggers(session)

    @classmethod
    async def _run_due_triggers(cls, session: AsyncSession):
        now = datetime.now(UTC)
        query = select(NotificationTrigger).where(
            and_(
                NotificationTrigger.enabled.is_(True),
                NotificationTrigger.next_trigger <= now,
            )
        )
        due_triggers = (await session.execute(query)).scalars().all()

        for trigger in due_triggers:
            try:
                window_start = _config_date(trigger.config, "start_date")
                window_end = _config_date(trigger.config, "end_date")
                if window_start is not None or window_end is not None:
                    # The prescription window can stop or delay this firing;
                    # a trigger without one keeps the original call shape.
                    zone = await cls.resolve_timezone(
                        trigger.config.get("timezone"),
                        trigger.patient_id,
                        trigger.tenant_id,
                        session,
                    )
                    zone_obj = zone_or_utc(zone)
                    due_at = trigger.next_trigger
                    if due_at.tzinfo is None:
                        due_at = due_at.replace(tzinfo=UTC)
                    due_local: date = due_at.astimezone(zone_obj).date()
                    if window_end is not None and due_local > window_end:
                        # The prescription finished; this trigger has no future
                        # occurrence and must stop firing (and escalating).
                        trigger.enabled = False
                        trigger.next_trigger = None
                        continue
                    if window_start is not None and due_local < window_start:
                        at_str = trigger.config.get("at")
                        if at_str:
                            trigger.next_trigger = cls.calculate_next_occurrence(
                                at_str,
                                trigger.config.get("days"),
                                timezone=zone,
                                now=wall_clock_utc(window_start, 0, 0, zone_obj)
                                - timedelta(seconds=1),
                            )
                        else:
                            local_due = due_at.astimezone(zone_obj)
                            trigger.next_trigger = wall_clock_utc(
                                window_start, local_due.hour, local_due.minute, zone_obj
                            )
                        continue
                await cls.fire_notification(trigger, session=session)
                trigger.last_triggered = now
                if trigger.trigger_type == TriggerType.RECURRING:
                    at_str = trigger.config.get("at")
                    if at_str:
                        zone = await cls.resolve_timezone(
                            trigger.config.get("timezone"),
                            trigger.patient_id,
                            trigger.tenant_id,
                            session,
                        )
                        every_days = int(trigger.config.get("every_days") or 1)
                        if every_days > 1 and not trigger.config.get("days"):
                            # Interval cadence (``1 per N days`` / ``1 per
                            # week``): the next dose is N days after this
                            # fire, at the same wall clock — never tomorrow.
                            trigger.next_trigger = cls._interval_occurrence(
                                now, at_str, every_days, zone
                            )
                        else:
                            trigger.next_trigger = cls.calculate_next_occurrence(
                                at_str, trigger.config.get("days"), timezone=zone
                            )
                    else:
                        interval_mins = trigger.config.get("interval_minutes", 1440)
                        trigger.next_trigger = now + timedelta(minutes=interval_mins)
                else:
                    trigger.enabled = False
                    trigger.next_trigger = None
            except Exception as e:
                logger.exception("Failed to process trigger %s: %s", trigger.id, e)
                await session.rollback()

        await session.commit()

    @staticmethod
    async def is_app_bound(
        session: AsyncSession,
        patient_id: str | UUID | None,
        tenant_id: str | UUID | None = None,
    ) -> bool:
        """Whether the patient's companion app owns its medication reminders.

        App-bound means the patient has a confirmed, fresh push endpoint
        registered through a bridge integration bound to **this** patient:
        ``integration_id`` set (the user-session registration path leaves it
        NULL), the integration's ``patient_id`` equals the patient and its
        status is ACTIVE, ``is_active`` true, no pending challenge,
        ``reminders_enabled`` true (the app actually schedules), and
        ``last_seen_at`` inside ``NOTIFICATION_APP_BOUND_FRESHNESS_DAYS``.
        Detection reads the endpoint table on every pass, so deactivating or
        ageing out the endpoint restores server reminders immediately.
        """
        if patient_id is None:
            return False
        from app.core.config import get_settings
        from app.models.enums import IntegrationStatus
        from app.models.fhir.patient import Patient
        from app.models.notification import MobilePushTarget
        from app.models.user_integration import UserIntegration

        freshness_days = int(get_settings().NOTIFICATION_APP_BOUND_FRESHNESS_DAYS)
        cutoff = datetime.now(UTC) - timedelta(days=freshness_days)
        patient_uuid = UUID(str(patient_id))

        stmt = (
            select(MobilePushTarget.id)
            .join(Patient, Patient.user_id == MobilePushTarget.user_id)
            .join(UserIntegration, UserIntegration.id == MobilePushTarget.integration_id)
            .where(
                Patient.id == patient_uuid,
                UserIntegration.patient_id == Patient.id,
                UserIntegration.status == IntegrationStatus.ACTIVE,
                MobilePushTarget.is_active.is_(True),
                MobilePushTarget.challenge_id.is_(None),
                MobilePushTarget.reminders_enabled.is_(True),
                MobilePushTarget.last_seen_at.is_not(None),
                MobilePushTarget.last_seen_at >= cutoff,
            )
        )
        if tenant_id is not None:
            tenant_uuid = UUID(str(tenant_id))
            stmt = stmt.where(
                Patient.tenant_id == tenant_uuid,
                MobilePushTarget.tenant_id == tenant_uuid,
                UserIntegration.tenant_id == tenant_uuid,
            )
        return (await session.execute(stmt)).first() is not None

    @classmethod
    async def should_suppress_medication_reminder(
        cls,
        *,
        notification_type: NotificationType,
        patient_id: str | UUID | None,
        tenant_id: str | UUID | None,
        app_bound_suppressible: bool = False,
        session: AsyncSession | None = None,
    ) -> bool:
        """Whether the device, not the server, should deliver this reminder.

        Channel ownership (W2.0.7): a medication reminder for an app-bound
        patient is skipped at the emission decision point. The trigger row is
        left untouched (the schedule still advances), so turning the app off
        restores server reminders on the next pass. ``app_bound_suppressible``
        is the caller's explicit opt-in and defaults to ``False``: only the
        scheduled medication-reminder path passes ``True``; escalation and
        every future emitter must inherit the safe default of emitting. The
        operator flag
        ``NOTIFICATION_SUPPRESS_APP_BOUND_MEDICATION_REMINDERS`` disables the
        rule; only ``MEDICATION_REMINDER`` is affected — result, security and
        system kinds always emit.
        """
        if notification_type != NotificationType.MEDICATION_REMINDER:
            return False
        if not app_bound_suppressible or patient_id is None:
            return False
        from app.core.config import get_settings

        if not getattr(
            get_settings(),
            "NOTIFICATION_SUPPRESS_APP_BOUND_MEDICATION_REMINDERS",
            True,
        ):
            return False
        if session is None:
            async with AsyncSessionLocal() as owned:
                if not await cls.is_app_bound(owned, patient_id, tenant_id):
                    return False
                await cls._audit_suppression(notification_type, patient_id, tenant_id, owned)
                await owned.commit()
                return True
        if not await cls.is_app_bound(session, patient_id, tenant_id):
            return False
        await cls._audit_suppression(notification_type, patient_id, tenant_id, session)
        return True

    @staticmethod
    async def _audit_suppression(
        notification_type: NotificationType,
        patient_id: str | UUID | None,
        tenant_id: str | UUID | None,
        session: AsyncSession,
    ) -> None:
        """Record a PHI-free audit row for a suppressed reminder.

        The row carries the notification kind, the patient id and the reason
        code only — never a medication name or free-text reminder content.
        """
        from app.services.audit.audit_service import log_audit_action

        logger.info(
            "Medication reminder suppressed for app-bound patient %s (kind=%s, reason=app_bound)",
            patient_id,
            notification_type.value,
        )
        try:
            await log_audit_action(
                tenant_id=UUID(str(tenant_id)) if tenant_id else None,
                user_id=None,
                action="notification.suppress_medication_reminder",
                resource_type="medication_reminder",
                resource_id=UUID(str(patient_id)) if patient_id else None,
                outcome="ok",
                new_value={
                    "kind": notification_type.value,
                    "reason_code": "app_bound",
                },
                session=session,
            )
        except Exception:
            logger.exception(
                "Failed to audit suppressed medication reminder for patient %s",
                patient_id,
            )

    @classmethod
    async def fire_notification(
        cls,
        trigger: NotificationTrigger,
        session: AsyncSession | None = None,
    ) -> None:
        """Emit a SCHEDULED notification for a trigger via the unified service.

        ``session`` is forwarded to :func:`emit` so the Celery beat task can
        inject its worker-scoped ``NullPool`` session (avoiding the asyncpg
        loop-affinity crash). When omitted, ``emit`` opens its own session.

        ``emit`` owns the app-bound channel-ownership decision, so a
        suppressed reminder still advances the trigger schedule.
        """
        from app.services.notifications.notification_service import emit

        targets = []
        if trigger.patient_id:
            targets.append({"kind": RecipientKind.PATIENT.value, "id": str(trigger.patient_id)})
        elif trigger.tenant_id:
            targets.append({"kind": RecipientKind.TENANT.value, "id": str(trigger.tenant_id)})

        payload: dict[str, Any] = {
            "reference_id": str(trigger.reference_id) if trigger.reference_id else None,
            "trigger_config": trigger.config,
        }
        config = trigger.config or {}
        medication_name = config.get("medication_name")
        if (
            trigger.notification_type == NotificationType.MEDICATION_REMINDER
            and isinstance(medication_name, str)
            and medication_name
            and trigger.title == f"Time to take your {medication_name}"
            and trigger.body == f"Please take your scheduled dose of {medication_name}."
        ):
            payload["i18n"] = {
                "key": "medication_reminder",
                "params": {"medication": medication_name},
            }

        await emit(
            source=NotificationSource.SCHEDULED,
            type=trigger.notification_type,
            category=NotificationCategory.REMINDER,
            severity=NotificationSeverity.INFO,
            title=trigger.title,
            body=trigger.body,
            patient_id=trigger.patient_id,
            tenant_id=trigger.tenant_id,
            targets=targets,
            payload=payload,
            source_ref={"trigger_id": str(trigger.id)},
            trigger_id=trigger.id,
            session=session,
            app_bound_suppressible=(
                trigger.notification_type == NotificationType.MEDICATION_REMINDER
            ),
        )
