"""Plan 89-4d/4e + Plan 258 T1.2h: health's adopted family API surface.

The dev gate proves the contract and the extracted table agree; this test pins
the product side of that claim: every health-adopted common resource has a live
canonical path, the deprecated old paths remain mounted, the committed
router-derived artifact is schema 2 with closed route classes, and the
extractor reads the vendored canonical route-classes contract (missing or
malformed fails loudly).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from app.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]
EXTRACTED = REPO_ROOT / "contracts" / "api-routes.extracted.json"
ROUTE_CLASSES = REPO_ROOT / "contracts" / "api-route-classes.json"
EXTRACTOR_PATH = REPO_ROOT / "scripts" / "extract-api-routes.py"

_SPEC = importlib.util.spec_from_file_location("health_extract_api_routes", EXTRACTOR_PATH)
assert _SPEC is not None and _SPEC.loader is not None
extractor = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(extractor)

#: Canonical prefixes per adopted resource (ADR-0084, plan 89 §4.1).
CANONICAL_PREFIXES = {
    "tools.personas": (
        "/api/v1/personas",
        "/api/v1/admin/personas",
        "/api/v1/admin/system/personas",
    ),
    "app.users": (
        "/api/v1/admin/users",
        "/api/v1/admin/system/users",
    ),
    "ai.providers": ("/api/v1/ai/providers",),
    "ai.models": ("/api/v1/ai/models",),
    "ai.tasks": ("/api/v1/ai/tasks",),
    "tools.catalog": ("/api/v1/tools/catalog",),
    "app.audit": ("/api/v1/admin/audit",),
    "app.storage": ("/api/v1/admin/system/storage",),
}

#: Old paths that stay mounted for the compatibility window.
ALIAS_PREFIXES = (
    "/api/v1/ai-config/providers",
    "/api/v1/ai-config/models",
    "/api/v1/ai-config/task-assignments",
    "/api/v1/ai-assistance/tools",
    "/api/v1/users",
)


def _paths() -> dict:
    return app.openapi()["paths"]


def _has(paths: dict, prefix: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for path in paths)


def _extracted_payload() -> dict[str, Any]:
    return json.loads(EXTRACTED.read_text(encoding="utf-8"))


def _by_key(rows: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(row["path"], str(row.get("method"))): row for row in rows}


def test_every_adopted_canonical_path_is_live():
    paths = _paths()
    for resource, prefixes in CANONICAL_PREFIXES.items():
        for prefix in prefixes:
            assert _has(paths, prefix), f"{resource}: canonical {prefix} is not mounted"


def test_every_declared_alias_path_is_still_live():
    paths = _paths()
    for prefix in ALIAS_PREFIXES:
        assert _has(paths, prefix), f"declared alias {prefix} is not mounted"


def test_extracted_artifact_tags_the_adopted_common_resources():
    payload = _extracted_payload()
    assert payload["schema"] == 2
    assert payload["product"] == "health-assistant/core"
    tagged = {
        row["common_resource"]
        for row in payload["routes"]
        if row.get("common_resource")
    }
    assert tagged == set(CANONICAL_PREFIXES), (
        "the router-derived artifact tags a different resource set than the "
        "contract adoption rows; run scripts/extract-api-routes.py --write"
    )
    # Chat, identity and settings values are contract surfaces, not resource
    # ids, so they must never carry a common_resource tag.
    for row in payload["routes"]:
        path = row["path"]
        if path.startswith("/api/v1/chat") or path.startswith("/api/v1/me"):
            assert "common_resource" not in row, path
        if path == "/api/v1/users/me":
            assert "common_resource" not in row, path
        if path.startswith("/api/v1/settings"):
            assert "common_resource" not in row, path


def test_extracted_artifact_is_schema_2_and_matches_live_render():
    payload = _extracted_payload()
    canonical = extractor.load_route_classes()
    rules = extractor.product_route_rules()
    assert payload["schema"] == 2
    assert payload["product"] == "health-assistant/core"
    assert extractor.validate_extracted_document(payload, canonical, rules) == []
    assert extractor.render() == EXTRACTED.read_text(encoding="utf-8")


def test_every_route_has_closed_class_source_and_no_mixed_paths():
    payload = _extracted_payload()
    canonical = extractor.load_route_classes()
    valid_classes = set(canonical["classes"])
    shell_exempt_allowed = set(
        canonical["shell_exempt_metadata"]["allowed_classes"]
    )
    by_path: dict[str, tuple[Any, Any]] = {}
    for row in payload["routes"]:
        assert row["route_class"] in valid_classes, row
        assert row["source"] in ("router", "mount"), row
        if row["source"] == "router":
            assert row["method"] in extractor.HTTP_METHODS, row
        else:
            assert row["method"] == "*", row
            assert isinstance(row["static"], bool), row
            assert row.get("opaque") is True, row
        if row.get("shell_exempt"):
            assert row["route_class"] in shell_exempt_allowed, row
        signature = (row["route_class"], row.get("bootstrap_kind"))
        if row["path"] in by_path:
            assert by_path[row["path"]] == signature, row
        by_path[row["path"]] = signature


def test_required_health_routes_and_mounts_are_classified():
    rows = _extracted_payload()["routes"]
    lookup = _by_key(rows)

    expected = [
        ("/", "GET", "public", None),
        ("/health", "GET", "public", None),
        ("/ready", "GET", "public", None),
        ("/metrics", "GET", "public", None),
        ("/docs", "GET", "public", None),
        ("/docs/oauth2-redirect", "GET", "public", None),
        ("/redoc", "GET", "public", None),
        ("/openapi.json", "GET", "public", None),
        ("/.well-known/smart-configuration", "GET", "public", None),
        ("/share", "GET", "public", None),
        ("/share", "POST", "public", None),
        ("/api/v1/auth/refresh", "POST", "bootstrap", "refresh"),
        ("/api/v1/auth/login", "POST", "public", None),
        ("/api/v1/auth/setup", "POST", "public", None),
        ("/api/v1/auth/register", "POST", "public", None),
        ("/api/v1/auth/demo-login", "POST", "public", None),
        ("/api/v1/auth/mfa/verify", "POST", "public", None),
        ("/api/v1/auth/passkeys/options", "POST", "public", None),
        ("/api/v1/auth/sso/authorize", "POST", "public", None),
        ("/api/v1/config/public", "GET", "public", None),
        ("/api/v1/oauth/token", "POST", "public", None),
        ("/api/v1/oauth/revoke", "POST", "public", None),
        ("/api/v1/fhir/R4/metadata", "GET", "public", None),
        ("/api/v1/fhir/R4/{resource_type}", "GET", "machine", None),
        ("/api/v1/scim/v2/Users", "GET", "machine", None),
        (
            "/api/v1/integrations/{domain}/api/{integration_id}/{path}",
            "GET",
            "machine",
            None,
        ),
        (
            "/api/v1/integrations/{domain}/webhook/{integration_id}",
            "POST",
            "machine",
            None,
        ),
        ("/api/v1/documents/{document_id}/download", "GET", "public", None),
        ("/api/v1/auth/me", "GET", "session", None),
        ("/api/v1/auth/sso/link", "POST", "session", None),
        ("/api/v1/instances/search", "GET", "session", None),
    ]
    for path, method, route_class, bootstrap_kind in expected:
        key = (path, method)
        assert key in lookup, f"missing extracted route {method} {path}"
        row = lookup[key]
        assert row["route_class"] == route_class, (key, row)
        assert row.get("bootstrap_kind") == bootstrap_kind, (key, row)
        assert row["source"] == "router", (key, row)

    root = lookup[("/", "GET")]
    assert root["route_class"] == "public"
    assert root["source"] == "router"


def test_product_rules_cover_documented_and_fixture_routes():
    canonical = extractor.load_route_classes()
    rules = extractor.product_route_rules()

    def classify(method: str, path: str) -> dict[str, Any]:
        return extractor.classify_route(rules, method, path, canonical)

    for method, path, expected_class in [
        ("GET", "/api/docs", "public"),
        ("GET", "/api/v1/health", "public"),
        ("GET", "/api/v1/shell/rendered", "public"),
        ("GET", "/api/v1/instance/config", "public"),
        ("GET", "/api/v1/instance/update-check", "session"),
        ("POST", "/api/v1/instance/update-check", "session"),
    ]:
        result = classify(method, path)
        assert result.get("route_class") == expected_class, (method, path, result)
        assert result.get("source") == "router", (method, path, result)

    for path in (
        "/api/v1/shell/exchange",
        "/api/v1/auth/desktop/exchange",
        "/api/v1/me/mcp-clients/exchange",
    ):
        result = classify("POST", path)
        assert result == {
            "route_class": "bootstrap",
            "source": "router",
            "match": "exact",
            "bootstrap_kind": "exchange",
        }, (path, result)

    refresh = classify("POST", "/api/v1/auth/refresh")
    assert refresh["route_class"] == "bootstrap"
    assert refresh["bootstrap_kind"] == "refresh"
    assert refresh["source"] == "router"

    wrong_method = classify("GET", "/api/v1/auth/refresh")
    assert wrong_method.get("error") == "invalid_bootstrap_kind"

    invalid_rules = [
        {
            "match": "exact",
            "path": "/api/v1/auth/refresh/other",
            "route_class": "bootstrap",
            "bootstrap_kind": "refresh",
        }
    ]
    assert (
        extractor.classify_route(
            invalid_rules, "POST", "/api/v1/auth/refresh/other", canonical
        ).get("error")
        == "invalid_bootstrap_kind"
    )
    with pytest.raises(extractor.ExtractionError):
        extractor.validate_product_rules([*rules, *invalid_rules], canonical)


def test_root_spa_mount_shape_and_catch_all_are_fail_closed():
    canonical = extractor.load_route_classes()
    no_build_rules = extractor.product_route_rules()
    spa_build_rules = extractor.product_route_rules(spa_build=True)

    no_build_root = extractor.classify_route(no_build_rules, "GET", "/", canonical)
    assert no_build_root["route_class"] == "public"
    assert no_build_root["source"] == "router"

    mount = extractor.classify_route(spa_build_rules, "*", "/", canonical)
    assert mount["route_class"] == "public"
    assert mount["source"] == "mount"
    assert mount["static"] is True

    catch_all = extractor.classify_route(
        spa_build_rules, "GET", "/api/v1/unknown", canonical
    )
    assert catch_all["route_class"] == "session"
    assert catch_all["source"] == "router"
    assert canonical["normalization"]["catch_all"] == {
        "class": "session",
        "fail_closed_status": 401,
    }

    fixture_document = {
        "schema": 2,
        "product": "health-assistant/core",
        "generated_by": "test",
        "routes": [
            {
                "method": "*",
                "path": "/",
                "route_class": "public",
                "source": "mount",
                "static": True,
                "opaque": True,
            }
        ],
    }
    assert (
        extractor.validate_extracted_document(
            fixture_document, canonical, spa_build_rules
        )
        == []
    )

    rules_without_catch_all = [
        rule for rule in spa_build_rules if not rule.get("catch_all")
    ]
    with pytest.raises(extractor.ExtractionError):
        extractor.validate_product_rules(rules_without_catch_all, canonical)


def test_normalization_and_classification_conflicts():
    canonical = extractor.load_route_classes()
    normalization_cases = [
        ("/api/v1/blobs/a%2fb", "reject"),
        ("/api/v1/blobs/a%2Fb", "reject"),
        ("/api/v1/blobs/a%5cb", "reject"),
        ("/api/v1/blobs/a%252fb", "reject"),
        ("/api/v1/blobs/a%252Fb", "reject"),
        ("/api/v1/blobs/a%255cb", "reject"),
        ("/api/v1/%252e%252e/admin", "reject"),
        ("/api/v1/%2e%2e/admin", "reject"),
        ("/api/v1/../admin", "reject"),
        ("/api/v1/./me", "reject"),
        ("/api/v1//me", "reject"),
        ("/api/v1/me\x00x", "reject"),
        ("/api/v1/me\x1fx", "reject"),
        ("/api/v1/me/", "/api/v1/me"),
        ("/", "/"),
        ("/api/v1/me", "/api/v1/me"),
    ]
    for raw_path, expectation in normalization_cases:
        path, error = extractor.normalize_route_path(raw_path, canonical)
        if expectation == "reject":
            assert error is not None, raw_path
        else:
            assert error is None and path == expectation, raw_path

    exact_override = extractor.classify_route(
        [
            {
                "match": "mount",
                "path": "/api/v1/mcp-server",
                "route_class": "machine",
                "static": False,
            },
            {
                "match": "exact",
                "path": "/api/v1/mcp-server/descriptor",
                "route_class": "session",
            },
        ],
        "GET",
        "/api/v1/mcp-server/descriptor",
        canonical,
    )
    assert exact_override["route_class"] == "session"
    assert exact_override["source"] == "router"

    longest_prefix = extractor.classify_route(
        [
            {"match": "prefix", "path": "/api/v1/me/mcp-clients", "route_class": "management"},
            {"match": "prefix", "path": "/api/v1/me/mcp-clients/exchange", "route_class": "public"},
        ],
        "POST",
        "/api/v1/me/mcp-clients/exchange",
        canonical,
    )
    assert longest_prefix["route_class"] == "public"
    assert longest_prefix["source"] == "router"

    mixed_rules = [
        {"match": "exact", "path": "/api/v1/instance/update-check", "route_class": "session"},
        {"match": "exact", "path": "/api/v1/instance/update-check", "route_class": "public"},
    ]
    assert (
        extractor.classify_route(
            mixed_rules, "GET", "/api/v1/instance/update-check", canonical
        ).get("error")
        == "mixed"
    )
    with pytest.raises(extractor.ExtractionError):
        extractor.validate_product_rules(mixed_rules, canonical)

    assert (
        extractor.classify_route(
            [{"match": "prefix", "path": "/api", "route_class": "public", "catch_all": True}],
            "GET",
            "/api/v1/anything",
            canonical,
        ).get("error")
        == "invalid_catch_all"
    )
    assert (
        extractor.classify_route(
            [{"match": "exact", "path": "/api", "route_class": "session", "catch_all": True}],
            "GET",
            "/api",
            canonical,
        ).get("error")
        == "invalid_catch_all"
    )
    for invalid_rule in [
        {"match": "exact", "path": "/api/v1/shell/exchange", "route_class": "bootstrap"},
        {
            "match": "exact",
            "path": "/api/v1/shell/exchange",
            "route_class": "bootstrap",
            "bootstrap_kind": "loopback",
        },
        {
            "match": "exact",
            "path": "/api/v1/oauth/token",
            "route_class": "public",
            "bootstrap_kind": "refresh",
        },
    ]:
        assert (
            extractor.classify_route(
                [invalid_rule], "POST", invalid_rule["path"], canonical
            ).get("error")
            == "invalid_bootstrap_kind"
        )

    mixed_document = {
        "schema": 2,
        "product": "health-assistant/core",
        "routes": [
            {
                "method": "GET",
                "path": "/api/v1/instance/update-check",
                "route_class": "session",
                "source": "router",
            },
            {
                "method": "POST",
                "path": "/api/v1/instance/update-check",
                "route_class": "public",
                "source": "router",
            },
        ],
    }
    findings = extractor.validate_extracted_document(mixed_document, canonical)
    assert any("mixed route class" in finding for finding in findings), findings

    shell_exempt_document = {
        "schema": 2,
        "product": "health-assistant/core",
        "routes": [
            {
                "method": "GET",
                "path": "/api/v1/health",
                "route_class": "public",
                "source": "router",
                "shell_exempt": True,
            }
        ],
    }
    findings = extractor.validate_extracted_document(shell_exempt_document, canonical)
    assert any("shell_exempt" in finding for finding in findings), findings
    with pytest.raises(extractor.ExtractionError):
        extractor.validate_product_rules(
            [
                {
                    "match": "exact",
                    "path": "/api/v1/shell/rendered",
                    "route_class": "public",
                    "shell_exempt": True,
                }
            ],
            canonical,
        )

    unclassified_document = {
        "schema": 2,
        "product": "health-assistant/core",
        "routes": [
            {
                "method": "GET",
                "path": "/api/v1/instance/update-check",
                "route_class": "session",
                "source": "router",
            }
        ],
    }
    findings = extractor.validate_extracted_document(
        unclassified_document,
        canonical,
        [{"match": "exact", "path": "/api/v1/instance/config", "route_class": "public"}],
    )
    assert any("unclassified route" in finding for finding in findings), findings


def test_missing_or_malformed_route_classes_contract_fails(tmp_path: Path):
    with pytest.raises(extractor.RouteClassesContractError):
        extractor.load_route_classes(tmp_path / "missing.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(extractor.RouteClassesContractError):
        extractor.load_route_classes(bad_json)

    canonical = extractor.load_route_classes()

    def mutated(name: str, mutate) -> Path:
        data = json.loads(json.dumps(canonical))
        mutate(data)
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    cases = [
        mutated("schema", lambda data: data.__setitem__("schema", 1)),
        mutated("contract", lambda data: data.__setitem__("contract", "wrong")),
        mutated("classes", lambda data: data.pop("classes")),
        mutated("normalization", lambda data: data.pop("normalization")),
        mutated(
            "catch-all-public",
            lambda data: data["normalization"]["catch_all"].__setitem__("class", "public"),
        ),
        mutated(
            "precedence",
            lambda data: data.__setitem__("precedence", ["exact", "prefix", "unknown"]),
        ),
        mutated("bootstrap-rules", lambda data: data.pop("bootstrap_rules")),
        mutated(
            "refresh-path",
            lambda data: data["bootstrap_rules"]["refresh"].__setitem__(
                "exact_paths", ["/api/v1/oauth/token"]
            ),
        ),
        mutated(
            "shell-exempt",
            lambda data: data["shell_exempt_metadata"].__setitem__(
                "allowed_classes", ["not-a-class"]
            ),
        ),
    ]
    for path in cases:
        with pytest.raises(extractor.RouteClassesContractError):
            extractor.load_route_classes(path)

    unknown_class_rules = [
        {
            "match": "exact",
            "path": "/api/v1/unknown-class",
            "route_class": "not-a-class",
        }
    ]
    with pytest.raises(extractor.ExtractionError):
        extractor.validate_product_rules(unknown_class_rules, canonical)


DEV_CONTRACTS = REPO_ROOT.parent / "dev" / "contracts"
DEV_FIXTURES = DEV_CONTRACTS / "api-route-classes.fixtures.json"


@pytest.mark.skipif(not DEV_FIXTURES.is_file(), reason="dev sibling fixtures not present")
def test_matches_dev_route_class_fixtures():
    canonical = extractor.load_route_classes()
    dev_canonical = DEV_CONTRACTS / "api-route-classes.json"
    if dev_canonical.is_file():
        assert ROUTE_CLASSES.read_bytes() == dev_canonical.read_bytes()

    fixtures = json.loads(DEV_FIXTURES.read_text(encoding="utf-8"))
    for case in fixtures.get("normalization_cases", []):
        path, error = extractor.normalize_route_path(case["path"], canonical)
        if case["expect"] == "reject":
            assert error is not None, case["name"]
        else:
            assert error is None and path == case["expect"], case["name"]

    for case in fixtures.get("classification_cases", []):
        result = extractor.classify_route(
            case["rules"], case["method"], case["path"], canonical
        )
        expected = case["expect"]
        if "error" in expected:
            assert result.get("error") == expected["error"], (case["name"], result)
        else:
            for key, value in expected.items():
                assert result.get(key) == value, (case["name"], key, result)

    for case in fixtures.get("extraction_cases", []):
        rules = fixtures["rule_sets"][case["rule_set"]]
        findings = extractor.validate_extracted_document(
            case["document"], canonical, rules
        )
        expected_findings = case.get("expect_findings", [])
        if not expected_findings:
            assert findings == [], (case["name"], findings)
        for needle in expected_findings:
            assert any(needle in finding for finding in findings), (
                case["name"],
                needle,
                findings,
            )


def test_app_data_is_n_a_because_the_ui_rides_the_ai_usage_api():
    contract = json.loads(
        (REPO_ROOT / "contracts" / "api-surface.json").read_text(encoding="utf-8")
    )
    row = contract["products"]["health-assistant/core"]["resources"]["app.data"]
    assert row["status"] == "n/a"
    assert "data-cost" in row["reason"]
    assert "/api/v1/ai/usage/costs" in row["reason"]
