"""Effective catalog resolution and revocation lookup.

Extracted from ``catalog_service`` (plan 0024 H3c). Resolution precedence
(last-good cache re-verified → bundled), revocation union, cache fingerprint
and return shapes are unchanged.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions.catalog.baseline import baseline_snapshot_path
from app.extensions.catalog.canonical import CanonicalJSONError, canonical_bytes
from app.extensions.catalog.parse_catalog import Catalog, catalog_path
from app.extensions.catalog.signing import TrustAnchor, trust_anchor_path
from app.models.extension_catalog_model import (
    DEFAULT_CATALOG_STATE_KEY,
    IntegrationCatalogState,
)

from . import revocations as _revocations
from . import state as _state
from .log import logger
from .types import CatalogServiceError, ResolvedCatalog

_REVOCATION_CACHE: dict[str, dict[str, str]] = {}
_REVOCATION_CACHE_LIMIT = 16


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
    now_dt = _state._aware_now(now)
    try:
        bundled = _state._load_bundled_verified(anchor=anchor, now=now_dt)
    except CatalogServiceError as exc:
        logger.critical("Official bundled integration catalog failed verification (%s)", exc.code)
        raise CatalogServiceError(
            "catalog_unavailable", "the official bundled integration catalog is unavailable"
        ) from exc
    row = _state_row_of(state_row) if state_row is not None else await _read_state_row(db)
    source = _state.normalize_catalog_source(row.source if row is not None else None)
    row_state = row.state if row is not None and isinstance(row.state, Mapping) else {}
    state = dict(row_state)
    active: Catalog | None = None
    active_source: str | None = None
    if source["mode"] in ("remote", "offline") and state.get("envelope") is not None:
        try:
            raw = _state._envelope_bytes_from_state(state.get("envelope"))
            candidate = _state.verify_catalog_document(raw, anchor=anchor, now=now_dt)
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
        known = _revocations._parse_known_revocations(state.get("knownRevocations"))
    except CatalogServiceError as exc:
        logger.critical("Integration catalog state is invalid (%s)", exc.code)
        raise CatalogServiceError(
            "catalog_unavailable", "the integration catalog state is invalid"
        ) from exc
    effective = active if active is not None else bundled
    effective_source = active_source if active is not None and active_source else "bundled"
    revocations = _revocations._union_revocations(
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
        source: Mapping[str, Any] = _state.default_catalog_source()
    else:
        state = row.state if isinstance(row.state, Mapping) else {}
        source = _state.normalize_catalog_source(row.source)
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
        provider_map = _revocations.revoked_provider_reasons(resolved.revocations)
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


__all__ = [
    "_REVOCATION_CACHE",
    "_REVOCATION_CACHE_LIMIT",
    "_file_stamp",
    "_read_state_row",
    "_revocation_cache_key",
    "_state_row_of",
    "load_effective_catalog",
    "revoked_domain_reasons",
    "revoked_reason_for_provider",
]
