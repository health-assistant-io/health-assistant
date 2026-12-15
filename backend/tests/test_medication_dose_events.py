"""Medication dose events (W2.0a) — model, service, bridge routes, migration.

The dose record is the app's daily habit: a taken/skipped/snoozed action that
lands exactly once. These tests pin the outbox law (``client_uuid`` replay),
the patient/tenant boundary (denial is a 404, never a 403 or an existence
leak), the synced snooze window, and the reversible migration.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

import psycopg2
import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.errors import NotFoundError
from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
)
from app.models.audit_model import AuditEvent
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Patient
from app.models.medication_dose_event import DoseEventStatus, MedicationDoseEvent
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.schemas.dose_event import DoseEventCreate
from app.schemas.user import TokenData
from app.services.audit.audit_service import AuditWriteError
from app.services.clinical import dose_event_service
from app.services.clinical.dose_event_service import (
    create_dose_event,
    list_dose_events,
)

BACKEND = Path(__file__).resolve().parents[1]
BEFORE = "0035_bridge_push_challenge"
HEAD = "0036_medication_dose_events"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


async def _seed_patient(
    db,
    tenant_id,
    *,
    owner_id=None,
    name: str = "Dose",
) -> uuid.UUID:
    patient_id = uuid.uuid4()
    db.add(
        Patient(
            id=patient_id,
            tenant_id=tenant_id,
            user_id=owner_id,
            name={"family": name, "given": ["Test"]},
            gender="UNKNOWN",
        )
    )
    await db.flush()
    return patient_id


async def _seed_medication(db, tenant_id, patient_id, text: str = "Lisinopril") -> uuid.UUID:
    med_id = uuid.uuid4()
    db.add(
        Medication(
            id=med_id,
            tenant_id=tenant_id,
            patient_id=patient_id,
            code={"text": text},
        )
    )
    await db.flush()
    return med_id


@pytest.fixture
async def dose_ctx():
    """Tenant A: owner (USER) + own patient A + foreign patient B + 2 meds.

    Tenant B carries a third patient/medication purely for the tenant-filter
    assertion.
    """
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()
    owner = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_a, name="Dose A", slug=f"dose-a-{tenant_a.hex[:8]}"))
        db.add(TenantModel(id=tenant_b, name="Dose B", slug=f"dose-b-{tenant_b.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner,
                email=f"dose-{owner.hex[:6]}@test.local",
                tenant_id=tenant_a,
                role="USER",
            )
        )
        await db.flush()
        patient_a = await _seed_patient(db, tenant_a, owner_id=owner, name="A")
        patient_b = await _seed_patient(db, tenant_a, name="B")
        patient_t = await _seed_patient(db, tenant_b, name="T")
        med_a = await _seed_medication(db, tenant_a, patient_a)
        med_b = await _seed_medication(db, tenant_a, patient_b, text="Metformin")
        med_t = await _seed_medication(db, tenant_b, patient_t, text="Amlodipine")
        await db.commit()

    return {
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
        "owner": owner,
        "patient_a": patient_a,
        "patient_b": patient_b,
        "patient_t": patient_t,
        "med_a": med_a,
        "med_b": med_b,
        "med_t": med_t,
    }


def _actor(ctx: dict) -> TokenData:
    return TokenData(
        user_id=ctx["owner"],
        tenant_id=ctx["tenant_a"],
        role="USER",
        sub=str(ctx["owner"]),
    )


def _dose(ctx: dict, **overrides) -> DoseEventCreate:
    values = {
        "patient_id": ctx["patient_a"],
        "medication_id": ctx["med_a"],
        "scheduled_at": datetime(2026, 12, 10, 9, 0, tzinfo=UTC),
        "status": DoseEventStatus.TAKEN,
        "taken_at": datetime(2026, 12, 10, 9, 3, tzinfo=UTC),
        "client_uuid": f"outbox-{uuid.uuid4()}",
    }
    values.update(overrides)
    return DoseEventCreate(**values)


# ---------------------------------------------------------------------------
# Service: create + idempotency
# ---------------------------------------------------------------------------


async def test_create_dose_event_persists_row(dose_ctx):
    async with AsyncSessionLocal() as db:
        row, created = await create_dose_event(db, _actor(dose_ctx), _dose(dose_ctx))

    assert created is True
    assert row.status == DoseEventStatus.TAKEN
    assert row.patient_id == dose_ctx["patient_a"]
    assert row.medication_id == dose_ctx["med_a"]
    assert row.actor_user_id == dose_ctx["owner"]

    async with AsyncSessionLocal() as db:
        count = (
            await db.execute(
                select(func.count())
                .select_from(MedicationDoseEvent)
                .where(MedicationDoseEvent.id == row.id)
            )
        ).scalar_one()
    assert count == 1


async def test_duplicate_client_uuid_returns_same_row_and_no_second_row(dose_ctx):
    data = _dose(dose_ctx)
    async with AsyncSessionLocal() as db:
        first, created_first = await create_dose_event(db, _actor(dose_ctx), data)
    async with AsyncSessionLocal() as db:
        second, created_second = await create_dose_event(db, _actor(dose_ctx), data)

    assert created_first is True
    assert created_second is False
    assert second.id == first.id

    async with AsyncSessionLocal() as db:
        count = (
            await db.execute(
                select(func.count())
                .select_from(MedicationDoseEvent)
                .where(MedicationDoseEvent.client_uuid == data.client_uuid)
            )
        ).scalar_one()
    assert count == 1


async def test_concurrent_duplicate_client_uuid_race(dose_ctx):
    """Two simultaneous replays resolve to one row; exactly one created it."""
    data = _dose(dose_ctx)

    async def _once():
        async with AsyncSessionLocal() as db:
            return await create_dose_event(db, _actor(dose_ctx), data)

    first, second = await asyncio.gather(_once(), _once())

    assert first[0].id == second[0].id
    assert [first[1], second[1]].count(True) == 1
    async with AsyncSessionLocal() as db:
        count = (
            await db.execute(
                select(func.count())
                .select_from(MedicationDoseEvent)
                .where(MedicationDoseEvent.client_uuid == data.client_uuid)
            )
        ).scalar_one()
    assert count == 1


# ---------------------------------------------------------------------------
# Service: patient + tenant boundary
# ---------------------------------------------------------------------------


async def test_foreign_patient_is_404_not_403(dose_ctx):
    data = _dose(dose_ctx, patient_id=dose_ctx["patient_b"], medication_id=dose_ctx["med_b"])
    async with AsyncSessionLocal() as db:
        with pytest.raises(NotFoundError):
            await create_dose_event(db, _actor(dose_ctx), data)


async def test_missing_patient_scope_is_404(dose_ctx):
    scoped = TokenData(
        user_id=dose_ctx["owner"],
        tenant_id=dose_ctx["tenant_a"],
        role="USER",
        sub=str(dose_ctx["owner"]),
        pat_id="pat-dose-probe",
        pat_permissions=["clinical:write"],
        pat_patient_scope="none",
        pat_patient_ids=[],
    )
    async with AsyncSessionLocal() as db:
        with pytest.raises(NotFoundError):
            await create_dose_event(db, scoped, _dose(dose_ctx))


async def test_cross_patient_client_uuid_is_404(dose_ctx):
    """An outbox id owned by patient A cannot be replayed against patient B."""
    admin = TokenData(
        user_id=dose_ctx["owner"],
        tenant_id=dose_ctx["tenant_a"],
        role="ADMIN",
        sub=str(dose_ctx["owner"]),
    )
    shared = f"outbox-{uuid.uuid4()}"
    async with AsyncSessionLocal() as db:
        first, _ = await create_dose_event(
            db, _actor(dose_ctx), _dose(dose_ctx, client_uuid=shared)
        )
    async with AsyncSessionLocal() as db:
        with pytest.raises(NotFoundError):
            await create_dose_event(
                db,
                admin,
                _dose(
                    dose_ctx,
                    patient_id=dose_ctx["patient_b"],
                    medication_id=dose_ctx["med_b"],
                    client_uuid=shared,
                ),
            )
    assert first.patient_id == dose_ctx["patient_a"]


# ---------------------------------------------------------------------------
# Service: audit
# ---------------------------------------------------------------------------


async def test_create_dose_event_writes_redacted_audit(dose_ctx):
    note = f"UNIQUE_AUDIT_NOTE_{uuid.uuid4()}"
    data = _dose(dose_ctx, note=note)
    async with AsyncSessionLocal() as db:
        row, _ = await create_dose_event(db, _actor(dose_ctx), data)

    async with AsyncSessionLocal() as db:
        event = (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.action == "dose_event.create",
                    AuditEvent.resource_id == row.id,
                )
            )
        ).scalars().first()

    assert event is not None
    assert event.resource_type == "medication_dose_event"
    assert event.new_value["patient_id"] == str(dose_ctx["patient_a"])
    assert event.new_value["status"] == "taken"
    assert note not in str(event.new_value)


async def test_create_dose_event_audit_failure_rolls_back(dose_ctx, monkeypatch):
    """Fail-closed: no audit means no dose row."""

    async def _audit_down(**kwargs):
        raise AuditWriteError("audit storage unavailable")

    monkeypatch.setattr(dose_event_service, "log_audit_action", _audit_down)
    data = _dose(dose_ctx)
    async with AsyncSessionLocal() as db:
        with pytest.raises(AuditWriteError):
            await create_dose_event(db, _actor(dose_ctx), data)

    async with AsyncSessionLocal() as db:
        count = (
            await db.execute(
                select(func.count())
                .select_from(MedicationDoseEvent)
                .where(MedicationDoseEvent.client_uuid == data.client_uuid)
            )
        ).scalar_one()
    assert count == 0


async def test_list_dose_events_writes_read_audit(dose_ctx):
    async with AsyncSessionLocal() as db:
        row, _ = await create_dose_event(db, _actor(dose_ctx), _dose(dose_ctx))

    async with AsyncSessionLocal() as db:
        rows = await list_dose_events(db, _actor(dose_ctx), dose_ctx["patient_a"])

    assert [r.id for r in rows] == [row.id]
    async with AsyncSessionLocal() as db:
        event = (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.action == "dose_event.read",
                    AuditEvent.resource_id == row.id,
                )
            )
        ).scalars().first()
    assert event is not None
    assert event.new_value["patient_id"] == str(dose_ctx["patient_a"])


# ---------------------------------------------------------------------------
# Service: the three actions and the synced snooze window
# ---------------------------------------------------------------------------


async def test_status_transitions_and_snoozed_until_round_trip(dose_ctx):
    taken = _dose(dose_ctx, status=DoseEventStatus.TAKEN)
    skipped = _dose(
        dose_ctx,
        status=DoseEventStatus.SKIPPED,
        taken_at=None,
        skipped_at=datetime(2026, 12, 10, 9, 5, tzinfo=UTC),
        scheduled_at=datetime(2026, 12, 10, 9, 0, tzinfo=UTC),
    )
    snoozed_until = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)
    snoozed = _dose(
        dose_ctx,
        status=DoseEventStatus.SNOOZED,
        taken_at=None,
        snoozed_until=snoozed_until,
        scheduled_at=datetime(2026, 12, 10, 9, 0, tzinfo=UTC),
    )

    async with AsyncSessionLocal() as db:
        rows = []
        for data in (taken, skipped, snoozed):
            row, _ = await create_dose_event(db, _actor(dose_ctx), data)
            rows.append(row)

    assert [row.status for row in rows] == [
        DoseEventStatus.TAKEN,
        DoseEventStatus.SKIPPED,
        DoseEventStatus.SNOOZED,
    ]
    assert rows[0].taken_at is not None
    assert rows[1].skipped_at is not None
    assert rows[2].snoozed_until is not None
    assert rows[2].snoozed_until.replace(tzinfo=UTC) == snoozed_until


async def test_list_by_range_returns_only_that_patient_and_tenant(dose_ctx):
    base = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    admin = TokenData(
        user_id=dose_ctx["owner"],
        tenant_id=dose_ctx["tenant_a"],
        role="ADMIN",
        sub=str(dose_ctx["owner"]),
    )

    async with AsyncSessionLocal() as db:
        await create_dose_event(
            db, _actor(dose_ctx), _dose(dose_ctx, scheduled_at=base, client_uuid="range-in")
        )
        await create_dose_event(
            db,
            _actor(dose_ctx),
            _dose(
                dose_ctx,
                scheduled_at=base + timedelta(days=2),
                client_uuid="range-out",
            ),
        )
        await create_dose_event(
            db,
            admin,
            _dose(
                dose_ctx,
                patient_id=dose_ctx["patient_b"],
                medication_id=dose_ctx["med_b"],
                scheduled_at=base,
                client_uuid="foreign-patient",
            ),
        )
        # A row in another tenant, inserted directly (the service's tenant
        # gate would hide it anyway; this pins the query filter too).
        other = MedicationDoseEvent(
            tenant_id=dose_ctx["tenant_b"],
            patient_id=dose_ctx["patient_t"],
            medication_id=dose_ctx["med_t"],
            scheduled_at=base,
            status=DoseEventStatus.TAKEN,
            client_uuid="other-tenant",
            source="app",
        )
        db.add(other)
        await db.commit()

    async with AsyncSessionLocal() as db:
        rows = await list_dose_events(
            db,
            _actor(dose_ctx),
            dose_ctx["patient_a"],
            start=base - timedelta(hours=1),
            end=base + timedelta(hours=1),
        )

    assert [row.client_uuid for row in rows] == ["range-in"]


# ---------------------------------------------------------------------------
# Bridge routes
# ---------------------------------------------------------------------------


@pytest.fixture
async def bridge_ctx():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Dose Bridge", slug=f"dose-br-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"dose-br-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name={"family": "Bridge", "given": ["Dose"]},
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

    async with AsyncSessionLocal() as db:
        med_id = await _seed_medication(db, tenant_id, patient_id)
        await db.commit()

    return {
        "tenant_id": tenant_id,
        "patient_id": patient_id,
        "integration_id": integration_id,
        "medication_id": med_id,
    }


def _get_request(query: dict | None = None):
    req = MagicMock()
    req.query_params = query or {}
    return req


def _post_request(payload: dict):
    req = AsyncMock()
    req.json = AsyncMock(return_value=payload)
    req.query_params = {}
    return req


async def _load_integration(integration_id) -> UserIntegration:
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(UserIntegration).where(UserIntegration.id == integration_id)
        )
        return result.scalar_one()


async def test_bridge_post_dose_event_then_read_doses(bridge_ctx):
    integration = await _load_integration(bridge_ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    payload = {
        "medication_id": str(bridge_ctx["medication_id"]),
        "scheduled_at": "2026-12-10T09:00:00+02:00",
        "status": "snoozed",
        "snoozed_until": "2026-12-10T09:30:00+02:00",
        "note": "after breakfast",
        "client_uuid": f"outbox-{uuid.uuid4()}",
    }

    created = await provider.handle_api_request(
        integration=integration,
        path="dose-events",
        method="POST",
        request=_post_request(payload),
    )
    assert created["status"] == "snoozed"
    assert datetime.fromisoformat(created["snoozed_until"]) == datetime(
        2026, 12, 10, 7, 30, tzinfo=UTC
    )
    assert created["patient_id"] == str(bridge_ctx["patient_id"])

    replayed = await provider.handle_api_request(
        integration=integration,
        path="dose-events",
        method="POST",
        request=_post_request(payload),
    )
    assert replayed["id"] == created["id"]

    listing = await provider.handle_api_request(
        integration=integration,
        path="doses",
        method="GET",
        request=_get_request({"from": "2026-12-10T00:00:00+00:00"}),
    )
    assert [row["id"] for row in listing["data"]] == [created["id"]]

    # A negative limit must clamp, not reach SQL as ``LIMIT -5``.
    clamped = await provider.handle_api_request(
        integration=integration,
        path="doses",
        method="GET",
        request=_get_request({"limit": "-5"}),
    )
    assert [row["id"] for row in clamped["data"]] == [created["id"]]

    async with AsyncSessionLocal() as db:
        count = (
            await db.execute(
                select(func.count())
                .select_from(MedicationDoseEvent)
                .where(MedicationDoseEvent.client_uuid == payload["client_uuid"])
            )
        ).scalar_one()
    assert count == 1


async def test_bridge_doses_ignore_payload_patient_id(bridge_ctx):
    """The bound patient wins even when the payload names another patient."""
    integration = await _load_integration(bridge_ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()

    created = await provider.handle_api_request(
        integration=integration,
        path="dose-events",
        method="POST",
        request=_post_request(
            {
                "patient_id": str(uuid.uuid4()),
                "medication_id": str(bridge_ctx["medication_id"]),
                "scheduled_at": "2026-12-10T09:00:00+00:00",
                "status": "taken",
                "taken_at": "2026-12-10T09:02:00+00:00",
                "client_uuid": f"outbox-{uuid.uuid4()}",
            }
        ),
    )
    assert created["patient_id"] == str(bridge_ctx["patient_id"])


# ---------------------------------------------------------------------------
# Migration round-trip
# ---------------------------------------------------------------------------


def _admin_dsn() -> dict:
    return {
        "host": settings.POSTGRES_HOST,
        "port": settings.POSTGRES_PORT,
        "user": settings.POSTGRES_USER,
        "password": settings.POSTGRES_PASSWORD,
        "dbname": "postgres",
    }


def _db_url(name: str) -> str:
    user = quote(settings.POSTGRES_USER, safe="")
    password = quote(settings.POSTGRES_PASSWORD or "", safe="")
    return (
        f"postgresql+asyncpg://{user}:{password}@"
        f"{settings.POSTGRES_HOST}:{settings.POSTGRES_PORT}/{name}"
    )


def _alembic(action: str, revision: str, url: str) -> None:
    env = {
        **os.environ,
        "HA_DATABASE_URL": url,
        "HA_APP_ENV": "test",
        "PYTHONPATH": str(BACKEND),
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", action, revision],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"alembic {action} {revision} failed:\n{result.stderr}"


def _connect(name: str):
    return psycopg2.connect(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        dbname=name,
    )


@pytest.fixture(scope="module")
def scratch_db():
    name = f"neuronection_health_doses_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(**_admin_dsn())
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")
            if not cur.fetchone()[0]:
                pytest.skip("the database role cannot CREATE DATABASE")
            cur.execute(f'CREATE DATABASE "{name}"')
        yield name
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def test_migration_creates_and_downgrades_table(scratch_db):
    _alembic("upgrade", "head", _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.medication_dose_events')")
            assert cur.fetchone()[0] is not None
            cur.execute(
                "SELECT count(*) FROM pg_indexes WHERE tablename = 'medication_dose_events' "
                "AND indexname = 'ix_medication_dose_events_patient_scheduled_at'"
            )
            assert cur.fetchone()[0] == 1
            cur.execute(
                "SELECT count(*) FROM pg_constraint WHERE conname = "
                "'uq_medication_dose_events_tenant_client_uuid'"
            )
            assert cur.fetchone()[0] == 1
            cur.execute(
                "SELECT relrowsecurity FROM pg_class "
                "WHERE oid = 'medication_dose_events'::regclass"
            )
            assert cur.fetchone()[0] is True
    finally:
        conn.close()

    _alembic("downgrade", BEFORE, _db_url(scratch_db))
    conn = _connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.medication_dose_events')")
            assert cur.fetchone()[0] is None
            cur.execute(
                "SELECT count(*) FROM pg_indexes WHERE tablename = 'medication_dose_events'"
            )
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()
