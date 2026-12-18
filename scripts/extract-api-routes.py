#!/usr/bin/env python3
"""Emit the health Assistant live route table for the API-surface gate.

Plan 89 (ADR-0084): the family gate is router-derived, not manifest-trusting.
Plan 258 (T1.2h): schema 2 adds the closed route-class classification from the
vendored ``contracts/api-route-classes.json`` plus a product rule table for this
product's live routes and mounts. The canonical contract is read from the
vendored file (no parallel class/precedence/normalization tables here); a
missing or malformed contract fails the extractor loudly.

This product-owned extractor imports the live FastAPI app, walks its route and
mount table and writes ``contracts/api-routes.extracted.json``. It tags the
shared resources this product implements (``tools.personas``, ``app.users``,
the ``ai.*`` model resources, ``tools.catalog``, ``app.audit``, ``app.storage``
and ``app.data``); every other route keeps no ``common_resource`` and stays
product-specific.

Chat (``/chat`` and the ``/ai-assistance`` alias), identity (``/me`` and the
``/users/me`` alias) and settings values are non-taxonomy ``surfaces[]`` in the
family contract, not resource ids, so those routes stay untagged and surface as
``manual_review`` warnings in the dev gate.

The generated artifact is deterministic (sorted by path, method, name) and
committed next to the curated ``contracts/admin-routes.source.json``. The dev
gate diffs the two in both directions.

Usage:
  scripts/extract-api-routes.py --write   # regenerate the committed artifact
  scripts/extract-api-routes.py --check   # exit 1 on drift (default)
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Any

# The boot guard pins keys for production; extraction is a build step and must
# not need a live deployment secret.
os.environ.setdefault("HA_APP_ENV", "test")

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "backend"
ARTIFACT = REPO_ROOT / "contracts" / "api-routes.extracted.json"
ROUTE_CLASSES_CONTRACT = REPO_ROOT / "contracts" / "api-route-classes.json"
PRODUCT = "health-assistant/core"

HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE")
ALLOWED_ROW_FIELDS = {
    "method",
    "path",
    "name",
    "route_class",
    "bootstrap_kind",
    "source",
    "static",
    "product_local",
    "opaque",
    "shell_exempt",
    "common_resource",
    "variant",
    "alias_kind",
    "alias_of",
    "deprecated",
    "deprecation_id",
    "manual_review",
}

#: Canonical and alias prefixes (ADR-0084 plan 89-4). Segment-aware: a prefix
#: matches the exact base or a ``/``-child, never a sibling.
COMMON_PREFIXES: dict[str, tuple[str, ...]] = {
    "tools.personas": (
        "/api/v1/personas",
        "/api/v1/admin/personas",
        "/api/v1/admin/system/personas",
    ),
    "app.users": (
        "/api/v1/admin/users",
        "/api/v1/admin/system/users",
        "/api/v1/users",
    ),
    "ai.providers": ("/api/v1/ai/providers", "/api/v1/ai-config/providers"),
    "ai.models": ("/api/v1/ai/models", "/api/v1/ai-config/models"),
    "ai.tasks": (
        "/api/v1/ai/tasks",
        "/api/v1/ai-config/task-assignments",
    ),
    "tools.catalog": (
        "/api/v1/tools/catalog",
        "/api/v1/ai-assistance/tools",
    ),
    "app.audit": ("/api/v1/admin/audit",),
    "app.storage": ("/api/v1/admin/system/storage",),
    "app.data": ("/api/v1/admin/system/data",),
}

#: Product-specific paths that happen to share a common prefix. ``/users/me``
#: is the identity alias (surfaces[identity]), not an ``app.users`` admin row.
PRODUCT_SPECIFIC_EXCLUSIONS = ("/api/v1/users/me",)

#: Root shapes: the live no-build placeholder is an exact route; a built SPA
#: is a static mount. Only one shape is active for a given extraction.
ROOT_ROUTE_RULE_NO_BUILD: dict[str, Any] = {
    "match": "exact",
    "path": "/",
    "route_class": "public",
}
ROOT_ROUTE_RULE_SPA_BUILD: dict[str, Any] = {
    "match": "mount",
    "path": "/",
    "route_class": "public",
    "static": True,
}

#: Health product route-class rules (closed vocabulary comes from the vendored
#: canonical contract). Explicit rules cover non-API surfaces, existing
#: public/self-auth routes, machine/token routes and the exact bootstrap rules;
#: the single ``/api`` catch-all is the fail-closed session rule.
PRODUCT_ROUTE_RULES: list[dict[str, Any]] = [
    # Non-API health/ops/docs/share surfaces.
    {"match": "exact", "path": "/health", "route_class": "public"},
    {"match": "exact", "path": "/ready", "route_class": "public"},
    {"match": "exact", "path": "/metrics", "route_class": "public"},
    {"match": "prefix", "path": "/docs", "route_class": "public"},
    {"match": "exact", "path": "/redoc", "route_class": "public"},
    {"match": "exact", "path": "/openapi.json", "route_class": "public"},
    {"match": "prefix", "path": "/.well-known", "route_class": "public"},
    {"match": "exact", "path": "/share", "route_class": "public"},
    # Plan 258 fixture/documented health public surfaces.
    {"match": "exact", "path": "/api/docs", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/health", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/shell/rendered", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/config/public", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/instance/config", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/instance/update-check", "route_class": "session"},
    # Existing unauthenticated/self-auth routes in health.
    {"match": "exact", "path": "/api/v1/ai-config/provider-presets", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/concept-edges/schema", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/notifications/vapid-public-key", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/oauth/token", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/oauth/revoke", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/setup-status", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/setup", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/login", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/passkeys/options", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/passkeys/verify", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/demo-login", "route_class": "public"},
    {"match": "prefix", "path": "/api/v1/auth/mfa", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/register", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/sso/authorize", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/sso/status", "route_class": "public"},
    {"match": "exact", "path": "/api/v1/auth/sso/callback", "route_class": "public"},
    # Exact bootstrap rules from the canonical contract.
    {"match": "exact", "path": "/api/v1/auth/refresh", "route_class": "bootstrap", "bootstrap_kind": "refresh"},
    {
        "match": "exact",
        "path": "/api/v1/shell/exchange",
        "route_class": "bootstrap",
        "bootstrap_kind": "exchange",
    },
    {
        "match": "exact",
        "path": "/api/v1/auth/desktop/exchange",
        "route_class": "bootstrap",
        "bootstrap_kind": "exchange",
    },
    {
        "match": "exact",
        "path": "/api/v1/me/mcp-clients/exchange",
        "route_class": "bootstrap",
        "bootstrap_kind": "exchange",
    },
    # Browser-session-only self-service/admin credential management.
    {"match": "prefix", "path": "/api/v1/me/api-tokens", "route_class": "management"},
    {"match": "prefix", "path": "/api/v1/me/sessions", "route_class": "management"},
    {"match": "prefix", "path": "/api/v1/me/mfa", "route_class": "management"},
    {"match": "exact", "path": "/api/v1/me/password", "route_class": "management"},
    {"match": "prefix", "path": "/api/v1/me/mcp-clients", "route_class": "management"},
    {"match": "prefix", "path": "/api/v1/me/feed-tokens", "route_class": "management"},
    {"match": "prefix", "path": "/api/v1/integration-principals", "route_class": "management"},
    {"match": "prefix", "path": "/api/v1/oauth/clients", "route_class": "management"},
    {
        "match": "prefix",
        "path": "/api/v1/admin/tenants/{tenant_id}/scim-tokens",
        "route_class": "management",
    },
    {"match": "prefix", "path": "/api/v1/admin/mcp-server", "route_class": "management"},
    # Machine/token surfaces (exact public rules above win by precedence).
    {"match": "exact", "path": "/api/v1/fhir/R4/metadata", "route_class": "public"},
    {"match": "prefix", "path": "/api/v1/fhir/R4", "route_class": "machine"},
    {"match": "prefix", "path": "/api/v1/scim/v2", "route_class": "machine"},
    {
        "match": "exact",
        "path": "/api/v1/integrations/{domain}/api/{integration_id}/{path}",
        "route_class": "machine",
    },
    {
        "match": "exact",
        "path": "/api/v1/integrations/{domain}/webhook/{integration_id}",
        "route_class": "machine",
    },
    {
        "match": "exact",
        "path": "/api/v1/documents/{document_id}/download",
        "route_class": "public",
    },
    # Lowest-precedence fail-closed session catch-all (required for root mount).
    {
        "match": "prefix",
        "path": "/api",
        "route_class": "session",
        "catch_all": True,
    },
]


def product_route_rules(spa_build: bool = False) -> list[dict[str, Any]]:
    """Return the health product rule table for the active root shape.

    Canonical semantics (classes, precedence, normalization, bootstrap rules)
    live in the vendored JSON contract; this is only the product declaration.
    """
    root = ROOT_ROUTE_RULE_SPA_BUILD if spa_build else ROOT_ROUTE_RULE_NO_BUILD
    return [dict(root), *(dict(rule) for rule in PRODUCT_ROUTE_RULES)]


class RouteClassesContractError(ValueError):
    """The vendored route-classes contract is missing or malformed."""


class ExtractionError(RuntimeError):
    """Live routes/rules cannot be classified or validated."""


def _matches(path: str, prefix: str) -> bool:
    if prefix == "/":
        return path.startswith("/")
    return path == prefix or path.startswith(prefix + "/")


def common_resource(path: str) -> str | None:
    if any(_matches(path, prefix) for prefix in PRODUCT_SPECIFIC_EXCLUSIONS):
        return None
    for resource, prefixes in COMMON_PREFIXES.items():
        for prefix in prefixes:
            if _matches(path, prefix):
                return resource
    return None


def load_route_classes(path: Path | None = None) -> dict[str, Any]:
    """Load and validate the vendored canonical route-classes contract.

    The canonical file is the single source of classes, bootstrap kinds,
    precedence, normalization flags and bootstrap rules. Validation mirrors
    ``dev/contracts/api-route-classes.schema.json`` exactly (closed values and
    ordering); missing or malformed contract data fails loudly.
    """
    path = ROUTE_CLASSES_CONTRACT if path is None else path
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RouteClassesContractError(f"{path}: missing route-classes contract") from exc
    except OSError as exc:
        raise RouteClassesContractError(f"{path}: cannot read route-classes contract: {exc}") from exc
    try:
        data = json.loads(text)
    except Exception as exc:  # noqa: BLE001 - report the parse failure clearly
        raise RouteClassesContractError(f"{path}: cannot parse JSON: {exc}") from exc

    def fail(message: str) -> None:
        raise RouteClassesContractError(f"{path}: {message}")

    def require_keys(value: Any, expected: set[str], where: str) -> None:
        if not isinstance(value, dict):
            fail(f"{where} must be an object")
        missing = expected - set(value)
        if missing:
            fail(f"{where} missing required field(s) {sorted(missing)}")
        extra = set(value) - expected
        if extra:
            fail(f"{where} has unknown field(s) {sorted(extra)}")

    if not isinstance(data, dict):
        fail("root must be an object")
    required_top = {
        "schema",
        "contract",
        "classes",
        "bootstrap_kinds",
        "precedence",
        "normalization",
        "bootstrap_rules",
        "shell_exempt_metadata",
    }
    missing_top = required_top - set(data)
    if missing_top:
        fail(f"missing required field(s) {sorted(missing_top)}")
    extra_top = set(data) - required_top - {"purpose"}
    if extra_top:
        fail(f"unknown field(s) {sorted(extra_top)}")
    if "purpose" in data and (
        not isinstance(data["purpose"], str) or not data["purpose"].strip()
    ):
        fail("purpose must be a non-empty string")
    if type(data.get("schema")) is not int or data.get("schema") != 2:
        fail("schema must be 2")
    if data.get("contract") != "api-route-classes":
        fail("contract must be 'api-route-classes'")

    expected_classes = ["session", "machine", "management", "public", "bootstrap"]
    if data.get("classes") != expected_classes:
        fail(f"classes must be exactly {expected_classes!r}")
    if data.get("bootstrap_kinds") != ["exchange", "refresh"]:
        fail("bootstrap_kinds must be exactly ['exchange', 'refresh']")
    if data.get("precedence") != ["exact", "prefix", "mount"]:
        fail("precedence must be exactly ['exact', 'prefix', 'mount']")

    normalization = data.get("normalization")
    normalization_keys = {
        "reject_status",
        "encoded_separators",
        "reject_dot_segments",
        "reject_duplicate_slashes",
        "reject_control_characters",
        "reject_nul",
        "trailing_slash",
        "method_varies_class",
        "unknown_method_status",
        "catch_all",
    }
    require_keys(normalization, normalization_keys, "normalization")
    if type(normalization.get("reject_status")) is not int or normalization.get(
        "reject_status"
    ) != 400:
        fail("normalization.reject_status must be 400")
    if normalization.get("encoded_separators") != ["%2f", "%5c"]:
        fail("normalization.encoded_separators must be ['%2f', '%5c']")
    for key in (
        "reject_dot_segments",
        "reject_duplicate_slashes",
        "reject_control_characters",
        "reject_nul",
    ):
        if normalization.get(key) is not True:
            fail(f"normalization.{key} must be true")
    if normalization.get("trailing_slash") != "strip-one-non-root":
        fail("normalization.trailing_slash must be 'strip-one-non-root'")
    if normalization.get("method_varies_class") is not False:
        fail("normalization.method_varies_class must be false")
    if type(normalization.get("unknown_method_status")) is not int or normalization.get(
        "unknown_method_status"
    ) != 405:
        fail("normalization.unknown_method_status must be 405")
    catch_all = normalization.get("catch_all")
    require_keys(catch_all, {"class", "fail_closed_status"}, "normalization.catch_all")
    if catch_all.get("class") != "session":
        fail("normalization.catch_all.class must be 'session'")
    if type(catch_all.get("fail_closed_status")) is not int or catch_all.get(
        "fail_closed_status"
    ) != 401:
        fail("normalization.catch_all.fail_closed_status must be 401")

    bootstrap_rules = data.get("bootstrap_rules")
    require_keys(bootstrap_rules, {"exchange", "refresh"}, "bootstrap_rules")
    exchange = bootstrap_rules["exchange"]
    exchange_keys = {
        "methods",
        "exact_paths",
        "loopback_peer",
        "loopback_host",
        "json_body",
        "origin",
        "session_authority",
        "csrf_exempt",
        "no_store",
        "rate_limited",
    }
    require_keys(exchange, exchange_keys, "bootstrap_rules.exchange")
    if exchange.get("methods") != ["POST"]:
        fail("bootstrap_rules.exchange.methods must be ['POST']")
    if exchange.get("exact_paths") != [
        "/api/v1/auth/desktop/exchange",
        "/api/v1/shell/exchange",
        "/api/v1/me/mcp-clients/exchange",
    ]:
        fail(
            "bootstrap_rules.exchange.exact_paths must be the exact desktop/shell/"
            "mcp-clients exchange routes"
        )
    for field, expected in (
        ("loopback_peer", True),
        ("loopback_host", True),
        ("json_body", True),
        ("origin", "same-origin-loopback-or-absent-non-browser"),
        ("session_authority", False),
        ("csrf_exempt", "code-proof-branch-only"),
        ("no_store", True),
        ("rate_limited", True),
    ):
        value = exchange.get(field)
        wrong = (
            value is not expected
            if isinstance(expected, bool)
            else value != expected
        )
        if wrong:
            fail(f"bootstrap_rules.exchange.{field} must be {expected!r}")
    refresh = bootstrap_rules["refresh"]
    refresh_keys = {
        "methods",
        "exact_paths",
        "credential_sources",
        "body",
        "origin",
        "loopback_host_bound",
        "session_authority",
        "csrf_exempt",
        "no_store",
        "rate_limited",
    }
    require_keys(refresh, refresh_keys, "bootstrap_rules.refresh")
    if refresh.get("methods") != ["POST"]:
        fail("bootstrap_rules.refresh.methods must be ['POST']")
    if refresh.get("exact_paths") != ["/api/v1/auth/refresh"]:
        fail("refresh bootstrap kind is legal only on exact /api/v1/auth/refresh")
    if refresh.get("credential_sources") != ["refresh-cookie", "bearer-refresh-token"]:
        fail(
            "bootstrap_rules.refresh.credential_sources must be "
            "['refresh-cookie', 'bearer-refresh-token']"
        )
    for field, expected in (
        ("body", "ignored"),
        ("origin", "configured-public-base-or-listener-loopback"),
        ("loopback_host_bound", False),
        ("session_authority", False),
        ("csrf_exempt", True),
        ("no_store", True),
        ("rate_limited", True),
    ):
        value = refresh.get(field)
        wrong = (
            value is not expected
            if isinstance(expected, bool)
            else value != expected
        )
        if wrong:
            fail(f"bootstrap_rules.refresh.{field} must be {expected!r}")

    shell_exempt = data.get("shell_exempt_metadata")
    require_keys(
        shell_exempt,
        {"allowed_classes", "meaning"},
        "shell_exempt_metadata",
    )
    if shell_exempt.get("allowed_classes") != ["session"]:
        fail("shell_exempt_metadata.allowed_classes must be ['session']")
    if not isinstance(shell_exempt.get("meaning"), str) or not shell_exempt[
        "meaning"
    ].strip():
        fail("shell_exempt_metadata.meaning must be a non-empty string")
    return data


def _match_predicates():
    """Match kinds the classifier implements (precedence order is read from JSON)."""

    return {
        "exact": lambda path, rule_path: path == rule_path,
        "prefix": lambda path, rule_path: _matches(path, rule_path),
        "mount": lambda path, rule_path: _matches(path, rule_path),
    }


def normalize_route_path(
    raw_path: Any, route_classes: dict[str, Any]
) -> tuple[str | None, str | None]:
    """Normalize one route/request path or reject it before class matching."""
    if not isinstance(raw_path, str) or not raw_path:
        return None, "path must be a non-empty string"
    if not raw_path.startswith("/"):
        return None, "path must start with '/'"
    norm = route_classes["normalization"]
    forms = [raw_path]
    current = raw_path
    for _ in range(4):
        decoded = urllib.parse.unquote(current)
        if decoded == current:
            break
        forms.append(decoded)
        current = decoded
    else:
        return None, "over-encoded path"
    encoded_separators = [str(item).lower() for item in norm["encoded_separators"]]
    for candidate in forms:
        if norm.get("reject_nul") and "\x00" in candidate:
            return None, "NUL byte"
        if norm.get("reject_control_characters") and any(
            ord(ch) < 32 or ord(ch) == 127 for ch in candidate
        ):
            return None, "control character"
        lowered = candidate.lower()
        if any(separator in lowered for separator in encoded_separators):
            return None, "encoded separator"
        if "\\" in candidate:
            return None, "encoded or raw backslash separator"
        if norm.get("reject_duplicate_slashes") and "//" in candidate:
            return None, "duplicate slash"
        if norm.get("reject_dot_segments") and any(
            segment in (".", "..") for segment in candidate.split("/")
        ):
            return None, "dot segment"
    path = raw_path
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return path, None


def _rule_error(rule: Any, canonical: dict[str, Any]) -> str | None:
    if not isinstance(rule, dict):
        return "invalid_rule"
    allowed_fields = {
        "match",
        "path",
        "route_class",
        "bootstrap_kind",
        "catch_all",
        "product_local",
        "static",
        "shell_exempt",
        "opaque",
    }
    if set(rule) - allowed_fields:
        return "invalid_rule"
    if rule.get("match") not in canonical["precedence"]:
        return "invalid_rule"
    raw_path = rule.get("path")
    path, error = normalize_route_path(raw_path, canonical)
    if error or path != raw_path:
        return "normalization"
    route_class = rule.get("route_class")
    if route_class not in canonical["classes"]:
        return "invalid_route_class"
    for boolean_field in (
        "catch_all",
        "product_local",
        "static",
        "shell_exempt",
        "opaque",
    ):
        if boolean_field in rule and not isinstance(rule[boolean_field], bool):
            return "invalid_catch_all" if boolean_field == "catch_all" else "invalid_rule"
    bootstrap_kind = rule.get("bootstrap_kind")
    if bootstrap_kind is not None and not isinstance(bootstrap_kind, str):
        return "invalid_bootstrap_kind"
    catch_all = rule.get("catch_all")
    if catch_all is not None and not isinstance(catch_all, bool):
        return "invalid_catch_all"
    catch_all_class = canonical["normalization"]["catch_all"]["class"]
    if catch_all is True and (
        rule.get("match") != "prefix"
        or path != "/api"
        or route_class != catch_all_class
        or bootstrap_kind is not None
    ):
        return "invalid_catch_all"

    shell_exempt = rule.get("shell_exempt")
    if shell_exempt is not None:
        if not isinstance(shell_exempt, bool):
            return "invalid_rule"
        if shell_exempt:
            allowed = canonical["shell_exempt_metadata"]["allowed_classes"]
            if route_class not in allowed:
                return "invalid_shell_exempt"

    if route_class == "bootstrap":
        if bootstrap_kind not in canonical["bootstrap_kinds"]:
            return "invalid_bootstrap_kind"
        spec = canonical["bootstrap_rules"].get(bootstrap_kind)
        if not isinstance(spec, dict):
            return "invalid_bootstrap_kind"
        if rule.get("match") != "exact" or path not in (spec.get("exact_paths") or []):
            return "invalid_bootstrap_kind"
    elif bootstrap_kind is not None:
        return "invalid_bootstrap_kind"
    return None


def classify_route(
    rules: list[dict[str, Any]],
    method: str,
    raw_path: str,
    canonical: dict[str, Any],
) -> dict[str, Any]:
    """Classify one route path using the closed canonical precedence rules."""
    path, error = normalize_route_path(raw_path, canonical)
    if error:
        return {"error": "normalization", "detail": error}
    upper_method = str(method or "").upper()
    if upper_method not in HTTP_METHODS and upper_method != "*":
        return {
            "error": "unknown_method",
            "status": canonical["normalization"]["unknown_method_status"],
        }

    validated: list[dict[str, Any]] = []
    for rule in rules or []:
        rule_error = _rule_error(rule, canonical)
        if rule_error is not None:
            return {"error": rule_error}
        validated.append(rule)

    predicates = _match_predicates()
    buckets: dict[str, list[tuple[dict[str, Any], str]]] = {
        match: [] for match in canonical["precedence"]
    }
    catch_alls: list[tuple[dict[str, Any], str]] = []
    for rule in validated:
        rule_path = rule["path"]
        if rule.get("catch_all") is True:
            if _matches(path, rule_path):
                catch_alls.append((rule, rule_path))
            continue
        match = rule["match"]
        if predicates[match](path, rule_path):
            buckets[match].append((rule, rule_path))

    def pick(
        candidates: list[tuple[dict[str, Any], str]], longest: bool
    ) -> tuple[dict[str, Any] | None, str | None]:
        if not candidates:
            return None, None
        if longest:
            max_len = max(len(rule_path) for _, rule_path in candidates)
            candidates = [
                (rule, rule_path)
                for rule, rule_path in candidates
                if len(rule_path) == max_len
            ]
        signatures = {
            (rule.get("route_class"), rule.get("bootstrap_kind"))
            for rule, _ in candidates
        }
        if len(signatures) > 1:
            return None, "mixed"
        return candidates[0][0], None

    chosen: dict[str, Any] | None = None
    pick_error: str | None = None
    for match in canonical["precedence"]:
        if match == "mount":
            # Mounts compete with the catch-all by path depth; a deeper mount
            # wins, while the /api catch-all covers unknown API paths (session).
            mount_candidates = buckets.get(match, [])
            mount_len = max((len(item[1]) for item in mount_candidates), default=-1)
            catch_len = max((len(item[1]) for item in catch_alls), default=-1)
            if catch_alls and catch_len >= mount_len:
                chosen, pick_error = pick(catch_alls, longest=True)
            else:
                chosen, pick_error = pick(mount_candidates, longest=True)
            if chosen is not None or pick_error is not None:
                break
            continue
        candidates = buckets.get(match, [])
        if not candidates:
            continue
        chosen, pick_error = pick(candidates, longest=(match != "exact"))
        break
    if pick_error == "mixed":
        return {"error": "mixed"}
    if chosen is None:
        return {"error": "unclassified"}

    route_class = chosen.get("route_class")
    bootstrap_kind = chosen.get("bootstrap_kind")
    if route_class == "bootstrap":
        if bootstrap_kind not in canonical["bootstrap_kinds"]:
            return {"error": "invalid_bootstrap_kind"}
        spec = canonical["bootstrap_rules"].get(bootstrap_kind) or {}
        methods = spec.get("methods") or []
        exact_paths = spec.get("exact_paths") or []
        if upper_method not in methods or path not in exact_paths:
            return {"error": "invalid_bootstrap_kind"}
    result: dict[str, Any] = {
        "route_class": route_class,
        "source": "mount" if chosen.get("match") == "mount" else "router",
        "match": chosen.get("match"),
    }
    if bootstrap_kind is not None:
        result["bootstrap_kind"] = bootstrap_kind
    for key in ("product_local", "static", "shell_exempt"):
        if key in chosen:
            result[key] = chosen[key]
    return result


def validate_product_rules(rules: Any, canonical: dict[str, Any]) -> None:
    """Validate product rules and catch same-specificity class conflicts."""
    if not isinstance(rules, list) or not rules:
        raise ExtractionError("product route rules must be a non-empty list")
    seen: dict[tuple[str, str], tuple[Any, Any]] = {}
    for index, rule in enumerate(rules):
        error = _rule_error(rule, canonical)
        if error is not None:
            raise ExtractionError(f"product rule {index} invalid ({error}): {rule!r}")
        key = (rule["match"], rule["path"])
        signature = (rule.get("route_class"), rule.get("bootstrap_kind"))
        if key in seen and seen[key] != signature:
            raise ExtractionError(
                f"product rule {index}: mixed route class for {rule['match']} {rule['path']}"
            )
        seen[key] = signature
    has_root_mount = any(
        rule.get("match") == "mount" and rule.get("path") == "/" for rule in rules
    )
    if has_root_mount:
        catch_all_class = canonical["normalization"]["catch_all"]["class"]
        if not any(
            rule.get("catch_all") is True
            and rule.get("match") == "prefix"
            and rule.get("path") == "/api"
            and rule.get("route_class") == catch_all_class
            for rule in rules
        ):
            raise ExtractionError(
                "root / mount requires a fail-closed /api catch-all session rule"
            )


def validate_extracted_document(
    document: dict[str, Any],
    route_classes: dict[str, Any],
    rules: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Validate a schema-2 extracted route inventory."""
    findings: list[str] = []
    if not isinstance(document, dict):
        return ["extracted document must be an object"]
    if document.get("schema") != 2:
        findings.append("extracted schema must be 2")
    if not isinstance(document.get("product"), str) or not document.get("product", "").strip():
        findings.append("extracted document needs a product")
    for key in document:
        if key not in ("schema", "product", "generated_by", "routes"):
            findings.append(f"extracted document has unknown field {key!r}")
    routes = document.get("routes")
    if not isinstance(routes, list):
        return findings + ["extracted routes must be a list"]

    classes = set(route_classes["classes"])
    bootstrap_kinds = set(route_classes["bootstrap_kinds"])
    bootstrap_rules = route_classes["bootstrap_rules"]
    shell_exempt_allowed = set(
        route_classes["shell_exempt_metadata"]["allowed_classes"]
    )
    path_classes: dict[str, tuple[str, Any]] = {}
    for index, row in enumerate(routes):
        label = f"extracted routes[{index}]"
        if not isinstance(row, dict):
            findings.append(f"{label}: must be an object")
            continue
        unknown = set(row) - ALLOWED_ROW_FIELDS
        if unknown:
            findings.append(f"{label}: unknown field(s) {sorted(unknown)}")
        raw_path = row.get("path")
        path, norm_error = normalize_route_path(raw_path, route_classes)
        if norm_error:
            findings.append(f"{label}: normalization rejected {raw_path!r}: {norm_error}")
            continue
        route_class = row.get("route_class")
        if route_class not in classes:
            findings.append(
                f"{label}: route_class must be one of {sorted(classes)} (got {route_class!r})"
            )
            continue
        source = row.get("source")
        if source not in ("router", "mount"):
            findings.append(f"{label}: source must be router|mount (got {source!r})")
            continue
        method = row.get("method")
        if source == "router":
            if method not in HTTP_METHODS:
                findings.append(f"{label}: router route needs an HTTP method (got {method!r})")
            for forbidden in ("static", "product_local", "opaque"):
                if forbidden in row:
                    findings.append(f"{label}: {forbidden} is only valid on a mount marker")
        else:
            if not isinstance(row.get("static"), bool):
                findings.append(f"{label}: mount must declare a boolean static flag")
            if method is not None and method != "*":
                findings.append(f"{label}: mount method marker must be '*' when present")
        bootstrap_kind = row.get("bootstrap_kind")
        if route_class == "bootstrap":
            if source != "router":
                findings.append(
                    f"{label}: bootstrap route must use source router (got {source})"
                )
            if bootstrap_kind not in bootstrap_kinds:
                findings.append(
                    f"{label}: bootstrap route needs bootstrap_kind "
                    f"exchange|refresh (got {bootstrap_kind!r})"
                )
            else:
                spec = bootstrap_rules.get(bootstrap_kind) or {}
                methods = spec.get("methods") or []
                exact_paths = spec.get("exact_paths") or []
                if path not in exact_paths or method not in methods:
                    findings.append(
                        f"{label}: {bootstrap_kind} bootstrap kind is legal only on "
                        f"exact {methods} {exact_paths}"
                    )
        elif bootstrap_kind is not None:
            findings.append(f"{label}: bootstrap_kind is only legal on bootstrap routes")
        if row.get("shell_exempt") is True and route_class not in shell_exempt_allowed:
            findings.append(
                f"{label}: shell_exempt is only allowed on "
                f"{sorted(shell_exempt_allowed)} routes (got {route_class})"
            )
        if path in path_classes:
            previous_class, previous_kind = path_classes[path]
            if (previous_class, previous_kind) != (route_class, bootstrap_kind):
                findings.append(
                    f"{label}: mixed route class for {path} "
                    f"({previous_class}/{previous_kind} vs {route_class}/{bootstrap_kind})"
                )
        else:
            path_classes[path] = (route_class, bootstrap_kind)

        if rules is not None:
            result = classify_route(
                rules, method if isinstance(method, str) else "GET", path, route_classes
            )
            result_error = result.get("error")
            if result_error == "normalization":
                findings.append(f"{label}: normalization rejected {path!r}")
            elif result_error == "unclassified":
                findings.append(
                    f"{label}: unclassified route {method or '*'} {path} "
                    "(no product rule resolves it)"
                )
            elif result_error == "mixed":
                findings.append(
                    f"{label}: mixed route classification for {method or '*'} {path}"
                )
            elif result_error == "invalid_bootstrap_kind":
                findings.append(f"{label}: invalid_bootstrap_kind for {path}")
            elif result_error is not None:
                findings.append(f"{label}: {result_error} for {path}")
            else:
                if source == "mount" and result.get("match") != "mount":
                    findings.append(f"{label}: mount source requires a mount rule for {path}")
                elif result.get("source") != source:
                    findings.append(
                        f"{label}: source {source} does not match product rules "
                        f"{result.get('source')} for {path}"
                    )
                if result.get("route_class") != route_class:
                    findings.append(
                        f"{label}: route_class {route_class} does not match product rules "
                        f"{result.get('route_class')} for {path}"
                    )
                elif route_class == "bootstrap" and result.get("bootstrap_kind") != bootstrap_kind:
                    findings.append(
                        f"{label}: bootstrap_kind {bootstrap_kind} does not match product "
                        f"rules {result.get('bootstrap_kind')} for {path}"
                    )
    return findings


