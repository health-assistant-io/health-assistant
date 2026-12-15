import asyncio
import inspect
import json
import pathlib
import re

import httpx
import pytest
import requests

import health_assistant_bridge.client as client_module
from health_assistant_bridge import (
    ClinicalEventDetail,
    HealthAssistantBridgeClient,
    Medication,
    ReadEnvelope,
    sign_request,
)
from health_assistant_bridge.async_client import AsyncHealthAssistantBridgeClient
from health_assistant_bridge.generated_models import MedicationCreateRequest

CORE_ROOT = pathlib.Path(__file__).resolve().parents[4]
BRIDGE_ROOT = CORE_ROOT / "integrations" / "health-assistant-bridge"
SCHEMA = (
    CORE_ROOT
    / "backend"
    / "app"
    / "extensions"
    / "builtin"
    / "health_assistant_bridge"
    / "schema"
    / "bridge-api.schema.json"
)
FIXTURES = SCHEMA.with_name("fixtures.json")
MANIFEST = BRIDGE_ROOT / "route-methods.json"

BASE = "https://example.test"
INTEGRATION = "00000000-0000-0000-0000-000000000000"
ENVELOPE = {
    "data": [],
    "cursor": None,
    "cached_at": "2026-10-16T09:24:00+00:00",
}


class FakeResponse:
    def __init__(self, payload=None, content=b""):
        self._payload = payload
        self.content = content

    def json(self):
        return self._payload


def _schema():
    return json.loads(SCHEMA.read_text())


def _fixture_decode(name):
    fixtures = json.loads(FIXTURES.read_text())
    return fixtures["conformance"]["components"][name]["decode"]


class _Captured(Exception):
    pass


class _DummyModel:
    def model_dump_json(self, **kwargs):
        return "{}"


def _required_args(fn):
    args = []
    for name, param in inspect.signature(fn).parameters.items():
        if name == "self" or param.default is not inspect.Parameter.empty:
            continue
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        if name == "audio":
            args.append(b"")
        elif name == "enabled":
            args.append(True)
        elif name == "action":
            args.append("read")
        elif name == "metrics":
            args.append([])
        elif name in {"request", "payload"}:
            args.append(_DummyModel())
        else:
            args.append("x")
    return args


def _render_path(path):
    return re.sub(
        r"\{([^}]+)\}",
        lambda match: "read" if match.group(1) == "action" else "x",
        path,
    )


def _manifest_routes():
    return json.loads(MANIFEST.read_text())["routes"]


def test_route_manifest_covers_every_route_and_method():
    schema = _schema()
    manifest = json.loads(MANIFEST.read_text())
    routes = manifest["routes"]

    assert manifest["routeCount"] == len(schema["routes"])
    assert len(routes) == len(schema["routes"]), (
        f"manifest covers {len(routes)} of {len(schema['routes'])} routes"
    )
    for route in schema["routes"]:
        key = f"{route['method']} {route['path']}"
        assert key in routes, f"unmapped route: {key}"
        names = routes[key]
        assert getattr(HealthAssistantBridgeClient, names["python"], None), (
            f"{key} maps to missing python method {names['python']}"
        )
        assert getattr(AsyncHealthAssistantBridgeClient, names["python"], None), (
            f"{key} maps to missing async python method {names['python']}"
        )
        assert names["ts"], f"{key} has no TS method"

    schema_keys = {f"{r['method']} {r['path']}" for r in schema["routes"]}
    assert set(routes) == schema_keys


def test_sync_methods_call_the_mapped_verb_and_path():
    client = HealthAssistantBridgeClient(BASE, INTEGRATION)
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update(method=method, url=url)
        raise _Captured

    def fake_stream(method, path, body=b""):
        captured.update(method=method, url=f"{client.api_url}{path}")
        raise _Captured

    client._request = fake_request
    client._stream_lines = fake_stream

    for key, names in _manifest_routes().items():
        method, path = key.split(" ", 1)
        captured.clear()
        fn = getattr(client, names["python"])
        try:
            result = fn(*_required_args(fn))
            if inspect.isgenerator(result):
                next(result)
        except _Captured:
            pass
        else:  # pragma: no cover - a method skipped its transport
            raise AssertionError(f"{key} did not call the transport")
        assert captured["method"] == method, f"{key}: wrong verb"
        assert captured["url"] == f"{client.api_url}/{_render_path(path)}", (
            f"{key}: wrong path"
        )


def test_async_methods_call_the_mapped_verb_and_path():
    async def run():
        client = AsyncHealthAssistantBridgeClient(BASE, INTEGRATION)
        captured = {}

        async def fake_request(method, url, **kwargs):
            captured.update(method=method, url=url)
            raise _Captured

        async def fake_stream(method, path, body=b""):
            captured.update(method=method, url=f"{client.api_url}{path}")
            raise _Captured
            yield ""  # pragma: no cover

        client._request = fake_request
        client._stream_lines = fake_stream
        try:
            for key, names in _manifest_routes().items():
                method, path = key.split(" ", 1)
                captured.clear()
                fn = getattr(client, names["python"])
                try:
                    result = fn(*_required_args(fn))
                    if inspect.isasyncgen(result):
                        await anext(result)
                    else:
                        await result
                except _Captured:
                    pass
                else:  # pragma: no cover - a method skipped its transport
                    raise AssertionError(f"{key} did not call the transport")
                assert captured["method"] == method, f"{key}: wrong verb"
                assert captured["url"] == (
                    f"{client.api_url}/{_render_path(path)}"
                ), f"{key}: wrong path"
        finally:
            await client.aclose()

    asyncio.run(run())


