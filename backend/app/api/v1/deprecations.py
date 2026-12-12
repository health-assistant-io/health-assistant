"""Deprecation response headers for the plan-89 route aliases (ADR-0084).

Every deprecated health chat alias (``/api/v1/ai-assistance/*``) returns the
RFC 9745 ``Deprecation`` header (an ``@``-prefixed unix timestamp for the
canonical-path release) and an RFC 8594 ``Sunset`` HTTP-date. The canonical
``/api/v1/chat/*`` and ``/api/v1/tools/catalog`` paths carry neither.

A dependency that mutates the injected ``Response`` reaches JSON responses but
not the explicit ``StreamingResponse`` the SSE endpoints return (FastAPI does
not merge an injected response's headers into a returned ``Response``). This
thin ASGI layer covers every alias response — JSON, SSE and multipart — and
leaves the canonical/alias dependency graphs identical.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

#: The canonical path shipped on 2026-12-12 (UTC midnight).
DEPRECATION_HEADER = "@1797033600"
#: The release-anchored compatibility window close.
SUNSET_HEADER = "Wed, 30 Jun 2027 00:00:00 GMT"

_ALIAS_PREFIX = "/api/v1/ai-assistance"

_ASGIApp = Callable[
    [
        dict[str, Any],
        Callable[[], Awaitable[dict[str, Any]]],
        Callable[[dict[str, Any]], Awaitable[None]],
    ],
    Awaitable[None],
]


class DeprecatedAliasHeadersMiddleware:
    """Attach the family's exact deprecation headers to every alias response."""

    def __init__(self, app: _ASGIApp, prefix: str = _ALIAS_PREFIX) -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        path = scope.get("path", "")
        is_alias = scope.get("type") == "http" and (
            path == self.prefix or path.startswith(self.prefix + "/")
        )
        if not is_alias:
            await self.app(scope, receive, send)
            return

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
    "DEPRECATION_HEADER",
    "SUNSET_HEADER",
    "DeprecatedAliasHeadersMiddleware",
]