def _openapi_style_path(path: str) -> str:
    """Convert Starlette ``{param:converter}`` segments to OpenAPI ``{param}``."""
    return re.sub(r"\{([^{}:]+):[^{}]+\}", r"{\1}", path)


def _join_prefix(prefix: str, child: str) -> str:
    if not prefix:
        return child
    if not child:
        return prefix
    if prefix == "/":
        return "/" + child.lstrip("/")
    return prefix.rstrip("/") + "/" + child.lstrip("/")


def _join_route(prefix: str, path: str) -> str:
    if not prefix:
        return path
    if not path or path == "/":
        return prefix
    return _join_prefix(prefix, path)


def _concrete_mount_routes(route: Any) -> list[Any]:
    """Return inner routes when a mounted app exposes concrete routes."""
    candidates = getattr(route, "routes", None)
    if not isinstance(candidates, (list, tuple)) or not candidates:
        app_obj = getattr(route, "app", None)
        app_routes = getattr(app_obj, "routes", None)
        if isinstance(app_routes, (list, tuple)):
            candidates = app_routes
    if isinstance(candidates, (list, tuple)) and candidates:
        return list(candidates)
    return []


def _walk_routes(routes: list[Any], prefix: str = ""):
    for route in routes:
        node_name = type(route).__name__
        if node_name == "_IncludedRouter":
            context = getattr(route, "include_context", None)
            context_prefix = (getattr(context, "prefix", None) or "") if context else ""
            yield from _walk_routes(
                list(route.original_router.routes), _join_prefix(prefix, context_prefix)
            )
            continue
        if node_name == "Mount":
            route_path = _join_route(prefix, getattr(route, "path", None) or "")
            is_static = _is_static_mount(route)
            inner_routes = [] if is_static else _concrete_mount_routes(route)
            opaque = not bool(inner_routes)
            yield ("mount", _openapi_style_path(route_path), "*", route, opaque)
            if inner_routes:
                yield from _walk_routes(inner_routes, route_path)
            continue
        if node_name in ("APIWebSocketRoute", "WebSocketRoute"):
            # Schema 2 route rows are HTTP methods only; WS is outside it.
            continue
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if path is None or not methods:
            raise ExtractionError(f"cannot classify live route node {node_name!r}")
        for method in sorted(str(item).upper() for item in methods):
            yield (
                "route",
                _openapi_style_path(_join_route(prefix, path)),
                method,
                route,
                False,
            )


