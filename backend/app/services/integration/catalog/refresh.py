"""Catalog source, refresh, import, reset, status and startup operations.

Extracted from ``catalog_service`` (plan 0024 H3c). Locking/transaction order,
ordering rules, caps, audit payloads, return shapes and error codes are
unchanged; cross-module calls go through canonical module attributes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.extensions import polite_http
from app.extensions.catalog.parse_catalog import MAX_CATALOG_BYTES, Catalog
from app.extensions.catalog.signing import TrustAnchor, parse_rfc3339_utc
from app.models.extension_catalog_model import (
    DEFAULT_CATALOG_STATE_KEY,
    IntegrationCatalogState,
    load_or_create_catalog_state,
)

from . import audit as _audit
from . import constants as _constants
from . import fetch as _fetch
from . import resolution as _resolution
from . import revocations as _revocations
from . import state as _state
from .constants import (
    CATALOG_ADMIN_REFRESH_MIN_INTERVAL_SECONDS,
    CATALOG_SOURCE_SCHEMA_VERSION,
    CATALOG_STATE_SCHEMA_VERSION,
    CATALOG_WORKER_REFRESH_TOLERANCE_SECONDS,
    DEFAULT_REFRESH_INTERVAL_MINUTES,
    MAX_ERROR_MESSAGE_CHARS,
    MAX_REFRESH_INTERVAL_MINUTES,
    MIN_REFRESH_INTERVAL_MINUTES,
)
from .log import logger
from .types import CatalogServiceError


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
        raw = _state._envelope_bytes_from_state(envelope)
        return _state.verify_catalog_document(raw, anchor=anchor, now=now)
    except CatalogServiceError:
        return None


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
        source = _state.default_catalog_source()
        state: dict[str, Any] = {}
    else:
        raw_source, raw_state = row[0], row[1]
        source = _state.normalize_catalog_source(raw_source)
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
    now_dt = _state._aware_now(now)
    now_iso = _state._iso(now_dt)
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
        active_rate = rate if rate is not None else _constants.CATALOG_RATE_LIMITER
        outcome, data = await _fetch._fetch_catalog_document(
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
        source = _state.normalize_catalog_source(row.source)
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
            result = await _audit._persist_failure(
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
            new_state = _state._normalized_state(previous_state)
            new_state["schemaVersion"] = CATALOG_STATE_SCHEMA_VERSION
            new_state["lastCheckedAt"] = now_iso
            try:
                _state._check_state_caps(new_state)
            except CatalogServiceError as exc:
                result = await _audit._persist_failure(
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
            await _audit._audit_catalog(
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
            new_key = _state._catalog_order_key(catalog)
            previous_key = _state._catalog_order_key(current)
            if new_key < previous_key:
                result = await _audit._persist_failure(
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
                    idempotent = _state._normalized_state(previous_state)
                    idempotent["schemaVersion"] = CATALOG_STATE_SCHEMA_VERSION
                    idempotent["lastCheckedAt"] = now_iso
                    try:
                        _state._check_state_caps(idempotent)
                    except CatalogServiceError as exc:
                        result = await _audit._persist_failure(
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
                    await _audit._audit_catalog(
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
                result = await _audit._persist_failure(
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
            existing_known = _revocations._parse_known_revocations(
                previous_state.get("knownRevocations")
            )
        except CatalogServiceError as exc:
            result = await _audit._persist_failure(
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
        merged_known, overflow = _revocations._merge_known_revocations(
            existing_known, catalog.revocations
        )
        if overflow:
            result = await _audit._persist_failure(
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
        etag, last_modified = _fetch._merged_validators(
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
            _state._check_state_caps(new_state)
        except CatalogServiceError as exc:
            result = await _audit._persist_failure(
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
        bindings = _state._load_bundled_bindings()
        try:
            bundled = _state._load_bundled_verified(anchor=anchor, now=now_dt)
            effective_revs = _revocations._union_revocations(
                bundled.revocations,
                catalog.revocations,
                tuple(_revocations._parse_known_revocations(merged_known)),
            )
            provider_map = _revocations.revoked_provider_reasons(effective_revs, bindings)
        except CatalogServiceError as exc:
            result = await _audit._persist_failure(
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
        disabled_domains = await _revocations._disable_revoked_for_map(db, provider_map)
        cast(Any, row).state = new_state
        flag_modified(row, "state")
        await _audit._audit_catalog(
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
            _revocations.unload_revoked_domains(revoked_domains)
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
    validated_mode, canonical_url, validated_auto, validated_interval = (
        _state._validate_source_fields(mode, url, auto_refresh, refresh_interval_minutes)
    )
    try:
        row = await load_or_create_catalog_state(db, for_update=True)
        previous_source = _state.normalize_catalog_source(row.source)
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
            new_state = _state._normalized_state(previous_state)
            new_state["etag"] = None
            new_state["lastModified"] = None
            new_state["lastError"] = None
            new_state["lastCheckedAt"] = None
            new_state["sourceUrl"] = canonical_url
            cast(Any, row).state = new_state
            flag_modified(row, "state")
        await _audit._audit_catalog(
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
        new_source = _state.default_catalog_source()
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
            _state._check_state_caps(new_state)
        except CatalogServiceError as exc:
            await _audit._audit_catalog(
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
        await _audit._audit_catalog(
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
    now_dt = _state._aware_now(now)
    now_iso = _state._iso(now_dt)
    try:
        row = await load_or_create_catalog_state(db, for_update=True)
        previous_state = dict(row.state) if isinstance(row.state, Mapping) else {}
        previous_source = _state.normalize_catalog_source(row.source)
        if len(raw) > MAX_CATALOG_BYTES:
            result = await _audit._persist_failure(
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
            catalog = _state.verify_catalog_document(raw, anchor=anchor, now=now_dt)
            envelope = _state._parse_envelope_dict(raw)
        except CatalogServiceError as exc:
            result = await _audit._persist_failure(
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
            new_key = _state._catalog_order_key(catalog)
            previous_key = _state._catalog_order_key(current)
            if new_key < previous_key:
                ordering_error = "catalog_stale"
            elif new_key == previous_key:
                if catalog.catalog_digest == current.catalog_digest:
                    identical = True
                else:
                    ordering_error = "catalog_conflict"
        if identical and not force:
            idempotent = _state._normalized_state(previous_state)
            idempotent["schemaVersion"] = CATALOG_STATE_SCHEMA_VERSION
            idempotent["source"] = "offline"
            idempotent["sourceUrl"] = None
            idempotent["lastError"] = None
            idempotent["lastCheckedAt"] = now_iso
            offline_source = _state._offline_source_from(previous_source)
            try:
                _state._check_state_caps(idempotent)
            except CatalogServiceError as exc:
                result = await _audit._persist_failure(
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
            await _audit._audit_catalog(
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
            result = await _audit._persist_failure(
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
            existing_known = _revocations._parse_known_revocations(
                previous_state.get("knownRevocations")
            )
        except CatalogServiceError as exc:
            result = await _audit._persist_failure(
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
        merged_known, overflow = _revocations._merge_known_revocations(
            existing_known, catalog.revocations
        )
        if overflow:
            result = await _audit._persist_failure(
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
            _state._check_state_caps(new_state)
        except CatalogServiceError as exc:
            result = await _audit._persist_failure(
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
        bindings = _state._load_bundled_bindings()
        try:
            bundled = _state._load_bundled_verified(anchor=anchor, now=now_dt)
            effective_revs = _revocations._union_revocations(
                bundled.revocations,
                catalog.revocations,
                tuple(_revocations._parse_known_revocations(merged_known)),
            )
            provider_map = _revocations.revoked_provider_reasons(effective_revs, bindings)
        except CatalogServiceError as exc:
            result = await _audit._persist_failure(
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
        disabled_domains = await _revocations._disable_revoked_for_map(db, provider_map)
        cast(Any, row).state = new_state
        flag_modified(row, "state")
        cast(Any, row).source = _state._offline_source_from(previous_source)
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
        await _audit._audit_catalog(
            db,
            "integration_catalog.imported",
            actor_id=actor_id,
            tenant_id=tenant_id,
            outcome="ok",
            new_value=audit_payload,
        )
        if force:
            await _audit._audit_catalog(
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
            _revocations.unload_revoked_domains(revoked_domains)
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
    row = await _resolution._read_state_row(db)
    source = _state.normalize_catalog_source(row.source if row is not None else None)
    state = dict(row.state) if row is not None and isinstance(row.state, Mapping) else {}
    available = True
    unavailable_code: str | None = None
    effective_source: str | None = None
    catalog_version: str | None = None
    catalog_digest: str | None = None
    verified_key_id: str | None = None
    generated_at: str | None = None
    try:
        resolved = await _resolution.load_effective_catalog(db, state_row=row)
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


async def verify_startup_catalog(
    db: AsyncSession,
    *,
    anchor: TrustAnchor | str | Path | None = None,
    now: datetime | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Startup verification (fail-closed status, never aborts the platform)."""
    now_dt = _state._aware_now(now)
    try:
        resolved = await _resolution.load_effective_catalog(db, anchor=anchor, now=now_dt)
    except CatalogServiceError as exc:
        logger.critical("Official integration catalog unavailable at startup (%s)", exc.code)
        try:
            await _audit.log_audit_action(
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
        provider_map = _revocations.revoked_provider_reasons(resolved.revocations)
    except CatalogServiceError as exc:
        logger.warning("Startup catalog revocation evaluation failed: %s", exc.code)
        provider_map = {}
    if provider_map:
        try:
            await load_or_create_catalog_state(db, for_update=True)
            disabled_domains = await _revocations._disable_revoked_for_map(db, provider_map)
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


__all__ = [
    "_accepted_state",
    "_admin_refresh_throttled",
    "_elapsed_since_last_check",
    "_last_good_catalog",
    "_read_source_snapshot",
    "_refresh_interval_minutes",
    "_worker_refresh_not_due",
    "get_catalog_source_status",
    "import_catalog_document",
    "refresh_catalog",
    "reset_catalog",
    "update_catalog_source",
    "verify_startup_catalog",
]
