#!/usr/bin/env python3
"""Generate or check the signed official integration catalog artifact.

The catalog payload is deterministic: curated metadata from
``app/extensions/catalog/curated.json``, manifest bytes from each bundled
``manifest.json``, the bundled device catalog, revocations and the frozen
baseline snapshot digest are assembled in canonical JSON and signed with
Ed25519 (ADR-0089 §1-§2, §6). Private signing keys never enter the repository;
only the release job holds one.

Usage (from ``backend/``)::

    # Release/local signing: append signature(s) with a PEM or raw 32-byte key
    uv run python scripts/generate_integration_catalog.py --write \
        --sign-key-file /path/to/catalog-signing-key.pem

    # CI drift gate: regenerate the payload, verify the committed signature(s)
    # against trust-anchor.json and check manifest/snapshot consistency
    uv run python scripts/generate_integration_catalog.py --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.extensions import contract
from app.extensions.catalog import baseline, canonical, parse_catalog, signing
from app.extensions.catalog.device_catalog import (
    PLANNED_INTEGRATION_IDS,
    parse_device_catalog,
)
from app.extensions.catalog.device_catalog import (
    CatalogError as DeviceCatalogError,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
CORE_ROOT = BACKEND_ROOT.parent
BUILTIN_DIR = BACKEND_ROOT / "app" / "extensions" / "builtin"
CATALOG_DIR = BACKEND_ROOT / "app" / "extensions" / "catalog"
CURATED_FILE = CATALOG_DIR / "curated.json"
CATALOG_FILE = CATALOG_DIR / "catalog.json"
DEVICES_FILE = CATALOG_DIR / "devices.json"
SNAPSHOT_FILE = CATALOG_DIR / "baseline.snapshot.json"
TRUST_ANCHOR_FILE = CATALOG_DIR / "trust-anchor.json"
CONTRACTS_DIR = CORE_ROOT / "contracts"
_CURATED_KEYS = frozenset(
    {
        "id",
        "tier",
        "availability",
        "categories",
        "display",
        "icon",
        "screenshots",
        "docs",
        "links",
    }
)


class CatalogBuildError(Exception):
    """The local generator inputs are inconsistent or unreadable."""


@dataclass(frozen=True)
class BuiltinManifest:
    name: str
    extension_id: str
    raw: bytes
    manifest: dict[str, Any]
    digest: str


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogBuildError(f"cannot read {path.name}") from exc


def _load_contract_set() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    schema = _load_json(CONTRACTS_DIR / "extension-manifest.schema.json")
    docs_schema = _load_json(CONTRACTS_DIR / "docs-tree.schema.json")
    charter = _load_json(CONTRACTS_DIR / "extension-charter.json")
    profile = None
    for candidate in charter.get("hostProfiles", {}).get("profiles", []):
        if candidate.get("product") == "health-assistant":
            profile = candidate
            break
    if profile is None:
        raise CatalogBuildError("no health-assistant host profile in the vendored charter")
    return schema, docs_schema, charter, profile


def load_builtin_manifests() -> dict[str, BuiltinManifest]:
    """Load and registration-validate every bundled manifest (raw bytes + envelope)."""
    schema, docs_schema, charter, profile = _load_contract_set()
    manifests: dict[str, BuiltinManifest] = {}
    for item_path in sorted(BUILTIN_DIR.iterdir()):
        manifest_path = item_path / "manifest.json"
        if not item_path.is_dir() or not manifest_path.is_file():
            continue
        try:
            raw = manifest_path.read_bytes()
            manifest = canonical.loads_strict(raw)
        except (OSError, canonical.CanonicalJSONError) as exc:
            raise CatalogBuildError(f"bundled manifest unreadable: {item_path.name}") from exc
        if not isinstance(manifest, Mapping):
            raise CatalogBuildError(f"bundled manifest is not an object: {item_path.name}")
        problems = contract.validate_registration(
            manifest,
            schema=schema,
            bundled=True,
            profile=profile,
            docs_root=item_path,
            docs_schema=docs_schema,
            charter=charter,
            byte_size=len(raw),
        )
        if problems:
            raise CatalogBuildError(
                f"bundled manifest invalid ({item_path.name}): {problems[0][:200]}"
            )
        extension_id = manifest.get("id")
        if not isinstance(extension_id, str):
            raise CatalogBuildError(f"bundled manifest has no id: {item_path.name}")
        if extension_id in manifests:
            raise CatalogBuildError("duplicate bundled manifest id")
        manifests[extension_id] = BuiltinManifest(
            name=item_path.name,
            extension_id=extension_id,
            raw=raw,
            manifest=dict(manifest),
            digest=hashlib.sha256(raw).hexdigest(),
        )
    if not manifests:
        raise CatalogBuildError("no bundled manifests found")
    return manifests


def _load_curated() -> dict[str, Any]:
    try:
        raw = CURATED_FILE.read_bytes()
        document = canonical.loads_strict(raw)
    except (OSError, canonical.CanonicalJSONError) as exc:
        raise CatalogBuildError("curated.json is unreadable or invalid") from exc
    if not isinstance(document, Mapping):
        raise CatalogBuildError("curated.json must be an object")
    if set(document.keys()) != {
        "schemaVersion",
        "catalogVersion",
        "generatedAt",
        "integrations",
        "revocations",
    }:
        raise CatalogBuildError("curated.json has an invalid shape")
    schema = document.get("schemaVersion")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != 1:
        raise CatalogBuildError("curated.json has an unsupported schemaVersion")
    if not isinstance(document.get("catalogVersion"), str):
        raise CatalogBuildError("curated.json catalogVersion must be a string")
    try:
        signing.normalize_timestamp(document.get("generatedAt"))
    except ValueError as exc:
        raise CatalogBuildError("curated.json generatedAt is invalid") from exc
    integrations = document.get("integrations")
    if not isinstance(integrations, list) or not integrations:
        raise CatalogBuildError("curated.json integrations must be a non-empty list")
    seen: set[str] = set()
    for item in integrations:
        if not isinstance(item, Mapping) or set(item.keys()) != _CURATED_KEYS:
            raise CatalogBuildError("curated.json integration entry has an invalid shape")
        entry_id = item.get("id")
        if not isinstance(entry_id, str):
            raise CatalogBuildError("curated.json integration id must be a string")
        if entry_id in seen:
            raise CatalogBuildError("curated.json has duplicate integration ids")
        seen.add(entry_id)
        if item.get("availability") not in ("bundled", "planned"):
            raise CatalogBuildError("curated.json integration has an invalid availability")
    revocations = document.get("revocations")
    if not isinstance(revocations, list):
        raise CatalogBuildError("curated.json revocations must be a list")
    return dict(document)


def _load_devices() -> dict[str, Any]:
    try:
        raw = DEVICES_FILE.read_bytes()
        document = canonical.loads_strict(raw)
    except (OSError, canonical.CanonicalJSONError) as exc:
        raise CatalogBuildError("devices.json is unreadable or invalid") from exc
    if not isinstance(document, dict):
        raise CatalogBuildError("devices.json must be an object")
    return document


def _data_classes(manifest: Mapping[str, Any]) -> list[str]:
    item_schema = manifest.get("itemSchema")
    properties = item_schema.get("properties") if isinstance(item_schema, Mapping) else None
    if not isinstance(properties, Mapping):
        return []
    return sorted(str(key) for key in properties)


def _entry_revoked(
    revocations: list[Any],
    entry_id: str,
    manifest_digest: str | None,
    version: str | None,
) -> bool:
    for revocation in revocations:
        if not isinstance(revocation, Mapping) or revocation.get("id") != entry_id:
            continue
        selector_digest = revocation.get("manifestDigest")
        selector_version = revocation.get("version")
        if selector_digest is not None and selector_digest != manifest_digest:
            continue
        if selector_version is not None and selector_version != version:
            continue
        return True
    return False


def build_signed_payload() -> tuple[dict[str, Any], dict[str, BuiltinManifest], dict[str, str]]:
    """Assemble the deterministic signed payload and image manifest digests."""
    manifests = load_builtin_manifests()
    curated = _load_curated()
    devices = _load_devices()
    manifest_ids = frozenset(manifests)
    planned_ids = frozenset(PLANNED_INTEGRATION_IDS)
    if manifest_ids & planned_ids:
        raise CatalogBuildError("a planned integration id collides with a bundled manifest")
    try:
        parse_device_catalog(
            devices,
            known_integration_ids=manifest_ids | planned_ids,
        )
    except DeviceCatalogError as exc:
        raise CatalogBuildError(f"devices.json is invalid: {str(exc)[:200]}") from exc
    curated_by_id = {item["id"]: item for item in curated["integrations"]}
    bundled_curated = frozenset(
        key for key, item in curated_by_id.items() if item["availability"] == "bundled"
    )
    planned_curated = frozenset(
        key for key, item in curated_by_id.items() if item["availability"] == "planned"
    )
    if bundled_curated != manifest_ids:
        raise CatalogBuildError("curated.json bundled entries do not match the bundled manifests")
    if planned_curated != planned_ids:
        raise CatalogBuildError("curated.json planned stubs do not match PLANNED_INTEGRATION_IDS")
    snapshot = baseline.load_baseline_snapshot(SNAPSHOT_FILE)
    snapshot_digest = baseline.baseline_snapshot_digest(SNAPSHOT_FILE)
    raw_revocations = list(curated["revocations"])
    entries: list[dict[str, Any]] = []
    for entry_id in sorted(curated_by_id):
        item = curated_by_id[entry_id]
        if item["availability"] == "bundled":
            builtin = manifests[entry_id]
            manifest = builtin.manifest
            version = manifest.get("version")
            manifest_digest: str | None = builtin.digest
            api_version = manifest.get("apiVersion")
            kind_version = manifest.get("kindVersion")
            kind = manifest.get("kind")
            capabilities = list(manifest.get("capabilities") or [])
            data_classes = _data_classes(manifest)
        else:
            version = None
            manifest_digest = None
            api_version = contract.ENVELOPE_API_VERSION
            kind_version = 1
            kind = "connector"
            capabilities = []
            data_classes = []
        entry: dict[str, Any] = {
            "id": entry_id,
            "version": version,
            "tier": item["tier"],
            "availability": item["availability"],
            "manifestDigest": manifest_digest,
            "checksum": "",
            "apiVersion": api_version,
            "kindVersion": kind_version,
            "kind": kind,
            "categories": list(item["categories"]),
            "capabilities": capabilities,
            "dataClasses": data_classes,
            "display": dict(item["display"]),
            "icon": item["icon"],
            "screenshots": list(item["screenshots"]),
            "docs": item["docs"],
            "links": list(item["links"]),
            "updateMode": "bundled-with-core",
            "revoked": _entry_revoked(raw_revocations, entry_id, manifest_digest, version),
        }
        entry["checksum"] = parse_catalog.entry_checksum(entry)
        entries.append(entry)
    signed = {
        "schemaVersion": parse_catalog.ENVELOPE_SCHEMA_VERSION,
        "catalogSchemaVersion": parse_catalog.CATALOG_SCHEMA_VERSION,
        "catalogVersion": curated["catalogVersion"],
        "generatedAt": signing.normalize_timestamp(curated["generatedAt"]),
        "baselineSnapshotDigest": snapshot_digest,
        "integrations": entries,
        "devices": devices,
        "revocations": raw_revocations,
    }
    if not snapshot.order:
        raise CatalogBuildError("baseline snapshot is empty")
    return signed, manifests, {mid: item.digest for mid, item in manifests.items()}


def _sign_payload(
    signed: Mapping[str, Any],
    key_files: Iterable[str | Path],
    anchor: signing.TrustAnchor,
) -> list[dict[str, str]]:
    signatures: list[dict[str, str]] = []
    seen_key_ids: set[str] = set()
    for key_file in key_files:
        private_key = signing.load_private_signing_key(key_file)
        public_bytes = signing.private_key_public_bytes(private_key)
        matching_key_id = None
        for key_id in anchor.order:
            key = anchor.get(key_id)
            if key is not None and key.public_key_bytes == public_bytes:
                matching_key_id = key_id
                break
        if matching_key_id is None:
            raise CatalogBuildError("signing key does not match a trust-anchor key")
        if matching_key_id in seen_key_ids:
            raise CatalogBuildError("duplicate signing key")
        seen_key_ids.add(matching_key_id)
        signatures.append(signing.make_signature_entry(signed, matching_key_id, private_key))
        if len(signatures) > signing.MAX_SIGNATURES:
            raise CatalogBuildError("too many signatures (max 2)")
    if not signatures:
        raise CatalogBuildError("--write requires at least one --sign-key-file")
    return signatures


def _referenced_asset_ids(signed: Mapping[str, Any]) -> frozenset[str]:
    referenced: set[str] = set()
    for entry in signed.get("integrations", []):
        if isinstance(entry, Mapping):
            if isinstance(entry.get("icon"), str):
                referenced.add(entry["icon"])
            for screenshot in entry.get("screenshots", []):
                if isinstance(screenshot, str):
                    referenced.add(screenshot)
    devices = signed.get("devices")
    raw_devices = devices.get("devices") if isinstance(devices, Mapping) else None
    if isinstance(raw_devices, list):
        for device in raw_devices:
            if isinstance(device, Mapping) and isinstance(device.get("icon"), str):
                referenced.add(device["icon"])
    return frozenset(referenced)


def _render_envelope(envelope: Mapping[str, Any]) -> bytes:
    try:
        return canonical.canonical_bytes(envelope) + b"\n"
    except canonical.CanonicalJSONError as exc:
        raise CatalogBuildError("catalog envelope is not canonical JSON") from exc


def _write_catalog(args: argparse.Namespace) -> int:
    if not args.sign_key_file:
        raise CatalogBuildError("--write requires --sign-key-file")
    anchor = signing.load_trust_anchor(TRUST_ANCHOR_FILE)
    assets = parse_catalog.load_asset_manifest()
    signed, manifests, digest_map = build_signed_payload()
    referenced = _referenced_asset_ids(signed)
    missing_assets = referenced - assets.ids()
    if missing_assets:
        raise CatalogBuildError("catalog references an asset id missing from assets/manifest.json")
    signatures = _sign_payload(signed, args.sign_key_file, anchor)
    envelope = {"signed": signed, "signatures": signatures}
    rendered = _render_envelope(envelope)
    parse_catalog.load_verified_catalog(
        rendered,
        anchor,
        assets=assets,
        bundled_manifest_digests=digest_map,
        bundled_integration_ids=manifests.keys(),
    )
    args.catalog.write_bytes(rendered)
    print(
        "integration catalog written "
        f"({len(signed['integrations'])} integrations, "
        f"{len(signed['devices'].get('devices', []))} devices, "
        f"{len(signatures)} signature(s))"
    )
    return 0


def _check_catalog(args: argparse.Namespace) -> int:
    anchor = signing.load_trust_anchor(TRUST_ANCHOR_FILE)
    assets = parse_catalog.load_asset_manifest()
    signed, manifests, digest_map = build_signed_payload()
    referenced = _referenced_asset_ids(signed)
    missing_assets = referenced - assets.ids()
    if missing_assets:
        raise CatalogBuildError("catalog references an asset id missing from assets/manifest.json")
    snapshot = baseline.load_baseline_snapshot(SNAPSHOT_FILE)
    snapshot_digest = baseline.baseline_snapshot_digest(SNAPSHOT_FILE)
    if signed["baselineSnapshotDigest"] != snapshot_digest:
        raise CatalogBuildError("baseline snapshot digest moved")
    if snapshot.raw_digest != snapshot_digest:
        raise CatalogBuildError("baseline snapshot digest mismatch")
    catalog = parse_catalog.load_verified_catalog(
        args.catalog,
        anchor,
        assets=assets,
        bundled_manifest_digests=digest_map,
        bundled_integration_ids=manifests.keys(),
    )
    expected_canonical = canonical.canonical_bytes(signed)
    if catalog.signed_canonical != expected_canonical:
        print(
            "integration catalog DRIFT — regenerate with "
            "`uv run python scripts/generate_integration_catalog.py --write --sign-key-file <key>`",
            file=sys.stderr,
        )
        return 1
    if catalog.baseline_snapshot_digest != snapshot_digest:
        print("integration catalog DRIFT — baseline snapshot digest mismatch", file=sys.stderr)
        return 1
    for extension_id, builtin in sorted(manifests.items()):
        entry = catalog.integrations.get(extension_id)
        if entry is None:
            print(
                f"integration catalog DRIFT — missing bundled entry {extension_id}",
                file=sys.stderr,
            )
            return 1
        if entry.manifest_digest != builtin.digest:
            print(
                f"integration catalog DRIFT — manifest digest mismatch for {extension_id}",
                file=sys.stderr,
            )
            return 1
    print(
        "integration catalog: OK "
        f"({len(catalog.integration_order)} integrations, "
        f"{len(catalog.devices.order)} devices, "
        f"catalogVersion {catalog.catalog_version}, "
        f"verified key(s) {', '.join(catalog.verified_key_ids)})"
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--write",
        action="store_true",
        help="build + sign the catalog and write it to the catalog path",
    )
    group.add_argument(
        "--check",
        action="store_true",
        help="verify the committed catalog signature and detect drift (CI gate)",
    )
    parser.add_argument(
        "--sign-key-file",
        action="append",
        default=[],
        help="PEM or raw 32-byte Ed25519 private key file (1-2, --write only)",
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=CATALOG_FILE,
        help="catalog artifact path (default: app/extensions/catalog/catalog.json)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.write and not args.check:
        parser.print_help()
        return 2
    if args.check and args.sign_key_file:
        print("--sign-key-file is only valid with --write", file=sys.stderr)
        return 2
    try:
        if args.write:
            return _write_catalog(args)
        return _check_catalog(args)
    except (
        signing.CatalogVerificationError,
        CatalogBuildError,
        canonical.CanonicalJSONError,
        OSError,
    ) as exc:
        print(f"integration catalog: FAILED — {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
