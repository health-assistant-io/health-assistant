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

import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.enums import (
    NotificationCategory,
    NotificationSource,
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


async def _make_scene(
    *,
    with_endpoint: bool,
    integration_bound: bool = True,
    reminders_enabled: bool | None = True,
) -> dict:
    """Create a tenant, user, patient, bridge integration and due trigger.

    ``reminders_enabled=None`` omits the column on insert, modelling an older
    app that does not send the capability (the server default is false).
    """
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
            target_kwargs = {
                "id": uuid.uuid4(),
                "tenant_id": tenant_id,
                "user_id": user_id,
                "integration_id": integration_id if integration_bound else None,
                "device_id": f"device-{uuid.uuid4().hex[:8]}",
                "platform": "unifiedpush",
                "endpoint_url": "https://ntfy.example.test/channel",
                "is_active": True,
                "challenge_id": None,
                "last_seen_at": _FROZEN["now"] - timedelta(hours=1),
            }
            if reminders_enabled is not None:
                target_kwargs["reminders_enabled"] = reminders_enabled
            db.add(MobilePushTarget(**target_kwargs))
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


async def _register_via_bridge(integration_id, payload: dict):
    """Drive the real bridge register-device path (body parsing + storage)."""
    from app.extensions.builtin.health_assistant_bridge.provider import (
        HealthAssistantBridgeProvider,
    )

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    request = AsyncMock()
    request.json = AsyncMock(return_value=payload)
    request.query_params = {}
    return await HealthAssistantBridgeProvider().handle_api_request(
        integration=integration,
        path="notifications/register-device",
        method="POST",
        request=request,
    )


async def _load_target(user_id, device_id) -> MobilePushTarget:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(
                select(MobilePushTarget).where(
                    MobilePushTarget.user_id == user_id,
                    MobilePushTarget.device_id == device_id,
                )
            )
        ).scalar_one()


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
async def test_reminders_disabled_endpoint_keeps_server_reminder(frozen_clock):
    """A bound device with local reminders off must not create a silent gap."""
    scene = await _make_scene(with_endpoint=True, reminders_enabled=False)

    await _run_pass()

    notifications = await _notifications(scene["patient_id"])
    assert [n.type for n in notifications] == [NotificationType.MEDICATION_REMINDER]
    assert await _suppression_audits(scene["patient_id"]) == []


@pytest.mark.asyncio
async def test_older_app_without_reminders_flag_keeps_server_reminder(frozen_clock):
    """An absent capability field defaults to false — the server keeps sending."""
    scene = await _make_scene(with_endpoint=True, reminders_enabled=None)

    await _run_pass()

    notifications = await _notifications(scene["patient_id"])
    assert [n.type for n in notifications] == [NotificationType.MEDICATION_REMINDER]
    assert await _suppression_audits(scene["patient_id"]) == []


@pytest.mark.asyncio
async def test_reminders_flag_flips_false_and_next_pass_resumes(frozen_clock):
    scene = await _make_scene(with_endpoint=True, reminders_enabled=True)

    await _run_pass()
    assert await _notifications(scene["patient_id"]) == []

    async with AsyncSessionLocal() as db:
        target = (
            await db.execute(
                select(MobilePushTarget).where(MobilePushTarget.user_id == scene["user_id"])
            )
        ).scalar_one()
        target.reminders_enabled = False
        await db.commit()

    frozen_clock["now"] = datetime(2026, 12, 11, 9, 0, 5, tzinfo=UTC)
    await _run_pass()

    notifications = await _notifications(scene["patient_id"])
    assert [n.type for n in notifications] == [NotificationType.MEDICATION_REMINDER]


