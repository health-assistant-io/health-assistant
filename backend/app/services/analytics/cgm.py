"""Pure CGM summary analytics (no database access).

Implements the consensus glucose summary definitions in canonical mg/dL:
time in range, time below/above range, hypo/hyper burden episodes, GMI as an
estimate, and a 24-hour Ambulatory Glucose Profile (AGP) modal-day binning.
Readings are converted from ``mmol/L`` via the glucose molar mass and skipped
when the value, timestamp or unit cannot be interpreted.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.services.biomarkers.unit_conversion import (
    GLUCOSE_MGDL_PER_MMOLL,
    normalize_unit,
    resolve_conversion,
)

CGM_UNIT = "mg/dL"
#: Reject glucose readings above this plausible cap (mg/dL, after conversion)
#: so a malformed/corrupt stored value cannot skew metrics or produce
#: non-finite output.
MAX_PLAUSIBLE_GLUCOSE_MGDL = 2000.0
GLUCOSE_MGDL_PER_MMOL = GLUCOSE_MGDL_PER_MMOLL
DEFAULT_THRESHOLD_VALUES = {
    "veryLow": 54.0,
    "low": 70.0,
    "high": 180.0,
    "veryHigh": 250.0,
}
AGP_MINIMUM_DAYS = 5
AGP_MINIMUM_COVERAGE_PERCENT = 70.0
EXPECTED_READINGS_PER_DAY = 288
AGP_BIN_COUNT = 48
AGP_BIN_MINUTES = 30
EPISODE_MAX_GAP = timedelta(minutes=30)
EPISODE_MIN_SPAN = timedelta(minutes=15)
GMI_FORMULA = "3.31 + 0.02392 * mean_mg_dl"
CGM_DISCLAIMER = (
    "Informational summary statistics from stored glucose readings, not a diagnosis "
    "or treatment recommendation."
)


def _coerce_threshold(value: Any, label: str, default: float) -> float:
    if value is None:
        return float(default)
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"{label} must be a finite number")
        try:
            number = float(text)
        except ValueError:
            raise ValueError(f"{label} must be a finite number") from None
    elif isinstance(value, int | float):
        number = float(value)
    else:
        raise ValueError(f"{label} must be a finite number")
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number")
    return number


def resolve_thresholds(
    very_low: Any = None,
    low: Any = None,
    high: Any = None,
    very_high: Any = None,
) -> dict[str, float | str]:
    """Validate and return the glucose thresholds in mg/dL."""
    values = {
        "veryLow": _coerce_threshold(very_low, "veryLow", DEFAULT_THRESHOLD_VALUES["veryLow"]),
        "low": _coerce_threshold(low, "low", DEFAULT_THRESHOLD_VALUES["low"]),
        "high": _coerce_threshold(high, "high", DEFAULT_THRESHOLD_VALUES["high"]),
        "veryHigh": _coerce_threshold(very_high, "veryHigh", DEFAULT_THRESHOLD_VALUES["veryHigh"]),
    }
    if not (0 < values["veryLow"] < values["low"] < values["high"] < values["veryHigh"] <= 1000):
        raise ValueError("thresholds must satisfy 0 < veryLow < low < high < veryHigh <= 1000")
    return {**values, "unit": CGM_UNIT}


def resolve_timezone(timezone_name: str | None = "UTC") -> tuple[str, ZoneInfo]:
    """Validate an IANA timezone name and return its canonical name and zone."""
    if timezone_name is None:
        timezone_name = "UTC"
    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise ValueError("timezone must be a valid IANA timezone name")
    name = timezone_name.strip()
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ValueError(f"Unknown IANA timezone: {name}") from None
    return name, zone


def _parse_days(days: Any) -> int:
    if days is None:
        return 14
    if isinstance(days, bool):
        raise ValueError("days must be an integer between 1 and 90")
    if isinstance(days, str):
        text = days.strip()
        if not text:
            raise ValueError("days must be an integer between 1 and 90")
        try:
            value = int(text)
        except ValueError:
            raise ValueError("days must be an integer between 1 and 90") from None
    elif isinstance(days, int):
        value = days
    else:
        raise ValueError("days must be an integer between 1 and 90")
    if not 1 <= value <= 90:
        raise ValueError("days must be an integer between 1 and 90")
    return value


def _parse_date_or_datetime(raw: Any, label: str) -> tuple[datetime, bool]:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be an ISO-8601 date or datetime")
    text = raw.strip()
    try:
        parsed_date = date.fromisoformat(text)
    except ValueError:
        pass
    else:
        return datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=UTC), True
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        raise ValueError(f"{label} must be an ISO-8601 date or datetime") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC), False


def resolve_window(
    start_date: Any = None,
    end_date: Any = None,
    days: Any = None,
    *,
    now: datetime | None = None,
) -> tuple[datetime, datetime, int]:
    """Resolve the requested UTC window ``(start, end, days)``.

    Naive datetimes are interpreted as UTC; date-only end bounds cover the
    whole UTC day. Without explicit bounds the window is ``days`` ending now.
    """
    requested_days = _parse_days(days)
    if now is None:
        current = datetime.now(UTC)
    elif now.tzinfo is None:
        current = now.replace(tzinfo=UTC)
    else:
        current = now.astimezone(UTC)

    start: datetime | None = None
    end: datetime | None = None
    if start_date is not None:
        start, _ = _parse_date_or_datetime(start_date, "start_date")
    if end_date is not None:
        end, end_is_date = _parse_date_or_datetime(end_date, "end_date")
        if end_is_date:
            end = end.replace(hour=23, minute=59, second=59, microsecond=999999)

    if start is None and end is None:
        end = current
        start = current - timedelta(days=requested_days)
        return start, end, requested_days

    if end is None:
        end = current
    if start is None:
        start = end - timedelta(days=requested_days)

    if start >= end:
        raise ValueError("start_date must be before end_date")
    span = end - start
    if span > timedelta(days=90):
        raise ValueError("window must not exceed 90 days")
    window_days = max(1, math.ceil(span.total_seconds() / 86400))
    if window_days > 90:
        raise ValueError("window must not exceed 90 days")
    return start, end, window_days


def iso_utc(value: datetime) -> str:
    """Serialize an aware datetime as an ISO-8601 UTC string ending in ``Z``."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _reading_datetime(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        parsed = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def convert_reading_to_mgdl(value: Any, unit: Any) -> float | None:
    """Convert one glucose reading to mg/dL, or return None when unusable.

    Non-positive, non-finite, non-numeric values (including integers too
    large to coerce to float), values above
    :data:`MAX_PLAUSIBLE_GLUCOSE_MGDL` (checked for both mg/dL and converted
    mmol/L) and units without a declared glucose conversion are rejected
    rather than guessed.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    if not isinstance(unit, str) or not unit.strip():
        return None
    normalized = normalize_unit(unit)
    if normalized == CGM_UNIT:
        return number if number <= MAX_PLAUSIBLE_GLUCOSE_MGDL else None
    if normalized != "mmol/L":
        return None
    conversion = resolve_conversion(normalized, CGM_UNIT, "glucose")
    if conversion is None:
        return None
    multiplier, offset = conversion
    converted = number * multiplier + offset
    if not math.isfinite(converted) or converted <= 0:
        return None
    if converted > MAX_PLAUSIBLE_GLUCOSE_MGDL:
        return None
    return converted


def _percent(count: int, total: int) -> float:
    if not total:
        return 0.0
    return count / total * 100.0


def _minutes_per_day(percent: float) -> float:
    return percent / 100.0 * 1440.0


def _threshold_stat(count: int, total: int, threshold: float) -> dict[str, float]:
    percent = _percent(count, total)
    return {
        "threshold": float(threshold),
        "percent": percent,
        "minutesPerDay": _minutes_per_day(percent),
    }


def _episodes(readings: list[tuple[datetime, float]], threshold: float, *, below: bool) -> int:
    episodes = 0
    run_start: datetime | None = None
    run_last: datetime | None = None
    prev: datetime | None = None

    def close_run() -> None:
        nonlocal episodes
        if (
            run_start is not None
            and run_last is not None
            and run_last - run_start >= EPISODE_MIN_SPAN
        ):
            episodes += 1

    for timestamp, value in readings:
        beyond = value < threshold if below else value > threshold
        if not beyond:
            close_run()
            run_start = run_last = prev = None
            continue
        if run_start is None:
            run_start = timestamp
            run_last = timestamp
            prev = timestamp
            continue
        if prev is not None and timestamp - prev <= EPISODE_MAX_GAP:
            run_last = timestamp
            prev = timestamp
        else:
            close_run()
            run_start = timestamp
            run_last = timestamp
            prev = timestamp
    close_run()
    return episodes


def _percentile(sorted_values: list[float], fraction: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(sorted_values[lower])
    weight = position - lower
    return float(sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * weight)


def _agp_bins(readings: list[tuple[datetime, float]], zone: ZoneInfo) -> list[dict[str, Any]]:
    grouped: list[list[float]] = [[] for _ in range(AGP_BIN_COUNT)]
    for timestamp, value in readings:
        local = timestamp.astimezone(zone)
        seconds = (
            local.hour * 3600 + local.minute * 60 + local.second + local.microsecond / 1_000_000
        )
        index = min(AGP_BIN_COUNT - 1, int(seconds // (AGP_BIN_MINUTES * 60)))
        grouped[index].append(value)

    bins: list[dict[str, Any]] = []
    for index, values in enumerate(grouped):
        ordered = sorted(values)
        count = len(ordered)
        if count == 0:
            stats = {
                "p10": None,
                "p25": None,
                "p50": None,
                "p75": None,
                "p90": None,
                "mean": None,
            }
        else:
            stats = {
                "p10": _percentile(ordered, 0.10),
                "p25": _percentile(ordered, 0.25),
                "p50": _percentile(ordered, 0.50),
                "p75": _percentile(ordered, 0.75),
                "p90": _percentile(ordered, 0.90),
                "mean": sum(ordered) / count,
            }
        bins.append(
            {
                "startMinute": index * AGP_BIN_MINUTES,
                "endMinute": (index + 1) * AGP_BIN_MINUTES,
                "count": count,
                **stats,
            }
        )
    return bins


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def build_cgm_summary(
    readings: Iterable[Mapping[str, Any]],
    *,
    window_start: datetime,
    window_end: datetime,
    days_in_window: int,
    timezone: str = "UTC",
    thresholds: Mapping[str, Any] | None = None,
    null_timestamp_readings: int = 0,
) -> dict[str, Any]:
    """Build the computed metrics, AGP and quality blocks for one window.

    Readings outside ``[window_start, window_end]`` are ignored; readings with a
    missing timestamp, unusable/non-positive/above-cap value or unconvertible
    unit are counted in ``skippedReadings``. ``null_timestamp_readings`` adds
    the count of source-matching rows whose timestamp is NULL (counted by a
    separate aggregate query) without materializing them.
    """
    if null_timestamp_readings < 0:
        raise ValueError("null_timestamp_readings must be non-negative")
    if days_in_window < 1:
        raise ValueError("days_in_window must be a positive integer")
    start_utc = _as_utc(window_start)
    end_utc = _as_utc(window_end)
    timezone_name, zone = resolve_timezone(timezone)
    if thresholds is None:
        resolved_thresholds = resolve_thresholds()
    else:
        resolved_thresholds = resolve_thresholds(
            thresholds.get("veryLow"),
            thresholds.get("low"),
            thresholds.get("high"),
            thresholds.get("veryHigh"),
        )

    valid: list[tuple[datetime, float, int]] = []
    skipped = null_timestamp_readings
    for index, reading in enumerate(readings):
        if not isinstance(reading, Mapping):
            skipped += 1
            continue
        timestamp = _reading_datetime(reading.get("effective_datetime"))
        if timestamp is None:
            skipped += 1
            continue
        if timestamp < start_utc or timestamp > end_utc:
            continue
        value = convert_reading_to_mgdl(reading.get("value"), reading.get("unit"))
        if value is None:
            skipped += 1
            continue
        valid.append((timestamp, value, index))

    valid.sort(key=lambda item: (item[0], item[2]))
    ordered_readings = [(item[0], item[1]) for item in valid]
    values = [value for _, value in ordered_readings]
    count = len(values)

    local_days = {timestamp.astimezone(zone).date() for timestamp, _ in ordered_readings}
    days_with_data = len(local_days)
    expected_readings = days_in_window * EXPECTED_READINGS_PER_DAY
    coverage_percent = min(100.0, count / expected_readings * 100.0) if expected_readings else 0.0
    first_reading = iso_utc(ordered_readings[0][0]) if ordered_readings else None
    last_reading = iso_utc(ordered_readings[-1][0]) if ordered_readings else None

    if count == 0:
        metrics = None
    else:
        mean = sum(values) / count
        if count >= 2:
            variance = sum((value - mean) ** 2 for value in values) / (count - 1)
            standard_deviation: float | None = math.sqrt(variance)
        else:
            standard_deviation = None
        coefficient_of_variation = (
            standard_deviation / mean * 100.0
            if standard_deviation is not None and mean != 0
            else None
        )

        very_low = float(resolved_thresholds["veryLow"])
        low = float(resolved_thresholds["low"])
        high = float(resolved_thresholds["high"])
        very_high = float(resolved_thresholds["veryHigh"])

        in_range_count = sum(1 for value in values if low <= value <= high)
        below_very_low_count = sum(1 for value in values if value < very_low)
        below_low_count = sum(1 for value in values if value < low)
        above_high_count = sum(1 for value in values if value > high)
        above_very_high_count = sum(1 for value in values if value > very_high)

        in_range_percent = _percent(in_range_count, count)
        below_very_low_percent = _percent(below_very_low_count, count)
        below_low_percent = _percent(below_low_count, count)
        above_high_percent = _percent(above_high_count, count)
        above_very_high_percent = _percent(above_very_high_count, count)

        metrics = {
            "meanGlucose": mean,
            "standardDeviation": standard_deviation,
            "coefficientOfVariationPercent": coefficient_of_variation,
            "gmi": {
                "percent": 3.31 + 0.02392 * mean,
                "reliable": days_with_data >= 14,
                "days": days_with_data,
                "formula": GMI_FORMULA,
            },
            "timeInRange": {
                "percent": in_range_percent,
                "minutesPerDay": _minutes_per_day(in_range_percent),
            },
            "timeBelowRange": {
                "veryLow": _threshold_stat(below_very_low_count, count, very_low),
                "low": _threshold_stat(below_low_count, count, low),
            },
            "timeAboveRange": {
                "high": _threshold_stat(above_high_count, count, high),
                "veryHigh": _threshold_stat(above_very_high_count, count, very_high),
            },
            "burden": {
                "hypo": {
                    "below54": {
                        "percent": below_very_low_percent,
                        "minutesPerDay": _minutes_per_day(below_very_low_percent),
                        "episodes": _episodes(ordered_readings, very_low, below=True),
                    },
                    "below70": {
                        "percent": below_low_percent,
                        "minutesPerDay": _minutes_per_day(below_low_percent),
                        "episodes": _episodes(ordered_readings, low, below=True),
                    },
                },
                "hyper": {
                    "above180": {
                        "percent": above_high_percent,
                        "minutesPerDay": _minutes_per_day(above_high_percent),
                        "episodes": _episodes(ordered_readings, high, below=False),
                    },
                    "above250": {
                        "percent": above_very_high_percent,
                        "minutesPerDay": _minutes_per_day(above_very_high_percent),
                        "episodes": _episodes(ordered_readings, very_high, below=False),
                    },
                },
            },
        }

    if count == 0:
        agp_available = False
        agp_reason: str | None = "no_data"
    elif days_with_data < AGP_MINIMUM_DAYS:
        agp_available = False
        agp_reason = "insufficient_days"
    elif coverage_percent < AGP_MINIMUM_COVERAGE_PERCENT:
        agp_available = False
        agp_reason = "insufficient_coverage"
    else:
        agp_available = True
        agp_reason = None

    return {
        "thresholds": resolved_thresholds,
        "metrics": metrics,
        "agp": {
            "available": agp_available,
            "reason": agp_reason,
            "minimumDays": AGP_MINIMUM_DAYS,
            "minimumCoveragePercent": AGP_MINIMUM_COVERAGE_PERCENT,
            "daysWithData": days_with_data,
            "coveragePercent": coverage_percent,
            "bins": _agp_bins(ordered_readings, zone),
        },
        "quality": {
            "readings": count,
            "skippedReadings": skipped,
            "daysWithData": days_with_data,
            "daysInWindow": days_in_window,
            "coveragePercent": coverage_percent,
            "firstReadingAt": first_reading,
            "lastReadingAt": last_reading,
            "timezone": timezone_name,
        },
    }
