"""The bridge sub-API schema + fixture wall (plan 32 D11 — schema-first SDKs).

The committed schema artifact (extracted from the provider's live route
table + payload models by ``scripts/export_bridge_schema.py``) is pinned
four ways: the publish route serves exactly the committed bytes; the
schema's route table matches ``_ROUTES``; the cross-SDK fixtures validate
against the schema's components; and the generated python-sdk model layer
(plus the legacy hand-written models) round-trip the fixture payloads —
the search-providers wall: implementations may differ, outputs may not.
"""

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient

SCHEMA_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "app"
    / "extensions"
    / "builtin"
    / "health_assistant_bridge"
    / "schema"
    / "bridge-api.schema.json"
)
FIXTURES_PATH = SCHEMA_PATH.with_name("fixtures.json")
GENERATED_MODELS_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "integrations"
    / "health-assistant-bridge"
    / "python-sdk"
    / "health_assistant_bridge"
    / "generated_models.py"
)
LEGACY_MODELS_PATH = GENERATED_MODELS_PATH.with_name("models.py")
PYTHON_GENERATOR_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "integrations"
    / "health-assistant-bridge"
    / "scripts"
    / "generate_python_models.py"
)
TS_GENERATOR_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "integrations"
    / "health-assistant-bridge"
    / "scripts"
    / "generate_ts_models.mjs"
)
CONFORMANCE_MATRIX_PATH = SCHEMA_PATH.with_name("conformance-matrix.json")
SECRET = "test-secret-value-1234567890"


def _load_module(path: pathlib.Path, name: str, pkg=None):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    if pkg is not None:
        pkg.__dict__[name.rsplit(".", 1)[1]] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def schema():
    return json.loads(SCHEMA_PATH.read_text())


@pytest.fixture(scope="module")
def fixtures():
    return json.loads(FIXTURES_PATH.read_text())


@pytest.fixture(scope="module")
def generated_models():
    return _load_module(GENERATED_MODELS_PATH, "bridge_generated_models_testhaul")


@pytest.fixture(scope="module")
def legacy_models():
    return _load_module(LEGACY_MODELS_PATH, "bridge_legacy_models_testhaul")


# ---------------------------------------------------------------------------
# A tiny draft-2020-12 subset validator (types/required/enum/items/refs)
# ---------------------------------------------------------------------------


def _resolve(ref, schema):
    assert ref.startswith("#/components/"), f"unsupported ref {ref}"
    return schema["components"][ref.rsplit("/", 1)[1]]


def _validate(value, prop, schema, path):
    if "$ref" in prop:
        _validate(value, _resolve(prop["$ref"], schema), schema, path)
        return
    if "anyOf" in prop:
        problems = []
        for branch in prop["anyOf"]:
            try:
                _validate(value, branch, schema, path)
                return
            except AssertionError as e:
                problems.append(str(e))
        raise AssertionError(f"{path}: matches no anyOf branch ({problems})")
    if value is None:
        types_ = prop.get("type")
        nullable = types_ == "null" or (isinstance(types_, list) and "null" in types_)
        assert nullable, f"{path}: unexpected null"
        return
    t = prop.get("type")
    t = t[0] if isinstance(t, list) else t
    if "enum" in prop:
        assert value in prop["enum"], f"{path}: {value!r} not in {prop['enum']}"
    if t == "string":
        assert isinstance(value, str), f"{path}: expected string, got {type(value).__name__}"
    elif t == "integer":
        assert isinstance(value, int) and not isinstance(value, bool), f"{path}: expected integer"
    elif t == "number":
        assert isinstance(value, (int, float)) and not isinstance(value, bool), (
            f"{path}: expected number"
        )
    elif t == "boolean":
        assert isinstance(value, bool), f"{path}: expected boolean"
    elif t == "array":
        assert isinstance(value, list), f"{path}: expected array"
        for i, item in enumerate(value):
            _validate(item, prop.get("items", {}), schema, f"{path}[{i}]")
    elif t == "object":
        assert isinstance(value, dict), f"{path}: expected object"
        for req in prop.get("required", []):
            assert req in value, f"{path}: missing required '{req}'"
        for key, sub in prop.get("properties", {}).items():
            if key in value:
                _validate(value[key], sub, schema, f"{path}.{key}")
        additional = prop.get("additionalProperties")
        if isinstance(additional, dict):
            for key, item in value.items():
                if key not in prop.get("properties", {}):
                    _validate(item, additional, schema, f"{path}.{key}")


