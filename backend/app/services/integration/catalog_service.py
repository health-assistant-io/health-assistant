"""Official signed integration catalog service (ADR-0089 D3/D4/D5/D8).

Resolution, guarded refresh, ordered persistence, offline import, source
configuration, monotone revocation union and admin status all live here. The
verified signed payload is the only source of catalog metadata; bundled
manifest bindings re-derive permission authority (capabilities, data classes,
version, compatibility) from the image's ``builtin/*/manifest.json`` bytes.

Writers serialise on ``SELECT ... FOR UPDATE`` of the singleton
``integration_catalog_state`` row (``key = 'default'``) inside the same
transaction as their mutations, required audit rows and single commit.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.extensions import lifecycle, polite_http
from app.extensions.catalog.baseline import (
    baseline_snapshot_path,
    load_baseline_snapshot,
    secret_declaration_digest,
)
from app.extensions.catalog.canonical import CanonicalJSONError, canonical_bytes, loads_strict
from app.extensions.catalog.device_catalog import DeviceCatalog
from app.extensions.catalog.parse_catalog import (
    MAX_CATALOG_BYTES,
    BundledManifest,
    Catalog,
    IntegrationEntry,
    Revocation,
    catalog_path,
    load_bundled_manifests,
    load_verified_catalog,
    semver_gt,
)
from app.extensions.catalog.signing import (
    CatalogVerificationError,
    TrustAnchor,
    normalize_timestamp,
    parse_rfc3339_utc,
    trust_anchor_path,
)
from app.extensions.contract import CONNECTOR_KIND_VERSION, ENVELOPE_API_VERSION
from app.extensions.errors import ExtensionError
from app.extensions.extension_sources import SourceRefError, parse_url
from app.extensions.polite_http import NetGuardConfig, PoliteHttpConfig, PoliteResponse
from app.models.enums import ExtensionConsentDecision, IntegrationStatus
from app.models.extension_catalog_model import (
    DEFAULT_CATALOG_STATE_KEY,
    CatalogEntryVersion,
    IntegrationCatalogState,
    catalog_entry_version_id,
    load_or_create_catalog_state,
)
from app.models.extension_source_model import ExtensionConsent
from app.models.user_integration import UserIntegration
from app.services.audit.audit_service import log_audit_action

logger = logging.getLogger(__name__)

CATALOG_SOURCE_SCHEMA_VERSION = 1
CATALOG_STATE_SCHEMA_VERSION = 1
CATALOG_MODES = ("bundled", "remote", "offline")
DEFAULT_REFRESH_INTERVAL_MINUTES = 360
MIN_REFRESH_INTERVAL_MINUTES = 1
MAX_REFRESH_INTERVAL_MINUTES = 10080
MAX_STATE_BYTES = 1024 * 1024
MAX_KNOWN_REVOCATIONS = 2000
MAX_ERROR_MESSAGE_CHARS = 200
MAX_IMPORT_BODY_BYTES = MAX_CATALOG_BYTES + 64 * 1024
CATALOG_REFRESH_LOCK_KEY = "integration_catalog:refresh"
CATALOG_REFRESH_LOCK_TTL_SECONDS = 300
CATALOG_ADMIN_REFRESH_MIN_INTERVAL_SECONDS = 60
CATALOG_WORKER_REFRESH_TOLERANCE_SECONDS = 120

CATALOG_NET_GUARD = NetGuardConfig(
    allowed_hosts=frozenset(),
    allow_private=False,
    block_private_ranges=True,
)
CATALOG_REQUESTS_PER_MINUTE = 6
CATALOG_CONNECT_TIMEOUT = 5.0
CATALOG_READ_TIMEOUT = 15.0
CATALOG_MAX_RETRIES = 2
CATALOG_MAX_REDIRECTS = 2
CATALOG_RESPECT_ROBOTS = True
CATALOG_PIN_RESOLVED_ADDRESS = True
CATALOG_USER_AGENT = "NeuronectionHealthCatalog/1.0"
#: Per-process persistent per-host token bucket shared by admin and worker
#: refreshes (requests_per_minute=6). Multi-worker processes each keep their
#: own bucket; the DB-backed admin minimum interval and Redis single-flight
#: lock bound cross-process manual refresh throughput.
CATALOG_RATE_LIMITER = polite_http.HostRateLimiter(requests_per_minute=CATALOG_REQUESTS_PER_MINUTE)

_RELEASE_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_REVOCATION_ID_RE = re.compile(r"^[a-z][a-z0-9-]{2,39}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_REASON_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_KNOWN_RECORD_KEYS = frozenset({"id", "version", "manifestDigest", "reasonKey", "revokedAt"})
_REVOCATION_CACHE: dict[str, dict[str, str]] = {}
_REVOCATION_CACHE_LIMIT = 16

_SOURCE_ERROR_MESSAGES = {
    "URI_INVALID": "catalog source URL is not a valid https URL",
    "NET_DENIED": "catalog source URL scheme is refused",
}
_FETCH_ERROR_MESSAGES = {
    "net-denied": "catalog fetch denied by the network guard",
    "unreachable": "catalog source is unreachable",
    "rate-limited": "catalog source rate-limited the request",
    "auth": "catalog source rejected the request",
    "provider": "catalog source returned an error",
    "protocol": "catalog source protocol error",
    "invalid": "catalog fetch request is invalid",
    "not-ready": "catalog fetch runtime is not ready",
    "io": "catalog fetch I/O error",
    "canceled": "catalog fetch was canceled",
}

_OVERSIZE_CODES = frozenset({"catalog_state_oversize", "catalog_document_oversize"})


class CatalogServiceError(ValueError):
    """Typed catalogue refusal (bounded ``code`` + safe ``message``)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        reason_key: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code if _CODE_RE.match(code) else "catalog_error"
        self.message = (message or "catalog operation refused")[:MAX_ERROR_MESSAGE_CHARS]
        self.reason_key = reason_key
        self.details: dict[str, Any] = dict(details) if details else {}
        super().__init__(f"{self.code}: {self.message}")


@dataclass(frozen=True)
class BundledEntryContext:
    """A resolved official bundled entry (manifest binding + effective entry)."""

    resolved: ResolvedCatalog
    binding: BundledManifest
    entry: IntegrationEntry
    extension_id: str
    domain: str


@dataclass(frozen=True)
class ResolvedCatalog:
    """The effective verified catalog plus effective revocations."""

    catalog: Catalog
    source: str
    revocations: tuple[Revocation, ...]
    source_config: dict[str, Any]
    state: Mapping[str, Any]
    bundled: Catalog

    @property
    def verified_key_id(self) -> str:
        return self.catalog.verified_key_id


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


def _record_from_revocation(revocation: Revocation) -> dict[str, Any]:
    return {
        "id": revocation.id,
        "version": revocation.version,
        "manifestDigest": revocation.manifest_digest,
        "reasonKey": revocation.reason_key,
        "revokedAt": revocation.revoked_at,
    }


