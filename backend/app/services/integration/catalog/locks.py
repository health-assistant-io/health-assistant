"""Redis single-flight lock for catalog refresh.

Extracted from ``catalog_service`` (plan 0024 H3c). Key, TTL, compare-and-delete
script and fail-open semantics are unchanged.
"""

from __future__ import annotations

import secrets

from .constants import CATALOG_REFRESH_LOCK_KEY, CATALOG_REFRESH_LOCK_TTL_SECONDS
from .log import logger

_RELEASE_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


async def acquire_catalog_refresh_lock() -> tuple[bool, str | None]:
    """Acquire the Redis single-flight refresh lock (degrades open on Redis outage)."""
    token = secrets.token_urlsafe(24)
    try:
        from app.core.redis import redis_client

        acquired = await redis_client.set(
            CATALOG_REFRESH_LOCK_KEY,
            token,
            nx=True,
            ex=CATALOG_REFRESH_LOCK_TTL_SECONDS,
        )
        if acquired is None or acquired is False:
            return False, None
        return True, token
    except Exception as exc:
        logger.warning(
            "Redis unavailable for catalog refresh lock — proceeding without single-flight: %s",
            exc,
        )
        return True, None


async def release_catalog_refresh_lock(token: str | None) -> None:
    """Compare-and-delete the refresh lock only when it still holds our token."""
    if token is None:
        return
    try:
        from app.core.redis import redis_client

        await redis_client.eval(_RELEASE_LOCK_SCRIPT, 1, CATALOG_REFRESH_LOCK_KEY, token)
    except Exception as exc:
        logger.warning("Catalog refresh lock release failed (TTL fallback): %s", exc)


__all__ = [
    "_RELEASE_LOCK_SCRIPT",
    "acquire_catalog_refresh_lock",
    "release_catalog_refresh_lock",
]
