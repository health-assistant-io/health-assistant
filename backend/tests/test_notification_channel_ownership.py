"""Channel ownership for medication reminders (W2.0.7).

A patient is **app-bound** when their user has at least one confirmed push
endpoint registered through a bridge integration (``integration_id`` set,
``is_active`` true, no pending challenge). The device owns that patient's
medication reminders: the scheduled trigger still fires and advances, but the
server suppresses the ``MEDICATION_REMINDER`` fan-out at the decision point.
Deactivating the endpoint restores server reminders on the next pass, and
result/security/system kinds are never suppressed.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.enums import (
    NotificationType,
    TriggerType,
)
from app.models.fhir.patient import Patient
from app.models.notification import MobilePushTarget, Notification, NotificationTrigger
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.notifications import notification_manager as nm
from app.services.notifications import notification_service

# ---------------------------------------------------------------------------
# Fake clock
# ---------------------------------------------------------------------------

_FROZEN = {"now": datetime(2026, 12, 10, 9, 0, tzinfo=UTC)}


class _FrozenDatetime(datetime):
    """A ``datetime`` whose ``now()`` follows the test's fake clock."""

    @classmethod
    def now(cls, tz=None):
        value = _FROZEN["now"]
        return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)


@pytest.fixture
def frozen_clock(monkeypatch):
    _FROZEN["now"] = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(nm, "datetime", _FrozenDatetime)
    return _FROZEN


# ---------------------------------------------------------------------------
# Scene helpers
# ---------------------------------------------------------------------------


