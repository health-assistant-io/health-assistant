"""Endpoint tests for GET /api/v1/analytics/cgm against real DB sessions."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, CodingSystem, Role
from app.models.fhir.patient import Observation, Patient
from app.services.analytics.cgm import CGM_DISCLAIMER
from tests._auth_helpers import auth_headers, create_tenant, create_user

PRIMARY_CODE = "2339-0"
FALLBACK_CODE = "2345-7"
CORE_ROOT = Path(__file__).resolve().parents[2]
BRIDGE_SCHEMA_PATH = (
    CORE_ROOT
    / "backend"
    / "app"
    / "extensions"
    / "builtin"
    / "health_assistant_bridge"
    / "schema"
    / "bridge-api.schema.json"
)
CGM_FIXTURE_PATH = (
    CORE_ROOT
    / "integrations"
    / "health-assistant-bridge"
    / "conformance"
    / "fixtures"
    / "cgm-analytics.json"
)


def _validate_against_schema(instance, schema, components, path="$"):
    """Strict structural validation for the bridge schema subset (no deps)."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        assert name in components, f"{path}: dangling ref {schema['$ref']}"
        return _validate_against_schema(instance, components[name], components, path)
    if "anyOf" in schema:
        failures = []
        for option in schema["anyOf"]:
            try:
                _validate_against_schema(instance, option, components, path)
                return
            except AssertionError as exc:
                failures.append(str(exc))
        raise AssertionError(f"{path}: matched no anyOf branch: {failures}")
    if "type" in schema:
        declared = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if instance is None:
            assert "null" in declared, f"{path}: null not allowed by {declared}"
            return
        non_null = [kind for kind in declared if kind != "null"]
        checks = {
            "string": lambda value: isinstance(value, str),
            "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
            "number": lambda value: isinstance(value, int | float) and not isinstance(value, bool),
            "boolean": lambda value: isinstance(value, bool),
            "object": lambda value: isinstance(value, dict),
            "array": lambda value: isinstance(value, list),
        }
        assert any(checks[kind](instance) for kind in non_null), (
            f"{path}: {type(instance).__name__} does not match {non_null}"
        )
    if "enum" in schema:
        assert instance in schema["enum"], f"{path}: {instance!r} not in {schema['enum']}"
    if isinstance(instance, dict):
        for field in schema.get("required", []):
            assert field in instance, f"{path}: missing required {field}"
        for field, prop in schema.get("properties", {}).items():
            if field in instance:
                _validate_against_schema(instance[field], prop, components, f"{path}.{field}")
    if isinstance(instance, list) and "items" in schema:
        for index, item in enumerate(instance):
            _validate_against_schema(item, schema["items"], components, f"{path}[{index}]")


async def _add_patient(tenant_id, user_id=None) -> uuid.UUID:
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as session:
        session.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name={"family": "CGM", "given": ["Case"]},
                gender="UNKNOWN",
            )
        )
        await session.commit()
    return patient_id


async def _add_definition(
    tenant_id,
    *,
    slug: str,
    code: str | None,
    name: str,
    aliases: list[str] | None = None,
    is_global: bool = False,
) -> uuid.UUID:
    definition_id = uuid.uuid4()
    async with AsyncSessionLocal() as session:
        session.add(
            BiomarkerDefinition(
                id=definition_id,
                scope=CatalogScope.SYSTEM if is_global else CatalogScope.TENANT,
                tenant_id=None if is_global else tenant_id,
                slug=slug,
                coding_system=CodingSystem.LOINC,
                code=code,
                name=name,
                aliases=aliases or [],
                is_telemetry=False,
            )
        )
        await session.commit()
    return definition_id


async def _delete_definition(definition_id: uuid.UUID) -> None:
    async with AsyncSessionLocal() as session:
        definition = await session.get(BiomarkerDefinition, definition_id)
        if definition is not None:
            await session.delete(definition)
            await session.commit()


