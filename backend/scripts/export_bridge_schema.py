# ruff: noqa: E501 -- long example/payload literals; the generator stays readable beside them
#!/usr/bin/env python3
"""Export the health-assistant-bridge sub-API schema + cross-SDK fixtures.

Plan 32 ADR-0040 D11 (Phase 6 close): the bridge goes schema-first. This
script EXTRACTS the served API surface from the provider's live route
table, payload models and frame builders — never restates it — and renders
the committed schema artifact (``app/extensions/builtin/
health_assistant_bridge/schema/bridge-api.schema.json``) plus the
cross-SDK fixture wall (``schema/fixtures.json``).

Extraction sources (all live code):
  - ``provider._ROUTES``            → routes, methods, path templates
  - pydantic models the handlers parse / dump → request/response components
  - ``provider.BRIDGE_FEATURES``    → the feature-flag handshake vocabulary
  - ``BridgeError(...)`` literals   → the closed typed error vocabulary
  - ``query_params.get(...)``       → per-route query parameter names
  - ``ai/flow_events*.py`` builders → the SSE stream event vocabulary + frames
  - ``ai/assistance/turns.py``      → SSE transport facts (headers, keep-alive,
                                      the flow_failed error-code classification)

Usage (career's check-openapi.py precedent — regenerate + --check in the
same commit as the change, --check is the CI drift gate):
  uv run python scripts/export_bridge_schema.py --update   # deliberate change
  uv run python scripts/export_bridge_schema.py --check    # CI default

Run from ``backend/`` (needs the app import path, no database).
"""

from __future__ import annotations

import argparse
import ast
import copy
import difflib
import importlib
import inspect
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_DIR = REPO_ROOT / "app" / "extensions" / "builtin" / "health_assistant_bridge"
SCHEMA_DIR = BRIDGE_DIR / "schema"
SCHEMA_FILE = SCHEMA_DIR / "bridge-api.schema.json"
FIXTURES_FILE = SCHEMA_DIR / "fixtures.json"
OPENAPI_FILE = SCHEMA_DIR / "openapi.json"
CONFORMANCE_MATRIX_FILE = SCHEMA_DIR / "conformance-matrix.json"

#: Monotone wire-schema revision. Bumped only when a breaking shape change
#: would otherwise be invisible to a client that keys off ``schemaVersion``.
#: ``schemaVersion`` is derived from this value (and the version block), never
#: authored independently.
SCHEMA_REVISION = 1

sys.path.insert(0, str(REPO_ROOT))


# ---------------------------------------------------------------------------
# Extraction helpers
# ---------------------------------------------------------------------------


def _load_provider():
    from app.extensions.builtin.health_assistant_bridge import provider as mod

    return mod


def _route_entries(routes):
    """Reflect ``_ROUTES`` into (method, template, pattern, handler, params)."""
    out = []
    for method, pattern, handler_name in routes:
        if isinstance(pattern, str):
            template, params = pattern, []
        else:
            raw = pattern.pattern
            params = list(pattern.groupindex.keys())
            template = re.sub(r"\(\?P<(\w+)>[^)]*\)", r"{\1}", raw)
            template = template.removeprefix("^").removesuffix("$")
        out.append(
            (
                method,
                template,
                raw if not isinstance(pattern, str) else pattern,
                handler_name,
                params,
            )
        )
    return out


def _pydantic_models():
    """The pydantic payload models, by name, from their real homes."""
    from pydantic import BaseModel

    from app.ai.schemas.nlp import MappedMetric, MapResponsePayload, MetricMappingRequest
    from app.extensions.builtin.health_assistant_bridge.provider import (
        ClientExaminationRecord,
        ClientRecord,
        MapRequestPayload,
        SyncPayload,
    )
    from app.schemas.allergy import AllergyIntoleranceCreate, AllergyIntoleranceUpdate
    from app.schemas.clinical_event import (
        ClinicalEventCreate,
        ClinicalEventOccurrenceCreate,
        ClinicalEventUpdate,
    )
    from app.schemas.dose_event import DoseEventCreate
    from app.schemas.examination import ExaminationCreate
    from app.schemas.medication import MedicationRecordCreate, MedicationRecordUpdate
    from app.schemas.vaccine import PatientImmunizationCreate, PatientImmunizationUpdate

    models = {
        MapRequestPayload,
        MetricMappingRequest,
        MapResponsePayload,
        MappedMetric,
        SyncPayload,
        ClientRecord,
        ClientExaminationRecord,
        MedicationRecordCreate,
        MedicationRecordUpdate,
        DoseEventCreate,
        AllergyIntoleranceCreate,
        AllergyIntoleranceUpdate,
        PatientImmunizationCreate,
        PatientImmunizationUpdate,
        ClinicalEventCreate,
        ClinicalEventUpdate,
        ClinicalEventOccurrenceCreate,
        ExaminationCreate,
    }
    assert all(issubclass(m, BaseModel) for m in models)
    return {m.__name__: m for m in sorted(models, key=lambda m: m.__name__)}


def _handler_model_bindings(provider_cls):
    """AST-bind each handler to the pydantic models it parses.

    Walks every ``_``-prefixed method of the provider class, resolves
    ``Model(**payload)`` call names against the module globals and the
    handler's own function-level imports, and keeps the names that are
    pydantic models. The binding is derived, never declared.
    """
    import pydantic

    src = inspect.getsourcefile(provider_cls)
    tree = ast.parse(Path(src).read_text())
    module_models = {
        name
        for name, obj in vars(_load_provider()).items()
        if isinstance(obj, type) and issubclass(obj, pydantic.BaseModel)
    }
    bindings: dict[str, set[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for fn in node.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            local = set(module_models)
            for sub in ast.walk(fn):
                if isinstance(sub, ast.ImportFrom):
                    for alias in sub.names:
                        try:
                            mod = importlib.import_module(sub.module)
                            obj = getattr(mod, alias.name)
                            if isinstance(obj, type) and issubclass(obj, pydantic.BaseModel):
                                local.add(alias.asname or alias.name)
                        except (ImportError, AttributeError):
                            pass
            found = set()
            for sub in ast.walk(fn):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Name)
                    and sub.func.id in local
                ):
                    found.add(sub.func.id)
            if found:
                bindings[fn.name] = found
    return bindings


def _extracted_components():
    """Render the pydantic models as flat components. Nested ``$defs`` (enum /
    sub-model vocabulary the models reference) are hoisted into top-level
    components — transitively, so every ``#/components/...`` ref resolves."""
    extracted = {}
    pending = []
    for name, model in _pydantic_models().items():
        schema = model.model_json_schema(ref_template="#/components/{model}")
        schema.pop("title", None)
        schema["x-extracted"] = True
        extracted[name] = schema
        pending.append(schema)
    while pending:
        schema = pending.pop()
        for defname, defschema in schema.pop("$defs", {}).items():
            defschema.pop("title", None)
            if defname in extracted:
                prior = {
                    k: v for k, v in extracted[defname].items() if k not in ("x-extracted", "$defs")
                }
                if prior != defschema:
                    raise AssertionError(f"nested schema name collision: {defname}")
                continue
            extracted[defname] = defschema
            pending.append(defschema)
    return extracted


def _handler_query_params(provider_cls):
    """Extract per-handler query parameter NAMES from ``.get("name"...)``."""
    src = inspect.getsourcefile(provider_cls)
    tree = ast.parse(Path(src).read_text())
    out: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for fn in node.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            qp_aliases = set()
            for sub in ast.walk(fn):
                if (
                    isinstance(sub, ast.Assign)
                    and isinstance(sub.value, ast.Attribute)
                    and sub.value.attr == "query_params"
                    and isinstance(sub.value.value, ast.Name)
                    and sub.value.value.id == "request"
                ):
                    qp_aliases |= {t.id for t in sub.targets if isinstance(t, ast.Name)}
            names = []
            for sub in ast.walk(fn):
                if not (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "get"
                    and sub.args
                    and isinstance(sub.args[0], ast.Constant)
                    and isinstance(sub.args[0].value, str)
                ):
                    continue
                target = sub.func.value
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "query_params"
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "request"
                ) or (isinstance(target, ast.Name) and target.id in qp_aliases):
                    names.append(sub.args[0].value)
            if names:
                out[fn.name] = sorted(set(names))
    return out


def _bridge_error_vocabulary(provider_cls):
    """The live ``BridgeError(status, code, ...)`` vocabulary from the AST."""
    src = inspect.getsourcefile(provider_cls)
    tree = ast.parse(Path(src).read_text())
    codes: dict[str, list[int]] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "BridgeError"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[1], ast.Constant)
        ):
            status, code = node.args[0].value, node.args[1].value
            codes.setdefault(code, [])
            if status not in codes[code]:
                codes[code].append(status)
    # Proxy-enforced codes (no provider BridgeError site): the BRG-011 replay
    # guard in integration_api_proxy answers 401 `replay`, and the instance
    # resolution answers 404 (deleted) / 403 (disabled) `integration_revoked`
    # so the client can tell a genuine revocation from a generic 401/404.
    for code, statuses in {"replay": [401], "integration_revoked": [403, 404]}.items():
        codes.setdefault(code, [])
        for status in statuses:
            if status not in codes[code]:
                codes[code].append(status)
    return {code: sorted(statuses) for code, statuses in sorted(codes.items())}


# ---------------------------------------------------------------------------
# Authored components (dict-builder-backed shapes; coverage-gated by route
# assembly — every route must resolve, every entry must be routed)
# ---------------------------------------------------------------------------


def _obj(properties, required=None, description=None, example=None):
    out = {"type": "object", "properties": properties}
    if required:
        out["required"] = required
    if description:
        out["description"] = description
    if example is not None:
        out["examples"] = [example]
    return out


def _open(description=None):
    out = {"type": "object"}
    if description:
        out["description"] = description
    return out


def _arr(items, description=None):
    out = {"type": "array", "items": items}
    if description:
        out["description"] = description
    return out


def _s(description=None):
    out = {"type": "string"}
    if description:
        out["description"] = description
    return out


def _nullable(schema):
    if "$ref" in schema:
        return {"anyOf": [schema, {"type": "null"}]}
    out = dict(schema)
    out["type"] = [out["type"], "null"] if isinstance(out["type"], str) else out["type"]
    return out