async def _make_scene(*, with_endpoint: bool, integration_bound: bool = True) -> dict:
    """Create a tenant, user, patient, bridge integration and due trigger."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(
            TenantModel(
                id=tenant_id,
                name=f"Channel ownership {tenant_id.hex[:6]}",
                slug=f"ch-{tenant_id.hex[:8]}",
            )
        )
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"ch-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name=[{"text": "Channel Patient"}],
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
        await db.flush()
        if with_endpoint:
            db.add(
                MobilePushTarget(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    user_id=user_id,
                    integration_id=integration_id if integration_bound else None,
                    device_id=f"device-{uuid.uuid4().hex[:8]}",
                    platform="unifiedpush",
                    endpoint_url="https://ntfy.example.test/channel",
                    is_active=True,
                    challenge_id=None,
                )
            )
        trigger = NotificationTrigger(
            tenant_id=tenant_id,
            patient_id=patient_id,
            trigger_type=TriggerType.RECURRING,
            notification_type=NotificationType.MEDICATION_REMINDER,
            config={"at": "09:00", "timezone": "UTC"},
            title="Time for a scheduled dose",
            body=None,
            enabled=True,
            next_trigger=_FROZEN["now"] - timedelta(minutes=1),
        )
        db.add(trigger)
        await db.commit()
        await db.refresh(trigger)
        return {
            "tenant_id": tenant_id,
            "user_id": user_id,
            "patient_id": patient_id,
            "integration_id": integration_id,
            "trigger_id": trigger.id,
        }


async def _add_due_trigger(patient_id, tenant_id, notification_type) -> None:
    async with AsyncSessionLocal() as db:
        db.add(
            NotificationTrigger(
                tenant_id=tenant_id,
                patient_id=patient_id,
                trigger_type=TriggerType.RECURRING,
                notification_type=notification_type,
                config={"at": "09:00", "timezone": "UTC"},
                title="Other kind",
                enabled=True,
                next_trigger=_FROZEN["now"] - timedelta(minutes=1),
            )
        )
        await db.commit()


async def _run_pass() -> None:
    async with AsyncSessionLocal() as session:
        await nm.NotificationManager.process_due_triggers(session=session)


async def _notifications(patient_id) -> list[Notification]:
    async with AsyncSessionLocal() as db:
        return list(
            (await db.execute(select(Notification).where(Notification.patient_id == patient_id)))
            .scalars()
            .all()
        )


async def _suppression_audits(patient_id) -> list[AuditEvent]:
    async with AsyncSessionLocal() as db:
        return list(
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "notification.suppress_medication_reminder",
                        AuditEvent.resource_id == patient_id,
                    )
                )
            )
            .scalars()
            .all()
        )


async def _reload_trigger(trigger_id) -> NotificationTrigger:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(
                select(NotificationTrigger).where(NotificationTrigger.id == trigger_id)
            )
        ).scalar_one()


async def _deactivate_endpoints(user_id) -> None:
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(select(MobilePushTarget).where(MobilePushTarget.user_id == user_id))
        ).scalars()
        for row in rows:
            row.is_active = False
        await db.commit()


@pytest.fixture(autouse=True)
def _isolate_push(monkeypatch):
    """No Redis / Celery in these tests."""
    monkeypatch.setattr(notification_service, "publish_message", AsyncMock())
    monkeypatch.setattr("app.workers.tasks.deliver_notification.delay", lambda *a, **k: None)


# ---------------------------------------------------------------------------
# Suppression + restoration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_app_bound_patient_suppresses_then_restores_after_endpoint_removal(
    frozen_clock,
):
    scene = await _make_scene(with_endpoint=True)

    await _run_pass()

    # No reminder notification; the trigger survives and keeps its schedule.
    assert await _notifications(scene["patient_id"]) == []
    trigger = await _reload_trigger(scene["trigger_id"])
    assert trigger.enabled is True
    assert trigger.next_trigger == datetime(2026, 12, 11, 9, 0, tzinfo=UTC)

    # The suppression is audited with kind/patient/reason only (no PHI).
    audits = await _suppression_audits(scene["patient_id"])
    assert len(audits) == 1
    assert audits[0].new_value == {
        "kind": NotificationType.MEDICATION_REMINDER.value,
        "reason_code": "app_bound",
    }

    # Remove the app binding: the next pass restores the server reminder.
    await _deactivate_endpoints(scene["user_id"])
    frozen_clock["now"] = datetime(2026, 12, 11, 9, 0, 5, tzinfo=UTC)
    await _run_pass()

    notifications = await _notifications(scene["patient_id"])
    assert len(notifications) == 1
    assert notifications[0].type == NotificationType.MEDICATION_REMINDER


@pytest.mark.asyncio
async def test_non_bound_patient_keeps_server_reminder(frozen_clock):
    scene = await _make_scene(with_endpoint=False)

    await _run_pass()

    notifications = await _notifications(scene["patient_id"])
    assert len(notifications) == 1
    assert notifications[0].type == NotificationType.MEDICATION_REMINDER
    assert await _suppression_audits(scene["patient_id"]) == []


@pytest.mark.asyncio
async def test_user_session_endpoint_without_integration_is_not_app_bound(frozen_clock):
    scene = await _make_scene(with_endpoint=True, integration_bound=False)

    await _run_pass()

    assert len(await _notifications(scene["patient_id"])) == 1
    assert await _suppression_audits(scene["patient_id"]) == []


@pytest.mark.asyncio
async def test_pending_challenge_endpoint_is_not_app_bound(frozen_clock):
    scene = await _make_scene(with_endpoint=True)
    async with AsyncSessionLocal() as db:
        target = (
            await db.execute(
                select(MobilePushTarget).where(MobilePushTarget.user_id == scene["user_id"])
            )
        ).scalar_one()
        target.challenge_id = "pending-challenge"
        target.is_active = True
        await db.commit()

    await _run_pass()

    assert len(await _notifications(scene["patient_id"])) == 1


# ---------------------------------------------------------------------------
# Other kinds are never suppressed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "notification_type",
    [
        NotificationType.BIOMARKER_THRESHOLD,
        NotificationType.SECURITY_EVENT,
        NotificationType.SYSTEM_BROADCAST,
    ],
)
async def test_other_kinds_still_emit_for_app_bound_patient(frozen_clock, notification_type):
    scene = await _make_scene(with_endpoint=True)
    await _add_due_trigger(scene["patient_id"], scene["tenant_id"], notification_type)

    await _run_pass()

    notifications = await _notifications(scene["patient_id"])
    assert [n.type for n in notifications] == [notification_type]
    # Only the overdue medication trigger was suppressed — never this kind.
    audits = await _suppression_audits(scene["patient_id"])
    assert [a.new_value["kind"] for a in audits] == [NotificationType.MEDICATION_REMINDER.value]


# ---------------------------------------------------------------------------
# Operator override
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_operator_flag_off_keeps_server_reminder(frozen_clock, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(
        get_settings(),
        "NOTIFICATION_SUPPRESS_APP_BOUND_MEDICATION_REMINDERS",
        False,
    )
    scene = await _make_scene(with_endpoint=True)

    await _run_pass()

    notifications = await _notifications(scene["patient_id"])
    assert len(notifications) == 1
    assert notifications[0].type == NotificationType.MEDICATION_REMINDER
    assert await _suppression_audits(scene["patient_id"]) == []
