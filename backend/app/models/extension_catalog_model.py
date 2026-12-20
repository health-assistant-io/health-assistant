"""Official bundled extension catalog persistence (ADR-0089 D3/D4).

``catalog_entry_versions``
    Immutable rows for official bundled T1 content versions. The consent
    anchor is ``manifest_digest`` — the SHA-256 of the exact raw bundled
    ``manifest.json`` bytes; a manifest change is a NEW row, never an update.
    Rows carry the validated bundled manifest envelope (the permission truth),
    the contract version and the canonical declared-secret digest used for T1
    credential carry-over. ``extension_consents`` binds to either these rows
    or the imported-lane ``extension_source_versions`` rows through one shared
    digest-bound consent ledger.

``integration_catalog_state``
    Instance-scope singleton (``key = 'default'``) holding the admin catalog
    source configuration and the verified last-good state/cache. It has no
    tenant column and is read lazily only by catalog code (never on the
    settings hot path). Every writer serialises on a ``SELECT ... FOR UPDATE``
    lock of the singleton row inside the same transaction as its mutations and
    required audit row.
"""

from __future__ import annotations

from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import CheckConstraint, Column, String, UniqueConstraint, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import Base, TimestampMixin, UUIDMixin

CATALOG_ENTRY_VERSION_NAMESPACE: UUID = uuid5(
    NAMESPACE_URL, "https://neuronection.com/integrations/catalog-entry-versions"
)
DEFAULT_CATALOG_STATE_KEY = "default"


def catalog_entry_version_id(extension_id: str, manifest_digest: str) -> UUID:
    """Deterministic UUIDv5 identity for one official content version."""
    return uuid5(
        CATALOG_ENTRY_VERSION_NAMESPACE,
        f"official-extension:{extension_id}:{manifest_digest}",
    )


class CatalogEntryVersion(Base, UUIDMixin, TimestampMixin):
    """One immutable official bundled content version (the consent anchor)."""

    __tablename__ = "catalog_entry_versions"

    extension_id = Column(String(64), nullable=False)
    version = Column(String(64), nullable=False)
    manifest_digest = Column(String(64), nullable=False)
    envelope = Column(JSONB, nullable=False)
    contract_version = Column(String(32), nullable=False)
    secret_declaration_digest = Column(String(64), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "extension_id",
            "manifest_digest",
            name="uq_catalog_entry_versions_extension_manifest",
        ),
        CheckConstraint(
            "manifest_digest ~ '^[0-9a-f]{64}$'",
            name="manifest_digest_hex",
        ),
        CheckConstraint("length(extension_id) > 0", name="extension_not_empty"),
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "extension_id": self.extension_id,
            "version": self.version,
            "manifest_digest": self.manifest_digest,
            "envelope": self.envelope or {},
            "contract_version": self.contract_version,
            "secret_declaration_digest": self.secret_declaration_digest,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class IntegrationCatalogState(Base, TimestampMixin):
    """Instance-scope catalog source configuration and verified last-good state."""

    __tablename__ = "integration_catalog_state"

    key = Column(
        String(64),
        primary_key=True,
        default=DEFAULT_CATALOG_STATE_KEY,
        server_default=text(f"'{DEFAULT_CATALOG_STATE_KEY}'"),
    )
    source = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    state = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "source": self.source or {},
            "state": self.state or {},
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


async def load_or_create_catalog_state(
    db: AsyncSession,
    *,
    key: str = DEFAULT_CATALOG_STATE_KEY,
    for_update: bool = False,
) -> IntegrationCatalogState:
    """Load (and create when absent) the singleton state row.

    ``for_update=True`` performs an ``INSERT ... ON CONFLICT DO NOTHING``
    followed by ``SELECT ... FOR UPDATE`` so concurrent first writers block
    and serialise on the row: a second replica sees the committed state only
    after the first transaction completes.
    """
    await db.execute(
        pg_insert(IntegrationCatalogState)
        .values(key=key, source={}, state={})
        .on_conflict_do_nothing(index_elements=[IntegrationCatalogState.key])
    )
    stmt = select(IntegrationCatalogState).where(IntegrationCatalogState.key == key)
    if for_update:
        stmt = stmt.with_for_update()
    row = (await db.execute(stmt)).scalar_one()
    return row


__all__ = [
    "CATALOG_ENTRY_VERSION_NAMESPACE",
    "DEFAULT_CATALOG_STATE_KEY",
    "CatalogEntryVersion",
    "IntegrationCatalogState",
    "catalog_entry_version_id",
    "load_or_create_catalog_state",
]