def _parse_known_revocations(raw: Any) -> tuple[Revocation, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise CatalogServiceError("catalog_revocation_invalid", "known revocations must be a list")
    if len(raw) > MAX_KNOWN_REVOCATIONS:
        raise CatalogServiceError(
            "catalog_state_oversize", "catalog known revocations exceed the cap"
        )
    records: list[Revocation] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for index, item in enumerate(raw):
        where = f"knownRevocations[{index}]"
        if not isinstance(item, Mapping) or not set(item.keys()) <= _KNOWN_RECORD_KEYS:
            raise CatalogServiceError("catalog_revocation_invalid", f"{where} has an invalid shape")
        if not {"id", "reasonKey", "revokedAt"} <= set(item.keys()):
            raise CatalogServiceError(
                "catalog_revocation_invalid", f"{where} is missing required fields"
            )
        selector_id = item.get("id")
        if not isinstance(selector_id, str) or not _REVOCATION_ID_RE.match(selector_id):
            raise CatalogServiceError("catalog_revocation_invalid", f"{where}.id is invalid")
        version = item.get("version")
        if version is not None and (not isinstance(version, str) or not _VERSION_RE.match(version)):
            raise CatalogServiceError("catalog_revocation_invalid", f"{where}.version is invalid")
        manifest_digest = item.get("manifestDigest")
        if manifest_digest is not None and (
            not isinstance(manifest_digest, str) or not _HEX64_RE.match(manifest_digest)
        ):
            raise CatalogServiceError(
                "catalog_revocation_invalid", f"{where}.manifestDigest is invalid"
            )
        if version is not None and manifest_digest is not None:
            raise CatalogServiceError(
                "catalog_revocation_invalid", f"{where} carries two selectors"
            )
        reason_key = item.get("reasonKey")
        if not isinstance(reason_key, str) or not _REASON_KEY_RE.match(reason_key):
            raise CatalogServiceError("catalog_revocation_invalid", f"{where}.reasonKey is invalid")
        try:
            revoked_at = normalize_timestamp(item.get("revokedAt"))
        except ValueError as exc:
            raise CatalogServiceError(
                "catalog_revocation_invalid", f"{where}.revokedAt is invalid"
            ) from exc
        selector = (selector_id, version, manifest_digest)
        if selector in seen:
            raise CatalogServiceError(
                "catalog_revocation_invalid", f"{where} duplicates a selector"
            )
        seen.add(selector)
        records.append(
            Revocation(
                id=selector_id,
                version=version,
                manifest_digest=manifest_digest,
                reason_key=reason_key,
                revoked_at=revoked_at,
            )
        )
    return tuple(records)


def _merge_known_revocations(
    existing: Sequence[Revocation], new: Sequence[Revocation]
) -> tuple[list[dict[str, Any]], bool]:
    merged: dict[tuple[str, str | None, str | None], Revocation] = {}
    for revocation in (*existing, *new):
        merged.setdefault(revocation.selector, revocation)
    records = [_record_from_revocation(revocation) for revocation in merged.values()]
    if len(records) > MAX_KNOWN_REVOCATIONS:
        return records[:MAX_KNOWN_REVOCATIONS], True
    return records, False


def _union_revocations(*groups: Sequence[Revocation]) -> tuple[Revocation, ...]:
    seen: set[tuple[str, str | None, str | None]] = set()
    out: list[Revocation] = []
    for group in groups:
        for revocation in group:
            if revocation.selector in seen:
                continue
            seen.add(revocation.selector)
            out.append(revocation)
    return tuple(out)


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


def revocation_matches_entry(
    revocations: Sequence[Revocation], entry: IntegrationEntry
) -> Revocation | None:
    """First effective revocation matching a catalog entry's identity."""
    for revocation in revocations:
        if revocation.matches(
            entry.id,
            version=entry.version,
            manifest_digest=entry.manifest_digest,
        ):
            return revocation
    return None


def revocation_matches_provider(
    revocations: Sequence[Revocation],
    extension_id: str,
    binding: BundledManifest | None,
) -> Revocation | None:
    """First effective revocation matching a provider's running fingerprint."""
    version = binding.version if binding is not None else None
    digest = binding.manifest_digest if binding is not None else None
    for revocation in revocations:
        if revocation.id != extension_id:
            continue
        if revocation.version is not None and (binding is None or version != revocation.version):
            continue
        if revocation.manifest_digest is not None and (
            binding is None or digest != revocation.manifest_digest
        ):
            continue
        return revocation
    return None


def revoked_provider_reasons(
    revocations: Sequence[Revocation],
    bindings: Mapping[str, BundledManifest] | None = None,
) -> dict[str, Revocation]:
    """Map provider domains (``withings``) to their effective revocation."""
    resolved = bindings if bindings is not None else _load_bundled_bindings()
    out: dict[str, Revocation] = {}
    for revocation in revocations:
        binding = resolved.get(revocation.id)
        if revocation.version is not None and (
            binding is None or binding.version != revocation.version
        ):
            continue
        if revocation.manifest_digest is not None and (
            binding is None or binding.manifest_digest != revocation.manifest_digest
        ):
            continue
        domain = revocation.id.replace("-", "_")
        out.setdefault(domain, revocation)
    return out


def _state_row_of(value: Any) -> IntegrationCatalogState | None:
    return value if isinstance(value, IntegrationCatalogState) else None


async def _read_state_row(db: AsyncSession) -> IntegrationCatalogState | None:
    result = await db.execute(
        select(IntegrationCatalogState).where(
            IntegrationCatalogState.key == DEFAULT_CATALOG_STATE_KEY
        )
    )
    return _state_row_of(result.scalar_one_or_none())


async def load_effective_catalog(
    db: AsyncSession,
    *,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
    state_row: IntegrationCatalogState | None = None,
) -> ResolvedCatalog:
    """Resolve the effective verified catalog: last-good cache → bundled.

    The bundled catalog is always verified first; a bundled signature/schema
    failure is CRITICAL and raises typed ``catalog_unavailable``. The last-good
    cache is re-verified against the current anchor and baseline snapshot on
    every load (no cross-request cache can bypass key expiry/rotation).
    """
    now_dt = _aware_now(now)
    try:
        bundled = _load_bundled_verified(anchor=anchor, now=now_dt)
    except CatalogServiceError as exc:
        logger.critical("Official bundled integration catalog failed verification (%s)", exc.code)
        raise CatalogServiceError(
            "catalog_unavailable", "the official bundled integration catalog is unavailable"
        ) from exc
    row = _state_row_of(state_row) if state_row is not None else await _read_state_row(db)
    source = normalize_catalog_source(row.source if row is not None else None)
    row_state = row.state if row is not None and isinstance(row.state, Mapping) else {}
    state = dict(row_state)
    active: Catalog | None = None
    active_source: str | None = None
    if source["mode"] in ("remote", "offline") and state.get("envelope") is not None:
        try:
            raw = _envelope_bytes_from_state(state.get("envelope"))
            candidate = verify_catalog_document(raw, anchor=anchor, now=now_dt)
            active = candidate
            stored_source = state.get("source")
            if stored_source in ("remote", "offline"):
                active_source = str(stored_source)
            else:
                active_source = "offline" if source["mode"] == "offline" else "remote"
        except CatalogServiceError as exc:
            logger.warning(
                "Official catalog last-good cache rejected (%s); falling back to bundled",
                exc.code,
            )
            active = None
            active_source = None
    try:
        known = _parse_known_revocations(state.get("knownRevocations"))
    except CatalogServiceError as exc:
        logger.critical("Integration catalog state is invalid (%s)", exc.code)
        raise CatalogServiceError(
            "catalog_unavailable", "the integration catalog state is invalid"
        ) from exc
    effective = active if active is not None else bundled
    effective_source = active_source if active is not None and active_source else "bundled"
    revocations = _union_revocations(
        bundled.revocations,
        active.revocations if active is not None else (),
        known,
    )
    return ResolvedCatalog(
        catalog=effective,
        source=effective_source,
        revocations=revocations,
        source_config=source,
        state=state,
        bundled=bundled,
    )


def _safe_fetch_message(exc: polite_http.PoliteHttpError) -> str:
    return _FETCH_ERROR_MESSAGES.get(exc.code, "catalog fetch failed")[:MAX_ERROR_MESSAGE_CHARS]


def _is_json_media_type(headers: Mapping[str, str]) -> bool:
    content_type = ""
    for key, value in headers.items():
        if key.lower() == "content-type":
            content_type = value
            break
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or media_type.endswith("+json")


def _conditional_headers(state: Mapping[str, Any]) -> dict[str, str]:
    return polite_http.conditional_headers(
        {
            "etag": state.get("etag"),
            "last_modified": state.get("lastModified"),
        }
    )


def _merged_validators(
    state: Mapping[str, Any], response_etag: str | None, response_last_modified: str | None
) -> tuple[str | None, str | None]:
    merged = polite_http.merge_cache_state(
        {
            "etag": state.get("etag"),
            "last_modified": state.get("lastModified"),
        },
        response_etag,
        response_last_modified,
    )
    etag = merged.get("etag")
    last_modified = merged.get("last_modified")
    return (
        etag if isinstance(etag, str) else None,
        last_modified if isinstance(last_modified, str) else None,
    )


def _polite_config(host: str) -> PoliteHttpConfig:
    return PoliteHttpConfig(
        guard=CATALOG_NET_GUARD,
        domains=frozenset({host.lower()}),
        requests_per_minute=CATALOG_REQUESTS_PER_MINUTE,
        max_response_bytes=MAX_CATALOG_BYTES,
        connect_timeout=CATALOG_CONNECT_TIMEOUT,
        read_timeout=CATALOG_READ_TIMEOUT,
        max_retries=CATALOG_MAX_RETRIES,
        max_redirects=CATALOG_MAX_REDIRECTS,
        user_agent=CATALOG_USER_AGENT,
        respect_robots=CATALOG_RESPECT_ROBOTS,
        pin_resolved_address=CATALOG_PIN_RESOLVED_ADDRESS,
    )


async def _fetch_catalog_document(
    url: str,
    *,
    state: Mapping[str, Any],
    anchor: TrustAnchor | str | Path | None,
    now: datetime,
    client: httpx.AsyncClient | None,
    resolver: polite_http.Resolver | None,
    sleep: Callable[[float], Awaitable[None]] | None,
    rate: polite_http.HostRateLimiter | None,
    robots: polite_http.RobotsCache | None,
    rng: Callable[[float], float] | None,
) -> tuple[str, dict[str, Any]]:
    """One guarded conditional GET; returns ``(outcome, data)`` without raising."""
    try:
        canonical_url = parse_url(url)
    except SourceRefError as exc:
        return (
            "error",
            {
                "code": exc.code,
                "message": _SOURCE_ERROR_MESSAGES.get(exc.code, "catalog source URL is invalid"),
            },
        )
    host = urlsplit(canonical_url).hostname or ""
    if not host:
        return ("error", {"code": "URI_INVALID", "message": "catalog source URL is invalid"})
    try:
        resolved = await polite_http.assert_safe_url(
            canonical_url, config=CATALOG_NET_GUARD, resolver=resolver
        )
    except polite_http.PoliteHttpError as exc:
        return ("error", {"code": exc.code, "message": _safe_fetch_message(exc)})
    if not resolved:
        return (
            "error",
            {"code": "unreachable", "message": "catalog source host could not be resolved"},
        )
    headers = {"Accept": "application/json"}
    headers.update(_conditional_headers(state))
    created_client = client is None
    active_client = client
    if active_client is None:
        active_client = httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(
                connect=CATALOG_CONNECT_TIMEOUT,
                read=CATALOG_READ_TIMEOUT,
                write=CATALOG_READ_TIMEOUT,
                pool=CATALOG_CONNECT_TIMEOUT,
            ),
        )
    try:
        response: PoliteResponse = await polite_http.polite_get(
            canonical_url,
            client=active_client,
            config=_polite_config(host),
            headers=headers,
            resolver=resolver,
            rate=rate,
            robots=robots,
            sleep=sleep if sleep is not None else asyncio.sleep,
            rng=rng,
        )
    except polite_http.PoliteHttpError as exc:
        return ("error", {"code": exc.code, "message": _safe_fetch_message(exc)})
    except (httpx.HTTPError, OSError):
        return (
            "error",
            {"code": "unreachable", "message": "catalog source is unreachable"},
        )
    finally:
        if created_client:
            await active_client.aclose()
    if response.status == 304:
        return (
            "not_modified",
            {"etag": response.etag, "lastModified": response.last_modified},
        )
    if response.status != 200:
        return (
            "error",
            {
                "code": "catalog_http_status",
                "message": f"catalog source returned HTTP {response.status}",
            },
        )
    if response.truncated:
        return (
            "error",
            {
                "code": "catalog_document_oversize",
                "message": "catalog document exceeds the size cap",
            },
        )
    if not _is_json_media_type(response.headers):
        return (
            "error",
            {
                "code": "catalog_content_type_invalid",
                "message": "catalog response is not JSON",
            },
        )
    raw = response.body.encode("utf-8")
    if len(raw) > MAX_CATALOG_BYTES:
        return (
            "error",
            {
                "code": "catalog_document_oversize",
                "message": "catalog document exceeds the size cap",
            },
        )
    try:
        catalog = verify_catalog_document(raw, anchor=anchor, now=now)
        envelope = _parse_envelope_dict(raw)
    except CatalogServiceError as exc:
        return ("error", {"code": exc.code, "message": exc.message})
    return (
        "verified",
        {
            "catalog": catalog,
            "envelope": envelope,
            "etag": response.etag,
            "lastModified": response.last_modified,
        },
    )


