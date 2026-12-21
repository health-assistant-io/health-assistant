"""Catalog source/state normalization and signed-document verification.

Extracted from ``catalog_service`` (plan 0024 H3c). Source shapes, defaults,
verification order, caps and error codes are unchanged; functions call module
attributes so the canonical patch seams live here.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.extensions.catalog.baseline import load_baseline_snapshot
from app.extensions.catalog.canonical import CanonicalJSONError, canonical_bytes, loads_strict
from app.extensions.catalog.parse_catalog import (
    MAX_CATALOG_BYTES,
    BundledManifest,
    Catalog,
    catalog_path,
    load_bundled_manifests,
    load_verified_catalog,
)
from app.extensions.catalog.signing import (
    CatalogVerificationError,
    TrustAnchor,
    parse_rfc3339_utc,
)
from app.extensions.extension_sources import SourceRefError, parse_url

from .constants import (
    _HEX64_RE,
    _SOURCE_ERROR_MESSAGES,
    CATALOG_MODES,
    CATALOG_SOURCE_SCHEMA_VERSION,
    CATALOG_STATE_SCHEMA_VERSION,
    DEFAULT_REFRESH_INTERVAL_MINUTES,
    MAX_KNOWN_REVOCATIONS,
    MAX_REFRESH_INTERVAL_MINUTES,
    MAX_STATE_BYTES,
    MIN_REFRESH_INTERVAL_MINUTES,
)
from .types import CatalogServiceError


def default_catalog_source() -> dict[str, Any]:
    """The bundled-default catalog source configuration."""
    return {
        "schemaVersion": CATALOG_SOURCE_SCHEMA_VERSION,
        "mode": "bundled",
        "url": None,
        "autoRefresh": True,
        "refreshIntervalMinutes": DEFAULT_REFRESH_INTERVAL_MINUTES,
    }


def _default_state() -> dict[str, Any]:
    return {
        "schemaVersion": CATALOG_STATE_SCHEMA_VERSION,
        "source": None,
        "sourceUrl": None,
        "verifiedKeyId": None,
        "catalogVersion": None,
        "catalogDigest": None,
        "generatedAt": None,
        "fetchedAt": None,
        "lastCheckedAt": None,
        "lastSuccessAt": None,
        "lastError": None,
        "etag": None,
        "lastModified": None,
        "envelope": None,
        "knownRevocations": [],
    }


def _normalized_state(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    state = _default_state()
    if isinstance(raw, Mapping):
        state.update(dict(raw))
    return state


def normalize_catalog_source(raw: Any) -> dict[str, Any]:
    """Normalize persisted source JSON onto the closed shape (resilient read)."""
    out = default_catalog_source()
    if not isinstance(raw, Mapping):
        return out
    mode = raw.get("mode")
    if isinstance(mode, str) and mode in CATALOG_MODES:
        out["mode"] = mode
    url = raw.get("url")
    if isinstance(url, str) and url:
        out["url"] = url
    auto_refresh = raw.get("autoRefresh")
    if isinstance(auto_refresh, bool):
        out["autoRefresh"] = auto_refresh
    interval = raw.get("refreshIntervalMinutes")
    if (
        isinstance(interval, int)
        and not isinstance(interval, bool)
        and MIN_REFRESH_INTERVAL_MINUTES <= interval <= MAX_REFRESH_INTERVAL_MINUTES
    ):
        out["refreshIntervalMinutes"] = interval
    return out


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _aware_now(now: datetime | None) -> datetime:
    if now is None:
        return _utc_now()
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise CatalogServiceError("catalog_parse_error", "verification time must be aware")
    return now.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_source_fields(
    mode: Any, url: Any, auto_refresh: Any, refresh_interval_minutes: Any
) -> tuple[str, str | None, bool, int]:
    if not isinstance(mode, str) or mode not in CATALOG_MODES:
        raise CatalogServiceError("catalog_source_invalid", "catalog source mode is invalid")
    if not isinstance(auto_refresh, bool):
        raise CatalogServiceError("catalog_source_invalid", "autoRefresh must be a boolean")
    if (
        isinstance(refresh_interval_minutes, bool)
        or not isinstance(refresh_interval_minutes, int)
        or not (
            MIN_REFRESH_INTERVAL_MINUTES <= refresh_interval_minutes <= MAX_REFRESH_INTERVAL_MINUTES
        )
    ):
        raise CatalogServiceError(
            "catalog_source_invalid", "refreshIntervalMinutes is out of range"
        )
    if mode == "remote":
        if not isinstance(url, str) or not url:
            raise CatalogServiceError(
                "catalog_source_invalid", "a remote catalog source requires a URL"
            )
        try:
            canonical_url = parse_url(url)
        except SourceRefError as exc:
            message = _SOURCE_ERROR_MESSAGES.get(exc.code, "catalog source URL is invalid")
            raise CatalogServiceError(exc.code, message) from exc
    else:
        if url not in (None, ""):
            raise CatalogServiceError(
                "catalog_source_invalid",
                "a catalog source URL is only allowed in remote mode",
            )
        canonical_url = None
    return mode, canonical_url, auto_refresh, refresh_interval_minutes


def _check_state_caps(state: Mapping[str, Any]) -> None:
    known = state.get("knownRevocations")
    if isinstance(known, list) and len(known) > MAX_KNOWN_REVOCATIONS:
        raise CatalogServiceError(
            "catalog_state_oversize", "catalog known revocations exceed the cap"
        )
    envelope = state.get("envelope")
    if envelope is not None:
        if not isinstance(envelope, Mapping):
            raise CatalogServiceError(
                "catalog_parse_error", "persisted catalog envelope is invalid"
            )
        try:
            envelope_size = len(canonical_bytes(envelope))
        except CanonicalJSONError as exc:
            raise CatalogServiceError(
                "catalog_parse_error", "persisted catalog envelope is not canonical JSON"
            ) from exc
        if envelope_size > MAX_CATALOG_BYTES:
            raise CatalogServiceError(
                "catalog_state_oversize", "catalog envelope exceeds the size cap"
            )
    try:
        state_size = len(canonical_bytes(dict(state)))
    except CanonicalJSONError as exc:
        raise CatalogServiceError(
            "catalog_parse_error", "catalog state is not canonical JSON"
        ) from exc
    if state_size > MAX_STATE_BYTES:
        raise CatalogServiceError("catalog_state_oversize", "catalog state exceeds the size cap")


def _envelope_bytes_from_state(envelope: Any) -> bytes:
    if not isinstance(envelope, Mapping):
        raise CatalogServiceError("catalog_parse_error", "persisted catalog envelope is invalid")
    try:
        raw = canonical_bytes(envelope)
    except CanonicalJSONError as exc:
        raise CatalogServiceError(
            "catalog_parse_error", "persisted catalog envelope is not canonical JSON"
        ) from exc
    if len(raw) > MAX_CATALOG_BYTES:
        raise CatalogServiceError("catalog_state_oversize", "catalog envelope exceeds the size cap")
    return raw


def _expected_baseline_digest() -> str:
    try:
        snapshot = load_baseline_snapshot()
    except CatalogVerificationError as exc:
        raise CatalogServiceError(
            "catalog_baseline_invalid", "baseline snapshot failed verification"
        ) from exc
    digest = snapshot.raw_digest
    if not isinstance(digest, str) or not _HEX64_RE.match(digest):
        raise CatalogServiceError("catalog_baseline_invalid", "baseline snapshot digest is invalid")
    return digest


def verify_catalog_document(
    raw: bytes,
    *,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
) -> Catalog:
    """Verify-before-parse a signed catalog envelope and its baseline digest."""
    if len(raw) > MAX_CATALOG_BYTES:
        raise CatalogServiceError(
            "catalog_document_oversize", "catalog document exceeds the size cap"
        )
    try:
        catalog = load_verified_catalog(raw, anchor=anchor, now=_aware_now(now))
    except CatalogVerificationError as exc:
        raise CatalogServiceError(exc.code, exc.message) from exc
    if catalog.baseline_snapshot_digest != _expected_baseline_digest():
        raise CatalogServiceError(
            "catalog_baseline_invalid",
            "catalog baseline snapshot digest does not match the image",
        )
    return catalog


def _load_bundled_verified(
    *,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
) -> Catalog:
    now_dt = _aware_now(now)
    try:
        bindings = load_bundled_manifests()
        catalog = load_verified_catalog(
            catalog_path(),
            anchor=anchor,
            now=now_dt,
            bundled_manifests=bindings,
        )
    except CatalogVerificationError as exc:
        raise CatalogServiceError(exc.code, exc.message) from exc
    if catalog.baseline_snapshot_digest != _expected_baseline_digest():
        raise CatalogServiceError(
            "catalog_baseline_invalid",
            "catalog baseline snapshot digest does not match the image",
        )
    return catalog


def _load_bundled_bindings() -> Mapping[str, BundledManifest]:
    try:
        return load_bundled_manifests()
    except CatalogVerificationError as exc:
        raise CatalogServiceError(exc.code, exc.message) from exc


def _parse_envelope_dict(raw: bytes) -> dict[str, Any]:
    try:
        document = loads_strict(raw, max_bytes=MAX_CATALOG_BYTES)
    except CanonicalJSONError as exc:
        raise CatalogServiceError(
            "catalog_parse_error", "catalog document is not valid strict JSON"
        ) from exc
    if not isinstance(document, Mapping):
        raise CatalogServiceError("catalog_schema_invalid", "catalog envelope must be an object")
    envelope = dict(document)
    try:
        canonical_bytes(envelope)
    except CanonicalJSONError as exc:
        raise CatalogServiceError(
            "catalog_parse_error", "catalog envelope is not canonical JSON"
        ) from exc
    return envelope


def _catalog_order_key(catalog: Catalog) -> tuple[datetime, str]:
    return (parse_rfc3339_utc(catalog.generated_at), catalog.catalog_version)


def _offline_source_from(raw_source: Any) -> dict[str, Any]:
    current = normalize_catalog_source(raw_source)
    return {
        "schemaVersion": CATALOG_SOURCE_SCHEMA_VERSION,
        "mode": "offline",
        "url": None,
        "autoRefresh": current["autoRefresh"],
        "refreshIntervalMinutes": current["refreshIntervalMinutes"],
    }


__all__ = [
    "_aware_now",
    "_catalog_order_key",
    "_check_state_caps",
    "_default_state",
    "_envelope_bytes_from_state",
    "_expected_baseline_digest",
    "_iso",
    "_load_bundled_bindings",
    "_load_bundled_verified",
    "_normalized_state",
    "_offline_source_from",
    "_parse_envelope_dict",
    "_utc_now",
    "_validate_source_fields",
    "default_catalog_source",
    "normalize_catalog_source",
    "verify_catalog_document",
]