def _authored_components(extracted):
    """The wire shapes the provider builds inline (dict builders / literals).

    Authored once from the handler sources, then pinned by the fixture wall
    and re-reviewed on every generator --check failure (a route/model change
    fails CI until this table and the examples are consciously updated).
    """
    ex = extracted

    def merge_create(model_name):
        """Bridge create-request shape: the extracted schema plus the
        idempotency aliases, with the server-injected patient_id removed."""
        base = copy.deepcopy(ex[model_name])
        props = base.get("properties", {})
        props.pop("patient_id", None)
        props.pop("external_id", None)
        base["required"] = [
            r for r in base.get("required", []) if r not in ("patient_id", "external_id")
        ]
        props["id"] = _s(
            "Idempotency key — persisted as external_id; a retry with the same id never duplicates"
        )
        props["client_request_id"] = _s("Alias of id")
        base["properties"] = props
        base["description"] = (
            f"{model_name} as the bridge accepts it (id/client_request_id aliased to external_id; patient_id pinned server-side to the bound patient)"
        )
        base["x-extracted"] = "app.schemas base + bridge idempotency envelope"
        return base

    c: dict[str, dict] = {}

    # --- status handshake -------------------------------------------------
    c["BridgeStatus"] = _obj(
        {
            "status": _s(),
            "server_time": _nullable(
                {
                    "type": "integer",
                    "description": "Epoch seconds; lets a skewed client resync before signing (replay window ±5 min)",
                }
            ),
            "integration_id": _nullable(_s()),
            "last_synced_at": _nullable(_s("ISO 8601")),
            "cursor": _nullable(_s()),
            "latest_sdks": _nullable(
                _obj(
                    {"python": _s(), "ts": _s(), "kotlin": _s()},
                    description="Served from the bridge manifest's sdks block; empty object when absent",
                )
            ),
            "frontend_base_url": _nullable(_s()),
            "server_version": _nullable(_s()),
            "bridge_features": _arr(
                _s(), "Closed feature-flag vocabulary — see top-level handshake.featureFlags"
            ),
            "surface_flags": {
                "anyOf": [
                    _arr(
                        _s(),
                        "Operator kill-switch surfaces currently enabled; absent on older servers",
                    ),
                    {"type": "null"},
                ],
                "description": "Runtime values of the per-route kill-switches (timeline, search, summary, share_links, grants, catalog, cgm_analytics). Absent means 'not reported' — probe the route and treat 404 feature_disabled as off.",
            },
        },
        required=["status"],
        example={
            "status": "active",
            "integration_id": "6f1a2b3c-4d5e-4f60-a7b8-c9d0e1f2a3b4",
            "last_synced_at": "2026-10-16T09:24:00+00:00",
            "cursor": "2026-10-16T09:24:00+00:00",
            "latest_sdks": {"python": "1.4.0", "ts": "1.4.0", "kotlin": "0.6.0"},
            "frontend_base_url": "http://localhost:3000",
            "server_version": "1.7.0",
            "bridge_features": [
                "exam_enrichment",
                "ai_assistant",
                "ai_streaming",
                "device_catalog",
                "cgm_analytics",
            ],
            "surface_flags": [
                "timeline",
                "search",
                "summary",
                "share_links",
                "grants",
                "catalog",
                "cgm_analytics",
            ],
        },
    )
    c["UnsignedStatus"] = _obj(
        {"status": _s(), "server_time": {"type": "integer", "description": "Epoch seconds"}},
        required=["status", "server_time"],
        description="The tokenless liveness probe answer (pre-pairing; leaks nothing else)",
        example={"status": "active", "server_time": 1794936000},
    )

    # --- signed official catalog + device catalog (ADR-0089 §6) ----------
    c["CatalogCompat"] = _obj(
        {
            "apiVersion": _nullable(_s()),
            "kindVersion": _nullable({"type": "integer"}),
            "kind": _nullable(_s()),
        },
        required=["apiVersion", "kindVersion", "kind"],
        description="Compatibility metadata bound to the bundled manifest, never catalog-supplied copy",
        example={"apiVersion": "extension/v1", "kindVersion": 1, "kind": "connector"},
    )
    c["CatalogDisplay"] = _obj(
        {
            "title": _s("Plain text"),
            "summary": _s("Plain text"),
            "description": _nullable(_s("Plain text")),
            "changelog": _nullable(_s("Plain text")),
            "locales": _open("Localized plain-text display strings keyed by locale tag"),
        },
        required=["title", "summary", "description", "changelog", "locales"],
        description="Display metadata rendered as plain text (never HTML/Markdown)",
        example={
            "title": "Withings",
            "summary": "Sync Withings health data.",
            "description": "Body scale and sleep/activity data from Withings.",
            "changelog": None,
            "locales": {},
        },
    )
    c["CatalogLink"] = _obj(
        {"kind": _s("Closed link kind"), "url": _s("Allowlisted URL")},
        required=["kind", "url"],
        example={"kind": "docs", "url": "https://health-assistant.io/docs/integrations/withings"},
    )
    c["CatalogIntegration"] = _obj(
        {
            "id": _s(),
            "version": _nullable(_s()),
            "tier": _nullable(_s("Official | null for planned/revoked/incompatible entries")),
            "officialBundled": {"type": "boolean"},
            "availability": {"type": "string", "enum": ["bundled", "planned"]},
            "manifestDigest": _nullable(_s("sha256 hex of the bundled manifest bytes")),
            "capabilities": _arr(_s()),
            "dataClasses": _arr(_s()),
            "compat": {"$ref": "#/components/CatalogCompat"},
            "categories": _arr(_s()),
            "display": {"$ref": "#/components/CatalogDisplay"},
            "icon": _nullable(_s("Bundled asset id, never a URL")),
            "screenshots": _arr(_s("Bundled asset id, never a URL")),
            "docs": _nullable(_s("Same-origin docs route")),
            "links": _arr({"$ref": "#/components/CatalogLink"}),
            "updateMode": _s("bundled-with-core"),
            "installed": {"type": "boolean"},
            "enabled": {"type": "boolean"},
            "updateAvailable": {"type": "boolean"},
            "requiresCoreUpgrade": {"type": "boolean"},
            "incompatible": {"type": "boolean"},
            "revoked": {"type": "boolean"},
            "reasonKey": _nullable(_s("Typed message key; never remote display text")),
        },
        required=[
            "id",
            "version",
            "tier",
            "officialBundled",
            "availability",
            "manifestDigest",
            "capabilities",
            "dataClasses",
            "compat",
            "categories",
            "display",
            "icon",
            "screenshots",
            "docs",
            "links",
            "updateMode",
            "installed",
            "enabled",
            "updateAvailable",
            "requiresCoreUpgrade",
            "incompatible",
            "revoked",
            "reasonKey",
        ],
        description="One catalog entry with bundled-manifest permission truth and caller-scoped install state",
        example={
            "id": "withings",
            "version": "1.1.0",
            "tier": "Official",
            "officialBundled": True,
            "availability": "bundled",
            "manifestDigest": "0" * 64,
            "capabilities": ["sync", "secrets"],
            "dataClasses": ["observation", "sleep"],
            "compat": {"apiVersion": "extension/v1", "kindVersion": 1, "kind": "connector"},
            "categories": ["wearables", "health"],
            "display": {
                "title": "Withings",
                "summary": "Sync Withings health data.",
                "description": None,
                "changelog": None,
                "locales": {},
            },
            "icon": "withings",
            "screenshots": [],
            "docs": "/api/v1/integrations/withings/documentation",
            "links": [],
            "updateMode": "bundled-with-core",
            "installed": True,
            "enabled": True,
            "updateAvailable": False,
            "requiresCoreUpgrade": False,
            "incompatible": False,
            "revoked": False,
            "reasonKey": None,
        },
    )
    c["CatalogDeviceRoute"] = _obj(
        {
            "platform": _s("android | ios"),
            "kind": _s("health_connect | cloud | gadgetbridge | apple_export | healthkit"),
            "status": _s("supported | via_relay | planned | no_public_api"),
            "integrationId": _nullable(_s("Catalog entry id (cloud routes)")),
        },
        required=["platform", "kind", "status"],
        example={"platform": "android", "kind": "health_connect", "status": "supported"},
    )
    c["CatalogCompanionApp"] = _obj(
        {"packageId": _s(), "storeUrl": _s("https store URL")},
        required=["packageId", "storeUrl"],
        example={
            "packageId": "com.sec.android.app.shealth",
            "storeUrl": "https://play.google.com/store/apps/details?id=com.sec.android.app.shealth",
        },
    )
    c["CatalogCompanionApps"] = _obj(
        {
            "android": _nullable({"$ref": "#/components/CatalogCompanionApp"}),
            "ios": _nullable({"$ref": "#/components/CatalogCompanionApp"}),
        },
        description="Typed companion-app entries keyed by platform",
        example={
            "android": {
                "packageId": "com.sec.android.app.shealth",
                "storeUrl": "https://play.google.com/store/apps/details?id=com.sec.android.app.shealth",
            }
        },
    )
    c["CatalogDevice"] = _obj(
        {
            "id": _s(),
            "vendor": _s(),
            "model": _s(),
            "category": _s(),
            "aliases": _arr(_s()),
            "availability": _s("available | planned"),
            "routes": _arr({"$ref": "#/components/CatalogDeviceRoute"}),
            "companionApps": _nullable({"$ref": "#/components/CatalogCompanionApps"}),
            "icon": _nullable(_s("Bundled asset id")),
            "notes": _nullable(_s("Plain text")),
        },
        required=["id", "vendor", "model", "category", "aliases", "availability", "routes"],
        example={
            "id": "galaxy-watch",
            "vendor": "samsung",
            "model": "Samsung Galaxy Watch",
            "category": "wearables",
            "aliases": ["Galaxy Watch"],
            "availability": "available",
            "routes": [{"platform": "android", "kind": "health_connect", "status": "via_relay"}],
            "companionApps": {
                "android": {
                    "packageId": "com.sec.android.app.shealth",
                    "storeUrl": "https://play.google.com/store/apps/details?id=com.sec.android.app.shealth",
                }
            },
            "notes": "Health Connect relay via Samsung Health.",
        },
    )
    c["DeviceCatalog"] = _obj(
        {
            "schemaVersion": {"type": "integer"},
            "devices": _arr({"$ref": "#/components/CatalogDevice"}),
        },
        required=["schemaVersion", "devices"],
        description="The embedded device catalog (same shape as the web catalog)",
        example={
            "schemaVersion": 1,
            "devices": [c.get("CatalogDevice", {}).get("examples", [{}])[0]],
        },
    )
    c["CatalogInstalledIntegration"] = _obj(
        {
            "integrationId": _s("Catalog entry id (provider domain with underscores → hyphens)"),
            "enabled": {"type": "boolean"},
            "status": _s("Instance status (ACTIVE | PENDING | ERROR)"),
        },
        required=["integrationId", "enabled", "status"],
        example={"integrationId": "withings", "enabled": True, "status": "ACTIVE"},
    )
    c["CatalogResponse"] = _obj(
        {
            "schemaVersion": {"type": "integer"},
            "feature": {"type": "string", "enum": ["device_catalog"]},
            "catalogVersion": _s(),
            "catalogDigest": _s("sha256:<hex> of the verified signed catalog object"),
            "catalogEtag": _s("sha256:<hex> of the canonical response minus catalogEtag"),
            "generatedAt": _s("ISO 8601 UTC"),
            "integrations": _arr({"$ref": "#/components/CatalogIntegration"}),
            "devices": {"$ref": "#/components/DeviceCatalog"},
            "installed": _arr({"$ref": "#/components/CatalogInstalledIntegration"}),
        },
        required=[
            "schemaVersion",
            "feature",
            "catalogVersion",
            "catalogDigest",
            "catalogEtag",
            "generatedAt",
            "integrations",
            "devices",
            "installed",
        ],
        description=(
            "Signed GET /catalog answer (ADR-0089 §6), flattened: verified official "
            "catalog + embedded device catalog + the bridge integration's "
            "(user_id, patient_id) installed overlay. Never tenant config, credentials, "
            "other patients or PHI; unknown response fields are ignored by clients."
        ),
        example={
            "schemaVersion": 1,
            "feature": "device_catalog",
            "catalogVersion": "2026-12-19.1",
            "catalogDigest": "sha256:" + "1" * 64,
            "catalogEtag": "sha256:" + "2" * 64,
            "generatedAt": "2026-12-19T00:00:00Z",
            "integrations": [
                {
                    "id": "withings",
                    "version": "1.1.0",
                    "tier": "Official",
                    "officialBundled": True,
                    "availability": "bundled",
                    "manifestDigest": "0" * 64,
                    "capabilities": ["sync", "secrets"],
                    "dataClasses": ["observation", "sleep"],
                    "compat": {
                        "apiVersion": "extension/v1",
                        "kindVersion": 1,
                        "kind": "connector",
                    },
                    "categories": ["wearables", "health"],
                    "display": {
                        "title": "Withings",
                        "summary": "Sync Withings health data.",
                        "description": None,
                        "changelog": None,
                        "locales": {},
                    },
                    "icon": "withings",
                    "screenshots": [],
                    "docs": "/api/v1/integrations/withings/documentation",
                    "links": [],
                    "updateMode": "bundled-with-core",
                    "installed": True,
                    "enabled": True,
                    "updateAvailable": False,
                    "requiresCoreUpgrade": False,
                    "incompatible": False,
                    "revoked": False,
                    "reasonKey": None,
                }
            ],
            "devices": {
                "schemaVersion": 1,
                "devices": [
                    {
                        "id": "galaxy-watch",
                        "vendor": "samsung",
                        "model": "Samsung Galaxy Watch",
                        "category": "wearables",
                        "aliases": ["Galaxy Watch"],
                        "availability": "available",
                        "routes": [
                            {
                                "platform": "android",
                                "kind": "health_connect",
                                "status": "via_relay",
                            }
                        ],
                    }
                ],
            },
            "installed": [{"integrationId": "withings", "enabled": True, "status": "ACTIVE"}],
        },
    )

    # --- CGM summary analytics (signed GET /analytics/cgm) ---------------
    agp_bins = []
    gap_bins = {8, 9, 10, 11}
    for index in range(48):
        start_minute = index * 30
        end_minute = start_minute + 30
        if index in gap_bins:
            agp_bins.append(
                {
                    "startMinute": start_minute,
                    "endMinute": end_minute,
                    "count": 0,
                    "p10": None,
                    "p25": None,
                    "p50": None,
                    "p75": None,
                    "p90": None,
                    "mean": None,
                }
            )
            continue
        base = 112.0 + (index % 12) * 3.5
        agp_bins.append(
            {
                "startMinute": start_minute,
                "endMinute": end_minute,
                "count": 84,
                "p10": round(base - 26.0, 1),
                "p25": round(base - 13.0, 1),
                "p50": round(base, 1),
                "p75": round(base + 14.0, 1),
                "p90": round(base + 31.0, 1),
                "mean": round(base + 1.5, 1),
            }
        )

    c["CGMWindow"] = _obj(
        {
            "start": _s("ISO 8601 UTC window start"),
            "end": _s("ISO 8601 UTC window end"),
            "days": {"type": "integer"},
            "timezone": _s("IANA timezone used for AGP binning"),
        },
        required=["start", "end", "days", "timezone"],
        example={
            "start": "2026-12-01T00:00:00Z",
            "end": "2026-12-15T00:00:00Z",
            "days": 14,
            "timezone": "UTC",
        },
    )
    c["CGMThresholds"] = _obj(
        {
            "veryLow": {"type": "number"},
            "low": {"type": "number"},
            "high": {"type": "number"},
            "veryHigh": {"type": "number"},
            "unit": _s("Canonical glucose unit (mg/dL)"),
        },
        required=["veryLow", "low", "high", "veryHigh", "unit"],
        example={
            "veryLow": 54.0,
            "low": 70.0,
            "high": 180.0,
            "veryHigh": 250.0,
            "unit": "mg/dL",
        },
    )
    c["CGMSource"] = _obj(
        {
            "biomarkerCodes": _arr(_s(), "Resolved LOINC codes"),
            "biomarkerSlugs": _arr(_s(), "Resolved biomarker slugs"),
            "readings": {"type": "integer"},
            "skippedReadings": {"type": "integer"},
            "firstReadingAt": _nullable(_s("ISO 8601 UTC")),
            "lastReadingAt": _nullable(_s("ISO 8601 UTC")),
        },
        required=[
            "biomarkerCodes",
            "biomarkerSlugs",
            "readings",
            "skippedReadings",
            "firstReadingAt",
            "lastReadingAt",
        ],
        example={
            "biomarkerCodes": ["2339-0"],
            "biomarkerSlugs": ["glucose"],
            "readings": 3696,
            "skippedReadings": 4,
            "firstReadingAt": "2026-12-01T00:00:00Z",
            "lastReadingAt": "2026-12-14T23:55:00Z",
        },
    )
    c["CGMMetricGmi"] = _obj(
        {
            "percent": {"type": "number"},
            "reliable": {"type": "boolean"},
            "days": {"type": "integer"},
            "formula": _s("Estimate formula, never a lab HbA1c"),
        },
        required=["percent", "reliable", "days", "formula"],
        example={
            "percent": 6.62,
            "reliable": True,
            "days": 14,
            "formula": "3.31 + 0.02392 * mean_mg_dl",
        },
    )
    c["CGMPercentMinutes"] = _obj(
        {"percent": {"type": "number"}, "minutesPerDay": {"type": "number"}},
        required=["percent", "minutesPerDay"],
        example={"percent": 72.5, "minutesPerDay": 1044.0},
    )
    c["CGMThresholdPercentMinutes"] = _obj(
        {
            "threshold": {"type": "number"},
            "percent": {"type": "number"},
            "minutesPerDay": {"type": "number"},
        },
        required=["threshold", "percent", "minutesPerDay"],
        example={"threshold": 70.0, "percent": 5.4, "minutesPerDay": 77.76},
    )
    c["CGMBurdenEntry"] = _obj(
        {
            "percent": {"type": "number"},
            "minutesPerDay": {"type": "number"},
            "episodes": {"type": "integer"},
        },
        required=["percent", "minutesPerDay", "episodes"],
        example={"percent": 5.4, "minutesPerDay": 77.76, "episodes": 9},
    )
    c["CGMHypoBurden"] = _obj(
        {
            "below54": {"$ref": "#/components/CGMBurdenEntry"},
            "below70": {"$ref": "#/components/CGMBurdenEntry"},
        },
        required=["below54", "below70"],
        example={
            "below54": {"percent": 1.2, "minutesPerDay": 17.28, "episodes": 3},
            "below70": {"percent": 5.4, "minutesPerDay": 77.76, "episodes": 9},
        },
    )
    c["CGMHyperBurden"] = _obj(
        {
            "above180": {"$ref": "#/components/CGMBurdenEntry"},
            "above250": {"$ref": "#/components/CGMBurdenEntry"},
        },
        required=["above180", "above250"],
        example={
            "above180": {"percent": 22.1, "minutesPerDay": 318.24, "episodes": 11},
            "above250": {"percent": 4.8, "minutesPerDay": 69.12, "episodes": 4},
        },
    )
    c["CGMBurden"] = _obj(
        {
            "hypo": {"$ref": "#/components/CGMHypoBurden"},
            "hyper": {"$ref": "#/components/CGMHyperBurden"},
        },
        required=["hypo", "hyper"],
        description="Hypo/hyper burden episodes use the configured thresholds even when labels keep consensus keys",
        example={
            "hypo": {
                "below54": {"percent": 1.2, "minutesPerDay": 17.28, "episodes": 3},
                "below70": {"percent": 5.4, "minutesPerDay": 77.76, "episodes": 9},
            },
            "hyper": {
                "above180": {"percent": 22.1, "minutesPerDay": 318.24, "episodes": 11},
                "above250": {"percent": 4.8, "minutesPerDay": 69.12, "episodes": 4},
            },
        },
    )
    c["CGMTimeBelowRange"] = _obj(
        {
            "veryLow": {"$ref": "#/components/CGMThresholdPercentMinutes"},
            "low": {"$ref": "#/components/CGMThresholdPercentMinutes"},
        },
        required=["veryLow", "low"],
        example={
            "veryLow": {"threshold": 54.0, "percent": 1.2, "minutesPerDay": 17.28},
            "low": {"threshold": 70.0, "percent": 5.4, "minutesPerDay": 77.76},
        },
    )
    c["CGMTimeAboveRange"] = _obj(
        {
            "high": {"$ref": "#/components/CGMThresholdPercentMinutes"},
            "veryHigh": {"$ref": "#/components/CGMThresholdPercentMinutes"},
        },
        required=["high", "veryHigh"],
        example={
            "high": {"threshold": 180.0, "percent": 22.1, "minutesPerDay": 318.24},
            "veryHigh": {"threshold": 250.0, "percent": 4.8, "minutesPerDay": 69.12},
        },
    )
    c["CGMMetrics"] = _obj(
        {
            "meanGlucose": {"type": "number"},
            "gmi": {"$ref": "#/components/CGMMetricGmi"},
            "timeInRange": {"$ref": "#/components/CGMPercentMinutes"},
            "timeBelowRange": {"$ref": "#/components/CGMTimeBelowRange"},
            "timeAboveRange": {"$ref": "#/components/CGMTimeAboveRange"},
            "burden": {"$ref": "#/components/CGMBurden"},
            "standardDeviation": _nullable({"type": "number"}),
            "coefficientOfVariationPercent": _nullable({"type": "number"}),
        },
        required=[
            "meanGlucose",
            "standardDeviation",
            "coefficientOfVariationPercent",
            "gmi",
            "timeInRange",
            "timeBelowRange",
            "timeAboveRange",
            "burden",
        ],
        description="Null when the window has no valid glucose readings; SD/CV are null for a single reading",
        example={
            "meanGlucose": 138.4,
            "standardDeviation": 42.7,
            "coefficientOfVariationPercent": 30.9,
            "gmi": {
                "percent": 6.62,
                "reliable": True,
                "days": 14,
                "formula": "3.31 + 0.02392 * mean_mg_dl",
            },
            "timeInRange": {"percent": 72.5, "minutesPerDay": 1044.0},
            "timeBelowRange": {
                "veryLow": {"threshold": 54.0, "percent": 1.2, "minutesPerDay": 17.28},
                "low": {"threshold": 70.0, "percent": 5.4, "minutesPerDay": 77.76},
            },
            "timeAboveRange": {
                "high": {"threshold": 180.0, "percent": 22.1, "minutesPerDay": 318.24},
                "veryHigh": {"threshold": 250.0, "percent": 4.8, "minutesPerDay": 69.12},
            },
            "burden": {
                "hypo": {
                    "below54": {"percent": 1.2, "minutesPerDay": 17.28, "episodes": 3},
                    "below70": {"percent": 5.4, "minutesPerDay": 77.76, "episodes": 9},
                },
                "hyper": {
                    "above180": {"percent": 22.1, "minutesPerDay": 318.24, "episodes": 11},
                    "above250": {"percent": 4.8, "minutesPerDay": 69.12, "episodes": 4},
                },
            },
        },
    )
    c["CGMAGPBin"] = _obj(
        {
            "startMinute": {"type": "integer"},
            "endMinute": {"type": "integer"},
            "count": {"type": "integer"},
            "p10": _nullable({"type": "number"}),
            "p25": _nullable({"type": "number"}),
            "p50": _nullable({"type": "number"}),
            "p75": _nullable({"type": "number"}),
            "p90": _nullable({"type": "number"}),
            "mean": _nullable({"type": "number"}),
        },
        required=[
            "startMinute",
            "endMinute",
            "count",
            "p10",
            "p25",
            "p50",
            "p75",
            "p90",
            "mean",
        ],
        description="One 30-minute modal-day bin; percentile/mean fields are null when count is 0",
        example=agp_bins[0],
    )
    c["CGMAGP"] = _obj(
        {
            "available": {"type": "boolean"},
            "minimumDays": {"type": "integer"},
            "minimumCoveragePercent": {"type": "number"},
            "daysWithData": {"type": "integer"},
            "coveragePercent": {"type": "number"},
            "bins": _arr({"$ref": "#/components/CGMAGPBin"}, "Always 48 bins"),
            "reason": _nullable(
                {
                    "type": "string",
                    "enum": ["insufficient_days", "insufficient_coverage", "no_data"],
                }
            ),
        },
        required=[
            "available",
            "reason",
            "minimumDays",
            "minimumCoveragePercent",
            "daysWithData",
            "coveragePercent",
            "bins",
        ],
        example={
            "available": True,
            "reason": None,
            "minimumDays": 5,
            "minimumCoveragePercent": 70.0,
            "daysWithData": 14,
            "coveragePercent": 91.7,
            "bins": agp_bins,
        },
    )
    c["CGMQuality"] = _obj(
        {
            "readings": {"type": "integer"},
            "skippedReadings": {"type": "integer"},
            "daysWithData": {"type": "integer"},
            "daysInWindow": {"type": "integer"},
            "coveragePercent": {"type": "number"},
            "timezone": _s(),
            "firstReadingAt": _nullable(_s("ISO 8601 UTC")),
            "lastReadingAt": _nullable(_s("ISO 8601 UTC")),
        },
        required=[
            "readings",
            "skippedReadings",
            "daysWithData",
            "daysInWindow",
            "coveragePercent",
            "firstReadingAt",
            "lastReadingAt",
            "timezone",
        ],
        example={
            "readings": 3696,
            "skippedReadings": 4,
            "daysWithData": 14,
            "daysInWindow": 14,
            "coveragePercent": 91.7,
            "firstReadingAt": "2026-12-01T00:00:00Z",
            "lastReadingAt": "2026-12-14T23:55:00Z",
            "timezone": "UTC",
        },
    )
    c["CGMResponse"] = _obj(
        {
            "schemaVersion": {"type": "integer"},
            "patientId": _s(),
            "window": {"$ref": "#/components/CGMWindow"},
            "source": {"$ref": "#/components/CGMSource"},
            "unit": _s("Canonical glucose unit (mg/dL)"),
            "thresholds": {"$ref": "#/components/CGMThresholds"},
            "agp": {"$ref": "#/components/CGMAGP"},
            "quality": {"$ref": "#/components/CGMQuality"},
            "disclaimer": _s("Informational summary statistics, not a diagnosis"),
            "metrics": _nullable({"$ref": "#/components/CGMMetrics"}),
        },
        required=[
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
        ],
        description=(
            "Signed GET /analytics/cgm answer — same schemaVersion 1 payload as the "
            "web CGM endpoint, scoped to the bridge instance's tenant and bound patient. "
            "Unknown response fields are ignored by clients."
        ),
        example={
            "schemaVersion": 1,
            "patientId": "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9",
            "window": {
                "start": "2026-12-01T00:00:00Z",
                "end": "2026-12-15T00:00:00Z",
                "days": 14,
                "timezone": "UTC",
            },
            "source": {
                "biomarkerCodes": ["2339-0"],
                "biomarkerSlugs": ["glucose"],
                "readings": 3696,
                "skippedReadings": 4,
                "firstReadingAt": "2026-12-01T00:00:00Z",
                "lastReadingAt": "2026-12-14T23:55:00Z",
            },
            "unit": "mg/dL",
            "thresholds": {
                "veryLow": 54.0,
                "low": 70.0,
                "high": 180.0,
                "veryHigh": 250.0,
                "unit": "mg/dL",
            },
            "metrics": {
                "meanGlucose": 138.4,
                "standardDeviation": 42.7,
                "coefficientOfVariationPercent": 30.9,
                "gmi": {
                    "percent": 6.62,
                    "reliable": True,
                    "days": 14,
                    "formula": "3.31 + 0.02392 * mean_mg_dl",
                },
                "timeInRange": {"percent": 72.5, "minutesPerDay": 1044.0},
                "timeBelowRange": {
                    "veryLow": {"threshold": 54.0, "percent": 1.2, "minutesPerDay": 17.28},
                    "low": {"threshold": 70.0, "percent": 5.4, "minutesPerDay": 77.76},
                },
                "timeAboveRange": {
                    "high": {"threshold": 180.0, "percent": 22.1, "minutesPerDay": 318.24},
                    "veryHigh": {"threshold": 250.0, "percent": 4.8, "minutesPerDay": 69.12},
                },
                "burden": {
                    "hypo": {
                        "below54": {"percent": 1.2, "minutesPerDay": 17.28, "episodes": 3},
                        "below70": {"percent": 5.4, "minutesPerDay": 77.76, "episodes": 9},
                    },
                    "hyper": {
                        "above180": {"percent": 22.1, "minutesPerDay": 318.24, "episodes": 11},
                        "above250": {"percent": 4.8, "minutesPerDay": 69.12, "episodes": 4},
                    },
                },
            },
            "agp": {
                "available": True,
                "reason": None,
                "minimumDays": 5,
                "minimumCoveragePercent": 70.0,
                "daysWithData": 14,
                "coveragePercent": 91.7,
                "bins": agp_bins,
            },
            "quality": {
                "readings": 3696,
                "skippedReadings": 4,
                "daysWithData": 14,
                "daysInWindow": 14,
                "coveragePercent": 91.7,
                "firstReadingAt": "2026-12-01T00:00:00Z",
                "lastReadingAt": "2026-12-14T23:55:00Z",
                "timezone": "UTC",
            },
            "disclaimer": (
                "Informational summary statistics from stored glucose readings, "
                "not a diagnosis or treatment recommendation."
            ),
        },
    )

    # --- read envelope ----------------------------------------------------
    c["ReadEnvelope"] = _obj(
        {
            "data": _arr(
                {
                    "type": "object",
                    "additionalProperties": True,
                    "description": "One row of the route's responseItem component",
                },
            ),
            "cursor": _nullable(_s("Opaque pagination/continuation cursor; per-route semantics")),
            "cached_at": _s("ISO 8601 read timestamp"),
        },
        required=["data", "cached_at"],
        description=(
            "The universal read-path envelope returned by the 15 list routes; "
            "``data`` items are the route's responseItem component (B1.1: typed "
            "as a generic object here, itemised per route in openapi.json)"
        ),
        example={
            "data": [],
            "cursor": None,
            "cached_at": "2026-10-16T09:24:00+00:00",
        },
    )

    # --- map / sync -------------------------------------------------------
    c["ReferenceRange"] = _obj(
        {"low": _nullable({"type": "number"}), "high": _nullable({"type": "number"})},
        description="Flat {low, high} reference range (the bridge flattens the FHIR list shape on every read)",
        example={"low": 60.0, "high": 100.0},
    )
    c["SyncOutcomeCount"] = _obj(
        {
            "code": _nullable(_s()),
            "count": {"type": "integer"},
        },
        required=["code", "count"],
        description=(
            "One outcome bucket: the metric code (null when the row carried none) "
            "and how many rows it covers. Never a display text, timestamp or patient id."
        ),
        example={"code": "8867-4", "count": 1},
    )
    c["SyncResponse"] = _obj(
        {
            "success": {"type": "boolean"},
            "metrics_synced": _nullable({"type": "integer"}),
            "message": _nullable(_s()),
            "error": _nullable(
                _s(
                    "Present on the failure answer, which is now a non-2xx status "
                    "(4xx/5xx) with the typed error envelope"
                )
            ),
            "rejected": _arr(
                {"$ref": "#/components/SyncOutcomeCount"},
                "Rows dropped before they could be stored, grouped by metric code",
            ),
            "mapping_gaps": _arr(
                {"$ref": "#/components/SyncOutcomeCount"},
                "Rows stored raw because no catalog mapping applied, grouped by metric code",
            ),
            "possible_duplicates": _arr(
                {"$ref": "#/components/SyncOutcomeCount"},
                "Rows kept alongside a same-time/same-code reading with another value, grouped by metric code",
            ),
        },
        required=["success"],
        example={
            "success": True,
            "metrics_synced": 3,
            "message": "Data synchronized successfully",
            "rejected": [],
            "mapping_gaps": [],
            "possible_duplicates": [],
        },
    )

    # --- AI ---------------------------------------------------------------
    c["ChatTurnRequest"] = _obj(
        {
            "message": _s("Non-blank, ≤ 8000 chars"),
            "session_id": _s("Optional; must belong to the bound patient"),
        },
        required=["message"],
        example={
            "message": "How did my sleep change this week?",
            "session_id": "9c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9",
        },
    )
    c["ChatTurnResult"] = _obj(
        {
            "message": _nullable(_s()),
            "session_id": _nullable(_s()),
            "success": {"type": "boolean"},
            "message_id": _nullable(
                _s("The persisted assistant row; null on the max-iterations path")
            ),
            "tasks": _arr(
                _open("HITL proposal card (ADR-0015)"), "Render without a messages refetch"
            ),
            "citations": _arr(_open()),
        },
        required=["message", "session_id", "success", "message_id", "tasks", "citations"],
        example={
            "message": "Your average sleep moved from 6.9h to 7.4h.",
            "session_id": "9c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9",
            "success": True,
            "message_id": "b0a1b2c3-4d5e-4f60-8273-9a5b6c7d8e9f",
            "tasks": [],
            "citations": [],
        },
    )
    c["ChatMessage"] = _obj(
        {
            "id": _s(),
            "role": _nullable(_s()),
            "content": _open("{text: …}"),
            "tasks": _arr(_open("HITL proposal card")),
            "citations": _arr(_open()),
            "created_at": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "b0a1b2c3-4d5e-4f60-8273-9a5b6c7d8e9f",
            "role": "assistant",
            "content": {"text": "Your average sleep moved from 6.9h to 7.4h."},
            "tasks": [],
            "citations": [],
            "created_at": "2026-10-16T09:30:00+00:00",
        },
    )
    c["ChatSessionSummary"] = _obj(
        {
            "id": _s(),
            "title": _nullable(_s()),
            "patient_id": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "9c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9",
            "title": "Sleep",
            "patient_id": "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9",
            "updated_at": "2026-10-16T09:30:00+00:00",
        },
    )
    c["SessionRenameRequest"] = _obj(
        {"title": _s("Non-blank, ≤ 200 chars")},
        required=["title"],
        example={"title": "Sleep follow-up"},
    )
    c["SessionRenameResult"] = _obj(
        {"id": _s(), "title": _nullable(_s()), "updated_at": _nullable(_s())},
        required=["id"],
        example={
            "id": "9c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9",
            "title": "Sleep follow-up",
            "updated_at": "2026-10-16T09:31:00+00:00",
        },
    )
    c["SuccessAck"] = _obj(
        {"success": {"type": "boolean"}},
        required=["success"],
        example={"success": True},
    )
    c["ResumeRequest"] = _obj(
        {
            "message_id": _s(
                "Selects which assistant message's resolved tasks are summarized; omitted = most recent task-bearing message"
            )
        },
        example={"message_id": "b0a1b2c3-4d5e-4f60-8273-9a5b6c7d8e9f"},
    )
    c["ResolveTaskRequest"] = _obj(
        {
            "status": {"type": "string", "enum": ["confirmed", "dismissed"]},
            "result": _open("Optional outcome payload after the REST commit"),
            "error": _nullable(_s()),
            "final_payload": _open(),
        },
        required=["status"],
        example={"status": "confirmed", "result": {"dose": "500mg"}},
    )
    c["ResolveTaskResult"] = _obj(
        {"success": {"type": "boolean"}, "task": _open("The recorded task row")},
        required=["success", "task"],
        example={
            "success": True,
            "task": {"id": "t1a2b3c4-5d6e-4071-8293-b4c5d6e7f8a9", "status": "confirmed"},
        },
    )
    c["TranscribeRequest"] = _obj(
        {
            "data": _s("base64 audio bytes"),
            "mime": _s(
                "Full mime allowed (audio/webm;codecs=opus); normalized to the bare subtype before the allowlist check"
            ),
        },
        required=["data"],
        example={"data": "T2N0ZXRlU3RyZWFt", "mime": "audio/webm;codecs=opus"},
    )
    c["TranscriptionResult"] = _obj(
        {"text": _nullable(_s()), "success": {"type": "boolean"}},
        required=["text", "success"],
        example={"text": "What was my blood pressure yesterday?", "success": True},
    )

    # --- examinations / documents ------------------------------------------
    c["ExaminationCreateRequest"] = _obj(
        {
            "id": _s("Idempotency key (e.g. myhealth reportId) — persisted as external_id"),
            "client_request_id": _s("Alias of id"),
            "date": _s("ISO 8601 result date"),
            "lab_name": _s("Resolved/created as the organization"),
            "notes": _nullable(_s()),
            "patient_notes": _nullable(_s()),
            "category": _s("e.g. Blood Test"),
            "diagnoses": _arr(_s()),
            "impressions": _nullable(_s()),
        },
        example={
            "id": "report-8841",
            "date": "2026-09-30T08:15:00+00:00",
            "lab_name": "Meridian Labs",
            "category": "Blood Test",
            "diagnoses": ["Iron deficiency"],
            "notes": "Fasting panel",
        },
    )
    c["ExaminationCreated"] = _obj(
        {"id": _s(), "external_id": _nullable(_s())},
        required=["id"],
        example={"id": "2b3c4d5e-6f70-4182-93a4-b5c6d7e8f9a0", "external_id": "report-8841"},
    )
    c["ExaminationSummary"] = _obj(
        {
            "id": _s(),
            "examination_date": _nullable(_s()),
            "notes": _nullable(_s()),
            "patient_notes": _nullable(_s()),
            "extraction_status": _nullable(_s()),
            "extraction_progress": _nullable({"type": "integer"}),
            "diagnoses": _arr(_s()),
            "category": _nullable(_s()),
            "lab_name": _nullable(_s()),
            "observation_count": {"type": "integer"},
            "medication_count": {"type": "integer"},
            "document_count": {"type": "integer"},
            "created_at": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "2b3c4d5e-6f70-4182-93a4-b5c6d7e8f9a0",
            "examination_date": "2026-09-30T00:00:00+00:00",
            "notes": "Fasting panel",
            "patient_notes": None,
            "extraction_status": "completed",
            "extraction_progress": 100,
            "diagnoses": ["Iron deficiency"],
            "category": "Blood Test",
            "lab_name": "Meridian Labs",
            "observation_count": 4,
            "medication_count": 0,
            "document_count": 1,
            "created_at": "2026-09-30T08:16:00+00:00",
            "updated_at": "2026-09-30T08:20:00+00:00",
        },
    )
    c["ExaminationObservation"] = _obj(
        {
            "id": _nullable(_s()),
            "effective_datetime": _nullable(_s()),
            "code": c.get("CodeableConcept") or _open("FHIR {coding:[{system,code}],text}"),
            "raw_value": _nullable({"type": "number"}),
            "normalized_value": _nullable({"type": "number"}),
            "normalized_unit": _nullable(_s()),
            "value_string": _nullable(_s()),
            "reference_range": _nullable({"$ref": "#/components/ReferenceRange"}),
            "interpretation": _nullable(_s()),
            "relative_score": _nullable(
                {
                    "type": "number",
                    "description": "(value-low)/(high-low) clamped to [0,1]; 0.5 when the range is incomplete",
                }
            ),
            "biomarker_id": _nullable(_s()),
            "biomarker_slug": _nullable(_s()),
            "biomarker_value_type": _nullable(_s()),
            "biomarker_reference_range_min": _nullable({"type": "number"}),
            "biomarker_reference_range_max": _nullable({"type": "number"}),
            "document_id": _nullable(_s()),
        },
        example={
            "id": "3c4d5e6f-7081-4293-a4b5-c6d7e8f9a0b1",
            "effective_datetime": "2026-09-30T08:15:00+00:00",
            "code": {
                "coding": [{"system": "http://loinc.org", "code": "2711-0"}],
                "text": "Serum Iron",
            },
            "raw_value": 62.0,
            "normalized_value": 62.0,
            "normalized_unit": "ug/dL",
            "value_string": None,
            "reference_range": {"low": 60.0, "high": 170.0},
            "interpretation": None,
            "relative_score": 0.018181818181818184,
            "biomarker_id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
            "biomarker_slug": "serum_iron",
            "biomarker_value_type": "quantitative",
            "biomarker_reference_range_min": 60.0,
            "biomarker_reference_range_max": 170.0,
            "document_id": "5e6f7081-92a3-44b5-86c7-d8e9f0a1b2c3",
        },
    )
    c["ExaminationClinicalEvent"] = _obj(
        {
            "id": _nullable(_s()),
            "title": _nullable(_s()),
            "status": _nullable(_s()),
            "reason": _nullable(_s()),
        },
        example={
            "id": "6f708192-a3b4-45c6-87d8-e9f0a1b2c3d4",
            "title": "Iron-deficiency workup",
            "status": "active",
            "reason": "Low serum iron",
        },
    )
    c["ExaminationDetail"] = _obj(
        {
            **c["ExaminationSummary"]["properties"],
            "impressions": _nullable(_s()),
            "error_message": _nullable(_s()),
            "external_id": _nullable(_s()),
            "observations": _arr({"$ref": "#/components/ExaminationObservation"}),
            "doctors": _arr({"$ref": "#/components/Doctor"}),
            "medications": _arr({"$ref": "#/components/Medication"}),
            "clinical_events": _arr({"$ref": "#/components/ExaminationClinicalEvent"}),
        },
        required=["id"],
        description="The summary card fields plus the results/doctors/medications/journeys sections (sections and counts both exclude soft-deleted rows)",
    )
    c["DocumentSummary"] = _obj(
        {
            "id": _s(),
            "filename": _nullable(_s()),
            "status": _nullable(_s()),
            "progress": _nullable({"type": "integer"}),
            "external_id": _nullable(_s()),
            "created_at": _nullable(_s()),
            "content_type": _nullable(
                _s("MIME guessed from the filename; null when the file is missing")
            ),
            "file_size": _nullable(
                {"type": "integer", "description": "Bytes on disk; null when the file is missing"}
            ),
            "examination_id": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "5e6f7081-92a3-44b5-86c7-d8e9f0a1b2c3",
            "filename": "panel-2026-09-30.pdf",
            "status": "completed",
            "progress": 100,
            "external_id": "report-8841",
            "created_at": "2026-09-30T08:16:00+00:00",
            "content_type": "application/pdf",
            "file_size": 482133,
            "examination_id": "2b3c4d5e-6f70-4182-93a4-b5c6d7e8f9a0",
        },
    )
    c["DocumentUploadRequest"] = _obj(
        {
            "id": _s("Idempotency key — a re-upload returns the same row, no OCR re-dispatch"),
            "client_request_id": _s("Alias of id"),
            "filename": _s("Defaults to upload.bin"),
            "data": _s("base64 payload; 25 MiB cap"),
            "content_type": _s(),
            "include_in_extraction": {"type": "boolean"},
        },
        required=["data"],
        example={
            "id": "report-8841",
            "filename": "panel-2026-09-30.pdf",
            "data": "JVBERi0xLjQK",
            "content_type": "application/pdf",
            "include_in_extraction": True,
        },
    )
    c["DocumentUploadResult"] = _obj(
        {
            "id": _s(),
            "external_id": _nullable(_s()),
            "filename": _nullable(_s()),
            "status": _nullable(_s()),
            "progress": _nullable({"type": "integer"}),
        },
        required=["id"],
        example={
            "id": "5e6f7081-92a3-44b5-86c7-d8e9f0a1b2c3",
            "external_id": "report-8841",
            "filename": "panel-2026-09-30.pdf",
            "status": "pending",
            "progress": 0,
        },
    )
    c["ExaminationUpdateRequest"] = _obj(
        {
            "notes": _nullable(_s()),
            "patient_notes": _nullable(_s()),
            "examination_date": _nullable(_s("ISO 8601 date")),
        },
        description=(
            "The bridge's narrowed examination edit (W3.0.2): notes, patient "
            "notes and date only. patient_id is not accepted, so an edit can "
            "never move the examination to another patient."
        ),
        example={
            "notes": "Corrected note",
            "patient_notes": "Patient wording",
            "examination_date": "2026-09-09",
        },
    )
    c["DocumentUpdateRequest"] = _obj(
        {
            "examination_id": _nullable(_s()),
            "include_in_extraction": _nullable({"type": "boolean"}),
        },
        description=(
            "The bridge's document metadata correction (W3.0.3): link/unlink "
            "an examination or toggle extraction inclusion only. Status, "
            "progress, extracted_text and entities are rejected with 422; "
            "patient_id is not part of the shape."
        ),
        example={"include_in_extraction": True},
    )
    c["DocumentText"] = _obj(
        {
            "id": _s(),
            "extracted_text": _nullable(_s("OCR Markdown, capped at 512 KiB")),
            "status": _nullable(_s()),
            "truncated": {"type": "boolean"},
        },
        required=["id", "truncated"],
        example={
            "id": "5e6f7081-92a3-44b5-86c7-d8e9f0a1b2c3",
            "extracted_text": "# Hematology\n\nWBC 6.2 …",
            "status": "completed",
            "truncated": False,
        },
    )
    c["ExtractionJob"] = _obj(
        {"job_id": _s(), "message": _s()},
        required=["job_id", "message"],
        example={
            "job_id": "7a8b9c0d-1e2f-4031-8273-84a5b6c7d8e1",
            "message": "Extraction started.",
        },
    )
    c["DocumentExtractionStatus"] = _obj(
        {
            "id": _s(),
            "status": _nullable(_s()),
            "progress": _nullable({"type": "integer"}),
            "error_message": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "5e6f7081-92a3-44b5-86c7-d8e9f0a1b2c3",
            "status": "completed",
            "progress": 100,
            "error_message": None,
        },
    )
    c["ExamDocumentStatus"] = _obj(
        {
            "id": _s(),
            "filename": _nullable(_s()),
            "status": _nullable(_s()),
            "progress": _nullable({"type": "integer"}),
            "include_in_extraction": {"type": "boolean"},
        },
        required=["id"],
        example={
            "id": "5e6f7081-92a3-44b5-86c7-d8e9f0a1b2c3",
            "filename": "panel-2026-09-30.pdf",
            "status": "completed",
            "progress": 100,
            "include_in_extraction": True,
        },
    )
    c["ExamExtractionStatus"] = _obj(
        {
            "id": _s(),
            "extraction_status": _nullable(_s()),
            "extraction_progress": _nullable({"type": "integer"}),
            "error_message": _nullable(_s()),
            "documents": _arr({"$ref": "#/components/ExamDocumentStatus"}),
        },
        required=["id"],
        example={
            "id": "2b3c4d5e-6f70-4182-93a4-b5c6d7e8f9a0",
            "extraction_status": "completed",
            "extraction_progress": 100,
            "error_message": None,
            "documents": [],
        },
    )
    c["SearchRequest"] = _obj(
        {
            "q": _s("Free-text query; the bridge requires at least 3 characters"),
            "types": _nullable(_s("Comma-separated entity types; omit to search all")),
            "limit": _nullable(
                {"type": "integer", "description": "Max hits per entity type (1-20)"}
            ),
        },
        required=["q"],
        description=(
            "Bridge search request (W3.0.4). The query travels in the signed "
            "body, never the URL, so uvicorn's access log cannot record it."
        ),
        example={"q": "ferritin", "types": "document,medication", "limit": 5},
    )
    c["TimelineRequest"] = _obj(
        {
            "cursor": _nullable(_s("Opaque continuation cursor from the previous page")),
            "type": _nullable(_s("Comma-separated entity types; omit to merge every kind")),
            "from": _nullable(_s("ISO 8601 lower bound (inclusive)")),
            "to": _nullable(_s("ISO 8601 upper bound (inclusive)")),
            "limit": _nullable({"type": "integer", "description": "Page size (1-100; default 50)"}),
        },
        description=(
            "Bridge timeline request (W3.0.6). Filters travel in the signed "
            "body, never the URL, so uvicorn's access log cannot record care "
            "dates or the cursor's embedded record id."
        ),
        example={
            "cursor": None,
            "type": "observation,document",
            "from": "2026-01-01T00:00:00+00:00",
            "to": "2026-12-31T23:59:59+00:00",
            "limit": 20,
        },
    )
    c["SummaryRequest"] = _obj(
        {
            "since": _nullable(
                _s("ISO date anchor; omitted = the last 12 months (the maximum window)")
            ),
            "format": _nullable(_s("html | pdf; the payload is format-independent")),
        },
        description=(
            "Bridge visit-summary request (W3.4). The anchor travels in the "
            "signed body, never the URL, so uvicorn's access log cannot record it."
        ),
        example={"since": "2026-01-01", "format": "html"},
    )
    c["SummarySource"] = _obj(
        {
            "kind": _s(
                "observation | examination | document | medication | allergy | vaccine | clinical_event"
            ),
            "id": _s("Source row id — every number/item traces to one"),
            "date": _nullable(_s("ISO 8601")),
            "label": _nullable(_s()),
        },
        required=["kind", "id"],
        example={
            "kind": "observation",
            "id": "0b5c7d9e-1f23-4a45-b6c7-d8e9f0a1b2c3",
            "date": "2026-11-03",
            "label": "synced",
        },
    )
    c["SummaryItem"] = _obj(
        {
            "label": _s(),
            "value": _s(
                "Formatted value; quantified results may arrive as JSON numbers, "
                "text results as strings"
            ),
            "unit": _nullable(_s()),
            "status": _s("high | low | normal | none"),
            "range": _nullable(
                _obj(
                    {
                        "low": _nullable({"type": "number"}),
                        "high": _nullable({"type": "number"}),
                    }
                )
            ),
            "date": _nullable(_s("ISO 8601")),
            "verb": _nullable(_s()),
            "source": {"$ref": "#/components/SummarySource"},
        },
        required=["label", "status", "source"],
        example={
            "label": "Potassium",
            "value": "6.2",
            "unit": "mmol/L",
            "status": "high",
            "range": {"low": 3.5, "high": 5.1},
            "date": "2026-11-03",
            "source": {
                "kind": "observation",
                "id": "0b5c7d9e-1f23-4a45-b6c7-d8e9f0a1b2c3",
                "date": "2026-11-03",
                "label": "synced",
            },
        },
    )
    c["SummaryResponse"] = _obj(
        {
            "patient": _obj({"display_name": _nullable(_s())}),
            "since": _s(),
            "generated_at": _s(),
            "locale": _s(),
            "format": _s(),
            "has_data": {"type": "boolean"},
            "diff_unavailable": {"type": "boolean"},
            "sections": _arr(
                _obj(
                    {
                        "kind": _s(
                            "changes | conditions | medications | allergies | vaccines | results | visits"
                        ),
                        "items": _arr({"$ref": "#/components/SummaryItem"}),
                    },
                    required=["kind", "items"],
                )
            ),
            "counts": _open("Only counts the server actually computed; empty otherwise"),
        },
        required=[
            "patient",
            "since",
            "generated_at",
            "locale",
            "sections",
            "counts",
        ],
        example={
            "patient": {"display_name": "Maria Owner"},
            "since": "2026-01-01",
            "generated_at": "2026-12-12T09:14:00+00:00",
            "locale": "en",
            "format": "html",
            "has_data": True,
            "diff_unavailable": False,
            "sections": [
                {"kind": "changes", "items": []},
                {"kind": "results", "items": []},
            ],
            "counts": {},
        },
    )
    c["ShareLinkCreateRequest"] = _obj(
        {
            "expiry_days": {
                "type": "integer",
                "description": "1-30 days; default 7, maximum 30",
            },
            "passcode_length": {
                "type": "integer",
                "description": "6 (default) or 8 digits; the server generates it",
            },
            "since": _nullable(_s("ISO date anchor; same 12-month window as POST /summary")),
            "locale": _nullable(_s("Language tag used for the frozen artifact")),
        },
        example={"expiry_days": 7, "passcode_length": 6, "since": "2026-09-12", "locale": "el"},
    )
    c["ShareLinkSummary"] = _obj(
        {
            "id": _s(),
            "created_at": _nullable(_s("ISO 8601")),
            "expires_at": _nullable(_s("ISO 8601")),
            "status": _s("active | expired | revoked | locked"),
            "max_attempts": {"type": "integer"},
            "lockout_minutes": {"type": "integer"},
        },
        required=["id", "status"],
        description="Owner-facing row — never a token or token prefix.",
        example={
            "id": "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a",
            "created_at": "2026-12-12T09:14:00+00:00",
            "expires_at": "2026-12-19T09:14:00+00:00",
            "status": "active",
            "max_attempts": 20,
            "lockout_minutes": 15,
        },
    )
    c["ShareLinkCreated"] = _obj(
        {
            "id": _s(),
            "created_at": _nullable(_s("ISO 8601")),
            "expires_at": _nullable(_s("ISO 8601")),
            "status": _s(),
            "max_attempts": {"type": "integer"},
            "lockout_minutes": {"type": "integer"},
            "since": _s("The anchor actually used for the frozen snapshot"),
            "locale": _s("The locale actually used for the frozen snapshot"),
            "url": _s("The share URL — the one-time token is in the fragment"),
            "passcode": _s("The one-time 6/8-digit code; shown exactly once"),
        },
        required=["id", "status", "url", "passcode", "since", "locale"],
        description="Creation answer. The passcode is returned once and never re-readable.",
        example={
            "id": "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a",
            "created_at": "2026-12-12T09:14:00+00:00",
            "expires_at": "2026-12-19T09:14:00+00:00",
            "status": "active",
            "max_attempts": 20,
            "lockout_minutes": 15,
            "since": "2026-09-12",
            "locale": "el",
            "url": "https://health.example/share#only-in-the-fragment",
            "passcode": "482913",
        },
    )
    c["SearchHit"] = _obj(
        {
            "type": _s(
                "examination | medication | observation | document | event | allergy | vaccine"
            ),
            "id": _s(),
            "label": _nullable(_s()),
            "subtitle": _nullable(_s()),
            "date": _nullable(_s("ISO 8601")),
        },
        required=["type", "id"],
        example={
            "type": "document",
            "id": "5e6f7081-92a3-44b5-86c7-d8e9f0a1b2c3",
            "label": "panel-2026-09-30.pdf",
            "subtitle": "completed",
            "date": None,
        },
    )
    c["SearchResponse"] = _obj(
        {
            "results": _arr({"$ref": "#/components/SearchHit"}),
        },
        required=["results"],
        description=(
            "Bridge search answer (W3.0.4). Always scoped to the bound patient "
            "and tenant; a clinical-read-only credential gets no document hits."
        ),
        example={
            "results": [
                {
                    "type": "medication",
                    "id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
                    "label": "Ferrous sulfate",
                    "subtitle": "ACTIVE",
                    "date": None,
                }
            ]
        },
    )
    c["TimelineItem"] = _obj(
        {
            "type": _s("observation | examination | document | clinical_event | dose"),
            "id": _s(),
            "title": _nullable(_s()),
            "subtitle": _nullable(_s()),
            "date": _nullable(_s("ISO 8601 sort key — newest first")),
        },
        required=["type", "id", "date"],
        description=(
            "One merged timeline row (W3.0.6). Newest first, ordered on "
            "(date, type, id) so equal timestamps stay stable across page "
            "requests. Document rows are omitted unless the credential holds "
            "document:read."
        ),
        example={
            "type": "observation",
            "id": "3c4d5e6f-7081-4293-a4b5-c6d7e8f9a0b1",
            "title": "Serum Iron",
            "subtitle": "62.0 ug/dL",
            "date": "2026-09-30T08:15:00+00:00",
        },
    )
    c["GrantSummary"] = _obj(
        {
            "id": _s(),
            "grantee_label": _nullable(_s("Owner-visible display label")),
            "grantee_user_id": _nullable(_s()),
            "grantee_doctor_id": _nullable(_s()),
            "permission": _s("read | write | admin"),
            "source": _s("admin | care_team | patient | guardian"),
            "status": _s("pending | active | revoked | expired | declined"),
            "granted_at": _nullable(_s("ISO 8601")),
            "expires_at": _nullable(_s("ISO 8601")),
        },
        required=["id", "permission", "source", "status"],
        description=(
            "One outbound patient access grant (W3.0.7), patient-scoped and "
            "id-shaped — the same fields the owner sees in the web Access tab, "
            "with no grantee PHI beyond the display label."
        ),
        example={
            "id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
            "grantee_label": "Dr Ada Lovelace",
            "grantee_user_id": None,
            "grantee_doctor_id": "be2f3041-5263-4475-98d9-eaf012b3c4d5",
            "permission": "read",
            "source": "patient",
            "status": "active",
            "granted_at": "2026-10-01T10:00:00+00:00",
            "expires_at": "2026-11-01T10:00:00+00:00",
        },
    )
    c["ExtractionLogEntry"] = _obj(
        {
            "id": _s(),
            "task_name": _nullable(_s()),
            "task_id": _nullable(_s()),
            "resource_id": _nullable(_s()),
            "level": _nullable(_s()),
            "stage": _nullable(_s()),
            "message": _nullable(_s()),
            "data": _open(),
            "created_at": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "8b9c0d1e-2f30-4142-93a4-b5c6d7e8f9a1",
            "task_name": "extract_document",
            "task_id": "8b9c0d1e-2f30-4142-93a4-b5c6d7e8f9a1",
            "resource_id": "5e6f7081-92a3-44b5-86c7-d8e9f0a1b2c3",
            "level": "INFO",
            "stage": "ocr",
            "message": "page 1/2",
            "data": {},
            "created_at": "2026-09-30T08:17:00+00:00",
        },
    )

    # --- clinical reads -----------------------------------------------------
    c["CodeableConcept"] = _obj(
        {
            "coding": _arr(_obj({"system": _s(), "code": _s(), "display": _s()})),
            "text": _nullable(_s()),
        },
        example={
            "coding": [{"system": "http://loinc.org", "code": "2711-0"}],
            "text": "Serum Iron",
        },
    )
    c["Quantity"] = _obj(
        {
            "value": _nullable({"type": "number"}),
            "unit": _nullable(_s()),
            "system": _nullable(_s()),
            "code": _nullable(_s()),
        },
        example={"value": 62.0, "unit": "ug/dL"},
    )
    c["ObservationPoint"] = _obj(
        {
            "id": _nullable(_s()),
            "tenant_id": _nullable(_s()),
            "status": _nullable(_s()),
            "category": _nullable(_s()),
            "code": _nullable({"$ref": "#/components/CodeableConcept"}),
            "subject": _nullable(_obj({"reference": _s()})),
            "effective_datetime": _nullable(_s()),
            "value_quantity": _nullable({"$ref": "#/components/Quantity"}),
            "value_string": _nullable(_s()),
            "value_codeable_concept": _nullable({"$ref": "#/components/CodeableConcept"}),
            "reference_range": _nullable({"$ref": "#/components/ReferenceRange"}),
            "interpretation": _nullable(_s()),
            "component": _nullable(_arr(_open())),
            "comment": _nullable(_s()),
            "performer": _nullable(_arr(_open())),
            "biomarker_id": _nullable(_s()),
            "biomarker_slug": _nullable(_s()),
            "biomarker_info": _nullable(_s()),
            "biomarker_aliases": _arr(_s()),
            "biomarker_value_type": _nullable(_s()),
            "biomarker_supports_multi_state": {"type": "boolean"},
            "biomarker_reference_range_min": _nullable({"type": "number"}),
            "biomarker_reference_range_max": _nullable({"type": "number"}),
            "raw_value": _nullable({"type": "number"}),
            "normalized_value": _nullable({"type": "number"}),
            "lab_reference_range": _nullable(_s()),
            "normalized_unit": _nullable(_s()),
            "relative_score": _nullable({"type": "number"}),
            "method": _nullable(_s()),
            "examination_id": _nullable(_s()),
            "document_id": _nullable(_s()),
            "patient_id": _nullable(_s()),
        },
        description="One merged read row — FHIR and telemetry normalize to this same shape (field-for-field Observation.to_dict projection)",
        example={
            "id": "3c4d5e6f-7081-4293-a4b5-c6d7e8f9a0b1",
            "tenant_id": "9d8c7b6a-5f4e-4031-82d3-c2b1a0998877",
            "status": "final",
            "category": None,
            "code": {
                "coding": [{"system": "http://loinc.org", "code": "2711-0"}],
                "text": "Serum Iron",
            },
            "subject": {"reference": "Patient/1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9"},
            "effective_datetime": "2026-09-30T08:15:00+00:00",
            "value_quantity": {"value": 62.0, "unit": "ug/dL"},
            "value_string": None,
            "value_codeable_concept": None,
            "reference_range": {"low": 60.0, "high": 170.0},
            "interpretation": None,
            "component": None,
            "comment": None,
            "performer": [
                {
                    "type": "Integration",
                    "display": "Phone bridge",
                    "reference": "Integration/6f1a2b3c-4d5e-4f60-a7b8-c9d0e1f2a3b4",
                }
            ],
            "biomarker_id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
            "biomarker_slug": "serum_iron",
            "biomarker_info": None,
            "biomarker_aliases": [],
            "biomarker_value_type": "quantitative",
            "biomarker_supports_multi_state": False,
            "biomarker_reference_range_min": 60.0,
            "biomarker_reference_range_max": 170.0,
            "raw_value": 62.0,
            "normalized_value": 62.0,
            "lab_reference_range": None,
            "normalized_unit": "ug/dL",
            "relative_score": 0.018181818181818184,
            "method": None,
            "examination_id": None,
            "document_id": None,
            "patient_id": "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9",
        },
    )
    c["BiomarkerSummary"] = _obj(
        {
            "id": _s(),
            "name": _s(),
            "slug": _nullable(_s()),
            "code": _nullable(_s()),
            "coding_system": _nullable(_s()),
            "unit": _nullable(_s("The preferred unit's symbol")),
            "is_telemetry": {"type": "boolean"},
            "reference_range_min": _nullable({"type": "number"}),
            "reference_range_max": _nullable({"type": "number"}),
            "value_type": _nullable(_s()),
            "info": _nullable(_s("Markdown education text")),
        },
        required=["id", "name"],
        example={
            "id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
            "name": "Serum Iron",
            "slug": "serum_iron",
            "code": "2711-0",
            "coding_system": "loinc",
            "unit": "ug/dL",
            "is_telemetry": False,
            "reference_range_min": 60.0,
            "reference_range_max": 170.0,
            "value_type": "quantitative",
            "info": "Serum iron reflects …",
        },
    )
    c["Medication"] = _obj(
        {
            "id": _s(),
            "status": _nullable(_s()),
            "intent": _nullable(_s()),
            "code": _open("FHIR CodeableConcept"),
            "start_date": _nullable(_s()),
            "end_date": _nullable(_s()),
            "dosage": _nullable(_s()),
            "frequency": _open(),
            "reason": _nullable(_s()),
            "note": _nullable(_s()),
            "examination_id": _nullable(_s()),
            "source_integration_id": _nullable(_s()),
            "external_id": _nullable(_s()),
            "created_at": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
            "status": "active",
            "intent": "order",
            "code": {"text": "Ferrous sulfate"},
            "start_date": "2026-10-01T00:00:00+00:00",
            "end_date": None,
            "dosage": "1 tablet daily",
            "frequency": {"repeat": {"per": 1, "unit": "d"}},
            "reason": "Iron deficiency",
            "note": None,
            "examination_id": "2b3c4d5e-6f70-4182-93a4-b5c6d7e8f9a0",
            "source_integration_id": "6f1a2b3c-4d5e-4f60-a7b8-c9d0e1f2a3b4",
            "external_id": "med-21",
            "created_at": "2026-10-01T10:00:00+00:00",
            "updated_at": "2026-10-01T10:00:00+00:00",
        },
    )
    c["MedicationDoseEvent"] = _obj(
        {
            "id": _s(),
            "tenant_id": _nullable(_s()),
            "patient_id": _nullable(_s()),
            "medication_id": _nullable(_s()),
            "scheduled_at": _nullable(_s()),
            "status": _nullable(_s("taken | skipped | snoozed")),
            "taken_at": _nullable(_s()),
            "skipped_at": _nullable(_s()),
            "snoozed_until": _nullable(_s("Synced grace window; never local-only")),
            "actor_user_id": _nullable(_s()),
            "actor_integration_principal_id": _nullable(_s()),
            "source": _nullable(_s()),
            "note": _nullable(_s()),
            "client_uuid": _s("Outbox identity — unique per tenant; a replay returns this row"),
            "created_at": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id", "medication_id", "scheduled_at", "status", "client_uuid"],
        description="One reported dose action (taken/skipped/snoozed)",
        example={
            "id": "7c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9",
            "tenant_id": "9d8c7b6a-5f4e-4031-82d3-c2b1a0998877",
            "patient_id": "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9",
            "medication_id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
            "scheduled_at": "2026-12-10T09:00:00+02:00",
            "status": "taken",
            "taken_at": "2026-12-10T09:04:00+02:00",
            "skipped_at": None,
            "snoozed_until": None,
            "actor_user_id": "1f2e3d4c-5b6a-4798-8a9b-0c1d2e3f4a5b",
            "actor_integration_principal_id": "6f1a2b3c-4d5e-4f60-a7b8-c9d0e1f2a3b4",
            "source": "app",
            "note": None,
            "client_uuid": "outbox-2026-12-10-0900",
            "created_at": "2026-12-10T09:04:01+00:00",
            "updated_at": "2026-12-10T09:04:01+00:00",
        },
    )
    dose_create = copy.deepcopy(ex["DoseEventCreate"])
    dose_props = dose_create.get("properties", {})
    dose_props.pop("patient_id", None)
    dose_create["required"] = [r for r in dose_create.get("required", []) if r != "patient_id"]
    dose_create["description"] = (
        "DoseEventCreate as the bridge accepts it; patient_id is pinned "
        "server-side to the bound patient"
    )
    dose_create["x-extracted"] = "app.schemas.dose_event + bridge patient pin"
    dose_create["examples"] = [
        {
            "medication_id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
            "scheduled_at": "2026-12-10T09:00:00+02:00",
            "status": "snoozed",
            "snoozed_until": "2026-12-10T09:30:00+02:00",
            "note": "Snoozed until after breakfast",
            "client_uuid": "outbox-2026-12-10-0900",
        }
    ]
    c["DoseEventCreateRequest"] = dose_create
    c["Allergy"] = _obj(
        {
            "id": _s(),
            "clinical_status": _nullable(_s()),
            "verification_status": _nullable(_s()),
            "category": _nullable(_s()),
            "criticality": _nullable(_s()),
            "code": _open("FHIR CodeableConcept"),
            "onset_date": _nullable(_s()),
            "resolved_date": _nullable(_s()),
            "last_occurrence": _nullable(_s()),
            "note": _nullable(_s()),
            "reactions": _arr(_open("FHIR Reaction")),
            "source_integration_id": _nullable(_s()),
            "external_id": _nullable(_s()),
            "created_at": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "ad1e2f30-4152-4364-87c8-d9e0f1a2b3c4",
            "clinical_status": "ACTIVE",
            "verification_status": "confirmed",
            "category": "medication",
            "criticality": "low",
            "code": {"text": "Penicillin"},
            "onset_date": "2019-03-02T00:00:00+00:00",
            "resolved_date": None,
            "last_occurrence": None,
            "note": None,
            "reactions": [],
            "source_integration_id": None,
            "external_id": None,
            "created_at": "2026-10-01T10:00:00+00:00",
            "updated_at": "2026-10-01T10:00:00+00:00",
        },
    )
    c["Vaccine"] = _obj(
        {
            "id": _s(),
            "status": _nullable(_s()),
            "vaccine_code": _open("FHIR CodeableConcept"),
            "administered_at": _nullable(_s()),
            "dose_number": _nullable(_s()),
            "lot_number": _nullable(_s()),
            "manufacturer": _nullable(_s()),
            "location": _nullable(_s()),
            "note": _nullable(_s()),
            "examination_id": _nullable(_s()),
            "source_integration_id": _nullable(_s()),
            "external_id": _nullable(_s()),
            "created_at": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "be2f3041-5263-4475-98d9-eaf012b3c4d5",
            "status": "completed",
            "vaccine_code": {"text": "Influenza vaccine"},
            "administered_at": "2025-10-05T00:00:00+00:00",
            "dose_number": "1",
            "lot_number": "FLU2025-7",
            "manufacturer": "Generic Bio",
            "location": "Left arm",
            "note": None,
            "examination_id": None,
            "source_integration_id": None,
            "external_id": None,
            "created_at": "2025-10-05T09:00:00+00:00",
            "updated_at": "2025-10-05T09:00:00+00:00",
        },
    )
    c["ClinicalEventSummary"] = _obj(
        {
            "id": _s(),
            "patient_id": _nullable(_s()),
            "tenant_id": _nullable(_s()),
            "type_id": _nullable(_s()),
            "type_name": _nullable(_s()),
            "type_slug": _nullable(_s()),
            "type_icon": _nullable(_s()),
            "type_color": _nullable(_s()),
            "status": _nullable(_s()),
            "title": _nullable(_s()),
            "description": _nullable(_s()),
            "onset_date": _nullable(_s()),
            "resolved_date": _nullable(_s()),
            "coding_system": _nullable(_s()),
            "code": _nullable(_s()),
            "created_at": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id"],
        example={
            "id": "6f708192-a3b4-45c6-87d8-e9f0a1b2c3d4",
            "patient_id": "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9",
            "tenant_id": "9d8c7b6a-5f4e-4031-82d3-c2b1a0998877",
            "type_id": "cf314253-6475-4686-97e8-fa0122c3d4e5",
            "type_name": "Condition",
            "type_slug": "condition",
            "type_icon": "stethoscope",
            "type_color": "#2563eb",
            "status": "active",
            "title": "Iron-deficiency workup",
            "description": None,
            "onset_date": "2026-09-30T00:00:00+00:00",
            "resolved_date": None,
            "coding_system": "custom",
            "code": None,
            "created_at": "2026-09-30T08:20:00+00:00",
            "updated_at": "2026-09-30T08:20:00+00:00",
        },
    )
    c["ClinicalEventDetail"] = _obj(
        {
            **c["ClinicalEventSummary"]["properties"],
            "type_details": _nullable(_open("The type entity's to_dict()")),
            "occurrences": _arr(_open("Serialized occurrence rows")),
            "event_metadata": _open(),
            "schedule_kind": _nullable(_s("Rendering hint resolved from the type blueprint")),
            "source_integration_id": _nullable(_s()),
            "external_id": _nullable(_s()),
            "examinations": _arr(
                _obj(
                    {
                        "id": _s(),
                        "examination_date": _nullable(_s()),
                        "notes": _nullable(_s()),
                        "reason": _nullable(_s()),
                        "examination_id": _s(),
                    }
                )
            ),
            "observations": _arr(_open("Linked observation to_dict + notes/observation_id")),
            "anatomy_links": _arr(_open()),
        },
        required=["id"],
        description="The model's full to_dict() — type_details/occurrences/examinations/observations/anatomy_links included",
    )
    c["Doctor"] = _obj(
        {
            "id": _s(),
            "name": _s(),
            "specialty_concept_id": _nullable(_s()),
            "specialty": _nullable(_s()),
            "license_number": _nullable(_s()),
            "email": _nullable(_s()),
            "phone": _nullable(_s()),
            "telecom": _arr(_open("FHIR ContactPoint")),
            "address": _arr(_open("FHIR Address")),
            "office_number": _nullable(_s()),
            "office_details": _nullable(_s()),
        },
        required=["id", "name"],
        example={
            "id": "d0415263-7485-4986-a9e9-fb0123c4d5e6",
            "name": "Dr. Amara Osei",
            "specialty_concept_id": None,
            "specialty": "Hematology",
            "license_number": "H-88421",
            "email": "a.osei@meridian.example",
            "phone": "+1-555-0142",
            "telecom": [],
            "address": [],
            "office_number": "3B",
            "office_details": "Meridian Clinics, floor 3",
        },
    )
    c["DoctorCreateRequest"] = _obj(
        {
            "name": _s("Required"),
            "specialty": _s(),
            "license_number": _s(),
            "email": _s(),
            "phone": _s(),
            "telecom": _arr(_open()),
            "address": _arr(_open()),
            "office_number": _s(),
            "office_details": _s(),
        },
        required=["name"],
        example={
            "name": "Dr. Amara Osei",
            "specialty": "Hematology",
            "email": "a.osei@meridian.example",
        },
    )
    c["DoctorUpdateRequest"] = {
        **c["DoctorCreateRequest"],
        "required": [],
        "description": "At least one updatable field; others are ignored",
    }
    c["DeleteResult"] = _obj(
        {"id": _nullable(_s()), "deleted": {"type": "boolean"}, "message": _nullable(_s())},
        example={
            "id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
            "deleted": True,
            "message": "Medication deleted.",
        },
    )
    c["ChangesResponse"] = _obj(
        {
            "data": _obj(
                {
                    "medications": _arr(
                        _obj(
                            {
                                "id": _s(),
                                "updated_at": _s(),
                                "status": _nullable(_s()),
                                "code_text": _nullable(_s()),
                                "start_date": _nullable(_s()),
                            }
                        )
                    ),
                    "allergies": _arr(
                        _obj(
                            {
                                "id": _s(),
                                "updated_at": _s(),
                                "clinical_status": _nullable(_s()),
                                "code_text": _nullable(_s()),
                            }
                        )
                    ),
                    "vaccines": _arr(
                        _obj(
                            {
                                "id": _s(),
                                "updated_at": _s(),
                                "status": _nullable(_s()),
                                "administered_at": _nullable(_s()),
                            }
                        )
                    ),
                    "clinical_events": _arr(
                        _obj(
                            {
                                "id": _s(),
                                "updated_at": _s(),
                                "status": _nullable(_s()),
                                "title": _nullable(_s()),
                                "onset_date": _nullable(_s()),
                            }
                        )
                    ),
                    "documents": _arr(
                        _obj(
                            {
                                "id": _s(),
                                "updated_at": _s(),
                                "filename": _nullable(_s()),
                                "status": _nullable(_s()),
                                "examination_id": _nullable(_s()),
                            }
                        )
                    ),
                    "examinations": _arr(
                        _obj(
                            {
                                "id": _s(),
                                "updated_at": _s(),
                                "examination_date": _nullable(_s()),
                                "extraction_status": _nullable(_s()),
                            }
                        )
                    ),
                },
                description="Only requested types with changes appear",
            ),
            "cursor": _nullable(
                _s(
                    "Opaque next-poll cursor. Plain ISO when nothing truncated; "
                    "'<updated_at>|<id>' when a type was truncated (echo it as since)"
                )
            ),
            "cached_at": _s(),
            "since": _s("The effective window start (default: last 7 days)"),
            "truncated": _obj(
                {
                    "medications": {"type": "boolean"},
                    "allergies": {"type": "boolean"},
                    "vaccines": {"type": "boolean"},
                    "clinical_events": {"type": "boolean"},
                    "documents": {"type": "boolean"},
                    "examinations": {"type": "boolean"},
                },
                description=(
                    "Per requested type: true when more rows remain past the "
                    "limit. The cursor is held at the last delivered row so no "
                    "row is skipped (BRG-002)."
                ),
            ),
        },
        required=["data", "cached_at", "since", "truncated"],
        description="Unified delta for incremental sync; soft/hard DELETES are not represented — clients must full-resync periodically",
        example={
            "data": {
                "medications": [
                    {
                        "id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
                        "updated_at": "2026-10-01T10:00:00+00:00",
                        "status": "active",
                        "code_text": "Ferrous sulfate",
                        "start_date": "2026-10-01T00:00:00+00:00",
                    }
                ]
            },
            "cursor": "2026-10-01T10:00:00+00:00",
            "cached_at": "2026-10-01T10:05:00+00:00",
            "since": "2026-09-24T10:05:00+00:00",
            "truncated": {
                "medications": False,
                "allergies": False,
                "vaccines": False,
                "clinical_events": False,
                "documents": False,
                "examinations": False,
            },
        },
    )

    # --- notifications ------------------------------------------------------
    c["NotificationEnvelope"] = _obj(
        {
            "id": _s(),
            "patient_id": _nullable(_s()),
            "trigger_id": _nullable(_s()),
            "communication_id": _nullable(_s()),
            "source": _s(),
            "type": _s(),
            "category": _s(),
            "severity": _s(),
            "title": _s(),
            "body": _nullable(_s()),
            "payload": _open(),
            "source_ref": _nullable(_s()),
            "created_at": _nullable(_s()),
        },
        required=["id", "title"],
        description="The immutable notification event (model to_dict; open to additional fields)",
        example={
            "id": "e1526374-8596-4a07-bfa1-3245c6d7e8f6",
            "patient_id": "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9",
            "trigger_id": None,
            "communication_id": None,
            "source": "rule",
            "type": "biomarker_threshold",
            "category": "clinical",
            "severity": "info",
            "title": "Serum iron recovered",
            "body": "Your latest value is back in range.",
            "payload": {},
            "source_ref": None,
            "created_at": "2026-10-16T09:00:00+00:00",
        },
    )
    c["NotificationItem"] = _obj(
        {
            "recipient_id": _s(),
            "status": _s("unread | read | dismissed"),
            "read_at": _nullable(_s()),
            "dismissed_at": _nullable(_s()),
            "notification": {"$ref": "#/components/NotificationEnvelope"},
        },
        required=["recipient_id"],
    )
    c["NotificationItem"]["examples"] = [
        {
            "recipient_id": "f2637485-9607-4b18-8ab2-4356d7e8f9a7",
            "status": "unread",
            "read_at": None,
            "dismissed_at": None,
            "notification": c["NotificationEnvelope"]["examples"][0],
        }
    ]
    c["InboxResponse"] = _obj(
        {
            "data": _arr({"$ref": "#/components/NotificationItem"}),
            "cursor": _nullable(_s("Next offset when more pages exist")),
            "cached_at": _s(),
            "total": {"type": "integer"},
        },
        required=["data", "cached_at", "total"],
    )
    c["InboxResponse"]["examples"] = [
        {
            "data": [c["NotificationItem"]["examples"][0]],
            "cursor": None,
            "cached_at": "2026-10-16T09:05:00+00:00",
            "total": 1,
        }
    ]
    c["UnreadCount"] = _obj(
        {"unread_count": {"type": "integer"}},
        required=["unread_count"],
        example={"unread_count": 3},
    )
    c["ReadAllResult"] = _obj(
        {"status": _s(), "marked_read": {"type": "integer"}},
        required=["status", "marked_read"],
        example={"status": "success", "marked_read": 3},
    )
    c["StatusAck"] = _obj(
        {"status": _s()},
        required=["status"],
        example={"status": "success"},
    )
    c["NotificationKind"] = _obj(
        {
            "kind_id": _s(),
            "label": _s(),
            "group": _s(),
            "manage_url": _s(),
            "mutable": {"type": "boolean"},
            "default_enabled": {"type": "boolean"},
            "enabled": {"type": "boolean", "description": "The user's effective state"},
        },
        required=["kind_id", "label"],
        example={
            "kind_id": "source:rule",
            "label": "Threshold alerts",
            "group": "rules",
            "manage_url": "/settings/notifications",
            "mutable": True,
            "default_enabled": True,
            "enabled": True,
        },
    )
    c["PreferenceToggleRequest"] = _obj(
        {
            "enabled": {
                "type": "boolean",
                "description": "Required; disabling an immutable kind is a typed 400",
            }
        },
        required=["enabled"],
        example={"enabled": False},
    )
    c["PreferenceToggleResult"] = _obj(
        {
            "status": _s(),
            "kind_id": _s(),
            "enabled": {"type": "boolean"},
            "label": _nullable(_s()),
            "mutable": _nullable({"type": "boolean"}),
        },
        required=["status", "kind_id", "enabled"],
        example={
            "status": "success",
            "kind_id": "source:rule",
            "enabled": False,
            "label": "Threshold alerts",
            "mutable": True,
        },
    )
    c["NotificationTrigger"] = _obj(
        {
            "id": _s(),
            "rule_type": _s(),
            "biomarker_id": _nullable(_s()),
            "operator": _nullable(_s()),
            "value": _nullable({"type": "number"}),
            "severity": _nullable(_s()),
            "enabled": {"type": "boolean"},
            "cooldown_minutes": _nullable({"type": "integer"}),
            "title_template": _nullable(_s()),
            "body_template": _nullable(_s()),
            "created_at": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id", "rule_type"],
        example={
            "id": "03748596-a718-4c29-8bc3-5467e8f9a0b8",
            "rule_type": "biomarker_threshold",
            "biomarker_id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
            "operator": "lt",
            "value": 60.0,
            "severity": "warning",
            "enabled": True,
            "cooldown_minutes": 720,
            "title_template": "Serum iron low",
            "body_template": "Latest value {value}",
            "created_at": "2026-10-01T10:00:00+00:00",
            "updated_at": "2026-10-01T10:00:00+00:00",
        },
    )
    c["TriggerCreateRequest"] = _obj(
        {
            "rule_type": _s("Required"),
            "biomarker_id": _s(),
            "operator": _s(),
            "value": {"type": "number"},
            "severity": _s(),
            "enabled": {"type": "boolean"},
            "cooldown_minutes": {"type": "integer"},
            "title_template": _s(),
            "body_template": _s(),
        },
        required=["rule_type"],
        example={
            "rule_type": "biomarker_threshold",
            "biomarker_id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
            "operator": "lt",
            "value": 60.0,
            "severity": "warning",
            "cooldown_minutes": 720,
        },
    )
    c["TriggerCreateResult"] = _obj(
        {
            "id": _s(),
            "rule_type": _s(),
            "biomarker_id": _nullable(_s()),
            "operator": _nullable(_s()),
            "value": _nullable({"type": "number"}),
            "enabled": {"type": "boolean"},
        },
        required=["id", "rule_type"],
        example={
            "id": "03748596-a718-4c29-8bc3-5467e8f9a0b8",
            "rule_type": "biomarker_threshold",
            "biomarker_id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
            "operator": "lt",
            "value": 60.0,
            "enabled": True,
        },
    )
    c["DeviceRegistrationRequest"] = _obj(
        {
            "device_id": _s("Client-generated stable per-install id; re-registering upserts"),
            "platform": {"type": "string", "enum": ["unifiedpush", "fcm"]},
            "endpoint_url": _s("UnifiedPush distributor endpoint or the FCM registration token"),
            "encryption_pubkey": _s("Optional HPKE public key (reserved)"),
            "app_version": _s(),
            "user_agent": _s(),
            "reminders_enabled": {
                "type": "boolean",
                "description": (
                    "The app's local medication reminders switch; re-sent on every "
                    "register/heartbeat. Absent = false (older app)."
                ),
            },
            "timezone": {
                "type": "string",
                "description": (
                    "IANA zone the device schedules reminders in (for example "
                    "Europe/Athens). Unknown zones are rejected with 400."
                ),
            },
        },
        required=["device_id", "platform", "endpoint_url"],
        example={
            "device_id": "install-7f2a",
            "platform": "unifiedpush",
            "endpoint_url": "https://push.example/endpoint/abc",
            "app_version": "2.1.0",
            "user_agent": "HealthAssistant-Android/2.1.0",
            "reminders_enabled": True,
            "timezone": "Europe/Athens",
        },
    )
    c["DeviceRegistrationPending"] = _obj(
        {
            "pending": {"type": "boolean"},
            "challenge_id": _s("One-time challenge pushed to the endpoint; echo it to confirm"),
        },
        required=["pending", "challenge_id"],
        description=(
            "202: the endpoint was stored pending and the server pushed a one-time "
            "challenge to it; call POST /notifications/confirm-device to activate"
        ),
        example={"pending": True, "challenge_id": "vT9kQ2pXc0aR4mZ7sL1nB6hJ3fD8gY5w"},
    )
    c["DeviceConfirmRequest"] = _obj(
        {"challenge_id": _s("The challenge_id returned by register-device")},
        required=["challenge_id"],
        example={"challenge_id": "vT9kQ2pXc0aR4mZ7sL1nB6hJ3fD8gY5w"},
    )
    c["DeviceConfirmResult"] = _obj(
        {
            "confirmed": {"type": "boolean"},
            "device_id": _s(),
            "platform": _s(),
        },
        required=["confirmed", "device_id", "platform"],
        example={"confirmed": True, "device_id": "install-7f2a", "platform": "unifiedpush"},
    )
    c["MobilePushTarget"] = _obj(
        {
            "id": _s(),
            "user_id": _s(),
            "device_id": _s(),
            "platform": _s(),
            "endpoint_url": _s("MASKED (12-char prefix + …) — never reusable as a delivery target"),
            "encryption_pubkey": _nullable(_s('"set" when present, else null')),
            "app_version": _nullable(_s()),
            "user_agent": _nullable(_s()),
            "is_active": {"type": "boolean"},
            "last_seen_at": _nullable(_s()),
            "created_at": _nullable(_s()),
            "updated_at": _nullable(_s()),
        },
        required=["id", "device_id", "platform", "endpoint_url"],
        example={
            "id": "148596a7-b829-4d3a-9cd4-6578f9a0b1c9",
            "user_id": "2596a7b8-c93a-4e4b-8de5-7689a0b1c2da",
            "device_id": "install-7f2a",
            "platform": "unifiedpush",
            "endpoint_url": "https://push…",
            "encryption_pubkey": None,
            "app_version": "2.1.0",
            "user_agent": "HealthAssistant-Android/2.1.0",
            "is_active": True,
            "last_seen_at": "2026-10-16T09:00:00+00:00",
            "created_at": "2026-10-01T10:00:00+00:00",
            "updated_at": "2026-10-16T09:00:00+00:00",
        },
    )
    c["DeviceDeleteResult"] = _obj(
        {"device_id": _s(), "deleted": {"type": "boolean"}, "message": _nullable(_s())},
        example={"device_id": "install-7f2a", "deleted": True, "message": "Device unregistered."},
    )
    c["SessionListResponse"] = _obj(
        {"data": _arr({"$ref": "#/components/ChatSessionSummary"})},
        required=["data"],
        example=None,
    )
    c["SessionListResponse"]["examples"] = [{"data": [c["ChatSessionSummary"]["examples"][0]]}]
    c["MessagesResponse"] = _obj(
        {"data": _arr({"$ref": "#/components/ChatMessage"})},
        required=["data"],
        example=None,
    )
    c["MessagesResponse"]["examples"] = [{"data": [c["ChatMessage"]["examples"][0]]}]

    # --- stream event frames (shapes validated against the real builders) ----
    c["StreamFrame"] = _obj(
        {"event": _s("The closed event name — see sse.eventNames")},
        required=["event"],
        description="Union discriminator: every stream frame is one JSON object carried as `data: <json>`, keyed by `event`",
    )
    for name, comp in _stream_frame_components().items():
        c[name] = comp

    # Request components composed from the extracted schemas.
    for name, comp in (
        ("MedicationCreateRequest", merge_create("MedicationRecordCreate")),
        ("AllergyCreateRequest", merge_create("AllergyIntoleranceCreate")),
        ("VaccineCreateRequest", merge_create("PatientImmunizationCreate")),
        ("ClinicalEventCreateRequest", merge_create("ClinicalEventCreate")),
    ):
        c[name] = comp
    for src_name, comp_name in (
        ("MedicationRecordUpdate", "MedicationUpdateRequest"),
        ("AllergyIntoleranceUpdate", "AllergyUpdateRequest"),
        ("PatientImmunizationUpdate", "VaccineUpdateRequest"),
        ("ClinicalEventUpdate", "ClinicalEventUpdateRequest"),
        ("ClinicalEventOccurrenceCreate", "ClinicalEventOccurrenceRequest"),
        ("MapRequestPayload", "MapRequest"),
        ("MetricMappingRequest", "MetricMappingRequest"),
        ("MappedMetric", "MappedMetric"),
        ("MapResponsePayload", "MapResponse"),
        ("SyncPayload", "SyncRequest"),
        ("ClientRecord", "ClientRecord"),
        ("ClientExaminationRecord", "ClientExaminationRecord"),
    ):
        comp = copy.deepcopy(ex[src_name])
        comp.setdefault("description", f"Extracted from the live payload model {src_name}")
        c[comp_name] = comp

    for name, comp in ex.items():
        c.setdefault(name, comp)

    return c


def _stream_frame_components():
    """One component per served stream event — shape-checked against the real
    builders at generation time (see _stream_frames)."""

    def frame(name, props, required, desc, example):
        return _obj(props, required=required, description=desc, example=example)

    return {
        "FlowStartedFrame": frame(
            "flow_started",
            {"event": _s(), "flow": _s(), "run_id": _s(), "steps": _arr(_open())},
            ["event", "flow"],
            "Family core",
            {"event": "flow_started", "flow": "chat", "run_id": "r-1"},
        ),
        "NodeStartedFrame": frame(
            "node_started",
            {"event": _s(), "node": _s()},
            ["event", "node"],
            "Family core",
            {"event": "node_started", "node": "agent"},
        ),
        "NodeFinishedFrame": frame(
            "node_finished",
            {"event": _s(), "node": _s(), "outcome": _s()},
            ["event", "node", "outcome"],
            "Family core",
            {"event": "node_finished", "node": "agent", "outcome": "ok"},
        ),
        "DeltaFrame": frame(
            "delta",
            {"event": _s(), "text": _s(), "kind": _s()},
            ["event", "text"],
            "Family core — one assistant text delta",
            {"event": "delta", "text": "Your average"},
        ),
        "ToolCallFrame": frame(
            "tool_call",
            {
                "event": _s(),
                "id": _s(),
                "name": _s(),
                "status": _s(),
                "args": _s("Serialized-safe summary string, never raw payloads"),
                "result": _s(),
                "title": _s(),
                "duration_ms": {"type": "integer"},
            },
            ["event", "id", "name", "status"],
            "Family core",
            {
                "event": "tool_call",
                "id": "t1",
                "name": "search_observations",
                "status": "completed",
                "duration_ms": 412,
            },
        ),
        "FlowFinishedFrame": frame(
            "flow_finished",
            {
                "event": _s(),
                "run_id": _s(),
                "result_ref": _s(),
                "model": _s(),
                "total_ms": {"type": "integer"},
                "tool_count": {"type": "integer"},
            },
            ["event"],
            "Family core — terminal",
            {
                "event": "flow_finished",
                "run_id": "r-1",
                "model": "local",
                "total_ms": 2310,
                "tool_count": 1,
            },
        ),
        "FlowFailedFrame": frame(
            "flow_failed",
            {
                "event": _s(),
                "retryable": {"type": "boolean"},
                "code": _s("The stable error_type the client localizes — see sse.errorCodes"),
                "message": _s("Non-empty only for soft guard violations"),
            },
            ["event", "retryable"],
            "Family core — terminal guard",
            {
                "event": "flow_failed",
                "retryable": False,
                "code": "guard",
                "message": "message is too long (8000 char cap)",
            },
        ),
        "CitationFrame": frame(
            "citation",
            {"event": _s(), "source": _s("The data-source citation (tool name)")},
            ["event", "source"],
            "Health payload",
            {"event": "citation", "source": "search_observations"},
        ),
        "TaskFrame": frame(
            "task",
            {
                "event": _s(),
                "task": _open(
                    "Interactive HITL proposal card (ADR-0015); resolve via POST /ai/sessions/{id}/tasks/{proposal_id}/resolve"
                ),
            },
            ["event", "task"],
            "Health payload",
            {
                "event": "task",
                "task": {
                    "id": "t1a2b3c4-5d6e-4071-8293-b4c5d6e7f8a9",
                    "kind": "confirmation",
                    "title": "Log 500mg ferrous sulfate?",
                },
            },
        ),
        "InterruptFrame": frame(
            "interrupt",
            {"event": _s()},
            ["event"],
            "Health payload — the run paused at an ask_user interrupt (resumable via POST /ai/sessions/{id}/resume); deliberately NOT the family flow_interrupted broadcast stop",
            {"event": "interrupt"},
        ),
        "SessionFrame": frame(
            "session",
            {"event": _s(), "session_id": _s("The freshly auto-created chat session id")},
            ["event", "session_id"],
            "Health payload",
            {"event": "session", "session_id": "9c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9"},
        ),
    }


# ---------------------------------------------------------------------------
# SSE extraction
# ---------------------------------------------------------------------------


def _sse_section():
    from app.ai import flow_events_payload
    from app.ai.assistance import turns
    from app.ai.flow_events import FlowEvent as CoreFlowEvent

    names = [e.value for e in flow_events_payload.FlowEvent]
    provider_codes = [code for _name, code in turns._PROVIDER_ERROR_NAMES]
    return {
        "mediaType": "text/event-stream",
        "responseHeaders": turns.SSE_RESPONSE_HEADERS,
        "framing": "data: <single-line json>\\n\\n; ': keep-alive' comment frames during idle stretches",
        "keepAliveSeconds": turns.SSE_HEARTBEAT_SECONDS,
        "eventKey": "event",
        "eventNames": names,
        "eventNotes": {
            "flow_interrupted": "Deliberately ABSENT from health's served set (the resumable HITL pause is the `interrupt` payload event; the two interruption semantics are never conflated)",
        },
        "errorCodes": ["guard", "generic", *provider_codes],
        "errorFrameSemantics": "classify_stream_error: ValueError → code=guard with the user-facing message; provider errors → non-leaky codes with an empty message (the client localizes); retryable = connection|timeout|rate_limit",
        "coreEvents": [e.value for e in CoreFlowEvent],
    }


def _stream_frames():
    """Real frames from the real builders (extraction, not restatement)."""
    from app.ai import flow_events_payload as p
    from app.ai.flow_events import (
        delta_event,
        flow_failed_event,
        flow_finished_event,
        flow_started_event,
        node_finished_event,
        node_started_event,
        tool_call_event,
    )
    from app.ai.flow_events_payload import session_event

    def line(event: dict) -> str:
        return "data: " + json.dumps(event, separators=(",", ":"), default=str)

    frames = [
        flow_started_event("chat", run_id="r-1"),
        node_started_event("agent"),
        session_event("9c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9"),
        p.citation_event("search_observations"),
        p.task_event(
            {
                "id": "t1a2b3c4-5d6e-4071-8293-b4c5d6e7f8a9",
                "kind": "confirmation",
                "title": "Log 500mg ferrous sulfate?",
            }
        ),
        delta_event("Your average sleep moved from 6.9h to 7.4h."),
        tool_call_event("t1", "search_observations", "completed", duration_ms=412),
        node_finished_event("agent", "ok"),
        flow_finished_event(run_id="r-1", model="local", total_ms=2310, tool_count=1),
    ]
    return [
        {
            "event": str(frame["event"]),
            "payload": {k: (str(v) if hasattr(v, "value") else v) for k, v in frame.items()},
            "line": line(frame),
        }
        for frame in frames
    ] + [
        {
            "event": "keep-alive",
            "payload": None,
            "line": ": keep-alive",
            "note": "Mandated-ignorable SSE comment emitted after SSE_HEARTBEAT_SECONDS of silence",
        },
        {
            "event": "flow_failed",
            "payload": {
                "event": "flow_failed",
                "retryable": False,
                "code": "guard",
                "message": "message is too long (8000 char cap)",
            },
            "line": line(
                flow_failed_event(
                    False, code="guard", message="message is too long (8000 char cap)"
                )
            ),
        },
        {
            "event": "flow_failed",
            "payload": {
                "event": "flow_failed",
                "retryable": True,
                "code": "rate_limit",
                "message": "",
            },
            "line": line(flow_failed_event(True, code="rate_limit", message="")),
        },
    ]


# ---------------------------------------------------------------------------
# Route assembly
# ---------------------------------------------------------------------------


def _envelope_response(item_component):
    return {"envelopeComponent": "ReadEnvelope", "responseItem": item_component}


def _build_routes(provider, ex, authored):
    cls = provider.HealthAssistantBridgeProvider
    bindings = _handler_model_bindings(cls)
    query_params = _handler_query_params(cls)

    def request_component(method, template, handler):
        """The request body shape: extracted from the handler's pydantic parse
        where one exists, authored otherwise (both coverage-gated)."""
        models = sorted(bindings.get(handler, ()))
        parse_models = [m for m in models if m not in ("ClientRecord", "ClientExaminationRecord")]
        if method in ("GET", "DELETE"):
            if parse_models:
                raise AssertionError(f"{handler} parses {parse_models} but is a {method}")
            return None
        if not parse_models:
            return None
        assert len(parse_models) == 1, f"{handler} parses multiple models: {parse_models}"
        name = parse_models[0]
        overrides = {
            "MapRequestPayload": "MapRequest",
            "SyncPayload": "SyncRequest",
            "MedicationRecordCreate": "MedicationCreateRequest",
            "AllergyIntoleranceCreate": "AllergyCreateRequest",
            "PatientImmunizationCreate": "VaccineCreateRequest",
            "ClinicalEventCreate": "ClinicalEventCreateRequest",
            "ClinicalEventUpdate": "ClinicalEventUpdateRequest",
            "ClinicalEventOccurrenceCreate": "ClinicalEventOccurrenceRequest",
            "MedicationRecordUpdate": "MedicationUpdateRequest",
            "DoseEventCreate": "DoseEventCreateRequest",
            "AllergyIntoleranceUpdate": "AllergyUpdateRequest",
            "PatientImmunizationUpdate": "VaccineUpdateRequest",
        }
        return overrides.get(name, name)

    responses = _response_table(authored)
    handler_requests = _handler_request_overrides()
    empty_body = {
        ("POST", "documents/{doc_id}/extract"),
        ("POST", "notifications/read-all"),
        ("PATCH", "notifications/{recipient_id}/{action}"),
    }
    routes = []
    for method, template, raw, handler, params in _route_entries(provider._ROUTES):
        auth = "liveness-or-hmac" if (method == "GET" and template == "status") else "hmac"
        entry = {
            "method": method,
            "path": template,
            "pattern": raw,
            "handler": handler,
            "auth": auth,
        }
        if params:
            entry["pathParams"] = [
                {
                    "name": p,
                    "type": "string",
                    "description": "Segment captured by the dispatch regex",
                }
                for p in params
            ]
        qp = query_params.get(handler, [])
        if qp:
            entry["query"] = [{"name": n, "type": "string"} for n in qp]
        req = handler_requests.get(handler) or request_component(method, template, handler)
        if req is not None:
            entry["request"] = {"$ref": f"#/components/{req}"}
        elif method in ("POST", "PUT", "PATCH") and (method, template) not in empty_body:
            raise AssertionError(
                f"{method} {template} ({handler}) has no request shape — "
                "extend the generator tables (schema-first: a new body route without a shape fails here)"
            )
        resp = responses[(method, template)]
        entry.update(resp)
        routes.append(entry)
    routes.sort(key=lambda r: (r["method"], r["path"]))
    return routes


def _handler_request_overrides():
    """Authored request shapes for handlers that parse JSON manually (no
    pydantic model to extract). Coverage is enforced by route assembly."""
    return {
        "_ai_chat": "ChatTurnRequest",
        "_ai_chat_stream": "ChatTurnRequest",
        "_ai_resume_stream": "ResumeRequest",
        "_ai_rename_session": "SessionRenameRequest",
        "_ai_resolve_task": "ResolveTaskRequest",
        "_ai_transcribe": "TranscribeRequest",
        # `_create_examination` deliberately has no override: the published
        # request model is `ExaminationCreate` and every generated SDK type
        # carries that name. An override here silently renames it.
        "_upload_document": "DocumentUploadRequest",
        "_upload_document_standalone": "DocumentUploadRequest",
        "_update_examination": "ExaminationUpdateRequest",
        "_update_document": "DocumentUpdateRequest",
        "_search": "SearchRequest",
        "_read_timeline": "TimelineRequest",
        "_read_summary": "SummaryRequest",
        "_create_share_link": "ShareLinkCreateRequest",
        "_create_doctor": "DoctorCreateRequest",
        "_update_doctor": "DoctorUpdateRequest",
        "_notification_set_preference": "PreferenceToggleRequest",
        "_notification_create_trigger": "TriggerCreateRequest",
        "_register_push_device": "DeviceRegistrationRequest",
        "_confirm_push_device": "DeviceConfirmRequest",
    }


def _response_table(authored):
    """(method, template) → response descriptor. Authored, coverage-gated by
    route assembly (KeyError on a missing/unrouted entry fails --update)."""

    def comp(name):
        return {"component": name}

    def env(item, extra=None):
        out = _envelope_response(item)
        if extra:
            out["envelopeExtra"] = extra
        return out

    return {
        ("GET", "status"): {
            "oneOf": ["UnsignedStatus", "BridgeStatus"],
            "description": "Unsigned probe → UnsignedStatus; signed → the full BridgeStatus discovery payload",
        },
        ("GET", "catalog"): comp("CatalogResponse"),
        ("GET", "analytics/cgm"): comp("CGMResponse"),
        ("POST", "map"): comp("MapResponse"),
        ("POST", "sync"): comp("SyncResponse"),
        ("GET", "observations/latest"): env("ObservationPoint"),
        ("GET", "observations"): env("ObservationPoint"),
        ("GET", "biomarkers"): env("BiomarkerSummary"),
        ("GET", "examinations"): env("ExaminationSummary"),
        ("POST", "examinations"): comp("ExaminationCreated"),
        ("POST", "examinations/{exam_id}/documents"): comp("DocumentUploadResult"),
        ("DELETE", "examinations/{exam_id}"): comp("DeleteResult"),
        ("GET", "examinations/{exam_id}"): comp("ExaminationDetail"),
        ("GET", "examinations/{exam_id}/documents"): env("DocumentSummary"),
        ("GET", "examinations/{exam_id}/status"): comp("ExamExtractionStatus"),
        ("GET", "examinations/{exam_id}/logs"): {"array": "ExtractionLogEntry"},
        ("GET", "documents"): env("DocumentSummary"),
        ("POST", "documents"): comp("DocumentUploadResult"),
        ("PATCH", "documents/{doc_id}"): comp("DocumentSummary"),
        ("PUT", "examinations/{exam_id}"): comp("ExaminationDetail"),
        ("POST", "search"): comp("SearchResponse"),
        ("POST", "timeline"): env("TimelineItem"),
        ("GET", "grants"): env("GrantSummary"),
        ("DELETE", "grants/{grant_id}"): comp("GrantSummary"),
        ("POST", "summary"): comp("SummaryResponse"),
        ("GET", "share-links"): env("ShareLinkSummary"),
        ("POST", "share-links"): comp("ShareLinkCreated"),
        ("DELETE", "share-links/{link_id}"): comp("ShareLinkSummary"),
        ("GET", "ai/sessions"): comp("SessionListResponse"),
        ("POST", "ai/chat"): comp("ChatTurnResult"),
        ("POST", "ai/chat/stream"): {
            "stream": True,
            "request": {"$ref": "#/components/ChatTurnRequest"},
        },
        ("POST", "ai/transcribe"): comp("TranscriptionResult"),
        ("GET", "ai/sessions/{session_id}/messages"): comp("MessagesResponse"),
        ("PATCH", "ai/sessions/{session_id}"): comp("SessionRenameResult"),
        ("DELETE", "ai/sessions/{session_id}"): comp("SuccessAck"),
        ("POST", "ai/sessions/{session_id}/tasks/{proposal_id}/resolve"): comp("ResolveTaskResult"),
        ("POST", "ai/sessions/{session_id}/resume"): {
            "stream": True,
            "request": {"$ref": "#/components/ResumeRequest"},
        },
        ("DELETE", "documents/{doc_id}"): comp("DeleteResult"),
        ("POST", "documents/{doc_id}/extract"): comp("ExtractionJob"),
        ("GET", "documents/{doc_id}"): comp("DocumentSummary"),
        ("GET", "documents/{doc_id}/content"): {
            "binary": True,
            "description": "The stored file bytes with the guessed content type",
        },
        ("GET", "documents/{doc_id}/preview"): {
            "binary": True,
            "description": "JPEG preview (?page=N for multi-page renders; X-Total-Pages/X-Current-Page headers)",
        },
        ("GET", "documents/{doc_id}/text"): comp("DocumentText"),
        ("GET", "documents/{doc_id}/extract/status"): comp("DocumentExtractionStatus"),
        ("GET", "medications"): env("Medication"),
        ("GET", "doses"): env("MedicationDoseEvent"),
        ("GET", "allergies"): env("Allergy"),
        ("GET", "vaccines"): env("Vaccine"),
        ("GET", "clinical-events"): env("ClinicalEventSummary"),
        ("GET", "clinical-events/{event_id}"): comp("ClinicalEventDetail"),
        ("GET", "doctors"): env("Doctor"),
        ("GET", "changes"): comp("ChangesResponse"),
        ("POST", "medications"): comp("Medication"),
        ("POST", "dose-events"): comp("MedicationDoseEvent"),
        ("PUT", "medications/{medication_id}"): comp("Medication"),
        ("DELETE", "medications/{medication_id}"): comp("DeleteResult"),
        ("POST", "allergies"): comp("Allergy"),
        ("PUT", "allergies/{allergy_id}"): comp("Allergy"),
        ("DELETE", "allergies/{allergy_id}"): comp("DeleteResult"),
        ("POST", "vaccines"): comp("Vaccine"),
        ("PUT", "vaccines/{vaccine_id}"): comp("Vaccine"),
        ("DELETE", "vaccines/{vaccine_id}"): comp("DeleteResult"),
        ("POST", "clinical-events"): comp("ClinicalEventDetail"),
        ("PUT", "clinical-events/{event_id}"): comp("ClinicalEventDetail"),
        ("DELETE", "clinical-events/{event_id}"): comp("DeleteResult"),
        ("POST", "clinical-events/{event_id}/occurrences"): comp("ClinicalEventDetail"),
        ("POST", "doctors"): comp("Doctor"),
        ("PUT", "doctors/{doctor_id}"): comp("Doctor"),
        ("DELETE", "doctors/{doctor_id}"): comp("DeleteResult"),
        ("GET", "notifications/inbox"): comp("InboxResponse"),
        ("GET", "notifications/unread-count"): comp("UnreadCount"),
        ("POST", "notifications/read-all"): comp("ReadAllResult"),
        ("GET", "notifications/preferences"): env("NotificationKind"),
        ("PUT", "notifications/preferences/{kind_id}"): comp("PreferenceToggleResult"),
        ("GET", "notifications/triggers"): env("NotificationTrigger"),
        ("POST", "notifications/triggers"): comp("TriggerCreateResult"),
        ("DELETE", "notifications/triggers/{trigger_id}"): comp("DeleteResult"),
        ("PATCH", "notifications/{recipient_id}/{action}"): comp("StatusAck"),
        ("POST", "notifications/register-device"): {
            **comp("DeviceRegistrationPending"),
            "successStatus": 202,
        },
        ("POST", "notifications/confirm-device"): comp("DeviceConfirmResult"),
        ("DELETE", "notifications/register-device/{device_id}"): comp("DeviceDeleteResult"),
        ("GET", "devices"): env("MobilePushTarget"),
    }


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _route_examples():
    """Per-route example bodies (the fixture wall's request side). Authored
    next to the response table; validated against the request component by
    the conformance tests."""
    return {
        ("POST", "map"): {"unmapped_metrics": [{"name": "Serum iron", "code": None}]},
        ("POST", "timeline"): {
            "cursor": None,
            "type": "observation,document",
            "from": "2026-01-01T00:00:00+00:00",
            "to": "2026-12-31T23:59:59+00:00",
            "limit": 20,
        },
        ("POST", "sync"): {
            "client_version": "2.1.0",
            "source_system": "myhealth",
            "cursor": "2026-09-30T08:15:00+00:00",
            "records": [
                {
                    "type": "quantitative",
                    "code": "2711-0",
                    "coding_system": "loinc",
                    "name": "Serum Iron",
                    "value": 62.0,
                    "unit": "ug/dL",
                    "timestamp": "2026-09-30T08:15:00+00:00",
                    "reference_range": {"low": 60.0, "high": 170.0},
                    "external_id": "health-connect:serum-iron:2026-09-30T08:15:00Z",
                },
                {
                    "type": "categorical",
                    "code": "94500-6",
                    "coding_system": "loinc",
                    "name": "SARS-CoV-2 PCR",
                    "value_codeable_concept": {
                        "coding": [
                            {
                                "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
                                "code": "POS",
                                "display": "Positive",
                            }
                        ]
                    },
                    "timestamp": "2026-09-30T08:15:00+00:00",
                    "external_id": "health-connect:sars-cov-2:2026-09-30T08:15:00Z",
                },
            ],
            "examinations": [
                {
                    "id": "report-8841",
                    "date": "2026-09-30T08:15:00+00:00",
                    "lab_name": "Meridian Labs",
                    "category": "Blood Test",
                    "diagnoses": ["Iron deficiency"],
                    "records": [
                        {
                            "type": "quantitative",
                            "code": "2711-0",
                            "coding_system": "loinc",
                            "name": "Serum Iron",
                            "value": 62.0,
                            "unit": "ug/dL",
                            "timestamp": "2026-09-30T08:15:00+00:00",
                        }
                    ],
                }
            ],
        },
        ("POST", "examinations"): {
            "id": "report-8841",
            "date": "2026-09-30T08:15:00+00:00",
            "lab_name": "Meridian Labs",
            "category": "Blood Test",
            "diagnoses": ["Iron deficiency"],
            "notes": "Fasting panel",
        },
        ("POST", "examinations/{exam_id}/documents"): {
            "id": "report-8841",
            "filename": "panel-2026-09-30.pdf",
            "data": "JVBERi0xLjQK",
            "content_type": "application/pdf",
            "include_in_extraction": True,
        },
        ("POST", "documents"): {
            "id": "standalone-8841",
            "filename": "referral.pdf",
            "data": "JVBERi0xLjQK",
            "content_type": "application/pdf",
            "include_in_extraction": False,
        },
        ("PATCH", "documents/{doc_id}"): {"include_in_extraction": True},
        ("PUT", "examinations/{exam_id}"): {
            "notes": "Corrected note",
            "patient_notes": "Patient wording",
            "examination_date": "2026-09-09",
        },
        ("POST", "search"): {
            "q": "ferritin",
            "types": "document,medication",
            "limit": 5,
        },
        ("POST", "ai/chat"): {
            "message": "How did my sleep change this week?",
            "session_id": "9c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9",
        },
        ("POST", "ai/chat/stream"): {
            "message": "How did my sleep change this week?",
            "session_id": "9c1b2c3d-4e5f-4061-8273-84a5b6c7d8e9",
        },
        ("POST", "ai/transcribe"): {"data": "T2N0ZXRlU3RyZWFt", "mime": "audio/webm;codecs=opus"},
        ("PATCH", "ai/sessions/{session_id}"): {"title": "Sleep follow-up"},
        ("POST", "ai/sessions/{session_id}/tasks/{proposal_id}/resolve"): {
            "status": "confirmed",
            "result": {"dose": "500mg"},
        },
        ("POST", "ai/sessions/{session_id}/resume"): {
            "message_id": "b0a1b2c3-4d5e-4f60-8273-9a5b6c7d8e9f"
        },
        ("POST", "documents/{doc_id}/extract"): {},
        ("POST", "medications"): {
            "id": "med-21",
            "code": {"text": "Ferrous sulfate"},
            "status": "ACTIVE",
            "intent": "order",
            "dosage": "1 tablet daily",
            "frequency": {"repeat": {"per": 1, "unit": "d"}},
            "reason": "Iron deficiency",
            "start_date": "2026-10-01T00:00:00+00:00",
        },
        ("PUT", "medications/{medication_id}"): {"dosage": "2 tablets daily"},
        ("POST", "dose-events"): {
            "medication_id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
            "scheduled_at": "2026-12-10T09:00:00+02:00",
            "status": "snoozed",
            "snoozed_until": "2026-12-10T09:30:00+02:00",
            "note": "Snoozed until after breakfast",
            "client_uuid": "outbox-2026-12-10-0900",
        },
        ("POST", "allergies"): {
            "id": "allergy-9",
            "code": {"text": "Penicillin"},
            "clinical_status": "ACTIVE",
            "category": "medication",
            "criticality": "low",
            "onset_date": "2019-03-02T00:00:00+00:00",
        },
        ("PUT", "allergies/{allergy_id}"): {"clinical_status": "RESOLVED"},
        ("POST", "vaccines"): {
            "id": "vax-3",
            "vaccine_code": {"text": "Influenza vaccine"},
            "status": "completed",
            "administered_at": "2025-10-05T00:00:00+00:00",
            "dose_number": "1",
            "manufacturer": "Generic Bio",
        },
        ("PUT", "vaccines/{vaccine_id}"): {"note": "Booster due 2026-10"},
        ("POST", "clinical-events"): {
            "id": "journey-11",
            "title": "Iron-deficiency workup",
            "status": "ACTIVE",
            "onset_date": "2026-09-30T00:00:00+00:00",
        },
        ("PUT", "clinical-events/{event_id}"): {
            "status": "RESOLVED",
            "resolved_date": "2026-10-10T00:00:00+00:00",
        },
        ("POST", "clinical-events/{event_id}/occurrences"): {
            "occurred_at": "2026-10-05T12:00:00+00:00",
            "title": "Follow-up draw",
            "severity": "mild",
        },
        ("POST", "doctors"): {
            "name": "Dr. Amara Osei",
            "specialty": "Hematology",
            "email": "a.osei@meridian.example",
        },
        ("PUT", "doctors/{doctor_id}"): {"office_number": "3C"},
        ("PUT", "notifications/preferences/{kind_id}"): {"enabled": False},
        ("POST", "notifications/triggers"): {
            "rule_type": "biomarker_threshold",
            "biomarker_id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
            "operator": "lt",
            "value": 60.0,
            "severity": "warning",
            "cooldown_minutes": 720,
        },
        ("POST", "notifications/register-device"): {
            "device_id": "install-7f2a",
            "platform": "unifiedpush",
            "endpoint_url": "https://push.example/endpoint/abc",
            "app_version": "2.1.0",
            "user_agent": "HealthAssistant-Android/2.1.0",
        },
        ("POST", "notifications/confirm-device"): {
            "challenge_id": "vT9kQ2pXc0aR4mZ7sL1nB6hJ3fD8gY5w",
        },
    }


def _error_fixtures():
    return [
        {
            "status": 404,
            "typed": True,
            "body": {
                "detail": {
                    "code": "feature_disabled",
                    "message": "This endpoint is disabled on this server.",
                }
            },
            "note": "W3.0.11 — the new surface's kill-switch is off; only that route 404s",
        },
        {
            "status": 404,
            "typed": True,
            "body": {
                "detail": {
                    "code": "integration_revoked",
                    "message": "This integration no longer exists.",
                }
            },
            "note": "W3 — the integration instance was deleted; the app may purge local data",
        },
        {
            "status": 403,
            "typed": True,
            "body": {
                "detail": {
                    "code": "integration_revoked",
                    "message": "This integration is disabled.",
                }
            },
            "note": "W3 — the integration instance exists but is not ACTIVE; same stable code, 403",
        },
        {
            "status": 404,
            "typed": True,
            "body": {
                "detail": {
                    "code": "not_found",
                    "message": "Examination not found for this patient.",
                }
            },
        },
        {
            "status": 409,
            "typed": True,
            "body": {
                "detail": {
                    "code": "turn_conflict",
                    "message": "A turn is already running for this session.",
                }
            },
        },
        {
            "status": 409,
            "typed": True,
            "body": {
                "detail": {"code": "hitl_conflict", "message": "This task was already resolved."}
            },
        },
        {
            "status": 400,
            "typed": True,
            "body": {
                "detail": {
                    "code": "cgm_invalid_window",
                    "message": "start_date must be before end_date",
                }
            },
            "note": "GET /analytics/cgm — invalid window bounds/days or a span beyond 90 days",
        },
        {
            "status": 400,
            "typed": True,
            "body": {
                "detail": {
                    "code": "cgm_invalid_thresholds",
                    "message": "thresholds must satisfy 0 < veryLow < low < high < veryHigh <= 1000",
                }
            },
            "note": "GET /analytics/cgm — threshold override outside the ordered mg/dL bounds",
        },
        {
            "status": 400,
            "typed": True,
            "body": {
                "detail": {
                    "code": "cgm_invalid_timezone",
                    "message": "Unknown IANA timezone: Mars/Olympus",
                }
            },
            "note": "GET /analytics/cgm — timezone is not a known IANA zone",
        },
        {
            "status": 400,
            "typed": True,
            "body": {
                "detail": {
                    "code": "cgm_reading_limit_exceeded",
                    "message": "window contains more than 200000 glucose readings",
                }
            },
            "note": "GET /analytics/cgm — the window exceeds the 200,000-reading cap",
        },
        {
            "status": 400,
            "typed": True,
            "body": {"detail": {"code": "validation", "message": "message is required"}},
        },
        {
            "status": 502,
            "typed": True,
            "body": {"detail": {"code": "stt_failed", "message": "Upstream transcription failed."}},
        },
        {
            "status": 500,
            "typed": True,
            "body": {
                "detail": {
                    "code": "summary_unavailable",
                    "message": "Summary could not be assembled.",
                }
            },
            "note": "W3.4 — the deterministic projection produced no payload",
        },
        {
            "status": 413,
            "typed": True,
            "body": {
                "detail": {
                    "code": "payload_too_large",
                    "message": "At most 1000 records per /sync request (received 1500). Split the batch.",
                }
            },
            "note": "BRG-005 batch cap — records (flat + nested examination records) beyond MAX_SYNC_RECORDS",
        },
        {
            "status": 503,
            "typed": True,
            "body": {
                "detail": {
                    "code": "catalog_unavailable",
                    "message": "The integration catalog is unavailable.",
                }
            },
            "note": "GET /catalog — bundled catalog verification failed or the response exceeds the 256 KiB budget",
        },
        {
            "status": 409,
            "typed": True,
            "body": {
                "detail": {
                    "code": "challenge_invalid",
                    "message": "Unknown or already-used endpoint challenge.",
                }
            },
            "note": "POST /notifications/confirm-device — the challenge is unknown, already used, or belongs to another integration (single-use, integration-scoped)",
        },
        {
            "status": 403,
            "typed": True,
            "body": {
                "detail": {
                    "code": "hitl_write_forbidden",
                    "message": "Write proposals must be resolved in the app; the bridge credential may only answer read-only cards.",
                }
            },
            "note": "BRG-012 — HITL resolution of a write-kind proposal is refused over the bridge credential",
        },
        {
            "status": 401,
            "typed": True,
            "body": {
                "detail": {
                    "code": "replay",
                    "message": "This signed request was already processed.",
                }
            },
            "note": "BRG-011 — an identical signed request (same signature + timestamp) replayed inside the 10-minute window",
        },
        {
            "status": 400,
            "typed": False,
            "body": {"detail": "No updatable fields supplied."},
            "note": "A bare ValueError reaches the proxy → 400 with a plain-string detail (typed:false; SDKs surface code: undefined)",
        },
        {
            "status": 401,
            "typed": False,
            "body": {"detail": "Invalid or missing X-Api-Signature."},
            "note": "Fail-closed auth (also: missing X-Api-Timestamp, or no api_secret configured)",
        },
        {
            "status": 400,
            "typed": False,
            "body": {"detail": "Path 'nope' with method 'GET' is not supported by the bridge API."},
            "note": "Unmatched route (NotImplementedError → 400)",
        },
    ]


_CONFORMANCE_LEVELS = {
    "L0": "absent",
    "L1": "fixture decodes into a generated type",
    "L2": "L1 plus a client method returns the typed component or ReadEnvelope<T>",
    "L3": "L2 plus request round-trip (encode → schema-valid)",
}


def _component_levels(components, routes):
    """Per-component conformance level derived from the route table."""
    response_components = set()
    roundtrip_components = set()
    for route in routes:
        responses = set()
        if route.get("component"):
            responses.add(route["component"])
        if route.get("responseItem"):
            responses.add(route["responseItem"])
        if route.get("envelopeComponent"):
            responses.add(route["envelopeComponent"])
        responses.update(route.get("oneOf") or [])
        if route.get("array"):
            responses.add(route["array"])
        response_components |= responses
        request_ref = (route.get("request") or {}).get("$ref")
        if request_ref and responses:
            roundtrip_components.add(request_ref.rsplit("/", 1)[1])
            roundtrip_components |= responses
    levels = {}
    for name in components:
        if name in roundtrip_components:
            levels[name] = "L3"
        elif name in response_components:
            levels[name] = "L2"
        else:
            levels[name] = "L1"
    return levels


def _build_conformance(components, routes, request_examples):
    """The `fixtures.conformance` block: one decode/request/level per
    component, derived from the same examples the matrix reports."""
    levels = _component_levels(components, routes)
    entries = {}
    for name in sorted(components):
        entries[name] = {
            "decode": components[name]["examples"][0],
            "request": request_examples.get(name),
            "level": levels[name],
        }
    return {"levels": _CONFORMANCE_LEVELS, "components": entries}


def _build_conformance_matrix(conformance, schema_version):
    """Component-by-SDK matrix; B1.4 diffs it, B1.1 produces it."""
    components = conformance["components"]
    return {
        "schemaVersion": schema_version,
        "componentCount": len(components),
        "levels": conformance["levels"],
        "components": {
            name: {"kotlin": entry["level"], "python": entry["level"], "ts": entry["level"]}
            for name, entry in components.items()
        },
    }


def _build_fixtures(provider, components, routes):
    by_key = {(r["method"], r["path"]): r for r in routes}
    examples = _route_examples()
    out_routes = {}
    request_examples = {}
    for (method, template), route in sorted(by_key.items()):
        entry = {"auth": route["auth"]}
        if "query" in route:
            entry["query"] = route["query"]
        req_example = examples.get((method, template))
        if req_example is not None:
            entry["requestExample"] = req_example
            request_ref = (route.get("request") or {}).get("$ref")
            if request_ref:
                request_examples[request_ref.rsplit("/", 1)[1]] = req_example
        if route.get("stream"):
            continue
        out_routes[f"{method} {template}"] = entry
    return {
        "meta": {
            "schemaVersion": _bridge_versions(_bridge_identity()["version"])["schemaRevision"],
            "bridge": _bridge_identity(),
            "synthetic": True,
            "note": "The cross-SDK fixture wall (D23: implementations may differ, outputs may not) — one set, consumed by the python/ts/kotlin conformance suites. Generated from the schema; request/response examples are the component examples these entries reference.",
        },
        "routes": out_routes,
        "componentExamples": _component_examples(components, by_key),
        "conformance": _build_conformance(components, routes, request_examples),
        "errors": _error_fixtures(),
        "stream": {
            "route": "POST ai/chat/stream",
            "resumeRoute": "POST ai/sessions/{session_id}/resume",
            "frames": _stream_frames(),
        },
    }


def _component_examples(components, by_key):
    """Route → example payload pairs the SDK suites deserialize (the wall)."""
    wanted = [
        ("GET", "status", None, "BridgeStatus"),
        ("GET", "catalog", None, "CatalogResponse"),
        ("GET", "analytics/cgm", None, "CGMResponse"),
        ("POST", "map", "MapRequest", "MapResponse"),
        ("POST", "sync", "SyncRequest", "SyncResponse"),
        ("POST", "ai/chat", "ChatTurnRequest", "ChatTurnResult"),
        ("PATCH", "ai/sessions/{session_id}", "SessionRenameRequest", "SessionRenameResult"),
        ("POST", "ai/transcribe", "TranscribeRequest", "TranscriptionResult"),
        (
            "POST",
            "ai/sessions/{session_id}/tasks/{proposal_id}/resolve",
            "ResolveTaskRequest",
            "ResolveTaskResult",
        ),
        ("GET", "ai/sessions/{session_id}/messages", None, "MessagesResponse"),
        ("GET", "ai/sessions", None, "SessionListResponse"),
        # Keep the published request model: the committed contract and every
        # generated SDK type name is `ExaminationCreate`. Pointing the route
        # at a differently-named model silently drops typed coverage in
        # Python, TS and Kotlin (the conformance matrix catches it).
        ("POST", "examinations", "ExaminationCreate", "ExaminationCreated"),
        ("GET", "examinations", None, "ExaminationSummary"),
        ("GET", "examinations/{exam_id}", None, "ExaminationDetail"),
        ("GET", "observations", None, "ObservationPoint"),
        ("GET", "observations/latest", None, "ObservationPoint"),
        ("GET", "biomarkers", None, "BiomarkerSummary"),
        ("GET", "documents", None, "DocumentSummary"),
        ("POST", "documents", "DocumentUploadRequest", "DocumentUploadResult"),
        ("PATCH", "documents/{doc_id}", "DocumentUpdateRequest", "DocumentSummary"),
        ("PUT", "examinations/{exam_id}", "ExaminationUpdateRequest", "ExaminationDetail"),
        ("POST", "search", "SearchRequest", "SearchResponse"),
        ("POST", "timeline", "TimelineRequest", "TimelineItem"),
        ("GET", "grants", None, "GrantSummary"),
        ("DELETE", "grants/{grant_id}", None, "GrantSummary"),
        ("GET", "documents/{doc_id}/text", None, "DocumentText"),
        ("GET", "medications", None, "Medication"),
        ("GET", "doses", None, "MedicationDoseEvent"),
        ("GET", "allergies", None, "Allergy"),
        ("GET", "vaccines", None, "Vaccine"),
        ("GET", "clinical-events", None, "ClinicalEventSummary"),
        ("GET", "doctors", None, "Doctor"),
        ("GET", "changes", None, "ChangesResponse"),
        ("GET", "notifications/inbox", None, "InboxResponse"),
        ("GET", "notifications/unread-count", None, "UnreadCount"),
        ("POST", "notifications/read-all", None, "ReadAllResult"),
        ("GET", "notifications/preferences", None, "NotificationKind"),
        (
            "PUT",
            "notifications/preferences/{kind_id}",
            "PreferenceToggleRequest",
            "PreferenceToggleResult",
        ),
        ("GET", "notifications/triggers", None, "NotificationTrigger"),
        ("POST", "notifications/triggers", "TriggerCreateRequest", "TriggerCreateResult"),
        ("PATCH", "notifications/{recipient_id}/{action}", None, "StatusAck"),
        (
            "POST",
            "notifications/register-device",
            "DeviceRegistrationRequest",
            "DeviceRegistrationPending",
        ),
        ("POST", "notifications/confirm-device", "DeviceConfirmRequest", "DeviceConfirmResult"),
        ("GET", "devices", None, "MobilePushTarget"),
        ("DELETE", "medications/{medication_id}", None, "DeleteResult"),
        ("POST", "medications", "MedicationCreateRequest", "Medication"),
        ("POST", "dose-events", "DoseEventCreateRequest", "MedicationDoseEvent"),
        ("PUT", "medications/{medication_id}", "MedicationUpdateRequest", "Medication"),
        ("POST", "doctors", "DoctorCreateRequest", "Doctor"),
    ]
    out = []
    for method, template, req_comp, resp_comp in wanted:
        route = by_key.get((method, template))
        assert route is not None, f"fixture route missing: {method} {template}"
        assert (
            route.get("component") == resp_comp
            or route.get("responseItem") == resp_comp
            or resp_comp in (route.get("oneOf") or [])
        ), (
            f"{method} {template}: fixture component {resp_comp} != routed {route.get('component') or route.get('responseItem') or route.get('oneOf')}"
        )
        entry = {"route": f"{method} {template}", "responseComponent": resp_comp}
        if req_comp is not None:
            entry["requestComponent"] = req_comp
        out.append(entry)
    return out


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _bridge_identity():
    manifest = json.loads((BRIDGE_DIR / "manifest.json").read_text())
    return {
        "id": manifest["id"],
        "version": manifest["version"],
        "kind": manifest["kind"],
        "apiVersion": manifest["apiVersion"],
        "kindVersion": manifest["kindVersion"],
    }


def _sdk_package_version(path: Path, pattern: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(pattern, text, re.MULTILINE)
    assert match, f"cannot derive a version from {path.relative_to(REPO_ROOT)}"
    return match.group(1)


def _bridge_versions(manifest_version: str) -> dict:
    """The one version matrix served by ``/schema`` (BRG-026, plan B1.5/B1.6).

    ``bridge`` tracks the extension manifest; ``sdk`` is derived from each
    satellite manifest until the publish tooling makes this block the source
    of truth (B1.5). ``schemaVersion`` is derived from ``schemaRevision``.
    """
    sdk_root = REPO_ROOT.parent / "integrations" / "health-assistant-bridge"
    return {
        "bridge": manifest_version,
        "schema": f"{manifest_version.split('.', 1)[0]}.0.0",
        "schemaRevision": SCHEMA_REVISION,
        "sdk": {
            "kotlin": _sdk_package_version(
                sdk_root / "kotlin-sdk" / "build.gradle.kts",
                r'^version\s*=\s*"([^"]+)"',
            ),
            "python": _sdk_package_version(
                sdk_root / "python-sdk" / "pyproject.toml",
                r'^version\s*=\s*"([^"]+)"',
            ),
            "ts": _sdk_package_version(
                sdk_root / "ts-sdk" / "package.json",
                r'^\s*"version"\s*:\s*"([^"]+)"',
            ),
        },
    }


#: Components whose shape is a base/discriminator rather than a decodable
#: payload. They are published (a client must know them) but carry no
#: generated model — the explicit opt-out the generators accept in place of
#: ``examples[0]``. Only these get a synthesised example; every other
#: component must carry an authored one, so a new untyped component fails.
_OPAQUE_COMPONENTS = {"StreamFrame"}


#: Authored examples for components whose shape is derived/extracted (the
#: extractor cannot invent a payload). A component absent here without its own
#: ``examples[0]`` fails generation — the §4.1 gate stays reachable.
_AUTHORED_COMPONENT_EXAMPLES = {
    "ClinicalEventDetail": {
        "id": "6f708192-a3b4-45c6-87d8-e9f0a1b2c3d4",
        "title": "Iron-deficiency workup",
        "status": "ACTIVE",
    },
    "MedicationCreateRequest": {
        "code": {"text": "Ferrous sulfate"},
        "status": "ACTIVE",
        "intent": "order",
        "dosage": "1 tablet daily",
    },
    "AllergyCreateRequest": {
        "code": {"text": "Penicillin"},
        "clinical_status": "ACTIVE",
        "criticality": "LOW",
    },
    "VaccineCreateRequest": {
        "vaccine_code": {"text": "Influenza vaccine"},
        "status": "completed",
    },
    "ClinicalEventCreateRequest": {
        "title": "Iron-deficiency workup",
        "status": "ACTIVE",
        "onset_date": "2026-09-30T00:00:00+00:00",
    },
    "MedicationUpdateRequest": {"dosage": "2 tablets daily"},
    "AllergyUpdateRequest": {"clinical_status": "RESOLVED"},
    "VaccineUpdateRequest": {"note": "Booster due 2026-10"},
    "ClinicalEventUpdateRequest": {"status": "RESOLVED"},
    "ClinicalEventOccurrenceRequest": {
        "occurred_at": "2026-10-05T12:00:00+00:00",
        "title": "Follow-up draw",
        "severity": "mild",
    },
    "AllergyIntoleranceCreate": {"code": {"text": "Penicillin"}},
    "AllergyIntoleranceUpdate": {"clinical_status": "RESOLVED"},
    "ClinicalEventCreate": {
        "patient_id": "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9",
        "title": "Iron-deficiency workup",
    },
    "ClinicalEventOccurrenceCreate": {"occurred_at": "2026-10-05T12:00:00+00:00"},
    "ClinicalEventUpdate": {"status": "RESOLVED"},
    "ExaminationCreate": {
        "examination_date": "2026-09-30T08:15:00+00:00",
        "lab_name": "Meridian Labs",
        "category": "Blood Test",
    },
    "MapRequestPayload": {"unmapped_metrics": [{"name": "Serum iron", "code": None}]},
    "MapResponsePayload": {
        "mappings": [{"original_name": "Serum iron", "action": "map_to_existing"}]
    },
    "MedicationRecordCreate": {"code": {"text": "Ferrous sulfate"}},
    "MedicationRecordUpdate": {"dosage": "2 tablets daily"},
    "DoseEventCreate": {
        "medication_id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
        "scheduled_at": "2026-12-10T09:00:00+02:00",
        "status": "taken",
        "client_uuid": "outbox-2026-12-10-0900",
    },
    "DoseEventStatus": "taken",
    "PatientImmunizationCreate": {"vaccine_code": {"text": "Influenza vaccine"}},
    "PatientImmunizationUpdate": {"note": "Booster due 2026-10"},
    "SyncPayload": {"client_version": "2.1.0", "source_system": "myhealth"},
    "ImmunizationStatus": "completed",
    "VaccineCodeableConcept": {"text": "Influenza vaccine"},
    "MedicationStatus": "ACTIVE",
    "MedicationTiming": {"type": "daily"},
    "MedicationIntent": "statement",
    "MedicationRecordResponse": {
        "code": {"text": "Ferrous sulfate"},
        "patient_id": "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9",
        "id": "9c0d1e2f-3041-4253-86b7-c8d9e0f1a2b3",
        "tenant_id": "9d8c7b6a-5f4e-4031-82d3-c2b1a0998877",
    },
    "ObservationResponse": {
        "status": "final",
        "code": {"text": "Serum Iron"},
        "id": "3c4d5e6f-7081-4293-a4b5-c6d7e8f9a0b1",
    },
    "ClinicalEventStatus": "ACTIVE",
    "EventExaminationLinkBase": {"examination_id": "2b3c4d5e-6f70-4182-93a4-b5c6d7e8f9a0"},
    "EventObservationLinkBase": {"observation_id": "3c4d5e6f-7081-4293-a4b5-c6d7e8f9a0b1"},
    "AllergyCategory": "FOOD",
    "AllergyClinicalStatus": "ACTIVE",
    "AllergyCriticality": "LOW",
}


def _synthetic_example(component: dict, components: dict, depth: int = 0):
    """A deterministic, schema-valid example for an ``x-sdk-opaque`` frame.

    Non-opaque components must carry an authored example; only opaque frames
    (a union discriminator with no model) get one synthesised here.
    """
    if depth > 12:
        return None
    if component.get("enum"):
        return component["enum"][0]
    if "$ref" in component:
        name = component["$ref"].rsplit("/", 1)[1]
        return _synthetic_example(components[name], components, depth + 1)
    if isinstance(component.get("anyOf"), list):
        for branch in component["anyOf"]:
            if branch == {"type": "null"}:
                continue
            value = _synthetic_example(branch, components, depth + 1)
            if value is not None:
                return value
        return None
    kind = component.get("type")
    if isinstance(kind, list):
        kind = next((t for t in kind if t != "null"), None)
    if kind == "string":
        return "example"
    if kind == "integer":
        return 0
    if kind == "number":
        return 0.0
    if kind == "boolean":
        return False
    if kind == "array":
        items = component.get("items")
        if not isinstance(items, dict) or not items:
            return []
        value = _synthetic_example(items, components, depth + 1)
        return [] if value is None else [value]
    if kind == "object" or "properties" in component:
        out = {}
        required = component.get("required", [])
        for field in required:
            prop = (component.get("properties") or {}).get(field)
            if prop is None:
                return None
            value = _synthetic_example(prop, components, depth + 1)
            if value is None:
                return None
            out[field] = value
        return out
    return None


def _ensure_component_examples(components: dict) -> None:
    """Enforce the §4.1 example contract.

    Every non-opaque component must carry an authored ``examples[0]`` (inline
    or in ``_AUTHORED_COMPONENT_EXAMPLES``); an unknown new component with
    neither fails generation. Only ``x-sdk-opaque`` frames get a synthesised
    example, because they carry no model to author.
    """
    for name in _AUTHORED_COMPONENT_EXAMPLES:
        assert name in components, f"authored example for unknown component: {name}"
    opaque_names = [n for n in components if n in _OPAQUE_COMPONENTS]
    assert opaque_names, "no x-sdk-opaque component declared"
    for name, component in components.items():
        if name in _OPAQUE_COMPONENTS:
            component["x-sdk-opaque"] = True
            if not component.get("examples"):
                example = _synthetic_example(component, components)
                assert example is not None, f"cannot synthesise opaque example for {name}"
                component["examples"] = [example]
            continue
        if component.get("examples"):
            continue
        if name not in _AUTHORED_COMPONENT_EXAMPLES:
            raise AssertionError(
                f"component {name} has no authored examples[0] and no x-sdk-opaque marker"
            )
        component["examples"] = [_AUTHORED_COMPONENT_EXAMPLES[name]]


def build_schema():
    provider_mod = _load_provider()

    extracted = _extracted_components()
    components = _authored_components(extracted)

    # B1.1: every component is part of the generated model layer. The only
    # exceptions are shapes that are not a decodable payload (the stream
    # union discriminator), which carry an explicit x-sdk-opaque marker.
    for name, component in components.items():
        if name in _OPAQUE_COMPONENTS:
            continue
        component["x-sdk"] = True

    routes = _build_routes(provider_mod, extracted, components)
    errors = _bridge_error_vocabulary(provider_mod.HealthAssistantBridgeProvider)

    # Stream frames carry their closed event name (from the builder-derived
    # example) as an enum — the discriminator the SDK model layers emit.
    for name, comp in components.items():
        if name.endswith("Frame") and comp is not components.get("StreamFrame"):
            example = (comp.get("examples") or [{}])[0]
            if "event" in comp.get("properties", {}) and example.get("event"):
                comp["properties"]["event"] = {
                    **comp["properties"]["event"],
                    "enum": [example["event"]],
                }

    # Examples the extractor cannot derive: the map response is an AI result
    # (authored, content-checked by the map route fixtures + suites) and the
    # exam detail composes the authored sub-shapes.
    components["MapResponse"]["examples"] = [
        {
            "mappings": [
                {
                    "original_name": "Serum iron",
                    "action": "map_to_existing",
                    "existing_biomarker_id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
                },
                {
                    "original_name": "Ferritin panel",
                    "action": "create_new",
                    "new_biomarker_name": "Ferritin",
                    "new_biomarker_code": "2276-4",
                    "new_biomarker_coding_system": "loinc",
                },
            ]
        }
    ]
    components["ExaminationDetail"]["examples"] = [
        {
            **components["ExaminationSummary"]["examples"][0],
            "impressions": "Iron-deficiency pattern without acute findings.",
            "error_message": None,
            "external_id": "report-8841",
            "observations": [components["ExaminationObservation"]["examples"][0]],
            "doctors": [components["Doctor"]["examples"][0]],
            "medications": [components["Medication"]["examples"][0]],
            "clinical_events": [components["ExaminationClinicalEvent"]["examples"][0]],
        }
    ]

    # Extracted sync/map payload models carry authored examples (the extractor
    # cannot derive them; the contents are pinned by the sync/map fixtures).
    components["MetricMappingRequest"]["examples"] = [{"name": "Serum iron", "code": None}]
    components["MappedMetric"]["examples"] = [
        {
            "original_name": "Serum iron",
            "action": "map_to_existing",
            "existing_biomarker_id": "4d5e6f70-8192-43a4-b5c6-d7e8f9a0b1c2",
        }
    ]
    components["ClientRecord"]["examples"] = [
        {
            "type": "quantitative",
            "code": "2711-0",
            "coding_system": "loinc",
            "name": "Serum Iron",
            "value": 62.0,
            "unit": "ug/dL",
            "timestamp": "2026-09-30T08:15:00+00:00",
            "reference_range": {"low": 60.0, "high": 170.0},
        }
    ]
    components["ClientExaminationRecord"]["examples"] = [
        {
            "id": "report-8841",
            "date": "2026-09-30T08:15:00+00:00",
            "lab_name": "Meridian Labs",
            "category": "Blood Test",
            "diagnoses": ["Iron deficiency"],
            "records": [components["ClientRecord"]["examples"][0]],
        }
    ]
    components["MapRequest"]["examples"] = [
        {"unmapped_metrics": [components["MetricMappingRequest"]["examples"][0]]}
    ]
    components["SyncRequest"]["examples"] = [
        {
            "client_version": "2.1.0",
            "source_system": "myhealth",
            "cursor": "2026-09-30T08:15:00+00:00",
            "records": [components["ClientRecord"]["examples"][0]],
            "examinations": [components["ClientExaminationRecord"]["examples"][0]],
        }
    ]

    # B1.1: every component carries a synthetic example (or the opaque
    # marker) so the generators can type and round-trip all of them.
    _ensure_component_examples(components)

    # Structural sanity: every internal ref must resolve.
    def _walk(node):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/"):
                assert ref.rsplit("/", 1)[1] in components, f"dangling ref: {ref}"
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)

    _walk(components)

    identity = _bridge_identity()
    versions = _bridge_versions(identity["version"])
    schema = {
        # Derived from the version matrix below (never an authored literal):
        # the monotone wire revision a client compares across releases.
        "schemaVersion": versions["schemaRevision"],
        "schemaVersionNote": (
            "Derived from versions.schemaRevision; monotone, bumped only when a "
            "breaking shape change would otherwise be invisible to a client."
        ),
        "id": "health-assistant-bridge",
        "title": "Health Assistant Bridge sub-API schema",
        "bridge": identity,
        "versions": versions,
        "deprecations": [],
        "generatedFrom": "backend/app/extensions/builtin/health_assistant_bridge/provider.py::_ROUTES",
        "generator": "backend/scripts/export_bridge_schema.py",
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "basePath": "/api/v1/integrations/health_assistant_bridge/api/{integration_id}",
        "publishRoute": "/api/v1/integrations/health_assistant_bridge/schema",
        "signedRoute": "/api/v1/integrations/health_assistant_bridge/api/{integration_id}/schema",
        "openapiRoute": "schema/openapi.json",
        "auth": {
            "scheme": "hmac-sha256",
            "canonical": "METHOD\\n<path>[?query]\\n<timestamp>\\n<raw_body>",
            "headers": {
                "X-Api-Signature": "hex HMAC-SHA256 digest",
                "X-Api-Timestamp": "epoch seconds (mandatory; ±replay window enforced server-side)",
            },
            "bodyCap": "server-enforced request body cap (audit M4)",
            "liveness": {
                "method": "GET",
                "path": "status",
                "unsigned": True,
                "response": "UnsignedStatus",
            },
            "authClasses": {
                "hmac": "signature + timestamp mandatory",
                "liveness-or-hmac": "GET status only: unsigned → minimal liveness answer; signed → full discovery payload",
            },
        },
        "errors": {
            "typedEnvelope": {
                "detail": {"code": _s("The closed code vocabulary below"), "message": _s()}
            },
            "codes": errors,
            "mappings": {
                "BridgeError": "HTTPException(status, detail={code, message})",
                "ValueError (bare)": "400 with a plain-string detail (typed:false)",
                "NotImplementedError": "400 unmatched-route detail",
                "auth failures": "401 plain-string details (fail-closed)",
            },
        },
        "handshake": {
            "unsignedStatus": "UnsignedStatus",
            "signedStatus": "BridgeStatus",
            "featureFlags": {
                "vocabulary": list(provider_mod.BRIDGE_FEATURES),
                "semantics": "Flags, not semver math, drive client gating; an older server omits bridge_features and clients degrade to compatible paths",
            },
            "latestSdks": {
                "shape": {"python": "semver", "ts": "semver", "kotlin": "semver"},
                "note": "Served from the bridge manifest's sdks block (empty object when the block is absent)",
            },
        },
        "sse": _sse_section(),
        "components": components,
        "routes": routes,
    }
    fixtures = _build_fixtures(provider_mod, components, routes)
    return schema, fixtures


def _rewrite_component_refs(node):
    """Deep-copy a schema node, rewriting the family's non-standard
    ``#/components/<Name>`` refs to OpenAPI ``#/components/schemas/<Name>``."""
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str) and value.startswith("#/components/"):
                out[key] = value.replace("#/components/", "#/components/schemas/", 1)
            else:
                out[key] = _rewrite_component_refs(value)
        return out
    if isinstance(node, list):
        return [_rewrite_component_refs(value) for value in node]
    return node


def _openapi_response_schema(route, components):
    """The OpenAPI response body + media type for one route descriptor."""
    if route.get("binary"):
        return {"type": "string", "format": "binary"}, "application/octet-stream"
    if route.get("stream"):
        return {"type": "string", "description": "Server-sent event stream"}, "text/event-stream"
    if route.get("component"):
        return {"$ref": f"#/components/schemas/{route['component']}"}, "application/json"
    if route.get("responseItem"):
        envelope = copy.deepcopy(components["ReadEnvelope"])
        envelope["properties"]["data"]["items"] = {
            "$ref": f"#/components/schemas/{route['responseItem']}"
        }
        return envelope, "application/json"
    if route.get("oneOf"):
        return {
            "oneOf": [{"$ref": f"#/components/schemas/{name}"} for name in route["oneOf"]]
        }, "application/json"
    if route.get("array"):
        return {
            "type": "array",
            "items": {"$ref": f"#/components/schemas/{route['array']}"},
        }, "application/json"
    raise AssertionError(f"route {route['method']} {route['path']} has no response shape")


def _openapi_projection(schema: dict) -> dict:
    """Project the bridge schema onto OpenAPI 3.1 from the same in-memory dict.

    This is a published *projection*, not a second source: the component dict,
    route table and version matrix are the ones served by ``/schema``. Ref
    syntax is rewritten here only, so the bridge artifact keeps its compact
    ``#/components/<Name>`` form.
    """
    components = schema["components"]
    paths: dict[str, dict] = {}
    for route in schema["routes"]:
        path_key = "/" + route["path"]
        body_schema, media_type = _openapi_response_schema(route, components)
        response_status = str(route.get("successStatus", 200))
        operation = {
            "operationId": route["handler"],
            "summary": f"{route['method']} {route['path']}",
            "responses": {
                response_status: {
                    "description": "The route's typed answer",
                    "content": {media_type: {"schema": body_schema}},
                },
            },
        }
        parameters = []
        for param in route.get("pathParams", []):
            parameters.append(
                {
                    "name": param["name"],
                    "in": "path",
                    "required": True,
                    "schema": {"type": param.get("type", "string")},
                }
            )
        for param in route.get("query", []):
            parameters.append(
                {
                    "name": param["name"],
                    "in": "query",
                    "required": False,
                    "schema": {"type": param.get("type", "string")},
                }
            )
        if parameters:
            operation["parameters"] = parameters
        if route.get("request"):
            operation["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {"schema": _rewrite_component_refs(route["request"])}
                },
            }
        if route.get("auth") == "liveness-or-hmac":
            # The unsigned liveness probe stays callable without the HMAC pair.
            operation["security"] = [{}, {"bridgeHmac": []}]
        else:
            operation["security"] = [{"bridgeHmac": []}]
        methods = paths.setdefault(path_key, {})
        methods[route["method"].lower()] = operation

    return {
        "openapi": "3.1.0",
        "info": {
            "title": schema["title"],
            "description": (
                "OpenAPI 3.1 projection of the Health Assistant Bridge sub-API. "
                "Generated from bridge-api.schema.json; a projection, not a second source."
            ),
            "version": schema["versions"]["bridge"],
            "x-bridge-versions": schema["versions"],
        },
        "servers": [
            {
                "url": schema["basePath"],
                "variables": {
                    "integration_id": {
                        "default": "00000000-0000-0000-0000-000000000000",
                        "description": "The integration instance UUID",
                    }
                },
            }
        ],
        "paths": paths,
        "components": {
            "schemas": {
                name: _rewrite_component_refs(component) for name, component in components.items()
            },
            "securitySchemes": {
                "bridgeHmac": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-Api-Signature",
                    "description": (
                        "Hex HMAC-SHA256 over METHOD\\n<path>[?query]\\n<timestamp>\\n<raw_body>; "
                        "sent with X-Api-Timestamp (epoch seconds, ±300 s)."
                    ),
                }
            },
        },
        "x-bridge-schema-revision": schema["schemaVersion"],
    }