async def _audit_catalog(
    db: AsyncSession,
    action: str,
    *,
    actor_id: Any = None,
    tenant_id: Any = None,
    outcome: str = "ok",
    new_value: Mapping[str, Any] | None = None,
    required: bool = True,
) -> None:
    await log_audit_action(
        tenant_id=tenant_id,
        user_id=actor_id,
        action=action,
        resource_type="integration_catalog",
        resource_id=None,
        outcome=outcome,
        new_value=dict(new_value) if new_value is not None else None,
        required=required,
        session=db,
    )


def _failure_audit_action(code: str) -> str:
    if code in _OVERSIZE_CODES:
        return "integration_catalog.state_cap_refused"
    return "integration_catalog.refresh_failed"


def _record_failure_state(
    base_state: Mapping[str, Any] | None,
    *,
    code: str,
    message: str,
    now_iso: str,
) -> dict[str, Any]:
    state = _normalized_state(base_state)
    state["schemaVersion"] = CATALOG_STATE_SCHEMA_VERSION
    state["lastCheckedAt"] = now_iso
    state["lastError"] = {
        "code": code,
        "message": message[:MAX_ERROR_MESSAGE_CHARS],
    }
    try:
        _check_state_caps(state)
    except CatalogServiceError:
        return _normalized_state(base_state)
    return state


