#!/usr/bin/env python3
"""Structural check of the published OpenAPI 3.1 projection.

Reads ``app/extensions/builtin/health_assistant_bridge/schema/openapi.json``
and its source ``bridge-api.schema.json`` and asserts they describe the same
surface: one operation per ``_ROUTES`` row, one schema per component, every
``$ref`` resolving, and no non-standard ``#/components/<Name>`` refs (the
projection rewrites those to ``#/components/schemas/…``). No network.

  uv run python scripts/check_openapi.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = REPO_ROOT / "app" / "extensions" / "builtin" / "health_assistant_bridge" / "schema"
SCHEMA_FILE = SCHEMA_DIR / "bridge-api.schema.json"
OPENAPI_FILE = SCHEMA_DIR / "openapi.json"

_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


def _walk_refs(node, schemas, problems):
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            if not ref.startswith("#/components/schemas/"):
                problems.append(f"non-standard $ref: {ref}")
            elif ref.rsplit("/", 1)[1] not in schemas:
                problems.append(f"dangling $ref: {ref}")
        for value in node.values():
            _walk_refs(value, schemas, problems)
    elif isinstance(node, list):
        for value in node:
            _walk_refs(value, schemas, problems)


def main() -> int:
    schema = json.loads(SCHEMA_FILE.read_text())
    openapi = json.loads(OPENAPI_FILE.read_text())
    problems: list[str] = []

    if not str(openapi.get("openapi", "")).startswith("3.1"):
        problems.append(f"openapi version is {openapi.get('openapi')!r}, expected 3.1.x")
    info = openapi.get("info") or {}
    for field in ("title", "version"):
        if not info.get(field):
            problems.append(f"info.{field} is missing")
    if info.get("version") != schema["versions"]["bridge"]:
        problems.append(
            f"info.version {info.get('version')!r} != bridge.versions.bridge "
            f"{schema['versions']['bridge']!r}"
        )
    if not openapi.get("servers"):
        problems.append("servers is empty")

    schemas = (openapi.get("components") or {}).get("schemas") or {}
    if len(schemas) != len(schema["components"]):
        problems.append(
            f"{len(schemas)} component schemas != {len(schema['components'])} bridge components"
        )
    for name in schema["components"]:
        if name not in schemas:
            problems.append(f"component {name} missing from OpenAPI schemas")

    security_schemes = (openapi.get("components") or {}).get("securitySchemes") or {}
    if "bridgeHmac" not in security_schemes:
        problems.append("securitySchemes.bridgeHmac is missing")

    operations = 0
    for path, item in (openapi.get("paths") or {}).items():
        if not path.startswith("/"):
            problems.append(f"path {path!r} does not start with '/'")
        for method, operation in item.items():
            if method not in _METHODS:
                continue
            operations += 1
            if not operation.get("responses"):
                problems.append(f"{method.upper()} {path} has no responses")
            if "security" not in operation:
                problems.append(f"{method.upper()} {path} has no security block")
    if operations != len(schema["routes"]):
        problems.append(f"{operations} operations != {len(schema['routes'])} bridge routes")

    _walk_refs(openapi, set(schemas), problems)

    if problems:
        for problem in problems:
            print(f"openapi: {problem}", file=sys.stderr)
        return 1
    print(
        f"openapi OK ({operations} operations, "
        f"{len(schemas)} schemas, OpenAPI {openapi['openapi']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
