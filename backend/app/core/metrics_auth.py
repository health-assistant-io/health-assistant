"""Access policy for the Prometheus scrape surface (C4.6).

Loopback scrapers are allowed without credentials. Everything else must
present ``HA_METRICS_TOKEN`` (env-only, never a DB setting) as a bearer
token or ``X-Metrics-Token``; when the token is unset, remote scrapes are
refused. Comparison is constant-time.
"""

from __future__ import annotations

import hmac

from starlette.requests import Request

from app.core.config import is_loopback_host, settings


def _presented_token(request: Request) -> str:
    header = request.headers.get("x-metrics-token", "")
    if header:
        return header.strip()
    authorization = request.headers.get("authorization", "")
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() == "bearer":
        return value.strip()
    return ""


def client_is_loopback(request: Request) -> bool:
    """Whether the TCP peer is a loopback address (no forwarded headers).

    A proxied request is never treated as loopback even when the proxy's own
    peer address is loopback: that would let an internet-facing proxy expose
    ``/metrics`` without the token.
    """
    if request.headers.get("x-forwarded-for") or request.headers.get("x-real-ip"):
        return False
    if request.headers.get("forwarded"):
        return False
    client = request.client
    if client is None:
        return False
    return is_loopback_host(client.host)


def metrics_access_allowed(request: Request) -> bool:
    """The /metrics admission decision (loopback or a valid pinned token)."""
    if client_is_loopback(request):
        return True
    expected = (settings.HA_METRICS_TOKEN or "").strip()
    if not expected:
        return False
    return hmac.compare_digest(_presented_token(request), expected)


__all__ = ["client_is_loopback", "metrics_access_allowed"]
