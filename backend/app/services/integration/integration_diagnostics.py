"""Session diagnostics projection for one integration instance.

Derived only from existing rows (`integration_sync_logs`,
`integration_sync_state`) — no parallel state, no secrets, no raw exception
text. The circuit breaker projection comes directly from the merged
``integration_circuit_snapshot`` helper (all of its fields pass through,
including ``manual_probe_interval_seconds``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import IntegrationSyncErrorClass
from app.models.user_integration import IntegrationSyncLog
from app.services.integration import integration_sync_state as sync_state

_CIRCUIT_INT_KEYS = frozenset(
    {
        "consecutive_failures",
        "threshold",
        "cooldown_seconds",
        "manual_probe_interval_seconds",
    }
)


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat()
    return str(value)


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _error_class_value(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, IntegrationSyncErrorClass):
        return raw.value
    return str(raw)


def _serialize_circuit(raw: dict[str, Any]) -> dict[str, Any]:
    serialized: dict[str, Any] = {}
    for key, value in raw.items():
        if key == "state":
            serialized[key] = str(value or "closed")
        elif key == "last_error_class":
            serialized[key] = _error_class_value(value)
        elif key == "retry_after_seconds":
            serialized[key] = round(float(value or 0.0), 3)
        elif key in _CIRCUIT_INT_KEYS:
            serialized[key] = int(value or 0)
        elif isinstance(value, datetime):
            serialized[key] = _iso(value)
        else:
            serialized[key] = value
    serialized.setdefault("state", "closed")
    serialized.setdefault("consecutive_failures", 0)
    serialized.setdefault("threshold", sync_state.CIRCUIT_FAILURE_THRESHOLD)
    serialized.setdefault("cooldown_seconds", sync_state.CIRCUIT_OPEN_COOLDOWN_SECONDS)
    serialized.setdefault(
        "manual_probe_interval_seconds", sync_state.CIRCUIT_MANUAL_PROBE_INTERVAL_SECONDS
    )
    serialized.setdefault("open_until", None)
    serialized.setdefault("retry_after_seconds", 0.0)
    serialized.setdefault("last_error_class", None)
    serialized.setdefault("last_error_at", None)
    serialized.setdefault("last_success_at", None)
    return serialized


async def _circuit_snapshot(db: AsyncSession, integration: Any, *, now: datetime) -> dict[str, Any]:
    raw = await sync_state.integration_circuit_snapshot(db, integration, now=now)
    return _serialize_circuit(raw)


async def build_diagnostics(
    db: AsyncSession,
    integration: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the caller-scoped diagnostics payload for one integration instance."""
    now = now or datetime.now(UTC)
    logs = list(
        (
            await db.execute(
                select(IntegrationSyncLog)
                .where(IntegrationSyncLog.integration_id == integration.id)
                .order_by(desc(IntegrationSyncLog.started_at), desc(IntegrationSyncLog.id))
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    request_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(IntegrationSyncLog)
                .where(IntegrationSyncLog.integration_id == integration.id)
            )
        ).scalar_one()
        or 0
    )
    streams = await sync_state.stream_health(db, integration, now=now)
    state_aware_streams: list[dict[str, Any]] = []
    for stream in streams:
        enriched = dict(stream)
        enriched.setdefault("circuit_state", sync_state.circuit_state(stream, now))
        enriched["last_success_at"] = _iso(stream.get("last_success_at"))
        enriched["last_error_at"] = _iso(stream.get("last_error_at"))
        enriched["next_retry_at"] = _iso(stream.get("next_retry_at"))
        state_aware_streams.append(enriched)

    circuit = await _circuit_snapshot(db, integration, now=now)

    last_log = logs[0] if logs else None
    error_class = _error_class_value(last_log.error_class) if last_log is not None else None
    if last_log is None:
        error_class = circuit.get("last_error_class")
    last_run = (
        {
            "status": last_log.status,
            "startedAt": _iso(last_log.started_at),
            "completedAt": _iso(last_log.completed_at),
            "recordsSynced": int(last_log.records_synced or 0),
            "errorClass": _error_class_value(last_log.error_class),
        }
        if last_log is not None
        else None
    )

    future_retries = [
        moment
        for stream in streams
        if (moment := _as_datetime(stream.get("next_retry_at"))) is not None and moment > now
    ]
    next_retry_at = max(future_retries) if future_retries else None
    consecutive_failures = max(
        (int(stream.get("consecutive_failures") or 0) for stream in streams), default=0
    )

    rate_limited_retries = [
        moment
        for stream in streams
        if _error_class_value(stream.get("last_error_class")) == "rate-limited"
        and (moment := _as_datetime(stream.get("next_retry_at"))) is not None
        and moment > now
    ]
    limited_until = max(rate_limited_retries) if rate_limited_retries else None

    return {
        "integrationId": str(integration.id),
        "domain": integration.provider,
        "status": integration.status.value
        if hasattr(integration.status, "value")
        else str(integration.status),
        "generatedAt": _iso(now),
        "lastRun": last_run,
        "lastAttemptAt": _iso(last_log.started_at) if last_log is not None else None,
        "errorClass": error_class,
        "requestCount": request_count,
        "backoff": {
            "active": next_retry_at is not None,
            "nextRetryAt": _iso(next_retry_at),
            "consecutiveFailures": consecutive_failures,
        },
        "rateLimit": {
            "limited": limited_until is not None,
            "nextRetryAt": _iso(limited_until),
            "retryAfterSeconds": (
                round(max((limited_until - now).total_seconds(), 0.0), 3)
                if limited_until is not None
                else 0.0
            ),
            "lastErrorClass": error_class,
        },
        "circuit": circuit,
        "streams": state_aware_streams,
    }


__all__ = ["build_diagnostics"]
