"""Official signed integration catalog service compatibility facade (ADR-0089 D3/D4/D5/D8).

This module is the public/private compatibility facade over
``app.services.integration.catalog``; the implementation lives in that sibling
package. The verified signed payload is the only source of catalog metadata;
bundled manifest bindings re-derive permission authority (capabilities, data
classes, version, compatibility) from the image's ``builtin/*/manifest.json``
bytes.

Writers serialise on ``SELECT ... FOR UPDATE`` of the singleton
``integration_catalog_state`` row (``key = 'default'``) inside the same
transaction as their mutations, required audit rows and single commit.

The same public and private names are re-exported here. Behavior,
serialization and audit contracts are unchanged.
"""

from __future__ import annotations

from app.extensions.catalog.parse_catalog import MAX_CATALOG_BYTES
from app.extensions.catalog.parse_catalog import load_verified_catalog as load_verified_catalog
from app.services.integration.catalog.audit import _audit_catalog as _audit_catalog
from app.services.integration.catalog.audit import _failure_audit_action as _failure_audit_action
from app.services.integration.catalog.audit import _persist_failure as _persist_failure
from app.services.integration.catalog.audit import (
    _record_failure_state as _record_failure_state,
)
from app.services.integration.catalog.audit import log_audit_action as log_audit_action
from app.services.integration.catalog.consent import (
    bundled_manifest_for_provider,
    consent_payload,
    get_catalog_consent_payload,
    record_catalog_consent,
    require_catalog_consent,
    require_runtime_consent,
)
from app.services.integration.catalog.constants import _CODE_RE as _CODE_RE
from app.services.integration.catalog.constants import (
    _FETCH_ERROR_MESSAGES as _FETCH_ERROR_MESSAGES,
)
from app.services.integration.catalog.constants import _HEX64_RE as _HEX64_RE
from app.services.integration.catalog.constants import _KNOWN_RECORD_KEYS as _KNOWN_RECORD_KEYS
from app.services.integration.catalog.constants import _OVERSIZE_CODES as _OVERSIZE_CODES
from app.services.integration.catalog.constants import _REASON_KEY_RE as _REASON_KEY_RE
from app.services.integration.catalog.constants import _REVOCATION_ID_RE as _REVOCATION_ID_RE
from app.services.integration.catalog.constants import (
    _SOURCE_ERROR_MESSAGES as _SOURCE_ERROR_MESSAGES,
)
from app.services.integration.catalog.constants import _VERSION_RE as _VERSION_RE
from app.services.integration.catalog.constants import (
    CATALOG_ADMIN_REFRESH_MIN_INTERVAL_SECONDS as CATALOG_ADMIN_REFRESH_MIN_INTERVAL_SECONDS,
)
from app.services.integration.catalog.constants import (
    CATALOG_CONNECT_TIMEOUT,
    CATALOG_MAX_REDIRECTS,
    CATALOG_MAX_RETRIES,
    CATALOG_MODES,
    CATALOG_NET_GUARD,
    CATALOG_PIN_RESOLVED_ADDRESS,
    CATALOG_RATE_LIMITER,
    CATALOG_READ_TIMEOUT,
    CATALOG_REFRESH_LOCK_KEY,
    CATALOG_REFRESH_LOCK_TTL_SECONDS,
    CATALOG_REQUESTS_PER_MINUTE,
    CATALOG_RESPECT_ROBOTS,
    CATALOG_SOURCE_SCHEMA_VERSION,
    CATALOG_STATE_SCHEMA_VERSION,
    CATALOG_USER_AGENT,
    CATALOG_WORKER_REFRESH_TOLERANCE_SECONDS,
    DEFAULT_REFRESH_INTERVAL_MINUTES,
    MAX_ERROR_MESSAGE_CHARS,
    MAX_IMPORT_BODY_BYTES,
    MAX_KNOWN_REVOCATIONS,
    MAX_STATE_BYTES,
)
from app.services.integration.catalog.constants import (
    MAX_REFRESH_INTERVAL_MINUTES as MAX_REFRESH_INTERVAL_MINUTES,
)
from app.services.integration.catalog.constants import (
    MIN_REFRESH_INTERVAL_MINUTES as MIN_REFRESH_INTERVAL_MINUTES,
)
from app.services.integration.catalog.entries import (
    _bundled_entry_context as _bundled_entry_context,
)
from app.services.integration.catalog.entries import _find_extension_id as _find_extension_id
from app.services.integration.catalog.entries import (
    assert_integration_installable,
    ensure_catalog_entry_version,
    load_catalog_entry_version,
    resolve_bundled_entry_context,
)
from app.services.integration.catalog.fetch import _conditional_headers as _conditional_headers
from app.services.integration.catalog.fetch import (
    _fetch_catalog_document as _fetch_catalog_document,
)
from app.services.integration.catalog.fetch import _is_json_media_type as _is_json_media_type
from app.services.integration.catalog.fetch import _merged_validators as _merged_validators
from app.services.integration.catalog.fetch import _polite_config as _polite_config
from app.services.integration.catalog.fetch import _safe_fetch_message as _safe_fetch_message
from app.services.integration.catalog.locks import _RELEASE_LOCK_SCRIPT as _RELEASE_LOCK_SCRIPT
from app.services.integration.catalog.locks import (
    acquire_catalog_refresh_lock,
    release_catalog_refresh_lock,
)
from app.services.integration.catalog.log import logger as logger
from app.services.integration.catalog.payload import _display_payload as _display_payload
from app.services.integration.catalog.payload import _entry_payload as _entry_payload
from app.services.integration.catalog.payload import (
    add_catalog_etag,
    build_catalog_payload,
    serialize_device_catalog,
)
from app.services.integration.catalog.refresh import _accepted_state as _accepted_state
from app.services.integration.catalog.refresh import (
    _admin_refresh_throttled as _admin_refresh_throttled,
)
from app.services.integration.catalog.refresh import (
    _elapsed_since_last_check as _elapsed_since_last_check,
)
from app.services.integration.catalog.refresh import _last_good_catalog as _last_good_catalog
from app.services.integration.catalog.refresh import _read_source_snapshot as _read_source_snapshot
from app.services.integration.catalog.refresh import (
    _refresh_interval_minutes as _refresh_interval_minutes,
)
from app.services.integration.catalog.refresh import (
    _worker_refresh_not_due as _worker_refresh_not_due,
)
from app.services.integration.catalog.refresh import (
    get_catalog_source_status,
    import_catalog_document,
    refresh_catalog,
    reset_catalog,
    update_catalog_source,
    verify_startup_catalog,
)
from app.services.integration.catalog.resolution import _REVOCATION_CACHE as _REVOCATION_CACHE
from app.services.integration.catalog.resolution import (
    _REVOCATION_CACHE_LIMIT as _REVOCATION_CACHE_LIMIT,
)
from app.services.integration.catalog.resolution import _file_stamp as _file_stamp
from app.services.integration.catalog.resolution import _read_state_row as _read_state_row
from app.services.integration.catalog.resolution import (
    _revocation_cache_key as _revocation_cache_key,
)
from app.services.integration.catalog.resolution import _state_row_of as _state_row_of
from app.services.integration.catalog.resolution import (
    load_effective_catalog,
    revoked_domain_reasons,
    revoked_reason_for_provider,
)
from app.services.integration.catalog.revocations import (
    _disable_revoked_for_map as _disable_revoked_for_map,
)
from app.services.integration.catalog.revocations import (
    _merge_known_revocations as _merge_known_revocations,
)
from app.services.integration.catalog.revocations import (
    _parse_known_revocations as _parse_known_revocations,
)
from app.services.integration.catalog.revocations import (
    _record_from_revocation as _record_from_revocation,
)
from app.services.integration.catalog.revocations import _union_revocations as _union_revocations
from app.services.integration.catalog.revocations import (
    disable_revoked_instances,
    revocation_matches_entry,
    revocation_matches_provider,
    revoked_provider_reasons,
    unload_revoked_domains,
)
from app.services.integration.catalog.state import _aware_now as _aware_now
from app.services.integration.catalog.state import _catalog_order_key as _catalog_order_key
from app.services.integration.catalog.state import _check_state_caps as _check_state_caps
from app.services.integration.catalog.state import _default_state as _default_state
from app.services.integration.catalog.state import (
    _envelope_bytes_from_state as _envelope_bytes_from_state,
)
from app.services.integration.catalog.state import (
    _expected_baseline_digest as _expected_baseline_digest,
)
from app.services.integration.catalog.state import _iso as _iso
from app.services.integration.catalog.state import _load_bundled_bindings as _load_bundled_bindings
from app.services.integration.catalog.state import _load_bundled_verified as _load_bundled_verified
from app.services.integration.catalog.state import _normalized_state as _normalized_state
from app.services.integration.catalog.state import _offline_source_from as _offline_source_from
from app.services.integration.catalog.state import _parse_envelope_dict as _parse_envelope_dict
from app.services.integration.catalog.state import _utc_now as _utc_now
from app.services.integration.catalog.state import (
    _validate_source_fields as _validate_source_fields,
)
from app.services.integration.catalog.state import (
    default_catalog_source,
    normalize_catalog_source,
    verify_catalog_document,
)
from app.services.integration.catalog.types import (
    BundledEntryContext,
    CatalogServiceError,
    ResolvedCatalog,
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
    "bundled_manifest_for_provider",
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
    "require_runtime_consent",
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