async def _add_observation(
    tenant_id,
    patient_id,
    *,
    when: datetime | None,
    value=100,
    unit: str | None = "mg/dL",
    code: str = PRIMARY_CODE,
    text: str = "Glucose",
    biomarker_id=None,
    subject_reference: str | None = None,
    deleted_at: datetime | None = None,
    value_quantity_unset: bool = False,
    value_quantity_override: dict | None = None,
) -> uuid.UUID:
    observation_id = uuid.uuid4()
    if subject_reference is None:
        subject_reference = f"Patient/{patient_id}" if patient_id else None
    async with AsyncSessionLocal() as session:
        if value_quantity_override is not None:
            quantity = value_quantity_override
        elif value_quantity_unset:
            quantity = None
        else:
            quantity = {"value": value, "unit": unit}
        session.add(
            Observation(
                id=observation_id,
                tenant_id=tenant_id,
                patient_id=patient_id,
                status="final",
                code={
                    "coding": [{"system": "http://loinc.org", "code": code}],
                    "text": text,
                },
                subject={"reference": subject_reference},
                value_quantity=quantity,
                effective_datetime=when,
                biomarker_id=biomarker_id,
                deleted_at=deleted_at,
            )
        )
        await session.commit()
    return observation_id


@pytest_asyncio.fixture
async def world():
    tenant_a = await create_tenant("CGM Tenant A")
    admin_a = await create_user(role=Role.ADMIN, tenant_id=tenant_a)
    owner_a = await create_user(role=Role.USER, tenant_id=tenant_a)
    other_a = await create_user(role=Role.USER, tenant_id=tenant_a)
    tenant_b = await create_tenant("CGM Tenant B")
    admin_b = await create_user(role=Role.ADMIN, tenant_id=tenant_b)
    patient_a = await _add_patient(tenant_a, owner_a.id)
    patient_b = await _add_patient(tenant_b)
    return {
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
        "admin_a": admin_a,
        "owner_a": owner_a,
        "other_a": other_a,
        "admin_b": admin_b,
        "patient_a": patient_a,
        "patient_b": patient_b,
    }


async def _get(client: AsyncClient, headers: dict, **params):
    return await client.get("/api/v1/analytics/cgm", params=params, headers=headers)


@pytest.mark.asyncio
async def test_cgm_endpoint_metrics_contract_unit_conversion_and_schema(
    async_client: AsyncClient, world
):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    definition_id = await _add_definition(
        tenant_id, slug="glucose", code=PRIMARY_CODE, name="Blood Glucose"
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        value=60,
        biomarker_id=definition_id,
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 1, 0, 15, tzinfo=UTC),
        value=5.5,
        unit="mmol/L",
        biomarker_id=definition_id,
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 1, 0, 30, tzinfo=UTC),
        value=180,
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 1, 0, 45, tzinfo=UTC),
        value=8,
        unit="g/L",
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 1, 0, 59, tzinfo=UTC),
        value=100,
        code="9999-9",
        text="Other test",
    )

    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
        timezone="UTC",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "schemaVersion",
        "patientId",
        "window",
        "source",
        "unit",
        "thresholds",
        "metrics",
        "agp",
        "quality",
        "disclaimer",
    }
    assert body["schemaVersion"] == 1
    assert body["patientId"] == str(patient_id)
    assert body["unit"] == "mg/dL"
    assert body["disclaimer"] == CGM_DISCLAIMER
    assert body["window"] == {
        "start": "2026-01-01T00:00:00Z",
        "end": "2026-01-02T00:00:00Z",
        "days": 1,
        "timezone": "UTC",
    }
    assert set(body["source"]) == {
        "biomarkerCodes",
        "biomarkerSlugs",
        "readings",
        "skippedReadings",
        "firstReadingAt",
        "lastReadingAt",
    }
    assert body["source"]["biomarkerCodes"] == [PRIMARY_CODE]
    assert body["source"]["biomarkerSlugs"] == ["glucose"]
    assert body["source"]["readings"] == 3
    assert body["source"]["skippedReadings"] == 1
    assert body["source"]["firstReadingAt"] == "2026-01-01T00:00:00Z"
    assert body["source"]["lastReadingAt"] == "2026-01-01T00:30:00Z"
    assert body["thresholds"] == {
        "veryLow": 54.0,
        "low": 70.0,
        "high": 180.0,
        "veryHigh": 250.0,
        "unit": "mg/dL",
    }

    metrics = body["metrics"]
    assert set(metrics) == {
        "meanGlucose",
        "standardDeviation",
        "coefficientOfVariationPercent",
        "gmi",
        "timeInRange",
        "timeBelowRange",
        "timeAboveRange",
        "burden",
    }
    expected_mean = (60 + 5.5 * 18.0156 + 180) / 3
    assert metrics["meanGlucose"] == pytest.approx(expected_mean)
    assert metrics["gmi"]["percent"] == pytest.approx(3.31 + 0.02392 * expected_mean)
    assert set(metrics["gmi"]) == {"percent", "reliable", "days", "formula"}
    assert metrics["gmi"]["reliable"] is False
    assert metrics["gmi"]["days"] == 1
    assert metrics["timeInRange"]["percent"] == pytest.approx(2 / 3 * 100)
    assert metrics["timeInRange"]["minutesPerDay"] == pytest.approx(2 / 3 * 1440)
    assert metrics["timeBelowRange"]["veryLow"] == {
        "threshold": 54.0,
        "percent": pytest.approx(0.0),
        "minutesPerDay": pytest.approx(0.0),
    }
    assert metrics["timeBelowRange"]["low"]["threshold"] == 70.0
    assert metrics["timeBelowRange"]["low"]["percent"] == pytest.approx(1 / 3 * 100)
    assert metrics["timeAboveRange"]["high"]["threshold"] == 180.0
    assert metrics["timeAboveRange"]["high"]["percent"] == pytest.approx(0.0)
    assert metrics["timeAboveRange"]["veryHigh"]["threshold"] == 250.0
    assert set(metrics["burden"]) == {"hypo", "hyper"}
    assert set(metrics["burden"]["hypo"]) == {"below54", "below70"}
    assert set(metrics["burden"]["hyper"]) == {"above180", "above250"}
    for entry in (
        metrics["burden"]["hypo"]["below54"],
        metrics["burden"]["hypo"]["below70"],
        metrics["burden"]["hyper"]["above180"],
        metrics["burden"]["hyper"]["above250"],
    ):
        assert set(entry) == {"percent", "minutesPerDay", "episodes"}

    agp = body["agp"]
    assert set(agp) == {
        "available",
        "reason",
        "minimumDays",
        "minimumCoveragePercent",
        "daysWithData",
        "coveragePercent",
        "bins",
    }
    assert agp["available"] is False
    assert agp["reason"] == "insufficient_days"
    assert agp["minimumDays"] == 5
    assert agp["minimumCoveragePercent"] == 70.0
    assert len(agp["bins"]) == 48
    assert set(agp["bins"][0]) == {
        "startMinute",
        "endMinute",
        "count",
        "p10",
        "p25",
        "p50",
        "p75",
        "p90",
        "mean",
    }
    assert agp["bins"][0]["count"] == 2
    assert agp["bins"][1]["count"] == 1
    assert agp["bins"][2]["count"] == 0
    assert agp["bins"][2]["p50"] is None

    assert body["quality"] == {
        "readings": 3,
        "skippedReadings": 1,
        "daysWithData": 1,
        "daysInWindow": 1,
        "coveragePercent": pytest.approx(3 / 288 * 100),
        "firstReadingAt": "2026-01-01T00:00:00Z",
        "lastReadingAt": "2026-01-01T00:30:00Z",
        "timezone": "UTC",
    }


