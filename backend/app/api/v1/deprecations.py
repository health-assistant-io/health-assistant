"""Deprecation headers and alias-hit telemetry for the plan-89 route aliases (ADR-0084).

Every old-path health alias (``/api/v1/ai-assistance/*`` chat, the
``/api/v1/users/*`` identity/admin paths moved to ``/me`` and
``/admin/users``, and the ``/api/v1/ai-config/{providers,models,
task-assignments}`` configuration paths moved to ``/ai/*``) returns the RFC
9745 ``Deprecation`` header (an ``@``-prefixed unix timestamp for the
canonical-path release) and an RFC 8594 ``Sunset`` HTTP-date. The canonical
``/api/v1/chat/*``, ``/api/v1/tools/catalog``, ``/api/v1/me``,
``/api/v1/admin/users*`` and ``/api/v1/ai/*`` paths carry neither.

Each alias request also increments ``ha_deprecated_route_hits_total`` and emits
one structured ``deprecated_route_hit`` log record keyed by its canonical
target (plan 89-5): the soak evidence for retiring an alias is a counter, not a
guess. Labels and logs carry only the fixed alias/canonical prefixes — never a
raw id-bearing path, query string or body.

A dependency that mutates the injected ``Response`` reaches JSON responses but
not the explicit ``StreamingResponse`` the SSE endpoints return (FastAPI does
not merge an injected response's headers into a returned ``Response``). This
thin ASGI layer covers every alias response — JSON, SSE and multipart — and
leaves the canonical/alias dependency graphs identical.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from app.core.metrics import observe_deprecated_route_hit

logger = logging.getLogger(__name__)

#: The canonical path shipped on 2026-12-12 (UTC midnight).
DEPRECATION_HEADER = "@1797033600"
#: The release-anchored compatibility window close.
SUNSET_HEADER = "Wed, 30 Jun 2027 00:00:00 GMT"

#: Deprecated health alias prefix -> canonical replacement. Hardcoded on
#: purpose: the backend must never read the family dev workspace at runtime.
#: Plan 89-4c: only the moved AI provider/model/task-assignment subtrees are
#: old-path aliases; the product-specific ``/ai-config`` paths (summary,
#: settings, default-for-task, usage, provider-presets) are not.
ALIAS_CANONICAL: dict[str, str] = {
    "/api/v1/users/me": "/api/v1/me",
    "/api/v1/users": "/api/v1/admin/users",
    "/api/v1/ai-assistance/tools": "/api/v1/tools/catalog",
    "/api/v1/ai-assistance": "/api/v1/chat",
    "/api/v1/ai-config/providers": "/api/v1/ai/providers",
    "/api/v1/ai-config/models": "/api/v1/ai/models",
    "/api/v1/ai-config/task-assignments": "/api/v1/ai/tasks",
}

#: Longest prefix first so ``/users/me`` wins over ``/users`` and
#: ``/ai-assistance/tools`` wins over ``/ai-assistance``.
_ALIAS_PREFIXES = tuple(sorted(ALIAS_CANONICAL, key=len, reverse=True))


def _match_alias(path: str) -> tuple[str, str] | None:
    """Return ``(alias_prefix, canonical_prefix)`` for a deprecated path.

    The match is prefix-with-boundary: ``/api/v1/users`` matches itself and
    ``/api/v1/users/{user_id}`` but not ``/api/v1/usersfoo``. The canonical
    value is the fixed replacement prefix, never replacement+suffix, so an
    id-bearing path cannot leak into a telemetry label or log record.
    """
    for prefix in _ALIAS_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return prefix, ALIAS_CANONICAL[prefix]
    return None


_ASGIApp = Callable[
    [
        dict[str, Any],
        Callable[[], Awaitable[dict[str, Any]]],
        Callable[[dict[str, Any]], Awaitable[None]],
    ],
    Awaitable[None],
]


class DeprecatedAliasHeadersMiddleware:
    """Attach the family's deprecation headers and count every alias request."""

    def __init__(self, app: _ASGIApp) -> None:
        self.app = app

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        match = (
            _match_alias(scope.get("path", ""))
            if scope.get("type") == "http"
            else None
        )
        if match is None:
            await self.app(scope, receive, send)
            return

        alias, canonical = match
        method = (scope.get("method") or "UNKNOWN").upper()
        observe_deprecated_route_hit(alias, canonical, method)
        logger.info(
            "deprecated_route_hit product=health alias=%s canonical=%s method=%s",
            alias,
            canonical,
            method,
        )

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers", []))
                names = {name.lower() for name, _ in headers}
                if b"deprecation" not in names:
                    headers.append((b"deprecation", DEPRECATION_HEADER.encode("latin-1")))
                if b"sunset" not in names:
                    headers.append((b"sunset", SUNSET_HEADER.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


__all__ = [
    "ALIAS_CANONICAL",
    "DEPRECATION_HEADER",
    "SUNSET_HEADER",
    "DeprecatedAliasHeadersMiddleware",
]
