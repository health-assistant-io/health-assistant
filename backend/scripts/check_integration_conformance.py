#!/usr/bin/env python3
"""Conformance check for bundled T1 integrations.

Validates every integration under ``backend/app/extensions/builtin/`` (or one
``--integration``) against:

* the manifest registration contract (schema + host profile + i18n + docs);
* the required bundle layout and provider/config-flow classes;
* the closed capabilities and data-class vocabularies;
* the extension docs tree (when declared) and its pages;
* catalog bindings: curated metadata entry + bundled asset + the signed
  catalog entry's manifest digest/version/capabilities, plus the deterministic
  generator drift gate (``generate_integration_catalog.py --check``);
* the extension structure probe.

Usage (from ``backend/``)::

    uv run python scripts/check_integration_conformance.py --check

``--check`` exits non-zero on any drift/problem (CI gate). Without it the
report still prints but exits 0.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.extensions import contract
from app.extensions.capabilities import DATA_CLASS_PERMISSIONS
from app.extensions.catalog import canonical, parse_catalog, signing

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_CLASS_VOCABULARY = frozenset(DATA_CLASS_PERMISSIONS)
_PRE_D24_PATHS = (
    "backend/app/core/integration_registry.py",
    "integrations/base.py",
    "integrations/sdk",
)


class ConformanceError(Exception):
    """A local input could not be read or validated."""


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConformanceError(f"cannot read {path}") from exc


def _load_contract_set(
    contracts_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    schema = _load_json(contracts_dir / "extension-manifest.schema.json")
    docs_schema = _load_json(contracts_dir / "docs-tree.schema.json")
    charter = _load_json(contracts_dir / "extension-charter.json")
    profile = None
    for candidate in charter.get("hostProfiles", {}).get("profiles", []):
        if candidate.get("product") == "health-assistant":
            profile = candidate
            break
    if profile is None:
        raise ConformanceError("no health-assistant host profile in the charter")
    return schema, docs_schema, charter, profile


def _class_domains(source: str) -> dict[str, set[str]]:
    """Map base class name → domains declared by subclasses in ``source``."""
    result: dict[str, set[str]] = {"BaseHealthProvider": set(), "BaseConfigFlow": set()}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return result
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        bases = {
            base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
            for base in node.bases
        }
        for base_name in result:
            if base_name not in bases:
                continue
            for statement in node.body:
                if (
                    isinstance(statement, ast.Assign)
                    and isinstance(statement.value, ast.Constant)
                    and isinstance(statement.value.value, str)
                ):
                    for target in statement.targets:
                        if isinstance(target, ast.Name) and target.id == "domain":
                            result[base_name].add(statement.value.value)
    return result


def check_bundle(
    bundle_dir: Path,
    *,
    schema: Mapping[str, Any],
    docs_schema: Mapping[str, Any],
    charter: Mapping[str, Any],
    profile: Mapping[str, Any],
) -> list[str]:
    """Every conformance problem for one bundled integration directory."""
    problems: list[str] = []
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        return ["missing manifest.json"]
    try:
        raw = manifest_path.read_bytes()
    except OSError:
        return ["manifest.json is unreadable"]
    try:
        manifest = canonical.loads_strict(raw)
    except canonical.CanonicalJSONError:
        return ["manifest.json is not strict JSON"]
    if not isinstance(manifest, Mapping):
        return ["manifest.json is not an object"]
    problems.extend(
        contract.validate_registration(
            manifest,
            schema=schema,
            bundled=True,
            profile=profile,
            docs_root=bundle_dir,
            docs_schema=docs_schema,
            charter=charter,
            byte_size=len(raw),
        )
    )
    integration_id = manifest.get("id")
    if isinstance(integration_id, str):
        expected_folder = integration_id.replace("-", "_")
        if bundle_dir.name != expected_folder:
            problems.append(
                f"folder {bundle_dir.name!r} does not match manifest id "
                f"{integration_id!r} (expected {expected_folder!r})"
            )
    else:
        problems.append("manifest has no valid id")

    for required in ("provider.py", "config_flow.py"):
        if not (bundle_dir / required).is_file():
            problems.append(f"missing required file {required}")
    provider_path = bundle_dir / "provider.py"
    if provider_path.is_file():
        domains = _class_domains(provider_path.read_text(encoding="utf-8"))
        expected_domain = bundle_dir.name
        if expected_domain not in domains["BaseHealthProvider"]:
            problems.append(
                "provider.py must define a BaseHealthProvider subclass with "
                f"domain = {expected_domain!r}"
            )
    flow_path = bundle_dir / "config_flow.py"
    if flow_path.is_file():
        domains = _class_domains(flow_path.read_text(encoding="utf-8"))
        expected_domain = bundle_dir.name
        if expected_domain not in domains["BaseConfigFlow"]:
            problems.append(
                "config_flow.py must define a BaseConfigFlow subclass with "
                f"domain = {expected_domain!r}"
            )

    item_schema = manifest.get("itemSchema")
    properties = item_schema.get("properties") if isinstance(item_schema, Mapping) else None
    if isinstance(properties, Mapping):
        unknown = sorted(str(key) for key in properties if str(key) not in DATA_CLASS_VOCABULARY)
        if unknown:
            problems.append(
                "itemSchema declares unknown data class(es): "
                + ", ".join(unknown)
                + " (known: "
                + ", ".join(sorted(DATA_CLASS_VOCABULARY))
                + ")"
            )

    capabilities = [str(c) for c in (manifest.get("capabilities") or [])]
    charter_caps = {
        str(entry.get("id"))
        for entry in charter.get("capabilities", [])
        if isinstance(entry, Mapping) and entry.get("id")
    }
    unknown_caps = sorted(set(capabilities) - charter_caps)
    if unknown_caps:
        problems.append("capabilities outside the charter vocabulary: " + ", ".join(unknown_caps))

    docs_pointer = manifest.get("docs")
    docs_tree_path = bundle_dir / "docs" / "docs-tree.json"
    if docs_pointer is not None:
        if docs_pointer != "docs/docs-tree.json":
            problems.append(f"docs pointer must be 'docs/docs-tree.json', got {docs_pointer!r}")
        if not docs_tree_path.is_file():
            problems.append("docs pointer declared but docs/docs-tree.json is missing")
        else:
            try:
                tree = _load_json(docs_tree_path)
            except ConformanceError as exc:
                problems.append(str(exc))
            else:
                tree_err = contract.validate(docs_schema, tree, docs_schema)
                if tree_err is not None:
                    problems.append(f"docs-tree: {tree_err}")
                docs_dir = docs_tree_path.parent
                problems.extend(
                    f"docs-tree: {item}"
                    for item in contract.docs_tree_semantics(
                        tree,
                        exists=lambda ref: (docs_dir / ref).is_file(),
                    )
                )
                categories = tree.get("categories") if isinstance(tree, Mapping) else None
                if not isinstance(categories, list) or not categories:
                    problems.append("docs-tree: at least one docs category is required")
    elif docs_tree_path.is_file():
        try:
            tree = _load_json(docs_tree_path)
        except ConformanceError as exc:
            problems.append(str(exc))
        else:
            tree_err = contract.validate(docs_schema, tree, docs_schema)
            if tree_err is not None:
                problems.append(f"docs-tree: {tree_err}")

    return sorted(dict.fromkeys(problems))


def _bundle_manifests(builtin_dir: Path) -> list[tuple[Path, dict[str, Any], bytes]]:
    bundles: list[tuple[Path, dict[str, Any], bytes]] = []
    if not builtin_dir.is_dir():
        return bundles
    for bundle_dir in sorted(builtin_dir.iterdir()):
        manifest_path = bundle_dir / "manifest.json"
        if not bundle_dir.is_dir() or not manifest_path.is_file():
            continue
        raw = manifest_path.read_bytes()
        try:
            manifest = json.loads(raw)
        except json.JSONDecodeError:
            bundles.append((bundle_dir, {}, raw))
            continue
        if not isinstance(manifest, dict):
            manifest = {}
        bundles.append((bundle_dir, manifest, raw))
    return bundles


def _catalog_dir(repo_root: Path) -> Path:
    return repo_root / "backend" / "app" / "extensions" / "catalog"


def _check_catalog_bindings(
    repo_root: Path,
    bundles: list[tuple[Path, dict[str, Any], bytes]],
    *,
    only_id: str | None = None,
) -> list[str]:
    problems: list[str] = []
    catalog_dir = _catalog_dir(repo_root)
    curated_path = catalog_dir / "curated.json"
    catalog_file = catalog_dir / "catalog.json"
    if not curated_path.is_file():
        return ["curated.json is missing"]
    if not catalog_file.is_file():
        return ["catalog.json is missing"]
    try:
        curated = _load_json(curated_path)
        catalog_document = canonical.loads_strict(catalog_file.read_bytes())
    except (ConformanceError, canonical.CanonicalJSONError) as exc:
        return [f"catalog metadata unreadable: {exc}"]
    curated_entries = {
        str(item.get("id")): item
        for item in curated.get("integrations", [])
        if isinstance(item, Mapping)
    }
    signed = catalog_document.get("signed") if isinstance(catalog_document, Mapping) else None
    raw_entries = signed.get("integrations") if isinstance(signed, Mapping) else None
    catalog_entries = {
        str(item.get("id")): item for item in (raw_entries or []) if isinstance(item, Mapping)
    }
    bundle_ids = {str(manifest.get("id")) for _, manifest, _ in bundles if manifest.get("id")}
    curated_bundled = {
        key for key, item in curated_entries.items() if item.get("availability") == "bundled"
    }
    if only_id is None:
        missing_curated = sorted(bundle_ids - curated_bundled)
        if missing_curated:
            problems.append(
                "curated.json is missing bundled entries: " + ", ".join(missing_curated)
            )
        extra_curated = sorted(curated_bundled - bundle_ids)
        if extra_curated:
            problems.append(
                "curated.json lists bundled entries with no manifest: " + ", ".join(extra_curated)
            )
    for _bundle_dir, manifest, raw in bundles:
        integration_id = manifest.get("id")
        if not isinstance(integration_id, str):
            continue
        if only_id is not None and integration_id != only_id:
            continue
        if integration_id not in curated_entries:
            problems.append(f"{integration_id}: missing curated.json entry")
        elif curated_entries[integration_id].get("availability") != "bundled":
            problems.append(f"{integration_id}: curated entry must be availability 'bundled'")
        entry = catalog_entries.get(integration_id)
        if entry is None:
            problems.append(f"{integration_id}: missing signed catalog entry")
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if entry.get("manifestDigest") != digest:
            problems.append(f"{integration_id}: catalog manifestDigest does not match raw manifest")
        if entry.get("version") != manifest.get("version"):
            problems.append(f"{integration_id}: catalog version does not match manifest")
        manifest_data_classes = sorted(
            str(key)
            for key in (
                (manifest.get("itemSchema") or {}).get("properties", {})
                if isinstance(manifest.get("itemSchema"), Mapping)
                else {}
            )
        )
        if list(entry.get("dataClasses") or []) != manifest_data_classes:
            problems.append(f"{integration_id}: catalog dataClasses do not match itemSchema")
        if list(entry.get("capabilities") or []) != list(manifest.get("capabilities") or []):
            problems.append(f"{integration_id}: catalog capabilities do not match manifest")
        curated_entry = curated_entries.get(integration_id)
        if isinstance(curated_entry, Mapping):
            icon = curated_entry.get("icon")
            if not isinstance(icon, str):
                problems.append(f"{integration_id}: curated entry has no icon asset id")
            elif entry.get("icon") != icon:
                problems.append(f"{integration_id}: catalog icon disagrees with curated entry")
    return problems


@contextlib.contextmanager
def _patched_catalog_paths(repo_root: Path):
    catalog_dir = _catalog_dir(repo_root)
    builtin_dir = repo_root / "backend" / "app" / "extensions" / "builtin"
    saved_builtin = parse_catalog.BUILTIN_DIR
    saved_assets_dir = parse_catalog.assets_dir
    saved_assets_manifest = parse_catalog.assets_manifest_path
    parse_catalog.BUILTIN_DIR = builtin_dir
    parse_catalog.assets_dir = lambda: catalog_dir / "assets"
    parse_catalog.assets_manifest_path = lambda: catalog_dir / "assets" / "manifest.json"
    try:
        yield
    finally:
        parse_catalog.BUILTIN_DIR = saved_builtin
        parse_catalog.assets_dir = saved_assets_dir
        parse_catalog.assets_manifest_path = saved_assets_manifest


def _run_generator_check(repo_root: Path) -> list[str]:
    script = repo_root / "backend" / "scripts" / "generate_integration_catalog.py"
    if not script.is_file():
        return ["generate_integration_catalog.py is missing"]
    spec = importlib.util.spec_from_file_location(
        f"_conformance_generator_{uuid.uuid4().hex}", script
    )
    if spec is None or spec.loader is None:
        return ["generate_integration_catalog.py could not be loaded"]
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # pragma: no cover - defensive
        return [f"generate_integration_catalog.py import failed: {exc}"]
    catalog_dir = _catalog_dir(repo_root)
    module.BACKEND_ROOT = repo_root / "backend"
    module.CORE_ROOT = repo_root
    module.BUILTIN_DIR = repo_root / "backend" / "app" / "extensions" / "builtin"
    module.CATALOG_DIR = catalog_dir
    module.CURATED_FILE = catalog_dir / "curated.json"
    module.CATALOG_FILE = catalog_dir / "catalog.json"
    module.DEVICES_FILE = catalog_dir / "devices.json"
    module.SNAPSHOT_FILE = catalog_dir / "baseline.snapshot.json"
    module.TRUST_ANCHOR_FILE = catalog_dir / "trust-anchor.json"
    module.CONTRACTS_DIR = repo_root / "contracts"
    stdout = io.StringIO()
    stderr = io.StringIO()
    with (
        _patched_catalog_paths(repo_root),
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
    ):
        try:
            rc = module._check_catalog(
                argparse.Namespace(catalog=module.CATALOG_FILE, sign_key_file=[])
            )
        except (
            signing.CatalogVerificationError,
            module.CatalogBuildError,
            canonical.CanonicalJSONError,
            OSError,
        ) as exc:
            return [f"catalog generator check failed: {exc}"]
    if rc != 0:
        detail = stderr.getvalue().strip().splitlines()
        return [f"catalog generator check failed: {detail[0] if detail else rc}"]
    return []


def _check_structure_shell(repo_root: Path) -> list[str]:
    problems: list[str] = []
    for relative in _PRE_D24_PATHS:
        if (repo_root / relative).exists():
            problems.append(f"pre-D24 path still present: {relative}")
    for required in (
        "backend/app/services/integration_sync_service.py",
        "backend/app/extensions/builtin",
    ):
        if not (repo_root / required).exists():
            problems.append(f"required structure path is missing: {required}")
    script = repo_root / "scripts" / "check-extensions-structure.sh"
    if not script.is_file():
        problems.append("check-extensions-structure.sh is missing — the structure probe cannot run")
        return problems
    proc = subprocess.run(
        ["bash", str(script), "--strict"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        lines = [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()]
        problems.append("check-extensions-structure.sh failed: " + "; ".join(lines[:5]))
    return problems


def check_repo(
    repo_root: Path,
    *,
    integration_id: str | None = None,
    run_structure_shell: bool = True,
    check_catalog: bool = True,
) -> list[str]:
    """Run every conformance check against a core repository root."""
    repo_root = repo_root.resolve()
    contracts_dir = repo_root / "contracts"
    try:
        schema, docs_schema, charter, profile = _load_contract_set(contracts_dir)
    except ConformanceError as exc:
        return [str(exc)]
    builtin_dir = repo_root / "backend" / "app" / "extensions" / "builtin"
    bundles = _bundle_manifests(builtin_dir)
    if not bundles:
        return [f"no bundled manifests found under {builtin_dir}"]
    selected = bundles
    if integration_id is not None:
        selected = [
            item
            for item in bundles
            if item[1].get("id") == integration_id
            or item[0].name == integration_id
            or item[0].name == integration_id.replace("-", "_")
        ]
        if not selected:
            return [f"integration {integration_id!r} not found under builtin/"]
    problems: list[str] = []
    for bundle_dir, _, _ in selected:
        for problem in check_bundle(
            bundle_dir,
            schema=schema,
            docs_schema=docs_schema,
            charter=charter,
            profile=profile,
        ):
            problems.append(f"{bundle_dir.name}: {problem}")
    if run_structure_shell:
        problems.extend(f"structure: {problem}" for problem in _check_structure_shell(repo_root))
    if check_catalog:
        problems.extend(
            f"catalog: {problem}"
            for problem in _check_catalog_bindings(repo_root, bundles, only_id=integration_id)
        )
        problems.extend(f"catalog: {problem}" for problem in _run_generator_check(repo_root))
    return problems


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit non-zero on any drift/problem (CI gate)",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="core repository root (default: this checkout)",
    )
    parser.add_argument(
        "--integration",
        help="check only one integration id or domain",
    )
    parser.add_argument(
        "--skip-structure-script",
        action="store_true",
        help="skip the shell structure probe (isolated fixture trees)",
    )
    parser.add_argument(
        "--skip-catalog",
        action="store_true",
        help="skip catalog bindings and generator check (draft bundle only)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    problems = check_repo(
        args.repo_root,
        integration_id=args.integration,
        run_structure_shell=not args.skip_structure_script,
        check_catalog=not args.skip_catalog,
    )
    if problems:
        for problem in problems:
            print(f"integration conformance: {problem}", file=sys.stderr)
        print(f"integration conformance: FAILED ({len(problems)} problem(s))", file=sys.stderr)
        return 1 if args.check else 0
    print("integration conformance: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
