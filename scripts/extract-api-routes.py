#!/usr/bin/env python3
"""Emit the health Assistant live route table for the API-surface gate.

Plan 89 (ADR-0084): the family gate is router-derived, not manifest-trusting.
This product-owned extractor imports the live FastAPI app, walks its route
table and writes ``contracts/api-routes.extracted.json``. It tags the shared
resources this product implements (``tools.personas``, ``app.users``, the
``ai.*`` model resources, ``tools.catalog``, ``app.audit``, ``app.storage`` and
``app.data``); every other route keeps no ``common_resource`` and stays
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
import sys
from collections import Counter
from pathlib import Path

# The boot guard pins keys for production; extraction is a build step and must
# not need a live deployment secret.
os.environ.setdefault("HA_APP_ENV", "test")

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "backend"
ARTIFACT = REPO_ROOT / "contracts" / "api-routes.extracted.json"
PRODUCT = "health-assistant/core"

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


def _matches(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def common_resource(path: str) -> str | None:
    if any(_matches(path, prefix) for prefix in PRODUCT_SPECIFIC_EXCLUSIONS):
        return None
    for resource, prefixes in COMMON_PREFIXES.items():
        for prefix in prefixes:
            if _matches(path, prefix):
                return resource
    return None


def extracted_routes() -> list[dict[str, str]]:
    sys.path.insert(0, str(BACKEND))
    from app.main import app

    # FastAPI keeps included routers nested on ``app.routes``, so the flattened
    # route table is ``app.openapi()["paths"]`` (the same view the committed
    # OpenAPI contract and the dev gate use).
    schema = app.openapi()
    http_methods = {"get", "put", "post", "delete", "patch", "trace"}
    operations = [
        (path, raw_method, operation)
        for path, methods in schema.get("paths", {}).items()
        for raw_method, operation in methods.items()
        if raw_method.lower() in http_methods
    ]
    # A duplicated operationId is resolved differently on each FastAPI import
    # (health's multi-method integration proxy), so the artifact would never be
    # byte-stable. Fall back to method+path only for those collisions.
    operation_ids = Counter(
        str(operation.get("operationId"))
        for _path, _method, operation in operations
        if operation.get("operationId")
    )
    rows: list[dict[str, str]] = []
    for path, raw_method, operation in operations:
        method = raw_method.upper()
        operation_id = operation.get("operationId")
        if operation_id and operation_ids[str(operation_id)] == 1:
            name = str(operation_id)
        else:
            name = f"{method.lower()}_{path}"
        row: dict[str, str] = {
            "method": method,
            "path": path,
            "name": name,
        }
        resource = common_resource(path)
        if resource is not None:
            row["common_resource"] = resource
        rows.append(row)
    rows.sort(key=lambda row: (row["path"], row["method"], row["name"]))
    return rows


def render() -> str:
    payload = {
        "schema": 1,
        "product": PRODUCT,
        "routes": extracted_routes(),
    }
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

    rendered = render()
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
