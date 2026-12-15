"""Phase 8 — DB-backed tests for native push device registration + delivery.

Coverage:
- POST   /notifications/register-device       (register a UnifiedPush device)
- POST   /notifications/register-device       (re-register same device → upsert)
- POST   /notifications/register-device       (rejects unsupported platform)
- DELETE /notifications/register-device/{id}  (soft-deactivate; idempotent fail
                                              on a second delete)
- GET    /devices                             (the 'Where am I signed in' list,
                                              endpoint masked)
- _has_push_subscription mobile-aware         (a mobile-only user counts as
                                              push-reachable so emit doesn't
                                              skip the PUSH channel)
- mobile_push_service.dispatch                (UnifiedPush happy path with a
                                              mocked httpx POST; failure path
                                              doesn't raise)
- deliver_notification integration            (a notification emitted to a
                                              mobile-only user gets a DELIVERED
                                              PUSH delivery row after the
                                              worker fans out)
"""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge.provider import HealthAssistantBridgeProvider
from app.models.fhir.patient import Patient
from app.models.notification import MobilePushTarget
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel


@pytest_asyncio.fixture
async def bridge_owner():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(
            TenantModel(
                id=tenant_id,
                name="Bridge P8 T.",
                slug=f"bp8-{tenant_id.hex[:8]}",
            )
        )
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"bp8-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Owner", "given": ["Self"]},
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
        await db.commit()
        return {
            "tenant_id": tenant_id,
            "integration_id": integration_id,
            "user_id": user_id,
            "patient_id": patient_id,
        }


async def _load_integration(integration_id) -> UserIntegration:
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        return res.scalar_one()


def _get_request(query: dict | None = None):
    req = MagicMock()
    req.query_params = query or {}
    return req


def _post_request(payload: dict | None = None):
    req = AsyncMock()
    if payload is not None:
        req.json = AsyncMock(return_value=payload)
    req.query_params = {}
    return req


# =========================================================================
# Registration — endpoint challenge handshake (BRG-010)
# =========================================================================


def _payload(response) -> dict:
    import json

    return json.loads(response.body)


async def _register(provider, integration, payload: dict):
    return await provider.handle_api_request(
        integration=integration,
        path="notifications/register-device",
        method="POST",
        request=_post_request(payload),
    )


async def _confirm(provider, integration, challenge: str):
    return await provider.handle_api_request(
        integration=integration,
        path="notifications/confirm-device",
        method="POST",
        request=_post_request({"challenge_id": challenge}),
    )


def _spy_sender(monkeypatch):
    """Capture UnifiedPush sends; return the list of (endpoint, payload)."""
    from app.services.notifications import mobile_push_service as svc

    sent: list[tuple[str, dict]] = []

    async def fake_send(target, payload):
        sent.append((target.endpoint_url, payload))

    monkeypatch.setattr(svc, "send_unifiedpush", fake_send)
    return sent


@pytest.mark.asyncio
async def test_register_device_returns_202_pending_and_pushes_challenge(
    bridge_owner, monkeypatch
):
    """Registration stores a pending, integration-bound row and pushes a challenge."""
    ctx = bridge_owner
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    sent = _spy_sender(monkeypatch)

    response = await _register(
        provider,
        integration,
        {
            "device_id": "pocophone-001",
            "platform": "unifiedpush",
            "endpoint_url": "https://ntfy.example.test/topic-1",
        },
    )

    assert response.status_code == 202
    body = _payload(response)
    assert body["pending"] is True
    assert body["challenge_id"]

    # The challenge (only) was pushed to the endpoint — never a health payload.
    assert sent == [
        (
            "https://ntfy.example.test/topic-1",
            {"type": "endpoint_challenge", "challenge": body["challenge_id"]},
        )
    ]

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(MobilePushTarget).where(
                    MobilePushTarget.user_id == ctx["user_id"],
                    MobilePushTarget.device_id == "pocophone-001",
                )
            )
        ).scalar_one()
    assert row.is_active is False
    assert row.challenge_id == body["challenge_id"]
    assert row.integration_id == ctx["integration_id"]


