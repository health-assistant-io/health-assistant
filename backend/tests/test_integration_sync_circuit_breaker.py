"""Circuit breaker derived from the existing sync-state rows (backoff as data).

No parallel retry table/column: ``consecutive_failures`` is the error budget
and ``next_retry_at`` carries the open-until cooldown gate.

* CLOSED — below the failure threshold.
* OPEN — threshold reached and cooldown still in the future; scheduled/beat
  runs skip with the typed ``circuit_open`` reason.
* HALF_OPEN — cooldown elapsed; the next scheduled run is the probe, a
  success resets the streak and closes the breaker, a failure re-arms it.
* Manual Sync Now is an explicit probe even while OPEN (allowed, still
  serialised by the Redis lock).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.enums import IntegrationSyncStream
from app.models.tenant_model import TenantModel
from app.models.user_integration import IntegrationSyncState, UserIntegration
from app.models.user_model import UserModel
from app.services.integration import integration_sync_state as state_service

BASE = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)


def _row(
    failures: int,
    *,
    last_error_at: datetime | None = None,
    next_retry_at: datetime | None = None,
    last_success_at: datetime | None = None,
    error_class: str | None = "io",
) -> SimpleNamespace:
    return SimpleNamespace(
        consecutive_failures=failures,
        last_error_at=last_error_at,
        next_retry_at=next_retry_at,
        last_success_at=last_success_at,
        last_error_class=error_class,
    )


def test_circuit_state_threshold_open_half_open_closed():
    threshold = state_service.CIRCUIT_FAILURE_THRESHOLD
    cooldown = timedelta(seconds=state_service.CIRCUIT_OPEN_COOLDOWN_SECONDS)
    closed_row = _row(threshold - 1, last_error_at=BASE, next_retry_at=BASE + cooldown)
    assert state_service.circuit_state(closed_row, BASE) == "closed"
    assert state_service.is_circuit_open(closed_row, BASE) is False
    assert state_service.is_circuit_tripped(closed_row, BASE) is False

    open_row = _row(threshold, last_error_at=BASE, next_retry_at=BASE + cooldown)
    assert state_service.circuit_state(open_row, BASE) == "open"
    assert state_service.circuit_state(open_row, BASE + cooldown - timedelta(seconds=1)) == "open"
    assert state_service.is_circuit_open(open_row, BASE + timedelta(seconds=1)) is True
    assert state_service.is_circuit_tripped(open_row, BASE) is True

    assert state_service.circuit_state(open_row, BASE + cooldown) == "half_open", (
        "cooldown elapsed must allow the half-open probe"
    )
    assert state_service.is_circuit_open(open_row, BASE + cooldown) is False
    assert state_service.is_circuit_tripped(open_row, BASE + cooldown) is True

    assert state_service.circuit_snapshot([open_row], BASE)["state"] == "open"
    snapshot = state_service.circuit_snapshot([open_row], BASE)
    assert snapshot["threshold"] == threshold
    assert snapshot["cooldown_seconds"] == state_service.CIRCUIT_OPEN_COOLDOWN_SECONDS
    assert snapshot["open_until"] == BASE + cooldown
    assert snapshot["retry_after_seconds"] == pytest.approx(cooldown.total_seconds())
    assert state_service.circuit_snapshot([], BASE)["state"] == "closed"


def test_missing_timestamps_treat_tripped_row_as_half_open_probe():
    row = _row(
        state_service.CIRCUIT_FAILURE_THRESHOLD,
        last_error_at=None,
        next_retry_at=None,
    )
    assert state_service.circuit_state(row, BASE) == "half_open"
    assert state_service.is_circuit_open(row, BASE) is False
    assert state_service.is_circuit_tripped(row, BASE) is True
    assert state_service.circuit_state_for_rows([row], BASE) == "half_open"


def test_aggregate_state_uses_worst_row():
    closed = _row(0)
    half_open = _row(
        state_service.CIRCUIT_FAILURE_THRESHOLD,
        last_error_at=BASE,
        next_retry_at=BASE - timedelta(seconds=1),
    )
    open_row = _row(
        state_service.CIRCUIT_FAILURE_THRESHOLD,
        last_error_at=BASE,
        next_retry_at=BASE + timedelta(seconds=60),
    )
    assert state_service.circuit_state_for_rows([closed], BASE) == "closed"
    assert state_service.circuit_state_for_rows([closed, half_open], BASE) == "half_open"
    assert state_service.circuit_state_for_rows([half_open, open_row], BASE) == "open"
    assert state_service.is_circuit_open([closed, open_row], BASE) is True
    health_dict = {
        "consecutive_failures": state_service.CIRCUIT_FAILURE_THRESHOLD,
        "last_error_at": BASE,
        "next_retry_at": BASE + timedelta(seconds=60),
        "last_success_at": None,
        "last_error_class": "io",
    }
    assert state_service.circuit_state(health_dict, BASE) == "open"
    assert state_service.is_circuit_open(health_dict, BASE) is True
    assert state_service.circuit_snapshot([health_dict], BASE)["state"] == "open"


@pytest_asyncio.fixture
async def integration():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Circuit T.", slug=f"circuit-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"circuit-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        from app.models.fhir.patient import Patient

        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Test", "given": ["Circuit"]},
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
                provider="test_circuit",
                status="ACTIVE",
                user_config={},
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
        yield row


async def _stored_row(integration_id) -> IntegrationSyncState:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(
                select(IntegrationSyncState).where(
                    IntegrationSyncState.user_integration_id == integration_id
                )
            )
        ).scalar_one()


@pytest.mark.asyncio
async def test_record_failure_opens_after_threshold_and_half_opens_after_cooldown(integration):
    now = BASE
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        await state_service.hydrate(db, row)
        for index in range(state_service.CIRCUIT_FAILURE_THRESHOLD - 1):
            moment = now + timedelta(seconds=index)
            await state_service.record_failure(db, row, "io", now=moment)
            state = await state_service.integration_circuit_snapshot(
                db, row, now=moment + timedelta(seconds=1)
            )
            assert state["state"] == "closed"
        await db.commit()

        final_failure_at = now + timedelta(seconds=30)
        await state_service.record_failure(db, row, "io", now=final_failure_at)
        await db.commit()
        snapshot = await state_service.integration_circuit_snapshot(
            db, row, now=final_failure_at + timedelta(seconds=1)
        )
        assert snapshot["state"] == "open"
        assert snapshot["consecutive_failures"] == state_service.CIRCUIT_FAILURE_THRESHOLD
        assert snapshot["open_until"] is not None
        cooldown = timedelta(seconds=state_service.CIRCUIT_OPEN_COOLDOWN_SECONDS)
        assert snapshot["open_until"] >= final_failure_at + cooldown
        assert snapshot["retry_after_seconds"] > 0

        open_row = await _stored_row(integration.id)
        assert state_service.circuit_state(open_row, final_failure_at) == "open"

        half_open_at = open_row.next_retry_at
        assert state_service.circuit_state(open_row, half_open_at) == "half_open", (
            "the cooldown end is the half-open probe boundary"
        )
        assert state_service.is_circuit_open(open_row, half_open_at) is False

        statuses = await state_service.circuit_statuses(db, [integration.id], now=final_failure_at)
        assert statuses == {integration.id: "open"}
        statuses_after = await state_service.circuit_statuses(
            db, [integration.id], now=half_open_at
        )
        assert statuses_after == {integration.id: "half_open"}

        health = await state_service.stream_health(db, row, now=half_open_at)
        assert health[0]["circuit_state"] == "half_open"


@pytest.mark.asyncio
async def test_success_resets_circuit_to_closed(integration):
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        await state_service.hydrate(db, row)
        for index in range(state_service.CIRCUIT_FAILURE_THRESHOLD):
            await state_service.record_failure(db, row, "io", now=BASE + timedelta(seconds=index))
        await db.commit()
        snapshot = await state_service.integration_circuit_snapshot(
            db, row, now=BASE + timedelta(seconds=10)
        )
        assert snapshot["state"] == "open"

        await state_service.record_success(
            db,
            row,
            IntegrationSyncStream.OBSERVATIONS,
            now=BASE + timedelta(seconds=60),
        )
        await db.commit()
        db.expire_all()
        stored = await _stored_row(integration.id)
        assert stored.consecutive_failures == 0
        assert stored.next_retry_at is None
        assert state_service.circuit_state(stored, BASE + timedelta(seconds=60)) == "closed"
        assert (
            await state_service.circuit_statuses(
                db, [integration.id], now=BASE + timedelta(seconds=60)
            )
            == {}
        )


class _Provider:
    domain = "test_circuit"

    def __init__(self) -> None:
        self.pulled = False

    async def pull_data(self, integration):
        self.pulled = True
        return []


@pytest.mark.asyncio
async def test_background_sync_skips_while_open_and_manual_probe_closes(integration):
    from app.extensions.registry import integration_registry
    from app.services import integration_sync_service as svc

    async def _open_circuit():
        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(
                    select(UserIntegration).where(UserIntegration.id == integration.id)
                )
            ).scalar_one()
            await state_service.hydrate(db, row)
            for index in range(state_service.CIRCUIT_FAILURE_THRESHOLD):
                await state_service.record_failure(
                    db,
                    row,
                    "io",
                    now=datetime.now(UTC) - timedelta(seconds=120) + timedelta(milliseconds=index),
                )
            await db.commit()

    await _open_circuit()
    background_provider = _Provider()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        with (
            patch.object(
                svc,
                "_try_acquire_lock",
                AsyncMock(return_value=(True, "test-lock")),
            ),
            patch.object(svc, "_release_lock", AsyncMock()),
            patch.object(svc, "post_sync_notifications", AsyncMock()),
        ):
            result = await svc.run_sync(db, row, background_provider, source="background")
    assert result.status == "skipped"
    assert result.error_type == "circuit_open"
    assert background_provider.pulled is False, "an OPEN breaker must skip the pull"

    manual_provider = _Provider()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        with (
            patch.object(
                svc,
                "_try_acquire_lock",
                AsyncMock(return_value=(True, "test-lock")),
            ),
            patch.object(svc, "_release_lock", AsyncMock()),
            patch.object(svc, "post_sync_notifications", AsyncMock()),
            patch.object(integration_registry, "has_capability", lambda domain, cap: False),
        ):
            result = await svc.run_sync(db, row, manual_provider, source="manual")
    assert manual_provider.pulled is False, "manual probe ran with no sync capability declared"
    assert result.status == "success"
    stored = await _stored_row(integration.id)
    assert stored.consecutive_failures == 0
    assert state_service.circuit_state(stored) == "closed"


@pytest.mark.asyncio
async def test_successful_sync_resets_keyed_cursor_rows_and_preserves_cursors(integration):
    from app.extensions.registry import integration_registry
    from app.services import integration_sync_service as svc

    fixed_now = datetime.now(UTC)
    old_failure = fixed_now - timedelta(seconds=120)
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        await state_service.hydrate(db, row)
        state_service.set_cursor(row, IntegrationSyncStream.OBSERVATIONS, "cursor-obs")
        state_service.set_cursor(
            row,
            IntegrationSyncStream.TELEMETRY,
            "cursor-telemetry",
            key="activity",
        )
        assert await state_service.flush(db, row) == 2
        for _ in range(state_service.CIRCUIT_FAILURE_THRESHOLD):
            await state_service.record_failure(db, row, "io", now=old_failure)
        await db.commit()

    async with AsyncSessionLocal() as db:
        rows = list(
            (
                await db.execute(
                    select(IntegrationSyncState).where(
                        IntegrationSyncState.user_integration_id == integration.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {(r.stream.value, r.cursor_key) for r in rows} == {
            ("observations", ""),
            ("telemetry", "activity"),
        }
        assert all(r.consecutive_failures == state_service.CIRCUIT_FAILURE_THRESHOLD for r in rows)
        assert state_service.circuit_state_for_rows(rows, fixed_now) == "open"

    provider = _Provider()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        with (
            patch.object(svc, "_try_acquire_lock", AsyncMock(return_value=(True, "test-lock"))),
            patch.object(svc, "_release_lock", AsyncMock()),
            patch.object(svc, "post_sync_notifications", AsyncMock()),
            patch.object(integration_registry, "has_capability", lambda domain, cap: False),
        ):
            result = await svc.run_sync(db, row, provider, source="manual")
    assert result.status == "success"

    async with AsyncSessionLocal() as db:
        rows = list(
            (
                await db.execute(
                    select(IntegrationSyncState).where(
                        IntegrationSyncState.user_integration_id == integration.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 2
        for record in rows:
            assert record.consecutive_failures == 0
            assert record.next_retry_at is None
            assert record.last_error_at is None
            assert record.last_error_class is None
        by_key = {(record.stream.value, record.cursor_key): record for record in rows}
        assert by_key[("observations", "")].cursor_value == "cursor-obs"
        assert by_key[("telemetry", "activity")].cursor_value == "cursor-telemetry"
        assert state_service.circuit_state_for_rows(rows, fixed_now) == "closed"

        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        await state_service.record_failure(db, row, "io", now=fixed_now + timedelta(seconds=1))
        await db.commit()
        after_one = list(
            (
                await db.execute(
                    select(IntegrationSyncState).where(
                        IntegrationSyncState.user_integration_id == integration.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert all(r.consecutive_failures == 1 for r in after_one)
        assert state_service.circuit_state_for_rows(
            after_one, fixed_now + timedelta(seconds=2)
        ) == ("closed"), "one failure after a full reset must not re-open the breaker"


@pytest.mark.asyncio
async def test_manual_probe_is_throttled_while_open_then_allowed(integration):
    from app.extensions.registry import integration_registry
    from app.services import integration_sync_service as svc

    fixed_now = datetime.now(UTC)
    failure_at = fixed_now - timedelta(seconds=10)
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        await state_service.hydrate(db, row)
        for _ in range(state_service.CIRCUIT_FAILURE_THRESHOLD):
            await state_service.record_failure(db, row, "io", now=failure_at)
        await db.commit()

    clock = {"now": failure_at + timedelta(seconds=10)}
    throttled_provider = _Provider()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        with (
            patch.object(svc, "_now", lambda: clock["now"]),
            patch.object(svc, "_try_acquire_lock", AsyncMock(return_value=(True, "test-lock"))),
            patch.object(svc, "_release_lock", AsyncMock()),
            patch.object(svc, "post_sync_notifications", AsyncMock()),
        ):
            result = await svc.run_sync(db, row, throttled_provider, source="manual")
    assert result.status == "skipped"
    assert result.error_type == "circuit_probe_throttled"
    assert throttled_provider.pulled is False
    assert (await _stored_row(integration.id)).consecutive_failures == (
        state_service.CIRCUIT_FAILURE_THRESHOLD
    )

    clock["now"] = failure_at + timedelta(
        seconds=state_service.CIRCUIT_MANUAL_PROBE_INTERVAL_SECONDS + 1
    )
    allowed_provider = _Provider()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration.id))
        ).scalar_one()
        with (
            patch.object(svc, "_now", lambda: clock["now"]),
            patch.object(svc, "_try_acquire_lock", AsyncMock(return_value=(True, "test-lock"))),
            patch.object(svc, "_release_lock", AsyncMock()),
            patch.object(svc, "post_sync_notifications", AsyncMock()),
            patch.object(integration_registry, "has_capability", lambda domain, cap: False),
        ):
            result = await svc.run_sync(db, row, allowed_provider, source="manual")
    assert result.status == "success"
    assert state_service.circuit_state(await _stored_row(integration.id)) == "closed"
