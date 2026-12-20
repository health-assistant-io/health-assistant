"""Maintainer tooling: integration scaffold + conformance drift gate.

Proves a freshly scaffolded bundled T1 integration passes every conformance
check (including a signed catalog built with a synthetic test key), and that
failing fixtures drift in each checked dimension (manifest/catalog digest,
docs tree page, data-class vocabulary, curated binding).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.extensions.catalog import canonical, signing
from scripts import check_integration_conformance as conformance
from scripts import scaffold_integration as scaffold

REPO_ROOT = Path(__file__).resolve().parents[2]


def _copy_repo(tmp_path: Path) -> Path:
    target = tmp_path / "core"
    shutil.copytree(
        REPO_ROOT / "contracts",
        target / "contracts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copytree(
        REPO_ROOT / "backend" / "app" / "extensions" / "builtin",
        target / "backend" / "app" / "extensions" / "builtin",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copytree(
        REPO_ROOT / "backend" / "app" / "extensions" / "catalog",
        target / "backend" / "app" / "extensions" / "catalog",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    scripts_dir = target / "backend" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "backend" / "scripts" / "generate_integration_catalog.py",
        scripts_dir / "generate_integration_catalog.py",
    )
    (target / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "scripts" / "check-extensions-structure.sh",
        target / "scripts" / "check-extensions-structure.sh",
    )
    services_dir = target / "backend" / "app" / "services"
    services_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "backend" / "app" / "services" / "integration_sync_service.py",
        services_dir / "integration_sync_service.py",
    )
    ai_dir = target / "backend" / "app" / "ai"
    ai_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "backend" / "app" / "ai" / "mcp_client_factory.py",
        ai_dir / "mcp_client_factory.py",
    )
    shutil.copytree(
        REPO_ROOT / "integrations" / "health-assistant-bridge",
        target / "integrations" / "health-assistant-bridge",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    extensions_dir = target / "backend" / "app" / "extensions"
    for vendored in (
        "polite_http.py",
        "contract.py",
        "conformance.py",
        "extension_sources.py",
        "hitl-proposal-kinds.json",
    ):
        shutil.copy2(
            REPO_ROOT / "backend" / "app" / "extensions" / vendored,
            extensions_dir / vendored,
        )
    return target


def _sign_catalog_with_test_key(repo_root: Path, key_file: Path) -> None:
    key = Ed25519PrivateKey.generate()
    key_file.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    raw_public = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    anchor = {
        "schemaVersion": 1,
        "keys": [
            {
                "keyId": "test-key-a",
                "alg": "Ed25519",
                "publicKey": signing.b64url_encode(raw_public),
                "status": "active",
                "notBefore": "2026-01-01T00:00:00Z",
                "notAfter": None,
            }
        ],
    }
    catalog_dir = repo_root / "backend" / "app" / "extensions" / "catalog"
    (catalog_dir / "trust-anchor.json").write_text(
        json.dumps(anchor, indent=2) + "\n", encoding="utf-8"
    )
    script = repo_root / "backend" / "scripts" / "generate_integration_catalog.py"
    spec = importlib.util.spec_from_file_location("_tooling_generator", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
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
    with conformance._patched_catalog_paths(repo_root):
        rc = module._write_catalog(
            argparse.Namespace(sign_key_file=[str(key_file)], catalog=module.CATALOG_FILE)
        )
    assert rc == 0


@pytest.fixture
def isolated_repo(tmp_path: Path) -> Path:
    repo = _copy_repo(tmp_path)
    _sign_catalog_with_test_key(repo, tmp_path / "test-signing-key.pem")
    assert conformance.check_repo(repo) == []
    return repo


def test_repo_conformance_check_passes() -> None:
    assert conformance.check_repo(REPO_ROOT) == []


def test_conformance_cli_check_exit_zero_on_repo() -> None:
    rc = conformance.main(["--check"])
    assert rc == 0


def test_scaffold_passes_conformance_and_structure(isolated_repo: Path, tmp_path: Path) -> None:
    created = scaffold.scaffold_integration(
        isolated_repo,
        "acme-health",
        name="Acme Health",
        description="Sync data from Acme Health devices.",
    )
    paths = {path.relative_to(isolated_repo).as_posix() for path in created}
    assert "backend/app/extensions/builtin/acme_health/manifest.json" in paths
    assert "backend/app/extensions/builtin/acme_health/provider.py" in paths
    assert "backend/app/extensions/builtin/acme_health/config_flow.py" in paths
    assert "backend/app/extensions/builtin/acme_health/docs/docs-tree.json" in paths
    assert "backend/tests/test_integration_acme_health.py" in paths
    manifest = json.loads(
        (isolated_repo / "backend/app/extensions/builtin/acme_health/manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["id"] == "acme-health"
    assert manifest["docs"] == "docs/docs-tree.json"

    curated = json.loads(
        (isolated_repo / "backend/app/extensions/catalog/curated.json").read_text(encoding="utf-8")
    )
    assert any(item["id"] == "acme-health" for item in curated["integrations"])
    assets = json.loads(
        (isolated_repo / "backend/app/extensions/catalog/assets/manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert any(item["id"] == "acme-health" for item in assets["assets"])

    _sign_catalog_with_test_key(isolated_repo, tmp_path / "test-signing-key-2.pem")
    assert conformance.check_repo(isolated_repo) == []


def test_scaffold_rejects_bad_ids_and_duplicates(isolated_repo: Path) -> None:
    with pytest.raises(scaffold.ScaffoldError):
        scaffold.scaffold_integration(isolated_repo, "Bad_ID")
    with pytest.raises(scaffold.ScaffoldError):
        scaffold.scaffold_integration(isolated_repo, "host-internal")
    with pytest.raises(scaffold.ScaffoldError):
        scaffold.scaffold_integration(isolated_repo, "net-only", capabilities=["net"], domains=[])
    with pytest.raises(scaffold.ScaffoldError):
        scaffold.scaffold_integration(isolated_repo, "withings")


def test_conformance_detects_manifest_docs_and_vocabulary_drift(isolated_repo: Path) -> None:
    manifest_path = isolated_repo / "backend/app/extensions/builtin/webhook/manifest.json"
    original = manifest_path.read_text(encoding="utf-8")
    manifest = json.loads(original)
    manifest["version"] = "9.9.9"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    problems = conformance.check_repo(isolated_repo)
    assert any("catalog" in problem for problem in problems)
    manifest_path.write_text(original, encoding="utf-8")

    docs_page = isolated_repo / "backend/app/extensions/builtin/withings/docs/overview.md"
    docs_page.unlink()
    problems = conformance.check_repo(isolated_repo)
    assert any("overview.md" in problem for problem in problems)
    docs_page.write_text("# Overview\n", encoding="utf-8")

    manifest = json.loads(original)
    manifest["itemSchema"]["properties"]["bogus_data_class"] = {"type": "string"}
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    problems = conformance.check_repo(isolated_repo)
    assert any("bogus_data_class" in problem for problem in problems)


def test_conformance_detects_curated_and_layout_drift(isolated_repo: Path) -> None:
    curated_path = isolated_repo / "backend/app/extensions/catalog/curated.json"
    curated = json.loads(curated_path.read_text(encoding="utf-8"))
    curated["integrations"] = [item for item in curated["integrations"] if item["id"] != "withings"]
    curated_path.write_text(json.dumps(curated, indent=2) + "\n", encoding="utf-8")
    problems = conformance.check_repo(isolated_repo)
    assert any("curated.json is missing bundled entries" in problem for problem in problems)

    provider = isolated_repo / "backend/app/extensions/builtin/dev_dummy/provider.py"
    provider.unlink()
    problems = conformance.check_repo(isolated_repo)
    assert any("missing required file provider.py" in problem for problem in problems)


def test_conformance_fails_when_structure_script_is_missing(isolated_repo: Path) -> None:
    (isolated_repo / "scripts" / "check-extensions-structure.sh").unlink()
    problems = conformance.check_repo(isolated_repo)
    assert any("check-extensions-structure.sh is missing" in problem for problem in problems)


def test_catalog_document_is_strict_canonical(isolated_repo: Path) -> None:
    catalog_file = isolated_repo / "backend/app/extensions/catalog/catalog.json"
    document = canonical.loads_strict(catalog_file.read_bytes())
    assert canonical.canonical_bytes(document["signed"])