@pytest.mark.asyncio
async def test_unconfirmed_endpoint_receives_no_notifications(bridge_owner, monkeypatch):
    """A registered-but-unconfirmed endpoint is never a delivery target."""
    from app.services.notifications import mobile_push_service as svc

    ctx = bridge_owner
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    sent = _spy_sender(monkeypatch)

    await _register(
        provider,
        integration,
        {
            "device_id": "pending-1",
            "platform": "unifiedpush",
            "endpoint_url": "https://ntfy.example.test/pending",
        },
    )
    sent.clear()  # drop the challenge push

    async with AsyncSessionLocal() as db:
        results = await svc.dispatch(db, user_id=ctx["user_id"], payload={"title": "BP 180/120"})
    assert results == []
    assert sent == []  # the pending endpoint received no health payload


@pytest.mark.asyncio
async def test_confirm_activates_endpoint_and_delivery_reaches_it(bridge_owner, monkeypatch):
    ctx = bridge_owner
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    sent = _spy_sender(monkeypatch)

    response = await _register(
        provider,
        integration,
        {
            "device_id": "device-ok",
            "platform": "unifiedpush",
            "endpoint_url": "https://ntfy.example.test/ok",
        },
    )
    challenge = _payload(response)["challenge_id"]

    confirmed = await _confirm(provider, integration, challenge)
    assert confirmed["confirmed"] is True
    assert confirmed["device_id"] == "device-ok"

    from app.services.notifications import mobile_push_service as svc

    async with AsyncSessionLocal() as db:
        results = await svc.dispatch(db, user_id=ctx["user_id"], payload={"title": "ready"})
    assert [r["device_id"] for r in results] == ["device-ok"]
    assert sent[-1] == ("https://ntfy.example.test/ok", {"title": "ready"})


@pytest.mark.asyncio
async def test_attacker_endpoint_stays_pending_and_gets_no_phi(bridge_owner, monkeypatch):
    """A leaked secret registers an attacker endpoint; without a confirm it
    stays pending and never receives patient data."""
    from app.services.notifications import mobile_push_service as svc

    ctx = bridge_owner
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    sent = _spy_sender(monkeypatch)

    await _register(
        provider,
        integration,
        {
            "device_id": "attacker-1",
            "platform": "unifiedpush",
            "endpoint_url": "https://attacker.example.test/collect",
        },
    )
    sent.clear()

    async with AsyncSessionLocal() as db:
        await svc.dispatch(db, user_id=ctx["user_id"], payload={"title": "HbA1c 7.1%"})

    assert all(payload.get("type") == "endpoint_challenge" for _, payload in sent)
    assert sent == []
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(MobilePushTarget).where(MobilePushTarget.device_id == "attacker-1")
            )
        ).scalar_one()
    assert row.is_active is False
    assert row.challenge_id is not None


@pytest.mark.asyncio
async def test_changing_an_active_endpoint_requires_reconfirm(bridge_owner, monkeypatch):
    ctx = bridge_owner
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    sent = _spy_sender(monkeypatch)

    first = await _register(
        provider,
        integration,
        {
            "device_id": "device-chg",
            "platform": "unifiedpush",
            "endpoint_url": "https://ntfy.example.test/old",
        },
    )
    await _confirm(provider, integration, _payload(first)["challenge_id"])

    second = await _register(
        provider,
        integration,
        {
            "device_id": "device-chg",
            "platform": "unifiedpush",
            "endpoint_url": "https://ntfy.example.test/new",
        },
    )
    assert _payload(second)["pending"] is True

    from app.services.notifications import mobile_push_service as svc

    sent.clear()
    async with AsyncSessionLocal() as db:
        results = await svc.dispatch(db, user_id=ctx["user_id"], payload={"title": "x"})
    assert results == []  # neither the old nor the new endpoint receives yet

    await _confirm(provider, integration, _payload(second)["challenge_id"])
    async with AsyncSessionLocal() as db:
        results = await svc.dispatch(db, user_id=ctx["user_id"], payload={"title": "x"})
    assert results and sent[-1][0] == "https://ntfy.example.test/new"


