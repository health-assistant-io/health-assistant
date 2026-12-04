"""The SQLAlchemy layer of the app-owned coding-system registry (plan 80 §5.15).

The registry **data and lookups** live in :mod:`app.core.coding_systems`, a
stdlib-only module the pack-contract validator imports without the ORM.  This
module adds only what needs SQLAlchemy: :class:`CodingSystemType`, the column
type for the three formerly-enumerated columns, and :class:`CodingSystemValue`,
the str subclass a loaded column returns.  The data names are re-exported so
existing ``app.models.coding_system`` imports keep working.

``CodingSystemType`` stores the uppercase names the Postgres enum held (so the
widening migration is value-preserving) and returns a lowercase registry id on
read.  ``CodingSystemValue`` keeps the historical ``.fhir_system`` attribute
available on a loaded column without forcing every consumer to import a
lookup helper.

The :class:`app.models.enums.CodingSystem` enum remains as a compatibility
alias for the three built-ins (``loinc``, ``snomed``, ``custom``) so existing
call sites keep working; it resolves its URI through the registry instead of
hardcoding it.
"""

from __future__ import annotations

from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

from app.core.coding_systems import (
    BY_ID,
    BY_URI,
    CODING_SYSTEMS,
    KINDS,
    CodingSystemDef,
    get_coding_system,
    is_registered,
    uri_for,
)


class CodingSystemValue(str):
    """A stored coding-system id that keeps the historical enum-like API."""

    @property
    def value(self) -> str:
        return str(self)

    @property
    def fhir_system(self) -> str | None:
        return uri_for(self)


class CodingSystemType(TypeDecorator):
    """Store the uppercase enum names; read lowercase registry ids."""

    impl = String(50)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return str(value).upper()

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return CodingSystemValue(str(value).lower())


__all__ = [
    "BY_ID",
    "BY_URI",
    "CODING_SYSTEMS",
    "KINDS",
    "CodingSystemDef",
    "CodingSystemType",
    "CodingSystemValue",
    "get_coding_system",
    "is_registered",
    "uri_for",
]