@pytest.mark.asyncio
async def test_cgm_endpoint_patient_access_and_tenant_patient_isolation(
    async_client: AsyncClient, world
):
    tenant_a, patient_a = world["tenant_a"], world["patient_a"]
    patient_other = await _add_patient(tenant_a, world["owner_a"].id)
    other_reference = uuid.uuid4()
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)

    await _add_observation(tenant_a, patient_a, when=when, value=100)
    await _add_observation(tenant_a, patient_other, when=when, value=200)
    await _add_observation(world["tenant_b"], world["patient_b"], when=when, value=300)
    await _add_observation(
        tenant_a,
        None,
        when=when + timedelta(minutes=5),
        value=90,
        subject_reference=f"Patient/{patient_a}",
    )
    await _add_observation(
        tenant_a,
        None,
        when=when + timedelta(minutes=10),
        value=110,
        subject_reference=f"Patient/{other_reference}",
    )
    await _add_observation(
        tenant_a,
        patient_a,
        when=when + timedelta(minutes=15),
        value=120,
        deleted_at=datetime.now(UTC),
    )

    params = {
        "patient_id": str(patient_a),
        "start_date": "2026-01-01T00:00:00Z",
        "end_date": "2026-01-02T00:00:00Z",
    }

    owner_response = await async_client.get(
        "/api/v1/analytics/cgm",
        params=params,
        headers=await auth_headers(world["owner_a"]),
    )
    assert owner_response.status_code == 200, owner_response.text
    owner_body = owner_response.json()
    assert owner_body["quality"]["readings"] == 2
    assert owner_body["metrics"]["meanGlucose"] == pytest.approx(95.0)

    admin_response = await async_client.get(
        "/api/v1/analytics/cgm",
        params=params,
        headers=await auth_headers(world["admin_a"]),
    )
    assert admin_response.status_code == 200, admin_response.text
    assert admin_response.json()["quality"]["readings"] == 2

    forbidden = await async_client.get(
        "/api/v1/analytics/cgm",
        params=params,
        headers=await auth_headers(world["other_a"]),
    )
    assert forbidden.status_code == 403

    hidden = await async_client.get(
        "/api/v1/analytics/cgm",
        params=params,
        headers=await auth_headers(world["admin_b"]),
    )
    assert hidden.status_code == 404


