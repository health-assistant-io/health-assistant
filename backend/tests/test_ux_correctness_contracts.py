"""Clinical truth contracts for UX remediation 0021 W1 (HITL-UX-07 A)."""

from __future__ import annotations

from app.services.biomarkers.reference_ranges import range_status


def test_range_status_never_flags_in_range_value_high() -> None:
    assert range_status(5.4, 3.1, 5.49) == "Normal"
    assert range_status(4.8, 3.1, 5.17) == "Normal"


def test_range_status_flags_out_of_range_values() -> None:
    assert range_status(5.5, 3.1, 5.49) == "High"
    assert range_status(3.0, 3.1, 5.49) == "Low"


def test_range_status_handles_one_sided_ranges() -> None:
    assert range_status(12, None, 10) == "High"
    assert range_status(9, None, 10) == "Normal"
    assert range_status(3, 4, None) == "Low"
    assert range_status(5, 4, None) == "Normal"


def test_range_status_handles_missing_values() -> None:
    assert range_status(None, 3.1, 5.49) == "Normal"
