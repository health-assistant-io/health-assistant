"""Neutral biomarker report availability registry tests."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.services.biomarkers import report_registry
from app.services.biomarkers.report_registry import REPORT_DEFINITIONS, available_reports_for
from app.services.catalog.catalog_write_service import serialize_biomarker


def test_cgm_rule_is_registered_in_declared_order():
    assert [report_id for report_id, _ in REPORT_DEFINITIONS] == ["cgm"]
    assert available_reports_for("2339-0", None) == ["cgm"]
    assert available_reports_for(None, "glucose") == ["cgm"]


def test_unknown_or_non_family_definitions_have_no_reports():
    assert available_reports_for("9999-9", "unknown-definition") == []
    assert available_reports_for(None, None) == []


def test_available_reports_preserves_declared_predicate_order(monkeypatch):
    def always(_code, _slug):
        return True

    def never(_code, _slug):
        return False

    monkeypatch.setattr(
        report_registry,
        "REPORT_DEFINITIONS",
        (("first", always), ("skipped", never), ("second", always)),
    )
    assert report_registry.available_reports_for("anything", "anything") == ["first", "second"]


def _definition(*, code: str | None, slug: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        slug=slug,
        seed_key=None,
        coding_system=SimpleNamespace(value="loinc"),
        code=code,
        name="Blood Glucose",
        description=None,
        class_concept_id=None,
        class_concept=None,
        aliases=[],
        preferred_unit_id=None,
        preferred_unit=None,
        info=None,
        reference_range_min=None,
        reference_range_max=None,
        reference_ranges=[],
        is_telemetry=False,
        value_type=SimpleNamespace(value="quantity"),
        supports_multi_state=False,
        allowed_states=[],
        meta_data=None,
        scope=SimpleNamespace(value="system"),
        tenant_id=None,
        created_by=None,
    )


def test_serializer_available_reports_field_is_unchanged():
    cgm = serialize_biomarker(_definition(code="2339-0", slug="glucose"))
    other = serialize_biomarker(_definition(code="2524-7", slug="lactate"))
    assert cgm["available_reports"] == ["cgm"]
    assert other["available_reports"] == []
