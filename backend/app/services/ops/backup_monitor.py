"""Backup-health monitor over the ``backup_runs`` ledger (C4.7).

The backup script (``scripts/backup.sh``) is the only writer of the ledger.
This module reads it and maps the latest facts to one of five states:

``ok``             a successful run within 48 h
``stale``          last success is older than 48 h (or no success yet)
``failed``         the latest run failed (``status='failed'``)
``unconfigured``   encryption/destination (or the installer marker) says so
``no_scheduler``   configured but no scheduler marker and no run history

A Celery beat task calls :func:`run_backup_monitor`; the pure functions here
are what the tests exercise. An alert is emitted exactly once per transition
into an alertable state — the previous state is held in Redis.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.converters import utcnow
from app.models.enums import NotificationSeverity

logger = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_STALE = "stale"
STATUS_FAILED = "failed"
STATUS_UNCONFIGURED = "unconfigured"
STATUS_NO_SCHEDULER = "no_scheduler"

ALERT_STATES = frozenset({STATUS_STALE, STATUS_FAILED, STATUS_UNCONFIGURED, STATUS_NO_SCHEDULER})
STALE_AFTER_SECONDS = 48 * 60 * 60
STATE_KEY = "ha:ops:backup_monitor:last_state"


@dataclass(frozen=True)
class BackupRun:
    """One ``backup_runs`` row (the columns the monitor needs)."""

    started_at: datetime | None
    finished_at: datetime | None
    status: str
    error_class: str | None = None


@dataclass(frozen=True)
class BackupHealth:
    """The resolved backup state plus the last-success age the status page shows."""

    status: str
    last_success_at: datetime | None
    last_success_age_seconds: int | None
    latest_status: str | None

    @property
    def alertable(self) -> bool:
        return self.status in ALERT_STATES

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "last_success_at": self.last_success_at.isoformat() if self.last_success_at else None,
            "last_success_age_seconds": self.last_success_age_seconds,
            "latest_status": self.latest_status,
        }


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _run_timestamp(run: BackupRun) -> datetime | None:
    value = run.finished_at or run.started_at
    return _as_utc(value) if value is not None else None


def evaluate_backup_health(
    runs: list[BackupRun],
    *,
    configured: bool | None,
    scheduler_installed: bool,
    now: datetime | None = None,
) -> BackupHealth:
    """Map ledger rows + install signals to one state (pure, no I/O)."""
    current = now or utcnow()

    latest = (
        max(runs, key=lambda run: _run_timestamp(run) or datetime.min.replace(tzinfo=UTC))
        if runs
        else None
    )
    latest_status = latest.status if latest else None

    success_times = [
        stamp
        for run in runs
        if run.status == "success" and (stamp := _run_timestamp(run)) is not None
    ]
    last_success = max(success_times) if success_times else None
    age = int((current - last_success).total_seconds()) if last_success else None
    resolved_configured = configured if configured is not None else bool(runs)

    if not resolved_configured or latest_status == "refused":
        status = STATUS_UNCONFIGURED
    elif latest_status == "failed":
        status = STATUS_FAILED
    elif last_success is not None and age is not None and age > STALE_AFTER_SECONDS:
        status = STATUS_STALE
    elif last_success is not None:
        status = STATUS_OK
    elif not scheduler_installed:
        status = STATUS_NO_SCHEDULER
    else:
        status = STATUS_STALE

    return BackupHealth(
        status=status,
        last_success_at=last_success,
        last_success_age_seconds=age,
        latest_status=latest_status,
    )


def should_alert_transition(previous_state: str | None, current_state: str) -> bool:
    """True exactly once per transition into an alertable state."""
    return current_state in ALERT_STATES and previous_state != current_state


async def load_backup_runs(session: AsyncSession) -> list[BackupRun]:
    """Read the ledger, newest first. A missing table is an empty ledger."""
    try:
        rows = (
            await session.execute(
                text(
                    "SELECT started_at, finished_at, status, error_class "
                    "FROM backup_runs ORDER BY id DESC"
                )
            )
        ).all()
    except SQLAlchemyError:
        await session.rollback()
        return []
    return [
        BackupRun(
            started_at=row[0],
            finished_at=row[1],
            status=str(row[2]),
            error_class=row[3],
        )
        for row in rows
    ]


def _scheduler_marker_path(path: str | Path | None = None) -> Path:
    if path:
        return Path(path)
    from app.core.config import settings

    raw = (settings.HA_BACKUP_SCHEDULER_STATE or "").strip() or (
        os.getenv("HA_BACKUP_SCHEDULER_STATE") or ""
    ).strip()
    if raw:
        return Path(raw)
    state_home = os.getenv("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    return Path(state_home) / "neuronection" / "health" / "backup-scheduler.json"


def read_scheduler_marker(path: str | Path | None = None) -> dict[str, Any] | None:
    """The installer marker, or ``None`` when the scheduler was never installed."""
    marker = _scheduler_marker_path(path)
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def scheduler_installed(path: str | Path | None = None) -> bool:
    marker = read_scheduler_marker(path)
    return bool(marker and marker.get("installed"))


def backup_configured(environ: dict[str, str] | None = None) -> bool | None:
    """Whether the operator configured encrypted off-host backups.

    The installer marker wins (it records what the installer validated).
    Falling back to env names lets a host-mounted env answer without a marker.
    """
    marker = read_scheduler_marker()
    if marker is not None and "configured" in marker:
        return bool(marker.get("configured"))
    env = environ if environ is not None else os.environ
    has_encryption = bool(env.get("BACKUP_ENCRYPTION_KEY") or env.get("BACKUP_AGE_RECIPIENT"))
    has_destination = bool(env.get("BACKUP_DESTINATION"))
    if has_encryption or has_destination:
        return has_encryption and has_destination
    return None


async def _default_alert(health: BackupHealth, *, session: AsyncSession | None = None) -> None:
    from app.services.ops.alerts import alert_ops

    if health.last_success_age_seconds is None:
        age_text = "no successful backup recorded"
    else:
        age_text = f"last successful backup was {health.last_success_age_seconds // 3600}h ago"

    await alert_ops(
        title=f"Backup health: {health.status.replace('_', ' ')}",
        body=(
            f"The backup monitor reports state '{health.status}'.\n\n"
            f"Last success: {age_text}.\n"
            "Sign in to the admin status surface for details.\n\n"
            "This message contains no patient data."
        ),
        severity=(
            NotificationSeverity.CRITICAL
            if health.status in {STATUS_FAILED, STATUS_UNCONFIGURED}
            else NotificationSeverity.WARNING
        ),
        source_ref={
            "event": "backup_health",
            "state": health.status,
            "last_success_age_seconds": health.last_success_age_seconds,
        },
        email=True,
        session=session,
    )


async def run_backup_monitor(
    *,
    ledger_rows: list[BackupRun],
    configured: bool | None,
    scheduler_installed: bool,
    previous_state: str | None = None,
    now: datetime | None = None,
    alert: Any | None = None,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Evaluate and alert once on a transition; returns the observed facts.

    ``configured=None`` (no marker, no env) is treated as unconfigured — the
    loud default the plan requires (never a silent success).
    """
    health = evaluate_backup_health(
        ledger_rows,
        configured=configured,
        scheduler_installed=scheduler_installed,
        now=now,
    )
    fire = should_alert_transition(previous_state, health.status)
    if fire:
        if alert is None:
            await _default_alert(health, session=session)
        else:
            await alert(health)
    return {
        "health": health.to_dict(),
        "alerted": fire,
        "previous_state": previous_state,
    }


__all__ = [
    "ALERT_STATES",
    "STALE_AFTER_SECONDS",
    "STATE_KEY",
    "BackupHealth",
    "BackupRun",
    "backup_configured",
    "evaluate_backup_health",
    "load_backup_runs",
    "read_scheduler_marker",
    "run_backup_monitor",
    "scheduler_installed",
    "should_alert_transition",
]
