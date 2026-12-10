"""Quiet-hours windows (W2.0c — plan H37).

A quiet-hours window is a **per-user** wall-clock window stored in
``users.settings`` under ``notifications.quiet_hours``::

    {"start": "22:00", "end": "07:00", "timezone": "Europe/Athens"}

Semantics (the rule this module enforces):

* Inside the window, **PUSH and EMAIL are suppressed**; the in-app record is
  never suppressed (the notification row + inbox entry + IN_APP delivery
  still exist, so nothing is silently lost). The suppression is audited by
  :func:`app.services.notifications.notification_service.emit`.
* **Off by default** — an absent, malformed or empty window means "no quiet
  hours". There is deliberately no tenant/system default beyond "off".
* ``start == end`` is an empty window (off), not an all-day mute.
* ``start > end`` wraps midnight (``22:00 → 07:00``).

The window is evaluated in the configured IANA zone (default UTC) so a DST
transition shifts the wall clock with the user, not with the server.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Any

from app.core.timezones import valid_timezone, zone_or_utc
from app.models.enums import NotificationChannel

#: The ``users.settings`` key carrying one user's window.
QUIET_HOURS_KEY = "notifications.quiet_hours"

#: Channels a quiet window may suppress. IN_APP is never in this set.
SUPPRESSIBLE_CHANNELS = frozenset({NotificationChannel.PUSH, NotificationChannel.EMAIL})


@dataclass(frozen=True)
class QuietHoursWindow:
    """One resolved quiet-hours window."""

    start: time
    end: time
    timezone: str

    def is_active(self, now: datetime) -> bool:
        """True when ``now`` falls inside the window in its own zone."""
        reference = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
        local = reference.astimezone(zone_or_utc(self.timezone))
        current = local.time().replace(tzinfo=None)
        start = self.start.replace(tzinfo=None)
        end = self.end.replace(tzinfo=None)
        if start == end:
            return False
        if start < end:
            return start <= current < end
        # Wrapping window (e.g. 22:00 → 07:00).
        return current >= start or current < end


def _parse_clock(value: Any) -> time | None:
    """Parse a ``"HH:MM"`` wall clock, or ``None`` when malformed."""
    if not isinstance(value, str):
        return None
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    return time(hour=hour, minute=minute)


def parse_window(raw: Any) -> QuietHoursWindow | None:
    """Build a window from stored settings, or ``None`` when it is off.

    Any malformed part makes the whole window inert — a typo must never mute
    a patient's security or result alerts.
    """
    if not isinstance(raw, dict):
        return None
    start = _parse_clock(raw.get("start"))
    end = _parse_clock(raw.get("end"))
    if start is None or end is None:
        return None
    zone = valid_timezone(raw.get("timezone")) or "UTC"
    if start == end:
        return None
    return QuietHoursWindow(start=start, end=end, timezone=zone)


def window_from_user_settings(settings: dict | None) -> QuietHoursWindow | None:
    """The window declared in one user's settings JSONB (or ``None``)."""
    return parse_window((settings or {}).get(QUIET_HOURS_KEY))


def suppress_channels(
    channels: list[NotificationChannel],
    window: QuietHoursWindow | None,
    now: datetime,
) -> tuple[list[NotificationChannel], list[NotificationChannel]]:
    """Split ``channels`` into (kept, suppressed) under a quiet window."""
    if window is None or not window.is_active(now):
        return list(channels), []
    kept = [channel for channel in channels if channel not in SUPPRESSIBLE_CHANNELS]
    suppressed = [channel for channel in channels if channel in SUPPRESSIBLE_CHANNELS]
    return kept, suppressed
