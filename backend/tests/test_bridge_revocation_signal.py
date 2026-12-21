"""W3.0.14 — the revocation signal producer.

One fixed, PHI-free ``SECURITY_EVENT`` (body "Access to your record changed",
code ``access_revoked``) reaches the affected patient's owner whenever an
integration is disabled/deleted or a share grant is revoked/expired. The body
carries no name and no id; the payload carries only the stable code and the
connection/grant id the app uses to purge local state. Emissions for the same
revoked subject are deduped.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.core.security import TokenData
from app.extensions.registry import integration_registry
from app.models.enums import NotificationType, Role
from app.models.fhir.patient import Patient
from app.models.notification import Notification, NotificationRecipient
from app.models.patient_access_grant import (
    GrantPermission,
    GrantSource,
    GrantStatus,
    PatientAccessGrant,
)
from app.models.system_integration import SystemIntegration
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.auth.patient_grants import (
    create_grant,
    expire_due_grants,
    revoke_grant,
)
from app.services.notifications.revocation_signal import (
    ACCESS_REVOKED_BODY,
    ACCESS_REVOKED_CODE,
    emit_access_revoked,
)

BRIDGE_DOMAIN = "health_assistant_bridge"


def _token(user_id, tenant_id, role="ADMIN") -> TokenData:
    return TokenData(user_id=user_id, tenant_id=tenant_id, role=role, sub=str(user_id))


@pytest_asyncio.fixture
async def world():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    grantee_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Revocation", slug=f"rv-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add_all(
            [
                UserModel(
                    id=owner_id,
                    email=f"owner-{owner_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role=Role.USER.value,
                ),
                UserModel(
                    id=grantee_id,
                    email=f"grantee-{grantee_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role=Role.MANAGER.value,
                ),
                UserModel(
                    id=admin_id,
                    email=f"admin-{admin_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role=Role.ADMIN.value,
                ),
            ]
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Zebra", "given": ["Unique"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                patient_id=patient_id,
                provider=BRIDGE_DOMAIN,
                status="ACTIVE",
                user_config={},
            )
        )
        await db.commit()

    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "grantee_id": grantee_id,
        "admin_id": admin_id,
        "patient_id": patient_id,
        "integration_id": integration_id,
    }


async def _security_events(patient_id) -> list[Notification]:
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(Notification).where(
                        Notification.patient_id == patient_id,
                        Notification.type == NotificationType.SECURITY_EVENT,
                    )
                )
            )
            .scalars()
            .all()
        )
    return list(rows)


async def _recipients(notification_id) -> list[NotificationRecipient]:
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(NotificationRecipient).where(
                        NotificationRecipient.notification_id == notification_id
                    )
                )
            )
            .scalars()
            .all()
        )
    return list(rows)


def _assert_fixed_phi_free(note: Notification, world, connection_id=None) -> None:
    assert note.title == "Security notice"
    assert note.body == ACCESS_REVOKED_BODY == "Access to your record changed"
    assert note.payload["code"] == ACCESS_REVOKED_CODE == "access_revoked"

    forbidden = [
        "Zebra",
        "Unique",
        str(world["patient_id"]),
        str(world["owner_id"]),
        str(world["grantee_id"]),
    ]
    if connection_id is not None:
        forbidden.append(str(connection_id))
    for marker in forbidden:
        assert marker not in note.body


async def _assert_owner_only(note: Notification, world) -> None:
    recipients = await _recipients(note.id)
    assert {row.user_id for row in recipients} == {world["owner_id"]}


@pytest.mark.asyncio
async def test_integration_delete_emits_access_revoked(world):
    from app.api.v1.endpoints.integrations import remove_integration
    from app.services.notifications.push_payload import build_push_payload

    async with AsyncSessionLocal() as db:
        await remove_integration(
            integration_id=str(world["integration_id"]),
            patient_id=str(world["patient_id"]),
            current_user=_token(world["owner_id"], world["tenant_id"], role="USER"),
            db=db,
        )

    [note] = await _security_events(world["patient_id"])
    _assert_fixed_phi_free(note, world, connection_id=world["integration_id"])
    assert note.payload["subject"] == "connection"
    assert note.payload["purge"] is True
    assert note.payload["connection_id"] == str(world["integration_id"])
    assert note.dedup_key == f"access_revoked:connection:{world['integration_id']}"
    await _assert_owner_only(note, world)

    pushed = build_push_payload(note)
    assert pushed["payload"]["purge"] is True
    assert pushed["payload"]["subject"] == "connection"
    assert pushed["payload"]["connection_id"] == str(world["integration_id"])


@pytest.mark.asyncio
async def test_integration_delete_delivers_access_revoked_to_the_device(world, monkeypatch):
    """W3 BLOCKER: deleting the integration used to cascade the device's push
    target away before the notice could be delivered, so a lost phone kept
    cached PHI until the app was opened by hand. The target survives (FK
    ``SET NULL``) and the ``access_revoked`` push reaches it with ``purge`` and
    the connection id."""
    from app.api.v1.endpoints.integrations import remove_integration
    from app.models.notification import (
        MobilePushTarget,
        NotificationChannel,
        NotificationDelivery,
        NotificationStatus,
    )
    from app.services.notifications.mobile_push_service import register_device

    async with AsyncSessionLocal() as db:
        await register_device(
            db,
            user_id=world["owner_id"],
            tenant_id=world["tenant_id"],
            integration_id=world["integration_id"],
            device_id="lost-phone",
            platform="unifiedpush",
            endpoint_url="https://ntfy.example.test/lost-phone",
            challenge_id=None,
        )

    sent: list[tuple[str, dict]] = []

    async def _record(target, payload):
        sent.append((target.device_id, payload))

    monkeypatch.setattr("app.services.notifications.mobile_push_service.send_unifiedpush", _record)
    monkeypatch.setattr("app.workers.tasks.deliver_notification.delay", lambda *a, **k: None)

    async with AsyncSessionLocal() as db:
        await remove_integration(
            integration_id=str(world["integration_id"]),
            patient_id=str(world["patient_id"]),
            current_user=_token(world["owner_id"], world["tenant_id"], role="USER"),
            db=db,
        )

    [note] = await _security_events(world["patient_id"])

    # The real delivery task the emit enqueued (delay is stubbed above). It
    # runs its own event loop, so hand it to a worker thread.
    import asyncio

    from app.workers.tasks import deliver_notification

    await asyncio.to_thread(deliver_notification, str(note.id))

    assert len(sent) == 1
    device_id, pushed = sent[0]
    assert device_id == "lost-phone"
    assert pushed["payload"]["code"] == ACCESS_REVOKED_CODE
    assert pushed["payload"]["subject"] == "connection"
    assert pushed["payload"]["purge"] is True
    assert pushed["payload"]["connection_id"] == str(world["integration_id"])

    async with AsyncSessionLocal() as db:
        delivery = (
            await db.execute(
                select(NotificationDelivery).where(
                    NotificationDelivery.notification_id == note.id,
                    NotificationDelivery.channel == NotificationChannel.PUSH,
                )
            )
        ).scalar_one()
        target = (
            await db.execute(
                select(MobilePushTarget).where(MobilePushTarget.device_id == "lost-phone")
            )
        ).scalar_one()

    assert delivery.status == NotificationStatus.DELIVERED
    # Not an orphan of the deleted connector: the binding is cleared while the
    # owner's device registration survives (delivery resolves by owner). It is
    # retired after this one notice, so the lost phone cannot keep receiving
    # for the retention window.
    assert target.integration_id is None
    assert target.is_active is False


@pytest.mark.asyncio
async def test_delete_retires_only_the_deleted_integrations_target(world, monkeypatch):
    """A second live integration keeps its target active; only the deleted
    connector's registration is retired."""
    from app.api.v1.endpoints.integrations import remove_integration
    from app.models.notification import MobilePushTarget
    from app.services.notifications.mobile_push_service import register_device

    live_integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserIntegration(
                id=live_integration_id,
                tenant_id=world["tenant_id"],
                user_id=world["owner_id"],
                patient_id=world["patient_id"],
                provider=BRIDGE_DOMAIN,
                status="ACTIVE",
                user_config={},
            )
        )
        await db.flush()
        for device_id, integration_id, endpoint in (
            ("lost-phone", world["integration_id"], "https://ntfy.example.test/lost"),
            ("live-tablet", live_integration_id, "https://ntfy.example.test/tablet"),
        ):
            await register_device(
                db,
                user_id=world["owner_id"],
                tenant_id=world["tenant_id"],
                integration_id=integration_id,
                device_id=device_id,
                platform="unifiedpush",
                endpoint_url=endpoint,
                challenge_id=None,
            )

    sent: list[str] = []

    async def _record(target, payload):
        sent.append(target.device_id)

    monkeypatch.setattr("app.services.notifications.mobile_push_service.send_unifiedpush", _record)
    monkeypatch.setattr("app.workers.tasks.deliver_notification.delay", lambda *a, **k: None)

    async with AsyncSessionLocal() as db:
        await remove_integration(
            integration_id=str(world["integration_id"]),
            patient_id=str(world["patient_id"]),
            current_user=_token(world["owner_id"], world["tenant_id"], role="USER"),
            db=db,
        )

    [note] = await _security_events(world["patient_id"])

    import asyncio

    from app.workers.tasks import deliver_notification

    await asyncio.to_thread(deliver_notification, str(note.id))

    async with AsyncSessionLocal() as db:
        rows = {
            row.device_id: row
            for row in (
                await db.execute(
                    select(MobilePushTarget).where(MobilePushTarget.user_id == world["owner_id"])
                )
            )
            .scalars()
            .all()
        }

    assert rows["lost-phone"].is_active is False
    assert rows["lost-phone"].integration_id is None
    assert rows["live-tablet"].is_active is True
    assert rows["live-tablet"].integration_id == live_integration_id
    # The single notice fans out to every device the owner still has.
    assert "lost-phone" in sent and "live-tablet" in sent