# ---------------------------------------------------------------------------
# The publish route
# ---------------------------------------------------------------------------


class MockUser:
    def __init__(self):
        self.id = uuid.uuid4()
        self.user_id = self.id
        self.role = "USER"
        self.tenant_id = uuid.uuid4()


@pytest.mark.asyncio
async def test_schema_route_serves_committed_schema(async_client: AsyncClient):
    from app.core.security import get_current_user
    from app.main import app

    manifest = json.loads((SCHEMA_PATH.parent.parent / "manifest.json").read_text())
    app.dependency_overrides[get_current_user] = lambda: MockUser()
    try:
        with patch("app.api.v1.endpoints.integrations.integration_registry") as mock_registry:
            mock_registry.get_all_manifests.return_value = [manifest]
            mock_registry.base_dir.side_effect = lambda domain: str(SCHEMA_PATH.parent.parent)
            response = await async_client.get("/api/v1/integrations/health_assistant_bridge/schema")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json() == json.loads(SCHEMA_PATH.read_text())
    assert response.json()["schemaVersion"] == 1
    assert response.headers["content-type"].startswith("application/json")


def test_schema_document_is_cached_until_the_artifact_changes(tmp_path, monkeypatch):
    """F36: the parsed schema is reused across reads; a changed artifact
    (size or mtime) invalidates the cache without a restart."""
    import app.api.v1.endpoints.integrations as ep

    path = tmp_path / "bridge-api.schema.json"
    path.write_text('{"schemaVersion": 1}')
    key = str(path)
    ep._PUBLISHED_SCHEMA_CACHE.pop(key, None)

    calls = {"n": 0}
    real_load = json.load

    def _counting(file_obj):
        calls["n"] += 1
        return real_load(file_obj)

    monkeypatch.setattr(json, "load", _counting)
    try:
        assert ep._load_published_schema(key) == {"schemaVersion": 1}
        assert ep._load_published_schema(key) == {"schemaVersion": 1}
        assert calls["n"] == 1

        path.write_text('{"schemaVersion": 2, "extra": true}')
        assert ep._load_published_schema(key) == {"schemaVersion": 2, "extra": True}
        assert calls["n"] == 2
    finally:
        ep._PUBLISHED_SCHEMA_CACHE.pop(key, None)


@pytest.mark.asyncio
async def test_schema_route_is_rate_limited(monkeypatch):
    """F36: the heaviest authenticated GET shares a fixed per-IP bucket."""
    import inspect
    import types

    from fastapi import HTTPException

    from app.api.v1.endpoints import integrations as ep
    from app.core import rate_limit as rl_mod
    from tests.settings_factory import settings_stub
    from tests.test_audit_a2_rate_limit import FakeRedis

    fake = FakeRedis()
    monkeypatch.setattr(rl_mod, "redis_client", fake)
    monkeypatch.setattr(
        rl_mod,
        "get_settings",
        lambda: settings_stub(HA_RATELIMIT_ENABLED=True, HA_TRUSTED_PROXY_COUNT=0),
    )
    dep = inspect.signature(ep.get_integration_api_schema).parameters["_rl"].default.dependency
    request = types.SimpleNamespace(client=types.SimpleNamespace(host="1.2.3.4"), headers={})
    for _ in range(120):
        await dep(request)
    with pytest.raises(HTTPException) as exc:
        await dep(request)
    assert exc.value.status_code == 429
    assert any(key.startswith("rl:integration_schema:") for key in fake.store)


@pytest.mark.asyncio
async def test_schema_route_requires_auth(async_client: AsyncClient):
    response = await async_client.get("/api/v1/integrations/health_assistant_bridge/schema")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_schema_route_unknown_domain_404(async_client: AsyncClient):
    from app.core.security import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: MockUser()
    try:
        response = await async_client.get("/api/v1/integrations/nope/schema")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_schema_route_404_without_schema(async_client: AsyncClient):
    from app.core.security import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: MockUser()
    try:
        with patch("app.api.v1.endpoints.integrations.integration_registry") as mock_registry:
            mock_registry.get_all_manifests.return_value = [
                {"id": "dev-dummy", "capabilities": ["inbound-webhook"]}
            ]
            mock_registry.base_dir.return_value = "/nonexistent"
            response = await async_client.get("/api/v1/integrations/dev_dummy/schema")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Schema vs the live provider surface (belt+braces beside the CI --check gate)