def test_chat_is_attempted_once():
    calls = []

    class Response:
        status_code = 503

        def raise_for_status(self):
            raise requests.HTTPError("503")

    def fake_request(*args, **kwargs):
        calls.append((args, kwargs))
        return Response()

    original = client_module.requests.request
    client_module.requests.request = fake_request
    try:
        client = HealthAssistantBridgeClient(
            BASE, INTEGRATION, max_retries=3
        )
        with pytest.raises(requests.HTTPError):
            client.chat("hello")
    finally:
        client_module.requests.request = original

    assert len(calls) == 1, "a transient chat failure must not be replayed"


def test_async_chat_is_attempted_once():
    async def run():
        calls = []

        class FakeClient:
            async def request(self, *args, **kwargs):
                calls.append((args, kwargs))
                return httpx.Response(
                    503, request=httpx.Request("POST", BASE)
                )

            async def aclose(self):
                pass

        client = AsyncHealthAssistantBridgeClient(
            BASE, INTEGRATION, max_retries=3
        )
        client._client = FakeClient()
        try:
            with pytest.raises(httpx.HTTPStatusError):
                await client.chat("hello")
        finally:
            await client.aclose()
        return calls

    calls = asyncio.run(run())
    assert len(calls) == 1, "a transient chat failure must not be replayed"


def test_envelope_decodes_typed_items():
    client = HealthAssistantBridgeClient(BASE, INTEGRATION)
    medication = _fixture_decode("Medication")
    client._request = lambda *args, **kwargs: FakeResponse(
        {**ENVELOPE, "data": [medication]}
    )

    envelope = client.read_medications()

    assert isinstance(envelope, ReadEnvelope)
    assert len(envelope.data) == 1
    assert isinstance(envelope.data[0], Medication)


def test_single_read_decodes_its_component():
    client = HealthAssistantBridgeClient(BASE, INTEGRATION)
    event = _fixture_decode("ClinicalEventDetail")
    client._request = lambda *args, **kwargs: FakeResponse(event)

    result = client.read_clinical_event("event-1")

    assert isinstance(result, ClinicalEventDetail)
    assert result.id == event["id"]


def test_binary_route_returns_bytes():
    client = HealthAssistantBridgeClient(BASE, INTEGRATION)
    client._request = lambda *args, **kwargs: FakeResponse(content=b"\x00\x01")

    assert client.get_document_content("doc-1") == b"\x00\x01"


def test_methods_share_one_signed_request():
    captured = {}

    def fake_request(method, url, **kwargs):
        captured["method"] = method
        captured["url"] = url
        captured["headers"] = kwargs["headers"]
        captured["data"] = kwargs.get("data")
        return FakeResponse(_fixture_decode("Medication"))

    client = HealthAssistantBridgeClient(BASE, INTEGRATION, api_secret="secret")
    client._request = fake_request
    request = MedicationCreateRequest(code={"text": "Ferrous sulfate"})
    client.create_medication(request)

    assert captured["url"].endswith("/medications")
    expected = sign_request("secret", "POST", "/medications", captured["data"])
    assert captured["headers"]["X-Api-Signature"] == expected["X-Api-Signature"]


def test_query_parameters_are_part_of_the_signed_path():
    captured = {}

    def fake_request(method, url, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs["headers"]
        return FakeResponse(
            {
                "data": {},
                "cursor": None,
                "cached_at": "2026-10-16T09:24:00+00:00",
                "since": "2026-10-16T08:00:00+00:00",
                "truncated": {},
            }
        )

    client = HealthAssistantBridgeClient(BASE, INTEGRATION, api_secret="secret")
    client._request = fake_request
    client.get_changes(limit=5, since="2026-10-16T08:00:00+00:00")

    path = "/changes?limit=5&since=2026-10-16T08%3A00%3A00%2B00%3A00"
    assert captured["url"].endswith(path)
    expected = sign_request("secret", "GET", path, b"")
    assert captured["headers"]["X-Api-Signature"] == expected["X-Api-Signature"]


def test_async_client_returns_the_same_typed_envelope():
    async def run():
        client = AsyncHealthAssistantBridgeClient(BASE, INTEGRATION)

        async def fake_request(method, url, **kwargs):
            return FakeResponse(
                {**ENVELOPE, "data": [_fixture_decode("ObservationPoint")]}
            )

        client._request = fake_request
        envelope = await client.read_observations()
        await client.aclose()
        return envelope

    envelope = asyncio.run(run())
    assert isinstance(envelope, ReadEnvelope)
    assert envelope.data and envelope.data[0].__class__.__name__ == "ObservationPoint"