@pytest.mark.asyncio
async def test_auth_error_transition_emits_access_revoked_once(world):
    """An integration that flips to ERROR (terminal auth failure) notifies the
    owner with the same integration_revoked intent, only on the transition."""
    from unittest.mock import AsyncMock, patch

    from app.extensions.errors import ExtensionError
    from app.models.user_integration import IntegrationStatus
    from app.services import integration_sync_service as svc
    from app.services.integration import integration_credentials as creds
    from tests._catalog_testing import grant_official_consent

    await grant_official_consent(
        tenant_id=world["tenant_id"],
        user_id=world["owner_id"],
        extension_id="health-assistant-bridge",
    )

    async def _revoked(_db, _integration):
        raise ExtensionError("auth", "upstream revoked the token")

    async def _run_once():
        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(
                    select(UserIntegration).where(UserIntegration.id == world["integration_id"])
                )
            ).scalar_one()
            with (
                patch.object(svc, "_try_acquire_lock", AsyncMock(return_value=(True, "test-lock"))),
                patch.object(svc, "_release_lock", AsyncMock()),
                patch.object(creds, "require_credentials", _revoked),
            ):
                return await svc.run_sync(db, row, object(), source="test")

    first = await _run_once()
    assert first.status == "failed" and first.error_type == "auth"
    second = await _run_once()
    assert second.status == "failed" and second.error_type == "auth"

    notes = await _security_events(world["patient_id"])
    assert len(notes) == 1
    _assert_fixed_phi_free(notes[0], world, connection_id=world["integration_id"])
    assert notes[0].payload["subject"] == "connection"
    assert notes[0].payload["purge"] is True
    assert notes[0].payload["connection_id"] == str(world["integration_id"])

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(UserIntegration).where(UserIntegration.id == world["integration_id"])
            )
        ).scalar_one()
    assert row.status == IntegrationStatus.ERROR


