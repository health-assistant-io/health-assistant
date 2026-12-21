"""Constants and validators shared by the integration catalog service.

Extracted verbatim from ``catalog_service`` (plan 0024 H3c). Values, limits,
error messages and limiter configuration are unchanged.
"""

from __future__ import annotations

import re

from app.extensions import polite_http
from app.extensions.catalog.parse_catalog import MAX_CATALOG_BYTES
from app.extensions.polite_http import NetGuardConfig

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

_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_REVOCATION_ID_RE = re.compile(r"^[a-z][a-z0-9-]{2,39}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_REASON_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_KNOWN_RECORD_KEYS = frozenset({"id", "version", "manifestDigest", "reasonKey", "revokedAt"})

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