# ---------------------------------------------------------------------------


def test_schema_route_table_matches_provider(schema):
    from app.extensions.builtin.health_assistant_bridge.provider import _ROUTES

    def _template(pattern):
        import re as _re

        if isinstance(pattern, str):
            return pattern
        return (
            _re.sub(r"\(\?P<(\w+)>[^)]*\)", r"{\1}", pattern.pattern)
            .removeprefix("^")
            .removesuffix("$")
        )

    live = {(m, _template(p)) for m, p, _h in _ROUTES}
    committed = {(r["method"], r["path"]) for r in schema["routes"]}
    assert live == committed
    assert len(schema["routes"]) == len(_ROUTES)


def test_schema_feature_flags_match_provider_constant(schema):
    from app.extensions.builtin.health_assistant_bridge.provider import BRIDGE_FEATURES

    assert schema["handshake"]["featureFlags"]["vocabulary"] == list(BRIDGE_FEATURES)


def test_schema_error_codes_match_live_vocabulary(schema):
    from app.extensions.builtin.health_assistant_bridge.provider import (
        HealthAssistantBridgeProvider,
    )
    from scripts.export_bridge_schema import _bridge_error_vocabulary

    live = _bridge_error_vocabulary(HealthAssistantBridgeProvider)
    assert schema["errors"]["codes"] == live
    assert "validation" in live and "not_found" in live


def test_schema_sse_vocabulary_matches_flow_events(schema):
    from app.ai.flow_events_payload import FlowEvent

    assert schema["sse"]["eventNames"] == [e.value for e in FlowEvent]
    assert "flow_interrupted" not in schema["sse"]["eventNames"]


# ---------------------------------------------------------------------------
# The fixture wall
# ---------------------------------------------------------------------------


def test_fixtures_validate_against_components(schema, fixtures):
    components = schema["components"]
    for route, entry in fixtures["routes"].items():
        method, path = route.split(" ", 1)
        routed = next(r for r in schema["routes"] if r["method"] == method and r["path"] == path)
        assert entry["auth"] == routed["auth"], route
        if "requestExample" in entry:
            ref = routed.get("request", {}).get("$ref")
            if ref:
                _validate(
                    entry["requestExample"],
                    _resolve(ref, schema),
                    schema,
                    f"{route}.request",
                )
    for entry in fixtures["componentExamples"]:
        comp = components[entry["responseComponent"]]
        assert comp.get("examples"), f"{entry['responseComponent']} carries no example"
        _validate(comp["examples"][0], comp, schema, entry["responseComponent"])


def test_fixture_stream_frames_validate(schema, fixtures):
    components = schema["components"]
    names = set(schema["sse"]["eventNames"])
    for frame in fixtures["stream"]["frames"]:
        if frame["event"] == "keep-alive":
            assert frame["line"].startswith(":")
            continue
        assert frame["event"] in names, frame["event"]
        assert frame["line"] == "data: " + json.dumps(
            frame["payload"], separators=(",", ":"), default=str
        )
        component = next(
            c
            for n, c in components.items()
            if n.endswith("Frame")
            and c.get("examples")
            and c["examples"][0].get("event") == frame["event"]
        )
        _validate(frame["payload"], component, schema, f"stream.{frame['event']}")


def test_fixture_errors_cover_the_closed_vocabulary(schema, fixtures):
    codes = schema["errors"]["codes"]
    fixture_codes = {e["body"]["detail"]["code"] for e in fixtures["errors"] if e["typed"]}
    assert set(codes) <= fixture_codes
    for entry in fixtures["errors"]:
        if entry["typed"]:
            assert entry["status"] in codes[entry["body"]["detail"]["code"]]
            assert set(entry["body"]["detail"]) == {"code", "message"}
    untyped = [e for e in fixtures["errors"] if not e["typed"]]
    assert any(e["status"] == 401 for e in untyped)
    assert any(isinstance(e["body"]["detail"], str) for e in untyped)


