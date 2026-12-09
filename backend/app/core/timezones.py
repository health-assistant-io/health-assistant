"""IANA timezone helpers for wall-clock scheduling (BUG-004).

Reminder triggers store a wall-clock time (``"09:00"``) that must fire at
09:00 in the recipient's zone, not 09:00 UTC. This module owns the two
pieces that any scheduler needs:

* :func:`valid_timezone` — canonicalise/validate an IANA zone name.
* :func:`wall_clock_utc` — turn a local date + wall clock into the UTC
  instant, resolving DST gaps and folds deterministically.

The precedence chain (trigger config → user → tenant → UTC) and the
next-occurrence scan live in
:mod:`app.services.notifications.notification_manager`.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "UTC"
MAX_TIMEZONE_LENGTH = 64


def valid_timezone(name: str | None) -> str | None:
    """Return the canonical IANA name, or ``None`` when it is not one.

    ``ZoneInfo`` accepts only real zone keys (no paths, no traversal), so
    its constructor is the validator. A stored zone may disappear from the
    tz database after a system update; callers treat that as "unset" and
    fall through the chain instead of failing a reminder forever.
    """
    if not isinstance(name, str):
        return None
    candidate = name.strip()
    if not candidate or len(candidate) > MAX_TIMEZONE_LENGTH:
        return None
    try:
        return ZoneInfo(candidate).key
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def zone_or_utc(name: str | None) -> ZoneInfo:
    """The zone for ``name``; a missing/invalid name means UTC."""
    return ZoneInfo(valid_timezone(name) or DEFAULT_TIMEZONE)


def wall_clock_utc(day: date, hour: int, minute: int, zone: ZoneInfo) -> datetime:
    """The UTC instant for ``hour:minute`` on ``day`` in ``zone``.

    DST rules:

    * **Fall-back (ambiguous)** — a wall clock that happens twice maps to
      its *first* occurrence (``fold=0``). Recomputing after that fire
      moves to the next day, so exactly one reminder fires per day.
    * **Spring-forward (nonexistent)** — a wall clock inside the gap is
      moved forward by the gap (``03:30`` → ``04:30`` on a 02:00→03:00
      jump), which is a real instant on that day. It is never skipped and
      never produced twice.
    """
    naive = datetime(day.year, day.month, day.day, hour, minute)
    # ``fold=0`` pins the first occurrence of an ambiguous (fall-back)
    # wall clock. For a nonexistent (spring-forward) wall clock ZoneInfo
    # interprets it with the pre-transition offset, and the round-trip
    # back through ``zone`` lands on the shifted-forward valid instant —
    # exactly the one occurrence we want.
    return naive.replace(tzinfo=zone, fold=0).astimezone(UTC)