@pytest.mark.asyncio
async def test_cgm_endpoint_default_resolution_prefers_primary_definitions(
    async_client: AsyncClient, world
):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    primary_definition = await _add_definition(
        tenant_id, slug="glucose", code=PRIMARY_CODE, name="Blood Glucose"
    )
    fallback_definition = await _add_definition(
        tenant_id, slug="glucose-fasting", code=FALLBACK_CODE, name="Fasting Glucose"
    )
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(
        tenant_id, patient_id, when=when, value=111, biomarker_id=primary_definition
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=222,
        code=FALLBACK_CODE,
        text="Fasting Glucose",
        biomarker_id=fallback_definition,
    )

    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"]["biomarkerCodes"] == [PRIMARY_CODE]
    assert body["source"]["biomarkerSlugs"] == ["glucose"]
    assert body["quality"]["readings"] == 1
    assert body["metrics"]["meanGlucose"] == pytest.approx(111.0)


@pytest.mark.asyncio
async def test_cgm_endpoint_default_resolution_prefers_primary_observations(
    async_client: AsyncClient, world
):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(tenant_id, patient_id, when=when, value=100, code=PRIMARY_CODE)
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=200,
        code=FALLBACK_CODE,
        text="Fasting Glucose",
    )

    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"]["biomarkerCodes"] == [PRIMARY_CODE]
    assert body["source"]["biomarkerSlugs"] == []
    assert body["quality"]["readings"] == 1
    assert body["metrics"]["meanGlucose"] == pytest.approx(100.0)


@pytest.mark.asyncio
async def test_cgm_endpoint_default_fallback_to_glucose_fasting(async_client: AsyncClient, world):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    fallback_definition = await _add_definition(
        tenant_id, slug="glucose-fasting", code=FALLBACK_CODE, name="Fasting Glucose"
    )
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=90,
        code=FALLBACK_CODE,
        text="Fasting Glucose",
        biomarker_id=fallback_definition,
    )

    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"]["biomarkerCodes"] == [FALLBACK_CODE]
    assert body["source"]["biomarkerSlugs"] == ["glucose-fasting"]
    assert body["quality"]["readings"] == 1
    assert body["metrics"]["meanGlucose"] == pytest.approx(90.0)

    other_tenant = await create_tenant("CGM fallback obs only")
    other_patient = await _add_patient(other_tenant)
    admin = await create_user(role=Role.ADMIN, tenant_id=other_tenant)
    await _add_observation(other_tenant, other_patient, when=when, value=88, code=FALLBACK_CODE)
    obs_only = await _get(
        async_client,
        await auth_headers(admin),
        patient_id=str(other_patient),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert obs_only.status_code == 200, obs_only.text
    assert obs_only.json()["source"]["biomarkerCodes"] == [FALLBACK_CODE]
    assert obs_only.json()["source"]["biomarkerSlugs"] == []
    assert obs_only.json()["quality"]["readings"] == 1


@pytest.mark.asyncio
async def test_cgm_endpoint_explicit_code_and_slug_selection(async_client: AsyncClient, world):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    glucose_definition = await _add_definition(
        tenant_id, slug="glucose", code=PRIMARY_CODE, name="Blood Glucose"
    )
    other_definition = await _add_definition(
        tenant_id, slug="lactate", code="2524-7", name="Lactate"
    )
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(
        tenant_id, patient_id, when=when, value=120, biomarker_id=glucose_definition
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=12,
        code="2524-7",
        text="Lactate",
        biomarker_id=other_definition,
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=95,
        code=FALLBACK_CODE,
        text="Fasting Glucose",
    )
    headers = await auth_headers(world["admin_a"])
    common = {
        "patient_id": str(patient_id),
        "start_date": "2026-01-01T00:00:00Z",
        "end_date": "2026-01-02T00:00:00Z",
    }

    by_slug = await _get(async_client, headers, biomarker_code="glucose", **common)
    assert by_slug.status_code == 200, by_slug.text
    assert by_slug.json()["quality"]["readings"] == 1
    assert by_slug.json()["metrics"]["meanGlucose"] == pytest.approx(120.0)

    by_code = await _get(async_client, headers, biomarker_code=PRIMARY_CODE, **common)
    assert by_code.status_code == 200, by_code.text
    assert by_code.json()["quality"]["readings"] == 1
    assert by_code.json()["metrics"]["meanGlucose"] == pytest.approx(120.0)

    unmapped_code = await _get(async_client, headers, biomarker_code=FALLBACK_CODE, **common)
    assert unmapped_code.status_code == 200, unmapped_code.text
    assert unmapped_code.json()["source"]["biomarkerCodes"] == [FALLBACK_CODE]
    assert unmapped_code.json()["quality"]["readings"] == 1
    assert unmapped_code.json()["metrics"]["meanGlucose"] == pytest.approx(95.0)

    for selector in ("lactate", "2524-7", "9999-9", "blood-sugar"):
        rejected = await _get(async_client, headers, biomarker_code=selector, **common)
        assert rejected.status_code == 400, (selector, rejected.text)
        detail = rejected.json()["detail"]
        assert detail["code"] == "cgm_biomarker_not_glucose", (selector, detail)
        assert isinstance(detail["message"], str) and detail["message"]


@pytest.mark.asyncio
async def test_cgm_endpoint_explicit_continuous_and_blood_glucose_slugs(
    async_client: AsyncClient, world
):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    continuous = await _add_definition(
        tenant_id, slug="continuous-glucose", code=None, name="Continuous Glucose"
    )
    blood = await _add_definition(tenant_id, slug="blood-glucose", code=None, name="Blood Glucose")
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(tenant_id, patient_id, when=when, value=105, biomarker_id=continuous)
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=78,
        code="2339-0",
        text="Blood Glucose",
        biomarker_id=blood,
    )
    headers = await auth_headers(world["admin_a"])
    common = {
        "patient_id": str(patient_id),
        "start_date": "2026-01-01T00:00:00Z",
        "end_date": "2026-01-02T00:00:00Z",
    }
    for selector, expected in (("continuous-glucose", 105.0), ("blood_glucose", 78.0)):
        response = await _get(async_client, headers, biomarker_code=selector, **common)
        assert response.status_code == 200, (selector, response.text)
        body = response.json()
        assert body["quality"]["readings"] == 1
        assert body["metrics"]["meanGlucose"] == pytest.approx(expected)


