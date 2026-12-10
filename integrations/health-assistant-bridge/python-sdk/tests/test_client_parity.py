import asyncio
import json
import pathlib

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
