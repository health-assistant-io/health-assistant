"""Catalog refresh worker: Redis single-flight lock, gating, failure safety."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.catalog.canonical import canonical_bytes, loads_strict
from app.models.audit_model import AuditEvent
from app.models.extension_catalog_model import load_or_create_catalog_state
from app.services.integration import catalog_service
from app.services.integration.catalog import fetch as catalog_fetch
from app.services.integration.catalog import state as catalog_state
from app.workers import tasks as worker_tasks
from app.workers.celery_app import celery_app
from tests._catalog_testing import clear_catalog_state, shipped_envelope_dict

REMOTE_URL = "https://catalog-worker.example.test/integrations.json"


@pytest_asyncio.fixture(autouse=True)
async def _clean_catalog_state():
    await clear_catalog_state()
    yield
    await clear_catalog_state()


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, tuple[str, int | None]] = {}
        self.set_calls: list[dict] = []
        self.eval_calls: list[tuple] = []

    async def set(self, key, value, *, nx=None, ex=None):
        self.set_calls.append({"key": key, "value": value, "nx": nx, "ex": ex})
        if nx and key in self.store:
            return None
        self.store[key] = (value, ex)
        return True

    async def eval(self, script, numkeys, *args):
        self.eval_calls.append((script, numkeys, args))
        if numkeys != 1 or len(args) != 2:
            return 0
        key, token = args
        current = self.store.get(key)
        if current is not None and current[0] == token:
            del self.store[key]
            return 1
        return 0


@pytest.mark.asyncio
async def test_refresh_lock_compare_and_delete_releases_only_own_token():
    fake = _FakeRedis()
    with patch("app.core.redis.redis_client", fake):
        acquired, token = await catalog_service.acquire_catalog_refresh_lock()
        assert acquired is True
        assert token
        call = fake.set_calls[0]
        assert call["key"] == "integration_catalog:refresh"
        assert call["nx"] is True
        assert call["ex"] == 300
        assert fake.store["integration_catalog:refresh"][0] == token

        second_acquired, second_token = await catalog_service.acquire_catalog_refresh_lock()
        assert second_acquired is False
        assert second_token is None

        await catalog_service.release_catalog_refresh_lock("a-different-token")
        assert "integration_catalog:refresh" in fake.store

        await catalog_service.release_catalog_refresh_lock(token)
        assert "integration_catalog:refresh" not in fake.store
        script = fake.eval_calls[-1][0]
        assert "get" in script and "del" in script
        assert "ARGV[1]" in script


@pytest.mark.asyncio
async def test_refresh_lock_degrades_when_redis_is_unavailable():
    class _BrokenRedis:
        async def set(self, *args, **kwargs):
            raise ConnectionError("redis down")

        async def eval(self, *args, **kwargs):
            raise ConnectionError("redis down")

    with patch("app.core.redis.redis_client", _BrokenRedis()):
        acquired, token = await catalog_service.acquire_catalog_refresh_lock()
        assert acquired is True
        assert token is None
        await catalog_service.release_catalog_refresh_lock("tok")  # best effort, no raise


@pytest.mark.asyncio
async def test_worker_skips_when_lock_held_without_opening_session():
    release = AsyncMock()
    get_session = MagicMock(side_effect=AssertionError("must not open session"))
    with (
        patch.object(
            catalog_service,
            "acquire_catalog_refresh_lock",
            AsyncMock(return_value=(False, None)),
        ),
        patch.object(catalog_service, "release_catalog_refresh_lock", release),
        patch.object(worker_tasks, "get_async_session", get_session),
    ):
        await worker_tasks.refresh_integration_catalog.__wrapped__.__wrapped__(None)
    get_session.assert_not_called()
    release.assert_not_awaited()


@pytest.mark.asyncio
async def test_worker_gates_non_remote_source_and_releases_lock():
    async with AsyncSessionLocal() as setup:
        row = await load_or_create_catalog_state(setup)
        row.source = {
            "schemaVersion": 1,
            "mode": "bundled",
            "url": None,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "source")
        await setup.commit()

    session = AsyncSessionLocal()
    release = AsyncMock()
    fetch = AsyncMock()
    with (
        patch.object(
            catalog_service,
            "acquire_catalog_refresh_lock",
            AsyncMock(return_value=(True, "tok-bundled")),
        ),
        patch.object(catalog_service, "release_catalog_refresh_lock", release),
        patch.object(catalog_fetch, "_fetch_catalog_document", fetch),
        patch.object(worker_tasks, "get_async_session", return_value=(session, None)),
    ):
        await worker_tasks.refresh_integration_catalog.__wrapped__.__wrapped__(None)
    fetch.assert_not_awaited()
    release.assert_awaited_once_with("tok-bundled")


@pytest.mark.asyncio
async def test_worker_failure_keeps_last_good_and_audits_refresh_failed():
    shipped = shipped_envelope_dict()
    async with AsyncSessionLocal() as setup:
        row = await load_or_create_catalog_state(setup)
        row.source = {
            "schemaVersion": 1,
            "mode": "remote",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        }
        row.state = {
            "schemaVersion": 1,
            "source": "remote",
            "sourceUrl": REMOTE_URL,
            "envelope": shipped,
            "catalogVersion": loads_strict(canonical_bytes(shipped))["signed"]["catalogVersion"],
            "catalogDigest": "sha256:" + "1" * 64,
            "knownRevocations": [],
            "lastCheckedAt": "2026-12-19T00:00:00Z",
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "source")
        flag_modified(row, "state")
        await setup.commit()
        before = canonical_bytes(row.state["envelope"])

    session = AsyncSessionLocal()
    release = AsyncMock()
    with (
        patch.object(
            catalog_service,
            "acquire_catalog_refresh_lock",
            AsyncMock(return_value=(True, "tok-failure")),
        ),
        patch.object(catalog_service, "release_catalog_refresh_lock", release),
        patch.object(
            catalog_fetch,
            "_fetch_catalog_document",
            AsyncMock(
                return_value=(
                    "error",
                    {"code": "unreachable", "message": "catalog source is unreachable"},
                )
            ),
        ),
        patch.object(worker_tasks, "get_async_session", return_value=(session, None)),
    ):
        await worker_tasks.refresh_integration_catalog.__wrapped__.__wrapped__(None)

    release.assert_awaited_once_with("tok-failure")
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert canonical_bytes(row.state["envelope"]) == before
        assert row.state["lastError"]["code"] == "unreachable"
        audits = list(
            (
                await db.execute(
                    select(AuditEvent)
                    .where(AuditEvent.action == "integration_catalog.refresh_failed")
                    .order_by(AuditEvent.created_at.desc())
                    .limit(20)
                )
            ).scalars()
        )
    assert any(
        (event.new_value or {}).get("trigger") == "worker"
        and (event.new_value or {}).get("code") == "unreachable"
        for event in audits
    )


def test_celery_beat_schedules_catalog_refresh_hourly():
    entry = celery_app.conf.beat_schedule["refresh-integration-catalog-hourly"]
    assert entry["task"] == "app.workers.tasks.refresh_integration_catalog"
    assert entry["schedule"] == 3600.0
    # The 6h default cadence is gated by refreshIntervalMinutes, not the beat.
    assert catalog_service.DEFAULT_REFRESH_INTERVAL_MINUTES == 360


@pytest.mark.asyncio
async def test_worker_respects_refresh_interval_minutes(monkeypatch):
    from datetime import UTC, datetime

    clock = [datetime(2026, 12, 20, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(catalog_state, "_utc_now", lambda: clock[0])
    async with AsyncSessionLocal() as setup:
        row = await load_or_create_catalog_state(setup)
        row.source = {
            "schemaVersion": 1,
            "mode": "remote",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        }
        row.state = {
            "schemaVersion": 1,
            "source": "remote",
            "sourceUrl": REMOTE_URL,
            "lastCheckedAt": "2026-12-20T11:55:00Z",
            "knownRevocations": [],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "source")
        flag_modified(row, "state")
        await setup.commit()

    fetch = AsyncMock(return_value=("error", {"code": "unreachable", "message": "unreachable"}))
    release = AsyncMock()
    session = AsyncSessionLocal()
    with (
        patch.object(
            catalog_service,
            "acquire_catalog_refresh_lock",
            AsyncMock(return_value=(True, "tok-interval-1")),
        ),
        patch.object(catalog_service, "release_catalog_refresh_lock", release),
        patch.object(catalog_fetch, "_fetch_catalog_document", fetch),
        patch.object(worker_tasks, "get_async_session", return_value=(session, None)),
    ):
        await worker_tasks.refresh_integration_catalog.__wrapped__.__wrapped__(None)
    fetch.assert_not_awaited()
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.state["lastCheckedAt"] == "2026-12-20T11:55:00Z"

    async with AsyncSessionLocal() as setup:
        row = await load_or_create_catalog_state(setup)
        state = dict(row.state)
        state["lastCheckedAt"] = "2026-12-20T05:59:00Z"
        row.state = state
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await setup.commit()

    release = AsyncMock()
    session = AsyncSessionLocal()
    with (
        patch.object(
            catalog_service,
            "acquire_catalog_refresh_lock",
            AsyncMock(return_value=(True, "tok-interval-2")),
        ),
        patch.object(catalog_service, "release_catalog_refresh_lock", release),
        patch.object(catalog_fetch, "_fetch_catalog_document", fetch),
        patch.object(worker_tasks, "get_async_session", return_value=(session, None)),
    ):
        await worker_tasks.refresh_integration_catalog.__wrapped__.__wrapped__(None)
    assert fetch.await_count == 1
    release.assert_awaited_once_with("tok-interval-2")
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.state["lastCheckedAt"] == "2026-12-20T12:00:00Z"
        assert row.state["lastError"]["code"] == "unreachable"


@pytest.mark.asyncio
async def test_worker_refresh_interval_tolerates_beat_boundary_drift(monkeypatch):
    """A tick landing a hair under the interval (truncation/dispatch jitter)
    must refresh, not skip a beat and drift the cadence to 12h."""
    from datetime import UTC, datetime

    clock = [datetime(2026, 12, 20, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(catalog_state, "_utc_now", lambda: clock[0])
    async with AsyncSessionLocal() as setup:
        row = await load_or_create_catalog_state(setup)
        row.source = {
            "schemaVersion": 1,
            "mode": "remote",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        }
        # 90s under the 6h interval: within the 120s tolerance → due.
        row.state = {
            "schemaVersion": 1,
            "source": "remote",
            "sourceUrl": REMOTE_URL,
            "lastCheckedAt": "2026-12-20T06:01:30Z",
            "knownRevocations": [],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "source")
        flag_modified(row, "state")
        await setup.commit()

    fetch = AsyncMock(return_value=("error", {"code": "unreachable", "message": "unreachable"}))
    release = AsyncMock()
    session = AsyncSessionLocal()
    with (
        patch.object(
            catalog_service,
            "acquire_catalog_refresh_lock",
            AsyncMock(return_value=(True, "tok-boundary")),
        ),
        patch.object(catalog_service, "release_catalog_refresh_lock", release),
        patch.object(catalog_fetch, "_fetch_catalog_document", fetch),
        patch.object(worker_tasks, "get_async_session", return_value=(session, None)),
    ):
        await worker_tasks.refresh_integration_catalog.__wrapped__.__wrapped__(None)
    assert fetch.await_count == 1
    release.assert_awaited_once_with("tok-boundary")
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.state["lastCheckedAt"] == "2026-12-20T12:00:00Z"