def _is_static_mount(route: Any) -> bool:
    app_obj = getattr(route, "app", None)
    return type(app_obj).__name__ == "StaticFiles" or getattr(route, "name", "") == "static"


def _has_root_mount(app_obj: Any) -> bool:
    return any(
        kind == "mount" and path == "/"
        for kind, path, _method, _route, _opaque in _walk_routes(list(app_obj.routes))
    )


def extracted_routes(
    app_obj: Any = None,
    route_classes: dict[str, Any] | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    canonical = route_classes if route_classes is not None else load_route_classes()
    if app_obj is None:
        sys.path.insert(0, str(BACKEND))
        from app.main import app as app_obj
    product_rules = (
        rules
        if rules is not None
        else product_route_rules(spa_build=_has_root_mount(app_obj))
    )
    validate_product_rules(product_rules, canonical)

    schema = app_obj.openapi()
    operations = [
        (path, raw_method, operation)
        for path, methods in schema.get("paths", {}).items()
        for raw_method, operation in methods.items()
        if str(raw_method).upper() in HTTP_METHODS
    ]
    # A duplicated operationId is resolved differently on each FastAPI import
    # (health's multi-method integration proxy), so the artifact would never be
    # byte-stable. Fall back to method+path only for those collisions.
    operation_ids = Counter(
        str(operation.get("operationId"))
        for _path, _method, operation in operations
        if operation.get("operationId")
    )
    openapi_names: dict[tuple[str, str], str] = {}
    for path, raw_method, operation in operations:
        method = raw_method.upper()
        operation_id = operation.get("operationId")
        if operation_id and operation_ids[str(operation_id)] == 1:
            openapi_names[(path, method)] = str(operation_id)
        else:
            openapi_names[(path, method)] = f"{method.lower()}_{path}"

    rows: list[dict[str, Any]] = []
    for kind, path, method, route, opaque in _walk_routes(list(app_obj.routes)):
        if kind == "mount":
            result = classify_route(product_rules, "*", path, canonical)
            if result.get("error"):
                raise ExtractionError(
                    f"mount {path}: {result.get('error')} ({result.get('detail', '')})"
                )
            row: dict[str, Any] = {
                "method": "*",
                "path": path,
                "route_class": result["route_class"],
                "source": "mount",
                "static": bool(result.get("static") or _is_static_mount(route)),
            }
            if opaque:
                row["opaque"] = True
            if result.get("bootstrap_kind"):
                row["bootstrap_kind"] = result["bootstrap_kind"]
            if result.get("product_local"):
                row["product_local"] = True
            rows.append(row)
            continue
        result = classify_route(product_rules, method, path, canonical)
        if result.get("error"):
            raise ExtractionError(
                f"route {method} {path}: {result.get('error')} "
                f"({result.get('detail', '')})"
            )
        name = (
            openapi_names.get((path, method))
            or getattr(route, "name", None)
            or f"{method.lower()}_{path}"
        )
        row = {
            "method": method,
            "path": path,
            "name": str(name),
            "route_class": result["route_class"],
            "source": "router",
        }
        if result.get("bootstrap_kind"):
            row["bootstrap_kind"] = result["bootstrap_kind"]
        if result.get("shell_exempt") is True:
            row["shell_exempt"] = True
        resource = common_resource(path)
        if resource is not None:
            row["common_resource"] = resource
        rows.append(row)

    signatures: dict[tuple[Any, str], tuple[Any, Any]] = {}
    for row in rows:
        key = (row.get("method"), row["path"])
        signature = (row["route_class"], row.get("bootstrap_kind"))
        if key in signatures and signatures[key] != signature:
            raise ExtractionError(f"mixed route class for {key}")
        signatures[key] = signature

    rows.sort(key=lambda row: (row["path"], str(row.get("method", "")), str(row.get("name", ""))))
    return rows


def build_payload(
    app_obj: Any = None,
    route_classes: dict[str, Any] | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    canonical = route_classes if route_classes is not None else load_route_classes()
    if app_obj is None:
        sys.path.insert(0, str(BACKEND))
        from app.main import app as app_obj
    product_rules = (
        rules
        if rules is not None
        else product_route_rules(spa_build=_has_root_mount(app_obj))
    )
    payload = {
        "schema": 2,
        "product": PRODUCT,
        "routes": extracted_routes(
            app_obj=app_obj, route_classes=canonical, rules=product_rules
        ),
    }
    findings = validate_extracted_document(payload, canonical, product_rules)
    if findings:
        raise ExtractionError(
            "extracted artifact failed schema-2 validation: " + "; ".join(findings)
        )
    return payload


def render(
    app_obj: Any = None,
    route_classes: dict[str, Any] | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> str:
    payload = build_payload(app_obj=app_obj, route_classes=route_classes, rules=rules)
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--write",
        action="store_true",
        help="rewrite contracts/api-routes.extracted.json",
    )
    group.add_argument(
        "--check",
        action="store_true",
        help="fail when the live route table differs (default)",
    )
    args = parser.parse_args()

    try:
        rendered = render()
    except (RouteClassesContractError, ExtractionError) as exc:
        print(f"API route extraction failed: {exc}", file=sys.stderr)
        return 2

    if args.write or not ARTIFACT.is_file():
        ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
        ARTIFACT.write_text(rendered, encoding="utf-8")
        print(f"{ARTIFACT.relative_to(REPO_ROOT)} written")
        return 0

    committed = ARTIFACT.read_text(encoding="utf-8")
    if committed == rendered:
        print(f"{ARTIFACT.relative_to(REPO_ROOT)} OK")
        return 0

    diff = "\n".join(
        difflib.unified_diff(
            committed.splitlines(),
            rendered.splitlines(),
            fromfile="api-routes.extracted.json (committed)",
            tofile="live route table",
            lineterm="",
        )
    )
    print("API route extraction drift detected:", file=sys.stderr)
    print(diff, file=sys.stderr)
    print(
        "\nIf this change is deliberate, regenerate the artifact:\n"
        "  python scripts/extract-api-routes.py --write",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