@pytest.mark.asyncio
async def test_cgm_endpoint_unconvertible_rows_counted_and_empty_response(
    async_client: AsyncClient, world
):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    headers = await auth_headers(world["admin_a"])
    params = {
        "patient_id": str(patient_id),
        "start_date": "2026-01-01T00:00:00Z",
        "end_date": "2026-01-02T00:00:00Z",
        "days": "14",
    }

    empty = await _get(async_client, headers, **params)
    assert empty.status_code == 200, empty.text
    body = empty.json()
    assert body["metrics"] is None
    assert body["agp"]["available"] is False
    assert body["agp"]["reason"] == "no_data"
    assert len(body["agp"]["bins"]) == 48
    assert all(item["count"] == 0 for item in body["agp"]["bins"])
    assert body["quality"]["readings"] == 0
    assert body["quality"]["skippedReadings"] == 0
    assert body["quality"]["daysWithData"] == 0
    assert body["quality"]["firstReadingAt"] is None
    assert body["quality"]["lastReadingAt"] is None
    assert body["source"]["readings"] == 0
    assert body["source"]["skippedReadings"] == 0
    assert body["source"]["biomarkerCodes"] == []

    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(tenant_id, patient_id, when=when, value=100)
    await _add_observation(tenant_id, patient_id, when=when, value=100, unit="g/L")
    await _add_observation(tenant_id, patient_id, when=when, value_quantity_unset=True)
    mixed = await _get(async_client, headers, **params)
    assert mixed.status_code == 200, mixed.text
    mixed_body = mixed.json()
    assert mixed_body["quality"]["readings"] == 1
    assert mixed_body["quality"]["skippedReadings"] == 2
    assert mixed_body["metrics"]["meanGlucose"] == pytest.approx(100.0)


