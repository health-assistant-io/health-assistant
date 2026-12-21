"""Revocation parsing, union, matching and disabling for the catalog service.

Extracted from ``catalog_service`` (plan 0024 H3c). Monotone revocation
semantics, caps, audit actions and error codes are unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions.catalog.parse_catalog import (
    BundledManifest,
    IntegrationEntry,
    Revocation,
)
from app.extensions.catalog.signing import normalize_timestamp
from app.models.enums import IntegrationStatus
from app.models.user_integration import UserIntegration

from . import audit as _audit
from . import state as _state
from .constants import (
    _HEX64_RE,
    _KNOWN_RECORD_KEYS,
    _REASON_KEY_RE,
    _REVOCATION_ID_RE,
    _VERSION_RE,
    MAX_KNOWN_REVOCATIONS,
)
from .log import logger
from .types import CatalogServiceError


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
    resolved = bindings if bindings is not None else _state._load_bundled_bindings()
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
        await _audit.log_audit_action(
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


async def disable_revoked_instances(
    db: AsyncSession, revocations: Sequence[Revocation]
) -> list[str]:
    """Disable ACTIVE instances whose provider is revoked (required audits)."""
    bindings = _state._load_bundled_bindings()
    provider_map = revoked_provider_reasons(revocations, bindings)
    return await _disable_revoked_for_map(db, provider_map)


__all__ = [
    "_disable_revoked_for_map",
    "_merge_known_revocations",
    "_parse_known_revocations",
    "_record_from_revocation",
    "_union_revocations",
    "disable_revoked_instances",
    "revocation_matches_entry",
    "revocation_matches_provider",
    "revoked_provider_reasons",
    "unload_revoked_domains",
]