async def _persist_failure(
    db: AsyncSession,
    row: IntegrationCatalogState,
    base_state: Mapping[str, Any] | None,
    *,
    code: str,
    message: str,
    trigger: str,
    actor_id: Any,
    tenant_id: Any,
    now_iso: str,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    state = _record_failure_state(base_state, code=code, message=message, now_iso=now_iso)
    cast(Any, row).state = state
    flag_modified(row, "state")
    audit_value: dict[str, Any] = {
        "trigger": trigger,
        "code": code,
        "lastCheckedAt": now_iso,
    }
    if extra:
        audit_value.update(dict(extra))
    await _audit_catalog(
        db,
        _failure_audit_action(code),
        actor_id=actor_id,
        tenant_id=tenant_id,
        outcome="error",
        new_value=audit_value,
    )
    base = dict(base_state or {})
    return {
        "status": "failed",
        "code": code,
        "message": message[:MAX_ERROR_MESSAGE_CHARS],
        "lastCheckedAt": now_iso,
        "catalogVersion": base.get("catalogVersion"),
        "catalogDigest": base.get("catalogDigest"),
    }


def _last_good_catalog(
    state: Mapping[str, Any],
    *,
    anchor: TrustAnchor | str | Path | None,
    now: datetime,
) -> Catalog | None:
    envelope = state.get("envelope")
    if envelope is None:
        return None
    try:
        raw = _envelope_bytes_from_state(envelope)
        return verify_catalog_document(raw, anchor=anchor, now=now)
    except CatalogServiceError:
        return None


async def _disable_revoked_for_map(
    db: AsyncSession,
    provider_map: Mapping[str, Revocation],
) -> list[str]:
    if not provider_map:
        return []
    domains = tuple(sorted(provider_map))
    integrations = (
        (
            await db.execute(
                select(UserIntegration).where(
                    UserIntegration.provider.in_(domains),
                    UserIntegration.status == IntegrationStatus.ACTIVE,
                )
            )
        )
        .scalars()
        .all()
    )
    disabled_domains: set[str] = set()
    for integration in integrations:
        revocation = provider_map[str(integration.provider)]
        integration.status = IntegrationStatus.ERROR
        disabled_domains.add(str(integration.provider))
        await log_audit_action(
            tenant_id=integration.tenant_id,
            user_id=integration.user_id,
            action="integration.revoked_disable",
            resource_type="user_integration",
            resource_id=integration.id,
            outcome="ok",
            new_value={
                "provider": str(integration.provider),
                "extensionId": revocation.id,
                "reasonKey": revocation.reason_key,
                "revokedAt": revocation.revoked_at,
            },
            required=True,
            session=db,
        )
    return sorted(disabled_domains)


def unload_revoked_domains(domains: Sequence[str]) -> None:
    """Unload refreshed-revoked providers from this process's registry (best effort)."""
    if not domains:
        return
    try:
        from app.extensions.registry import integration_registry

        for domain in domains:
            integration_registry.unload(domain)
    except Exception as exc:  # pragma: no cover - defensive process boundary
        logger.warning("Could not unload revoked integration provider(s): %s", exc)


def _accepted_state(
    *,
    existing_state: Mapping[str, Any],
    catalog: Catalog,
    envelope: Mapping[str, Any],
    source_name: str,
    source_url: str | None,
    etag: str | None,
    last_modified: str | None,
    now_iso: str,
    known_revocations: list[dict[str, Any]],
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "schemaVersion": CATALOG_STATE_SCHEMA_VERSION,
        "source": source_name,
        "sourceUrl": source_url,
        "verifiedKeyId": catalog.verified_key_id,
        "catalogVersion": catalog.catalog_version,
        "catalogDigest": catalog.catalog_digest,
        "generatedAt": catalog.generated_at,
        "fetchedAt": now_iso,
        "lastCheckedAt": now_iso,
        "lastSuccessAt": now_iso,
        "lastError": None,
        "etag": etag,
        "lastModified": last_modified,
        "envelope": dict(envelope),
        "knownRevocations": known_revocations,
    }
    baseline = existing_state.get("baseline")
    if isinstance(baseline, Mapping) and baseline:
        state["baseline"] = dict(baseline)
    return state


async def _read_source_snapshot(db: AsyncSession) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read source/state without holding a transaction across outbound HTTP."""
    result = await db.execute(
        select(IntegrationCatalogState.source, IntegrationCatalogState.state).where(
            IntegrationCatalogState.key == DEFAULT_CATALOG_STATE_KEY
        )
    )
    row = result.first()
    if row is None:
        source = default_catalog_source()
        state: dict[str, Any] = {}
    else:
        raw_source, raw_state = row[0], row[1]
        source = normalize_catalog_source(raw_source)
        state = dict(raw_state) if isinstance(raw_state, Mapping) else {}
    await db.rollback()
    return source, state


def _elapsed_since_last_check(state: Mapping[str, Any], now: datetime) -> float | None:
    raw = state.get("lastCheckedAt")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        checked = parse_rfc3339_utc(raw)
    except ValueError:
        return None
    return (now - checked).total_seconds()


def _refresh_interval_minutes(source: Mapping[str, Any]) -> int:
    raw = source.get("refreshIntervalMinutes")
    if (
        isinstance(raw, int)
        and not isinstance(raw, bool)
        and MIN_REFRESH_INTERVAL_MINUTES <= raw <= MAX_REFRESH_INTERVAL_MINUTES
    ):
        return raw
    return DEFAULT_REFRESH_INTERVAL_MINUTES


def _worker_refresh_not_due(
    state: Mapping[str, Any], source: Mapping[str, Any], now: datetime
) -> bool:
    elapsed = _elapsed_since_last_check(state, now)
    if elapsed is None:
        return False
    return (
        elapsed + CATALOG_WORKER_REFRESH_TOLERANCE_SECONDS < _refresh_interval_minutes(source) * 60
    )


def _admin_refresh_throttled(state: Mapping[str, Any], now: datetime) -> bool:
    elapsed = _elapsed_since_last_check(state, now)
    if elapsed is None:
        return False
    return elapsed < CATALOG_ADMIN_REFRESH_MIN_INTERVAL_SECONDS


async def refresh_catalog(
    db: AsyncSession,
    *,
    trigger: str = "admin",
    actor_id: Any = None,
    tenant_id: Any = None,
    commit: bool = True,
    respect_auto_refresh: bool = False,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
    client: httpx.AsyncClient | None = None,
    resolver: polite_http.Resolver | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    rate: polite_http.HostRateLimiter | None = None,
    robots: polite_http.RobotsCache | None = None,
    rng: Callable[[float], float] | None = None,
) -> dict[str, Any]:
    """Guarded remote refresh with ordering, caps, revocation merge and audit.

    Source/state are read (and the read transaction closed) before the guarded
    outbound HTTP fetch, so no ``FOR UPDATE`` row lock is held across network
    I/O. After fetch/verify the row is locked and the current source/state is
    re-read: a source URL/mode change while fetching discards the stale fetch
    as ``skipped: source_changed``; otherwise ordering/idempotency/caps are
    re-evaluated against the fresh state before persistence and audit.
    """
    now_dt = _aware_now(now)
    now_iso = _iso(now_dt)
    try:
        snapshot_source, snapshot_state = await _read_source_snapshot(db)
        if snapshot_source["mode"] != "remote" or not snapshot_source.get("url"):
            return {"status": "skipped", "reason": "source_not_remote"}
        if respect_auto_refresh and not snapshot_source.get("autoRefresh", True):
            return {"status": "skipped", "reason": "auto_refresh_disabled"}
        if respect_auto_refresh and _worker_refresh_not_due(
            snapshot_state, snapshot_source, now_dt
        ):
            return {
                "status": "skipped",
                "reason": "not_due",
                "lastCheckedAt": snapshot_state.get("lastCheckedAt"),
            }
        if trigger == "admin" and _admin_refresh_throttled(snapshot_state, now_dt):
            return {
                "status": "throttled",
                "code": "catalog_refresh_rate_limited",
                "message": "catalog refresh is rate limited; try again shortly",
                "lastCheckedAt": snapshot_state.get("lastCheckedAt"),
            }
        fetched_url = str(snapshot_source["url"])
        active_rate = rate if rate is not None else CATALOG_RATE_LIMITER
        outcome, data = await _fetch_catalog_document(
            fetched_url,
            state=snapshot_state,
            anchor=anchor,
            now=now_dt,
            client=client,
            resolver=resolver,
            sleep=sleep,
            rate=active_rate,
            robots=robots,
            rng=rng,
        )
        row = await load_or_create_catalog_state(db, for_update=True)
        source = normalize_catalog_source(row.source)
        previous_state = dict(row.state) if isinstance(row.state, Mapping) else {}
        if source["mode"] != "remote" or not source.get("url") or str(source["url"]) != fetched_url:
            if commit:
                await db.commit()
            return {"status": "skipped", "reason": "source_changed"}
        if respect_auto_refresh and not source.get("autoRefresh", True):
            if commit:
                await db.commit()
            return {"status": "skipped", "reason": "auto_refresh_disabled"}
        if outcome == "error":
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code=str(data["code"]),
                message=str(data["message"]),
                trigger=trigger,
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "remote"},
            )
            if commit:
                await db.commit()
            return result
        if outcome == "not_modified":
            new_state = _normalized_state(previous_state)
            new_state["schemaVersion"] = CATALOG_STATE_SCHEMA_VERSION
            new_state["lastCheckedAt"] = now_iso
            try:
                _check_state_caps(new_state)
            except CatalogServiceError as exc:
                result = await _persist_failure(
                    db,
                    row,
                    previous_state,
                    code=exc.code,
                    message=exc.message,
                    trigger=trigger,
                    actor_id=actor_id,
                    tenant_id=tenant_id,
                    now_iso=now_iso,
                    extra={"source": "remote"},
                )
                if commit:
                    await db.commit()
                return result
            cast(Any, row).state = new_state
            flag_modified(row, "state")
            await _audit_catalog(
                db,
                "integration_catalog.refreshed",
                actor_id=actor_id,
                tenant_id=tenant_id,
                outcome="ok",
                new_value={
                    "trigger": trigger,
                    "source": "remote",
                    "notModified": True,
                    "catalogVersion": new_state.get("catalogVersion"),
                    "catalogDigest": new_state.get("catalogDigest"),
                    "verifiedKeyId": new_state.get("verifiedKeyId"),
                    "lastCheckedAt": now_iso,
                },
            )
            if commit:
                await db.commit()
            return {
                "status": "unchanged",
                "notModified": True,
                "source": "remote",
                "catalogVersion": new_state.get("catalogVersion"),
                "catalogDigest": new_state.get("catalogDigest"),
                "verifiedKeyId": new_state.get("verifiedKeyId"),
                "lastCheckedAt": now_iso,
            }
        catalog = cast(Catalog, data["catalog"])
        envelope = cast(Mapping[str, Any], data["envelope"])
        current = _last_good_catalog(previous_state, anchor=anchor, now=now_dt)
        if current is not None:
            new_key = _catalog_order_key(catalog)
            previous_key = _catalog_order_key(current)
            if new_key < previous_key:
                result = await _persist_failure(
                    db,
                    row,
                    previous_state,
                    code="catalog_stale",
                    message="catalog document is older than the last-good catalog",
                    trigger=trigger,
                    actor_id=actor_id,
                    tenant_id=tenant_id,
                    now_iso=now_iso,
                    extra={"source": "remote"},
                )
                if commit:
                    await db.commit()
                return result
            if new_key == previous_key:
                if catalog.catalog_digest == current.catalog_digest:
                    idempotent = _normalized_state(previous_state)
                    idempotent["schemaVersion"] = CATALOG_STATE_SCHEMA_VERSION
                    idempotent["lastCheckedAt"] = now_iso
                    try:
                        _check_state_caps(idempotent)
                    except CatalogServiceError as exc:
                        result = await _persist_failure(
                            db,
                            row,
                            previous_state,
                            code=exc.code,
                            message=exc.message,
                            trigger=trigger,
                            actor_id=actor_id,
                            tenant_id=tenant_id,
                            now_iso=now_iso,
                            extra={"source": "remote"},
                        )
                        if commit:
                            await db.commit()
                        return result
                    cast(Any, row).state = idempotent
                    flag_modified(row, "state")
                    await _audit_catalog(
                        db,
                        "integration_catalog.refreshed",
                        actor_id=actor_id,
                        tenant_id=tenant_id,
                        outcome="ok",
                        new_value={
                            "trigger": trigger,
                            "source": "remote",
                            "unchanged": True,
                            "catalogVersion": catalog.catalog_version,
                            "catalogDigest": catalog.catalog_digest,
                            "verifiedKeyId": catalog.verified_key_id,
                            "lastCheckedAt": now_iso,
                        },
                    )
                    if commit:
                        await db.commit()
                    return {
                        "status": "unchanged",
                        "unchanged": True,
                        "source": "remote",
                        "catalogVersion": catalog.catalog_version,
                        "catalogDigest": catalog.catalog_digest,
                        "verifiedKeyId": catalog.verified_key_id,
                        "lastCheckedAt": now_iso,
                    }
                result = await _persist_failure(
                    db,
                    row,
                    previous_state,
                    code="catalog_conflict",
                    message="catalog key matches the last-good catalog with a different digest",
                    trigger=trigger,
                    actor_id=actor_id,
                    tenant_id=tenant_id,
                    now_iso=now_iso,
                    extra={"source": "remote"},
                )
                if commit:
                    await db.commit()
                return result
        try:
            existing_known = _parse_known_revocations(previous_state.get("knownRevocations"))
        except CatalogServiceError as exc:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code=exc.code,
                message=exc.message,
                trigger=trigger,
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "remote"},
            )
            if commit:
                await db.commit()
            return result
        merged_known, overflow = _merge_known_revocations(existing_known, catalog.revocations)
        if overflow:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code="catalog_state_oversize",
                message="catalog known revocations exceed the cap",
                trigger=trigger,
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "remote"},
            )
            if commit:
                await db.commit()
            return result
        etag, last_modified = _merged_validators(
            previous_state,
            cast(str | None, data.get("etag")),
            cast(str | None, data.get("lastModified")),
        )
        new_state = _accepted_state(
            existing_state=previous_state,
            catalog=catalog,
            envelope=envelope,
            source_name="remote",
            source_url=str(source["url"]),
            etag=etag,
            last_modified=last_modified,
            now_iso=now_iso,
            known_revocations=merged_known,
        )
        try:
            _check_state_caps(new_state)
        except CatalogServiceError as exc:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code=exc.code,
                message=exc.message,
                trigger=trigger,
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "remote"},
            )
            if commit:
                await db.commit()
            return result
        bindings = _load_bundled_bindings()
        try:
            bundled = _load_bundled_verified(anchor=anchor, now=now_dt)
            effective_revs = _union_revocations(
                bundled.revocations,
                catalog.revocations,
                tuple(_parse_known_revocations(merged_known)),
            )
            provider_map = revoked_provider_reasons(effective_revs, bindings)
        except CatalogServiceError as exc:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code="catalog_unavailable",
                message="the official bundled integration catalog is unavailable",
                trigger=trigger,
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "remote", "cause": exc.code},
            )
            if commit:
                await db.commit()
            return result
        revoked_domains = sorted(provider_map)
        disabled_domains = await _disable_revoked_for_map(db, provider_map)
        cast(Any, row).state = new_state
        flag_modified(row, "state")
        await _audit_catalog(
            db,
            "integration_catalog.refreshed",
            actor_id=actor_id,
            tenant_id=tenant_id,
            outcome="ok",
            new_value={
                "trigger": trigger,
                "source": "remote",
                "catalogVersion": catalog.catalog_version,
                "catalogDigest": catalog.catalog_digest,
                "verifiedKeyId": catalog.verified_key_id,
                "generatedAt": catalog.generated_at,
                "lastCheckedAt": now_iso,
                "knownRevocations": len(merged_known),
                "revokedDisabled": len(disabled_domains),
            },
        )
        if commit:
            await db.commit()
            unload_revoked_domains(revoked_domains)
        return {
            "status": "refreshed",
            "source": "remote",
            "catalogVersion": catalog.catalog_version,
            "catalogDigest": catalog.catalog_digest,
            "verifiedKeyId": catalog.verified_key_id,
            "generatedAt": catalog.generated_at,
            "lastCheckedAt": now_iso,
            "revocations": len(merged_known),
            "revokedDomains": revoked_domains,
        }
    except CatalogServiceError:
        if commit:
            await db.rollback()
        raise
    except Exception:
        if commit:
            await db.rollback()
        raise


async def update_catalog_source(
    db: AsyncSession,
    *,
    mode: Any,
    url: Any,
    auto_refresh: Any,
    refresh_interval_minutes: Any,
    actor_id: Any = None,
    tenant_id: Any = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Validate and persist the instance-level catalog source configuration."""
    validated_mode, canonical_url, validated_auto, validated_interval = _validate_source_fields(
        mode, url, auto_refresh, refresh_interval_minutes
    )
    try:
        row = await load_or_create_catalog_state(db, for_update=True)
        previous_source = normalize_catalog_source(row.source)
        previous_state = dict(row.state) if isinstance(row.state, Mapping) else {}
        new_source = {
            "schemaVersion": CATALOG_SOURCE_SCHEMA_VERSION,
            "mode": validated_mode,
            "url": canonical_url,
            "autoRefresh": validated_auto,
            "refreshIntervalMinutes": validated_interval,
        }
        url_changed = previous_source.get("url") != canonical_url
        mode_changed = previous_source.get("mode") != validated_mode
        cast(Any, row).source = new_source
        flag_modified(row, "source")
        if url_changed or mode_changed:
            new_state = _normalized_state(previous_state)
            new_state["etag"] = None
            new_state["lastModified"] = None
            new_state["lastError"] = None
            new_state["lastCheckedAt"] = None
            new_state["sourceUrl"] = canonical_url
            cast(Any, row).state = new_state
            flag_modified(row, "state")
        await _audit_catalog(
            db,
            "integration_catalog.source_updated",
            actor_id=actor_id,
            tenant_id=tenant_id,
            new_value={
                "mode": validated_mode,
                "url": canonical_url,
                "autoRefresh": validated_auto,
                "refreshIntervalMinutes": validated_interval,
                "urlChanged": url_changed,
                "modeChanged": mode_changed,
            },
        )
        if commit:
            await db.commit()
        return {"status": "updated", "source": new_source}
    except CatalogServiceError:
        if commit:
            await db.rollback()
        raise
    except Exception:
        if commit:
            await db.rollback()
        raise


async def reset_catalog(
    db: AsyncSession,
    *,
    actor_id: Any = None,
    tenant_id: Any = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Reset to bundled defaults; clear cache but preserve baseline/revocations."""
    try:
        row = await load_or_create_catalog_state(db, for_update=True)
        previous_state = dict(row.state) if isinstance(row.state, Mapping) else {}
        new_source = default_catalog_source()
        cast(Any, row).source = new_source
        flag_modified(row, "source")
        new_state: dict[str, Any] = {
            "schemaVersion": CATALOG_STATE_SCHEMA_VERSION,
            "source": "bundled",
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
            "knownRevocations": list(previous_state.get("knownRevocations") or []),
        }
        baseline = previous_state.get("baseline")
        if isinstance(baseline, Mapping) and baseline:
            new_state["baseline"] = dict(baseline)
        try:
            _check_state_caps(new_state)
        except CatalogServiceError as exc:
            await _audit_catalog(
                db,
                "integration_catalog.state_cap_refused",
                actor_id=actor_id,
                tenant_id=tenant_id,
                outcome="error",
                new_value={"trigger": "reset", "code": exc.code},
            )
            if commit:
                await db.commit()
            return {"status": "failed", "code": exc.code, "message": exc.message}
        cast(Any, row).state = new_state
        flag_modified(row, "state")
        await _audit_catalog(
            db,
            "integration_catalog.reset",
            actor_id=actor_id,
            tenant_id=tenant_id,
            new_value={
                "source": "bundled",
                "knownRevocations": len(new_state["knownRevocations"]),
            },
        )
        if commit:
            await db.commit()
        return {"status": "reset", "source": new_source}
    except CatalogServiceError:
        if commit:
            await db.rollback()
        raise
    except Exception:
        if commit:
            await db.rollback()
        raise


async def import_catalog_document(
    db: AsyncSession,
    raw: bytes,
    *,
    force: bool = False,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
    actor_id: Any = None,
    tenant_id: Any = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Offline import of a bounded signed envelope (verify-before-parse)."""
    now_dt = _aware_now(now)
    now_iso = _iso(now_dt)
    try:
        row = await load_or_create_catalog_state(db, for_update=True)
        previous_state = dict(row.state) if isinstance(row.state, Mapping) else {}
        previous_source = normalize_catalog_source(row.source)
        if len(raw) > MAX_CATALOG_BYTES:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code="catalog_document_oversize",
                message="catalog document exceeds the size cap",
                trigger="import",
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "offline"},
            )
            if commit:
                await db.commit()
            return result
        try:
            catalog = verify_catalog_document(raw, anchor=anchor, now=now_dt)
            envelope = _parse_envelope_dict(raw)
        except CatalogServiceError as exc:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code=exc.code,
                message=exc.message,
                trigger="import",
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "offline"},
            )
            if commit:
                await db.commit()
            return result
        current = _last_good_catalog(previous_state, anchor=anchor, now=now_dt)
        ordering_error: str | None = None
        identical = False
        if current is not None:
            new_key = _catalog_order_key(catalog)
            previous_key = _catalog_order_key(current)
            if new_key < previous_key:
                ordering_error = "catalog_stale"
            elif new_key == previous_key:
                if catalog.catalog_digest == current.catalog_digest:
                    identical = True
                else:
                    ordering_error = "catalog_conflict"
        if identical and not force:
            idempotent = _normalized_state(previous_state)
            idempotent["schemaVersion"] = CATALOG_STATE_SCHEMA_VERSION
            idempotent["source"] = "offline"
            idempotent["sourceUrl"] = None
            idempotent["lastError"] = None
            idempotent["lastCheckedAt"] = now_iso
            offline_source = _offline_source_from(previous_source)
            try:
                _check_state_caps(idempotent)
            except CatalogServiceError as exc:
                result = await _persist_failure(
                    db,
                    row,
                    previous_state,
                    code=exc.code,
                    message=exc.message,
                    trigger="import",
                    actor_id=actor_id,
                    tenant_id=tenant_id,
                    now_iso=now_iso,
                    extra={"source": "offline"},
                )
                if commit:
                    await db.commit()
                return result
            cast(Any, row).state = idempotent
            flag_modified(row, "state")
            cast(Any, row).source = offline_source
            flag_modified(row, "source")
            await _audit_catalog(
                db,
                "integration_catalog.imported",
                actor_id=actor_id,
                tenant_id=tenant_id,
                outcome="ok",
                new_value={
                    "source": "offline",
                    "unchanged": True,
                    "catalogVersion": catalog.catalog_version,
                    "catalogDigest": catalog.catalog_digest,
                    "verifiedKeyId": catalog.verified_key_id,
                },
            )
            if commit:
                await db.commit()
            return {
                "status": "unchanged",
                "source": "offline",
                "catalogVersion": catalog.catalog_version,
                "catalogDigest": catalog.catalog_digest,
                "verifiedKeyId": catalog.verified_key_id,
                "lastCheckedAt": now_iso,
            }
        if ordering_error is not None and not force:
            message = (
                "catalog document is older than the last-good catalog"
                if ordering_error == "catalog_stale"
                else "catalog key matches the last-good catalog with a different digest"
            )
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code=ordering_error,
                message=message,
                trigger="import",
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "offline"},
            )
            if commit:
                await db.commit()
            return result
        try:
            existing_known = _parse_known_revocations(previous_state.get("knownRevocations"))
        except CatalogServiceError as exc:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code=exc.code,
                message=exc.message,
                trigger="import",
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "offline"},
            )
            if commit:
                await db.commit()
            return result
        merged_known, overflow = _merge_known_revocations(existing_known, catalog.revocations)
        if overflow:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code="catalog_state_oversize",
                message="catalog known revocations exceed the cap",
                trigger="import",
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "offline"},
            )
            if commit:
                await db.commit()
            return result
        new_state = _accepted_state(
            existing_state=previous_state,
            catalog=catalog,
            envelope=envelope,
            source_name="offline",
            source_url=None,
            etag=None,
            last_modified=None,
            now_iso=now_iso,
            known_revocations=merged_known,
        )
        try:
            _check_state_caps(new_state)
        except CatalogServiceError as exc:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code=exc.code,
                message=exc.message,
                trigger="import",
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "offline"},
            )
            if commit:
                await db.commit()
            return result
        bindings = _load_bundled_bindings()
        try:
            bundled = _load_bundled_verified(anchor=anchor, now=now_dt)
            effective_revs = _union_revocations(
                bundled.revocations,
                catalog.revocations,
                tuple(_parse_known_revocations(merged_known)),
            )
            provider_map = revoked_provider_reasons(effective_revs, bindings)
        except CatalogServiceError as exc:
            result = await _persist_failure(
                db,
                row,
                previous_state,
                code="catalog_unavailable",
                message="the official bundled integration catalog is unavailable",
                trigger="import",
                actor_id=actor_id,
                tenant_id=tenant_id,
                now_iso=now_iso,
                extra={"source": "offline", "cause": exc.code},
            )
            if commit:
                await db.commit()
            return result
        revoked_domains = sorted(provider_map)
        disabled_domains = await _disable_revoked_for_map(db, provider_map)
        cast(Any, row).state = new_state
        flag_modified(row, "state")
        cast(Any, row).source = _offline_source_from(previous_source)
        flag_modified(row, "source")
        audit_payload = {
            "source": "offline",
            "catalogVersion": catalog.catalog_version,
            "catalogDigest": catalog.catalog_digest,
            "verifiedKeyId": catalog.verified_key_id,
            "generatedAt": catalog.generated_at,
            "forced": bool(force),
            "orderingRefusal": ordering_error,
            "knownRevocations": len(merged_known),
            "revokedDisabled": len(disabled_domains),
        }
        await _audit_catalog(
            db,
            "integration_catalog.imported",
            actor_id=actor_id,
            tenant_id=tenant_id,
            outcome="ok",
            new_value=audit_payload,
        )
        if force:
            await _audit_catalog(
                db,
                "integration_catalog.import_forced",
                actor_id=actor_id,
                tenant_id=tenant_id,
                outcome="ok",
                new_value={
                    "catalogVersion": catalog.catalog_version,
                    "catalogDigest": catalog.catalog_digest,
                    "verifiedKeyId": catalog.verified_key_id,
                    "orderingRefusal": ordering_error,
                },
            )
        if commit:
            await db.commit()
            unload_revoked_domains(revoked_domains)
        return {
            "status": "imported",
            "source": "offline",
            "catalogVersion": catalog.catalog_version,
            "catalogDigest": catalog.catalog_digest,
            "verifiedKeyId": catalog.verified_key_id,
            "generatedAt": catalog.generated_at,
            "lastCheckedAt": now_iso,
            "revocations": len(merged_known),
            "revokedDomains": revoked_domains,
            "forced": bool(force),
        }
    except CatalogServiceError:
        if commit:
            await db.rollback()
        raise
    except Exception:
        if commit:
            await db.rollback()
        raise