@pytest.mark.asyncio
async def test_cgm_endpoint_invalid_params_return_typed_400(async_client: AsyncClient, world):
    headers = await auth_headers(world["admin_a"])
    patient_id = str(world["patient_a"])
    cases = [
        (
            {"start_date": "2026-01-02", "end_date": "2026-01-01"},
            "cgm_invalid_window",
        ),
        (
            {"start_date": "2026-01-01", "end_date": "2026-04-15"},
            "cgm_invalid_window",
        ),
        ({"days": "0"}, "cgm_invalid_window"),
        ({"days": "91"}, "cgm_invalid_window"),
        ({"days": "abc"}, "cgm_invalid_window"),
        ({"start_date": "not-a-date"}, "cgm_invalid_window"),
        ({"timezone": "Mars/Olympus"}, "cgm_invalid_timezone"),
        ({"timezone": ""}, "cgm_invalid_timezone"),
        ({"very_low": "70"}, "cgm_invalid_thresholds"),
        ({"low": "200"}, "cgm_invalid_thresholds"),
        ({"very_low": "abc"}, "cgm_invalid_thresholds"),
        ({"very_high": "1001"}, "cgm_invalid_thresholds"),
        ({"high": "nan"}, "cgm_invalid_thresholds"),
    ]
    for extra, expected_code in cases:
        response = await _get(async_client, headers, patient_id=patient_id, **extra)
        assert response.status_code == 400, (extra, response.text)
        detail = response.json()["detail"]
        assert detail["code"] == expected_code, (extra, detail)
        assert isinstance(detail["message"], str) and detail["message"]


@pytest.mark.asyncio
async def test_cgm_endpoint_window_filtering_and_default_days(async_client: AsyncClient, world):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    now = datetime.now(UTC)
    await _add_observation(tenant_id, patient_id, when=now - timedelta(days=1), value=100)
    await _add_observation(tenant_id, patient_id, when=now - timedelta(days=20), value=200)
    headers = await auth_headers(world["admin_a"])
    response = await _get(async_client, headers, patient_id=str(patient_id), days="7")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["window"]["days"] == 7
    assert body["quality"]["readings"] == 1
    assert body["metrics"]["meanGlucose"] == pytest.approx(100.0)
    start = datetime.fromisoformat(body["window"]["start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(body["window"]["end"].replace("Z", "+00:00"))
    assert end - start == timedelta(days=7)

    await _add_observation(
        tenant_id, patient_id, when=datetime(2026, 1, 2, 12, 0, tzinfo=UTC), value=111
    )
    await _add_observation(
        tenant_id, patient_id, when=datetime(2026, 1, 3, 0, 0, tzinfo=UTC), value=222
    )
    date_only = await _get(
        async_client,
        headers,
        patient_id=str(patient_id),
        start_date="2026-01-01",
        end_date="2026-01-02",
    )
    assert date_only.status_code == 200, date_only.text
    date_body = date_only.json()
    assert date_body["quality"]["readings"] == 1
    assert date_body["metrics"]["meanGlucose"] == pytest.approx(111.0)
    assert date_body["window"]["start"] == "2026-01-01T00:00:00Z"
    assert date_body["window"]["end"] == "2026-01-02T23:59:59.999999Z"
    assert date_body["window"]["days"] == 2


@pytest.mark.asyncio
async def test_cgm_endpoint_timezone_binning_and_threshold_overrides(
    async_client: AsyncClient, world
):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 15, 0, 15, tzinfo=UTC),
        value=100,
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 15, 10, 15, tzinfo=UTC),
        value=110,
    )
    headers = await auth_headers(world["admin_a"])
    athens = await _get(
        async_client,
        headers,
        patient_id=str(patient_id),
        start_date="2026-01-15",
        end_date="2026-01-15",
        timezone="Europe/Athens",
    )
    assert athens.status_code == 200, athens.text
    body = athens.json()
    assert body["window"]["timezone"] == "Europe/Athens"
    assert body["quality"]["timezone"] == "Europe/Athens"
    assert body["agp"]["bins"][4]["count"] == 1
    assert body["agp"]["bins"][24]["count"] == 1
    assert body["agp"]["bins"][0]["count"] == 0

    custom_world_patient = world["patient_b"]
    await _add_observation(
        world["tenant_b"],
        custom_world_patient,
        when=datetime(2026, 1, 15, 0, 0, tzinfo=UTC),
        value=60,
    )
    await _add_observation(
        world["tenant_b"],
        custom_world_patient,
        when=datetime(2026, 1, 15, 0, 5, tzinfo=UTC),
        value=80,
    )
    await _add_observation(
        world["tenant_b"],
        custom_world_patient,
        when=datetime(2026, 1, 15, 0, 10, tzinfo=UTC),
        value=160,
    )
    await _add_observation(
        world["tenant_b"],
        custom_world_patient,
        when=datetime(2026, 1, 15, 0, 15, tzinfo=UTC),
        value=240,
    )
    await _add_observation(
        world["tenant_b"],
        custom_world_patient,
        when=datetime(2026, 1, 15, 0, 20, tzinfo=UTC),
        value=300,
    )
    custom = await _get(
        async_client,
        await auth_headers(world["admin_b"]),
        patient_id=str(custom_world_patient),
        start_date="2026-01-15",
        end_date="2026-01-15",
        very_low="60",
        low="80",
        high="160",
        very_high="240",
    )
    assert custom.status_code == 200, custom.text
    custom_body = custom.json()
    assert custom_body["thresholds"] == {
        "veryLow": 60.0,
        "low": 80.0,
        "high": 160.0,
        "veryHigh": 240.0,
        "unit": "mg/dL",
    }
    assert custom_body["metrics"]["timeInRange"]["percent"] == pytest.approx(40.0)
    assert custom_body["metrics"]["timeBelowRange"]["veryLow"]["percent"] == pytest.approx(0.0)
    assert custom_body["metrics"]["timeAboveRange"]["veryHigh"]["percent"] == pytest.approx(20.0)