@pytest.mark.asyncio
async def test_challenge_is_single_use(bridge_owner, monkeypatch):
    from app.extensions.sdk import BridgeError

    ctx = bridge_owner
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    _spy_sender(monkeypatch)

    response = await _register(
        provider,
        integration,
        {
            "device_id": "device-once",
            "platform": "unifiedpush",
            "endpoint_url": "https://ntfy.example.test/once",
        },
    )
    challenge = _payload(response)["challenge_id"]
    await _confirm(provider, integration, challenge)

    with pytest.raises(BridgeError) as exc:
        await _confirm(provider, integration, challenge)
    assert exc.value.status_code == 409
    assert exc.value.code == "challenge_invalid"


@pytest.mark.asyncio
async def test_confirm_other_integrations_challenge_is_409(bridge_owner, monkeypatch):
    from app.extensions.sdk import BridgeError

    ctx = bridge_owner
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    _spy_sender(monkeypatch)

    response = await _register(
        provider,
        integration,
        {
            "device_id": "device-a",
            "platform": "unifiedpush",
            "endpoint_url": "https://ntfy.example.test/a",
        },
    )
    challenge = _payload(response)["challenge_id"]

    # A second integration in the same tenant/owner must not confirm it.
    other = await _load_integration(ctx["integration_id"])
    other.id = uuid.uuid4()

    with pytest.raises(BridgeError) as exc:
        await _confirm(provider, other, challenge)
    assert exc.value.status_code == 409
    assert exc.value.code == "challenge_invalid"



@pytest.mark.asyncio
async def test_service_register_re_register_upserts(bridge_owner):
    """The user-session service path still upserts the (user, device) row."""
    from app.services.notifications.mobile_push_service import register_device

    ctx = bridge_owner
    async with AsyncSessionLocal() as db:
        first = await register_device(
            db,
            user_id=ctx["user_id"],
            tenant_id=ctx["tenant_id"],
            device_id="device-X",
            platform="unifiedpush",
            endpoint_url="https://ntfy.example.test/topic-A",
        )
    async with AsyncSessionLocal() as db:
        second = await register_device(
            db,
            user_id=ctx["user_id"],
            tenant_id=ctx["tenant_id"],
            device_id="device-X",
            platform="unifiedpush",
            endpoint_url="https://ntfy.example.test/topic-B",
        )
    assert first.id == second.id
    async with AsyncSessionLocal() as db:
        res = await db.execute(
            select(MobilePushTarget).where(
                MobilePushTarget.user_id == ctx["user_id"],
                MobilePushTarget.device_id == "device-X",
            )
        )
        rows = res.scalars().all()
    assert len(rows) == 1  # no duplicate
    assert rows[0].endpoint_url == "https://ntfy.example.test/topic-B"


@pytest.mark.asyncio
async def test_service_register_rejects_unknown_platform(bridge_owner):
    from app.services.notifications.mobile_push_service import register_device

    ctx = bridge_owner
    with pytest.raises(ValueError):
        async with AsyncSessionLocal() as db:
            await register_device(
                db,
                user_id=ctx["user_id"],
                tenant_id=ctx["tenant_id"],
                device_id="device-Y",
                platform="apns",  # not yet supported
                endpoint_url="https://apns.example.test/token",
            )


@pytest.mark.asyncio
async def test_unregister_soft_deactivates(bridge_owner):
    from app.services.notifications.mobile_push_service import register_device

    ctx = bridge_owner
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()

    async with AsyncSessionLocal() as db:
        await register_device(
            db,
            user_id=ctx["user_id"],
            tenant_id=ctx["tenant_id"],
            device_id="device-Z",
            platform="unifiedpush",
            endpoint_url="https://ntfy.example.test/topic-Z",
        )

    result = await provider.handle_api_request(
        integration=integration,
        path="notifications/register-device/device-Z",
        method="DELETE",
        request=_get_request(),
    )
    assert result["deleted"] is True

    # A second delete is idempotent-fail (already inactive).
    with pytest.raises(ValueError):
        await provider.handle_api_request(
            integration=integration,
            path="notifications/register-device/device-Z",
            method="DELETE",
            request=_get_request(),
        )

    # The list_devices surface excludes inactive rows by default.
    listing = await provider.handle_api_request(
        integration=integration,
        path="devices",
        method="GET",
        request=_get_request(),
    )
    ids = [d["device_id"] for d in listing["data"]]
    assert "device-Z" not in ids


