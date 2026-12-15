"""Conformance wall for the Python SDK (B1.4).

Every component the bridge publishes has one ``decode`` fixture in
``schema/fixtures.json`` (the ``conformance`` block). This runner decodes each
one through the *generated* pydantic layer, so the Python SDK proves the same
fixtures the TypeScript and Kotlin runners consume. The fixture file is read in
place — there is no SDK-local copy.
"""

import json
import pathlib

import pytest
from pydantic import TypeAdapter

from health_assistant_bridge import generated_models

CORE_ROOT = pathlib.Path(__file__).resolve().parents[4]
SCHEMA_DIR = (
    CORE_ROOT
    / "backend"
    / "app"
    / "extensions"
    / "builtin"
    / "health_assistant_bridge"
    / "schema"
)

SCHEMA = json.loads((SCHEMA_DIR / "bridge-api.schema.json").read_text())
FIXTURES = json.loads((SCHEMA_DIR / "fixtures.json").read_text())

COMPONENTS = SCHEMA["components"]
CONFORMANCE = FIXTURES["conformance"]["components"]


def _model(name):
    return getattr(generated_models, name)


def test_every_component_has_a_conformance_decode_fixture():
    assert set(CONFORMANCE) == set(COMPONENTS), (
        "fixtures.conformance.components must cover exactly the schema components"
    )
    for name, entry in CONFORMANCE.items():
        assert "decode" in entry, f"{name} has no conformance decode fixture"
        assert entry["level"] in {"L0", "L1", "L2", "L3"}, (
            f"{name} carries an unknown conformance level {entry['level']!r}"
        )


@pytest.mark.parametrize(
    "name",
    sorted(name for name, component in COMPONENTS.items() if component.get("x-sdk")),
)
def test_typed_component_decodes_its_fixture(name):
    adapter = TypeAdapter(_model(name))
    assert adapter.validate_python(CONFORMANCE[name]["decode"]) is not None


def test_request_fixtures_are_recorded_beside_the_decode_ones():
    """The L3 request fixtures stay in the one shared block; the decode wall
    above is what every runner consumes (the request round-trip is its own
    level, not a decode target)."""
    recorded = {name: entry for name, entry in CONFORMANCE.items() if entry.get("request")}
    assert recorded, "no component request fixtures are recorded"
    for name, entry in recorded.items():
        request = entry["request"]
        assert json.loads(json.dumps(request)) == request, (
            f"{name} request fixture is not JSON-serialisable"
        )


def test_opaque_components_have_no_generated_model_but_keep_a_fixture():
    opaque = [
        name for name, component in COMPONENTS.items() if component.get("x-sdk-opaque")
    ]
    assert opaque, "the schema is expected to keep at least one opaque component"
    for name in opaque:
        assert not hasattr(generated_models, name), (
            f"{name} is opaque but the generated layer declares it"
        )
        assert name in CONFORMANCE, f"{name} is opaque and has no conformance fixture"
