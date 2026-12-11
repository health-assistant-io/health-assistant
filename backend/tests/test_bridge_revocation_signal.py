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
from unittest.mock import AsyncMock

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
async def test_admin_disable_emits_access_revoked(world, monkeypatch):
    from app.api.v1.endpoints.admin_integrations import disable_system_integration

    # The registry reload is irrelevant to the signal and would mutate global
    # Extension state between tests.
    monkeypatch.setattr(integration_registry, "initialize", AsyncMock())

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
