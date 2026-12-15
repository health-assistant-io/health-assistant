"""Plan 89-4d/4e: health's adopted family API surface.

The dev gate proves the contract and the extracted table agree; this test pins
the product side of that claim: every health-adopted common resource has a live
canonical path, the deprecated old paths remain mounted, and the committed
router-derived artifact tags exactly the common routes the contract names.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]
EXTRACTED = REPO_ROOT / "contracts" / "api-routes.extracted.json"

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
    payload = json.loads(EXTRACTED.read_text(encoding="utf-8"))
    assert payload["schema"] == 1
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


def test_app_data_is_n_a_because_the_ui_rides_the_ai_usage_api():
    contract = json.loads(
        (REPO_ROOT / "contracts" / "api-surface.json").read_text(encoding="utf-8")
    )
    row = contract["products"]["health-assistant/core"]["resources"]["app.data"]
    assert row["status"] == "n/a"
    assert "data-cost" in row["reason"]
    assert "/api/v1/ai/usage/costs" in row["reason"]