# ---------------------------------------------------------------------------
# Generated + legacy python-sdk models against the same fixtures
# ---------------------------------------------------------------------------


def test_generated_models_roundtrip_fixture_payloads(schema, fixtures, generated_models):
    components = schema["components"]
    sdk_names = {n for n, c in components.items() if c.get("x-sdk")}
    assert sdk_names <= set(vars(generated_models)), "generated layer misses x-sdk models"
    route_examples = fixtures["routes"]
    covered = 0
    for entry in fixtures["componentExamples"]:
        if entry["responseComponent"] not in sdk_names:
            continue
        covered += 1
        model = getattr(generated_models, entry["responseComponent"])
        comp = components[entry["responseComponent"]]
        example = comp["examples"][0]
        model.model_validate(example)
        route = route_examples.get(entry["route"])
        if route and "requestComponent" in entry and entry["requestComponent"] in sdk_names:
            request_model = getattr(generated_models, entry["requestComponent"])
            request_model.model_validate(route["requestExample"])
    assert covered >= 7, "generated-layer fixture coverage regressed"


def test_generated_stream_event_types_match_fixtures(schema, fixtures, generated_models):
    import typing

    events = set(typing.get_args(generated_models.STREAM_EVENT_NAMES))
    codes = set(typing.get_args(generated_models.BridgeErrorCode))
    fixture_events = {f["event"] for f in fixtures["stream"]["frames"]} - {"keep-alive"}
    assert fixture_events <= events
    assert set(schema["errors"]["codes"]) <= codes
    flags = schema["handshake"]["featureFlags"]["vocabulary"]
    assert flags == generated_models.BRIDGE_FEATURE_FLAGS


def _example_projected(dump, example):
    """Project a parsed dump onto the example's key structure — the wall
    compares what the wire carries, not client-side default filling for
    fields the payload omits."""
    if isinstance(example, dict):
        return {k: _example_projected(dump[k], v) for k, v in example.items() if k in dump}
    if isinstance(example, list):
        return [_example_projected(d, e) for d, e in zip(dump, example, strict=True)]
    return dump


def test_legacy_sdk_models_agree_with_generated(schema, fixtures, legacy_models, generated_models):
    """The hand-written layer is pinned to the schema-derived layer on every
    payload it models — neither may drift from the fixtures."""
    overlapping = {
        "BridgeStatus": legacy_models.BridgeStatus,
        "MetricMappingRequest": legacy_models.MetricMappingRequest,
        "MapRequest": legacy_models.MapRequestPayload,
        "MapResponse": legacy_models.MapResponsePayload,
        "MappedMetric": legacy_models.MappedMetric,
        "ClientRecord": legacy_models.ClientRecord,
        "ClientExaminationRecord": legacy_models.ClientExaminationRecord,
        "SyncRequest": legacy_models.SyncPayload,
        "SyncResponse": legacy_models.SyncResponse,
    }
    components = schema["components"]
    for name, legacy in overlapping.items():
        generated = getattr(generated_models, name)
        example = components[name]["examples"][0]
        legacy_out = _example_projected(legacy.model_validate(example).model_dump(), example)
        generated_out = _example_projected(generated.model_validate(example).model_dump(), example)
        assert legacy_out == generated_out, f"{name} diverged from the generated layer"


# ---------------------------------------------------------------------------
# B1.1 — every component typed, envelope, signed /schema
# ---------------------------------------------------------------------------


def test_every_component_is_typed_and_exampled(schema):
    """B1.1: every component is x-sdk (or explicitly opaque) with an example."""
    for name, component in schema["components"].items():
        assert component.get("x-sdk") or component.get("x-sdk-opaque"), name
        if component.get("x-sdk-opaque"):
            continue
        assert component.get("examples"), f"{name} carries no example"
        _validate(component["examples"][0], component, schema, name)


def test_read_envelope_is_a_concrete_component(schema):
    envelope = schema["components"]["ReadEnvelope"]
    assert envelope.get("x-sdk")
    items = envelope["properties"]["data"]["items"]
    assert items.get("type") == "object"
    assert items.get("additionalProperties") is True, "ReadEnvelope.data.items must not be {}"


