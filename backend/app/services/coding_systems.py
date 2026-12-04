"""Lookup helpers over the app-owned coding-system registry (plan 80 §5.15).

The registry data belongs to :mod:`app.core.coding_systems` — a stdlib-only
module, so schema code and the seed validator can import it without pulling in
the ORM.  This module is the consumer-facing service import point: resolving
an id to a URI, a label, a lookup URL or the published-vocabulary list.  It is
itself stdlib-only and re-exports the pure registry names.
"""

from __future__ import annotations

from app.core.coding_systems import (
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
