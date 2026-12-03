"""Lookup helpers over the app-owned coding-system registry (plan 80 §5.15).

The registry data lives in :mod:`app.models.coding_system` so schema code and
the seed validator can import it without pulling in a service layer.  This
module is the one place consumers should import from when they need to resolve
an id to a URI, a label, a lookup URL or the published-vocabulary list.
"""

from __future__ import annotations

from app.models.coding_system import (
    BY_ID,
    BY_URI,
    CODING_SYSTEMS,
    CodingSystemDef,
    get_coding_system,
    is_registered,
    uri_for,
)

__all__ = [
    "BY_ID",
    "BY_URI",
    "CODING_SYSTEMS",
    "CodingSystemDef",
    "get_coding_system",
    "is_registered",
    "published_coding_systems",
    "uri_for",
]


def published_coding_systems() -> tuple[CodingSystemDef, ...]:
    """The systems the FHIR facade publishes as vocabularies."""
    return tuple(entry for entry in CODING_SYSTEMS if entry.fhir_published)