async def get_catalog_source_status(db: AsyncSession) -> dict[str, Any]:
    """Admin-safe source + derived status (no envelope, no secrets)."""
    row = await _read_state_row(db)
    source = normalize_catalog_source(row.source if row is not None else None)
    state = dict(row.state) if row is not None and isinstance(row.state, Mapping) else {}
    available = True
    unavailable_code: str | None = None
    effective_source: str | None = None
    catalog_version: str | None = None
    catalog_digest: str | None = None
    verified_key_id: str | None = None
    generated_at: str | None = None
    try:
        resolved = await load_effective_catalog(db, state_row=row)
        effective_source = resolved.source
        catalog_version = resolved.catalog.catalog_version
        catalog_digest = resolved.catalog.catalog_digest
        verified_key_id = resolved.catalog.verified_key_id
        generated_at = resolved.catalog.generated_at
    except CatalogServiceError as exc:
        available = False
        unavailable_code = exc.code
    last_error = state.get("lastError")
    safe_last_error: dict[str, Any] | None = None
    if isinstance(last_error, Mapping):
        safe_last_error = {
            "code": str(last_error.get("code") or "catalog_error")[:64],
            "message": str(last_error.get("message") or "")[:MAX_ERROR_MESSAGE_CHARS],
        }
    return {
        "source": source,
        "status": {
            "schemaVersion": CATALOG_STATE_SCHEMA_VERSION,
            "available": available,
            "unavailableCode": unavailable_code,
            "source": effective_source if available else state.get("source"),
            "sourceUrl": state.get("sourceUrl"),
            "verifiedKeyId": verified_key_id if available else state.get("verifiedKeyId"),
            "catalogVersion": catalog_version if available else state.get("catalogVersion"),
            "catalogDigest": catalog_digest if available else state.get("catalogDigest"),
            "generatedAt": generated_at if available else state.get("generatedAt"),
            "fetchedAt": state.get("fetchedAt"),
            "lastCheckedAt": state.get("lastCheckedAt"),
            "lastSuccessAt": state.get("lastSuccessAt"),
            "lastError": safe_last_error,
        },
    }