# ---------------------------------------------------------------------------
# Register-device capability field (the B0 handshake)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sent_flag", "expected"),
    [(True, True), (False, False), (None, False)],
)
async def test_register_device_stores_reminders_enabled(
    frozen_clock, monkeypatch, sent_flag, expected
):
    scene = await _make_scene(with_endpoint=False)
    device_id = f"cap-{uuid.uuid4().hex[:8]}"
    payload = {
        "device_id": device_id,
        "platform": "unifiedpush",
        "endpoint_url": "https://ntfy.example.test/capability",
    }
    if sent_flag is not None:
        payload["reminders_enabled"] = sent_flag

    async def fake_send(target, challenge_payload):
        return None

    monkeypatch.setattr(
        "app.services.notifications.mobile_push_service.send_unifiedpush",
        fake_send,
    )

    response = await _register_via_bridge(scene["integration_id"], payload)

    assert response.status_code == 202
    target = await _load_target(scene["user_id"], device_id)
    assert target.reminders_enabled is expected


@pytest.mark.asyncio
async def test_register_device_rejects_non_boolean_reminders_enabled(frozen_clock, monkeypatch):
    from app.extensions.sdk import BridgeError

    scene = await _make_scene(with_endpoint=False)

    async def fake_send(target, challenge_payload):
        return None

    monkeypatch.setattr(
        "app.services.notifications.mobile_push_service.send_unifiedpush",
        fake_send,
    )

    with pytest.raises(BridgeError) as exc:
        await _register_via_bridge(
            scene["integration_id"],
            {
                "device_id": "cap-bad",
                "platform": "unifiedpush",
                "endpoint_url": "https://ntfy.example.test/bad",
                "reminders_enabled": "true",
            },
        )
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_register_device_refreshes_reminders_enabled(frozen_clock, monkeypatch):
    scene = await _make_scene(with_endpoint=False)
    device_id = "cap-refresh"
    payload = {
        "device_id": device_id,
        "platform": "unifiedpush",
        "endpoint_url": "https://ntfy.example.test/capability-refresh",
        "reminders_enabled": True,
    }

    async def fake_send(target, challenge_payload):
        return None

    monkeypatch.setattr(
        "app.services.notifications.mobile_push_service.send_unifiedpush",
        fake_send,
    )

    await _register_via_bridge(scene["integration_id"], payload)
    assert (await _load_target(scene["user_id"], device_id)).reminders_enabled is True

    payload["reminders_enabled"] = False
    await _register_via_bridge(scene["integration_id"], payload)
    assert (await _load_target(scene["user_id"], device_id)).reminders_enabled is False


@pytest.mark.asyncio
async def test_register_device_stores_a_valid_iana_timezone(frozen_clock, monkeypatch):
    scene = await _make_scene(with_endpoint=False)
    device_id = f"tz-{uuid.uuid4().hex[:8]}"

    async def fake_send(target, challenge_payload):
        return None

    monkeypatch.setattr(
        "app.services.notifications.mobile_push_service.send_unifiedpush",
        fake_send,
    )
    payload = {
        "device_id": device_id,
        "platform": "unifiedpush",
        "endpoint_url": "https://ntfy.example.test/timezone",
        "timezone": "Europe/Athens",
    }
    response = await _register_via_bridge(scene["integration_id"], payload)
    assert response.status_code == 202
    assert (await _load_target(scene["user_id"], device_id)).timezone == "Europe/Athens"

    # A later heartbeat without the field keeps the stored zone.
    payload.pop("timezone")
    await _register_via_bridge(scene["integration_id"], payload)
    assert (await _load_target(scene["user_id"], device_id)).timezone == "Europe/Athens"


@pytest.mark.asyncio
async def test_register_device_rejects_an_unknown_timezone(frozen_clock, monkeypatch):
    from app.extensions.sdk import BridgeError

    scene = await _make_scene(with_endpoint=False)

    async def fake_send(target, challenge_payload):
        return None

    monkeypatch.setattr(
        "app.services.notifications.mobile_push_service.send_unifiedpush",
        fake_send,
    )
    with pytest.raises(BridgeError) as exc:
        await _register_via_bridge(
            scene["integration_id"],
            {
                "device_id": "tz-bad",
                "platform": "unifiedpush",
                "endpoint_url": "https://ntfy.example.test/bad-zone",
                "timezone": "Mars/Olympus_Mons",
            },
        )
    assert exc.value.status_code == 400
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(MobilePushTarget).where(
                    MobilePushTarget.user_id == scene["user_id"],
                    MobilePushTarget.device_id == "tz-bad",
                )
            )
        ).scalars()
        assert list(rows) == []


