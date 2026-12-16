"""Rate limiting (audit A2, identity-auth §7/§16) — kit-backed (plan 21).

Fixed-window counters so the limit holds across all uvicorn/celery
workers sharing the broker. Used to protect authentication endpoints
against brute-force / credential-stuffing / enumeration.

Design notes:
- The counter backend is the auth-kit's (`nx_auth.ratelimit` — plan 21's
  one family limiter): a `RedisCounter` over this app's `redis_client`
  keeps the exact ``rl:*`` key shape and the **degrade-open** rule (if
  Redis is unreachable, the request proceeds — rate limiting is
  defence-in-depth, not an availability gate; a closed failure mode
  would let a Redis outage lock every user out).
- The public dependency names (``rate_limit``, ``rate_limit_user``,
  ``rate_limit_integration``, ``check_account_limit``) stay as thin
  wrappers over the kit's ``RateLimitPolicy.hit`` so the 8+ call sites
  and their static wiring tests change minimally (plan 21 Phase 4
  ruling: wrappers, no call-site migration).
- Keyed by client IP (+ optional identifier) with a per-account (email)
  companion bucket on login/register (§7). Proxy trust is EXPLICIT
  (audit 2026-08 AUTH-H1): ``HA_TRUSTED_PROXY_COUNT`` declares how many
  rightmost ``X-Forwarded-For`` hops the ingress stack appends — resolved
  through the kit's one ``client_ip`` (D3).
- §16 per-bucket ceilings: ``HA_RATELIMIT_AUTH`` / ``HA_RATELIMIT_AUTH_EMAIL``
  / ``HA_RATELIMIT_AI`` / ``HA_RATELIMIT_MCP`` / ``HA_RATELIMIT_DEFAULT``
  (career reference, requests per minute). When set, a ceiling overrides the
  route's built-in default; ``0`` disables the bucket; unset ⇒ route defaults.
- Returns a FastAPI dependency suitable for ``Depends(...)``.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from nx_auth.ratelimit import RateLimitPolicy, RedisCounter, client_ip

from app.core.config import get_settings
from app.core.redis import redis_client
from app.core.security import get_current_user

logger = logging.getLogger(__name__)

#: Integration API proxy budget (bridge cold start, 2026-12-12). A phone cold
#: start reads ~20 distinct endpoints plus retries; normal use is a handful of
#: reads per sync. The old 60/min per-integration ceiling refused the cold start
#: and, once limited, the retry loop never recovered. Sustained 300/min (5 rps)
#: fits the device; a 120-request burst over 10 s absorbs the startup fan-out.
#: A leaked secret is still capped and every path counts — there is no cheap
#: endpoint exemption, so an ``observations/latest`` poll loop still trips it.
INTEGRATION_PROXY_SUSTAINED_PER_MINUTE = 300
INTEGRATION_PROXY_BURST = 120
INTEGRATION_PROXY_BURST_WINDOW = 10
INTEGRATION_PROXY_IP_PER_MINUTE = 600

# The frozen five-bucket family set lives in the kit
# (`nx_auth.ratelimit.BUCKETS`) — product copies are drift-gated.


class _KitRedisSlice:
    """The kit's ``_RedisLike`` slice over this app's redis client.

    The kit protocol predates redis-py 8.x parameter names, so the raw
    client no longer satisfies it structurally; this adapter keeps the
    counter typed without a cast, reading the module binding per call
    exactly like ``_LazyRedisCounter`` does (tests swap it with a fake).
    """

    async def incr(self, key: str) -> int:
        return await redis_client.incr(key)

    async def expire(self, key: str, ttl: int) -> Any:
        return await redis_client.expire(key, ttl)


class _LazyRedisCounter:
    """Bridge to the kit's RedisCounter, reading this module's
    ``redis_client`` binding per call (tests swap it with a fake)."""

    async def incr(self, key: str, window: int) -> int:
        return await RedisCounter(_KitRedisSlice()).incr(key, window)


#: The family limiter policy (plan 21): ceilings stay product-side (the
#: ``HA_RATELIMIT_*`` §16 semantics — None ⇒ route default), the counter
#: is Redis so windows hold across processes, and ``hit`` enforces the
#: degrade-open rule on any backend failure.
_LIMITER = RateLimitPolicy(ceiling=lambda bucket: None, counter=_LazyRedisCounter())


def _ceiling(bucket: str, fallback: int) -> int:
    """Resolve the effective per-minute ceiling for a §16 bucket.

    ``fallback`` is the route's built-in default (pre-§16 behavior). The
    env knob wins when set; 0/negative disables enforcement for the bucket.
    """
    settings = get_settings()
    if not getattr(settings, "HA_RATELIMIT_ENABLED", True):
        return 0
    value = getattr(settings, f"HA_RATELIMIT_{bucket.upper()}", None)
    return int(value) if value is not None else int(fallback)


def _knob_ceiling(knob: str | None, bucket: str, fallback: int) -> int:
    """Resolve a route budget where a dedicated knob outranks the bucket knob.

    The integration proxy has its own sustained/burst/IP knobs (a machine
    surface with a different traffic shape from the web app), but still
    honours ``HA_RATELIMIT_ENABLED`` and falls back to
    ``HA_RATELIMIT_<BUCKET>`` when the dedicated knob is unset.
    """
    settings = get_settings()
    if not getattr(settings, "HA_RATELIMIT_ENABLED", True):
        return 0
    if knob:
        value = getattr(settings, knob, None)
        if value is not None:
            return int(value)
    return _ceiling(bucket, fallback)


def _client_ip(request: Request) -> str:
    settings = get_settings()
    return client_ip(
        request.client.host if request.client else None,
        request.headers.get("x-forwarded-for"),
        settings.HA_TRUSTED_PROXY_COUNT,
    )


async def _consume(key: str, max_requests: int, window: int, detail: Any) -> None:
    """One fixed-window counter tick; raises 429 (with Retry-After) over budget.

    The kit's ``hit`` owns the counter mechanics (INCR+EXPIRE, keys
    verbatim — the ``rl:*`` shape predates plan 21 and survives it) and
    the degrade-open rule (backend failure ⇒ allow + log).
    """
    if max_requests <= 0:
        return  # bucket disabled
    retry_after = await _LIMITER.hit(key, limit=max_requests, window=window)
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            headers={"Retry-After": str(retry_after)},
        )


def _limiter_dep(prefix: str, max_requests: int, window: int, bucket: str, knob: str | None = None):
    """Build a FastAPI dependency that enforces a fixed-window limit."""

    async def _check(request: Request):
        limit = _knob_ceiling(knob, bucket, max_requests)
        ip = _client_ip(request)
        window_bucket = int(time.time()) // window
        await _consume(
            f"rl:{prefix}:{ip}:{window_bucket}",
            limit,
            window,
            "Too many requests. Please try again later.",
        )

    return _check


def rate_limit(
    prefix: str,
    max_requests: int,
    window: int = 60,
    bucket: str = "default",
    *,
    knob: str | None = None,
):
    """``Depends(rate_limit("login", 10, bucket="auth"))`` style dependency factory.

    ``max_requests`` per ``window`` seconds per client IP (the route's
    default; overridden per §16 when ``HA_RATELIMIT_<BUCKET>`` is set, or by
    the dedicated ``knob`` setting when one is named).
    """
    return _limiter_dep(prefix, max_requests, window, bucket, knob)


async def check_account_limit(
    prefix: str,
    account: str,
    *,
    max_requests: int = 30,
    window: int = 60,
    bucket: str = "auth_email",
    detail: str = "Too many requests. Please try again later.",
) -> None:
    """§7 per-account (email) bucket — imperative companion to the per-IP
    dependency, called from the login/register/refresh handlers where the
    account identity is only known after reading the body.

    Keyed on the lowercased account so one mailbox cannot be brute-forced
    from a botnet (each IP gets its own per-IP budget; the account budget
    is shared across all of them).
    """
    account_key = str(account or "").strip().lower() or "anonymous"
    limit = _ceiling(bucket, max_requests)
    window_bucket = int(time.time()) // window
    await _consume(f"rl:{prefix}:acct:{account_key}:{window_bucket}", limit, window, detail)


def _integration_limiter_dep(
    prefix: str,
    max_requests: int,
    window: int,
    bucket: str,
    knob: str | None = None,
    burst: int | None = None,
    burst_window: int = 60,
    burst_knob: str | None = None,
):
    """Build a FastAPI dependency that enforces a fixed-window limit keyed by
    the ``integration_id`` path parameter (in addition to the per-IP limit).

    Used by the unauthenticated webhook + API-proxy routes — the
    ``integration_id`` is the natural unit for "how hard is *this* instance
    being driven", and a per-instance cap survives a distributed flood that a
    per-IP cap alone wouldn't catch.

    ``burst`` adds a second, shorter fixed window charged first, so a device
    cold start can fan out (a token-bucket-style burst) while the sustained
    per-minute budget still bounds a loop. Every request is charged to both:
    no path is exempt.
    """

    async def _check(integration_id: str):
        sustained = _knob_ceiling(knob, bucket, max_requests)
        if sustained <= 0:
            return  # bucket disabled
        if burst is not None:
            burst_limit = _knob_ceiling(burst_knob, bucket, burst)
            if burst_limit > 0:
                burst_bucket = int(time.time()) // burst_window
                await _consume(
                    f"rl:{prefix}:integration:{integration_id}:burst:{burst_bucket}",
                    burst_limit,
                    burst_window,
                    "Too many requests for this integration. Please try again later.",
                )
        window_bucket = int(time.time()) // window
        await _consume(
            f"rl:{prefix}:integration:{integration_id}:{window_bucket}",
            sustained,
            window,
            "Too many requests for this integration. Please try again later.",
        )

    return _check


def rate_limit_integration(
    prefix: str,
    max_requests: int,
    window: int = 60,
    bucket: str = "default",
    *,
    knob: str | None = None,
    burst: int | None = None,
    burst_window: int = 60,
    burst_knob: str | None = None,
):
    """Per-integration rate limit keyed on the ``integration_id`` path param.

    Pair with :func:`rate_limit` (per-IP) on the same route for both
    distributed- and targeted-flood protection. ``burst`` + ``burst_window``
    add the short-window allowance; ``knob`` / ``burst_knob`` name dedicated
    settings that override the route defaults.
    """
    return _integration_limiter_dep(
        prefix,
        max_requests,
        window,
        bucket,
        knob=knob,
        burst=burst,
        burst_window=burst_window,
        burst_knob=burst_knob,
    )


async def enforce_integration_rate_limit(
    prefix: str,
    integration_id: str,
    *,
    max_requests: int = 60,
    window: int = 60,
    bucket: str = "default",
    detail: str = "Too many requests for this integration. Please try again later.",
) -> None:
    """Imperative per-integration bucket — companion to
    :func:`rate_limit_integration` for handlers that only know the
    integration row after resolving auth (e.g. the bridge API proxy's AI
    budget, enforced between signature verification and dispatch).

    Same key shape as the dependency form, so both share one budget per
    prefix. Redis-backed, degrade-open, 429 + ``Retry-After`` — all
    inherited from :func:`_consume`.
    """
    limit = _ceiling(bucket, max_requests)
    window_bucket = int(time.time()) // window
    await _consume(
        f"rl:{prefix}:integration:{integration_id}:{window_bucket}", limit, window, detail
    )


def rate_limit_user(
    prefix: str,
    max_requests: int,
    window: int = 60,
    bucket: str = "ai",
    *,
    error_code: str | None = None,
):
    """Per-user rate limit for authenticated routes (audit 2026-09-11 S-4).

    Keyed on the ``user_id`` of the ``get_current_user``-resolved caller —
    AI endpoints cost real money per call, so a per-identity cap is the
    natural unit (a distributed flood behind one NAT still can't burn more
    than the per-user budget). Degrades open exactly like the IP limiter.

    ``error_code`` wraps the 429 detail in the typed persona/localize shape
    (``{"code", "message"}``) while keeping the same bucket and Retry-After.
    """

    async def _check(
        request: Request,
        current_user=Depends(get_current_user),
    ):
        limit = _ceiling(bucket, max_requests)
        user_id = getattr(current_user, "user_id", None) or _client_ip(request)
        window_bucket = int(time.time()) // window
        detail: Any = "Too many requests. Please try again later."
        if error_code:
            detail = {"code": error_code, "message": detail}
        await _consume(
            f"rl:{prefix}:u:{user_id}:{window_bucket}",
            limit,
            window,
            detail,
        )

    return _check