async def disable_revoked_instances(
    db: AsyncSession, revocations: Sequence[Revocation]
) -> list[str]:
    """Disable ACTIVE instances whose provider is revoked (required audits)."""
    bindings = _load_bundled_bindings()
    provider_map = revoked_provider_reasons(revocations, bindings)
    return await _disable_revoked_for_map(db, provider_map)


async def assert_integration_installable(
    db: AsyncSession, domain: str, *, now: datetime | None = None
) -> ResolvedCatalog:
    """Refuse install/enable when the catalog is unavailable or the provider revoked."""
    resolved = await load_effective_catalog(db, now=now)
    bindings = _load_bundled_bindings()
    extension_id = domain.replace("_", "-")
    for binding_id in bindings:
        if binding_id.replace("-", "_") == domain:
            extension_id = binding_id
            break
    binding = bindings.get(extension_id)
    revocation = revocation_matches_provider(resolved.revocations, extension_id, binding)
    if revocation is not None:
        raise CatalogServiceError(
            "integration_revoked",
            "This integration has been revoked.",
            reason_key=revocation.reason_key,
        )
    return resolved


def _find_extension_id(
    resolved: ResolvedCatalog, bindings: Mapping[str, BundledManifest], domain: str
) -> str | None:
    normalized = str(domain).replace("-", "_")
    for extension_id in bindings:
        if extension_id.replace("-", "_") == normalized:
            return extension_id
    for extension_id in resolved.catalog.integrations:
        if extension_id.replace("-", "_") == normalized:
            return extension_id
    return None


def _bundled_entry_context(
    resolved: ResolvedCatalog,
    bindings: Mapping[str, BundledManifest],
    domain: str,
) -> BundledEntryContext:
    extension_id = _find_extension_id(resolved, bindings, domain)
    if extension_id is None:
        raise CatalogServiceError("integration_not_found", "Integration not found.")
    binding = bindings.get(extension_id)
    effective_entry = resolved.catalog.integrations.get(extension_id)
    bundled_entry = resolved.bundled.integrations.get(extension_id)
    if binding is None:
        entry = effective_entry or bundled_entry
        if entry is not None and entry.availability == "planned":
            raise CatalogServiceError(
                "integration_planned",
                "This integration is planned and not available yet.",
            )
        raise CatalogServiceError(
            "integration_not_bundled",
            "This integration is not a bundled official integration.",
        )
    entry = effective_entry or bundled_entry
    if entry is None or entry.availability != "bundled":
        raise CatalogServiceError(
            "catalog_entry_mismatch",
            "The catalog entry does not match the bundled integration.",
        )
    if entry.manifest_digest != binding.manifest_digest:
        raise CatalogServiceError(
            "catalog_entry_mismatch",
            "The catalog entry digest does not match the bundled integration.",
        )
    revocation = revocation_matches_provider(resolved.revocations, extension_id, binding)
    if revocation is None and entry.revoked:
        revocation = revocation_matches_entry(resolved.revocations, entry)
        if revocation is None:
            raise CatalogServiceError(
                "integration_revoked",
                "This integration has been revoked.",
                reason_key="revoked",
            )
    if revocation is not None:
        raise CatalogServiceError(
            "integration_revoked",
            "This integration has been revoked.",
            reason_key=revocation.reason_key,
        )
    if (
        entry.incompatible
        or binding.api_version != ENVELOPE_API_VERSION
        or binding.kind_version > CONNECTOR_KIND_VERSION
        or binding.kind not in ("connector", "bridge")
    ):
        raise CatalogServiceError(
            "incompatible",
            "This integration is not compatible with this server.",
            reason_key="incompatible",
        )
    return BundledEntryContext(
        resolved=resolved,
        binding=binding,
        entry=entry,
        extension_id=extension_id,
        domain=extension_id.replace("-", "_"),
    )


async def resolve_bundled_entry_context(
    db: AsyncSession,
    domain: str,
    *,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
) -> BundledEntryContext:
    """Resolve one official bundled entry with typed refusals + bundled truth."""
    try:
        resolved = await load_effective_catalog(db, anchor=anchor, now=now)
    except CatalogServiceError:
        raise
    bindings = _load_bundled_bindings()
    return _bundled_entry_context(resolved, bindings, domain)


async def load_catalog_entry_version(
    db: AsyncSession, binding: BundledManifest
) -> CatalogEntryVersion | None:
    """Load the immutable official version row for a bundled manifest digest."""
    result = await db.execute(
        select(CatalogEntryVersion).where(
            CatalogEntryVersion.extension_id == binding.extension_id,
            CatalogEntryVersion.manifest_digest == binding.manifest_digest,
        )
    )
    row = result.scalar_one_or_none()
    return row if isinstance(row, CatalogEntryVersion) else None


async def ensure_catalog_entry_version(
    db: AsyncSession, binding: BundledManifest
) -> CatalogEntryVersion:
    """Idempotently create/load the official version row for this manifest digest."""
    try:
        secret_digest = secret_declaration_digest(binding.envelope)
    except CatalogVerificationError as exc:
        raise CatalogServiceError(
            "catalog_entry_mismatch", "The bundled manifest declaration is invalid."
        ) from exc
    values = {
        "id": catalog_entry_version_id(binding.extension_id, binding.manifest_digest),
        "extension_id": binding.extension_id,
        "version": binding.version,
        "manifest_digest": binding.manifest_digest,
        "envelope": dict(binding.envelope),
        "contract_version": binding.api_version,
        "secret_declaration_digest": secret_digest,
    }
    await db.execute(pg_insert(CatalogEntryVersion).values(**values).on_conflict_do_nothing())
    row = await load_catalog_entry_version(db, binding)
    if row is None:
        raise CatalogServiceError(
            "catalog_parse_error", "the official catalog entry version could not be stored"
        )
    return row


def _decision_value(raw: Any) -> str:
    if isinstance(raw, ExtensionConsentDecision):
        return raw.value
    return str(raw)


async def _decision_rows(
    db: AsyncSession, *, user_id: Any, catalog_entry_version_id: Any
) -> dict[str, str]:
    rows = (
        (
            await db.execute(
                select(ExtensionConsent).where(
                    ExtensionConsent.user_id == user_id,
                    ExtensionConsent.catalog_entry_version_id == catalog_entry_version_id,
                )
            )
        )
        .scalars()
        .all()
    )
    return {str(row.capability): _decision_value(row.decision) for row in rows}


def _version_capabilities(row: CatalogEntryVersion) -> set[str]:
    envelope = row.envelope if isinstance(row.envelope, Mapping) else {}
    raw = envelope.get("capabilities") or []
    if not isinstance(raw, list):
        return set()
    return {str(capability) for capability in raw if isinstance(capability, str)}


async def _previous_decisions(
    db: AsyncSession,
    *,
    user_id: Any,
    binding: BundledManifest,
    exclude_id: Any = None,
) -> dict[str, str]:
    """Resolve each eligible declared capability from the most recent prior decision row.

    Eligibility is ``binding.capabilities ∩ running_caps`` where
    ``running_caps`` come from the immediately preceding ``catalog_entry_versions``
    row (newest prior by created_at): a capability removed in the previous digest
    and re-added later is newly added relative to the running version and must
    never inherit a pre-removal grant. For eligible capabilities the versions are
    walked newest → oldest; the first version carrying ANY consent decision row
    for the capability decides the outcome (granted keeps the grant, denied
    blocks it — an explicit denial on a newer version always wins over an older
    grant). Versions with no decision row for a capability fall through to older
    ones; versions with no rows at all are skipped.
    """
    stmt = select(CatalogEntryVersion).where(
        CatalogEntryVersion.extension_id == binding.extension_id
    )
    if exclude_id is not None:
        stmt = stmt.where(CatalogEntryVersion.id != exclude_id)
    stmt = stmt.order_by(CatalogEntryVersion.created_at.desc(), CatalogEntryVersion.id.desc())
    versions = [
        row
        for row in (await db.execute(stmt)).scalars().all()
        if isinstance(row, CatalogEntryVersion)
    ]
    if not versions:
        return {}
    running_caps = _version_capabilities(versions[0])
    remaining = set(binding.capabilities) & running_caps
    if not remaining:
        return {}
    resolved: dict[str, str] = {}
    for previous in versions:
        if not remaining:
            break
        decisions = await _decision_rows(db, user_id=user_id, catalog_entry_version_id=previous.id)
        if not decisions:
            continue
        for capability in sorted(remaining):
            if capability in decisions:
                resolved[capability] = decisions[capability]
                remaining.discard(capability)
    return resolved