async def _add_device_target(
    scene: dict,
    *,
    device_id: str,
    endpoint_url: str,
    is_active: bool = True,
    challenge_id: str | None = None,
    reminders_enabled: bool = False,
    timezone: str | None = None,
    last_seen_at: datetime | None = None,
) -> uuid.UUID:
    target_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            MobilePushTarget(
                id=target_id,
                tenant_id=scene["tenant_id"],
                user_id=scene["user_id"],
                integration_id=scene["integration_id"],
                device_id=device_id,
                platform="unifiedpush",
                endpoint_url=endpoint_url,
                is_active=is_active,
                challenge_id=challenge_id,
                reminders_enabled=reminders_enabled,
                timezone=timezone,
                last_seen_at=last_seen_at or datetime.now(UTC) - timedelta(days=2),
            )
        )
        await db.commit()
    return target_id


@pytest.mark.asyncio
async def test_confirmed_endpoint_heartbeat_refreshes_without_a_challenge(monkeypatch):
    scene = await _make_scene(with_endpoint=False)
    device_id = "heartbeat-device"
    endpoint = "https://ntfy.example.test/heartbeat"
    target_id = await _add_device_target(
        scene,
        device_id=device_id,
        endpoint_url=endpoint,
        reminders_enabled=False,
        timezone="UTC",
    )

    async def must_not_send(target, challenge_payload):
        raise AssertionError("a confirmed heartbeat must not push a challenge")

    monkeypatch.setattr(
        "app.services.notifications.mobile_push_service.send_unifiedpush",
        must_not_send,
    )
    response = await _register_via_bridge(
        scene["integration_id"],
        {
            "device_id": device_id,
            "platform": "unifiedpush",
            "endpoint_url": endpoint,
            "reminders_enabled": True,
            "timezone": "Europe/Athens",
        },
    )

    assert response.status_code == 200
    body = json.loads(response.body)
    assert body["confirmed"] is True
    assert "challenge_id" not in body

    async with AsyncSessionLocal() as db:
        target = await db.get(MobilePushTarget, target_id)
    assert target.is_active is True
    assert target.challenge_id is None
    assert target.reminders_enabled is True
    assert target.timezone == "Europe/Athens"
    assert target.last_seen_at > datetime.now(UTC) - timedelta(minutes=1)


@pytest.mark.asyncio
async def test_changed_endpoint_url_still_requires_a_challenge(monkeypatch):
    scene = await _make_scene(with_endpoint=False)
    device_id = "changed-url-device"
    target_id = await _add_device_target(
        scene,
        device_id=device_id,
        endpoint_url="https://ntfy.example.test/old",
    )

    async def fake_send(target, challenge_payload):
        return None

    monkeypatch.setattr(
        "app.services.notifications.mobile_push_service.send_unifiedpush",
        fake_send,
    )
    response = await _register_via_bridge(
        scene["integration_id"],
        {
            "device_id": device_id,
            "platform": "unifiedpush",
            "endpoint_url": "https://ntfy.example.test/new",
        },
    )

    assert response.status_code == 202
    assert json.loads(response.body)["pending"] is True

    async with AsyncSessionLocal() as db:
        target = await db.get(MobilePushTarget, target_id)
    assert target.endpoint_url == "https://ntfy.example.test/new"
    assert target.is_active is False
    assert target.challenge_id is not None