@pytest.mark.asyncio
async def test_cgm_endpoint_shipped_catalog_mapped_2339_0_fallback_definition(
    async_client: AsyncClient, world
):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    fallback_definition = await _add_definition(
        None,
        slug="glucose-fasting",
        code=FALLBACK_CODE,
        name="Fasting Glucose",
        aliases=["Glucose"],
        is_global=True,
    )
    try:
        await _add_observation(
            tenant_id,
            patient_id,
            when=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            value=6.0,
            unit="mmol/L",
            code=PRIMARY_CODE,
            text="Glucose",
            biomarker_id=fallback_definition,
        )
        response = await _get(
            async_client,
            await auth_headers(world["admin_a"]),
            patient_id=str(patient_id),
            start_date="2026-01-01T00:00:00Z",
            end_date="2026-01-02T00:00:00Z",
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source"]["biomarkerCodes"] == [PRIMARY_CODE]
        assert body["quality"]["readings"] == 1
        assert body["quality"]["skippedReadings"] == 0
        assert body["metrics"]["meanGlucose"] == pytest.approx(6.0 * 18.0156)
        assert body["metrics"]["timeInRange"]["percent"] == pytest.approx(100.0)
    finally:
        await _delete_definition(fallback_definition)


@pytest.mark.asyncio
async def test_cgm_endpoint_null_timestamp_and_nonphysical_values_skipped(
    async_client: AsyncClient, world
):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(tenant_id, patient_id, when=when, value=100)
    await _add_observation(tenant_id, patient_id, when=None, value=120)
    await _add_observation(tenant_id, patient_id, when=when, value=0)
    await _add_observation(tenant_id, patient_id, when=when, value=-5)
    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["quality"]["readings"] == 1
    assert body["quality"]["skippedReadings"] == 3
    assert body["metrics"]["meanGlucose"] == pytest.approx(100.0)
    assert body["quality"]["firstReadingAt"] == "2026-01-01T00:00:00Z"
    assert body["quality"]["lastReadingAt"] == "2026-01-01T00:00:00Z"


@pytest.mark.asyncio
async def test_cgm_endpoint_many_null_timestamp_rows_do_not_trip_reading_cap(
    async_client: AsyncClient, world, monkeypatch
):
    monkeypatch.setattr("app.services.analytics.cgm_query.CGM_MAX_READINGS", 1)
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    for _ in range(25):
        await _add_observation(tenant_id, patient_id, when=None, value=120)
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        value=100,
    )
    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["quality"]["readings"] == 1
    assert body["quality"]["skippedReadings"] == 25
    assert body["source"]["skippedReadings"] == 25
    assert body["metrics"]["meanGlucose"] == pytest.approx(100.0)


@pytest.mark.asyncio
async def test_cgm_endpoint_null_timestamp_only_window_reports_no_data(
    async_client: AsyncClient, world, monkeypatch
):
    monkeypatch.setattr("app.services.analytics.cgm_query.CGM_MAX_READINGS", 1)
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    for _ in range(3):
        await _add_observation(tenant_id, patient_id, when=None, value=120)
    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["quality"]["readings"] == 0
    assert body["quality"]["skippedReadings"] == 3
    assert body["metrics"] is None
    assert body["agp"]["available"] is False
    assert body["agp"]["reason"] == "no_data"


