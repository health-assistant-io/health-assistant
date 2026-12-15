"""Content-addressed persona media bytes through the family object-storage seam.

Persona avatars and tag logos are stored per tenant as content-addressed
objects (full canonical re-encoded bytes + a small thumbnail). The database
keeps the metadata and the object keys; the bytes live behind the same
configured backend as documents (``local`` on the uploads volume, ``s3`` /
``azure_blob`` under a cloud profile). That gives backups and erasure one
storage path and no public bucket URL.

Key shape: ``tenants/<tenant>/persona-media/sha256/<aa>/<bb>/<sha>`` (full)
and ``.../<sha>/thumb-<kind>`` (thumbnail). The tenant and digest are opaque
database values, never user filenames.
"""

from __future__ import annotations

from uuid import UUID

from .bootstrap import current_store
from .object_storage import (
    ObjectInfo,
    ObjectStore,
    content_key,
    join_key,
)


def persona_media_key(
    tenant_id: UUID | str,
    asset_id: str,
    *,
    thumb: bool = False,
    kind: str | None = None,
) -> str:
    if not thumb:
        return join_key("tenants", str(tenant_id), "persona-media", content_key(asset_id))
    return join_key(
        "tenants",
        str(tenant_id),
        "persona-media",
        "thumbs",
        content_key(asset_id),
        kind or "asset",
    )


def persona_media_prefix(tenant_id: UUID | str) -> str:
    return join_key("tenants", str(tenant_id), "persona-media")


class PersonaMediaStorage:
    """Small synchronous facade over the configured object store."""

    def __init__(self, store: ObjectStore | None = None) -> None:
        self._store = store

    @property
    def store(self) -> ObjectStore:
        return self._store if self._store is not None else current_store()

    def put(self, key: str, data: bytes, *, content_type: str) -> ObjectInfo:
        return self.store.put(key, data, content_type=content_type)

    def get(self, key: str) -> bytes | None:
        return self.store.get(key)

    def delete(self, key: str) -> bool:
        return self.store.delete(key)

    def exists(self, key: str) -> bool:
        return self.store.stat(key) is not None

    def purge_prefix(self, prefix: str) -> int:
        removed = 0
        for info in list(self.store.list(prefix)):
            if self.store.delete(info.key):
                removed += 1
        return removed