@pytest.mark.asyncio
async def test_pending_endpoint_still_requires_a_challenge(monkeypatch):
    scene = await _make_scene(with_endpoint=False)
    device_id = "pending-device"
    endpoint = "https://ntfy.example.test/pending"
    target_id = await _add_device_target(
        scene,
        device_id=device_id,
        endpoint_url=endpoint,
        is_active=False,
        challenge_id="old-challenge",
    )

    async def fake_send(target, challenge_payload):
        return None

    monkeypatch.setattr(
        "app.services.notifications.mobile_push_service.send_unifiedpush",
        fake_send,
    )
    response = await _register_via_bridge(
        scene["integration_id"],
        {
            "device_id": device_id,
            "platform": "unifiedpush",
            "endpoint_url": endpoint,
            "reminders_enabled": True,
        },
    )

    assert response.status_code == 202
    new_challenge = json.loads(response.body)["challenge_id"]
    assert new_challenge != "old-challenge"

    async with AsyncSessionLocal() as db:
        target = await db.get(MobilePushTarget, target_id)
    assert target.is_active is False
    assert target.challenge_id == new_challenge


# ---------------------------------------------------------------------------
# Non-binding cases
# ---------------------------------------------------------------------------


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


@pytest.mark.asyncio
async def test_stale_endpoint_resumes_server_reminder(frozen_clock):
    scene = await _make_scene(with_endpoint=True)
    async with AsyncSessionLocal() as db:
        target = (
            await db.execute(
                select(MobilePushTarget).where(MobilePushTarget.user_id == scene["user_id"])
            )
        ).scalar_one()
        target.last_seen_at = _FROZEN["now"] - timedelta(days=8)
        await db.commit()

    await _run_pass()

    assert len(await _notifications(scene["patient_id"])) == 1
    assert await _suppression_audits(scene["patient_id"]) == []


