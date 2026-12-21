"""Typed errors and resolved-catalog value objects for the catalog service.

Extracted unchanged from ``catalog_service`` (plan 0024 H3c); error codes,
messages and serialized fields are preserved.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.extensions.catalog.parse_catalog import (
    BundledManifest,
    Catalog,
    IntegrationEntry,
    Revocation,
)

from .constants import _CODE_RE, MAX_ERROR_MESSAGE_CHARS


class CatalogServiceError(ValueError):
    """Typed catalogue refusal (bounded ``code`` + safe ``message``)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        reason_key: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code if _CODE_RE.match(code) else "catalog_error"
        self.message = (message or "catalog operation refused")[:MAX_ERROR_MESSAGE_CHARS]
        self.reason_key = reason_key
        self.details: dict[str, Any] = dict(details) if details else {}
        super().__init__(f"{self.code}: {self.message}")


@dataclass(frozen=True)
class ResolvedCatalog:
    """The effective verified catalog plus effective revocations."""

    catalog: Catalog
    source: str
    revocations: tuple[Revocation, ...]
    source_config: dict[str, Any]
    state: Mapping[str, Any]
    bundled: Catalog

    @property
    def verified_key_id(self) -> str:
        return self.catalog.verified_key_id


@dataclass(frozen=True)
class BundledEntryContext:
    """A resolved official bundled entry (manifest binding + effective entry)."""

    resolved: ResolvedCatalog
    binding: BundledManifest
    entry: IntegrationEntry
    extension_id: str
    domain: str
