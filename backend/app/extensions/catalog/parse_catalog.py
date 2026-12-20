"""Typed parser for the signed integration catalog envelope (ADR-0089 §1-§2).

Order of operations is the verification contract: cap the raw document bytes,
parse with strict JSON (duplicates/floats/depth/node/string caps rejected),
schema-check the envelope and signature entries, verify at least one Ed25519
signature over ``canonical_bytes(signed)`` against the trust anchor, and only
then validate the signed payload schema, per-entry checksum, device catalog,
revocations, assets and referential integrity. A refusal never falls through
to trusting payload fields and never includes raw payload text in the error.

This layer is pure artifact parsing (no DB, no network); the bundled
``catalog.json`` is the default signed artifact and ``trust-anchor.json`` the
default trust anchor.

Tier and permission truth: the catalog ``tier`` must be ``"Official"`` in this
release (``Verified``/``Community`` are reserved and refused);
``IntegrationEntry.official_bundled`` is the derived authority — a bundled
entry bound to the image manifest's raw-byte digest with version/apiVersion/
kindVersion/kind/capabilities/dataClasses equal to the validated manifest and
not revoked/incompatible. For ``planned`` stubs the ``tier`` field is
display-only and ``official_bundled`` is always ``False``; a stub never grants
install or permission authority.

Bundled manifest identity is derived from ``builtin/*/manifest.json`` by
default; every bundled entry without a manifest binding is refused typed.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, NoReturn
from urllib.parse import parse_qs, urlsplit

from app.extensions import contract
from app.extensions.catalog.canonical import (
    CanonicalJSONError,
    canonical_bytes,
    loads_strict,
)
from app.extensions.catalog.device_catalog import (
    PLANNED_INTEGRATION_IDS,
    DeviceCatalog,
    parse_device_catalog,
)
from app.extensions.catalog.device_catalog import (
    CatalogError as DeviceCatalogError,
)
from app.extensions.catalog.signing import (
    CatalogVerificationError,
    TrustAnchor,
    load_trust_anchor,
    normalize_timestamp,
    parse_signature_entries,
    verify_signatures,
)
from app.extensions.contract import CONNECTOR_KIND_VERSION, ENVELOPE_API_VERSION, KINDS

CATALOG_SCHEMA_VERSION = 1
ENVELOPE_SCHEMA_VERSION = 1
MAX_CATALOG_BYTES = 512 * 1024
MAX_MANIFEST_BYTES = 512 * 1024
MAX_INTEGRATIONS = 200
MAX_REVOCATIONS = 1000
MAX_ASSETS = 256
MAX_ASSET_MANIFEST_BYTES = 256 * 1024
MAX_ASSET_BYTES = 256 * 1024
MAX_SCREENSHOTS = 8
MAX_LINKS = 16
MAX_LOCALES = 16
MAX_TITLE_CHARS = 80
MAX_SUMMARY_CHARS = 200
MAX_DESCRIPTION_CHARS = 400
MAX_CHANGELOG_CHARS = 4000
MAX_DOCS_PATH_CHARS = 256
MAX_URL_CHARS = 512
BUILTIN_DIR = Path(__file__).resolve().parents[1] / "builtin"

TIERS = ("Official", "Verified", "Community")
AVAILABILITIES = ("bundled", "planned")
UPDATE_MODES = ("bundled-with-core",)
LINK_KINDS = ("vendor-docs", "vendor-site", "vendor-store")
LINK_HOST_ALLOWLIST = frozenset(
    {"withings.com", "www.withings.com", "play.google.com", "apps.apple.com"}
)
STORE_LINK_HOSTS = frozenset({"play.google.com", "apps.apple.com"})
CATEGORIES = (
    "files",
    "data",
    "search",
    "productivity",
    "utilities",
    "developer",
    "home",
    "learning",
)
CAPABILITIES = frozenset(
    {
        "net",
        "fs-read",
        "fs-write-quarantine",
        "fs-write-mutate",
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
ASSET_MEDIA_TYPES = ("image/png", "image/webp")
_ENTRY_ID_RE = re.compile(r"^[a-z][a-z0-9-]{2,39}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_API_VERSION_RE = re.compile(r"^extension/v[1-9][0-9]{0,3}$")
_CATALOG_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_DATA_CLASS_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_REASON_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LOCALE_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
_ASSET_FILE_RE = re.compile(r"^(?!.*\.\.)[a-z0-9][a-z0-9.-]*\.(png|webp)$")
_ANDROID_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SIGNED_KEYS = frozenset(
    {
        "schemaVersion",
        "catalogSchemaVersion",
        "catalogVersion",
        "generatedAt",
        "baselineSnapshotDigest",
        "integrations",
        "devices",
        "revocations",
    }
)
_ENTRY_KEYS = frozenset(
    {
        "id",
        "version",
        "tier",
        "availability",
        "manifestDigest",
        "checksum",
        "apiVersion",
        "kindVersion",
        "kind",
        "categories",
        "capabilities",
        "dataClasses",
        "display",
        "icon",
        "screenshots",
        "docs",
        "links",
        "updateMode",
        "revoked",
    }
)
_DISPLAY_KEYS = frozenset({"title", "summary", "description", "changelog", "locales"})
_LINK_KEYS = frozenset({"kind", "url"})
_REVOCATION_KEYS = frozenset({"id", "version", "manifestDigest", "reasonKey", "revokedAt"})
_ASSET_RECORD_KEYS = frozenset({"id", "file", "mediaType", "bytes", "sha256"})


def _fail(code: str, message: str) -> NoReturn:
    raise CatalogVerificationError(code, message)


def entry_checksum(entry: Mapping[str, Any]) -> str:
    """SHA-256 lowercase hex of ``canonical_bytes(entry without checksum)``."""
    payload = {key: value for key, value in entry.items() if key != "checksum"}
    try:
        raw = canonical_bytes(payload)
    except CanonicalJSONError:
        _fail("catalog_schema_invalid", "integration entry is not canonical JSON")
    return hashlib.sha256(raw).hexdigest()


def _semver_parts(version: str) -> tuple[tuple[int, int, int], tuple[tuple[int, Any], ...] | None]:
    core, separator, prerelease = version.partition("-")
    major, minor, patch = (int(part) for part in core.split("."))
    if not separator:
        return (major, minor, patch), None
    identifiers: list[tuple[int, Any]] = []
    for identifier in prerelease.split("."):
        if identifier.isdigit():
            identifiers.append((0, int(identifier)))
        else:
            identifiers.append((1, identifier))
    return (major, minor, patch), tuple(identifiers)


def semver_gt(candidate: str, baseline: str) -> bool:
    """Whether ``candidate`` is semver-newer than ``baseline`` (fail-safe false)."""
    try:
        candidate_core, candidate_pre = _semver_parts(str(candidate))
        baseline_core, baseline_pre = _semver_parts(str(baseline))
    except (TypeError, ValueError):
        return False
    if candidate_core != baseline_core:
        return candidate_core > baseline_core
    if candidate_pre is None:
        return baseline_pre is not None
    if baseline_pre is None:
        return False
    return candidate_pre > baseline_pre


@dataclass(frozen=True)
class AssetRecord:
    id: str
    file: str
    media_type: str
    bytes: int
    sha256: str


@dataclass(frozen=True)
class AssetManifest:
    assets: Mapping[str, AssetRecord]
    order: tuple[str, ...]

    def ids(self) -> frozenset[str]:
        return frozenset(self.assets)

    def get(self, asset_id: str) -> AssetRecord:
        return self.assets[asset_id]


@dataclass(frozen=True)
class BundledManifest:
    """Validated image manifest binding for a bundled T1 integration."""

    extension_id: str
    manifest_digest: str
    version: str
    api_version: str
    kind_version: int
    kind: str
    capabilities: tuple[str, ...]
    data_classes: tuple[str, ...]
    envelope: Mapping[str, Any]


@dataclass(frozen=True)
class Display:
    title: str
    summary: str
    description: str | None = None
    changelog: str | None = None
    locales: Mapping[str, Mapping[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Link:
    kind: str
    url: str


@dataclass(frozen=True)
class IntegrationEntry:
    id: str
    version: str | None
    tier: str
    availability: str
    manifest_digest: str | None
    checksum: str
    api_version: str
    kind_version: int
    kind: str
    categories: tuple[str, ...]
    capabilities: tuple[str, ...]
    data_classes: tuple[str, ...]
    display: Display
    icon: str
    screenshots: tuple[str, ...]
    docs: str | None
    links: tuple[Link, ...]
    update_mode: str
    revoked: bool
    incompatible: bool
    official_bundled: bool = False

    @property
    def compatible(self) -> bool:
        return not self.incompatible


@dataclass(frozen=True)
class Revocation:
    id: str
    version: str | None
    manifest_digest: str | None
    reason_key: str
    revoked_at: str

    @property
    def selector(self) -> tuple[str, str | None, str | None]:
        return (self.id, self.version, self.manifest_digest)

    def matches(
        self,
        entry_id: str,
        *,
        version: str | None = None,
        manifest_digest: str | None = None,
    ) -> bool:
        if self.id != entry_id:
            return False
        if self.version is not None and self.version != version:
            return False
        return not (self.manifest_digest is not None and self.manifest_digest != manifest_digest)


@dataclass(frozen=True)
class Catalog:
    schema_version: int
    catalog_schema_version: int
    catalog_version: str
    generated_at: str
    baseline_snapshot_digest: str
    integrations: Mapping[str, IntegrationEntry]
    integration_order: tuple[str, ...]
    devices: DeviceCatalog
    revocations: tuple[Revocation, ...]
    verified_key_ids: tuple[str, ...]
    verified_active_key_ids: tuple[str, ...]
    catalog_digest: str
    signed_canonical: bytes

    @property
    def verified_key_id(self) -> str:
        if self.verified_active_key_ids:
            return self.verified_active_key_ids[0]
        return self.verified_key_ids[0]

    def get(self, integration_id: str) -> IntegrationEntry:
        try:
            return self.integrations[integration_id]
        except KeyError:
            raise CatalogVerificationError(
                "catalog_reference_invalid", "unknown integration id"
            ) from None


@lru_cache(maxsize=1)
def _contract_bundle() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    contracts_dir = Path(__file__).resolve().parents[4] / "contracts"
    try:
        schema = json.loads(
            (contracts_dir / "extension-manifest.schema.json").read_text(encoding="utf-8")
        )
        docs_schema = json.loads(
            (contracts_dir / "docs-tree.schema.json").read_text(encoding="utf-8")
        )
        charter = json.loads((contracts_dir / "extension-charter.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _fail("catalog_entry_mismatch", "bundled manifest contract set is unavailable")
    profile = None
    for candidate in charter.get("hostProfiles", {}).get("profiles", []):
        if candidate.get("product") == "health-assistant":
            profile = candidate
            break
    if profile is None:
        _fail("catalog_entry_mismatch", "health-assistant host profile is unavailable")
    return schema, docs_schema, charter, profile


def _manifest_binding_from_envelope(
    envelope: Mapping[str, Any],
    extension_id: str,
    manifest_digest: str,
) -> BundledManifest:
    if not isinstance(extension_id, str) or not _ENTRY_ID_RE.match(extension_id):
        _fail("catalog_entry_mismatch", "bundled manifest id is invalid")
    if not isinstance(manifest_digest, str) or not _HEX64_RE.match(manifest_digest):
        _fail("catalog_entry_mismatch", "bundled manifest digest is invalid")
    if not isinstance(envelope, Mapping) or envelope.get("id") != extension_id:
        _fail("catalog_entry_mismatch", "bundled manifest envelope id mismatch")
    version = envelope.get("version")
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        _fail("catalog_entry_mismatch", "bundled manifest version is invalid")
    api_version = envelope.get("apiVersion")
    if not isinstance(api_version, str) or not _API_VERSION_RE.match(api_version):
        _fail("catalog_entry_mismatch", "bundled manifest apiVersion is invalid")
    kind_version = envelope.get("kindVersion")
    if (
        isinstance(kind_version, bool)
        or not isinstance(kind_version, int)
        or not 0 <= kind_version <= 9999
    ):
        _fail("catalog_entry_mismatch", "bundled manifest kindVersion is invalid")
    kind = envelope.get("kind")
    if kind not in KINDS:
        _fail("catalog_entry_mismatch", "bundled manifest kind is invalid")
    raw_capabilities = envelope.get("capabilities")
    if not isinstance(raw_capabilities, list) or not raw_capabilities or len(raw_capabilities) > 16:
        _fail("catalog_entry_mismatch", "bundled manifest capabilities are invalid")
    capabilities: list[str] = []
    for capability in raw_capabilities:
        if not isinstance(capability, str) or capability not in CAPABILITIES:
            _fail("catalog_entry_mismatch", "bundled manifest capabilities are invalid")
        if capability in capabilities:
            _fail("catalog_entry_mismatch", "bundled manifest capabilities are duplicated")
        capabilities.append(capability)
    item_schema = envelope.get("itemSchema")
    properties = item_schema.get("properties") if isinstance(item_schema, Mapping) else None
    data_classes = sorted(str(key) for key in properties) if isinstance(properties, Mapping) else []
    for data_class in data_classes:
        if not _DATA_CLASS_RE.match(data_class):
            _fail("catalog_entry_mismatch", "bundled manifest data classes are invalid")
    return BundledManifest(
        extension_id=extension_id,
        manifest_digest=manifest_digest,
        version=version,
        api_version=api_version,
        kind_version=kind_version,
        kind=str(kind),
        capabilities=tuple(capabilities),
        data_classes=tuple(data_classes),
        envelope=dict(envelope),
    )


def load_bundled_manifests(
    bundled_dir: str | Path | None = None,
) -> Mapping[str, BundledManifest]:
    """Load and validate every bundled ``manifest.json`` under ``builtin/``.

    The extension key is the manifest envelope ``id`` (hyphenated; e.g.
    ``dev-dummy``, ``health-assistant-bridge``). The digest is the SHA-256 of
    the exact raw manifest bytes.
    """
    base = Path(bundled_dir) if bundled_dir is not None else BUILTIN_DIR
    schema, docs_schema, charter, profile = _contract_bundle()
    try:
        items = sorted(base.iterdir())
    except OSError:
        _fail("catalog_entry_mismatch", "bundled manifests directory is unreadable")
    bindings: dict[str, BundledManifest] = {}
    for item_path in items:
        manifest_path = item_path / "manifest.json"
        if not item_path.is_dir() or not manifest_path.is_file():
            continue
        try:
            with manifest_path.open("rb") as handle:
                raw = handle.read(MAX_MANIFEST_BYTES + 1)
        except OSError:
            _fail("catalog_entry_mismatch", "a bundled manifest could not be read")
        if len(raw) > MAX_MANIFEST_BYTES:
            _fail("catalog_entry_mismatch", "a bundled manifest exceeds the size cap")
        try:
            manifest = loads_strict(raw, max_bytes=MAX_MANIFEST_BYTES)
        except CanonicalJSONError:
            _fail("catalog_entry_mismatch", "a bundled manifest is not valid strict JSON")
        if not isinstance(manifest, Mapping):
            _fail("catalog_entry_mismatch", "a bundled manifest must be an object")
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
            _fail(
                "catalog_entry_mismatch",
                "a bundled manifest failed registration validation",
            )
        extension_id = manifest.get("id")
        if not isinstance(extension_id, str):
            _fail("catalog_entry_mismatch", "a bundled manifest has no id")
        if extension_id in bindings:
            _fail("catalog_entry_mismatch", "duplicate bundled manifest id")
        bindings[extension_id] = _manifest_binding_from_envelope(
            manifest, extension_id, hashlib.sha256(raw).hexdigest()
        )
    if not bindings:
        _fail("catalog_entry_mismatch", "no bundled manifests found")
    return MappingProxyType(bindings)


def bundled_manifest_digests(bundled_dir: str | Path | None = None) -> dict[str, str]:
    """Map each bundled extension id to the SHA-256 of its raw manifest bytes."""
    return {
        extension_id: binding.manifest_digest
        for extension_id, binding in load_bundled_manifests(bundled_dir).items()
    }


def _resolve_bundled_bindings(
    bundled_manifests: Mapping[str, BundledManifest | Mapping[str, Any]] | None,
    bundled_manifest_digests: Mapping[str, str] | None,
) -> tuple[Mapping[str, BundledManifest], frozenset[str]]:
    if bundled_manifests is None and bundled_manifest_digests is None:
        bindings = load_bundled_manifests()
        return bindings, frozenset(bindings)
    digest_overrides = bundled_manifest_digests or {}
    if not isinstance(digest_overrides, Mapping):
        _fail("catalog_entry_mismatch", "bundled manifest digest map is invalid")
    for key, digest_value in digest_overrides.items():
        if (
            not isinstance(key, str)
            or not isinstance(digest_value, str)
            or not _HEX64_RE.match(digest_value)
        ):
            _fail("catalog_entry_mismatch", "bundled manifest digest map is invalid")
    resolved: dict[str, BundledManifest] = {}
    if bundled_manifests is None:
        image_bindings = load_bundled_manifests()
        for extension_id, digest in digest_overrides.items():
            base = image_bindings.get(extension_id)
            if base is not None:
                resolved[extension_id] = replace(base, manifest_digest=digest)
        return MappingProxyType(resolved), frozenset(digest_overrides)
    if not isinstance(bundled_manifests, Mapping):
        _fail("catalog_entry_mismatch", "bundled manifests input is invalid")
    all_ids = set(bundled_manifests) | set(digest_overrides)
    for extension_id, raw_binding in bundled_manifests.items():
        if not isinstance(extension_id, str):
            _fail("catalog_entry_mismatch", "bundled manifest binding key is invalid")
        if isinstance(raw_binding, BundledManifest):
            resolved_binding = raw_binding
            if resolved_binding.extension_id != extension_id:
                _fail("catalog_entry_mismatch", "bundled manifest binding id mismatch")
        elif isinstance(raw_binding, Mapping):
            bound_digest = digest_overrides.get(extension_id)
            if not isinstance(bound_digest, str):
                _fail("catalog_entry_mismatch", "bundled manifest binding lacks a digest")
            resolved_binding = _manifest_binding_from_envelope(
                raw_binding, extension_id, bound_digest
            )
        else:
            _fail("catalog_entry_mismatch", "bundled manifest binding is invalid")
        override = digest_overrides.get(extension_id)
        if override is not None and override != resolved_binding.manifest_digest:
            resolved_binding = replace(resolved_binding, manifest_digest=override)
        resolved[extension_id] = resolved_binding
    return MappingProxyType(resolved), frozenset(all_ids)


def catalog_path() -> Path:
    """Default signed integration catalog beside this module."""
    return Path(__file__).with_name("catalog.json")


def assets_dir() -> Path:
    """Default bundled asset directory beside this module."""
    return Path(__file__).with_name("assets")


def assets_manifest_path() -> Path:
    """Default bundled asset manifest path."""
    return assets_dir() / "manifest.json"


def _check_text(value: Any, where: str, *, max_chars: int) -> str:
    if not isinstance(value, str) or not value or len(value) > max_chars:
        _fail("catalog_schema_invalid", f"{where} must be a bounded non-empty string")
    if value != value.strip():
        _fail("catalog_schema_invalid", f"{where} must not have surrounding whitespace")
    return value


def _check_plain_text(value: Any, where: str, *, max_chars: int, multiline: bool) -> str:
    text = _check_text(value, where, max_chars=max_chars)
    if _CONTROL_RE.search(text):
        _fail("catalog_schema_invalid", f"{where} contains control characters")
    if not multiline and ("\n" in text or "\r" in text or "\t" in text):
        _fail("catalog_schema_invalid", f"{where} must be a single line")
    return text


def _check_slug(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 64:
        _fail("catalog_schema_invalid", f"{where} must be a bounded slug")
    if not _SLUG_RE.match(value):
        _fail("catalog_schema_invalid", f"{where} has invalid slug grammar")
    return value


def _check_string_list(
    value: Any,
    where: str,
    *,
    max_items: int,
    pattern: re.Pattern[str] | None = None,
    allowed: frozenset[str] | None = None,
) -> tuple[str, ...]:
    if not isinstance(value, list):
        _fail("catalog_schema_invalid", f"{where} must be a list")
    if len(value) > max_items:
        _fail("catalog_schema_invalid", f"{where} has too many entries")
    seen: set[str] = set()
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item or len(item) > 128:
            _fail("catalog_schema_invalid", f"{where} entries must be bounded strings")
        if pattern is not None and not pattern.match(item):
            _fail("catalog_schema_invalid", f"{where} has an invalid entry")
        if allowed is not None and item not in allowed:
            _fail("catalog_schema_invalid", f"{where} has an unknown entry")
        if item in seen:
            _fail("catalog_schema_invalid", f"{where} has duplicate entries")
        seen.add(item)
        out.append(item)
    return tuple(out)


def _check_docs_path(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > MAX_DOCS_PATH_CHARS:
        _fail("catalog_schema_invalid", f"{where} must be a bounded relative path")
    if not value.startswith("/") or value.startswith("//"):
        _fail("catalog_schema_invalid", f"{where} must be a same-origin relative path")
    if ":" in value or "//" in value or ".." in value or "\\" in value:
        _fail("catalog_schema_invalid", f"{where} must be a safe relative path")
    if any(char.isspace() for char in value) or _CONTROL_RE.search(value):
        _fail("catalog_schema_invalid", f"{where} contains invalid characters")
    return value


def _check_https_url(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_URL_CHARS:
        _fail("catalog_schema_invalid", f"{where} must be a bounded https URL")
    if any(char.isspace() for char in value) or _CONTROL_RE.search(value):
        _fail("catalog_schema_invalid", f"{where} contains invalid characters")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname:
        _fail("catalog_schema_invalid", f"{where} must be an https URL")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        _fail("catalog_schema_invalid", f"{where} must not carry userinfo")
    return value


def _parse_asset_manifest_document(
    document: Any, *, base_dir: Path, verify_files: bool
) -> AssetManifest:
    if not isinstance(document, Mapping):
        _fail("catalog_asset_invalid", "asset manifest must be an object")
    if set(document.keys()) != {"schemaVersion", "assets"}:
        _fail("catalog_asset_invalid", "asset manifest has an invalid shape")
    schema = document.get("schemaVersion")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != 1:
        _fail("catalog_asset_invalid", "unsupported asset manifest schemaVersion")
    raw_assets = document.get("assets")
    if not isinstance(raw_assets, list) or not raw_assets:
        _fail("catalog_asset_invalid", "asset manifest has no assets")
    if len(raw_assets) > MAX_ASSETS:
        _fail("catalog_asset_invalid", "asset manifest has too many assets")
    assets: dict[str, AssetRecord] = {}
    order: list[str] = []
    seen_files: set[str] = set()
    for index, raw in enumerate(raw_assets):
        where = f"assets[{index}]"
        if not isinstance(raw, Mapping) or set(raw.keys()) != _ASSET_RECORD_KEYS:
            _fail("catalog_asset_invalid", f"{where} has an invalid shape")
        asset_id = raw.get("id")
        if not isinstance(asset_id, str) or not asset_id or len(asset_id) > 64:
            _fail("catalog_asset_invalid", f"{where}.id is invalid")
        if not _SLUG_RE.match(asset_id):
            _fail("catalog_asset_invalid", f"{where}.id has invalid slug grammar")
        if asset_id in assets:
            _fail("catalog_asset_invalid", "duplicate asset id")
        file_name = raw.get("file")
        if (
            not isinstance(file_name, str)
            or not file_name
            or len(file_name) > 128
            or not _ASSET_FILE_RE.match(file_name)
        ):
            _fail("catalog_asset_invalid", f"{where}.file is invalid")
        if file_name in seen_files:
            _fail("catalog_asset_invalid", "duplicate asset file")
        seen_files.add(file_name)
        media_type = raw.get("mediaType")
        if media_type not in ASSET_MEDIA_TYPES:
            _fail("catalog_asset_invalid", f"{where}.mediaType is invalid")
        expected_suffix = ".png" if media_type == "image/png" else ".webp"
        if not file_name.endswith(expected_suffix):
            _fail("catalog_asset_invalid", f"{where}.file disagrees with mediaType")
        size = raw.get("bytes")
        if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= MAX_ASSET_BYTES:
            _fail("catalog_asset_invalid", f"{where}.bytes is invalid")
        digest = raw.get("sha256")
        if not isinstance(digest, str) or not _HEX64_RE.match(digest):
            _fail("catalog_asset_invalid", f"{where}.sha256 is invalid")
        if verify_files:
            target = base_dir / file_name
            try:
                resolved_base = base_dir.resolve()
                resolved = target.resolve()
                resolved.relative_to(resolved_base)
            except ValueError:
                _fail("catalog_asset_invalid", f"{where}.file escapes the asset directory")
            if target.is_symlink() or not target.is_file():
                _fail("catalog_asset_invalid", f"{where}.file is missing")
            try:
                with target.open("rb") as handle:
                    content = handle.read(MAX_ASSET_BYTES + 1)
            except OSError:
                _fail("catalog_asset_invalid", f"{where}.file could not be read")
            if len(content) != size or len(content) > MAX_ASSET_BYTES:
                _fail("catalog_asset_invalid", f"{where}.bytes does not match the file")
            if hashlib.sha256(content).hexdigest() != digest:
                _fail("catalog_asset_invalid", f"{where}.sha256 does not match the file")
            if media_type == "image/png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
                _fail("catalog_asset_invalid", f"{where}.file is not a PNG")
            if media_type == "image/webp" and not (
                len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
            ):
                _fail("catalog_asset_invalid", f"{where}.file is not a WebP")
        assets[asset_id] = AssetRecord(
            id=asset_id,
            file=file_name,
            media_type=str(media_type),
            bytes=size,
            sha256=digest,
        )
        order.append(asset_id)
    return AssetManifest(assets=MappingProxyType(assets), order=tuple(order))


def load_asset_manifest(
    path: str | Path | None = None, *, verify_files: bool = True
) -> AssetManifest:
    """Read and validate the bundled asset manifest (optionally verifying files)."""
    source = Path(path) if path is not None else assets_manifest_path()
    try:
        with source.open("rb") as handle:
            raw = handle.read(MAX_ASSET_MANIFEST_BYTES + 1)
    except OSError:
        _fail("catalog_asset_invalid", "asset manifest could not be read")
    if len(raw) > MAX_ASSET_MANIFEST_BYTES:
        _fail("catalog_asset_invalid", "asset manifest exceeds the size cap")
    try:
        document = loads_strict(raw, max_bytes=MAX_ASSET_MANIFEST_BYTES)
    except CanonicalJSONError:
        _fail("catalog_asset_invalid", "asset manifest is not valid strict JSON")
    return _parse_asset_manifest_document(
        document, base_dir=source.parent, verify_files=verify_files
    )


def _parse_display(raw: Any, where: str) -> Display:
    if not isinstance(raw, Mapping):
        _fail("catalog_schema_invalid", f"{where} must be an object")
    if not set(raw.keys()) <= _DISPLAY_KEYS or not {"title", "summary"} <= set(raw.keys()):
        _fail("catalog_schema_invalid", f"{where} has an invalid shape")
    title = _check_plain_text(
        raw.get("title"), f"{where}.title", max_chars=MAX_TITLE_CHARS, multiline=False
    )
    summary = _check_plain_text(
        raw.get("summary"),
        f"{where}.summary",
        max_chars=MAX_SUMMARY_CHARS,
        multiline=False,
    )
    description = None
    if "description" in raw and raw.get("description") is not None:
        description = _check_plain_text(
            raw.get("description"),
            f"{where}.description",
            max_chars=MAX_DESCRIPTION_CHARS,
            multiline=True,
        )
    changelog = None
    if "changelog" in raw and raw.get("changelog") is not None:
        changelog = _check_plain_text(
            raw.get("changelog"),
            f"{where}.changelog",
            max_chars=MAX_CHANGELOG_CHARS,
            multiline=True,
        )
    locales: dict[str, Mapping[str, str]] = {}
    raw_locales = raw.get("locales")
    if raw_locales is not None:
        if not isinstance(raw_locales, Mapping) or len(raw_locales) > MAX_LOCALES:
            _fail("catalog_schema_invalid", f"{where}.locales is invalid")
        for locale, entries in raw_locales.items():
            if not isinstance(locale, str) or not _LOCALE_RE.match(locale):
                _fail("catalog_schema_invalid", f"{where}.locales has an invalid locale")
            if not isinstance(entries, Mapping) or not entries:
                _fail("catalog_schema_invalid", f"{where}.locales[{locale}] is invalid")
            if not set(entries.keys()) <= {"title", "summary", "description", "changelog"}:
                _fail("catalog_schema_invalid", f"{where}.locales[{locale}] has unknown fields")
            parsed_entries: dict[str, str] = {}
            for key, max_chars in (
                ("title", MAX_TITLE_CHARS),
                ("summary", MAX_SUMMARY_CHARS),
                ("description", MAX_DESCRIPTION_CHARS),
                ("changelog", MAX_CHANGELOG_CHARS),
            ):
                if key in entries:
                    parsed_entries[key] = _check_plain_text(
                        entries[key],
                        f"{where}.locales[{locale}].{key}",
                        max_chars=max_chars,
                        multiline=key == "changelog" or key == "description",
                    )
            locales[locale] = MappingProxyType(parsed_entries)
    return Display(
        title=title,
        summary=summary,
        description=description,
        changelog=changelog,
        locales=MappingProxyType(locales),
    )


def _validate_store_link_url(url: str, host: str, where: str) -> None:
    parsed = urlsplit(url)
    if parsed.port is not None or parsed.netloc.lower() != host:
        _fail("catalog_schema_invalid", f"{where} has an invalid store URL authority")
    if parsed.fragment:
        _fail("catalog_schema_invalid", f"{where} must not carry a fragment")
    if host == "play.google.com":
        if parsed.path != "/store/apps/details":
            _fail("catalog_schema_invalid", f"{where} is not a Play Store details URL")
        query = parse_qs(parsed.query, keep_blank_values=True)
        ids = query.get("id")
        if (
            set(query.keys()) != {"id"}
            or not isinstance(ids, list)
            or len(ids) != 1
            or len(ids[0]) > 255
            or not _ANDROID_PACKAGE_RE.match(ids[0])
        ):
            _fail("catalog_schema_invalid", f"{where} lacks a valid Play Store package id")
    elif host == "apps.apple.com":
        if not parsed.path.startswith("/app/") or len(parsed.path) <= len("/app/"):
            _fail("catalog_schema_invalid", f"{where} is not an App Store /app/ URL")
    else:
        _fail("catalog_schema_invalid", f"{where} is not a store host")


def _parse_links(raw: Any, where: str) -> tuple[Link, ...]:
    if not isinstance(raw, list) or len(raw) > MAX_LINKS:
        _fail("catalog_schema_invalid", f"{where} must be a bounded list")
    links: list[Link] = []
    for index, item in enumerate(raw):
        item_where = f"{where}[{index}]"
        if not isinstance(item, Mapping) or set(item.keys()) != _LINK_KEYS:
            _fail("catalog_schema_invalid", f"{item_where} has an invalid shape")
        kind = item.get("kind")
        if kind not in LINK_KINDS:
            _fail("catalog_schema_invalid", f"{item_where}.kind is invalid")
        url = _check_https_url(item.get("url"), f"{item_where}.url")
        host = urlsplit(url).hostname or ""
        if host not in LINK_HOST_ALLOWLIST:
            _fail("catalog_schema_invalid", f"{item_where}.url host is not allowlisted")
        if kind == "vendor-store":
            if host not in STORE_LINK_HOSTS:
                _fail("catalog_schema_invalid", f"{item_where}.url is not a store host")
            _validate_store_link_url(url, host, f"{item_where}.url")
        elif host in STORE_LINK_HOSTS:
            _fail("catalog_schema_invalid", f"{item_where}.kind disagrees with the host")
        links.append(Link(kind=str(kind), url=url))
    return tuple(links)


def _parse_revocations(raw: Any) -> tuple[Revocation, ...]:
    if not isinstance(raw, list):
        _fail("catalog_revocation_invalid", "revocations must be a list")
    if len(raw) > MAX_REVOCATIONS:
        _fail("catalog_schema_invalid", "revocations exceeds the cap")
    revocations: list[Revocation] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for index, item in enumerate(raw):
        where = f"revocations[{index}]"
        if not isinstance(item, Mapping):
            _fail("catalog_revocation_invalid", f"{where} must be an object")
        if not set(item.keys()) <= _REVOCATION_KEYS:
            _fail("catalog_revocation_invalid", f"{where} has unexpected fields")
        if not {"id", "reasonKey", "revokedAt"} <= set(item.keys()):
            _fail("catalog_revocation_invalid", f"{where} lacks required fields")
        selector_id = item.get("id")
        if not isinstance(selector_id, str) or not _ENTRY_ID_RE.match(selector_id):
            _fail("catalog_revocation_invalid", f"{where}.id is invalid")
        version = item.get("version")
        manifest_digest = item.get("manifestDigest")
        if version is not None and manifest_digest is not None:
            _fail("catalog_revocation_invalid", f"{where} carries two selectors")
        if version is not None and (not isinstance(version, str) or not _VERSION_RE.match(version)):
            _fail("catalog_revocation_invalid", f"{where}.version is invalid")
        if manifest_digest is not None and (
            not isinstance(manifest_digest, str) or not _HEX64_RE.match(manifest_digest)
        ):
            _fail("catalog_revocation_invalid", f"{where}.manifestDigest is invalid")
        reason_key = item.get("reasonKey")
        if not isinstance(reason_key, str) or not _REASON_KEY_RE.match(reason_key):
            _fail("catalog_revocation_invalid", f"{where}.reasonKey is invalid")
        try:
            revoked_at = normalize_timestamp(item.get("revokedAt"))
        except ValueError:
            _fail("catalog_revocation_invalid", f"{where}.revokedAt is invalid")
        selector = (selector_id, version, manifest_digest)
        if selector in seen:
            _fail("catalog_revocation_duplicate", "duplicate revocation selector")
        seen.add(selector)
        revocations.append(
            Revocation(
                id=selector_id,
                version=version,
                manifest_digest=manifest_digest,
                reason_key=reason_key,
                revoked_at=revoked_at,
            )
        )
    return tuple(revocations)


def _parse_entry(
    raw: Any,
    where: str,
    *,
    asset_ids: frozenset[str],
    revocations: tuple[Revocation, ...],
) -> IntegrationEntry:
    if not isinstance(raw, Mapping):
        _fail("catalog_schema_invalid", f"{where} must be an object")
    if set(raw.keys()) != _ENTRY_KEYS:
        _fail("catalog_schema_invalid", f"{where} has an invalid shape")
    checksum = raw.get("checksum")
    if not isinstance(checksum, str) or not _HEX64_RE.match(checksum):
        _fail("catalog_schema_invalid", f"{where}.checksum is invalid")
    if entry_checksum(raw) != checksum:
        _fail("catalog_checksum_mismatch", f"{where}.checksum mismatch")
    entry_id = raw.get("id")
    if not isinstance(entry_id, str) or not _ENTRY_ID_RE.match(entry_id):
        _fail("catalog_schema_invalid", f"{where}.id is invalid")
    tier = raw.get("tier")
    if tier not in TIERS:
        _fail("catalog_schema_invalid", f"{where}.tier is invalid")
    if tier != "Official":
        _fail(
            "catalog_entry_mismatch",
            f"{where}.tier is reserved and not allowed in this release",
        )
    availability = raw.get("availability")
    if availability not in AVAILABILITIES:
        _fail("catalog_schema_invalid", f"{where}.availability is invalid")
    version = raw.get("version")
    manifest_digest = raw.get("manifestDigest")
    if availability == "bundled":
        if not isinstance(version, str) or not _VERSION_RE.match(version):
            _fail("catalog_schema_invalid", f"{where}.version is invalid")
        if not isinstance(manifest_digest, str) or not _HEX64_RE.match(manifest_digest):
            _fail(
                "catalog_manifest_digest_mismatch",
                f"{where}.manifestDigest must be lowercase 64-hex for bundled entries",
            )
    else:
        if version is not None or manifest_digest is not None:
            _fail(
                "catalog_manifest_digest_mismatch",
                f"{where} is a planned stub and must carry null version/manifestDigest",
            )
    api_version = raw.get("apiVersion")
    if not isinstance(api_version, str) or not _API_VERSION_RE.match(api_version):
        _fail("catalog_schema_invalid", f"{where}.apiVersion is invalid")
    kind_version = raw.get("kindVersion")
    if (
        isinstance(kind_version, bool)
        or not isinstance(kind_version, int)
        or not 0 <= kind_version <= 9999
    ):
        _fail("catalog_schema_invalid", f"{where}.kindVersion is invalid")
    kind = raw.get("kind")
    if kind not in KINDS:
        _fail("catalog_schema_invalid", f"{where}.kind is invalid")
    categories = _check_string_list(
        raw.get("categories"), f"{where}.categories", max_items=3, allowed=frozenset(CATEGORIES)
    )
    if not categories:
        _fail("catalog_schema_invalid", f"{where}.categories must not be empty")
    capabilities = _check_string_list(
        raw.get("capabilities"),
        f"{where}.capabilities",
        max_items=16,
        allowed=CAPABILITIES,
    )
    data_classes = _check_string_list(
        raw.get("dataClasses"), f"{where}.dataClasses", max_items=64, pattern=_DATA_CLASS_RE
    )
    display = _parse_display(raw.get("display"), f"{where}.display")
    icon = _check_slug(raw.get("icon"), f"{where}.icon")
    if icon not in asset_ids:
        _fail("catalog_asset_invalid", f"{where}.icon is not a bundled asset id")
    screenshots = _check_string_list(
        raw.get("screenshots"), f"{where}.screenshots", max_items=MAX_SCREENSHOTS
    )
    for screenshot in screenshots:
        if not _SLUG_RE.match(screenshot):
            _fail("catalog_schema_invalid", f"{where}.screenshots has an invalid slug")
        if screenshot not in asset_ids:
            _fail("catalog_asset_invalid", f"{where}.screenshots has an unknown asset id")
    docs = _check_docs_path(raw.get("docs"), f"{where}.docs")
    links = _parse_links(raw.get("links"), f"{where}.links")
    update_mode = raw.get("updateMode")
    if update_mode not in UPDATE_MODES:
        _fail("catalog_schema_invalid", f"{where}.updateMode is invalid")
    revoked = raw.get("revoked")
    if not isinstance(revoked, bool):
        _fail("catalog_schema_invalid", f"{where}.revoked must be a boolean")
    derived_revoked = any(
        revocation.matches(entry_id, version=version, manifest_digest=manifest_digest)
        for revocation in revocations
    )
    if revoked != derived_revoked:
        _fail("catalog_schema_invalid", f"{where}.revoked disagrees with revocations")
    incompatible = (
        api_version != ENVELOPE_API_VERSION
        or kind not in ("connector", "bridge")
        or kind_version > CONNECTOR_KIND_VERSION
    )
    official_bundled = availability == "bundled" and not revoked and not incompatible
    return IntegrationEntry(
        id=entry_id,
        version=version,
        tier=str(tier),
        availability=str(availability),
        manifest_digest=manifest_digest,
        checksum=checksum,
        api_version=api_version,
        kind_version=kind_version,
        kind=str(kind),
        categories=categories,
        capabilities=capabilities,
        data_classes=data_classes,
        display=display,
        icon=icon,
        screenshots=screenshots,
        docs=docs,
        links=links,
        update_mode=str(update_mode),
        revoked=revoked,
        incompatible=incompatible,
        official_bundled=official_bundled,
    )


def _validate_device_links(device_catalog: DeviceCatalog) -> None:
    for device in device_catalog.devices.values():
        for platform, app in device.companion_apps.items():
            parsed = urlsplit(app.store_url)
            host = (parsed.hostname or "").lower()
            if platform == "android":
                if host != "play.google.com":
                    _fail(
                        "catalog_reference_invalid",
                        "device companion store host is not allowlisted",
                    )
                if parsed.path != "/store/apps/details":
                    _fail(
                        "catalog_reference_invalid",
                        "device companion store path is invalid",
                    )
                query = parse_qs(parsed.query, keep_blank_values=True)
                if set(query.keys()) != {"id"} or query.get("id") != [app.package_id]:
                    _fail(
                        "catalog_reference_invalid",
                        "device companion store URL does not match the package id",
                    )
            elif platform == "ios":
                if host != "apps.apple.com":
                    _fail(
                        "catalog_reference_invalid",
                        "device companion store host is not allowlisted",
                    )
                if not parsed.path.startswith("/app/"):
                    _fail(
                        "catalog_reference_invalid",
                        "device companion store path is invalid",
                    )
            else:
                _fail("catalog_reference_invalid", "device companion platform is invalid")


def _parse_signed_payload(
    signed: Mapping[str, Any],
    *,
    asset_ids: frozenset[str],
    bundled_bindings: Mapping[str, BundledManifest],
    bundled_ids: frozenset[str],
) -> tuple[
    int,
    int,
    str,
    str,
    str,
    Mapping[str, IntegrationEntry],
    tuple[str, ...],
    DeviceCatalog,
    tuple[Revocation, ...],
]:
    if set(signed.keys()) != _SIGNED_KEYS:
        _fail("catalog_schema_invalid", "signed payload has an invalid shape")
    schema_version = signed.get("schemaVersion")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version != ENVELOPE_SCHEMA_VERSION
    ):
        _fail("catalog_unsupported_version", "unsupported catalog schemaVersion")
    catalog_schema_version = signed.get("catalogSchemaVersion")
    if (
        isinstance(catalog_schema_version, bool)
        or not isinstance(catalog_schema_version, int)
        or catalog_schema_version != CATALOG_SCHEMA_VERSION
    ):
        _fail("catalog_unsupported_version", "unsupported catalogSchemaVersion")
    catalog_version = signed.get("catalogVersion")
    if not isinstance(catalog_version, str) or not _CATALOG_VERSION_RE.match(catalog_version):
        _fail("catalog_schema_invalid", "catalogVersion is invalid")
    try:
        generated_at = normalize_timestamp(signed.get("generatedAt"))
    except ValueError:
        _fail("catalog_schema_invalid", "generatedAt is invalid")
    baseline_digest = signed.get("baselineSnapshotDigest")
    if not isinstance(baseline_digest, str) or not _HEX64_RE.match(baseline_digest):
        _fail("catalog_schema_invalid", "baselineSnapshotDigest is invalid")
    revocations = _parse_revocations(signed.get("revocations"))
    raw_integrations = signed.get("integrations")
    if not isinstance(raw_integrations, list) or not raw_integrations:
        _fail("catalog_schema_invalid", "integrations must be a non-empty list")
    if len(raw_integrations) > MAX_INTEGRATIONS:
        _fail("catalog_schema_invalid", "integrations exceeds the cap")
    entries: dict[str, IntegrationEntry] = {}
    order: list[str] = []
    for index, raw_entry in enumerate(raw_integrations):
        entry = _parse_entry(
            raw_entry,
            f"integrations[{index}]",
            asset_ids=asset_ids,
            revocations=revocations,
        )
        if entry.id in entries:
            _fail("catalog_entry_duplicate", "duplicate integration id")
        entries[entry.id] = entry
        order.append(entry.id)
    entry_ids = frozenset(entries)
    for entry in entries.values():
        if entry.availability == "bundled":
            binding = bundled_bindings.get(entry.id)
            if binding is None:
                _fail(
                    "catalog_entry_mismatch",
                    f"integration {entry.id} has no bundled manifest binding",
                )
            if entry.manifest_digest != binding.manifest_digest:
                _fail(
                    "catalog_manifest_digest_mismatch",
                    f"integration {entry.id} manifestDigest does not match the image",
                )
            if (
                entry.api_version != binding.api_version
                or entry.kind_version != binding.kind_version
                or entry.kind != binding.kind
                or set(entry.capabilities) != set(binding.capabilities)
                or set(entry.data_classes) != set(binding.data_classes)
            ):
                _fail(
                    "catalog_entry_mismatch",
                    f"integration {entry.id} metadata disagrees with the bundled manifest",
                )
        elif entry.id in bundled_ids:
            _fail(
                "catalog_entry_mismatch",
                f"integration {entry.id} is planned but exists in the image",
            )
    raw_devices = signed.get("devices")
    if not isinstance(raw_devices, Mapping):
        _fail("catalog_schema_invalid", "devices must be an object")
    known_ids = entry_ids | frozenset(PLANNED_INTEGRATION_IDS) | bundled_ids
    try:
        device_catalog = parse_device_catalog(raw_devices, known_integration_ids=known_ids)
    except DeviceCatalogError:
        _fail("catalog_device_invalid", "device catalog failed validation")
    for device in device_catalog.devices.values():
        if device.icon is not None and device.icon not in asset_ids:
            _fail("catalog_asset_invalid", "device icon is not a bundled asset id")
        for route in device.routes:
            if route.integration_id is None:
                continue
            target_entry = entries.get(route.integration_id)
            if target_entry is None:
                _fail(
                    "catalog_reference_invalid",
                    "device route integrationId does not resolve to a catalog entry",
                )
            if (
                route.kind == "cloud"
                and route.status in ("supported", "via_relay")
                and target_entry.availability != "bundled"
            ):
                _fail(
                    "catalog_reference_invalid",
                    "device cloud route requires a bundled integration entry",
                )
    _validate_device_links(device_catalog)
    return (
        schema_version,
        catalog_schema_version,
        catalog_version,
        generated_at,
        baseline_digest,
        MappingProxyType(entries),
        tuple(order),
        device_catalog,
        revocations,
    )


def _read_capped(path: Path, limit: int, *, code: str) -> bytes:
    try:
        if not path.is_file():
            _fail(code, "catalog document could not be read")
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
    except OSError:
        _fail(code, "catalog document could not be read")
    if len(raw) > limit:
        _fail("catalog_document_oversize", "catalog document exceeds the size cap")
    return raw


def load_verified_catalog(
    source: str | Path | bytes | bytearray | memoryview,
    anchor: TrustAnchor | str | Path | None = None,
    *,
    now: datetime | None = None,
    assets: AssetManifest | None = None,
    bundled_manifests: Mapping[str, BundledManifest | Mapping[str, Any]] | None = None,
    bundled_manifest_digests: Mapping[str, str] | None = None,
    bundled_integration_ids: Iterable[str] = (),
) -> Catalog:
    """Load, verify-before-parse and validate a signed catalog envelope.

    ``source`` is a filesystem path or the raw document bytes. ``anchor`` is a
    parsed :class:`TrustAnchor`, an anchor path, or ``None`` for the shipped
    anchor; ``now`` is the injectable verification time (a timezone-aware
    datetime; naive/non-datetime values are refused typed).

    Bundled manifest identity is derived from the image's
    ``builtin/*/manifest.json`` by default (pass ``bundled_manifests`` or
    ``bundled_manifest_digests`` only in tests/tools). Every bundled catalog
    entry must match a supplied binding by raw-byte digest and by the
    manifest-derived version/apiVersion/kindVersion/kind/capabilities/
    dataClasses; no bundled entry is accepted without a binding.
    """
    if isinstance(source, (str, Path)):
        raw = _read_capped(
            Path(source),
            MAX_CATALOG_BYTES,
            code="catalog_parse_error",
        )
    elif isinstance(source, (bytes, bytearray, memoryview)):
        raw = bytes(source)
        if len(raw) > MAX_CATALOG_BYTES:
            _fail("catalog_document_oversize", "catalog document exceeds the size cap")
    else:
        _fail("catalog_parse_error", "catalog source must be a path or bytes")
    if isinstance(anchor, TrustAnchor):
        trust_anchor = anchor
    elif anchor is None or isinstance(anchor, (str, Path)):
        trust_anchor = load_trust_anchor(anchor)
    else:
        _fail("catalog_trust_anchor_invalid", "anchor must be a TrustAnchor or path")
    if assets is None:
        asset_manifest = load_asset_manifest()
    elif isinstance(assets, AssetManifest):
        asset_manifest = assets
    else:
        _fail("catalog_asset_invalid", "assets must be an AssetManifest")
    try:
        document = loads_strict(raw, max_bytes=MAX_CATALOG_BYTES)
    except CanonicalJSONError as exc:
        if "size cap" in str(exc):
            _fail("catalog_document_oversize", "catalog document exceeds the size cap")
        _fail("catalog_parse_error", "catalog document is not valid strict JSON")
    if not isinstance(document, Mapping):
        _fail("catalog_schema_invalid", "catalog envelope must be an object")
    if "signatures" not in document:
        _fail("catalog_signature_missing", "catalog envelope has no signatures")
    if set(document.keys()) != {"signed", "signatures"}:
        _fail("catalog_schema_invalid", "catalog envelope has unexpected metadata")
    signed = document.get("signed")
    if not isinstance(signed, Mapping):
        _fail("catalog_schema_invalid", "catalog signed payload must be an object")
    parse_signature_entries(document.get("signatures"))
    verified_key_ids = verify_signatures(signed, document.get("signatures"), trust_anchor, now=now)
    verified_active_key_ids = tuple(
        key_id
        for key_id in verified_key_ids
        if (key := trust_anchor.get(key_id)) is not None and key.status == "active"
    )
    resolved_bindings, all_bundled_ids = _resolve_bundled_bindings(
        bundled_manifests, bundled_manifest_digests
    )
    bundled_ids = frozenset(all_bundled_ids) | frozenset(bundled_integration_ids)
    (
        schema_version,
        catalog_schema_version,
        catalog_version,
        generated_at,
        baseline_digest,
        integrations,
        integration_order,
        device_catalog,
        revocations,
    ) = _parse_signed_payload(
        signed,
        asset_ids=asset_manifest.ids(),
        bundled_bindings=resolved_bindings,
        bundled_ids=bundled_ids,
    )
    try:
        signed_canonical = canonical_bytes(signed)
    except CanonicalJSONError:
        _fail("catalog_schema_invalid", "signed payload is not canonical JSON")
    catalog_digest = "sha256:" + hashlib.sha256(signed_canonical).hexdigest()
    return Catalog(
        schema_version=schema_version,
        catalog_schema_version=catalog_schema_version,
        catalog_version=catalog_version,
        generated_at=generated_at,
        baseline_snapshot_digest=baseline_digest,
        integrations=integrations,
        integration_order=integration_order,
        devices=device_catalog,
        revocations=revocations,
        verified_key_ids=verified_key_ids,
        verified_active_key_ids=verified_active_key_ids,
        catalog_digest=catalog_digest,
        signed_canonical=signed_canonical,
    )


def load_bundled_catalog(anchor: TrustAnchor | str | Path | None = None) -> Catalog:
    """Verify-before-parse the shipped bundled ``catalog.json`` against the image manifests."""
    bindings = load_bundled_manifests()
    return load_verified_catalog(catalog_path(), anchor, bundled_manifests=bindings)


__all__ = [
    "ASSET_MEDIA_TYPES",
    "AVAILABILITIES",
    "BUILTIN_DIR",
    "CAPABILITIES",
    "CATALOG_SCHEMA_VERSION",
    "CATEGORIES",
    "ENVELOPE_SCHEMA_VERSION",
    "LINK_HOST_ALLOWLIST",
    "LINK_KINDS",
    "MAX_ASSET_BYTES",
    "MAX_CATALOG_BYTES",
    "MAX_CHANGELOG_CHARS",
    "MAX_DESCRIPTION_CHARS",
    "MAX_INTEGRATIONS",
    "MAX_MANIFEST_BYTES",
    "MAX_REVOCATIONS",
    "MAX_SUMMARY_CHARS",
    "MAX_TITLE_CHARS",
    "TIERS",
    "UPDATE_MODES",
    "AssetManifest",
    "AssetRecord",
    "BundledManifest",
    "Catalog",
    "Display",
    "IntegrationEntry",
    "Link",
    "Revocation",
    "assets_dir",
    "assets_manifest_path",
    "bundled_manifest_digests",
    "catalog_path",
    "entry_checksum",
    "load_asset_manifest",
    "load_bundled_catalog",
    "load_bundled_manifests",
    "load_verified_catalog",
    "semver_gt",
]
