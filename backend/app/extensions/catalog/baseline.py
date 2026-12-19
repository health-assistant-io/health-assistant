"""Frozen pre-ledger baseline snapshot of bundled T1 manifests (ADR-0089 D3).

The committed ``baseline.snapshot.json`` freezes the previous release's
pre-ledger bundled manifests so the one-time consent/credential reconciliation
never reads the current filesystem. It intentionally embeds a full copy of
each validated manifest envelope, its raw-byte manifest digest, version,
contract version, capabilities and credential declaration digest.

The raw ``manifest.json`` bytes are **not** embedded: the snapshot carries
the parsed envelope copy and the SHA-256 digest of the exact pre-ledger bytes.
That frozen digest is bound to the artifact by the generator's freeze-time
verification and by the catalog's ``baselineSnapshotDigest`` (SHA-256 of the
raw snapshot bytes), so later manifest bumps cannot rewrite what pre-ledger
instances reconcile against.

Provenance: generated once from
``backend/app/extensions/builtin/<name>/manifest.json`` at 2026-12-19 for the
ledger-introducing release, sorted by manifest id. The file is **frozen**: a
later release that bumps a bundled manifest keeps this snapshot unchanged so
pre-ledger instances reconcile against the previous content version.

The snapshot digest recorded in the signed catalog and the state marker is the
SHA-256 lowercase hex of the exact raw ``baseline.snapshot.json`` bytes.

``secret_declaration_digest`` is the SHA-256 lowercase hex of
``canonical_bytes(declared_secret_slots(envelope))`` where
``declared_secret_slots`` has the same shape as
``app.services.integration.extension_consent_service.declared_secret_slots``:
a list sorted by ``slot`` of ``{"slot", "purpose", "domains"}`` entries from
manifest ``secrets[]`` plus ``configSchema`` properties marked
``x-secret: true``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from app.extensions.catalog.canonical import (
    CanonicalJSONError,
    canonical_bytes,
    loads_strict,
)
from app.extensions.catalog.signing import CatalogVerificationError, normalize_timestamp

BASELINE_SNAPSHOT_SCHEMA_VERSION = 1
CONTRACT_VERSION = "extension/v1"
MAX_BASELINE_BYTES = 512 * 1024
MAX_BASELINE_EXTENSIONS = 200
MAX_PROVENANCE_CHARS = 1000
_EXTENSION_ID_RE = re.compile(r"^[a-z][a-z0-9-]{2,39}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SNAPSHOT_KEYS = frozenset({"schemaVersion", "provenance", "frozenAt", "extensions"})
_EXTENSION_KEYS = frozenset(
    {
        "extension_id",
        "manifest_digest",
        "version",
        "contract_version",
        "envelope",
        "capabilities",
        "secret_declaration_digest",
    }
)


def _fail(message: str) -> None:
    raise CatalogVerificationError("catalog_baseline_invalid", message)


@dataclass(frozen=True)
class BaselineExtension:
    extension_id: str
    manifest_digest: str
    version: str
    contract_version: str
    envelope: Mapping[str, Any]
    capabilities: tuple[str, ...]
    secret_declaration_digest: str


@dataclass(frozen=True)
class BaselineSnapshot:
    extensions: Mapping[str, BaselineExtension]
    order: tuple[str, ...]
    raw_digest: str | None = None


def baseline_snapshot_path() -> Path:
    """Default frozen baseline snapshot beside this module."""
    return Path(__file__).with_name("baseline.snapshot.json")


def declared_secret_slots(envelope: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The manifest's declared secret slots (names/purposes/domains only)."""
    slots: dict[str, dict[str, Any]] = {}
    for entry in envelope.get("secrets") or []:
        if isinstance(entry, Mapping) and entry.get("id"):
            slots[str(entry["id"])] = {
                "slot": str(entry["id"]),
                "purpose": entry.get("purpose"),
                "domains": [str(domain) for domain in entry.get("domains") or []],
            }
    config_schema = envelope.get("configSchema")
    properties = config_schema.get("properties") if isinstance(config_schema, Mapping) else None
    if isinstance(properties, Mapping):
        for name, field in properties.items():
            if isinstance(field, Mapping) and field.get("x-secret") is True:
                slots.setdefault(str(name), {"slot": str(name), "purpose": None, "domains": []})
    return sorted(slots.values(), key=lambda slot: slot["slot"])