def test_envelope_component_is_for_list_routes_only(schema):
    envelope_routes = [r for r in schema["routes"] if r.get("envelopeComponent")]
    assert len(envelope_routes) == 14
    for route in envelope_routes:
        assert route["envelopeComponent"] == "ReadEnvelope"
        assert route.get("responseItem"), route["path"]
    for route in schema["routes"]:
        if route not in envelope_routes:
            assert not route.get("responseItem"), route["path"]


def test_no_route_is_left_without_a_response_shape(schema):
    for route in schema["routes"]:
        assert "component" not in route or route["component"] is not None
        if route.get("binary") or route.get("stream"):
            continue
        assert (
            route.get("component")
            or route.get("responseItem")
            or route.get("oneOf")
            or route.get("array")
        ), f"{route['method']} {route['path']}"


def test_versions_block_is_served_and_schema_version_is_derived(schema):
    versions = schema["versions"]
    assert set(versions) == {"bridge", "schema", "schemaRevision", "sdk"}
    assert set(versions["sdk"]) == {"kotlin", "python", "ts"}
    assert schema["schemaVersion"] == versions["schemaRevision"]
    assert isinstance(schema["deprecations"], list)
    assert schema["signedRoute"].endswith("/schema")
    assert schema["openapiRoute"] == "schema/openapi.json"


def test_python_generator_rejects_component_without_examples(tmp_path, monkeypatch):
    """B1.1: a component with neither examples[0] nor x-sdk-opaque fails."""
    generator = _load_module(PYTHON_GENERATOR_PATH, "bridge_python_generator_testhaul")
    document = json.loads(SCHEMA_PATH.read_text())
    document["components"]["Medication"].pop("examples", None)
    schema_path = tmp_path / "bridge-api.schema.json"
    schema_path.write_text(json.dumps(document))
    monkeypatch.setattr(generator, "SCHEMA", schema_path)
    monkeypatch.setattr(generator, "OUT", tmp_path / "generated_models.py")
    monkeypatch.setattr(sys, "argv", ["generate_python_models.py", "--check"])
    with pytest.raises(AssertionError):
        generator.main()


# --- the signed /schema route (BRG-028) ------------------------------------


def _request(headers, method="GET", query="", body=b""):
    request = MagicMock()
    lowered = {k.lower(): v for k, v in headers.items()}
    request.headers = MagicMock()
    request.headers.get = lambda key, default=None: lowered.get(key.lower(), default)
    request.url.query = query
    request.method = method
    request.body = AsyncMock(return_value=body)
    return request


def _signed(secret, method, path, body=b"", ts=None):
    import datetime
    import hashlib
    import hmac

    ts = ts or str(int(datetime.datetime.now(datetime.UTC).timestamp()))
    canonical = method.encode() + b"\n" + path.encode() + b"\n" + ts.encode() + b"\n" + body
    signature = hmac.new(secret.encode(), canonical, hashlib.sha256).hexdigest()
    return {"X-Api-Signature": signature, "X-Api-Timestamp": ts}


def _integration_row(secret=SECRET):
    from app.models.enums import IntegrationStatus

    row = MagicMock()
    row.id = uuid.uuid4()
    row.tenant_id = uuid.uuid4()
    row.user_id = uuid.uuid4()
    row.provider = "health_assistant_bridge"
    row.status = IntegrationStatus.ACTIVE
    row.user_config = {"api_secret": secret}
    return row


def _integration_db(row):
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=lambda: row))
    db.commit = AsyncMock()
    return db


def _proxy_provider():
    provider = MagicMock()
    provider.route_template = MagicMock(return_value="schema")
    provider.handle_api_request = AsyncMock()
    return provider


def _schema_proxy(monkeypatch, request, provider, db, secret=SECRET, redis_set=None):
    from app.api.v1.endpoints import integrations as integ

    redis_mock = MagicMock()
    redis_mock.set = redis_set or AsyncMock(return_value=True)
    monkeypatch.setattr(integ, "_resolve_secret_field", lambda *a, **k: secret)
    monkeypatch.setattr(integ, "_check_machine_body_cap", AsyncMock(return_value=b""))
    monkeypatch.setattr(integ, "redis_client", redis_mock)
    monkeypatch.setattr(integ.integration_registry, "get_provider", lambda domain: provider)
    monkeypatch.setattr(
        integ.integration_registry, "base_dir", lambda domain: str(SCHEMA_PATH.parent.parent)
    )

    async def _call():
        return await integ.integration_api_proxy(
            "health_assistant_bridge", str(uuid.uuid4()), "schema", request, db
        )

    return _call


