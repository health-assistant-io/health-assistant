"""Catalog API payload and device-catalog serialization.

Extracted from ``catalog_service`` (plan 0024 H3c). Payload keys, ordering,
official-bundled trust derivation and ETag hashing are unchanged.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from app.extensions.catalog.canonical import CanonicalJSONError, canonical_bytes
from app.extensions.catalog.device_catalog import DeviceCatalog
from app.extensions.catalog.parse_catalog import (
    BundledManifest,
    IntegrationEntry,
    semver_gt,
)
from app.models.enums import IntegrationStatus

from . import revocations as _revocations
from . import state as _state
from .types import CatalogServiceError, ResolvedCatalog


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
    revoked_match = _revocations.revocation_matches_entry(resolved.revocations, entry)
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
    bundled_bindings = bindings if bindings is not None else _state._load_bundled_bindings()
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
    "_display_payload",
    "_entry_payload",
    "add_catalog_etag",
    "build_catalog_payload",
    "serialize_device_catalog",
]
