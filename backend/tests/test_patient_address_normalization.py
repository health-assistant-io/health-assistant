"""Tests for Patient.address.line normalization before FHIR validation."""

import uuid

from app.models.enums import Gender
from app.models.fhir.patient import Patient
from app.services.fhir.fhir_helpers import assert_valid_fhir
from app.services.fhir.fhir_service import _normalize_patient_address


def test_string_line_wrapped_without_mutating_input():
    raw = [{"line": "  Тестовая, 1к1, кв. 2  ", "city": "Москва"}]

    result = _normalize_patient_address(raw)

    assert result == [{"line": ["Тестовая, 1к1, кв. 2"], "city": "Москва"}]
    assert raw == [{"line": "  Тестовая, 1к1, кв. 2  ", "city": "Москва"}]


def test_blank_string_line_omitted_and_other_fields_kept():
    result = _normalize_patient_address([{"line": "   ", "city": "Москва", "postalCode": "123456"}])

    assert result == [{"city": "Москва", "postalCode": "123456"}]


def test_list_line_dict_and_empty_values():
    assert _normalize_patient_address(None) is None
    assert _normalize_patient_address([]) == []
    assert _normalize_patient_address([{"line": ["a", "b"], "city": "X"}]) == [
        {"line": ["a", "b"], "city": "X"}
    ]
    assert _normalize_patient_address({"line": "Street 1"}) == [{"line": ["Street 1"]}]


def test_normalized_address_passes_write_time_fhir_gate():
    patient = Patient(
        id=uuid.uuid4(),
        name={"given": ["Иван"], "family": "Иванов"},
        gender=Gender.MALE,
        address=_normalize_patient_address(
            [{"line": "Тестовая, 1к1, кв. 2", "city": "Москва"}]
        ),
    )

    fhir = assert_valid_fhir(patient)

    assert fhir["address"][0]["line"] == ["Тестовая, 1к1, кв. 2"]
    assert fhir["address"][0]["city"] == "Москва"
