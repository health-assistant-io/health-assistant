"""Session diagnostics projection for one integration instance.

Derived only from existing rows (`integration_sync_logs`,
`integration_sync_state`) — no parallel state, no secrets, no raw exception
text. The circuit breaker is derived from the same backoff-as-data columns
(`consecutive_failures`, `next_retry_at`, `last_error_at`) via
``integration_circuit_snapshot`` when the circuit module is present, with a
read-only fallback over the stream-health projection so this surface works
both before and after the circuit-breaker merge.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import IntegrationSyncErrorClass
from app.models.user_integration import IntegrationSyncLog
from app.services.integration import integration_sync_state as sync_state

_FALLBACK_CIRCUIT_THRESHOLD = 5
_FALLBACK_CIRCUIT_COOLDOWN_SECONDS = 900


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


def _stream_circuit_state(stream: dict[str, Any], now: datetime) -> str:
    failures = int(stream.get("consecutive_failures") or 0)
    if failures < _FALLBACK_CIRCUIT_THRESHOLD:
        return "closed"
    until = _as_datetime(stream.get("next_retry_at"))
    if until is None:
        last_error = _as_datetime(stream.get("last_error_at"))
        if last_error is not None:
            until = last_error + timedelta(seconds=_FALLBACK_CIRCUIT_COOLDOWN_SECONDS)
    if until is None:
        return "open"
    return "open" if now < until else "half_open"


def _fallback_circuit_snapshot(streams: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    states = [_stream_circuit_state(stream, now) for stream in streams]
    if "open" in states:
        state = "open"
    elif "half_open" in states:
        state = "half_open"
    else:
        state = "closed"
    failures = max((int(stream.get("consecutive_failures") or 0) for stream in streams), default=0)
    until_candidates: list[datetime] = []
    for stream in streams:
        if int(stream.get("consecutive_failures") or 0) < _FALLBACK_CIRCUIT_THRESHOLD:
            continue
        until = _as_datetime(stream.get("next_retry_at"))
        if until is None:
            last_error = _as_datetime(stream.get("last_error_at"))
            if last_error is not None:
                until = last_error + timedelta(seconds=_FALLBACK_CIRCUIT_COOLDOWN_SECONDS)
        if until is not None:
            until_candidates.append(until)
    open_until = max(until_candidates) if until_candidates else None
    retry_after_seconds = (
        max((open_until - now).total_seconds(), 0.0)
        if open_until is not None and state == "open"
        else 0.0
    )
    error_rows = [
        (moment, stream)
        for stream in streams
        if (moment := _as_datetime(stream.get("last_error_at"))) is not None
    ]
    latest_error_moment, latest_error = (
        max(error_rows, key=lambda pair: pair[0]) if error_rows else (None, None)
    )
    success_rows = [
        (moment, stream)
        for stream in streams
        if (moment := _as_datetime(stream.get("last_success_at"))) is not None
    ]
    latest_success_moment, _ = (
        max(success_rows, key=lambda pair: pair[0]) if success_rows else (None, None)
    )
    return {
        "state": state,
        "consecutive_failures": failures,
        "threshold": _FALLBACK_CIRCUIT_THRESHOLD,
        "cooldown_seconds": _FALLBACK_CIRCUIT_COOLDOWN_SECONDS,
        "open_until": open_until,
        "retry_after_seconds": retry_after_seconds,
        "last_error_class": (
            _error_class_value(latest_error.get("last_error_class"))
            if latest_error is not None
            else None
        ),
        "last_error_at": latest_error_moment,
        "last_success_at": latest_success_moment,
    }


def _serialize_circuit(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "state": str(raw.get("state") or "closed"),
        "consecutive_failures": int(raw.get("consecutive_failures") or 0),
        "threshold": int(raw.get("threshold") or _FALLBACK_CIRCUIT_THRESHOLD),
        "cooldown_seconds": int(raw.get("cooldown_seconds") or _FALLBACK_CIRCUIT_COOLDOWN_SECONDS),
        "open_until": _iso(raw.get("open_until")),
        "retry_after_seconds": round(float(raw.get("retry_after_seconds") or 0.0), 3),
        "last_error_class": _error_class_value(raw.get("last_error_class")),
        "last_error_at": _iso(raw.get("last_error_at")),
        "last_success_at": _iso(raw.get("last_success_at")),
    }


async def _circuit_snapshot(
    db: AsyncSession, integration: Any, *, now: datetime, streams: list[dict[str, Any]]
) -> dict[str, Any]:
    snapshot_fn = getattr(sync_state, "integration_circuit_snapshot", None)
    if callable(snapshot_fn):
        raw = await snapshot_fn(db, integration, now=now)
        if isinstance(raw, dict):
            return _serialize_circuit(raw)
    return _serialize_circuit(_fallback_circuit_snapshot(streams, now))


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
    streams = await sync_state.stream_health(db, integration)
    state_aware_streams: list[dict[str, Any]] = []
    for stream in streams:
        enriched = dict(stream)
        enriched.setdefault("circuit_state", _stream_circuit_state(stream, now))
        enriched["last_success_at"] = _iso(stream.get("last_success_at"))
        enriched["last_error_at"] = _iso(stream.get("last_error_at"))
        enriched["next_retry_at"] = _iso(stream.get("next_retry_at"))
        state_aware_streams.append(enriched)

    circuit = await _circuit_snapshot(db, integration, now=now, streams=streams)

    latest_error_log = next((log for log in logs if log.error_class is not None), None)
    last_log = logs[0] if logs else None
    error_class = (
        _error_class_value(latest_error_log.error_class)
        if latest_error_log is not None
        else circuit.get("last_error_class")
    )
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