@pytest.mark.asyncio
async def test_admin_disable_emits_access_revoked(world, monkeypatch):
    from app.api.v1.endpoints.admin_integrations import disable_system_integration

    # The revocation signal must be produced BEFORE the registry drops the
    # provider: record whether the notice exists at reload time.
    emitted_at_reload: list[bool] = []

    async def _reload_after_emit(_db):
        emitted_at_reload.append(bool(await _security_events(world["patient_id"])))

    monkeypatch.setattr(integration_registry, "initialize", _reload_after_emit)

    inactive_patient = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=inactive_patient,
                tenant_id=world["tenant_id"],
                user_id=world["owner_id"],
                name={"family": "Inactive", "given": ["Connector"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                tenant_id=world["tenant_id"],
                user_id=world["owner_id"],
                patient_id=inactive_patient,
                provider=BRIDGE_DOMAIN,
                status="EXPIRED",
                user_config={},
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        try:
            await disable_system_integration(
                domain=BRIDGE_DOMAIN,
                current_user=_token(world["admin_id"], world["tenant_id"], role="SYSTEM_ADMIN"),
                db=db,
            )
        finally:
            await db.execute(
                delete(SystemIntegration).where(SystemIntegration.domain == BRIDGE_DOMAIN)
            )
            await db.commit()

    notes = await _security_events(world["patient_id"])
    assert len(notes) == 1
    _assert_fixed_phi_free(notes[0], world, connection_id=world["integration_id"])
    assert notes[0].payload["purge"] is True
    await _assert_owner_only(notes[0], world)
    # An already-inactive connector must not signal a purge.
    assert await _security_events(inactive_patient) == []
    # The notice existed before the reload dropped the provider.
    assert emitted_at_reload == [True]


@pytest.mark.asyncio
async def test_grant_revoke_emits_access_revoked(world):
    from app.services.notifications.push_payload import build_push_payload

    async with AsyncSessionLocal() as db:
        patient = (
            await db.execute(select(Patient).where(Patient.id == world["patient_id"]))
        ).scalar_one()
        grant = await create_grant(
            db,
            patient=patient,
            actor=_token(world["admin_id"], world["tenant_id"]),
            permission="read",
            grantee_user_id=world["grantee_id"],
            source="admin",
        )
        await revoke_grant(db, grant.id, _token(world["admin_id"], world["tenant_id"]))

    notes = await _security_events(world["patient_id"])
    assert len(notes) == 1
    _assert_fixed_phi_free(notes[0], world)
    assert notes[0].payload["subject"] == "grant"
    assert notes[0].payload["purge"] is False
    assert notes[0].payload["grant_id"] == str(grant.id)
    assert "connection_id" not in notes[0].payload
    assert notes[0].dedup_key == f"access_revoked:grant:{grant.id}"
    await _assert_owner_only(notes[0], world)

    pushed = build_push_payload(notes[0])
    assert pushed["payload"]["purge"] is False
    assert pushed["payload"]["subject"] == "grant"
    assert "connection_id" not in pushed["payload"]


@pytest.mark.asyncio
async def test_grant_expiry_sweep_emits_access_revoked(world):
    past = datetime.now(UTC) - timedelta(minutes=5)
    async with AsyncSessionLocal() as db:
        grant = PatientAccessGrant(
            tenant_id=world["tenant_id"],
            patient_id=world["patient_id"],
            grantee_user_id=world["grantee_id"],
            permission=GrantPermission.READ,
            source=GrantSource.ADMIN,
            status=GrantStatus.ACTIVE,
            granted_by=world["admin_id"],
            expires_at=past,
        )
        db.add(grant)
        await db.commit()

    async with AsyncSessionLocal() as db:
        assert await expire_due_grants(db) >= 1

    notes = await _security_events(world["patient_id"])
    assert len(notes) == 1
    _assert_fixed_phi_free(notes[0], world)
    assert notes[0].payload["subject"] == "grant"
    assert notes[0].payload["purge"] is False
    assert notes[0].payload["grant_id"] == str(grant.id)
    assert "connection_id" not in notes[0].payload
    await _assert_owner_only(notes[0], world)


@pytest.mark.asyncio
async def test_cross_tenant_owner_yields_no_recipient(world):
    other_tenant = uuid.uuid4()
    foreign_owner = uuid.uuid4()
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            TenantModel(
                id=other_tenant,
                name="Other tenant",
                slug=f"other-{other_tenant.hex[:8]}",
            )
        )
        await db.flush()
        db.add(
            UserModel(
                id=foreign_owner,
                email=f"foreign-{foreign_owner.hex[:6]}@test.local",
                tenant_id=other_tenant,
                role=Role.USER.value,
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=world["tenant_id"],
                user_id=foreign_owner,
                name={"family": "Cross", "given": ["Tenant"]},
                gender="UNKNOWN",
            )
        )
        await db.commit()

    await emit_access_revoked(
        tenant_id=world["tenant_id"],
        patient_id=patient_id,
        connection_id=uuid.uuid4(),
    )

    assert await _security_events(patient_id) == []


@pytest.mark.asyncio
async def test_missing_subject_is_skipped(world):
    await emit_access_revoked(
        tenant_id=world["tenant_id"],
        patient_id=world["patient_id"],
    )

    assert await _security_events(world["patient_id"]) == []


@pytest.mark.asyncio
async def test_revocation_signal_is_deduped(world):
    for _ in range(2):
        await emit_access_revoked(
            tenant_id=world["tenant_id"],
            patient_id=world["patient_id"],
            connection_id=world["integration_id"],
        )

    notes = await _security_events(world["patient_id"])
    assert len(notes) == 1
    assert len(await _recipients(notes[0].id)) == 1
    assert notes[0].dedup_key == f"access_revoked:connection:{world['integration_id']}"