@pytest.mark.asyncio
async def test_app_binding_is_scoped_to_the_integrations_patient(frozen_clock):
    """One user owning two patients must not make the sibling app-bound."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    bound_id = uuid.uuid4()
    sibling_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(
            TenantModel(
                id=tenant_id,
                name=f"Two patients {tenant_id.hex[:6]}",
                slug=f"tp-{tenant_id.hex[:8]}",
            )
        )
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"tp-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        for patient_id in (bound_id, sibling_id):
            db.add(
                Patient(
                    id=patient_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    name=[{"text": "Sibling Patient"}],
                    gender="UNKNOWN",
                )
            )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=bound_id,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
            )
        )
        await db.flush()
        db.add(
            MobilePushTarget(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                user_id=user_id,
                integration_id=integration_id,
                device_id=f"device-{uuid.uuid4().hex[:8]}",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/sibling",
                is_active=True,
                challenge_id=None,
                reminders_enabled=True,
                last_seen_at=_FROZEN["now"] - timedelta(hours=1),
            )
        )
        for patient_id in (bound_id, sibling_id):
            db.add(
                NotificationTrigger(
                    tenant_id=tenant_id,
                    patient_id=patient_id,
                    trigger_type=TriggerType.RECURRING,
                    notification_type=NotificationType.MEDICATION_REMINDER,
                    config={"at": "09:00", "timezone": "UTC"},
                    title="Time for a scheduled dose",
                    enabled=True,
                    next_trigger=_FROZEN["now"] - timedelta(minutes=1),
                )
            )
        await db.commit()

    await _run_pass()

    assert await _notifications(bound_id) == []
    assert [n.type for n in await _notifications(sibling_id)] == [
        NotificationType.MEDICATION_REMINDER
    ]
    assert [a.resource_id for a in await _suppression_audits(bound_id)] == [bound_id]


@pytest.mark.asyncio
async def test_app_bound_suppressible_false_passes_for_the_same_patient(frozen_clock):
    scene = await _make_scene(with_endpoint=True)
    targets = [{"kind": "PATIENT", "id": str(scene["patient_id"])}]

    suppressed = await notification_service.emit(
        source=NotificationSource.SCHEDULED,
        type=NotificationType.MEDICATION_REMINDER,
        category=NotificationCategory.REMINDER,
        title="Scheduled reminder (opt-in)",
        patient_id=scene["patient_id"],
        tenant_id=scene["tenant_id"],
        targets=targets,
        app_bound_suppressible=True,
    )
    assert suppressed is None

    escalation = await notification_service.emit(
        source=NotificationSource.SCHEDULED,
        type=NotificationType.MEDICATION_REMINDER,
        category=NotificationCategory.REMINDER,
        title="Missed-dose escalation",
        patient_id=scene["patient_id"],
        tenant_id=scene["tenant_id"],
        targets=targets,
        app_bound_suppressible=False,
    )
    assert escalation is not None
    assert escalation.type == NotificationType.MEDICATION_REMINDER


@pytest.mark.asyncio
async def test_new_emitter_without_flag_is_not_suppressed(frozen_clock):
    """Silence is opt-in: a future emitter inherits the emit default."""
    scene = await _make_scene(with_endpoint=True)

    notification = await notification_service.emit(
        source=NotificationSource.SCHEDULED,
        type=NotificationType.MEDICATION_REMINDER,
        category=NotificationCategory.REMINDER,
        title="New emitter, no flag",
        patient_id=scene["patient_id"],
        tenant_id=scene["tenant_id"],
        targets=[{"kind": "PATIENT", "id": str(scene["patient_id"])}],
    )

    assert notification is not None
    assert notification.type == NotificationType.MEDICATION_REMINDER
    assert await _suppression_audits(scene["patient_id"]) == []


@pytest.mark.asyncio
async def test_app_bound_check_failure_fails_open(frozen_clock, monkeypatch):
    """A DB/ownership-check error must not drop the reminder."""
    scene = await _make_scene(with_endpoint=True)

    async def boom(*args, **kwargs):
        raise RuntimeError("db down; SELECT secret FROM mobile_push_targets")

    monkeypatch.setattr(
        nm.NotificationManager,
        "should_suppress_medication_reminder",
        boom,
    )

    async with AsyncSessionLocal() as session:
        notification = await notification_service.emit(
            source=NotificationSource.SCHEDULED,
            type=NotificationType.MEDICATION_REMINDER,
            category=NotificationCategory.REMINDER,
            title="Scheduled reminder despite check failure",
            patient_id=scene["patient_id"],
            tenant_id=scene["tenant_id"],
            targets=[{"kind": "PATIENT", "id": str(scene["patient_id"])}],
            app_bound_suppressible=True,
            session=session,
        )

    assert notification is not None
    assert notification.type == NotificationType.MEDICATION_REMINDER


@pytest.mark.asyncio
async def test_dispatch_prunes_a_stale_failing_target(frozen_clock, monkeypatch):
    scene = await _make_scene(with_endpoint=False)
    stale_id = uuid.uuid4()
    fresh_id = uuid.uuid4()
    real_now = datetime.now(UTC)
    async with AsyncSessionLocal() as db:
        db.add(
            MobilePushTarget(
                id=stale_id,
                tenant_id=scene["tenant_id"],
                user_id=scene["user_id"],
                device_id="stale-device",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/stale",
                is_active=True,
                last_seen_at=real_now - timedelta(days=10),
            )
        )
        db.add(
            MobilePushTarget(
                id=fresh_id,
                tenant_id=scene["tenant_id"],
                user_id=scene["user_id"],
                device_id="fresh-device",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/fresh",
                is_active=True,
                last_seen_at=real_now - timedelta(hours=1),
            )
        )
        await db.commit()

    from app.services.notifications import mobile_push_service as svc

    async def failing_send(target, payload):
        raise RuntimeError("endpoint gone")

    monkeypatch.setattr(svc, "send_unifiedpush", failing_send)
    async with AsyncSessionLocal() as db:
        results = await svc.dispatch(db, user_id=scene["user_id"], payload={"title": "x"})
        await db.commit()

    assert {r["device_id"] for r in results if r["status"] == "failed"} == {
        "stale-device",
        "fresh-device",
    }
    async with AsyncSessionLocal() as db:
        stale = (
            await db.execute(select(MobilePushTarget).where(MobilePushTarget.id == stale_id))
        ).scalar_one()
        fresh = (
            await db.execute(select(MobilePushTarget).where(MobilePushTarget.id == fresh_id))
        ).scalar_one()
    assert stale.is_active is False
    assert fresh.is_active is True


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