@pytest.mark.asyncio
async def test_signed_schema_route_serves_checksummed_bytes(monkeypatch):
    import hashlib

    row = _integration_row()
    request = _request(_signed(SECRET, "GET", "schema"))
    caller = _schema_proxy(monkeypatch, request, _proxy_provider(), _integration_db(row))

    response = await caller()
    committed = SCHEMA_PATH.read_bytes()
    digest = hashlib.sha256(committed).hexdigest()
    assert response.status_code == 200
    assert response.body == committed
    assert response.headers["x-schema-checksum"] == digest
    assert hashlib.sha256(response.body).hexdigest() == response.headers["x-schema-checksum"]
    assert response.headers["etag"] == f'"sha256:{digest}"'
    assert response.headers["cache-control"] == "private, max-age=0, must-revalidate"


@pytest.mark.asyncio
async def test_schema_route_304_on_matching_if_none_match(monkeypatch):
    import hashlib

    digest = hashlib.sha256(SCHEMA_PATH.read_bytes()).hexdigest()
    headers = _signed(SECRET, "GET", "schema")
    headers["If-None-Match"] = f'"sha256:{digest}"'
    row = _integration_row()
    request = _request(headers)
    caller = _schema_proxy(monkeypatch, request, _proxy_provider(), _integration_db(row))

    response = await caller()
    assert response.status_code == 304
    assert response.body == b""
    assert response.headers["etag"] == f'"sha256:{digest}"'
    assert response.headers["x-schema-checksum"] == digest
    assert response.headers["cache-control"] == "private, max-age=0, must-revalidate"


@pytest.mark.asyncio
async def test_schema_route_200_on_non_matching_if_none_match(monkeypatch):
    import hashlib

    headers = _signed(SECRET, "GET", "schema")
    headers["If-None-Match"] = '"sha256:deadbeef"'
    row = _integration_row()
    request = _request(headers)
    caller = _schema_proxy(monkeypatch, request, _proxy_provider(), _integration_db(row))

    response = await caller()
    assert response.status_code == 200
    assert hashlib.sha256(response.body).hexdigest() == response.headers["x-schema-checksum"]


@pytest.mark.asyncio
async def test_unsigned_schema_route_is_401(monkeypatch):
    from fastapi import HTTPException

    row = _integration_row()
    caller = _schema_proxy(monkeypatch, _request({}), _proxy_provider(), _integration_db(row))
    with pytest.raises(HTTPException) as exc:
        await caller()
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_tampered_schema_signature_is_401(monkeypatch):
    from fastapi import HTTPException

    headers = _signed(SECRET, "GET", "schema")
    headers["X-Api-Signature"] = "0" * 64
    row = _integration_row()
    caller = _schema_proxy(monkeypatch, _request(headers), _proxy_provider(), _integration_db(row))
    with pytest.raises(HTTPException) as exc:
        await caller()
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_signed_schema_request_is_audited(monkeypatch):
    row = _integration_row()
    request = _request(_signed(SECRET, "GET", "schema"))
    caller = _schema_proxy(monkeypatch, request, _proxy_provider(), _integration_db(row))

    audit = AsyncMock()
    monkeypatch.setattr("app.services.audit.audit_service.log_audit_action", audit)
    response = await caller()
    assert response.status_code == 200
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "bridge.api_call"
    assert audit.await_args.kwargs["new_value"] == {"method": "GET", "route": "schema"}


