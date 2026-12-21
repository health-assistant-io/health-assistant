"""Guarded catalog HTTP fetch helpers.

Extracted from ``catalog_service`` (plan 0024 H3c). The HTTP guard, timeouts,
retries, redirect/robots handling, response caps, validators and returned
outcome tuples are unchanged.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.extensions import polite_http
from app.extensions.catalog.parse_catalog import MAX_CATALOG_BYTES
from app.extensions.catalog.signing import TrustAnchor
from app.extensions.extension_sources import SourceRefError, parse_url
from app.extensions.polite_http import PoliteHttpConfig, PoliteResponse

from . import state as _state
from .constants import (
    _FETCH_ERROR_MESSAGES,
    _SOURCE_ERROR_MESSAGES,
    CATALOG_CONNECT_TIMEOUT,
    CATALOG_MAX_REDIRECTS,
    CATALOG_MAX_RETRIES,
    CATALOG_NET_GUARD,
    CATALOG_PIN_RESOLVED_ADDRESS,
    CATALOG_READ_TIMEOUT,
    CATALOG_REQUESTS_PER_MINUTE,
    CATALOG_RESPECT_ROBOTS,
    CATALOG_USER_AGENT,
    MAX_ERROR_MESSAGE_CHARS,
)
from .types import CatalogServiceError


def _safe_fetch_message(exc: polite_http.PoliteHttpError) -> str:
    return _FETCH_ERROR_MESSAGES.get(exc.code, "catalog fetch failed")[:MAX_ERROR_MESSAGE_CHARS]


def _is_json_media_type(headers: Mapping[str, str]) -> bool:
    content_type = ""
    for key, value in headers.items():
        if key.lower() == "content-type":
            content_type = value
            break
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or media_type.endswith("+json")


def _conditional_headers(state: Mapping[str, Any]) -> dict[str, str]:
    return polite_http.conditional_headers(
        {
            "etag": state.get("etag"),
            "last_modified": state.get("lastModified"),
        }
    )


def _merged_validators(
    state: Mapping[str, Any], response_etag: str | None, response_last_modified: str | None
) -> tuple[str | None, str | None]:
    merged = polite_http.merge_cache_state(
        {
            "etag": state.get("etag"),
            "last_modified": state.get("lastModified"),
        },
        response_etag,
        response_last_modified,
    )
    etag = merged.get("etag")
    last_modified = merged.get("last_modified")
    return (
        etag if isinstance(etag, str) else None,
        last_modified if isinstance(last_modified, str) else None,
    )


def _polite_config(host: str) -> PoliteHttpConfig:
    return PoliteHttpConfig(
        guard=CATALOG_NET_GUARD,
        domains=frozenset({host.lower()}),
        requests_per_minute=CATALOG_REQUESTS_PER_MINUTE,
        max_response_bytes=MAX_CATALOG_BYTES,
        connect_timeout=CATALOG_CONNECT_TIMEOUT,
        read_timeout=CATALOG_READ_TIMEOUT,
        max_retries=CATALOG_MAX_RETRIES,
        max_redirects=CATALOG_MAX_REDIRECTS,
        user_agent=CATALOG_USER_AGENT,
        respect_robots=CATALOG_RESPECT_ROBOTS,
        pin_resolved_address=CATALOG_PIN_RESOLVED_ADDRESS,
    )


async def _fetch_catalog_document(
    url: str,
    *,
    state: Mapping[str, Any],
    anchor: TrustAnchor | str | Path | None,
    now: datetime,
    client: httpx.AsyncClient | None,
    resolver: polite_http.Resolver | None,
    sleep: Callable[[float], Awaitable[None]] | None,
    rate: polite_http.HostRateLimiter | None,
    robots: polite_http.RobotsCache | None,
    rng: Callable[[float], float] | None,
) -> tuple[str, dict[str, Any]]:
    """One guarded conditional GET; returns ``(outcome, data)`` without raising."""
    try:
        canonical_url = parse_url(url)
    except SourceRefError as exc:
        return (
            "error",
            {
                "code": exc.code,
                "message": _SOURCE_ERROR_MESSAGES.get(exc.code, "catalog source URL is invalid"),
            },
        )
    host = urlsplit(canonical_url).hostname or ""
    if not host:
        return ("error", {"code": "URI_INVALID", "message": "catalog source URL is invalid"})
    try:
        resolved = await polite_http.assert_safe_url(
            canonical_url, config=CATALOG_NET_GUARD, resolver=resolver
        )
    except polite_http.PoliteHttpError as exc:
        return ("error", {"code": exc.code, "message": _safe_fetch_message(exc)})
    if not resolved:
        return (
            "error",
            {"code": "unreachable", "message": "catalog source host could not be resolved"},
        )
    headers = {"Accept": "application/json"}
    headers.update(_conditional_headers(state))
    created_client = client is None
    active_client = client
    if active_client is None:
        active_client = httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(
                connect=CATALOG_CONNECT_TIMEOUT,
                read=CATALOG_READ_TIMEOUT,
                write=CATALOG_READ_TIMEOUT,
                pool=CATALOG_CONNECT_TIMEOUT,
            ),
        )
    try:
        response: PoliteResponse = await polite_http.polite_get(
            canonical_url,
            client=active_client,
            config=_polite_config(host),
            headers=headers,
            resolver=resolver,
            rate=rate,
            robots=robots,
            sleep=sleep if sleep is not None else asyncio.sleep,
            rng=rng,
        )
    except polite_http.PoliteHttpError as exc:
        return ("error", {"code": exc.code, "message": _safe_fetch_message(exc)})
    except (httpx.HTTPError, OSError):
        return (
            "error",
            {"code": "unreachable", "message": "catalog source is unreachable"},
        )
    finally:
        if created_client:
            await active_client.aclose()
    if response.status == 304:
        return (
            "not_modified",
            {"etag": response.etag, "lastModified": response.last_modified},
        )
    if response.status != 200:
        return (
            "error",
            {
                "code": "catalog_http_status",
                "message": f"catalog source returned HTTP {response.status}",
            },
        )
    if response.truncated:
        return (
            "error",
            {
                "code": "catalog_document_oversize",
                "message": "catalog document exceeds the size cap",
            },
        )
    if not _is_json_media_type(response.headers):
        return (
            "error",
            {
                "code": "catalog_content_type_invalid",
                "message": "catalog response is not JSON",
            },
        )
    raw = response.body.encode("utf-8")
    if len(raw) > MAX_CATALOG_BYTES:
        return (
            "error",
            {
                "code": "catalog_document_oversize",
                "message": "catalog document exceeds the size cap",
            },
        )
    try:
        catalog = _state.verify_catalog_document(raw, anchor=anchor, now=now)
        envelope = _state._parse_envelope_dict(raw)
    except CatalogServiceError as exc:
        return ("error", {"code": exc.code, "message": exc.message})
    return (
        "verified",
        {
            "catalog": catalog,
            "envelope": envelope,
            "etag": response.etag,
            "lastModified": response.last_modified,
        },
    )


__all__ = [
    "_conditional_headers",
    "_fetch_catalog_document",
    "_is_json_media_type",
    "_merged_validators",
    "_polite_config",
    "_safe_fetch_message",
]
