#!/usr/bin/env python3
"""Scaffold a new bundled T1 integration skeleton.

Creates the conventional bundle layout under
``backend/app/extensions/builtin/<domain>/`` (manifest, provider, config flow,
docs tree + pages), adds a conformance smoke test under ``backend/tests/``,
and registers the integration in the catalog's curated metadata and bundled
assets so the catalog generator can sign it.

Usage (from ``backend/``)::

    uv run python scripts/scaffold_integration.py acme-health \
        --name "Acme Health" \
        --description "Sync data from Acme Health devices."

The catalog artifact itself is release-signed; after scaffolding run
``scripts/generate_integration_catalog.py --write --sign-key-file <key>``
(or the CI drift gate with ``--check``) and
``scripts/check_integration_conformance.py --check``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
_ID_RE = re.compile(r"^[a-z][a-z0-9-]{2,39}$")
_DOMAIN_RE = re.compile(r"^[a-z][a-z0-9_]{2,39}$")
_RESERVED_PREFIXES = ("host-", "neuro-")
_CATEGORIES = frozenset(
    {"files", "data", "search", "productivity", "utilities", "developer", "home", "learning"}
)
_CAPABILITIES = frozenset(
    {
        "net",
        "fs-read",
        "fs-write-quarantine",
        "secrets",
        "chat-tools",
        "decision",
        "llm",
        "run",
        "report",
        "propose",
        "notify",
        "push",
        "state",
        "ui:panel",
        "ui:page",
        "ui:window",
        "ui:chat-card",
        "ui:settings",
        "ui:custom-code",
        "inbound-webhook",
        "inbound-api",
        "sync",
    }
)
_DOMAIN_PATTERN = re.compile(
    r"^(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"
)
#: 1x1 transparent PNG placeholder (assets are bundled; a maintainer replaces it
#: with the project-owned icon before release).
_PLACEHOLDER_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ScaffoldError(ValueError):
    """A typed refusal for invalid scaffold input or an existing target."""


def _class_prefix(domain: str) -> str:
    return "".join(part.capitalize() for part in domain.split("_") if part)


def _validate_inputs(
    integration_id: str,
    *,
    name: str,
    description: str,
    author: str,
    categories: list[str],
    capabilities: list[str],
    domains: list[str],
) -> None:
    if not _ID_RE.fullmatch(integration_id):
        raise ScaffoldError(
            "integration id must match ^[a-z][a-z0-9-]{2,39}$ (hyphenated manifest id)"
        )
    if integration_id.startswith(_RESERVED_PREFIXES):
        raise ScaffoldError("integration id uses a reserved host-/neuro- prefix")
    if not name.strip() or len(name) > 80:
        raise ScaffoldError("name must be 1..80 characters")
    if not description.strip() or len(description) > 400:
        raise ScaffoldError("description must be 1..400 characters")
    if not author.strip() or len(author) > 120:
        raise ScaffoldError("author must be 1..120 characters")
    if not categories or len(categories) > 3 or len(set(categories)) != len(categories):
        raise ScaffoldError("categories must be 1..3 unique entries")
    unknown_categories = sorted(set(categories) - _CATEGORIES)
    if unknown_categories:
        raise ScaffoldError(f"unknown categories: {', '.join(unknown_categories)}")
    if not capabilities or len(set(capabilities)) != len(capabilities):
        raise ScaffoldError("capabilities must be a non-empty unique list")
    unknown_capabilities = sorted(set(capabilities) - _CAPABILITIES)
    if unknown_capabilities:
        raise ScaffoldError(f"unknown capabilities: {', '.join(unknown_capabilities)}")
    if "fs-write-mutate" in capabilities:
        raise ScaffoldError("fs-write-mutate is reserved in v1")
    if "inbound-webhook" in capabilities or "inbound-api" in capabilities:
        raise ScaffoldError("inbound-* capabilities require a bridge; scaffold a connector instead")
    if "net" in capabilities:
        if not domains:
            raise ScaffoldError("the net capability requires at least one --domain")
        for domain in domains:
            if len(domain) > 253 or not _DOMAIN_PATTERN.fullmatch(domain):
                raise ScaffoldError(f"invalid domain: {domain!r}")
    elif domains:
        raise ScaffoldError("--domain is only valid when 'net' is in --capabilities")


def _manifest_document(
    integration_id: str,
    *,
    name: str,
    description: str,
    author: str,
    categories: list[str],
    capabilities: list[str],
    domains: list[str],
) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "instance_name": {"type": "string", "title": "Instance name"},
        "sync_interval": {"type": "number", "title": "Sync interval (minutes)"},
    }
    manifest: dict[str, Any] = {
        "apiVersion": "extension/v1",
        "kindVersion": 1,
        "kind": "connector",
        "id": integration_id,
        "version": "1.0.0",
        "description": description,
        "docs": "docs/docs-tree.json",
        "author": author,
        "license": "Apache-2.0",
        "categories": categories,
        "capabilities": capabilities,
        "itemSchema": {
            "type": "object",
            "properties": {
                "observation": {
                    "type": "string",
                    "title": "Observation item produced by the connector",
                }
            },
        },
        "supportsIncremental": True,
        "configSchema": {"type": "object", "properties": properties},
        "i18n": {
            "defaultLocale": "en",
            "locales": {
                "en": {
                    "title": name,
                    "summary": f"{name} bundled integration connector.",
                }
            },
        },
    }
    if domains:
        manifest["domains"] = domains
    if "chat-tools" in capabilities:
        manifest["tools"] = [
            {
                "id": f"{integration_id.replace('-', '_')}-summary",
                "riskClass": "read-only",
                "titleKey": "tools.summary.title",
                "descriptionKey": "tools.summary.description",
            }
        ]
    return manifest


def _provider_source(integration_id: str, domain: str, name: str) -> str:
    class_name = f"{_class_prefix(domain)}Provider"
    return f'''"""Provider skeleton for the ``{integration_id}`` integration."""

from __future__ import annotations

from typing import Any

from app.extensions.sdk import BaseHealthProvider
from app.models.user_integration import UserIntegration


class {class_name}(BaseHealthProvider):
    """Bundled T1 provider for {name}. Replace the pull stub with the vendor client."""

    domain = "{domain}"

    async def pull_data(self, integration: UserIntegration) -> list[Any]:
        """Return observations pulled from the external system."""
        return []
'''


def _config_flow_source(integration_id: str, domain: str, name: str) -> str:
    class_name = f"{_class_prefix(domain)}ConfigFlow"
    return f'''"""Config flow skeleton for the ``{integration_id}`` integration."""

from __future__ import annotations

from typing import Any

from app.extensions.sdk import BaseConfigFlow


class {class_name}(BaseConfigFlow):
    """Collects the generic instance settings for {name}."""

    domain = "{domain}"

    async def get_schema(self) -> dict[str, Any]:
        return {{
            "step_id": "user_config",
            "title": "Configure {name}",
            "description": "Configure a {name} integration instance.",
            "data_schema": {{
                "type": "object",
                "properties": {{
                    "instance_name": {{
                        "type": "string",
                        "title": "Instance Name",
                        "default": "My {name}",
                    }},
                    "sync_interval": {{
                        "type": "integer",
                        "title": "Sync Interval (Minutes)",
                        "default": 15,
                        "minimum": 1,
                        "maximum": 1440,
                    }},
                }},
                "required": ["instance_name", "sync_interval"],
            }},
        }}

    async def validate_input(self, user_input: dict[str, Any]) -> dict[str, Any]:
        name = str(user_input.get("instance_name") or "").strip()
        if not name:
            raise ValueError("Instance name is required.")
        interval = user_input.get("sync_interval", 15)
        if isinstance(interval, bool) or not isinstance(interval, int) or interval < 1:
            raise ValueError("Sync interval must be a positive integer.")
        user_input["instance_name"] = name
        user_input["sync_interval"] = interval
        return user_input
'''


def _docs_tree_document() -> dict[str, Any]:
    return {
        "version": 1,
        "categories": [
            {
                "category": "overview",
                "items": [
                    {
                        "id": "overview",
                        "file": "overview.md",
                        "title": "Overview",
                        "description": (
                            "What this integration connects and where pulled data lands."
                        ),
                        "audience": "user",
                    }
                ],
            },
            {
                "category": "setup",
                "items": [
                    {
                        "id": "setup",
                        "file": "setup.md",
                        "title": "Setup",
                        "description": (
                            "How to create an instance and connect the external account."
                        ),
                        "audience": "user",
                    }
                ],
            },
            {
                "category": "troubleshooting",
                "items": [
                    {
                        "id": "troubleshooting",
                        "file": "troubleshooting.md",
                        "title": "Troubleshooting",
                        "description": (
                            "Diagnose sync failures, backoff and circuit-breaker pauses."
                        ),
                        "audience": "user",
                    }
                ],
            },
        ],
    }


def _docs_pages(name: str) -> dict[str, str]:
    return {
        "overview.md": (
            f"# {name} Overview\n\n"
            f"The **{name}** integration connects an external account to Health Assistant. "
            "It pulls data on the background sync schedule and writes through the shared "
            "ingest funnel.\n\n"
            "## What it does\n\n"
            "- Creates one connection per configured instance.\n"
            "- Pulls observations through the sync engine.\n"
            "- Records typed failures and pauses retries while its circuit breaker is open.\n"
        ),
        "setup.md": (
            f"# {name} Setup\n\n"
            "Create a new instance from Settings, Integrations, open the configuration flow, "
            "name the instance and choose a sync interval.\n\n"
            "## After saving\n\n"
            "Trigger a manual sync to confirm the connection works; the manual sync is an "
            "explicit probe even while the circuit breaker is open.\n"
        ),
        "troubleshooting.md": (
            f"# {name} Troubleshooting\n\n"
            "If syncs stop, check the integration diagnostics for the last error class and "
            "the circuit-breaker state.\n\n"
            "## Circuit breaker\n\n"
            "After repeated failures the breaker opens and scheduled retries pause for the "
            "cooldown. It moves to half-open after the cooldown and closes on the next "
            "successful probe.\n"
        ),
    }


def _test_source(integration_id: str, domain: str, name: str) -> str:
    return f'''"""Conformance smoke test for the scaffolded ``{integration_id}`` integration."""

from __future__ import annotations

import json
from pathlib import Path

from app.extensions import contract

REPO_ROOT = Path(__file__).resolve().parents[2]
BUNDLE = REPO_ROOT / "backend" / "app" / "extensions" / "builtin" / "{domain}"
CONTRACTS = REPO_ROOT / "contracts"


def test_{domain}_manifest_registers() -> None:
    manifest_raw = (BUNDLE / "manifest.json").read_bytes()
    manifest = json.loads(manifest_raw)
    schema = json.loads((CONTRACTS / "extension-manifest.schema.json").read_text(encoding="utf-8"))
    docs_schema = json.loads((CONTRACTS / "docs-tree.schema.json").read_text(encoding="utf-8"))
    charter = json.loads((CONTRACTS / "extension-charter.json").read_text(encoding="utf-8"))
    profile = next(
        item
        for item in charter["hostProfiles"]["profiles"]
        if item.get("product") == "health-assistant"
    )
    problems = contract.validate_registration(
        manifest,
        schema=schema,
        bundled=True,
        profile=profile,
        docs_root=BUNDLE,
        docs_schema=docs_schema,
        charter=charter,
        byte_size=len(manifest_raw),
    )
    assert problems == []
    assert manifest["id"] == "{integration_id}"
    assert manifest["i18n"]["locales"]["en"]["title"] == "{name}"
'''


def _update_curated(repo_root: Path, manifest: dict[str, Any], name: str) -> Path | None:
    curated_path = repo_root / "backend" / "app" / "extensions" / "catalog" / "curated.json"
    if not curated_path.is_file():
        return None
    document = json.loads(curated_path.read_text(encoding="utf-8"))
    integrations = [
        item for item in document.get("integrations", []) if item.get("id") != manifest["id"]
    ]
    entry_id = manifest["id"]
    domain = entry_id.replace("-", "_")
    integrations.append(
        {
            "id": entry_id,
            "tier": "Official",
            "availability": "bundled",
            "categories": list(manifest["categories"]),
            "display": {
                "title": name,
                "summary": f"{name} bundled integration connector.",
                "description": manifest["description"],
            },
            "icon": entry_id,
            "screenshots": [],
            "docs": f"/api/v1/integrations/{domain}/documentation",
            "links": [],
        }
    )
    integrations.sort(key=lambda item: str(item.get("id")))
    document["integrations"] = integrations
    curated_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return curated_path


def _update_assets(repo_root: Path, integration_id: str) -> Path | None:
    catalog_dir = repo_root / "backend" / "app" / "extensions" / "catalog"
    assets_dir = catalog_dir / "assets"
    manifest_path = assets_dir / "manifest.json"
    if not manifest_path.is_file():
        return None
    assets_dir.mkdir(parents=True, exist_ok=True)
    icon_path = assets_dir / f"{integration_id}.png"
    if not icon_path.exists():
        icon_path.write_bytes(_PLACEHOLDER_PNG)
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    assets = [item for item in document.get("assets", []) if item.get("id") != integration_id]
    assets.append(
        {
            "id": integration_id,
            "file": icon_path.name,
            "mediaType": "image/png",
            "bytes": len(_PLACEHOLDER_PNG),
            "sha256": hashlib.sha256(_PLACEHOLDER_PNG).hexdigest(),
        }
    )
    assets.sort(key=lambda item: str(item.get("id")))
    document["assets"] = assets
    document["schemaVersion"] = 1
    manifest_path.write_text(
        json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    return manifest_path


def scaffold_integration(
    repo_root: Path,
    integration_id: str,
    *,
    name: str | None = None,
    description: str | None = None,
    author: str = "Health Assistant Core",
    categories: list[str] | None = None,
    capabilities: list[str] | None = None,
    domains: list[str] | None = None,
    force: bool = False,
) -> list[Path]:
    """Write a new bundled T1 integration skeleton; returns created paths."""
    repo_root = repo_root.resolve()
    display_name = (name or integration_id.replace("-", " ").title()).strip()
    domain = integration_id.replace("-", "_")
    if not _DOMAIN_RE.fullmatch(domain):
        raise ScaffoldError("derived domain name is invalid")
    caps = capabilities if capabilities is not None else ["sync"]
    cats = categories if categories is not None else ["data"]
    doms = domains if domains is not None else []
    desc = (
        description
        if description is not None
        else f"Sync data from {display_name} into Health Assistant."
    )
    _validate_inputs(
        integration_id,
        name=display_name,
        description=desc,
        author=author,
        categories=cats,
        capabilities=caps,
        domains=doms,
    )
    builtin_dir = repo_root / "backend" / "app" / "extensions" / "builtin"
    if not builtin_dir.is_dir():
        raise ScaffoldError(f"builtin directory not found: {builtin_dir}")
    for existing in sorted(builtin_dir.iterdir()):
        manifest_path = existing / "manifest.json"
        if manifest_path.is_file():
            try:
                existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if existing_manifest.get("id") == integration_id:
                raise ScaffoldError(f"integration {integration_id!r} already exists")
    bundle = builtin_dir / domain
    if bundle.exists() and not force:
        raise ScaffoldError(f"bundle directory already exists: {bundle}")
    tests_dir = repo_root / "backend" / "tests"
    test_path = tests_dir / f"test_integration_{domain}.py"
    if test_path.exists() and not force:
        raise ScaffoldError(f"test file already exists: {test_path}")

    manifest = _manifest_document(
        integration_id,
        name=display_name,
        description=desc,
        author=author,
        categories=cats,
        capabilities=caps,
        domains=doms,
    )
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / "docs").mkdir(parents=True, exist_ok=True)
    created: list[Path] = []

    def _write(path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        created.append(path)

    _write(bundle / "manifest.json", json.dumps(manifest, indent=2) + "\n")
    _write(bundle / "__init__.py", _init_source(integration_id, domain))
    _write(bundle / "provider.py", _provider_source(integration_id, domain, display_name))
    _write(bundle / "config_flow.py", _config_flow_source(integration_id, domain, display_name))
    _write(
        bundle / "docs" / "docs-tree.json",
        json.dumps(_docs_tree_document(), indent=2) + "\n",
    )
    for filename, body in _docs_pages(display_name).items():
        _write(bundle / "docs" / filename, body)
    tests_dir.mkdir(parents=True, exist_ok=True)
    _write(test_path, _test_source(integration_id, domain, display_name))

    curated = _update_curated(repo_root, manifest, display_name)
    if curated is not None:
        created.append(curated)
    assets = _update_assets(repo_root, integration_id)
    if assets is not None:
        created.append(assets)
        created.append(
            repo_root
            / "backend"
            / "app"
            / "extensions"
            / "catalog"
            / "assets"
            / f"{integration_id}.png"
        )
    return created


def _init_source(integration_id: str, domain: str) -> str:
    prefix = _class_prefix(domain)
    return (
        f'"""Bundled T1 integration package for ``{integration_id}``."""\n\n'
        f"from .config_flow import {prefix}ConfigFlow\n"
        f"from .provider import {prefix}Provider\n\n"
        f'__all__ = ["{prefix}ConfigFlow", "{prefix}Provider"]\n'
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("id", help="hyphenated manifest id (e.g. acme-health)")
    parser.add_argument("--name", help="display name (default: title-cased id)")
    parser.add_argument("--description", help="manifest description")
    parser.add_argument("--author", default="Health Assistant Core")
    parser.add_argument(
        "--categories",
        default="data",
        help="comma-separated categories (default: data)",
    )
    parser.add_argument(
        "--capabilities",
        default="sync",
        help="comma-separated capabilities (default: sync)",
    )
    parser.add_argument(
        "--domain",
        action="append",
        default=[],
        help="declared network domain (repeatable; required with the net capability)",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="core repository root (default: this checkout)",
    )
    parser.add_argument("--force", action="store_true", help="overwrite an existing target")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    categories = [item.strip() for item in args.categories.split(",") if item.strip()]
    capabilities = [item.strip() for item in args.capabilities.split(",") if item.strip()]
    try:
        created = scaffold_integration(
            args.repo_root,
            args.id,
            name=args.name,
            description=args.description,
            author=args.author,
            categories=categories,
            capabilities=capabilities,
            domains=list(args.domain),
            force=bool(args.force),
        )
    except ScaffoldError as exc:
        print(f"scaffold: FAILED — {exc}", file=sys.stderr)
        return 1
    for path in created:
        print(f"created: {path}")
    print("scaffold: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