@pytest.mark.asyncio
async def test_schema_route_304_is_audited(monkeypatch):
    import hashlib

    digest = hashlib.sha256(SCHEMA_PATH.read_bytes()).hexdigest()
    headers = _signed(SECRET, "GET", "schema")
    headers["If-None-Match"] = f'"sha256:{digest}"'
    row = _integration_row()
    request = _request(headers)
    caller = _schema_proxy(monkeypatch, request, _proxy_provider(), _integration_db(row))

    audit = AsyncMock()
    monkeypatch.setattr("app.services.audit.audit_service.log_audit_action", audit)
    response = await caller()
    assert response.status_code == 304
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_schema_request_replay_is_rejected(monkeypatch):
    """BRG-011 replay defence applies to the signed schema route too."""
    from fastapi import HTTPException

    row = _integration_row()
    request = _request(_signed(SECRET, "GET", "schema"))
    seen = {"n": 0}

    async def fake_set(key, val, nx=None, ex=None):
        seen["n"] += 1
        return True if seen["n"] == 1 else None

    caller = _schema_proxy(
        monkeypatch, request, _proxy_provider(), _integration_db(row), redis_set=fake_set
    )
    assert (await caller()).status_code == 200
    with pytest.raises(HTTPException) as exc:
        await caller()
    assert exc.value.status_code == 401
    assert exc.value.detail["code"] == "replay"


# ---------------------------------------------------------------------------
# Conformance block + matrix (§4.3 fixture block, owned by B1.1)
# ---------------------------------------------------------------------------


def test_conformance_block_covers_every_component(schema, fixtures):
    components = schema["components"]
    conformance = fixtures["conformance"]
    assert set(conformance["components"]) == set(components)
    assert set(conformance["levels"]) == {"L0", "L1", "L2", "L3"}
    for name, entry in conformance["components"].items():
        assert set(entry) == {"decode", "request", "level"}
        assert entry["level"] in {"L1", "L2", "L3"}, name
        _validate(entry["decode"], components[name], schema, f"conformance.{name}")
        if entry["request"] is not None:
            _validate(entry["request"], components[name], schema, f"conformance.{name}.request")


def test_conformance_matrix_count_matches_components(schema):
    matrix = json.loads(CONFORMANCE_MATRIX_PATH.read_text())
    assert matrix["schemaVersion"] == schema["schemaVersion"]
    assert matrix["componentCount"] == len(schema["components"])
    assert len(matrix["components"]) == len(schema["components"])
    assert set(matrix["components"]) == set(schema["components"])
    for name, levels in matrix["components"].items():
        assert set(levels) == {"kotlin", "python", "ts"}, name
        for sdk in ("kotlin", "python", "ts"):
            assert levels[sdk] in {"L0", "L1", "L2", "L3"}, name


def test_schema_version_is_derived_not_a_literal(monkeypatch):
    """Changing the revision constant must move schemaVersion — it is derived."""
    from scripts import export_bridge_schema as exporter

    monkeypatch.setattr(exporter, "SCHEMA_REVISION", 7)
    schema, _fixtures = exporter.build_schema()
    assert schema["versions"]["schemaRevision"] == 7
    assert schema["schemaVersion"] == 7
    assert "schemaVersionNote" in schema


def test_ts_generator_rejects_component_without_examples(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    document = json.loads(SCHEMA_PATH.read_text())
    document["components"]["Medication"].pop("examples", None)
    schema_path = tmp_path / "bridge-api.schema.json"
    schema_path.write_text(json.dumps(document))
    env = {**os.environ, "BRIDGE_SCHEMA_PATH": str(schema_path)}
    result = subprocess.run(
        [node, str(TS_GENERATOR_PATH), "--check"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode != 0
    assert "x-sdk-opaque" in result.stderr or "neither" in result.stderr


def test_synthetic_fixtures_do_not_collide_with_seed_packs():
    """§8: a fixture string must not also live in a committed seed pack."""
    backend = pathlib.Path(__file__).resolve().parents[1]
    roots = [
        backend / "tests" / "fixtures" / "seed_bundle",
        backend / "tests" / "fixtures" / "seed_catalog",
        backend / "data" / "seed_repo",
    ]
    markers = [
        "Meridian Labs",
        "Amara Osei",
        "report-8841",
        "health-connect:serum-iron",
        "9c1b2c3d-4e5f-4061",
    ]
    seen_files = 0
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            seen_files += 1
            text = path.read_text(encoding="utf-8", errors="ignore")
            for marker in markers:
                assert marker not in text, f"fixture marker {marker!r} leaked into {path}"
    assert seen_files > 0
