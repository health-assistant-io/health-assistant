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

from typing import Any

#: Keys that may carry the PRN flag, in precedence order. ``as_needed`` is the
#: shape this app writes; the boolean spellings are accepted so a row written
#: by another surface (or an integration) is still recognised as PRN.
_AS_NEEDED_KEYS = ("as_needed", "asNeededBoolean", "as_needed_boolean")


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
