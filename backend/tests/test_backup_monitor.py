"""C4.7 — the backup monitor maps each ledger state and alerts once per transition."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.enums import (
    NotificationCategory,
    NotificationSource,
    NotificationType,
)
from app.services.ops import alerts
from app.services.ops.backup_monitor import (
    STATUS_FAILED,
    STATUS_NO_SCHEDULER,
    STATUS_OK,
    STATUS_STALE,
    STATUS_UNCONFIGURED,
    BackupRun,
    evaluate_backup_health,
    run_backup_monitor,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
PATIENT_NAME = "Jane Doe"
PATIENT_ID = "6f1e0a52-1111-2222-3333-444455556666"


def _run(status: str, hours_ago: float) -> BackupRun:
    stamp = NOW - timedelta(hours=hours_ago)
    return BackupRun(
        started_at=stamp - timedelta(minutes=5),
        finished_at=stamp,
        status=status,
        error_class=None if status == "success" else status,
    )


def _health(runs, *, configured=True, scheduler=True):
    return evaluate_backup_health(
        runs, configured=configured, scheduler_installed=scheduler, now=NOW
    )


def test_ok_when_last_success_is_recent():
    health = _health([_run("success", 2)])
    assert health.status == STATUS_OK
    assert health.last_success_age_seconds == 2 * 3600


def test_stale_when_last_success_is_older_than_48_hours():
    health = _health([_run("success", 72)])
    assert health.status == STATUS_STALE
    assert health.last_success_age_seconds == 72 * 3600


def test_failed_when_the_latest_run_failed():
    health = _health([_run("failed", 1), _run("success", 60)])
    assert health.status == STATUS_FAILED
    assert health.latest_status == "failed"


def test_unconfigured_when_encryption_or_destination_is_missing():
    health = _health([], configured=False, scheduler=False)
    assert health.status == STATUS_UNCONFIGURED


def test_refused_ledger_row_is_unconfigured():
    health = _health([_run("refused", 1)])
    assert health.status == STATUS_UNCONFIGURED


def test_no_scheduler_when_configured_but_no_marker_and_no_history():
    health = _health([], configured=True, scheduler=False)
    assert health.status == STATUS_NO_SCHEDULER


def test_success_in_the_ledger_proves_configuration_without_env(monkeypatch):
    health = _health([_run("success", 1)], configured=None, scheduler=False)
    assert health.status == STATUS_OK


@pytest.mark.asyncio
async def test_ok_does_not_alert():
    seen: list[str] = []

    async def fake_alert(health):
        seen.append(health.status)

    result = await run_backup_monitor(
        ledger_rows=[_run("success", 1)],
        configured=True,
        scheduler_installed=True,
        previous_state=None,
        now=NOW,
        alert=fake_alert,
    )
    assert result["alerted"] is False
    assert seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected", "runs", "configured", "scheduler"),
    [
        (STATUS_STALE, [_run("success", 72)], True, True),
        (STATUS_FAILED, [_run("failed", 1)], True, True),
        (STATUS_UNCONFIGURED, [], False, False),
        (STATUS_NO_SCHEDULER, [], True, False),
    ],
)
async def test_each_problem_state_fires_exactly_once(expected, runs, configured, scheduler):
    seen: list[str] = []

    async def fake_alert(health):
        seen.append(health.status)

    first = await run_backup_monitor(
        ledger_rows=runs,
        configured=configured,
        scheduler_installed=scheduler,
        previous_state=None,
        now=NOW,
        alert=fake_alert,
    )
    second = await run_backup_monitor(
        ledger_rows=runs,
        configured=configured,
        scheduler_installed=scheduler,
        previous_state=expected,
        now=NOW,
        alert=fake_alert,
    )

    assert first["alerted"] is True
    assert second["alerted"] is False
    assert seen == [expected]


@pytest.mark.asyncio
async def test_alert_ops_emits_a_system_notification_without_phi(monkeypatch):
    calls: list[dict] = []

    async def fake_emit(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(id="notification-1")

    monkeypatch.setattr("app.services.notifications.notification_service.emit", fake_emit)

    await alerts.alert_ops(
        title="Backup health: stale",
        body="The backup monitor reports state 'stale'. No patient data.",
        source_ref={"event": "backup_health", "state": "stale"},
    )

    assert len(calls) == 1
    call = calls[0]
    assert call["source"] is NotificationSource.SYSTEM
    assert call["type"] is NotificationType.SYSTEM_ERROR
    assert call["category"] is NotificationCategory.SYSTEM
    assert call["targets"] == [{"kind": "SYSTEM"}]
    assert call["payload"]["ops_alert"]["state"] == "stale"
    assert PATIENT_NAME not in call["body"]
    assert PATIENT_ID not in call["body"]


@pytest.mark.asyncio
async def test_alert_ops_sends_email_when_smtp_is_configured(monkeypatch):
    sent: list[dict] = []

    class _FakeChannel:
        configured = True

        async def send_ops_alert(self, *, recipient, subject, message):
            sent.append({"recipient": recipient, "subject": subject, "message": message})

    async def fake_emit(**kwargs):
        return SimpleNamespace(id="notification-2")

    monkeypatch.setattr("app.services.notifications.notification_service.emit", fake_emit)
    monkeypatch.setattr(
        alerts.EmailChannel,
        "from_settings",
        classmethod(lambda cls, settings_obj=None: _FakeChannel()),
    )

    await alerts.alert_ops(
        title="Health Assistant HTTP 5xx rate threshold crossed",
        body="Current rate: 12.0%. No patient data.",
        email=True,
        email_recipients=["admin@test.local"],
    )

    assert sent == [
        {
            "recipient": "admin@test.local",
            "subject": "Health Assistant HTTP 5xx rate threshold crossed",
            "message": "Current rate: 12.0%. No patient data.",
        }
    ]


@pytest.mark.asyncio
async def test_default_alert_message_has_no_phi(monkeypatch):
    captured: dict = {}

    async def fake_alert_ops(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("app.services.ops.alerts.alert_ops", fake_alert_ops)

    await run_backup_monitor(
        ledger_rows=[_run("failed", 1)],
        configured=True,
        scheduler_installed=True,
        previous_state=None,
        now=NOW,
    )

    assert "failed" in captured["title"]
    assert "no patient data" in captured["body"].lower()
    assert PATIENT_NAME not in captured["body"]
    assert PATIENT_ID not in captured["body"]
    assert captured["source_ref"]["last_success_age_seconds"] is None


@pytest.mark.asyncio
async def test_email_failure_does_not_raise(monkeypatch):
    """The in-app notification is the fallback; email errors are swallowed."""
    from app.services.notifications.email_channel import EmailDeliveryError

    class _FailingChannel:
        configured = True

        async def send_ops_alert(self, **kwargs):
            raise EmailDeliveryError("smtp down")

    async def fake_emit(**kwargs):
        return SimpleNamespace(id="notification-3")

    monkeypatch.setattr("app.services.notifications.notification_service.emit", fake_emit)
    monkeypatch.setattr(
        alerts.EmailChannel,
        "from_settings",
        classmethod(lambda cls, settings_obj=None: _FailingChannel()),
    )

    await alerts.alert_ops(
        title="Backup health: failed",
        body="No patient data.",
        email=True,
        email_recipients=["admin@test.local"],
    )