async def _carry_over_if_needed(
    db: AsyncSession,
    *,
    user_id: Any,
    tenant_id: Any,
    binding: BundledManifest,
    current_row: CatalogEntryVersion,
    exclude_capabilities: set[str] | None = None,
) -> list[ExtensionConsent]:
    """Persist carried grants for unchanged capabilities on the current digest."""
    current_decisions = await _decision_rows(
        db, user_id=user_id, catalog_entry_version_id=current_row.id
    )
    undecided = set(binding.capabilities) - set(current_decisions)
    if exclude_capabilities:
        undecided -= set(exclude_capabilities)
    if not undecided:
        return []
    previous = await _previous_decisions(
        db, user_id=user_id, binding=binding, exclude_id=current_row.id
    )
    granted = sorted(
        capability for capability in undecided if previous.get(capability) == "granted"
    )
    if not granted:
        return []
    from app.services.integration import extension_consent_service as consent_service

    now = datetime.now(UTC)
    values = [
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "user_id": user_id,
            "version_id": None,
            "catalog_entry_version_id": current_row.id,
            "capability": capability,
            "decision": ExtensionConsentDecision.GRANTED,
            "scope_json": {},
            "decided_at": now,
            "decided_by": None,
        }
        for capability in granted
    ]
    inserted_ids = list(
        (
            await db.execute(
                pg_insert(ExtensionConsent)
                .values(values)
                .on_conflict_do_nothing(
                    index_elements=["user_id", "catalog_entry_version_id", "capability"]
                )
                .returning(ExtensionConsent.id)
            )
        )
        .scalars()
        .all()
    )
    if not inserted_ids:
        return []
    rows = list(
        (
            await db.execute(
                select(ExtensionConsent)
                .where(ExtensionConsent.id.in_(inserted_ids))
                .order_by(ExtensionConsent.capability)
            )
        )
        .scalars()
        .all()
    )
    await log_audit_action(
        tenant_id=tenant_id,
        user_id=user_id,
        action="integration.consent_recorded",
        resource_type="catalog_entry_version",
        resource_id=current_row.id,
        outcome="ok",
        new_value={
            "extensionId": binding.extension_id,
            "manifestDigest": binding.manifest_digest,
            "carriedOver": sorted(str(row.capability) for row in rows),
            "decidedBy": consent_service.DECIDED_BY_CARRY_OVER,
        },
        required=True,
        session=db,
    )
    return rows


def consent_payload(binding: BundledManifest, decisions: Mapping[str, str]) -> dict[str, Any]:
    """The bundled-manifest-derived consent response shape (host echo included)."""
    return {
        "extensionId": binding.extension_id,
        "domain": binding.extension_id.replace("-", "_"),
        "version": binding.version,
        "manifestDigest": binding.manifest_digest,
        "capabilities": list(binding.capabilities),
        "dataClasses": list(binding.data_classes),
        "decisions": dict(sorted(decisions.items())),
        "echo": lifecycle.consent_echo(dict(binding.envelope), binding.manifest_digest),
    }


async def get_catalog_consent_payload(
    db: AsyncSession, *, user_id: Any, binding: BundledManifest
) -> dict[str, Any]:
    """Read the effective decisions for the bundled manifest digest.

    Current explicit rows win; capabilities without a current row inherit the
    most recent prior decision only when the immediately preceding digest also
    declared them (granted retained, denied not resurrected; removed-then-
    re-added capabilities need fresh consent). This merge keeps GET truthful
    after a partial POST and for pre-existing digests.
    """
    row = await load_catalog_entry_version(db, binding)
    current = (
        await _decision_rows(db, user_id=user_id, catalog_entry_version_id=row.id)
        if row is not None
        else {}
    )
    previous = await _previous_decisions(
        db, user_id=user_id, binding=binding, exclude_id=row.id if row is not None else None
    )
    declared = set(binding.capabilities)
    decisions = {
        capability: decision for capability, decision in previous.items() if capability in declared
    }
    decisions.update(
        {capability: decision for capability, decision in current.items() if capability in declared}
    )
    return consent_payload(binding, decisions)


async def require_catalog_consent(
    db: AsyncSession,
    *,
    user_id: Any,
    tenant_id: Any,
    binding: BundledManifest,
) -> CatalogEntryVersion:
    """Ensure every declared capability is granted for the current digest."""
    current = await ensure_catalog_entry_version(db, binding)
    await _carry_over_if_needed(
        db,
        user_id=user_id,
        tenant_id=tenant_id,
        binding=binding,
        current_row=current,
    )
    decisions = await _decision_rows(db, user_id=user_id, catalog_entry_version_id=current.id)
    granted = {cap for cap, value in decisions.items() if value == "granted"}
    missing = sorted(set(binding.capabilities) - granted)
    if missing:
        raise CatalogServiceError(
            "consent_required",
            "Consent is required for all declared capabilities before enabling this integration.",
            reason_key="consent_required",
            details={"missingCapabilities": missing},
        )
    return current


async def record_catalog_consent(
    db: AsyncSession,
    *,
    user_id: Any,
    tenant_id: Any,
    binding: BundledManifest,
    decisions: Mapping[str, Any],
    echo: Any,
    decided_by: Any,
) -> CatalogEntryVersion:
    """Verify the host echo and record official consent rows in this transaction."""
    if not isinstance(decisions, Mapping) or any(
        not isinstance(key, str) or not isinstance(value, str) for key, value in decisions.items()
    ):
        raise ExtensionError("invalid", "decisions must map capability names to granted|denied")
    if echo is None:
        raise ExtensionError(
            "invalid",
            "the consent echo must carry exactly {digest, capabilities, version}",
        )
    lifecycle.verify_consent_echo(echo, dict(binding.envelope), binding.manifest_digest)
    current = await ensure_catalog_entry_version(db, binding)
    await _carry_over_if_needed(
        db,
        user_id=user_id,
        tenant_id=tenant_id,
        binding=binding,
        current_row=current,
        exclude_capabilities=set(decisions),
    )
    from app.services.integration import extension_consent_service as consent_service

    await consent_service.record_decisions(
        db,
        user_id=user_id,
        tenant_id=tenant_id,
        catalog_entry_version=current,
        decisions=dict(decisions),
        decided_by=decided_by,
        echo=echo,
    )
    return current


