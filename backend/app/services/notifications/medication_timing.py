"""Read helpers for the stored medication timing JSONB (W2.0c).

The ``fhir_medications.frequency`` column holds the **FHIR Timing** shape the
write path persists::

    {"repeat": {"frequency": 1, "period": 1, "periodUnit": "d",
                "dayOfWeek": ["mon"], "timeOfDay": ["08:00"]}}

The web form's ``as_needed`` flag is not a FHIR Timing field, so the medication
service stores it beside ``repeat`` as ``"as_needed": true`` (and drops it from
the FHIR projection, where FHIR itself carries it as
``dosage[].asNeededBoolean``).

Every reader (scheduler, escalation, digest) goes through this module so the
PRN rule and the schedule shape can never drift apart again — the W2.0c review
found three readers disagreeing about where the flag and the times live.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

#: Keys that may carry the PRN flag, in precedence order. ``as_needed`` is the
#: shape this app writes; the boolean spellings are accepted so a row written
#: by another surface (or an integration) is still recognised as PRN.
_AS_NEEDED_KEYS = ("as_needed", "asNeededBoolean", "as_needed_boolean")

#: FHIR period units this app's reminder scheduler understands. Everything
#: else (hour, month, year) has no safe cadence and yields no trigger.
_DAY_UNITS = frozenset({"d", "day", "days"})
_WEEK_UNITS = frozenset({"w", "wk", "wks", "week", "weeks"})


@dataclass(frozen=True)
class Cadence:
    """The prescription cadence a stored timing expresses.

    ``kind`` is ``"daily"`` (every day), ``"every_days"`` (one dose every
    ``every_days`` days) or ``"weekly_days"`` (the explicit ``dayOfWeek``
    list). An unsupported period is returned with a ``reason`` and must create
    no trigger — a wrong frequency is worse than none.
    """

    kind: Literal["daily", "every_days", "weekly_days", "unsupported"]
    every_days: int = 1
    days: tuple[str, ...] = ()
    reason: str = ""


def is_as_needed(timing: dict[str, Any] | None) -> bool:
    """True when the stored timing marks the medication PRN (``as_needed``)."""
    if not isinstance(timing, dict):
        return False
    return any(timing.get(key) is True for key in _AS_NEEDED_KEYS)


def fhir_timing(timing: dict[str, Any] | None) -> dict[str, Any]:
    """The timing object without the app-only flags, for a FHIR projection.

    ``as_needed`` / ``asNeededBoolean`` are stored beside ``repeat`` but are
    not Timing fields; FHIR carries PRN as ``dosage[].asNeededBoolean``.
    """
    if not isinstance(timing, dict):
        return {}
    return {key: value for key, value in timing.items() if key not in _AS_NEEDED_KEYS}


def repeat_of(timing: dict[str, Any] | None) -> dict[str, Any]:
    """The FHIR ``repeat`` block, or ``{}`` when absent/malformed."""
    if not isinstance(timing, dict):
        return {}
    repeat = timing.get("repeat")
    return repeat if isinstance(repeat, dict) else {}


def times_of_day(timing: dict[str, Any] | None) -> list[str]:
    """Scheduled wall clocks (``"HH:MM"``), falling back to a flat ``time_of_day``."""
    source = repeat_of(timing).get("timeOfDay")
    if source is None and isinstance(timing, dict):
        source = timing.get("time_of_day")
    return [str(value) for value in (source or []) if isinstance(value, str)]


def days_of_week(timing: dict[str, Any] | None) -> list[str]:
    """Scheduled day codes (``mon``..``sun``), falling back to a flat ``days_of_week``."""
    source = repeat_of(timing).get("dayOfWeek")
    if source is None and isinstance(timing, dict):
        source = timing.get("days_of_week")
    return [str(value).lower()[:3] for value in (source or []) if isinstance(value, str)]


def _positive_int(value: Any, default: int = 1) -> int:
    """Coerce a JSON number to a positive int, falling back to ``default``."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def schedule_of(timing: dict[str, Any] | None) -> Cadence:
    """The cadence the FHIR ``repeat`` expresses (W2.0c review fix).

    Rules, from the prescription itself:

    * an explicit ``dayOfWeek`` list is the schedule (weekly on those days);
    * ``count<=1`` over a **day** period: daily when ``period==1``, otherwise
      one dose every ``period`` days;
    * ``count<=1`` over a **week** period: one dose every ``period*7`` days;
    * ``count>1 per week`` **without** ``dayOfWeek``: no cadence — the real
      days are unknown, so no trigger is created;
    * hour / minute / month / year periods: no cadence.
    """
    repeat = repeat_of(timing)
    if not repeat:
        return Cadence(kind="unsupported", reason="no repeat block")

    days = tuple(days_of_week(timing))
    if days:
        return Cadence(kind="weekly_days", days=days)

    count = _positive_int(repeat.get("frequency"), 1)
    period = _positive_int(repeat.get("period"), 1)
    unit = str(repeat.get("periodUnit") or "d").strip().lower()

    if unit in _DAY_UNITS:
        # More than one dose per day is expressed by extra ``timeOfDay``
        # entries; the day interval is the period itself.
        return Cadence(kind="every_days", every_days=period)

    if unit in _WEEK_UNITS:
        if count > 1:
            return Cadence(
                kind="unsupported",
                reason="more than one dose per week without dayOfWeek",
            )
        return Cadence(kind="every_days", every_days=7 * period)

    return Cadence(kind="unsupported", reason=f"unsupported period unit {unit!r}")


#: FHIR ``periodUnit`` spellings (and this app's one-letter ones) -> form unit.
_FORM_UNITS = {
    **dict.fromkeys(_DAY_UNITS, "day"),
    **dict.fromkeys(_WEEK_UNITS, "week"),
    **dict.fromkeys(("m", "mo", "month", "months"), "month"),
    **dict.fromkeys(("h", "hour", "hours"), "hour"),
}


def _whole_or_none(value: Any) -> int | None:
    """A positive whole number, or ``None`` when the stored value is not one."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number > 0 and number.is_integer() else None


def form_timing(timing: dict[str, Any]) -> dict[str, Any]:
    """The stored FHIR Timing in the flat shape the medication API speaks.

    Inverse of the mapping the medication service applies on write. Without it
    the response model finds none of its keys in ``{"repeat": {...}}`` and
    reports its defaults, so every medication reads back as "once daily".

    ``type`` is not stored; it is derived from the schedule. A dict without a
    ``repeat`` block is already flat and is returned unchanged.
    """
    repeat = repeat_of(timing)
    if not repeat:
        return timing

    unit = str(repeat.get("periodUnit") or "d").strip().lower()
    unit = _FORM_UNITS.get(unit, unit)
    period = _whole_or_none(repeat.get("period", 1))
    days = days_of_week(timing)
    if days:
        kind = "specific_days"
    elif period == 1 and unit in ("day", "week"):
        kind = "daily" if unit == "day" else "weekly"
    else:
        kind = "interval"

    return {
        "type": kind,
        "frequency": _whole_or_none(repeat.get("frequency", 1)),
        "period": period,
        "period_unit": unit,
        "days_of_week": days,
        # FHIR ``time`` carries seconds; the form's clock is HH:MM.
        "time_of_day": [value[:5] for value in times_of_day(timing)],
        "as_needed": is_as_needed(timing),
    }