def secret_declaration_digest(envelope: Mapping[str, Any]) -> str:
    """Canonical SHA-256 of the declared secret slots (lowercase 64-hex)."""
    try:
        payload = canonical_bytes(declared_secret_slots(envelope))
    except CanonicalJSONError:
        _fail("envelope is not canonical JSON")
    return hashlib.sha256(payload).hexdigest()


def parse_baseline_snapshot(document: Any, *, raw_digest: str | None = None) -> BaselineSnapshot:
    """Validate and freeze a baseline snapshot document."""
    if not isinstance(document, Mapping) or set(document.keys()) != _SNAPSHOT_KEYS:
        _fail("baseline snapshot has an invalid shape")
    schema = document.get("schemaVersion")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != 1:
        _fail("unsupported baseline snapshot schemaVersion")
    provenance = document.get("provenance")
    if (
        not isinstance(provenance, str)
        or not provenance.strip()
        or len(provenance) > MAX_PROVENANCE_CHARS
    ):
        _fail("baseline snapshot provenance is invalid")
    try:
        normalize_timestamp(document.get("frozenAt"))
    except ValueError:
        _fail("baseline snapshot frozenAt is invalid")
    raw_extensions = document.get("extensions")
    if not isinstance(raw_extensions, list) or not raw_extensions:
        _fail("baseline snapshot has no extensions")
    if len(raw_extensions) > MAX_BASELINE_EXTENSIONS:
        _fail("baseline snapshot has too many extensions")
    extensions: dict[str, BaselineExtension] = {}
    order: list[str] = []
    for index, raw in enumerate(raw_extensions):
        where = f"extensions[{index}]"
        if not isinstance(raw, Mapping) or set(raw.keys()) != _EXTENSION_KEYS:
            _fail(f"{where} has an invalid shape")
        extension_id = raw.get("extension_id")
        if not isinstance(extension_id, str) or not _EXTENSION_ID_RE.match(extension_id):
            _fail(f"{where}.extension_id is invalid")
        if extension_id in extensions:
            _fail("duplicate extension_id in baseline snapshot")
        manifest_digest = raw.get("manifest_digest")
        if not isinstance(manifest_digest, str) or not _HEX64_RE.match(manifest_digest):
            _fail(f"{where}.manifest_digest is invalid")
        version = raw.get("version")
        if not isinstance(version, str) or not _VERSION_RE.match(version):
            _fail(f"{where}.version is invalid")
        contract_version = raw.get("contract_version")
        if contract_version != CONTRACT_VERSION:
            _fail(f"{where}.contract_version is invalid")
        envelope = raw.get("envelope")
        if not isinstance(envelope, Mapping):
            _fail(f"{where}.envelope is not an object")
        try:
            canonical_bytes(envelope)
        except CanonicalJSONError:
            _fail(f"{where}.envelope is not canonical JSON")
        if envelope.get("id") != extension_id:
            _fail(f"{where}.envelope id disagrees with extension_id")
        if envelope.get("version") != version:
            _fail(f"{where}.envelope version disagrees with version")
        if envelope.get("apiVersion") != contract_version:
            _fail(f"{where}.envelope apiVersion disagrees with contract_version")
        raw_capabilities = raw.get("capabilities")
        envelope_capabilities = envelope.get("capabilities")
        if (
            not isinstance(raw_capabilities, list)
            or not all(isinstance(item, str) for item in raw_capabilities)
            or not isinstance(envelope_capabilities, list)
            or raw_capabilities != envelope_capabilities
        ):
            _fail(f"{where}.capabilities disagree with the envelope")
        digest = raw.get("secret_declaration_digest")
        if not isinstance(digest, str) or not _HEX64_RE.match(digest):
            _fail(f"{where}.secret_declaration_digest is invalid")
        if digest != secret_declaration_digest(envelope):
            _fail(f"{where}.secret_declaration_digest mismatch")
        extensions[extension_id] = BaselineExtension(
            extension_id=extension_id,
            manifest_digest=manifest_digest,
            version=version,
            contract_version=contract_version,
            envelope=dict(envelope),
            capabilities=tuple(raw_capabilities),
            secret_declaration_digest=digest,
        )
        order.append(extension_id)
    return BaselineSnapshot(
        extensions=MappingProxyType(extensions),
        order=tuple(order),
        raw_digest=raw_digest,
    )