def _render(doc) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--update",
        action="store_true",
        help="rewrite the committed schema + fixtures (deliberate change)",
    )
    group.add_argument(
        "--check", action="store_true", help="fail when the live surface drifted (default)"
    )
    args = parser.parse_args()

    schema, fixtures = build_schema()
    openapi = _openapi_projection(schema)
    matrix = _build_conformance_matrix(fixtures["conformance"], schema["schemaVersion"])
    rendered = {
        "schema": _render(schema),
        "fixtures": _render(fixtures),
        "openapi": _render(openapi),
        "conformance-matrix": _render(matrix),
    }

    if args.update or not SCHEMA_FILE.is_file():
        SCHEMA_DIR.mkdir(parents=True, exist_ok=True)
        SCHEMA_FILE.write_text(rendered["schema"], encoding="utf-8")
        FIXTURES_FILE.write_text(rendered["fixtures"], encoding="utf-8")
        OPENAPI_FILE.write_text(rendered["openapi"], encoding="utf-8")
        CONFORMANCE_MATRIX_FILE.write_text(rendered["conformance-matrix"], encoding="utf-8")
        print(
            f"bridge schema written ({len(schema['routes'])} routes, "
            f"{len(schema['components'])} components)"
        )
        return 0

    problems = []
    for path, key in (
        (SCHEMA_FILE, "schema"),
        (FIXTURES_FILE, "fixtures"),
        (OPENAPI_FILE, "openapi"),
        (CONFORMANCE_MATRIX_FILE, "conformance-matrix"),
    ):
        committed = path.read_text(encoding="utf-8")
        if committed != rendered[key]:
            diff = "\n".join(
                difflib.unified_diff(
                    committed.splitlines(),
                    rendered[key].splitlines(),
                    fromfile=str(path.relative_to(REPO_ROOT)) + " (committed)",
                    tofile="regenerated",
                    lineterm="",
                )
            )
            problems.append(diff)
    if problems:
        print("\n\n".join(problems), file=sys.stderr)
        print(
            "\nbridge schema DRIFT — re-run `uv run python scripts/export_bridge_schema.py --update` "
            "in the SAME commit as the provider/shape change",
            file=sys.stderr,
        )
        return 1
    print(
        f"bridge schema OK ({len(schema['routes'])} routes, {len(schema['components'])} components)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
