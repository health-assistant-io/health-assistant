"""Pure CGM summary analytics tests (formulas, thresholds, AGP, episodes)."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.services.analytics.cgm import (
    CGM_DISCLAIMER,
    CGM_UNIT,
    GLUCOSE_MGDL_PER_MMOL,
    GMI_FORMULA,
    build_cgm_summary,
    convert_reading_to_mgdl,
    resolve_thresholds,
    resolve_timezone,
    resolve_window,
)
from app.services.biomarkers.unit_conversion import (
    GLUCOSE_MGDL_PER_MMOLL,
    normalize_measurement,
    resolve_conversion,
)

WINDOW_START = datetime(2026, 1, 1, tzinfo=UTC)
WINDOW_END = datetime(2026, 1, 2, tzinfo=UTC)


def _reading(when, value, unit="mg/dL"):
    return {"effective_datetime": when, "value": value, "unit": unit}


def _summary(
    readings,
    *,
    days_in_window=1,
    timezone="UTC",
    thresholds=None,
    window_start=WINDOW_START,
    window_end=WINDOW_END,
    null_timestamp_readings=0,
):
    return build_cgm_summary(
        readings,
        window_start=window_start,
        window_end=window_end,
        days_in_window=days_in_window,
        timezone=timezone,
        thresholds=thresholds,
        null_timestamp_readings=null_timestamp_readings,
    )


def _values_summary(values):
    readings = [
        _reading(WINDOW_START + timedelta(minutes=5 * index), value)
        for index, value in enumerate(values)
    ]
    return _summary(readings)


def test_default_thresholds_and_custom_validation():
    assert resolve_thresholds() == {
        "veryLow": 54.0,
        "low": 70.0,
        "high": 180.0,
        "veryHigh": 250.0,
        "unit": "mg/dL",
    }
    assert resolve_thresholds("60", 80, 160, "240") == {
        "veryLow": 60.0,
        "low": 80.0,
        "high": 160.0,
        "veryHigh": 240.0,
        "unit": "mg/dL",
    }
    for invalid in (
        {"very_low": 70, "low": 70},
        {"low": 200, "high": 180},
        {"very_high": 1001},
        {"very_low": -1},
        {"low": "30"},
        {"high": "nan"},
        {"very_low": "inf"},
        {"low": "abc"},
        {"high": True},
    ):
        with pytest.raises(ValueError):
            resolve_thresholds(**invalid)


def test_unit_conversion_mgdl_and_mmol_matches_ingest_roundtrip():
    assert math.isclose(GLUCOSE_MGDL_PER_MMOL, GLUCOSE_MGDL_PER_MMOLL)
    assert math.isclose(GLUCOSE_MGDL_PER_MMOL, 180.156 / 10.0)
    assert convert_reading_to_mgdl(100, "mg/dL") == 100.0
    assert convert_reading_to_mgdl(100, "mg/dl") == 100.0
    assert convert_reading_to_mgdl(5.5, "mmol/L") == pytest.approx(5.5 * GLUCOSE_MGDL_PER_MMOL)
    assert convert_reading_to_mgdl(5.5, "mmol/l") == pytest.approx(5.5 * GLUCOSE_MGDL_PER_MMOL)
    assert convert_reading_to_mgdl(5.5, "mmol/L") == pytest.approx(99.0858)
    to_mmol = resolve_conversion("mg/dL", "mmol/L", "glucose")
    to_mgdl = resolve_conversion("mmol/L", "mg/dL", "glucose")
    assert to_mmol is not None and to_mgdl is not None
    mmol = 100.0 * to_mmol[0] + to_mmol[1]
    assert convert_reading_to_mgdl(mmol, "mmol/L") == pytest.approx(100.0)
    ingest = normalize_measurement(
        value=100.0,
        unit="mg/dL",
        preferred_unit="mmol/L",
        analyte="glucose-fasting",
    )
    assert ingest.value == pytest.approx(mmol)
    assert to_mgdl[0] == pytest.approx(GLUCOSE_MGDL_PER_MMOL)
    for value, unit in (
        (None, "mg/dL"),
        ("100", "mg/dL"),
        (True, "mg/dL"),
        (0, "mg/dL"),
        (-5, "mg/dL"),
        (100, None),
        (100, ""),
        (100, "g/L"),
        (float("nan"), "mg/dL"),
        (float("inf"), "mg/dL"),
        (2000.0001, "mg/dL"),
        (1e308, "mg/dL"),
        (1e308, "mmol/L"),
        (10**400, "mg/dL"),
        (2000.0 / GLUCOSE_MGDL_PER_MMOL + 0.001, "mmol/L"),
    ):
        assert convert_reading_to_mgdl(value, unit) is None
    assert convert_reading_to_mgdl(2000.0, "mg/dL") == 2000.0


def test_mean_sd_cv_gmi_and_formulas():
    summary = _summary(
        [
            _reading(WINDOW_START, 100),
            _reading(WINDOW_START + timedelta(minutes=5), 120),
        ]
    )
    metrics = summary["metrics"]
    assert metrics["meanGlucose"] == pytest.approx(110.0)
    assert metrics["standardDeviation"] == pytest.approx(math.sqrt(200.0))
    assert metrics["coefficientOfVariationPercent"] == pytest.approx(
        math.sqrt(200.0) / 110.0 * 100.0
    )
    assert metrics["gmi"]["percent"] == pytest.approx(3.31 + 0.02392 * 110.0)
    assert metrics["gmi"]["formula"] == GMI_FORMULA
    assert metrics["gmi"]["reliable"] is False
    assert metrics["gmi"]["days"] == 1
    assert metrics["timeInRange"]["percent"] == pytest.approx(100.0)
    assert metrics["timeInRange"]["minutesPerDay"] == pytest.approx(1440.0)
    assert summary["quality"]["readings"] == 2
    assert summary["quality"]["skippedReadings"] == 0
    assert summary["thresholds"]["unit"] == CGM_UNIT


def test_mmol_readings_convert_into_metrics():
    summary = _summary([_reading(WINDOW_START, 5.5, "mmol/L")])
    assert summary["metrics"]["meanGlucose"] == pytest.approx(5.5 * 18.0156)
    assert summary["quality"]["readings"] == 1


def test_invalid_rows_are_skipped_and_never_guessed():
    readings = [
        _reading(WINDOW_START, 100),
        _reading(WINDOW_START, None),
        _reading(WINDOW_START, "100"),
        _reading(WINDOW_START, 100, None),
        _reading(WINDOW_START, 100, "g/L"),
        _reading(None, 100),
        _reading("not-a-date", 100),
        "not-a-mapping",
        _reading(WINDOW_START, 0),
        _reading(WINDOW_START, -5),
        _reading(WINDOW_START, float("nan")),
        _reading(WINDOW_START, float("inf")),
    ]
    summary = _summary(readings)
    assert summary["quality"]["readings"] == 1
    assert summary["quality"]["skippedReadings"] == 11
    assert summary["metrics"]["meanGlucose"] == pytest.approx(100.0)


def test_implausible_and_huge_values_are_skipped_and_metrics_stay_finite():
    summary = _summary(
        [
            _reading(WINDOW_START, 100),
            _reading(WINDOW_START + timedelta(minutes=5), 1e308),
            _reading(WINDOW_START + timedelta(minutes=10), 2000.1),
            _reading(WINDOW_START + timedelta(minutes=15), 1e308, "mmol/L"),
            _reading(WINDOW_START + timedelta(minutes=20), 10**400),
        ]
    )
    assert summary["quality"]["readings"] == 1
    assert summary["quality"]["skippedReadings"] == 4
    assert summary["metrics"]["meanGlucose"] == pytest.approx(100.0)
    json.dumps(summary, allow_nan=False)


def test_null_timestamp_count_contributes_to_skipped_without_readings():
    summary = _summary([_reading(WINDOW_START, 100)], null_timestamp_readings=7)
    assert summary["quality"]["readings"] == 1
    assert summary["quality"]["skippedReadings"] == 7
    empty = _summary([], null_timestamp_readings=7)
    assert empty["metrics"] is None
    assert empty["quality"]["readings"] == 0
    assert empty["quality"]["skippedReadings"] == 7
    assert empty["agp"]["reason"] == "no_data"


def test_readings_outside_window_are_ignored_not_counted_as_skipped():
    readings = [
        _reading(WINDOW_START - timedelta(seconds=1), 200),
        _reading(WINDOW_START, 100),
        _reading(WINDOW_END, 120),
        _reading(WINDOW_END + timedelta(seconds=1), 300),
        _reading(None, 50),
    ]
    summary = _summary(readings)
    assert summary["quality"]["readings"] == 2
    assert summary["quality"]["skippedReadings"] == 1
    assert summary["metrics"]["meanGlucose"] == pytest.approx(110.0)
    assert summary["quality"]["firstReadingAt"] == "2026-01-01T00:00:00Z"
    assert summary["quality"]["lastReadingAt"] == "2026-01-02T00:00:00Z"


def test_all_skipped_is_empty_like():
    summary = _summary([_reading(None, 100), _reading(WINDOW_START, 100, "g/L")])
    assert summary["metrics"] is None
    assert summary["agp"]["available"] is False
    assert summary["agp"]["reason"] == "no_data"
    assert summary["quality"]["readings"] == 0
    assert summary["quality"]["skippedReadings"] == 2
    assert summary["quality"]["firstReadingAt"] is None
    assert summary["quality"]["lastReadingAt"] is None


def test_threshold_boundaries_are_inclusive_in_range_and_exclusive_extremes():
    summary = _values_summary([54, 70, 180, 250])
    metrics = summary["metrics"]
    assert metrics["timeInRange"]["percent"] == pytest.approx(50.0)
    assert metrics["timeBelowRange"]["veryLow"]["percent"] == pytest.approx(0.0)
    assert metrics["timeBelowRange"]["veryLow"]["threshold"] == 54.0
    assert metrics["timeBelowRange"]["low"]["percent"] == pytest.approx(25.0)
    assert metrics["timeBelowRange"]["low"]["threshold"] == 70.0
    assert metrics["timeAboveRange"]["high"]["percent"] == pytest.approx(25.0)
    assert metrics["timeAboveRange"]["high"]["threshold"] == 180.0
    assert metrics["timeAboveRange"]["veryHigh"]["percent"] == pytest.approx(0.0)
    assert metrics["timeAboveRange"]["veryHigh"]["threshold"] == 250.0
    assert metrics["burden"]["hypo"]["below54"]["percent"] == pytest.approx(0.0)
    assert metrics["burden"]["hypo"]["below70"]["percent"] == pytest.approx(25.0)
    assert metrics["burden"]["hyper"]["above180"]["percent"] == pytest.approx(25.0)
    assert metrics["burden"]["hyper"]["above250"]["percent"] == pytest.approx(0.0)

    outside = _values_summary([53.9, 69.9, 180.1, 250.1])["metrics"]
    assert outside["timeInRange"]["percent"] == pytest.approx(0.0)
    assert outside["timeBelowRange"]["veryLow"]["percent"] == pytest.approx(25.0)
    assert outside["timeBelowRange"]["low"]["percent"] == pytest.approx(50.0)
    assert outside["timeAboveRange"]["high"]["percent"] == pytest.approx(50.0)
    assert outside["timeAboveRange"]["veryHigh"]["percent"] == pytest.approx(25.0)


def test_custom_thresholds_change_bands():
    summary = _values_summary([60, 80, 160, 240, 300])
    custom = build_cgm_summary(
        [
            _reading(WINDOW_START, 60),
            _reading(WINDOW_START + timedelta(minutes=5), 80),
            _reading(WINDOW_START + timedelta(minutes=10), 160),
            _reading(WINDOW_START + timedelta(minutes=15), 240),
            _reading(WINDOW_START + timedelta(minutes=20), 300),
        ],
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        days_in_window=1,
        thresholds={"veryLow": 60, "low": 80, "high": 160, "veryHigh": 240},
    )
    assert summary["thresholds"]["low"] == 70.0
    assert custom["thresholds"]["veryLow"] == 60.0
    assert custom["thresholds"]["low"] == 80.0
    assert custom["thresholds"]["high"] == 160.0
    assert custom["thresholds"]["veryHigh"] == 240.0
    assert custom["metrics"]["timeBelowRange"]["veryLow"]["percent"] == pytest.approx(0.0)
    assert custom["metrics"]["timeAboveRange"]["veryHigh"]["percent"] == pytest.approx(20.0)
    assert custom["metrics"]["timeInRange"]["percent"] == pytest.approx(40.0)


def test_gmi_reliability_requires_fourteen_local_days():
    start = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    thirteen = [_reading(start + timedelta(days=day), 120) for day in range(13)]
    summary_13 = _summary(
        thirteen,
        days_in_window=90,
        window_start=start,
        window_end=start + timedelta(days=90),
    )
    assert summary_13["metrics"]["gmi"]["reliable"] is False
    assert summary_13["metrics"]["gmi"]["days"] == 13
    assert summary_13["metrics"]["standardDeviation"] == pytest.approx(0.0)
    assert summary_13["metrics"]["coefficientOfVariationPercent"] == pytest.approx(0.0)

    fourteen = [_reading(start + timedelta(days=day), 120) for day in range(14)]
    summary_14 = _summary(
        fourteen,
        days_in_window=90,
        window_start=start,
        window_end=start + timedelta(days=90),
    )
    assert summary_14["metrics"]["gmi"]["reliable"] is True
    assert summary_14["metrics"]["gmi"]["days"] == 14
    assert summary_14["metrics"]["gmi"]["percent"] == pytest.approx(3.31 + 0.02392 * 120)


def test_single_reading_edge():
    summary = _summary([_reading(WINDOW_START + timedelta(hours=12), 100)])
    metrics = summary["metrics"]
    assert metrics["meanGlucose"] == pytest.approx(100.0)
    assert metrics["standardDeviation"] is None
    assert metrics["coefficientOfVariationPercent"] is None
    assert metrics["gmi"]["percent"] == pytest.approx(3.31 + 0.02392 * 100.0)
    assert metrics["timeInRange"]["percent"] == pytest.approx(100.0)
    assert metrics["burden"]["hypo"]["below54"]["episodes"] == 0
    assert summary["quality"]["firstReadingAt"] == summary["quality"]["lastReadingAt"]
    assert summary["quality"]["firstReadingAt"].endswith("Z")
    assert summary["agp"]["available"] is False
    assert summary["agp"]["reason"] == "insufficient_days"
    bin_noon = summary["agp"]["bins"][24]
    assert bin_noon["startMinute"] == 720
    assert bin_noon["endMinute"] == 750
    assert bin_noon["count"] == 1
    assert bin_noon["p10"] == pytest.approx(100.0)
    assert bin_noon["p50"] == pytest.approx(100.0)
    assert bin_noon["mean"] == pytest.approx(100.0)


def test_empty_readings_shape():
    summary = _summary([])
    assert summary["metrics"] is None
    agp = summary["agp"]
    assert agp["available"] is False
    assert agp["reason"] == "no_data"
    assert agp["minimumDays"] == 5
    assert agp["minimumCoveragePercent"] == 70.0
    assert agp["daysWithData"] == 0
    assert agp["coveragePercent"] == 0.0
    assert len(agp["bins"]) == 48
    for index, item in enumerate(agp["bins"]):
        assert item["startMinute"] == index * 30
        assert item["endMinute"] == index * 30 + 30
        assert item["count"] == 0
        for key in ("p10", "p25", "p50", "p75", "p90", "mean"):
            assert item[key] is None
    quality = summary["quality"]
    assert quality == {
        "readings": 0,
        "skippedReadings": 0,
        "daysWithData": 0,
        "daysInWindow": 1,
        "coveragePercent": 0.0,
        "firstReadingAt": None,
        "lastReadingAt": None,
        "timezone": "UTC",
    }


def test_agp_percentiles_linear_interpolation_and_bins():
    readings = [
        _reading(datetime(2026, 1, 1, 0, 0, tzinfo=UTC), 40),
        _reading(datetime(2026, 1, 1, 0, 5, tzinfo=UTC), 10),
        _reading(datetime(2026, 1, 1, 0, 10, tzinfo=UTC), 30),
        _reading(datetime(2026, 1, 1, 0, 15, tzinfo=UTC), 20),
    ]
    agp = _summary(readings)["agp"]
    assert len(agp["bins"]) == 48
    first = agp["bins"][0]
    assert first["count"] == 4
    assert first["p10"] == pytest.approx(13.0)
    assert first["p25"] == pytest.approx(17.5)
    assert first["p50"] == pytest.approx(25.0)
    assert first["p75"] == pytest.approx(32.5)
    assert first["p90"] == pytest.approx(37.0)
    assert first["mean"] == pytest.approx(25.0)
    assert agp["bins"][1]["count"] == 0
    assert agp["bins"][1]["p50"] is None
    assert agp["bins"][-1]["startMinute"] == 1410
    assert agp["bins"][-1]["endMinute"] == 1440


def test_agp_availability_reasons_and_thresholds():
    base = datetime(2026, 1, 1, tzinfo=UTC)

    four_days = [
        _reading(base + timedelta(days=day, minutes=5 * slot), 100)
        for day in range(4)
        for slot in range(288)
    ]
    summary_four = _summary(
        four_days,
        days_in_window=4,
        window_start=base,
        window_end=base + timedelta(days=4),
    )
    assert summary_four["agp"]["available"] is False
    assert summary_four["agp"]["reason"] == "insufficient_days"
    assert summary_four["agp"]["daysWithData"] == 4
    assert summary_four["agp"]["coveragePercent"] == pytest.approx(100.0)

    five_sparse = [
        _reading(base + timedelta(days=day, minutes=5 * slot), 100)
        for day in range(5)
        for slot in range(5)
    ]
    summary_sparse = _summary(
        five_sparse,
        days_in_window=5,
        window_start=base,
        window_end=base + timedelta(days=5),
    )
    assert summary_sparse["agp"]["available"] is False
    assert summary_sparse["agp"]["reason"] == "insufficient_coverage"
    assert summary_sparse["agp"]["daysWithData"] == 5

    def spread(count: int, days: int = 5):
        return [
            _reading(
                base + timedelta(days=index % days, minutes=5 * (index // days)),
                100,
            )
            for index in range(count)
        ]

    window_end = base + timedelta(days=5)
    summary_below = _summary(
        spread(1007), days_in_window=5, window_start=base, window_end=window_end
    )
    assert summary_below["agp"]["coveragePercent"] == pytest.approx(1007 / 1440 * 100)
    assert summary_below["agp"]["available"] is False
    assert summary_below["agp"]["reason"] == "insufficient_coverage"

    summary_exact = _summary(
        spread(1008), days_in_window=5, window_start=base, window_end=window_end
    )
    assert summary_exact["agp"]["coveragePercent"] == pytest.approx(70.0)
    assert summary_exact["agp"]["available"] is True
    assert summary_exact["agp"]["reason"] is None


def test_timezone_binning_edge_utc_vs_plus_two():
    readings = [
        _reading(datetime(2026, 1, 15, 0, 15, tzinfo=UTC), 100),
        _reading(datetime(2026, 1, 15, 10, 15, tzinfo=UTC), 110),
    ]
    window = {
        "window_start": datetime(2026, 1, 15, tzinfo=UTC),
        "window_end": datetime(2026, 1, 16, tzinfo=UTC),
    }
    utc = _summary(readings, timezone="UTC", **window)
    assert utc["quality"]["timezone"] == "UTC"
    assert utc["agp"]["bins"][0]["count"] == 1
    assert utc["agp"]["bins"][20]["count"] == 1
    assert utc["agp"]["bins"][4]["count"] == 0

    athens = _summary(readings, timezone="Europe/Athens", **window)
    assert athens["quality"]["timezone"] == "Europe/Athens"
    assert athens["agp"]["bins"][0]["count"] == 0
    assert athens["agp"]["bins"][4]["count"] == 1
    assert athens["agp"]["bins"][24]["count"] == 1


def test_dst_transition_agp_bins_new_york():
    spring_readings = [
        _reading(datetime(2026, 3, 8, 6, 45, tzinfo=UTC), 100),
        _reading(datetime(2026, 3, 8, 7, 15, tzinfo=UTC), 110),
    ]
    spring = _summary(
        spring_readings,
        timezone="America/New_York",
        window_start=datetime(2026, 3, 8, tzinfo=UTC),
        window_end=datetime(2026, 3, 9, tzinfo=UTC),
    )
    assert spring["agp"]["bins"][3]["count"] == 1
    assert spring["agp"]["bins"][4]["count"] == 0
    assert spring["agp"]["bins"][6]["count"] == 1

    fall_readings = [
        _reading(datetime(2026, 11, 1, 5, 30, tzinfo=UTC), 100),
        _reading(datetime(2026, 11, 1, 6, 30, tzinfo=UTC), 110),
        _reading(datetime(2026, 11, 1, 7, 15, tzinfo=UTC), 120),
    ]
    fall = _summary(
        fall_readings,
        timezone="America/New_York",
        window_start=datetime(2026, 11, 1, tzinfo=UTC),
        window_end=datetime(2026, 11, 2, tzinfo=UTC),
    )
    assert fall["agp"]["bins"][3]["count"] == 2
    assert fall["agp"]["bins"][4]["count"] == 1


def test_episodes_contiguous_runs_gap_and_span_rules():
    base = datetime(2026, 1, 1, tzinfo=UTC)
    values = [
        (0, 50),
        (10, 50),
        (20, 50),
        (30, 100),
        (60, 50),
        (75, 50),
        (80, 100),
        (120, 50),
        (125, 50),
        (130, 100),
        (180, 50),
        (220, 50),
        (230, 100),
        (240, 50),
        (260, 50),
        (300, 50),
        (330, 50),
        (360, 201),
        (370, 201),
        (380, 201),
        (390, 100),
        (420, 251),
        (430, 251),
        (440, 251),
        (450, 100),
    ]
    readings = [_reading(base + timedelta(minutes=minute), value) for minute, value in values]
    burden = _summary(readings)["metrics"]["burden"]
    assert burden["hypo"]["below54"]["episodes"] == 4
    assert burden["hypo"]["below70"]["episodes"] == 4
    assert burden["hyper"]["above180"]["episodes"] == 2
    assert burden["hyper"]["above250"]["episodes"] == 1

    shuffled = list(reversed(readings))
    shuffled_burden = _summary(shuffled)["metrics"]["burden"]
    assert shuffled_burden["hypo"]["below54"]["episodes"] == 4
    assert shuffled_burden["hyper"]["above180"]["episodes"] == 2
    assert shuffled_burden["hyper"]["above250"]["episodes"] == 1


def test_out_of_order_timestamps_are_sorted_and_all_rows_kept():
    base = datetime(2026, 1, 1, tzinfo=UTC)
    readings = [
        _reading(base + timedelta(minutes=20), 90),
        _reading(base, 80),
        _reading(base + timedelta(minutes=5), 100),
        _reading(base + timedelta(minutes=5), 100),
    ]
    summary = _summary(readings)
    quality = summary["quality"]
    assert quality["readings"] == 4
    assert quality["firstReadingAt"] == "2026-01-01T00:00:00Z"
    assert quality["lastReadingAt"] == "2026-01-01T00:20:00Z"
    assert summary["metrics"]["meanGlucose"] == pytest.approx(92.5)
    assert summary["agp"]["bins"][0]["count"] == 4


def test_resolve_timezone_validation():
    assert resolve_timezone(None) == ("UTC", resolve_timezone("UTC")[1])
    assert resolve_timezone(" Europe/Athens ")[0] == "Europe/Athens"
    for invalid in ("", "   ", "Not/AZone", "UTC+2", "../etc/passwd"):
        with pytest.raises(ValueError):
            resolve_timezone(invalid)
    with pytest.raises(ValueError):
        _summary([], timezone="Not/AZone")


def test_resolve_window_defaults_and_bounds():
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    start, end, days = resolve_window(None, None, None, now=now)
    assert (start, end, days) == (now - timedelta(days=14), now, 14)

    start, end, days = resolve_window("2026-01-01", "2026-01-02", None)
    assert start == datetime(2026, 1, 1, tzinfo=UTC)
    assert end == datetime(2026, 1, 2, 23, 59, 59, 999999, tzinfo=UTC)
    assert days == 2

    start, end, days = resolve_window("2026-01-01T00:00:00", "2026-01-03T00:00:00", None)
    assert start == datetime(2026, 1, 1, tzinfo=UTC)
    assert end == datetime(2026, 1, 3, tzinfo=UTC)
    assert days == 2

    start, _, _ = resolve_window("2026-01-01T02:00:00+02:00", "2026-01-02T00:00:00Z", None)
    assert start == datetime(2026, 1, 1, tzinfo=UTC)

    start, end, days = resolve_window(None, "2026-01-10", 7, now=now)
    assert end == datetime(2026, 1, 10, 23, 59, 59, 999999, tzinfo=UTC)
    assert start == end - timedelta(days=7)
    assert days == 7

    start, end, days = resolve_window("2026-01-01", "2026-03-31", None)
    assert days == 90

    for start_arg, end_arg, days_arg in (
        ("2026-01-02", "2026-01-01", None),
        ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", None),
        ("2026-01-01", "2026-04-15", None),
        (None, None, 0),
        (None, None, 91),
        (None, None, "abc"),
        (None, None, "1.5"),
        ("not-a-date", None, None),
        ("", None, None),
    ):
        with pytest.raises(ValueError):
            resolve_window(start_arg, end_arg, days_arg, now=now)


def test_disclaimer_constant_is_informational():
    assert "not a diagnosis" in CGM_DISCLAIMER
    assert "not a diagnosis or treatment recommendation" in CGM_DISCLAIMER


def test_golden_fixture():
    fixture_path = Path(__file__).parent / "fixtures" / "cgm_golden.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    window = fixture["window"]
    summary = build_cgm_summary(
        fixture["readings"],
        window_start=datetime.fromisoformat(window["start"].replace("Z", "+00:00")),
        window_end=datetime.fromisoformat(window["end"].replace("Z", "+00:00")),
        days_in_window=window["days"],
        timezone=fixture["timezone"],
        thresholds=fixture.get("thresholds"),
    )
    expected = fixture["expected"]
    assert summary["quality"]["readings"] == expected["readings"]
    assert summary["quality"]["skippedReadings"] == expected["skippedReadings"]
    assert summary["quality"]["daysWithData"] == expected["daysWithData"]
    assert summary["quality"]["coveragePercent"] == pytest.approx(expected["coveragePercent"])
    metrics = summary["metrics"]
    assert metrics["meanGlucose"] == pytest.approx(expected["meanGlucose"])
    assert metrics["standardDeviation"] == pytest.approx(expected["standardDeviation"])
    assert metrics["coefficientOfVariationPercent"] == pytest.approx(
        expected["coefficientOfVariationPercent"]
    )
    assert metrics["gmi"]["percent"] == pytest.approx(expected["gmiPercent"])
    assert metrics["gmi"]["reliable"] is expected["gmiReliable"]
    assert metrics["timeInRange"]["percent"] == pytest.approx(expected["timeInRangePercent"])
    assert metrics["timeBelowRange"]["veryLow"]["percent"] == pytest.approx(
        expected["below54Percent"]
    )
    assert metrics["timeBelowRange"]["low"]["percent"] == pytest.approx(expected["below70Percent"])
    assert metrics["timeAboveRange"]["high"]["percent"] == pytest.approx(
        expected["above180Percent"]
    )
    assert metrics["timeAboveRange"]["veryHigh"]["percent"] == pytest.approx(
        expected["above250Percent"]
    )
    assert summary["thresholds"] == {
        "veryLow": fixture["thresholds"]["veryLow"],
        "low": fixture["thresholds"]["low"],
        "high": fixture["thresholds"]["high"],
        "veryHigh": fixture["thresholds"]["veryHigh"],
        "unit": "mg/dL",
    }
    assert summary["agp"]["available"] is False
    assert summary["agp"]["reason"] == "insufficient_days"
    assert summary["agp"]["bins"][0]["count"] == expected["agpBin0Count"]
    assert summary["agp"]["bins"][0]["mean"] == pytest.approx(expected["agpBin0Mean"])
    assert summary["agp"]["bins"][1]["count"] == expected["agpBin1Count"]
    assert summary["agp"]["bins"][1]["mean"] == pytest.approx(expected["agpBin1Mean"])
    burden = metrics["burden"]
    assert burden["hypo"]["below54"]["episodes"] == expected["hypoBelow54Episodes"]
    assert burden["hypo"]["below70"]["episodes"] == expected["hypoBelow70Episodes"]
    assert burden["hyper"]["above180"]["episodes"] == expected["hyperAbove180Episodes"]
    assert burden["hyper"]["above250"]["episodes"] == expected["hyperAbove250Episodes"]