async def verify_startup_catalog(
    db: AsyncSession,
    *,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Startup verification (fail-closed status, never aborts the platform)."""
    now_dt = _aware_now(now)
    try:
        resolved = await load_effective_catalog(db, anchor=anchor, now=now_dt)
    except CatalogServiceError as exc:
        logger.critical("Official integration catalog unavailable at startup (%s)", exc.code)
        try:
            await log_audit_action(
                tenant_id=None,
                user_id=None,
                action="integration_catalog.refresh_failed",
                resource_type="integration_catalog",
                resource_id=None,
                outcome="error",
                new_value={"trigger": "startup", "code": exc.code},
                required=False,
            )
        except Exception as audit_exc:  # pragma: no cover - best effort
            logger.warning("Startup catalog failure audit failed: %s", audit_exc)
        return {
            "available": False,
            "code": "catalog_unavailable",
            "cause": exc.code,
        }
    disabled_domains: list[str] = []
    try:
        provider_map = revoked_provider_reasons(resolved.revocations)
    except CatalogServiceError as exc:
        logger.warning("Startup catalog revocation evaluation failed: %s", exc.code)
        provider_map = {}
    if provider_map:
        try:
            await load_or_create_catalog_state(db, for_update=True)
            disabled_domains = await _disable_revoked_for_map(db, provider_map)
            if disabled_domains and commit:
                await db.commit()
            elif commit:
                await db.rollback()
        except Exception as exc:
            logger.warning("Startup catalog revocation apply failed: %s", exc)
            if commit:
                await db.rollback()
            disabled_domains = []
    return {
        "available": True,
        "source": resolved.source,
        "catalogVersion": resolved.catalog.catalog_version,
        "catalogDigest": resolved.catalog.catalog_digest,
        "verifiedKeyId": resolved.catalog.verified_key_id,
        "revocations": len(resolved.revocations),
        "revokedDomains": disabled_domains,
    }


def _file_stamp(path: Path) -> str:
    try:
        stat = path.stat()
    except OSError:
        return "missing"
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _revocation_cache_key(
    row: IntegrationCatalogState | None,
    *,
    anchor: TrustAnchor | str | Path | None,
) -> str | None:
    if not isinstance(row, IntegrationCatalogState):
        state: Mapping[str, Any] = {}
        source: Mapping[str, Any] = default_catalog_source()
    else:
        state = row.state if isinstance(row.state, Mapping) else {}
        source = normalize_catalog_source(row.source)
    try:
        known_hash = hashlib.sha256(
            canonical_bytes(list(state.get("knownRevocations") or []))
        ).hexdigest()
    except (CanonicalJSONError, TypeError):
        return None
    if anchor is None:
        anchor_token = "shipped"
    elif isinstance(anchor, (str, Path)):
        anchor_token = f"path:{anchor}:{_file_stamp(Path(anchor))}"
    else:
        anchor_token = f"obj:{id(anchor)}"
    return "|".join(
        (
            _file_stamp(catalog_path()),
            _file_stamp(trust_anchor_path()),
            _file_stamp(baseline_snapshot_path()),
            anchor_token,
            str(source.get("mode")),
            str(state.get("source")),
            str(state.get("catalogDigest")),
            "1" if state.get("envelope") is not None else "0",
            known_hash,
        )
    )


async def revoked_domain_reasons(
    db: AsyncSession,
    *,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    """Provider domain → reasonKey with a small state-fingerprinted cache."""
    row = await _read_state_row(db)
    cache_key = _revocation_cache_key(row, anchor=anchor)
    if cache_key is not None and cache_key in _REVOCATION_CACHE:
        return dict(_REVOCATION_CACHE[cache_key])
    try:
        resolved = await load_effective_catalog(db, anchor=anchor, now=now, state_row=row)
        provider_map = revoked_provider_reasons(resolved.revocations)
    except CatalogServiceError:
        return {}
    result = {domain: revocation.reason_key for domain, revocation in provider_map.items()}
    if cache_key is not None:
        if len(_REVOCATION_CACHE) >= _REVOCATION_CACHE_LIMIT:
            _REVOCATION_CACHE.clear()
        _REVOCATION_CACHE[cache_key] = dict(result)
    return result


async def revoked_reason_for_provider(
    db: AsyncSession,
    domain: str,
    *,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
) -> str | None:
    """Post-load execution guard: reasonKey when the provider is revoked."""
    reasons = await revoked_domain_reasons(db, anchor=anchor, now=now)
    normalized = str(domain).replace("-", "_")
    return reasons.get(normalized)


async def acquire_catalog_refresh_lock() -> tuple[bool, str | None]:
    """Acquire the Redis single-flight refresh lock (degrades open on Redis outage)."""
    token = secrets.token_urlsafe(24)
    try:
        from app.core.redis import redis_client

        acquired = await redis_client.set(
            CATALOG_REFRESH_LOCK_KEY,
            token,
            nx=True,
            ex=CATALOG_REFRESH_LOCK_TTL_SECONDS,
        )
        if acquired is None or acquired is False:
            return False, None
        return True, token
    except Exception as exc:
        logger.warning(
            "Redis unavailable for catalog refresh lock — proceeding without single-flight: %s",
            exc,
        )
        return True, None


async def release_catalog_refresh_lock(token: str | None) -> None:
    """Compare-and-delete the refresh lock only when it still holds our token."""
    if token is None:
        return
    try:
        from app.core.redis import redis_client

        await redis_client.eval(_RELEASE_LOCK_SCRIPT, 1, CATALOG_REFRESH_LOCK_KEY, token)
    except Exception as exc:
        logger.warning("Catalog refresh lock release failed (TTL fallback): %s", exc)


def serialize_device_catalog(device_catalog: DeviceCatalog) -> dict[str, Any]:
    """Serialize a verified DeviceCatalog to the API/device artifact shape."""
    devices: list[dict[str, Any]] = []
    for device_id in device_catalog.order:
        device = device_catalog.devices[device_id]
        routes: list[dict[str, Any]] = []
        for route in device.routes:
            row: dict[str, Any] = {
                "platform": route.platform,
                "kind": route.kind,
                "status": route.status,
            }
            if route.integration_id is not None:
                row["integrationId"] = route.integration_id
            routes.append(row)
        device_row: dict[str, Any] = {
            "id": device.id,
            "vendor": device.vendor,
            "model": device.model,
            "category": device.category,
            "aliases": list(device.aliases),
            "availability": device.availability,
            "routes": routes,
        }
        if device.companion_apps:
            device_row["companionApps"] = {
                platform: {
                    "packageId": app.package_id,
                    "storeUrl": app.store_url,
                }
                for platform, app in device.companion_apps.items()
            }
        if device.icon is not None:
            device_row["icon"] = device.icon
        if device.notes is not None:
            device_row["notes"] = device.notes
        devices.append(device_row)
    return {"schemaVersion": 1, "devices": devices}


def _display_payload(entry: IntegrationEntry) -> dict[str, Any]:
    display = entry.display
    return {
        "title": display.title,
        "summary": display.summary,
        "description": display.description,
        "changelog": display.changelog,
        "locales": {locale: dict(fields) for locale, fields in display.locales.items()},
    }


def _entry_payload(
    entry: IntegrationEntry,
    *,
    resolved: ResolvedCatalog,
    bindings: Mapping[str, BundledManifest],
    overlay_domains: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    binding = bindings.get(entry.id) if entry.availability == "bundled" else None
    if binding is None and entry.id in bindings:
        binding = bindings[entry.id]
    trusted_entry = entry
    if binding is not None:
        bundled_entry = resolved.bundled.integrations.get(entry.id)
        if bundled_entry is not None:
            trusted_entry = bundled_entry
    catalog_mismatch = bool(
        binding is not None and entry.manifest_digest != binding.manifest_digest
    )
    update_available = False
    if (
        binding is not None
        and not catalog_mismatch
        and entry.availability == "bundled"
        and entry.version is not None
    ):
        update_available = semver_gt(str(entry.version), binding.version)
    if binding is not None:
        version = binding.version
        manifest_digest: str | None = binding.manifest_digest
        api_version = binding.api_version
        kind_version = binding.kind_version
        kind = binding.kind
        capabilities = list(binding.capabilities)
        data_classes = list(binding.data_classes)
    else:
        version = entry.version if entry.availability == "bundled" else None
        manifest_digest = entry.manifest_digest if entry.availability == "bundled" else None
        api_version = entry.api_version
        kind_version = entry.kind_version
        kind = entry.kind
        capabilities = [] if entry.availability == "planned" else list(entry.capabilities)
        data_classes = [] if entry.availability == "planned" else list(entry.data_classes)
    revoked_match = revocation_matches_entry(resolved.revocations, entry)
    revoked = bool(entry.revoked or revoked_match is not None)
    incompatible = bool(entry.incompatible)
    official = bool(entry.official_bundled and not revoked and not incompatible)
    domain = entry.id.replace("-", "_")
    statuses = overlay_domains.get(domain, ())
    installed = bool(statuses)
    enabled = any(status == IntegrationStatus.ACTIVE.value for status in statuses)
    reason_key: str | None = None
    if revoked_match is not None:
        reason_key = revoked_match.reason_key
    elif revoked:
        reason_key = "revoked"
    elif incompatible:
        reason_key = "incompatible"
    return {
        "id": entry.id,
        "version": version,
        "tier": "Official" if official else None,
        "officialBundled": official,
        "availability": entry.availability,
        "manifestDigest": manifest_digest,
        "capabilities": capabilities,
        "dataClasses": data_classes,
        "compat": {
            "apiVersion": api_version,
            "kindVersion": kind_version,
            "kind": kind,
        },
        "categories": list(trusted_entry.categories),
        "display": _display_payload(trusted_entry),
        "icon": trusted_entry.icon,
        "screenshots": list(trusted_entry.screenshots),
        "docs": trusted_entry.docs,
        "links": [{"kind": link.kind, "url": link.url} for link in trusted_entry.links],
        "updateMode": trusted_entry.update_mode,
        "updateAvailable": update_available,
        "requiresCoreUpgrade": update_available,
        "catalogMismatch": catalog_mismatch,
        "installed": installed,
        "enabled": enabled,
        "incompatible": incompatible,
        "revoked": revoked,
        "reasonKey": reason_key,
    }


def add_catalog_etag(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Attach ``catalogEtag`` = sha256 of canonical response minus the ETag field."""
    base = {key: value for key, value in payload.items() if key != "catalogEtag"}
    try:
        digest = hashlib.sha256(canonical_bytes(base)).hexdigest()
    except CanonicalJSONError as exc:
        raise CatalogServiceError(
            "catalog_schema_invalid", "catalog response is not canonical JSON"
        ) from exc
    out = dict(payload)
    out["catalogEtag"] = f"sha256:{digest}"
    return out


def build_catalog_payload(
    resolved: ResolvedCatalog,
    *,
    patient_id: str,
    overlay_entries: Sequence[Mapping[str, Any]],
    bindings: Mapping[str, BundledManifest] | None = None,
) -> dict[str, Any]:
    """Build the schema-versioned authenticated catalog response (no secrets)."""
    bundled_bindings = bindings if bindings is not None else _load_bundled_bindings()
    overlay: list[dict[str, Any]] = []
    overlay_domains: dict[str, list[str]] = {}
    for row in overlay_entries:
        entry = dict(row)
        synced = entry.get("last_synced_at")
        if isinstance(synced, datetime):
            entry["last_synced_at"] = synced.isoformat()
        overlay.append(entry)
        domain = str(entry.get("domain") or "")
        status = str(entry.get("status") or "")
        if domain:
            overlay_domains.setdefault(domain, []).append(status)
    integrations = [
        _entry_payload(
            resolved.catalog.integrations[entry_id],
            resolved=resolved,
            bindings=bundled_bindings,
            overlay_domains=overlay_domains,
        )
        for entry_id in resolved.catalog.integration_order
    ]
    catalog_payload = {
        "catalogVersion": resolved.catalog.catalog_version,
        "catalogSchemaVersion": resolved.catalog.catalog_schema_version,
        "catalogDigest": resolved.catalog.catalog_digest,
        "source": resolved.source,
        "verifiedKeyId": resolved.catalog.verified_key_id,
        "generatedAt": resolved.catalog.generated_at,
        "integrations": integrations,
        "devices": serialize_device_catalog(resolved.catalog.devices),
    }
    return add_catalog_etag(
        {
            "schemaVersion": 1,
            "catalog": catalog_payload,
            "overlay": {"patientId": patient_id, "installed": overlay},
        }
    )


__all__ = [
    "CATALOG_CONNECT_TIMEOUT",
    "CATALOG_MAX_REDIRECTS",
    "CATALOG_MAX_RETRIES",
    "CATALOG_MODES",
    "CATALOG_NET_GUARD",
    "CATALOG_PIN_RESOLVED_ADDRESS",
    "CATALOG_RATE_LIMITER",
    "CATALOG_READ_TIMEOUT",
    "CATALOG_REFRESH_LOCK_KEY",
    "CATALOG_REFRESH_LOCK_TTL_SECONDS",
    "CATALOG_REQUESTS_PER_MINUTE",
    "CATALOG_RESPECT_ROBOTS",
    "CATALOG_SOURCE_SCHEMA_VERSION",
    "CATALOG_STATE_SCHEMA_VERSION",
    "CATALOG_USER_AGENT",
    "CATALOG_WORKER_REFRESH_TOLERANCE_SECONDS",
    "DEFAULT_REFRESH_INTERVAL_MINUTES",
    "MAX_CATALOG_BYTES",
    "MAX_ERROR_MESSAGE_CHARS",
    "MAX_IMPORT_BODY_BYTES",
    "MAX_KNOWN_REVOCATIONS",
    "MAX_STATE_BYTES",
    "BundledEntryContext",
    "CatalogServiceError",
    "ResolvedCatalog",
    "acquire_catalog_refresh_lock",
    "add_catalog_etag",
    "assert_integration_installable",
    "build_catalog_payload",
    "consent_payload",
    "default_catalog_source",
    "disable_revoked_instances",
    "ensure_catalog_entry_version",
    "get_catalog_consent_payload",
    "get_catalog_source_status",
    "import_catalog_document",
    "load_catalog_entry_version",
    "load_effective_catalog",
    "normalize_catalog_source",
    "record_catalog_consent",
    "refresh_catalog",
    "release_catalog_refresh_lock",
    "require_catalog_consent",
    "reset_catalog",
    "resolve_bundled_entry_context",
    "revocation_matches_entry",
    "revocation_matches_provider",
    "revoked_domain_reasons",
    "revoked_provider_reasons",
    "revoked_reason_for_provider",
    "serialize_device_catalog",
    "unload_revoked_domains",
    "update_catalog_source",
    "verify_catalog_document",
    "verify_startup_catalog",
]
