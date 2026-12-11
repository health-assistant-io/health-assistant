"""W2.0.6 — a fresh tenant gets the out-of-range default, exactly once.

The baseline is "any out-of-range biomarker result → the patient's owner".
There is no member rule until first use; this suite proves the lazy ensure is
idempotent, that it targets the owner, and that each out-of-range result fires
one alert (the default has no cooldown, so a second result is a second alert).
"""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, NotificationSource
from app.models.fhir.patient import Patient
from app.models.notification import Notification, NotificationRecipient
from app.models.notification_rule import NotificationRule
from app.models.tenant_model import TenantModel
from app.models.user_model import UserModel
from app.services.fhir import fhir_service
from app.services.notifications import notification_rule_service, notification_service


async def _make_world() -> dict:
    tenant_id = uuid4()
    owner_id = uuid4()
    patient_id = uuid4()
    biomarker_id = uuid4()
    async with AsyncSessionLocal() as session:
        session.add(
            TenantModel(id=tenant_id, name="Default rule", slug=f"default-{tenant_id.hex[:8]}")
        )
        await session.flush()
        session.add(
            UserModel(
                id=owner_id,
                email=f"default-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await session.flush()
        session.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Owner", "given": ["A"]},
                gender="UNKNOWN",
            )
        )
        session.add(
            BiomarkerDefinition(
                scope=CatalogScope.TENANT,
                id=biomarker_id,
                tenant_id=tenant_id,
                slug=f"glucose-{biomarker_id.hex[:6]}",
                name="Glucose",
                coding_system="custom",
                reference_range_min=70.0,
                reference_range_max=100.0,
            )
        )
        await session.commit()
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_id": patient_id,
        "biomarker_id": biomarker_id,
    }


async def _count_default_rules(tenant_id, patient_id) -> int:
    async with AsyncSessionLocal() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(NotificationRule)
                .where(
                    NotificationRule.tenant_id == tenant_id,
                    NotificationRule.patient_id == patient_id,
                    NotificationRule.biomarker_id.is_(None),
                )
            )
        ).scalar_one()


async def _ingest(world: dict, value: float):
    return await fhir_service.create_observation(
        {
            "patient_id": str(world["patient_id"]),
            "biomarker_id": str(world["biomarker_id"]),
            "raw_value": value,
            "normalized_value": value,
            "status": "final",
            "effective_datetime": "2026-12-11T08:00:00+00:00",
            "code": {"text": "Glucose"},
        },
        world["tenant_id"],
    )


@pytest.fixture(autouse=True)
def _quiet_notifications(monkeypatch):
    monkeypatch.setattr(notification_service, "publish_message", AsyncMock())
    monkeypatch.setattr("app.workers.tasks.deliver_notification.delay", lambda *a, **k: None)


@pytest.mark.asyncio
async def test_default_rule_is_seeded_once_and_targets_the_owner():
    world = await _make_world()

    first = await notification_rule_service.ensure_default_rule(
        world["tenant_id"], world["patient_id"]
    )
    second = await notification_rule_service.ensure_default_rule(
        world["tenant_id"], world["patient_id"]
    )

    assert first is not None and second is not None
    assert first.id == second.id
    assert first.biomarker_id is None
    assert first.rule_type.value == "OUT_OF_NORMAL_RANGE"
    assert first.enabled is True
    assert first.cooldown_minutes == 0
    assert first.targets == [{"kind": "USER", "id": str(world["owner_id"])}]
    assert await _count_default_rules(world["tenant_id"], world["patient_id"]) == 1


@pytest.mark.asyncio
async def test_each_out_of_range_result_alerts_the_owner_and_never_duplicates():
    world = await _make_world()

    first = await _ingest(world, 150.0)
    second = await _ingest(world, 160.0)
    assert first is not None and second is not None

    assert await _count_default_rules(world["tenant_id"], world["patient_id"]) == 1

    async with AsyncSessionLocal() as session:
        notifications = (
            (
                await session.execute(
                    select(Notification).where(
                        Notification.tenant_id == world["tenant_id"],
                        Notification.source == NotificationSource.RULE,
                        Notification.patient_id == world["patient_id"],
                    )
                )
            )
            .scalars()
            .all()
        )
        recipients = (
            (
                await session.execute(
                    select(NotificationRecipient).where(
                        NotificationRecipient.tenant_id == world["tenant_id"],
                        NotificationRecipient.notification_id.in_(
                            [n.id for n in notifications]
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )

    assert len(notifications) == 2
    assert {r.user_id for r in recipients} == {world["owner_id"]}


@pytest.mark.asyncio
async def test_in_range_result_seeds_the_rule_without_firing():
    world = await _make_world()

    observation = await _ingest(world, 80.0)
    assert observation is not None

    assert await _count_default_rules(world["tenant_id"], world["patient_id"]) == 1
    async with AsyncSessionLocal() as session:
        count = (
            await session.execute(
                select(func.count())
                .select_from(Notification)
                .where(
                    Notification.tenant_id == world["tenant_id"],
                    Notification.patient_id == world["patient_id"],
                )
            )
        ).scalar_one()
    assert count == 0
