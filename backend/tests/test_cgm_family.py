"""Pure CGM-family predicate + report availability (closed vocabulary)."""

from __future__ import annotations

import pytest

from app.services.analytics.cgm_family import (
    is_cgm_family,
    normalize_code,
    normalize_slug,
)
from app.services.biomarkers.report_registry import available_reports_for


@pytest.mark.parametrize(
    ("code", "slug"),
    [
        ("2339-0", None),
        ("2345-7", None),
        (" 2339-0 ", None),
        (None, "glucose"),
        (None, "blood-glucose"),
        (None, "glucose-fasting"),
        (None, "continuous-glucose"),
        (None, "Glucose"),
        (None, "BLOOD_GLUCOSE"),
        (None, " glucose_fasting "),
        (None, "continuous_glucose"),
        ("2339-0", "glucose"),
    ],
)
def test_cgm_family_matches_closed_codes_and_normalized_slugs(code, slug):
    assert is_cgm_family(code, slug) is True
    assert available_reports_for(code, slug) == ["cgm"]


@pytest.mark.parametrize(
    ("code", "slug"),
    [
        (None, None),
        ("", ""),
        ("   ", "   "),
        ("2339-0x", None),
        ("9999-9", None),
        ("2524-7", "lactate"),
        (None, "my-glucose"),
        (None, "glucose-serum"),
    ],
)
def test_non_family_or_empty_inputs_are_not_cgm(code, slug):
    assert is_cgm_family(code, slug) is False
    assert available_reports_for(code, slug) == []


def test_either_family_field_qualifies():
    assert is_cgm_family("2524-7", "glucose-fasting") is True
    assert is_cgm_family("2339-0", "lactate") is True


def test_alias_or_name_only_definitions_do_not_match():
    assert is_cgm_family(None, "blood-sugar") is False
    assert is_cgm_family(None, "glucose-alias") is False
    assert available_reports_for(None, "my-glucose-definition") == []


def test_normalizers_reject_non_text_and_blank():
    assert normalize_code(None) is None
    assert normalize_code(123) is None
    assert normalize_code("  ") is None
    assert normalize_code(" 2339-0 ") == "2339-0"
    assert normalize_slug(None) is None
    assert normalize_slug(123) is None
    assert normalize_slug("  ") is None
    assert normalize_slug(" Blood_Glucose ") == "blood-glucose"
