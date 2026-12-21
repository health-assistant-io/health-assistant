"""Signed bridge ``GET /analytics/cgm`` route (CGM summary analytics).

Covers the kill-switch (default off → typed 404 ``feature_disabled`` and
absent from ``surface_flags``), the schema-versioned response shared with the
web endpoint, strict tenant + bound-patient scoping (request ``patient_id``
is ignored), ``clinical:read`` + live-reach refusal, revoked/inactive
integration behavior, forwarded/validated query parameters, empty and
insufficient-AGP states, unknown-field tolerance, the golden fixture and the
response size budget.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import pathlib
import sys
import time
import types
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.errors import AuthorizationError, NotFoundError
from app.extensions.builtin.health_assistant_bridge import provider as provider_mod
from app.extensions.builtin.health_assistant_bridge.provider import (
    PATIENT_SCOPED_READ_PERMISSIONS,
    HealthAssistantBridgeProvider,
)
from app.extensions.sdk import BridgeError
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, CodingSystem
from app.models.fhir.patient import Observation, Patient
from app.models.integration_principal import IntegrationPrincipal
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.analytics.cgm import CGM_DISCLAIMER
from tests._principal_helpers import narrow_principal

CORE_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCHEMA_DIR = (
    CORE_ROOT / "backend" / "app" / "extensions" / "builtin" / "health_assistant_bridge" / "schema"
)
SCHEMA_PATH = SCHEMA_DIR / "bridge-api.schema.json"
GOLDEN_CGM = (
    CORE_ROOT
    / "integrations"
    / "health-assistant-bridge"
    / "conformance"
    / "fixtures"
    / "cgm-analytics.json"
)
GENERATED_PYTHON_MODELS = (
    CORE_ROOT
    / "integrations"
    / "health-assistant-bridge"
    / "python-sdk"
    / "health_assistant_bridge"
    / "generated_models.py"
)
SECRET = "cgm-bridge-secret-value-123456"
PRIMARY_CODE = "2339-0"
FALLBACK_CODE = "2345-7"

_last_ts = 0


def _next_ts() -> int:
    global _last_ts
    _last_ts = max(int(time.time()), _last_ts + 1)
    return _last_ts


def _sign(secret: str, method: str, path: str, body: bytes, timestamp: int) -> str:
    parts = [
        method.upper().encode(),
        b"\n",
        path.encode(),
        b"\n",
        f"{timestamp}".encode(),
        b"\n",
        body,
    ]
    return hmac.new(secret.encode(), b"".join(parts), hashlib.sha256).hexdigest()


def _signed_request(secret: str, method: str, path: str, *, query: str = "", body: bytes = b""):
    signed_path = f"{path}?{query}" if query else path
    ts = _next_ts()
    req = MagicMock()
    req.method = method
    req.headers = {
        "X-Api-Signature": _sign(secret, method, signed_path, body, ts),
        "X-Api-Timestamp": str(ts),
    }
    req.url = types.SimpleNamespace(query=query)
    req.query_params = {
        key: values[0] for key, values in parse_qs(query, keep_blank_values=True).items()
    }

    async def _body():
        return body

    req.body = _body
    return req


def _get_request(query: dict | None = None) -> MagicMock:
    req = MagicMock()
    req.query_params = query or {}
    return req


@pytest.fixture(autouse=True)
def _enable_cgm(monkeypatch):
    monkeypatch.setattr(settings, "BRIDGE_CGM_ANALYTICS_ENABLED", True)


async def _make_world(
    *,
    scopes: list[str] | None = None,
    bind_foreign: bool = False,
) -> dict:
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    patient_a = uuid.uuid4()
    patient_b = uuid.uuid4()
    patient_foreign = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Bridge CGM", slug=f"bcgm-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add_all(
            [
                UserModel(
                    id=owner_id,
                    email=f"bcgm-owner-{owner_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="USER",
                ),
                UserModel(
                    id=other_user_id,
                    email=f"bcgm-other-{other_user_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="USER",
                ),
            ]
        )
        await db.flush()
        db.add_all(
            [
                Patient(
                    id=patient_a,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    name={"family": "A", "given": ["Bound"]},
                    gender="UNKNOWN",
                ),
                Patient(
                    id=patient_b,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    name={"family": "B", "given": ["SameUser"]},
                    gender="UNKNOWN",
                ),
                Patient(
                    id=patient_foreign,
                    tenant_id=tenant_id,
                    user_id=other_user_id,
                    name={"family": "Foreign", "given": ["Patient"]},
                    gender="UNKNOWN",
                ),
            ]
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                patient_id=patient_foreign if bind_foreign else patient_a,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={"api_secret": SECRET},
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
        await narrow_principal(db, integration, scopes or ["clinical:read"])
        await db.commit()
    from tests._catalog_testing import grant_official_consent

    await grant_official_consent(
        tenant_id=tenant_id,
        user_id=owner_id,
        extension_id="health-assistant-bridge",
    )
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "other_user_id": other_user_id,
        "patient_a": patient_a,
        "patient_b": patient_b,
        "patient_foreign": patient_foreign,
        "integration_id": integration_id,
    }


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
    deleted_at: datetime | None = None,
) -> None:
    async with AsyncSessionLocal() as db:
        db.add(
            Observation(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                patient_id=patient_id,
                status="final",
                code={"coding": [{"system": "http://loinc.org", "code": code}], "text": text},
                subject={"reference": f"Patient/{patient_id}"},
                value_quantity={"value": value, "unit": unit},
                effective_datetime=when,
                biomarker_id=biomarker_id,
                deleted_at=deleted_at,
            )
        )
        await db.commit()


async def _add_definition(
    tenant_id,
    *,
    slug: str,
    code: str,
    name: str,
) -> uuid.UUID:
    definition_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            BiomarkerDefinition(
                id=definition_id,
                scope=CatalogScope.TENANT,
                tenant_id=tenant_id,
                slug=slug,
                coding_system=CodingSystem.LOINC,
                code=code,
                name=name,
                aliases=[],
                is_telemetry=False,
            )
        )
        await db.commit()
    return definition_id


async def _load_integration(integration_id) -> UserIntegration:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()


async def _provider_cgm(ctx: dict, query: dict | None = None) -> dict:
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        integration=integration,
        path="analytics/cgm",
        method="GET",
        request=_get_request(query),
    )


async def _proxy_cgm(ctx: dict, query: str = "", *, integration_id: str | None = None) -> dict:
    from app.api.v1.endpoints import integrations as ep

    async with AsyncSessionLocal() as db:
        with patch.object(
            ep.integration_registry,
            "get_provider",
            return_value=HealthAssistantBridgeProvider(),
        ):
            request = _signed_request(SECRET, "GET", "analytics/cgm", query=query)
            return await ep.integration_api_proxy(
                domain="health_assistant_bridge",
                integration_id=integration_id or str(ctx["integration_id"]),
                path="analytics/cgm",
                request=request,
                db=db,
            )


async def _purge_principals(ctx: dict) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            IntegrationPrincipal.__table__.delete().where(
                IntegrationPrincipal.tenant_id == ctx["tenant_id"]
            )
        )
        await db.commit()


def _load_generated_models():
    spec = importlib.util.spec_from_file_location(
        "bridge_cgm_generated_models_test", GENERATED_PYTHON_MODELS
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cgm_flag_defaults_off_and_contract_registration():
    assert type(settings).model_fields["BRIDGE_CGM_ANALYTICS_ENABLED"].default is False
    assert provider_mod.BRIDGE_SURFACE_FLAGS["cgm_analytics"] == "BRIDGE_CGM_ANALYTICS_ENABLED"
    assert "cgm_analytics" in provider_mod.BRIDGE_FEATURES
    assert PATIENT_SCOPED_READ_PERMISSIONS["_read_cgm_analytics"].value == "clinical:read"
    assert provider_mod._ROUTE_FEATURE_FLAGS["_read_cgm_analytics"] == (
        "BRIDGE_CGM_ANALYTICS_ENABLED"
    )
    assert ("GET", "analytics/cgm", "_read_cgm_analytics") in provider_mod._ROUTES


def test_cgm_error_map_preserves_known_codes_and_defaults_unknown_to_validation():
    for code in (
        "cgm_invalid_window",
        "cgm_invalid_thresholds",
        "cgm_invalid_timezone",
        "cgm_biomarker_not_glucose",
        "cgm_reading_limit_exceeded",
    ):
        error = provider_mod._cgm_bridge_error(code, "detail")
        assert (error.status_code, error.code, str(error)) == (400, code, "detail")
    unknown = provider_mod._cgm_bridge_error("cgm_unknown", "detail")
    assert (unknown.status_code, unknown.code, str(unknown)) == (400, "validation", "detail")


def test_schema_publishes_cgm_route_query_component_and_error_codes():
    schema = json.loads(SCHEMA_PATH.read_text())
    route = next(
        r for r in schema["routes"] if r["method"] == "GET" and r["path"] == "analytics/cgm"
    )
    assert route["handler"] == "_read_cgm_analytics"
    assert route["component"] == "CGMResponse"
    assert route["auth"] == "hmac"
    assert [param["name"] for param in route["query"]] == sorted(
        [
            "days",
            "start_date",
            "end_date",
            "biomarker_code",
            "timezone",
            "very_low",
            "low",
            "high",
            "very_high",
        ]
    )
    assert "patient_id" not in {param["name"] for param in route["query"]}
    assert schema["components"]["CGMResponse"]["properties"]["schemaVersion"]["type"] == ("integer")
    assert "cgm_analytics" in schema["handshake"]["featureFlags"]["vocabulary"]
    for code in (
        "cgm_invalid_window",
        "cgm_invalid_thresholds",
        "cgm_invalid_timezone",
        "cgm_reading_limit_exceeded",
        "cgm_biomarker_not_glucose",
    ):
        assert code in schema["errors"]["codes"]


@pytest.mark.asyncio
async def test_cgm_flag_off_is_typed_404_before_guard_and_absent_from_surface_flags(monkeypatch):
    ctx = await _make_world(scopes=["patient:read"])
    try:
        monkeypatch.setattr(settings, "BRIDGE_CGM_ANALYTICS_ENABLED", False)

        with pytest.raises(BridgeError) as direct:
            await _provider_cgm(ctx, {"days": "7"})
        assert (direct.value.status_code, direct.value.code) == (404, "feature_disabled")

        with pytest.raises(HTTPException) as proxied:
            await _proxy_cgm(ctx, "days=7")
        assert proxied.value.status_code == 404
        assert proxied.value.detail["code"] == "feature_disabled"

        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()
        status = await provider._api_status(integration, MagicMock())
        assert "cgm_analytics" not in status["surface_flags"]
        assert "cgm_analytics" in status["bridge_features"]

        monkeypatch.setattr(settings, "BRIDGE_CGM_ANALYTICS_ENABLED", True)
        status = await provider._api_status(integration, MagicMock())
        assert "cgm_analytics" in status["surface_flags"]
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_proxy_cgm_matches_web_contract_and_ignores_request_patient_id():
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        await _add_observation(ctx["tenant_id"], ctx["patient_a"], when=when, value=100)
        await _add_observation(ctx["tenant_id"], ctx["patient_b"], when=when, value=300)
        await _add_observation(ctx["tenant_id"], ctx["patient_foreign"], when=when, value=500)

        query = (
            "start_date=2026-01-01T00:00:00Z&end_date=2026-01-02T00:00:00Z"
            f"&patient_id={ctx['patient_b']}"
        )
        body = await _proxy_cgm(ctx, query)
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
        assert body["patientId"] == str(ctx["patient_a"])
        assert body["unit"] == "mg/dL"
        assert body["disclaimer"] == CGM_DISCLAIMER
        assert body["window"] == {
            "start": "2026-01-01T00:00:00Z",
            "end": "2026-01-02T00:00:00Z",
            "days": 1,
            "timezone": "UTC",
        }
        assert body["source"]["biomarkerCodes"] == [PRIMARY_CODE]
        assert body["source"]["readings"] == 1
        assert body["source"]["skippedReadings"] == 0
        assert body["thresholds"] == {
            "veryLow": 54.0,
            "low": 70.0,
            "high": 180.0,
            "veryHigh": 250.0,
            "unit": "mg/dL",
        }
        assert body["metrics"]["meanGlucose"] == pytest.approx(100.0)
        assert body["metrics"]["timeInRange"]["percent"] == pytest.approx(100.0)
        assert body["metrics"]["gmi"]["reliable"] is False
        assert body["agp"]["available"] is False
        assert body["agp"]["reason"] == "insufficient_days"
        assert len(body["agp"]["bins"]) == 48
        assert body["agp"]["bins"][0]["count"] == 1
        assert body["agp"]["bins"][0]["p50"] == pytest.approx(100.0)
        assert body["agp"]["bins"][1]["count"] == 0
        assert body["agp"]["bins"][1]["p50"] is None
        assert body["quality"]["readings"] == 1
        assert body["quality"]["firstReadingAt"] == "2026-01-01T00:00:00Z"
        assert body["quality"]["lastReadingAt"] == "2026-01-01T00:00:00Z"

        serialized = json.dumps(body)
        for forbidden in (
            "api_secret",
            SECRET,
            str(ctx["patient_b"]),
            str(ctx["patient_foreign"]),
            "500.0",
        ):
            assert forbidden not in serialized
        assert len(serialized) <= 64 * 1024
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_cgm_requires_clinical_read_and_live_patient_reach():
    no_scope = await _make_world(scopes=["patient:read"])
    try:
        with pytest.raises(AuthorizationError) as excinfo:
            await _provider_cgm(no_scope)
        assert excinfo.value.status_code == 403
    finally:
        await _purge_principals(no_scope)

    foreign = await _make_world(scopes=["clinical:read"], bind_foreign=True)
    try:
        with pytest.raises(NotFoundError) as excinfo:
            await _provider_cgm(foreign)
        assert excinfo.value.status_code == 404
    finally:
        await _purge_principals(foreign)


@pytest.mark.asyncio
async def test_cgm_inactive_and_deleted_integrations_stay_revoked():
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(
                    select(UserIntegration).where(UserIntegration.id == ctx["integration_id"])
                )
            ).scalar_one()
            row.status = "PAUSED"
            await db.commit()

        with pytest.raises(HTTPException) as inactive:
            await _proxy_cgm(ctx)
        assert inactive.value.status_code == 403
        assert inactive.value.detail["code"] == "integration_revoked"

        with pytest.raises(HTTPException) as missing:
            await _proxy_cgm(ctx, integration_id=str(uuid.uuid4()))
        assert missing.value.status_code == 404
        assert missing.value.detail["code"] == "integration_revoked"
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_cgm_window_days_and_explicit_bounds():
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        now = datetime.now(UTC)
        await _add_observation(
            ctx["tenant_id"], ctx["patient_a"], when=now - timedelta(days=1), value=100
        )
        await _add_observation(
            ctx["tenant_id"], ctx["patient_a"], when=now - timedelta(days=20), value=200
        )

        body = await _provider_cgm(ctx, {"days": "7"})
        assert body["window"]["days"] == 7
        assert body["quality"]["readings"] == 1
        assert body["metrics"]["meanGlucose"] == pytest.approx(100.0)
        start = datetime.fromisoformat(body["window"]["start"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(body["window"]["end"].replace("Z", "+00:00"))
        assert end - start == timedelta(days=7)

        default = await _provider_cgm(ctx)
        assert default["window"]["days"] == 14
        assert default["quality"]["readings"] == 1
        default_start = datetime.fromisoformat(default["window"]["start"].replace("Z", "+00:00"))
        default_end = datetime.fromisoformat(default["window"]["end"].replace("Z", "+00:00"))
        assert default_end - default_start == timedelta(days=14)

        await _add_observation(
            ctx["tenant_id"],
            ctx["patient_a"],
            when=datetime(2026, 1, 1, 23, 0, tzinfo=UTC),
            value=111,
        )
        await _add_observation(
            ctx["tenant_id"],
            ctx["patient_a"],
            when=datetime(2026, 1, 2, 0, 30, tzinfo=UTC),
            value=222,
        )
        bounded = await _provider_cgm(
            ctx,
            {"start_date": "2026-01-01", "end_date": "2026-01-01"},
        )
        assert bounded["window"]["start"] == "2026-01-01T00:00:00Z"
        assert bounded["window"]["end"] == "2026-01-01T23:59:59.999999Z"
        assert bounded["window"]["days"] == 1
        assert bounded["quality"]["readings"] == 1
        assert bounded["metrics"]["meanGlucose"] == pytest.approx(111.0)
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_cgm_timezone_thresholds_and_biomarker_code_forwarding():
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        tenant_id, patient_id = ctx["tenant_id"], ctx["patient_a"]
        when = datetime(2026, 1, 15, 0, 0, tzinfo=UTC)
        for index, value in enumerate((60, 80, 160, 240, 300)):
            await _add_observation(
                tenant_id,
                patient_id,
                when=when + timedelta(minutes=5 * index),
                value=value,
            )
        custom = await _provider_cgm(
            ctx,
            {
                "start_date": "2026-01-15",
                "end_date": "2026-01-15",
                "timezone": "Europe/Athens",
                "very_low": "60",
                "low": "80",
                "high": "160",
                "very_high": "240",
            },
        )
        assert custom["window"]["timezone"] == "Europe/Athens"
        assert custom["quality"]["timezone"] == "Europe/Athens"
        assert custom["thresholds"] == {
            "veryLow": 60.0,
            "low": 80.0,
            "high": 160.0,
            "veryHigh": 240.0,
            "unit": "mg/dL",
        }
        assert custom["agp"]["bins"][4]["count"] == 5
        assert custom["agp"]["bins"][0]["count"] == 0
        assert custom["metrics"]["timeInRange"]["percent"] == pytest.approx(40.0)
        assert custom["metrics"]["timeBelowRange"]["veryLow"]["percent"] == pytest.approx(0.0)
        assert custom["metrics"]["timeBelowRange"]["low"]["percent"] == pytest.approx(20.0)
        assert custom["metrics"]["timeAboveRange"]["high"]["percent"] == pytest.approx(40.0)
        assert custom["metrics"]["timeAboveRange"]["veryHigh"]["percent"] == pytest.approx(20.0)

        primary = await _add_definition(
            tenant_id, slug="glucose", code=PRIMARY_CODE, name="Glucose"
        )
        fallback = await _add_definition(
            tenant_id, slug="glucose-fasting", code=FALLBACK_CODE, name="Fasting Glucose"
        )
        selection_when = datetime(2026, 2, 1, 0, 0, tzinfo=UTC)
        await _add_observation(
            tenant_id, patient_id, when=selection_when, value=101, biomarker_id=primary
        )
        await _add_observation(
            tenant_id,
            patient_id,
            when=selection_when,
            value=202,
            code=FALLBACK_CODE,
            text="Fasting Glucose",
            biomarker_id=fallback,
        )
        window = {"start_date": "2026-02-01", "end_date": "2026-02-01"}
        by_slug = await _provider_cgm(ctx, {**window, "biomarker_code": "glucose-fasting"})
        assert by_slug["source"]["biomarkerCodes"] == [FALLBACK_CODE]
        assert by_slug["quality"]["readings"] == 1
        assert by_slug["metrics"]["meanGlucose"] == pytest.approx(202.0)
        by_code = await _provider_cgm(ctx, {**window, "biomarker_code": FALLBACK_CODE})
        assert by_code["metrics"]["meanGlucose"] == pytest.approx(202.0)
        default = await _provider_cgm(ctx, window)
        assert default["source"]["biomarkerCodes"] == [PRIMARY_CODE]
        assert default["metrics"]["meanGlucose"] == pytest.approx(101.0)
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_cgm_invalid_params_return_same_typed_400_as_web():
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        cases = [
            ({"start_date": "2026-01-02", "end_date": "2026-01-01"}, "cgm_invalid_window"),
            ({"start_date": "2026-01-01", "end_date": "2026-04-15"}, "cgm_invalid_window"),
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
        for query, expected_code in cases:
            with pytest.raises(BridgeError) as excinfo:
                await _provider_cgm(ctx, query)
            assert excinfo.value.status_code == 400, (query, excinfo.value)
            assert excinfo.value.code == expected_code, (query, excinfo.value.code)
            assert isinstance(str(excinfo.value), str) and str(excinfo.value)

        with pytest.raises(BridgeError) as direct:
            await _provider_cgm(ctx, {"days": "0"})
        with pytest.raises(HTTPException) as proxied:
            await _proxy_cgm(ctx, "days=0")
        assert proxied.value.status_code == 400
        assert proxied.value.detail == {"code": direct.value.code, "message": str(direct.value)}

        when = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        await _add_observation(ctx["tenant_id"], ctx["patient_a"], when=when, value=100)
        await _add_observation(
            ctx["tenant_id"],
            ctx["patient_a"],
            when=when + timedelta(minutes=5),
            value=110,
        )
        with (
            patch("app.services.analytics.cgm_query.CGM_MAX_READINGS", 1),
            pytest.raises(BridgeError) as limited,
        ):
            await _provider_cgm(
                ctx,
                {
                    "start_date": "2026-01-01T00:00:00Z",
                    "end_date": "2026-01-02T00:00:00Z",
                },
            )
        assert (limited.value.status_code, limited.value.code) == (
            400,
            "cgm_reading_limit_exceeded",
        )

        await _add_definition(ctx["tenant_id"], slug="lactate", code="2524-7", name="Lactate")
        for selector in ("lactate", "2524-7", "9999-9"):
            with pytest.raises(BridgeError) as rejected:
                await _provider_cgm(ctx, {"biomarker_code": selector})
            assert (rejected.value.status_code, rejected.value.code) == (
                400,
                "cgm_biomarker_not_glucose",
            ), (selector, rejected.value)
        with pytest.raises(HTTPException) as proxied_rejected:
            await _proxy_cgm(ctx, "biomarker_code=lactate")
        assert proxied_rejected.value.status_code == 400
        assert proxied_rejected.value.detail["code"] == "cgm_biomarker_not_glucose"
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_cgm_family_selector_without_data_returns_empty_window():
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        for selector in ("2339-0", "glucose"):
            body = await _provider_cgm(
                ctx,
                {
                    "biomarker_code": selector,
                    "start_date": "2026-01-01",
                    "end_date": "2026-01-02",
                },
            )
            assert body["metrics"] is None
            assert body["agp"]["available"] is False
            assert body["agp"]["reason"] == "no_data"
            assert body["quality"]["readings"] == 0
            assert body["quality"]["skippedReadings"] == 0
            assert body["quality"]["daysWithData"] == 0
            assert body["quality"]["firstReadingAt"] is None
            assert body["source"]["readings"] == 0
            assert body["source"]["skippedReadings"] == 0
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_cgm_empty_and_insufficient_agp_payloads():
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        empty = await _provider_cgm(
            ctx,
            {"start_date": "2026-01-01", "end_date": "2026-01-02"},
        )
        assert empty["schemaVersion"] == 1
        assert empty["metrics"] is None
        assert empty["agp"]["available"] is False
        assert empty["agp"]["reason"] == "no_data"
        assert len(empty["agp"]["bins"]) == 48
        assert all(bin_["count"] == 0 for bin_ in empty["agp"]["bins"])
        assert all(bin_["p50"] is None for bin_ in empty["agp"]["bins"])
        assert empty["quality"]["readings"] == 0
        assert empty["quality"]["daysWithData"] == 0
        assert empty["source"]["readings"] == 0
        assert empty["source"]["biomarkerCodes"] == []

        await _add_observation(
            ctx["tenant_id"],
            ctx["patient_a"],
            when=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            value=100,
        )
        insufficient_days = await _provider_cgm(
            ctx,
            {"start_date": "2026-01-01", "end_date": "2026-01-02"},
        )
        assert insufficient_days["metrics"]["meanGlucose"] == pytest.approx(100.0)
        assert insufficient_days["agp"]["available"] is False
        assert insufficient_days["agp"]["reason"] == "insufficient_days"
        assert insufficient_days["agp"]["daysWithData"] == 1
        assert len(insufficient_days["agp"]["bins"]) == 48

        for day in range(1, 6):
            await _add_observation(
                ctx["tenant_id"],
                ctx["patient_a"],
                when=datetime(2026, 3, day, 0, 0, tzinfo=UTC),
                value=110,
            )
        insufficient_coverage = await _provider_cgm(
            ctx,
            {"start_date": "2026-03-01", "end_date": "2026-03-05"},
        )
        assert insufficient_coverage["agp"]["daysWithData"] == 5
        assert insufficient_coverage["agp"]["coveragePercent"] < 70.0
        assert insufficient_coverage["agp"]["available"] is False
        assert insufficient_coverage["agp"]["reason"] == "insufficient_coverage"
    finally:
        await _purge_principals(ctx)


def test_golden_fixture_matches_schema_and_generated_models_ignore_unknown_fields():
    schema = json.loads(SCHEMA_PATH.read_text())
    example = schema["components"]["CGMResponse"]["examples"][0]
    golden = json.loads(GOLDEN_CGM.read_text())
    assert golden == example
    assert golden["schemaVersion"] == 1
    assert golden["metrics"]["meanGlucose"] == pytest.approx(138.4)
    assert golden["thresholds"]["low"] == 70.0
    assert len(golden["agp"]["bins"]) == 48
    null_bins = [bin_ for bin_ in golden["agp"]["bins"] if bin_["count"] == 0]
    assert null_bins
    for bin_ in null_bins:
        assert all(bin_[field] is None for field in ("p10", "p25", "p50", "p75", "p90", "mean"))
    assert len(json.dumps(golden)) <= 64 * 1024

    models = _load_generated_models()
    extended = {
        **example,
        "futureTopLevel": {"ignored": True},
        "window": {**example["window"], "futureWindowField": 1},
        "source": {**example["source"], "futureSourceField": ["ignored"]},
        "thresholds": {**example["thresholds"], "futureThresholdField": 2},
        "metrics": {
            **example["metrics"],
            "futureMetricField": 3,
            "timeInRange": {**example["metrics"]["timeInRange"], "futureRangeField": 4},
        },
        "agp": {
            **example["agp"],
            "futureAgpField": True,
            "bins": [
                {**example["agp"]["bins"][0], "futureBinField": "ignored"},
                *example["agp"]["bins"][1:],
            ],
        },
        "quality": {**example["quality"], "futureQualityField": None},
    }
    model = models.CGMResponse.model_validate(extended)
    assert model.schemaVersion == 1
    assert model.patientId == example["patientId"]
    assert model.window.timezone == "UTC"
    assert model.thresholds.low == 70.0
    assert model.metrics.meanGlucose == pytest.approx(138.4)
    assert model.agp.available is True
    assert len(model.agp.bins) == 48
    assert model.agp.bins[0].count == 84
    assert model.quality.timezone == "UTC"
    assert not hasattr(model, "futureTopLevel")
    assert not hasattr(model.metrics, "futureMetricField")
    assert not hasattr(model.agp.bins[0], "futureBinField")