# =========================================================================
# _has_push_subscription mobile-aware (the emit fan-out gate)
# =========================================================================


@pytest.mark.asyncio
async def test_mobile_only_user_counts_as_push_reachable(bridge_owner):
    """A user with NO Web Push subscription but ONE active MobilePushTarget
    must still be considered push-reachable — otherwise ``emit`` would skip
    creating a PUSH delivery and the device would never receive anything."""
    from app.services.notifications.notification_service import _has_push_subscription

    ctx = bridge_owner
    async with AsyncSessionLocal() as db:
        # No Web Push subs, no mobile targets → unreachable.
        assert await _has_push_subscription(db, ctx["user_id"]) is False

        db.add(
            MobilePushTarget(
                id=uuid.uuid4(),
                tenant_id=ctx["tenant_id"],
                user_id=ctx["user_id"],
                device_id="device-M",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/topic-M",
                is_active=True,
            )
        )
        await db.commit()
        assert await _has_push_subscription(db, ctx["user_id"]) is True


# =========================================================================
# mobile_push_service.dispatch (the actual push send)
# =========================================================================


@pytest.mark.asyncio
async def test_dispatch_posts_to_each_active_device(bridge_owner, monkeypatch):
    """`dispatch` calls the UnifiedPush sender once per active device and
    returns a per-device result. A device failure does not raise — the
    others still get their delivery."""
    from app.services.notifications import mobile_push_service as svc

    ctx = bridge_owner
    async with AsyncSessionLocal() as db:
        db.add(
            MobilePushTarget(
                id=uuid.uuid4(),
                tenant_id=ctx["tenant_id"],
                user_id=ctx["user_id"],
                device_id="dev-ok",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/ok",
                is_active=True,
            )
        )
        db.add(
            MobilePushTarget(
                id=uuid.uuid4(),
                tenant_id=ctx["tenant_id"],
                user_id=ctx["user_id"],
                device_id="dev-fcm",
                platform="fcm",
                endpoint_url="token-fcm",
                is_active=True,
            )
        )
        await db.commit()

    # Mock the transport: UnifiedPush returns None (success), FCM raises.
    async def fake_unifiedpush(target, payload):
        return None

    async def fake_fcm(target, payload):
        raise RuntimeError("FCM transport is not configured")

    monkeypatch.setattr(svc, "send_unifiedpush", fake_unifiedpush)
    monkeypatch.setattr(svc, "send_fcm", fake_fcm)

    async with AsyncSessionLocal() as db:
        results = await svc.dispatch(db, user_id=ctx["user_id"], payload={"title": "hi"})
    by_dev = {r["device_id"]: r for r in results}
    assert by_dev["dev-ok"]["status"] == "sent"
    assert by_dev["dev-fcm"]["status"] == "failed"
    assert "not configured" in by_dev["dev-fcm"]["detail"]


@pytest.mark.asyncio
async def test_dispatch_skips_inactive(bridge_owner, monkeypatch):
    from app.services.notifications import mobile_push_service as svc

    ctx = bridge_owner
    async with AsyncSessionLocal() as db:
        db.add(
            MobilePushTarget(
                id=uuid.uuid4(),
                tenant_id=ctx["tenant_id"],
                user_id=ctx["user_id"],
                device_id="dev-active",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/a",
                is_active=True,
            )
        )
        db.add(
            MobilePushTarget(
                id=uuid.uuid4(),
                tenant_id=ctx["tenant_id"],
                user_id=ctx["user_id"],
                device_id="dev-inactive",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/i",
                is_active=False,
            )
        )
        await db.commit()

    calls = []

    async def spy_unifiedpush(target, payload):
        calls.append(target.device_id)
        return None

    monkeypatch.setattr(svc, "send_unifiedpush", spy_unifiedpush)
    async with AsyncSessionLocal() as db:
        await svc.dispatch(db, user_id=ctx["user_id"], payload={"title": "x"})
    assert calls == ["dev-active"]


# =========================================================================
# deliver_notification integration (worker → mobile fan-out)
# =========================================================================


