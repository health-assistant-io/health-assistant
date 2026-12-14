"""Prometheus metrics for the ops baseline (C4.6).

Only three labels are ever attached to an HTTP sample — ``route`` (the
templated path, e.g. ``/api/v1/patients/{patient_id}``), ``method`` and
``status``. Raw paths (which carry ids), tenant ids, patient ids, user ids
and free text are never labels: the label set is a closed vocabulary pinned
by ``tests/test_metrics_endpoint.py``.

The 5xx rate is also kept in a short in-process rolling window so the
admin status surface can report an operator fact without a Prometheus
dependency. A threshold crossing is latched (once per spike) and signalled
to the caller, which schedules the ops alert.
"""

from __future__ import annotations

import threading
import time
from collections import deque

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    generate_latest,
)

from app.core.config import settings

REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS = Counter(
    "ha_http_requests_total",
    "HTTP requests served, by templated route/method/status.",
    ["route", "method", "status"],
    registry=REGISTRY,
)

#: Plan 89-5 soak evidence: every request to a deprecated route alias, keyed by
#: the fixed alias and canonical prefixes (never a raw id-bearing path) and the
#: HTTP method. The label vocabulary is the closed set of aliases in
#: ``app.api.v1.deprecations.ALIAS_CANONICAL``.
DEPRECATED_ROUTE_HITS = Counter(
    "ha_deprecated_route_hits_total",
    "Deprecated route alias hits, by alias prefix/canonical prefix/method.",
    ["alias", "canonical", "method"],
    registry=REGISTRY,
)

_WINDOW_SECONDS = 300.0
_LOCK = threading.Lock()
_REQUESTS: deque[float] = deque()
_FAILURES: deque[float] = deque()
_ALERT_LATCHED = False


def _prune(now: float) -> None:
    cutoff = now - _WINDOW_SECONDS
    while _REQUESTS and _REQUESTS[0] < cutoff:
        _REQUESTS.popleft()
    while _FAILURES and _FAILURES[0] < cutoff:
        _FAILURES.popleft()


def observe_http_request(route: str | None, method: str, status: int) -> bool:
    """Record one request; return True on a fresh 5xx-threshold crossing.

    ``route`` must already be the templated path (or ``None``/``unmatched``
    for an unmatched request) — never the raw request path.
    """
    route_label = route or "unmatched"
    status_label = str(status)
    method_label = (method or "UNKNOWN").upper()
    HTTP_REQUESTS.labels(route=route_label, method=method_label, status=status_label).inc()

    now = time.monotonic()
    with _LOCK:
        _REQUESTS.append(now)
        if 500 <= status <= 599:
            _FAILURES.append(now)
        _prune(now)
        return _evaluate_alert_latch()


def observe_deprecated_route_hit(alias: str, canonical: str, method: str) -> None:
    """Count one deprecated-alias request.

    ``alias`` and ``canonical`` must be fixed prefixes from the alias map —
    never a raw request path — so the label vocabulary stays closed and no id
    ever becomes a label.
    """
    DEPRECATED_ROUTE_HITS.labels(
        alias=alias,
        canonical=canonical,
        method=(method or "UNKNOWN").upper(),
    ).inc()


def _evaluate_alert_latch() -> bool:
    global _ALERT_LATCHED
    total = len(_REQUESTS)
    failures = len(_FAILURES)
    rate = failures / total if total else 0.0
    if total < int(settings.HA_5XX_ALERT_MIN_REQUESTS) or rate < float(settings.HA_5XX_ALERT_RATE):
        _ALERT_LATCHED = False
        return False
    if _ALERT_LATCHED:
        return False
    _ALERT_LATCHED = True
    return True


def error_rate() -> float:
    """The 5xx rate over the rolling window (0.0 when there are no samples)."""
    with _LOCK:
        _prune(time.monotonic())
        total = len(_REQUESTS)
        return len(_FAILURES) / total if total else 0.0


def error_rate_stats() -> tuple[float, int]:
    """``(rate, total_requests)`` over the rolling window."""
    with _LOCK:
        _prune(time.monotonic())
        total = len(_REQUESTS)
        return (len(_FAILURES) / total if total else 0.0, total)


def render_metrics() -> bytes:
    """Serialize the registry in the Prometheus text exposition format."""
    return generate_latest(REGISTRY)


__all__ = [
    "CONTENT_TYPE_LATEST",
    "DEPRECATED_ROUTE_HITS",
    "HTTP_REQUESTS",
    "REGISTRY",
    "error_rate",
    "error_rate_stats",
    "observe_deprecated_route_hit",
    "observe_http_request",
    "render_metrics",
]
