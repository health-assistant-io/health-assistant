"""Catalog entry resolution and official version rows.

Extracted from ``catalog_service`` (plan 0024 H3c). Bundled binding checks,
typed refusal precedence, version-row creation and idempotency are unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions.catalog.baseline import secret_declaration_digest
from app.extensions.catalog.parse_catalog import BundledManifest
from app.extensions.catalog.signing import CatalogVerificationError, TrustAnchor
from app.extensions.contract import CONNECTOR_KIND_VERSION, ENVELOPE_API_VERSION
from app.models.extension_catalog_model import (
    CatalogEntryVersion,
    catalog_entry_version_id,
)

from . import resolution as _resolution
from . import revocations as _revocations
from . import state as _state
from .types import BundledEntryContext, CatalogServiceError, ResolvedCatalog


async def assert_integration_installable(
    db: AsyncSession, domain: str, *, now: datetime | None = None
) -> ResolvedCatalog:
    """Refuse install/enable when the catalog is unavailable or the provider revoked."""
    resolved = await _resolution.load_effective_catalog(db, now=now)
    bindings = _state._load_bundled_bindings()
    extension_id = domain.replace("_", "-")
    for binding_id in bindings:
        if binding_id.replace("-", "_") == domain:
            extension_id = binding_id
            break
    binding = bindings.get(extension_id)
    revocation = _revocations.revocation_matches_provider(
        resolved.revocations, extension_id, binding
    )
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
    revocation = _revocations.revocation_matches_provider(
        resolved.revocations, extension_id, binding
    )
    if revocation is None and entry.revoked:
        revocation = _revocations.revocation_matches_entry(resolved.revocations, entry)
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
        resolved = await _resolution.load_effective_catalog(db, anchor=anchor, now=now)
    except CatalogServiceError:
        raise
    bindings = _state._load_bundled_bindings()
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


__all__ = [
    "_bundled_entry_context",
    "_find_extension_id",
    "assert_integration_installable",
    "ensure_catalog_entry_version",
    "load_catalog_entry_version",
    "resolve_bundled_entry_context",
]