def _read_capped_snapshot(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_BASELINE_BYTES + 1)
    except OSError:
        _fail("baseline snapshot could not be read")
    if len(raw) > MAX_BASELINE_BYTES:
        _fail("baseline snapshot exceeds the size cap")
    return raw


def baseline_snapshot_digest(path: str | Path | None = None) -> str:
    """SHA-256 lowercase hex of the exact raw snapshot file bytes."""
    source = Path(path) if path is not None else baseline_snapshot_path()
    raw = _read_capped_snapshot(source)
    return hashlib.sha256(raw).hexdigest()


def load_baseline_snapshot(path: str | Path | None = None) -> BaselineSnapshot:
    """Read, digest and validate the frozen baseline snapshot (capped read)."""
    source = Path(path) if path is not None else baseline_snapshot_path()
    raw = _read_capped_snapshot(source)
    try:
        document = loads_strict(raw, max_bytes=MAX_BASELINE_BYTES)
    except CanonicalJSONError:
        _fail("baseline snapshot is not valid strict JSON")
    return parse_baseline_snapshot(document, raw_digest=hashlib.sha256(raw).hexdigest())


def build_baseline_snapshot(
    bundled_dir: str | Path | None = None,
    *,
    frozen_at: str = "2026-12-19T00:00:00Z",
    provenance: str = (
        "Frozen pre-ledger baseline of bundled T1 manifests; embeds the full "
        "validated manifest envelope and raw manifest digest so reconciliation "
        "never reads the current filesystem. Do not regenerate on manifest bumps."
    ),
) -> dict[str, Any]:
    """Build the initial frozen snapshot document from bundled manifests."""
    base = (
        Path(bundled_dir)
        if bundled_dir is not None
        else Path(__file__).resolve().parents[1] / "builtin"
    )
    entries: list[dict[str, Any]] = []
    for manifest_path in sorted(base.glob("*/manifest.json")):
        try:
            raw = manifest_path.read_bytes()
            manifest = loads_strict(raw)
        except (OSError, CanonicalJSONError):
            _fail(f"bundled manifest is unreadable: {manifest_path.name}")
        if not isinstance(manifest, Mapping):
            _fail(f"bundled manifest is not an object: {manifest_path.name}")
        extension_id = manifest.get("id")
        version = manifest.get("version")
        if not isinstance(extension_id, str) or not isinstance(version, str):
            _fail(f"bundled manifest lacks id/version: {manifest_path.name}")
        capabilities = manifest.get("capabilities")
        if not isinstance(capabilities, list):
            capabilities = []
        entries.append(
            {
                "extension_id": extension_id,
                "manifest_digest": hashlib.sha256(raw).hexdigest(),
                "version": version,
                "contract_version": CONTRACT_VERSION,
                "envelope": dict(manifest),
                "capabilities": list(capabilities),
                "secret_declaration_digest": secret_declaration_digest(manifest),
            }
        )
    entries.sort(key=lambda entry: entry["extension_id"])
    return {
        "schemaVersion": BASELINE_SNAPSHOT_SCHEMA_VERSION,
        "provenance": provenance,
        "frozenAt": normalize_timestamp(frozen_at),
        "extensions": entries,
    }


def render_baseline_snapshot(document: Mapping[str, Any]) -> bytes:
    """Canonical deterministic bytes for a snapshot document (trailing newline)."""
    return canonical_bytes(document) + b"\n"


__all__ = [
    "BASELINE_SNAPSHOT_SCHEMA_VERSION",
    "CONTRACT_VERSION",
    "MAX_BASELINE_BYTES",
    "BaselineExtension",
    "BaselineSnapshot",
    "baseline_snapshot_digest",
    "baseline_snapshot_path",
    "build_baseline_snapshot",
    "declared_secret_slots",
    "load_baseline_snapshot",
    "parse_baseline_snapshot",
    "render_baseline_snapshot",
    "secret_declaration_digest",
]