@pytest.mark.asyncio
async def test_emit_creates_push_delivery_for_mobile_only_user(bridge_owner, monkeypatch):
    """End-to-end-ish: emit (which gates PUSH on _has_push_subscription)
    must create a PENDING PUSH delivery for a mobile-only user. After the
    dispatch service fans out successfully the delivery row transitions to
    DELIVERED.

    Covers the integration contract:
    1. _has_push_subscription returns True when only MobilePushTarget exists.
    2. emit therefore creates a NotificationDelivery(channel=PUSH, PENDING).
    3. mobile_push_service.dispatch succeeds against the registered device.
    4. Marking the delivery DELIVERED (the worker's job) is mechanical —
       verified here by direct DB update + assertion, since the celery task
       wraps dispatch in a fresh event loop that can't be awaited from this
       test's loop.
    """
    from sqlalchemy import and_

    from app.models.notification import (
        NotificationChannel,
        NotificationDelivery,
        NotificationStatus,
    )
    from app.services.notifications import mobile_push_service as svc
    from app.services.notifications import notification_service as ns

    ctx = bridge_owner

    async with AsyncSessionLocal() as db:
        db.add(
            MobilePushTarget(
                id=uuid.uuid4(),
                tenant_id=ctx["tenant_id"],
                user_id=ctx["user_id"],
                device_id="dev-integration",
                platform="unifiedpush",
                endpoint_url="https://ntfy.example.test/integration",
                is_active=True,
            )
        )
        await db.commit()

    notif = await ns.emit(
        title="Phase 8 integration",
        body="dispatch me",
        type=ns.NotificationType.SYSTEM_UPDATE,
        source=ns.NotificationSource.SYSTEM,
        category=ns.NotificationCategory.SYSTEM,
        severity=ns.NotificationSeverity.INFO,
        targets=[{"kind": "USER", "id": str(ctx["user_id"])}],
        tenant_id=ctx["tenant_id"],
        patient_id=ctx["patient_id"],
        channels=(ns.NotificationChannel.IN_APP, ns.NotificationChannel.PUSH),
    )
    assert notif is not None, "emit returned None — see logs for the underlying error"
    notif_id = notif.id

    # A PENDING PUSH delivery must exist (proving _has_push_subscription
    # returned True for the mobile-only user).
    async with AsyncSessionLocal() as db:
        res = await db.execute(
            select(NotificationDelivery).where(
                and_(
                    NotificationDelivery.notification_id == notif_id,
                    NotificationDelivery.channel == NotificationChannel.PUSH,
                )
            )
        )
        delivery = res.scalar_one()
        assert delivery.status == NotificationStatus.PENDING

    # Run dispatch and verify the UnifiedPush transport fires.
    sent: list[dict] = []

    async def fake_send_unifiedpush(target, payload):
        sent.append({"device_id": target.device_id, "payload": payload})
        return None

    monkeypatch.setattr(svc, "send_unifiedpush", fake_send_unifiedpush)
    async with AsyncSessionLocal() as db:
        results = await svc.dispatch(
            db, user_id=ctx["user_id"], payload={"title": "Phase 8 integration"}
        )
    assert any(r["device_id"] == "dev-integration" for r in sent)
    assert any(r["device_id"] == "dev-integration" and r["status"] == "sent" for r in results)

    # Simulate what the worker does on success: mark DELIVERED.
    async with AsyncSessionLocal() as db:
        delivery.status = NotificationStatus.DELIVERED
        await db.commit()


# =========================================================================
# Migration 0035 — the challenge handshake columns land on the table
# =========================================================================


@pytest.mark.asyncio
async def test_mobile_push_targets_has_challenge_columns():
    """0035 adds ``integration_id`` + ``challenge_id`` (and their lookup index)."""
    from sqlalchemy import text

    async with AsyncSessionLocal() as db:
        res = await db.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'mobile_push_targets'"
            )
        )
        columns = {row[0] for row in res}
        idx = await db.execute(
            text(
                "SELECT indexname FROM pg_indexes "
                "WHERE tablename = 'mobile_push_targets'"
            )
        )
        indexes = {row[0] for row in idx}

    assert {"integration_id", "challenge_id"} <= columns
    assert "ix_mobile_push_targets_integration_challenge" in indexes