@pytest.mark.asyncio
async def test_cgm_endpoint_value_quantity_unit_code_fallback(async_client: AsyncClient, world):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    await _add_observation(
        tenant_id,
        patient_id,
        when=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        value_quantity_override={"value": 5.5, "code": "mmol/L"},
    )
    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["quality"]["readings"] == 1
    assert body["metrics"]["meanGlucose"] == pytest.approx(5.5 * 18.0156)


@pytest.mark.asyncio
async def test_cgm_endpoint_reading_limit_exceeded_typed_400(
    async_client: AsyncClient, world, monkeypatch
):
    monkeypatch.setattr("app.services.analytics.cgm_query.CGM_MAX_READINGS", 1)
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(tenant_id, patient_id, when=when, value=100)
    await _add_observation(
        tenant_id,
        patient_id,
        when=when + timedelta(minutes=5),
        value=110,
    )
    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "cgm_reading_limit_exceeded"
    assert detail["message"]


@pytest.mark.asyncio
async def test_cgm_endpoint_text_terms_do_not_pull_other_codes(async_client: AsyncClient, world):
    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    definition_id = await _add_definition(
        tenant_id, slug="glucose", code=PRIMARY_CODE, name="Blood Glucose", aliases=["Glucose"]
    )
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=120,
        code=PRIMARY_CODE,
        biomarker_id=definition_id,
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=500,
        code="2443-4",
        text="Glucose",
    )
    await _add_observation(
        tenant_id,
        patient_id,
        when=when,
        value=600,
        code="2443-4",
        text="Blood Glucose",
    )
    headers = await auth_headers(world["admin_a"])
    common = {
        "patient_id": str(patient_id),
        "start_date": "2026-01-01T00:00:00Z",
        "end_date": "2026-01-02T00:00:00Z",
    }
    default_response = await _get(async_client, headers, **common)
    assert default_response.status_code == 200, default_response.text
    assert default_response.json()["quality"]["readings"] == 1
    assert default_response.json()["metrics"]["meanGlucose"] == pytest.approx(120.0)

    explicit = await _get(async_client, headers, biomarker_code="glucose", **common)
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["quality"]["readings"] == 1
    assert explicit.json()["metrics"]["meanGlucose"] == pytest.approx(120.0)


@pytest.mark.asyncio
async def test_cgm_endpoint_response_matches_bridge_schema_and_canonical_fixture(
    async_client: AsyncClient, world
):
    schema = json.loads(BRIDGE_SCHEMA_PATH.read_text(encoding="utf-8"))
    fixture = json.loads(CGM_FIXTURE_PATH.read_text(encoding="utf-8"))
    components = schema["components"]
    component = components["CGMResponse"]
    assert component["examples"][0] == fixture

    _validate_against_schema(fixture, component, components, "$fixture")

    tenant_id, patient_id = world["tenant_a"], world["patient_a"]
    when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _add_observation(tenant_id, patient_id, when=when, value=100)
    await _add_observation(tenant_id, patient_id, when=when + timedelta(minutes=5), value=120)
    response = await _get(
        async_client,
        await auth_headers(world["admin_a"]),
        patient_id=str(patient_id),
        start_date="2026-01-01T00:00:00Z",
        end_date="2026-01-02T00:00:00Z",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == set(component["required"])
    assert list(body) == list(fixture)
    _validate_against_schema(body, component, components, "$response")
    assert body["agp"]["bins"][0].keys() == fixture["agp"]["bins"][0].keys()


@pytest.mark.asyncio
async def test_cgm_endpoint_family_selector_without_data_returns_empty_window(
    async_client: AsyncClient, world
):
    headers = await auth_headers(world["admin_a"])
    patient_id = str(world["patient_a"])
    for selector in ("2339-0", "glucose"):
        response = await _get(
            async_client,
            headers,
            patient_id=patient_id,
            start_date="2026-01-01T00:00:00Z",
            end_date="2026-01-02T00:00:00Z",
            biomarker_code=selector,
        )
        assert response.status_code == 200, (selector, response.text)
        body = response.json()
        assert body["metrics"] is None
        assert body["agp"]["available"] is False
        assert body["agp"]["reason"] == "no_data"
        assert body["quality"]["readings"] == 0
        assert body["quality"]["skippedReadings"] == 0
        assert body["quality"]["daysWithData"] == 0
        assert body["quality"]["firstReadingAt"] is None
        assert body["source"]["readings"] == 0
        assert body["source"]["skippedReadings"] == 0
