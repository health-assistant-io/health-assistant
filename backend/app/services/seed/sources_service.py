"""The seed source service — registration, sync, upload, approval lifecycle
and the apply/adopt/retire doors (ADR 0056 Phases 3-4, program Phase 10A).

The API layer projects rows; everything stateful lives here:

* **Registration** — a source is one origin: ``kind``
  (``default|file|git|registry``; ``default`` is image-backed, system-only,
  priority 0; the retired ``bundled`` kind cannot be created),
  an https ``uri`` (git/registry), a pinned ``ref_spec``/``subpath`` (git),
  the precedence ``priority`` inside the scope's band (system 0-199,
  tenant 200-999) and the scope-tenant coherence the table's CHECK
  enforces. ``operator_import`` is a SYSTEM_ADMIN-only, system-scope
  ``file``/``git`` waiver of the public pack-licence allowlist (plan 80
  §9.1); it is threaded through every revalidation. ``auth_secret_ref``
  names a secret SLOT; the slot resolves at fetch time and the value never
  persists.
* **Sync** — the transport fetches (startup never does), the pack parses
  through the same contract as every other lane, and the **manifest is
  pinned to the source row at registration**: the first pack registered for
  a source adopts its declared ``priority`` onto the source row, while a
  later pack whose ``priority`` differs is a typed ``PRIORITY_MISMATCH`` —
  the planner/applier later trust the source row's values alone (program
  Phase 10 item 5). A manifest whose ``scope`` disagrees with the source row
  is always a typed ``SCOPE_MISMATCH``. Errors are recorded in
  ``last_error``. A ``default`` source reads the image-baked bundle
  instead (no network). A digest already registered (``UNIQUE(source_id,
  digest)``) is "nothing new"; a new digest lands as a **pending** version
  with the fetch's pins (commit sha / etag). Failures keep every pin and
  land in ``last_check_at``/``last_error``.
* **Upload** — a ``file`` source's content door: a pack zip (guarded
  entries) or a single item-file JSON (wrapped into a manifest carrying the
  source's scope/priority) → parsed → digest → pending version. Uploads
  persist their pack content in the content-addressed cache so plan/apply
  never need the network.
* **Lifecycle** — ``pending → approved/rejected``, ``approved → revoked``,
  digest-bound. Approval flips the status only (the pointer advances on a
  successful apply — a failed apply never moves it). Revocation re-applies
  the previous approved version (the applier's retirement-restore flips
  what the revoked version had retired back to ``active``) or leaves the
  source pointer-less. The retired ``bundled`` lane refuses
  approve/revoke; a ``default`` version uses the normal lane.
* **Apply** — approval-checked (``VERSION_NOT_APPROVED`` otherwise), under
  the applier's advisory locks; ``plan`` is the read-only
  :meth:`SeedPackApplier.plan_only` run. The explicit re-apply door for a
  PARTIAL apply is the same apply endpoint.
* **Adopt** — "update available" made explicit: clearing ``user_modified``
  on the current version's provenance rows and re-applying lets the pack
  content finally win (ADR 0056 assumption 5). Optionally scoped to one
  ``seed_key``.
* **Retire** — a source leaves: its items are retired (provenance
  ``retired``, concept rows ``status=retired``) only where no other active
  approved source still provides them; rows are never deleted. The action
  is recorded as run items of a dedicated apply-mode run (the durable
  history), and the source is disabled.
* **Audit** — every mutation writes an ``AuditEvent`` on the caller's
  transaction (fail-closed), with ``tenant_id`` from the source (system
  lane: NULL).

Every function takes the caller's session and never commits — the endpoint
(or the sync task) owns the transaction, matching the repo's transaction
law.
"""

from __future__ import annotations

import io
import json
import logging
import uuid
import zipfile
from datetime import UTC, datetime
from functools import partial
from typing import Any

import anyio
from nx_auth.secrets import redact_secret
from sqlalchemy import func, select, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.seed_pack.items import ParsedPack
from app.core.seed_pack.manifest import (
    SYSTEM_PRIORITY_MAX,
    TENANT_PRIORITY_MIN,
    parse_pack,
)
from app.models.enums import (
    SeedItemAction,
    SeedItemState,
    SeedRunMode,
    SeedRunStatus,
    SeedSourceKind,
    SeedSourceScope,
    SeedVersionStatus,
)
from app.models.seed_source_model import (
    SeedDeferredRef,
    SeedDeferredStatus,
    SeedImportRun,
    SeedImportRunItem,
    SeedItemProvenance,
    SeedSource,
    SeedSourceVersion,
)
from app.models.user_model import Role
from app.services.audit.audit_service import log_audit_action
from app.services.seed import transport
from app.services.seed.applier import PackApplication, SeedApplyError, SeedPackApplier
from app.services.seed.default_source import DEFAULT_SOURCE_URI
from app.services.seed.secrets import resolve_secret_slot
from app.services.seed.transport import SeedTransportError

logger = logging.getLogger(__name__)

APPLY_ACTIONS = (
    SeedItemAction.CREATE,
    SeedItemAction.UPDATE,
    SeedItemAction.NOOP,
    SeedItemAction.OVERRIDE,
)


class SeedSourceError(RuntimeError):
    """A typed seed-source refusal (nothing was written; the API maps
    ``code`` onto HTTP status + a typed detail object)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def pack_validation_options(source: SeedSource) -> dict[str, bool]:
    """The validator keywords a source's own facts imply.

    A pack accepted at sync or upload must still be accepted when the cache
    and apply lanes revalidate it; routing every call through this helper
    keeps a new call site from silently dropping ``operator_import``.
    """
    return {"operator_import": bool(getattr(source, "operator_import", False))}


def _sync_lock_key(source_id: uuid.UUID) -> int:
    import hashlib

    digest = hashlib.sha256(f"seed-sync:{source_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFF_FFFF_FFFF_FFFF


def _apply_lane_lock_keys(source: SeedSource) -> list[int]:
    """The advisory-lock keys of the **apply** lane for one source (the same
    keys a concurrent apply of this source holds): one global key for the
    system lane, the per-source key for a tenant overlay. A mutation that
    rewrites applied rows (retire) must hold them, or it could interleave
    with a live apply."""
    from app.services.seed.applier import _lock_key

    if source.scope is not None and source.scope.value == "tenant":
        return [_lock_key("tenant", str(source.id))]
    return [_lock_key("system")]


# -- content cache (pack bytes, content-addressed per source+digest) --------


def _cache_path(source_id: uuid.UUID, digest: str) -> Any:
    """The fallback local location (dual-read only; new packs are objects)."""
    from pathlib import Path

    return Path(get_settings().HA_UPLOAD_DIR) / "seed-packs" / str(source_id) / f"{digest}.zip"


def _digest_is_safe(digest: str) -> bool:
    return len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest)


def store_pack_cache(
    source_id: uuid.UUID,
    digest: str,
    manifest: dict,
    files: dict[str, bytes],
    notices: dict[str, bytes] | None = None,
) -> None:
    """Persist a version's pack content (one stored object, content-addressed).

    The cache is what plan/apply read — startup and applies never fetch; a
    missing cache entry is re-fetched once (and re-verified against the
    digest) instead of making apply impossible after a cache wipe. The key is
    ``tenants/system/seed-packs/<source>/<digest>.zip``; the digest check at
    read time is unchanged.

    Manifest-pinned ``notices[]`` (``NOTICE``, ``THIRD-PARTY-NOTICES``, …)
    are written alongside the item files so an approved pack with attribution
    can be applied offline. Callers that already carry the notice bytes pass
    them in ``notices``; bytes that arrive in ``files`` are accepted too.
    Every notice is digest-checked before it is cached — a mismatched notice
    is a typed refusal, never stored.
    """
    if not _digest_is_safe(digest):
        raise SeedSourceError("INVALID_DIGEST", "version digest is not a sha256 hex string")
    from app.core.seed_pack.manifest import content_digest
    from app.storage.artifacts import ArtifactStorage, seed_pack_key

    pinned_notices = {
        entry["path"]: entry["sha256"]
        for entry in manifest.get("notices", []) or []
        if isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and isinstance(entry.get("sha256"), str)
    }
    resolved_notices: dict[str, bytes] = {}
    for path, raw in (notices or {}).items():
        if path in pinned_notices:
            resolved_notices[path] = raw
    for path in pinned_notices:
        if path not in resolved_notices and path in files:
            resolved_notices[path] = files[path]
    for path, raw in resolved_notices.items():
        if content_digest(raw) != pinned_notices[path]:
            raise SeedSourceError(
                "NOTICE_INVALID", f"notice {path!r} does not match the manifest sha256"
            )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("manifest.json", _canonical_json(manifest))
        for name in sorted(files):
            if name in pinned_notices:
                continue
            zf.writestr(name, files[name])
        for name in sorted(resolved_notices):
            zf.writestr(name, resolved_notices[name])
    ArtifactStorage().put_bytes(
        seed_pack_key(source_id, digest),
        buffer.getvalue(),
        content_type="application/zip",
    )


def read_pack_cache(source_id: uuid.UUID, digest: str) -> bytes | None:
    """The cached pack zip bytes, or ``None`` (caller re-fetches)."""
    if not _digest_is_safe(digest):
        return None
    from app.storage.artifacts import ArtifactStorage, seed_pack_key

    return ArtifactStorage().read_with_fallback(
        seed_pack_key(source_id, digest), _cache_path(source_id, digest)
    )


def _canonical_json(manifest: dict) -> str:
    import json

    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# -- actor-scoped row access (hidden 404 cross-tenant) -----------------------


def _is_system_admin(actor) -> bool:
    return actor is not None and getattr(actor, "role", None) == Role.SYSTEM_ADMIN


DEFAULT_TENANT_SOURCE_LIMIT = 20
"""Overlay sources one tenant may register (``HA_SEED_TENANT_SOURCE_LIMIT``)."""

DEFAULT_SYNC_MIN_INTERVAL_SECONDS = 60
"""Seconds between tenant syncs (``HA_SEED_SYNC_MIN_INTERVAL_SECONDS``)."""


def _setting_int(name: str, default: int) -> int:
    """A positive integer setting, falling back to the coded default."""
    value = getattr(get_settings(), name, None)
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        return default
    return parsed


async def _tenant_source_limit_reached(session: AsyncSession, tenant_id: uuid.UUID) -> bool:
    """Whether the tenant already owns the configured number of enabled overlays."""
    limit = _setting_int("HA_SEED_TENANT_SOURCE_LIMIT", DEFAULT_TENANT_SOURCE_LIMIT)
    if limit <= 0:
        return False
    try:
        tenant_uuid = tenant_id if isinstance(tenant_id, uuid.UUID) else uuid.UUID(str(tenant_id))
    except (TypeError, ValueError):
        return False
    count = (
        await session.execute(
            select(func.count())
            .select_from(SeedSource)
            .where(
                SeedSource.scope == SeedSourceScope.TENANT,
                SeedSource.tenant_id == tenant_uuid,
                SeedSource.enabled.is_(True),
            )
        )
    ).scalar_one()
    return int(count) >= limit


def _sync_throttle_remaining(source: SeedSource) -> int:
    """Seconds until another tenant sync is allowed (0 = allowed now)."""
    if source.last_check_at is None:
        return 0
    interval = _setting_int("HA_SEED_SYNC_MIN_INTERVAL_SECONDS", DEFAULT_SYNC_MIN_INTERVAL_SECONDS)
    if interval <= 0:
        return 0
    elapsed = (datetime.now(UTC) - source.last_check_at).total_seconds()
    return max(0, int(interval - elapsed))


async def get_source_for_actor(session: AsyncSession, source_id: str, actor) -> SeedSource:
    """The source row, or ``SOURCE_NOT_FOUND`` — a cross-tenant id is a 404,
    never a 403 (the row's existence is not disclosed)."""
    try:
        pk = uuid.UUID(str(source_id))
    except ValueError as exc:
        raise SeedSourceError("SOURCE_NOT_FOUND", "no such source") from exc
    source = await session.get(SeedSource, pk)
    if source is None:
        raise SeedSourceError("SOURCE_NOT_FOUND", "no such source")
    if not _is_system_admin(actor) and (
        source.scope is None
        or source.scope is not SeedSourceScope.TENANT
        or str(source.tenant_id) != str(getattr(actor, "tenant_id", None))
    ):
        raise SeedSourceError("SOURCE_NOT_FOUND", "no such source")
    return source


async def get_version_for_actor(session: AsyncSession, version_id: str, actor) -> SeedSourceVersion:
    """The version row (through its source's actor scoping), or ``SOURCE_NOT_FOUND``."""
    try:
        pk = uuid.UUID(str(version_id))
    except ValueError as exc:
        raise SeedSourceError("SOURCE_NOT_FOUND", "no such version") from exc
    version = await session.get(SeedSourceVersion, pk)
    if version is None:
        raise SeedSourceError("SOURCE_NOT_FOUND", "no such version")
    await get_source_for_actor(session, str(version.source_id), actor)
    return version


# -- registration ------------------------------------------------------------


async def create_source(
    session: AsyncSession,
    *,
    kind: str,
    priority: int,
    scope: str,
    actor,
    uri: str | None = None,
    ref_spec: str | None = None,
    subpath: str | None = None,
    auth_secret_ref: str | None = None,
    tenant_id: uuid.UUID | None = None,
    operator_import: bool = False,
) -> SeedSource:
    """Register one source (validated; the row is flushed, not committed).

    ``operator_import`` waives the public pack-licence allowlist for this
    source only (plan 80 §9.1). It is a SYSTEM_ADMIN, system-scope fact for a
    ``file`` or ``git`` source: a tenant admin, the ``default`` lane or any
    other kind that sets it is refused with ``FORBIDDEN_OPERATOR_IMPORT``.
    """
    try:
        source_kind = SeedSourceKind(kind)
    except ValueError as exc:
        raise SeedSourceError(
            "INVALID_KIND",
            f"kind {kind!r} is not one of file|git|registry|default (bundled is retired)",
        ) from exc
    if source_kind is SeedSourceKind.BUNDLED:
        raise SeedSourceError("INVALID_KIND", "the bundled lane is retired and cannot be created")
    try:
        source_scope = SeedSourceScope(scope)
    except ValueError as exc:
        raise SeedSourceError("INVALID_SCOPE", f"scope {scope!r} is not system|tenant") from exc

    if operator_import:
        if not _is_system_admin(actor):
            raise SeedSourceError(
                "FORBIDDEN_OPERATOR_IMPORT", "operator import is SYSTEM_ADMIN-only"
            )
        if source_scope is not SeedSourceScope.SYSTEM:
            raise SeedSourceError(
                "FORBIDDEN_OPERATOR_IMPORT", "operator import is system-scope only"
            )
        if source_kind not in (SeedSourceKind.FILE, SeedSourceKind.GIT):
            raise SeedSourceError(
                "FORBIDDEN_OPERATOR_IMPORT",
                "operator import is only available for file or git sources",
            )

    if not _is_system_admin(actor):
        if source_scope is not SeedSourceScope.TENANT:
            raise SeedSourceError(
                "FORBIDDEN_SCOPE", "only a SYSTEM_ADMIN registers system-scope sources"
            )
        tenant_id = getattr(actor, "tenant_id", None)
        if tenant_id is None:
            raise SeedSourceError("FORBIDDEN_SCOPE", "the caller has no tenant to scope into")
        if (auth_secret_ref or "").strip():
            raise SeedSourceError(
                "FORBIDDEN_SECRET_SLOT",
                "tenant overlays must fetch public packs; auth_secret_ref names a "
                "deployment secret slot a tenant ADMIN may not bind",
            )
    elif source_scope is SeedSourceScope.TENANT:
        if tenant_id is None:
            raise SeedSourceError(
                "INVALID_SCOPE", "a tenant-scope source requires the tenant it overlays"
            )
    else:
        tenant_id = None

    if not isinstance(priority, int) or isinstance(priority, bool):
        raise SeedSourceError("INVALID_PRIORITY", f"priority {priority!r} is not an integer")
    if source_scope is SeedSourceScope.SYSTEM:
        if not 0 <= priority <= SYSTEM_PRIORITY_MAX:
            raise SeedSourceError(
                "INVALID_PRIORITY",
                f"system sources use 0-{SYSTEM_PRIORITY_MAX} (default pins 0); got {priority}",
            )
    elif not TENANT_PRIORITY_MIN <= priority <= 999:
        raise SeedSourceError(
            "INVALID_PRIORITY",
            f"tenant overlays use {TENANT_PRIORITY_MIN}-999; got {priority}",
        )

    if source_scope is SeedSourceScope.TENANT and await _tenant_source_limit_reached(
        session, tenant_id
    ):
        limit = _setting_int("HA_SEED_TENANT_SOURCE_LIMIT", DEFAULT_TENANT_SOURCE_LIMIT)
        raise SeedSourceError(
            "TENANT_SOURCE_LIMIT",
            f"tenant overlays are capped at {limit} sources "
            "(HA_SEED_TENANT_SOURCE_LIMIT); disable or retire one first",
        )

    if source_kind is SeedSourceKind.DEFAULT:
        if source_scope is not SeedSourceScope.SYSTEM:
            raise SeedSourceError("INVALID_SCOPE", "the default source is system-only")
        if priority != 0:
            raise SeedSourceError("INVALID_PRIORITY", "the default source pins priority 0")
        uri = DEFAULT_SOURCE_URI
    elif source_kind is SeedSourceKind.GIT or source_kind is SeedSourceKind.REGISTRY:
        uri = transport.validate_https_url(uri, purpose="uri")
    else:
        uri = (uri or "").strip() or f"upload://{source_scope.value}/{uuid.uuid4().hex[:12]}"
    ref_spec = transport.validate_git_ref(ref_spec) if source_kind is SeedSourceKind.GIT else None
    subpath = transport.validate_subpath(subpath) if source_kind is SeedSourceKind.GIT else None

    source = SeedSource(
        kind=source_kind,
        uri=uri,
        ref_spec=ref_spec,
        subpath=subpath,
        priority=priority,
        scope=source_scope,
        tenant_id=tenant_id,
        auth_secret_ref=(auth_secret_ref or "").strip() or None,
        enabled=True,
        operator_import=bool(operator_import),
    )
    session.add(source)
    await session.flush()
    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None),
        action="seed.source.create",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="ok",
        new_value={
            "kind": source.kind.value,
            "scope": source.scope.value,
            "priority": source.priority,
            "operator_import": bool(source.operator_import),
            "auth_secret_ref": source.auth_secret_ref,
        },
        required=True,
        session=session,
    )
    return source


# -- sync (the fetch + register door; startup never calls this) --------------


async def sync_source(
    session: AsyncSession, source: SeedSource, *, actor=None, force: bool = False
) -> dict:
    """Fetch the source's current pack and register a new digest as pending.

    Returns a summary dict (``status`` in ``registered|up_to_date``, the
    version views, a ``note`` for upload-driven file sources). Transport or
    validation failures record ``last_error`` (redacted, capped) and
    re-raise — every pin stays, nothing is written.

    A tenant-scope source carries the fetch throttle: a sync inside
    ``HA_SEED_SYNC_MIN_INTERVAL_SECONDS`` of its ``last_check_at`` is a typed
    ``THROTTLED`` (the seconds to wait in the message) unless ``force``.
    """
    if source.kind is SeedSourceKind.BUNDLED:
        raise SeedSourceError(
            "BUNDLED_IMMUTABLE", "the bundled lane is retired; use the default source"
        )
    if source.kind is SeedSourceKind.DEFAULT:
        return await _sync_default_source(session, source, actor=actor)
    if source.kind is SeedSourceKind.FILE:
        source.last_check_at = datetime.now(UTC)
        source.last_error = None
        return {
            "status": "up_to_date",
            "note": "file sources receive packs through upload",
            "versions": [],
        }
    if (
        source.scope is SeedSourceScope.TENANT
        and source.auth_secret_ref
        and not _is_system_admin(actor)
    ):
        message = (
            f"secret slot {source.auth_secret_ref!r} is bound to a tenant overlay; "
            "tenant overlays must fetch public packs — fetch refused"
        )
        source.last_check_at = datetime.now(UTC)
        source.last_error = message
        raise SeedSourceError("FORBIDDEN_SECRET_SLOT", message)
    if source.scope is SeedSourceScope.TENANT and not force:
        remaining = _sync_throttle_remaining(source)
        if remaining > 0:
            raise SeedSourceError(
                "THROTTLED",
                f"this source was synced too recently; try again in {remaining} second(s)",
            )

    await session.execute(
        text("SELECT pg_advisory_xact_lock(:k)"), {"k": _sync_lock_key(source.id)}
    )
    token = None
    if source.auth_secret_ref:
        token = resolve_secret_slot(source.auth_secret_ref)
        if token is None:
            message = (
                f"secret slot {source.auth_secret_ref!r} did not resolve "
                "(keyring/env fallback empty) — fetch refused"
            )
            source.last_check_at = datetime.now(UTC)
            source.last_error = message
            raise SeedSourceError("SECRET_MISSING", message)

    if_none_match = await _latest_etag(session, source)
    try:
        fetched = await transport.fetch_pack(source, token=token, if_none_match=if_none_match)
    except SeedTransportError as exc:
        source.last_check_at = datetime.now(UTC)
        source.last_error = redact_secret(str(exc), token)
        raise
    source.last_check_at = datetime.now(UTC)
    if fetched.is_not_modified:
        source.last_error = None
        return {"status": "up_to_date", "note": "registry answered 304", "versions": []}

    parsed, errors = parse_pack(fetched.manifest, fetched.files, **pack_validation_options(source))
    if errors or parsed is None:
        message = "; ".join(str(error) for error in errors[:5])
        source.last_error = message
        raise SeedSourceError("PACK_INVALID", message)
    try:
        adopted_priority = await _check_manifest_coherence(session, source, parsed.manifest)
    except SeedSourceError as exc:
        source.last_error = f"{exc.code}: {str(exc).split(': ', 1)[-1]}"[:500]
        raise
    if adopted_priority is not None:
        source.priority = adopted_priority

    existing = (
        await session.execute(
            select(SeedSourceVersion).where(
                SeedSourceVersion.source_id == source.id,
                SeedSourceVersion.digest == parsed.digest,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        source.last_error = None
        return {
            "status": "up_to_date",
            "note": "digest already registered",
            "versions": [existing.to_dict()],
        }

    version = SeedSourceVersion(
        source_id=source.id,
        digest=parsed.digest,
        commit_sha=fetched.commit_sha,
        etag=fetched.etag,
        manifest=parsed.manifest,
        contract_version=str(parsed.manifest.get("schema_version", "1.0")),
        status=SeedVersionStatus.PENDING,
        reason=f"registered by sync ({source.kind.value})",
    )
    session.add(version)
    await session.flush()
    await anyio.to_thread.run_sync(
        partial(
            store_pack_cache,
            source.id,
            parsed.digest,
            parsed.manifest,
            fetched.files,
            getattr(fetched, "notices", None),
        )
    )
    source.last_error = None
    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None) if actor else None,
        action="seed.source.sync",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="ok",
        new_value={
            "version_id": str(version.id),
            "digest": parsed.digest[:12],
            "commit_sha": fetched.commit_sha,
            "pack_id": parsed.manifest.get("id"),
            "pack_version": parsed.manifest.get("version"),
            **({"priority": adopted_priority} if adopted_priority is not None else {}),
        },
        required=True,
        session=session,
    )
    return {"status": "registered", "versions": [version.to_dict()]}


def _baked_bundle_present() -> bool:
    """Whether the image baked a bundle manifest (not whether it is valid)."""
    from app.core.seed_pack.manifest import MANIFEST_NAME
    from app.services.seed.default_source import bundle_dir

    return (bundle_dir() / MANIFEST_NAME).is_file()


async def _load_baked_pack_typed():
    """Read the baked pack off the event loop; corruption is a typed refusal.

    Absence is checked with :func:`_baked_bundle_present` by the caller so an
    absent bundle keeps its ``PACK_NOT_FOUND`` meaning; a present-but-corrupt
    bundle raises ``PACK_INVALID`` instead of being mistaken for absent.
    """
    from app.core.seed_pack.bundled import SeedPackInvalid
    from app.services.seed.default_source import load_baked_pack

    try:
        return await anyio.to_thread.run_sync(load_baked_pack)
    except (SeedPackInvalid, OSError, ValueError) as exc:
        raise SeedSourceError("PACK_INVALID", f"the baked bundle is invalid: {exc}"[:400]) from exc


async def _sync_default_source(session: AsyncSession, source: SeedSource, *, actor=None) -> dict:
    """Register the image-baked pack's derived digest as ``pending`` (no network).

    The bundle was lock-verified at image build; sync only re-validates it
    through the pack contract. A digest already registered is ``up_to_date``.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:k)"), {"k": _sync_lock_key(source.id)}
    )
    source.last_check_at = datetime.now(UTC)
    if not _baked_bundle_present():
        message = (
            "PACK_NOT_FOUND: the image-baked default catalog is not available "
            "(the P1.8 baseline lock is not published yet)"
        )
        source.last_error = message
        raise SeedSourceError("PACK_NOT_FOUND", message)
    parsed = await _load_baked_pack_typed()
    try:
        await _check_manifest_coherence(session, source, parsed.manifest)
    except SeedSourceError as exc:
        source.last_error = f"{exc.code}: {str(exc).split(': ', 1)[-1]}"[:500]
        raise
    existing = (
        await session.execute(
            select(SeedSourceVersion).where(
                SeedSourceVersion.source_id == source.id,
                SeedSourceVersion.digest == parsed.digest,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        source.last_error = None
        return {
            "status": "up_to_date",
            "note": "baked bundle digest already registered",
            "versions": [existing.to_dict()],
        }
    version = SeedSourceVersion(
        source_id=source.id,
        digest=parsed.digest,
        manifest=parsed.manifest,
        contract_version=str(parsed.manifest.get("schema_version", "1.0")),
        status=SeedVersionStatus.PENDING,
        reason="registered by sync (default image bundle)",
    )
    session.add(version)
    await session.flush()
    source.last_error = None
    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None) if actor else None,
        action="seed.source.sync",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="ok",
        new_value={
            "version_id": str(version.id),
            "digest": parsed.digest[:12],
            "commit_sha": None,
            "pack_id": parsed.manifest.get("id"),
            "pack_version": parsed.manifest.get("version"),
        },
        required=True,
        session=session,
    )
    return {"status": "registered", "versions": [version.to_dict()]}


async def _check_manifest_coherence(
    session: AsyncSession, source: SeedSource, manifest: dict
) -> int | None:
    """The manifest is pinned to the source row at registration (item 5).

    The first pack registered for a source adopts its declared ``priority``
    onto the source row (the wizard cannot know it before fetching); a later
    pack that disagrees is refused, so the precedence the planner/applier
    trust can never drift after approval. Returns the adopted priority when
    the caller should write it onto the row (after the version is stored),
    else ``None``.
    """
    manifest_scope = manifest.get("scope")
    expected_scope = source.scope.value if source.scope else "system"
    if manifest_scope != expected_scope:
        raise SeedSourceError(
            "SCOPE_MISMATCH",
            f"pack declares scope {manifest_scope!r} but the source row is {expected_scope!r} "
            "— register a source matching the pack (or fix the pack manifest)",
        )
    manifest_priority = manifest.get("priority")
    if source.kind is SeedSourceKind.DEFAULT and manifest_priority != 0:
        raise SeedSourceError(
            "PRIORITY_MISMATCH",
            f"the default source requires priority 0; pack declares {manifest_priority!r}",
        )
    if manifest_priority == source.priority:
        return None
    first_pack = (
        await session.execute(
            select(SeedSourceVersion.id).where(SeedSourceVersion.source_id == source.id).limit(1)
        )
    ).first() is None
    if (
        first_pack
        and isinstance(manifest_priority, int)
        and not isinstance(manifest_priority, bool)
    ):
        if source.scope is SeedSourceScope.SYSTEM and 0 <= manifest_priority <= SYSTEM_PRIORITY_MAX:
            return manifest_priority
        if (
            source.scope is SeedSourceScope.TENANT
            and TENANT_PRIORITY_MIN <= manifest_priority <= 999
        ):
            return manifest_priority
    if first_pack:
        raise SeedSourceError(
            "PRIORITY_MISMATCH",
            f"pack declares an invalid priority {manifest_priority!r} for a "
            f"{expected_scope} source",
        )
    raise SeedSourceError(
        "PRIORITY_MISMATCH",
        f"pack declares priority {manifest_priority!r} but this source is pinned to "
        f"priority {source.priority} by its first registered pack",
    )


async def _latest_etag(session: AsyncSession, source: SeedSource) -> str | None:
    """The newest version's etag (the conditional-GET handle)."""
    row = (
        await session.execute(
            select(SeedSourceVersion.etag)
            .where(SeedSourceVersion.source_id == source.id, SeedSourceVersion.etag.is_not(None))
            .order_by(SeedSourceVersion.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return row


# -- update discovery + pin (plan 80 P2.6) -----------------------------------


async def _current_version(session: AsyncSession, source: SeedSource) -> SeedSourceVersion | None:
    """The applied/current version row, or ``None``."""
    if source.current_version_id is None:
        return None
    return await session.get(SeedSourceVersion, source.current_version_id)


def _source_token(source: SeedSource) -> str | None:
    """Resolve the source's secret slot (``None`` when unset)."""
    if not source.auth_secret_ref:
        return None
    return resolve_secret_slot(source.auth_secret_ref)


async def check_updates(session: AsyncSession, source: SeedSource, *, actor) -> dict:
    """List newer official tags + their per-tag index digests (SYSTEM_ADMIN).

    Discovery only: it fetches tag refs and each candidate tag's
    ``seed-repo.json``; it never fetches a pack, never mutates the source pins
    (except the informational ``last_check_at``/``last_error``) and never runs
    at boot. The caller must be a SYSTEM_ADMIN — a tenant sees the same hidden
    404 as any out-of-scope source.
    """
    from app.services.seed import discovery, official_index
    from app.services.seed.transport import SeedTransportError

    if not _is_system_admin(actor):
        raise SeedSourceError("SOURCE_NOT_FOUND", "no such source")
    if source.kind is not SeedSourceKind.GIT:
        raise SeedSourceError("INVALID_KIND", "update discovery is available for git sources only")
    token = _source_token(source)
    if source.auth_secret_ref and token is None:
        message = f"secret slot {source.auth_secret_ref!r} did not resolve — update check refused"
        source.last_check_at = datetime.now(UTC)
        source.last_error = message
        raise SeedSourceError("SECRET_MISSING", message)

    source.last_check_at = datetime.now(UTC)
    try:
        raw_tags = await transport.ls_remote_tags(source.uri, token=token)
    except SeedTransportError as exc:
        source.last_error = redact_secret(str(exc), token)
        raise
    tags = discovery.release_tags(raw_tags)
    eligible = discovery.select_candidates(
        tags, current_ref=source.ref_spec, limit=discovery.MAX_TAG_LIST
    )
    candidates = eligible[: discovery.MAX_CANDIDATES]
    truncated = len(eligible) > len(candidates)

    current = await _current_version(session, source)
    current_pack = _pack_summary(current.manifest if current else None)
    current_version = current_pack.get("pack_version")
    current_digest = current.digest if current else None
    current_pack_id = current_pack.get("pack_id")

    found: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for tag in candidates:
        try:
            data, commit = await transport.fetch_repo_index(source.uri, tag.name, token=token)
            index = official_index.parse_repo_index(json.loads(data))
        except (SeedTransportError, json.JSONDecodeError, official_index.SeedIndexError) as exc:
            errors.append(
                {
                    "tag": tag.name,
                    "code": getattr(exc, "code", "INDEX_INVALID"),
                    "message": str(exc)[:200],
                }
            )
            continue
        pack = discovery.pack_version_for_tag(
            tag,
            index,
            pack_id=current_pack_id,
            subpath=source.subpath,
        )
        if pack is None:
            errors.append(
                {
                    "tag": tag.name,
                    "code": "PACK_NOT_FOUND",
                    "message": "the index has no matching pack",
                }
            )
            continue
        found.append(
            {
                "tag": tag.name,
                "commit": commit,
                "version": pack.get("version"),
                "pack_id": pack.get("id"),
                "pack_path": pack.get("path"),
                "digest": pack["digest"],
                "published_digest": pack["published_digest"],
                "role": pack.get("role", "catalog"),
                "same_version": pack.get("version") == current_version,
                "digest_changed": current_digest is not None and pack["digest"] != current_digest,
            }
        )

    current_entry = next((row for row in found if row["tag"] == source.ref_spec), None)
    digest_drift = bool(
        current_entry and current_entry.get("same_version") and current_entry.get("digest_changed")
    )
    # The current pin's own unchanged index entry is not an update; a
    # same-version/different-digest move (or any changed digest) stays visible.
    found = [
        row
        for row in found
        if not (row["tag"] == source.ref_spec and not row.get("digest_changed"))
    ]
    baseline = await _baked_default_fact()
    await session.refresh(source)
    view = await source_view(session, source)
    behind, reason = _behind_baseline_fact(view, baseline)
    source.last_error = None
    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None),
        action="seed.source.check",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="ok",
        new_value={
            "current_ref": source.ref_spec,
            "tags": len(tags),
            "candidates": len(found),
            "behind_baseline": behind,
            "digest_drift": digest_drift,
            "errors": len(errors),
        },
        required=True,
        session=session,
    )
    return {
        "source_id": str(source.id),
        "uri": source.uri,
        "current_ref": source.ref_spec,
        "current_version": current_version,
        "current_digest": current_digest,
        "baseline": baseline,
        "behind_baseline": behind,
        "behind_baseline_reason": reason,
        "digest_drift": digest_drift,
        "candidates": found,
        "errors": errors,
        "truncated": truncated,
    }


async def pin_source(
    session: AsyncSession,
    source: SeedSource,
    *,
    ref: str,
    digest: str | None = None,
    pack_id: str | None = None,
    actor,
) -> dict:
    """Pin a discovered official tag and register its digest as pending.

    The URL is always the stored source URI (never the request body); the tag
    must be a ``vYYYY.MM.DD[.N]`` release tag. The candidate tag's index is
    read first and the digest shown at pin time is asserted against it; then
    the normal sync registers the pack and the resulting version digest is
    asserted again after normalization (wire -> bare). Any drift rolls the
    transaction back and refuses with ``DIGEST_DRIFT`` — the pin and the
    registration move together or not at all.
    """
    from app.services.seed import discovery, official_index
    from app.services.seed.transport import SeedTransportError

    if not _is_system_admin(actor):
        raise SeedSourceError("SOURCE_NOT_FOUND", "no such source")
    if source.kind is not SeedSourceKind.GIT:
        raise SeedSourceError("INVALID_KIND", "only a git source can be pinned to a tag")
    if discovery.parse_release_tag(ref) is None:
        raise SeedSourceError("REF_INVALID", "pin a vYYYY.MM.DD[.N] release tag")
    transport.validate_git_ref(ref)

    token = _source_token(source)
    if source.auth_secret_ref and token is None:
        raise SeedSourceError(
            "SECRET_MISSING",
            f"secret slot {source.auth_secret_ref!r} did not resolve — pin refused",
        )
    try:
        data, commit = await transport.fetch_repo_index(source.uri, ref, token=token)
        index = official_index.parse_repo_index(json.loads(data))
    except SeedTransportError:
        raise
    except (json.JSONDecodeError, official_index.SeedIndexError) as exc:
        raise SeedSourceError(
            "INDEX_INVALID", f"the candidate tag index is invalid: {exc}"[:300]
        ) from exc

    current = await _current_version(session, source)
    current_pack = _pack_summary(current.manifest if current else None)
    selected = discovery.pack_version_for_tag(
        discovery.parse_release_tag(ref),  # type: ignore[arg-type]
        index,
        pack_id=pack_id or current_pack.get("pack_id"),
        subpath=source.subpath,
    )
    if selected is None:
        raise SeedSourceError("PACK_NOT_FOUND", "the index has no matching pack at this tag")
    expected = selected["digest"]
    if digest is not None:
        try:
            shown = official_index.normalize_digest(digest)
        except official_index.SeedIndexError as exc:
            raise SeedSourceError("INVALID_DIGEST", str(exc)) from exc
        if shown != expected:
            raise SeedSourceError(
                "DIGEST_DRIFT",
                f"the digest shown ({shown[:12]}…) differs from this tag's index "
                f"({expected[:12]}…) — re-check for updates",
            )

    previous_ref = source.ref_spec
    previous_subpath = source.subpath
    source.ref_spec = ref
    if selected.get("path") and source.subpath != selected["path"]:
        source.subpath = selected["path"]
    try:
        result = await sync_source(session, source, actor=actor)
        version = None
        versions = result.get("versions") or []
        if versions:
            version = await session.get(SeedSourceVersion, uuid.UUID(str(versions[0]["id"])))
        if version is not None and version.digest != expected:
            raise SeedSourceError(
                "DIGEST_DRIFT",
                f"the fetched pack hashes to {version.digest[:12]}… but the index shown "
                f"pinned {expected[:12]}… — the tag or its content moved",
            )
    except Exception:
        await session.rollback()
        raise

    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None),
        action="seed.source.pin",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="ok",
        new_value={
            "previous_ref": previous_ref,
            "ref": ref,
            "commit": commit,
            "digest": expected[:12],
            "pack_id": selected.get("id"),
            "pack_version": selected.get("version"),
            "subpath": source.subpath,
            "previous_subpath": previous_subpath,
        },
        required=True,
        session=session,
    )
    await session.refresh(source)
    return {
        "source": await source_view(session, source),
        "sync": result,
        "version": version.to_dict() if version is not None else None,
        "digest": expected,
        "commit": commit,
    }


# -- upload (the file-source content door) -----------------------------------


async def register_upload(
    session: AsyncSession,
    source: SeedSource,
    *,
    content: bytes,
    filename: str,
    actor=None,
    pack_id: str | None = None,
    version_str: str | None = None,
    license_id: str = "CC0-1.0",
) -> SeedSourceVersion:
    """Register one uploaded pack (zip or single item-file JSON) as pending.

    The archive runs the guarded entry rules (``manifest.json`` +
    ``items/**.json`` only; traversal and oversized entries are typed
    refusals) and the single-JSON path wraps the envelope into a manifest
    carrying the source's scope/priority — coherence by construction. The
    parsed digest pins the pending version (re-uploading the same content
    returns the existing row).
    """
    from app.services.seed.transport import build_pack_from_single_json

    if source.kind is not SeedSourceKind.FILE:
        raise SeedSourceError(
            "INVALID_KIND",
            "only file sources accept uploads (git/registry sources sync, "
            "the default source is image-backed)",
        )
    notices: dict[str, bytes] = {}
    adopted_priority: int | None = None
    if zipfile.is_zipfile(io.BytesIO(content)):
        manifest, files, notices = transport.split_archive_with_notices(content)
        parsed, errors = parse_pack(manifest, files, **pack_validation_options(source))
        if errors or parsed is None:
            raise SeedSourceError("PACK_INVALID", "; ".join(str(error) for error in errors[:5]))
        adopted_priority = await _check_manifest_coherence(session, source, manifest)
        if adopted_priority is not None:
            source.priority = adopted_priority
    else:
        if not pack_id:
            pack_id = f"upload-{source.id.hex[:8]}"
        version_str = version_str or await _next_upload_version(session, source)
        manifest, files, parsed, errors = build_pack_from_single_json(
            filename,
            content,
            pack_id=pack_id,
            version=version_str,
            license_id=license_id,
            scope=source.scope.value if source.scope else "system",
            priority=int(source.priority or 0),
            operator_import=bool(getattr(source, "operator_import", False)),
        )
        if errors or parsed is None:
            raise SeedSourceError("PACK_INVALID", "; ".join(str(error) for error in errors[:5]))
    digest = parsed.digest
    existing = (
        await session.execute(
            select(SeedSourceVersion).where(
                SeedSourceVersion.source_id == source.id,
                SeedSourceVersion.digest == digest,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    version = SeedSourceVersion(
        source_id=source.id,
        digest=digest,
        manifest=parsed.manifest,
        contract_version=str(parsed.manifest.get("schema_version", "1.0")),
        status=SeedVersionStatus.PENDING,
        reason=f"uploaded {filename[:120]}",
    )
    session.add(version)
    await session.flush()
    await anyio.to_thread.run_sync(
        partial(store_pack_cache, source.id, digest, parsed.manifest, files, notices)
    )
    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None) if actor else None,
        action="seed.source.upload",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="ok",
        new_value={
            "version_id": str(version.id),
            "digest": digest[:12],
            "filename": filename[:120],
            "pack_id": parsed.manifest.get("id"),
            **({"priority": adopted_priority} if adopted_priority is not None else {}),
        },
        required=True,
        session=session,
    )
    return version


async def _next_upload_version(session: AsyncSession, source: SeedSource) -> str:
    """The next upload version label (``1.0.<count>`` — deterministic, no
    timestamps; digest stability is the pack's own law)."""
    from sqlalchemy import func

    count = (
        await session.execute(
            select(func.count())
            .select_from(SeedSourceVersion)
            .where(SeedSourceVersion.source_id == source.id)
        )
    ).scalar_one()
    return f"1.0.{int(count or 0)}"


# -- pack materialization (cache-first; apply never needs the network) -------


async def pack_for_version(
    session: AsyncSession, source: SeedSource, version: SeedSourceVersion
) -> ParsedPack:
    """The parsed pack of one version — cache first, one re-fetch on a miss.

    Every materialization re-verifies the digest against the version row:
    a cache that does not hash to the pinned digest (or an upstream that
    moved under the same ref) is a typed ``DIGEST_DRIFT`` refusal — the
    approval anchor is the digest, never a file.
    """
    if source.kind is SeedSourceKind.BUNDLED:
        pack = _bundled_pack()
        if pack is None or pack.digest != version.digest:
            raise SeedSourceError(
                "DIGEST_DRIFT",
                "the bundled pack no longer hashes to this version's digest — "
                "sync at boot registers the new digest",
            )
        return pack
    if source.kind is SeedSourceKind.DEFAULT:
        if not _baked_bundle_present():
            raise SeedSourceError(
                "PACK_NOT_FOUND",
                "the image-baked default catalog is not available "
                "(the P1.8 baseline lock is not published yet)",
            )
        pack = await _load_baked_pack_typed()
        if pack.digest != version.digest:
            raise SeedSourceError(
                "DIGEST_DRIFT",
                f"the baked bundle now hashes to {pack.digest[:12]}…, not the pinned "
                f"{version.digest[:12]}… — sync to register the new image bundle",
            )
        return pack
    cached = await anyio.to_thread.run_sync(partial(read_pack_cache, source.id, version.digest))
    if cached is not None:
        parsed = _parse_cached(source, version, cached)
        if parsed is not None:
            return parsed
    token = resolve_secret_slot(source.auth_secret_ref) if source.auth_secret_ref else None
    if source.auth_secret_ref and token is None:
        raise SeedSourceError(
            "SECRET_MISSING",
            f"secret slot {source.auth_secret_ref!r} did not resolve — cannot materialize "
            "the version content (cache is empty)",
        )
    fetched = await transport.fetch_pack(source, token=token)
    if fetched.is_not_modified or not fetched.files:
        raise SeedSourceError("PACK_NOT_FOUND", "the source returned no pack content")
    parsed, errors = parse_pack(fetched.manifest, fetched.files, **pack_validation_options(source))
    if errors or parsed is None:
        raise SeedSourceError("PACK_INVALID", "; ".join(str(error) for error in errors[:5]))
    if parsed.digest != version.digest:
        raise SeedSourceError(
            "DIGEST_DRIFT",
            f"the source now hashes to {parsed.digest[:12]}…, not the pinned "
            f"{version.digest[:12]}… — sync to register the new digest",
        )
    await anyio.to_thread.run_sync(
        partial(
            store_pack_cache,
            source.id,
            version.digest,
            parsed.manifest,
            fetched.files,
            getattr(fetched, "notices", None),
        )
    )
    return parsed


def _bundled_pack() -> ParsedPack | None:
    from app.core.seed_pack.bundled import load_bundled_pack

    try:
        return load_bundled_pack()
    except Exception:
        return None


def _parse_cached(
    source: SeedSource, version: SeedSourceVersion, cached: bytes
) -> ParsedPack | None:
    """Parse the cached zip; ``None`` when the cache is unusable.

    The cache may predate notice persistence, so missing notice bytes are
    tolerated (``require_notices=False``); any notice that *is* present is
    still digest-checked. A cache that cannot be unpacked, fails the pack
    contract, or does not hash to the approved digest is logged at warning
    and returns ``None`` — the caller's typed re-fetch fallback, never a
    silent swallow.
    """
    try:
        manifest, files = transport.split_archive(cached, require_notices=False)
        parsed, errors = parse_pack(manifest, files, **pack_validation_options(source))
    except transport.SeedTransportError as exc:
        logger.warning(
            "seed pack cache unreadable for source %s digest %s: %s",
            getattr(source, "id", "?"),
            str(version.digest)[:12],
            exc,
        )
        return None
    except Exception:
        logger.warning(
            "seed pack cache raised while parsing source %s digest %s",
            getattr(source, "id", "?"),
            str(version.digest)[:12],
            exc_info=True,
        )
        return None
    if errors or parsed is None:
        logger.warning(
            "seed pack cache invalid for source %s digest %s: %s",
            getattr(source, "id", "?"),
            str(version.digest)[:12],
            "; ".join(str(error) for error in errors[:5]) or "no parsed pack",
        )
        return None
    if parsed.digest != version.digest:
        logger.warning(
            "seed pack cache digest mismatch for source %s: cached %s, approved %s",
            getattr(source, "id", "?"),
            parsed.digest[:12],
            str(version.digest)[:12],
        )
        return None
    return parsed


# -- version lifecycle --------------------------------------------------------


async def approve_version(
    session: AsyncSession,
    version: SeedSourceVersion,
    *,
    actor,
    allow_revoked: bool = False,
) -> SeedSourceVersion:
    """``pending → approved`` — the explicit act on the exact digest.

    The pointer moves only on a successful apply; approving never writes
    catalog rows. The bundled lane refuses (auto-approved by definition).
    ``allow_revoked`` re-approves a digest that was revoked (the default
    catalog's reinstall path); the normal callers still refuse it.
    """
    source = await session.get(SeedSource, version.source_id)
    if source is not None and source.kind is SeedSourceKind.BUNDLED:
        raise SeedSourceError(
            "BUNDLED_IMMUTABLE", "bundled versions are auto-approved (trusted lane)"
        )
    allowed = {SeedVersionStatus.PENDING}
    if allow_revoked:
        allowed.add(SeedVersionStatus.REVOKED)
    if version.status not in allowed:
        raise SeedSourceError(
            "VERSION_NOT_PENDING",
            f"version is {version.status.value if version.status else '?'}, not pending",
        )
    previous_status = version.status.value if version.status else None
    if source is not None:
        # The read-only composition pass before the status flip (plan 80
        # §5.12 / P2.9): one active catalog per item type per scope. The pack
        # materialises (cache or baked bundle) without writing catalog rows;
        # dev warns, production refuses with COMPOSITION_CONFLICT.
        from app.services.seed import catalog_admin_service

        pack = await pack_for_version(session, source, version)
        await catalog_admin_service.check_composition(session, source, pack)
    version.status = SeedVersionStatus.APPROVED
    version.approved_by = getattr(actor, "user_id", None)
    version.approved_at = datetime.now(UTC)
    version.reason = None
    await log_audit_action(
        tenant_id=source.tenant_id if source else None,
        user_id=getattr(actor, "user_id", None),
        action="seed.version.approve",
        resource_type="seed_source_version",
        resource_id=version.id,
        outcome="ok",
        old_value={"status": previous_status},  # gate-allow: *, audit diff
        new_value={
            "digest": version.digest[:12],
            "status": "approved",
            "pack_license": (version.manifest or {}).get("license"),
        },
        required=True,
        session=session,
    )
    return version


async def reject_version(
    session: AsyncSession, version: SeedSourceVersion, *, actor, reason: str | None = None
) -> SeedSourceVersion:
    """``pending → rejected`` with the typed problems (or the admin note)."""
    source = await session.get(SeedSource, version.source_id)
    if source is not None and source.kind is SeedSourceKind.BUNDLED:
        raise SeedSourceError("BUNDLED_IMMUTABLE", "bundled versions cannot be rejected")
    if version.status is not SeedVersionStatus.PENDING:
        raise SeedSourceError(
            "VERSION_NOT_PENDING",
            f"version is {version.status.value if version.status else '?'}, not pending",
        )
    version.status = SeedVersionStatus.REJECTED
    version.reason = (reason or "rejected by admin")[:500]
    await log_audit_action(
        tenant_id=source.tenant_id if source else None,
        user_id=getattr(actor, "user_id", None),
        action="seed.version.reject",
        resource_type="seed_source_version",
        resource_id=version.id,
        outcome="ok",
        new_value={"digest": version.digest[:12], "status": "rejected", "reason": version.reason},
        required=True,
        session=session,
    )
    return version


async def revoke_version(session: AsyncSession, version: SeedSourceVersion, *, actor) -> dict:
    """``approved → revoked`` — and the rollback: the previous approved
    version re-applies (restoring the items this version retired).

    The predecessor is materialised and re-applied **before** the status
    flip: a failed restore leaves the version approved and the pointer put,
    surfaced as a typed ``REVOKE_APPLY_FAILED``. With no previous approved
    version the source is left pointer-less (``current_version_id`` NULL —
    the FK's ``SET NULL`` shape). The bundled lane refuses (its rollback is
    the previous bundled digest at boot).
    """
    source = await session.get(SeedSource, version.source_id)
    if source is not None and source.kind is SeedSourceKind.BUNDLED:
        raise SeedSourceError(
            "BUNDLED_IMMUTABLE", "bundled versions cannot be revoked (trusted lane)"
        )
    if version.status is not SeedVersionStatus.APPROVED:
        raise SeedSourceError(
            "VERSION_NOT_APPROVED",
            f"version is {version.status.value if version.status else '?'}, not approved",
        )
    await session.refresh(source)
    was_current = source is not None and source.current_version_id == version.id
    restored: str | None = None
    if was_current and source is not None:
        previous = await _previous_approved_version(session, source, exclude=version.id)
        if previous is not None:
            pack = await pack_for_version(session, source, previous)
            try:
                await SeedPackApplier().apply(
                    [PackApplication(source=source, version=previous, pack=pack)]
                )
            except SeedApplyError as exc:
                raise SeedSourceError(
                    "REVOKE_APPLY_FAILED",
                    "the previous version could not be re-applied; the version stays "
                    f"approved and the source is unchanged. Cause: {exc}",
                ) from exc
            restored = str(previous.id)
        else:
            source.current_version_id = None
    version.status = SeedVersionStatus.REVOKED
    await session.flush()
    await session.refresh(version)
    await log_audit_action(
        tenant_id=source.tenant_id if source else None,
        user_id=getattr(actor, "user_id", None),
        action="seed.version.revoke",
        resource_type="seed_source_version",
        resource_id=version.id,
        outcome="ok",
        old_value={"status": "approved", "was_current": was_current},  # gate-allow: *, audit diff
        new_value={
            "digest": version.digest[:12],
            "status": "revoked",
            "restored_version_id": restored,
        },
        required=True,
        session=session,
    )
    return {"version": version.to_dict(), "restored_version_id": restored}


async def _previous_approved_version(
    session: AsyncSession, source: SeedSource, *, exclude: uuid.UUID
) -> SeedSourceVersion | None:
    """The most recently approved remaining version (the revocation's
    rollback target — the one that re-applies and restores)."""
    return (
        await session.execute(
            select(SeedSourceVersion)
            .where(
                SeedSourceVersion.source_id == source.id,
                SeedSourceVersion.id != exclude,
                SeedSourceVersion.status == SeedVersionStatus.APPROVED,
            )
            .order_by(
                SeedSourceVersion.approved_at.desc().nulls_last(),
                SeedSourceVersion.created_at.desc(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()


# -- plan / apply ------------------------------------------------------------


async def plan_version(
    session: AsyncSession, source: SeedSource, version: SeedSourceVersion
) -> Any:
    """The read-only plan run (the preview): stores a plan-mode run, writes
    nothing else. Pending versions plan too — the preview precedes approval."""
    pack = await pack_for_version(session, source, version)
    return await SeedPackApplier().plan_only(
        PackApplication(source=source, version=version, pack=pack)
    )


async def apply_version(
    session: AsyncSession, source: SeedSource, version: SeedSourceVersion, *, actor=None
) -> Any:
    """The real apply — approval-checked, under the applier's locks.

    The run's final status (``ok|partial|failed|conflicted``) is the
    surfaced answer; the applier audits the pointer advance itself. This is
    also the explicit re-apply door: re-running a version whose last apply
    was PARTIAL retries exactly the failed items (their plan entries are
    the only ones that still write).
    """
    if version.status is not SeedVersionStatus.APPROVED:
        raise SeedSourceError(
            "VERSION_NOT_APPROVED",
            f"version is {version.status.value if version.status else '?'}, not approved — "
            "approve the digest before applying",
        )
    pack = await pack_for_version(session, source, version)
    return await SeedPackApplier().apply(
        [PackApplication(source=source, version=version, pack=pack)]
    )


async def install_default(
    session: AsyncSession,
    *,
    actor,
    apply: bool = True,
    version_id: str | None = None,
    digest: str | None = None,
) -> dict:
    """Install the image-baked default catalog through the normal lane.

    ``apply=False`` is the preview the Sources UI and setup wizard use first:
    the baked pack's digest is registered as a pending version (no network),
    the same read-only :func:`plan_version` run the plan endpoint serves is
    computed, and nothing is approved or applied. The result carries the
    ``plan`` document plus the target ``version``/``source`` views so the UI
    can show the stage/item counts and then re-call with the exact pins.

    ``apply=True`` is the install (the CLI and a bodyless API call default to
    it): ensure the ``default`` source, sync the baked bundle, approve that
    exact digest and apply it. A supplied ``version_id``/``digest`` that no
    longer matches the chosen version is a typed
    ``VERSION_MISMATCH``/``DIGEST_DRIFT`` — the baked pack changed between
    the preview and the apply, so the admin is asked to preview again rather
    than silently installing a different pack. The baked bundle is
    *available*, never applied by boot; an absent bundle (P1.8 lock not
    published) is a typed ``PACK_NOT_FOUND`` and nothing is fabricated (plan
    80 §5.10, §5.12).

    Returns the sync result, the source view and the apply outcome. The
    function commits between the lane steps because the applier plans on its
    own locked connection and must see the approved version row. A pack whose
    apply did not complete is a typed ``APPLY_FAILED`` (never ``installed``);
    a revoked version whose digest still equals the baked pack is re-approved
    through the normal audited approval path so the sole version can be
    reinstalled.
    """
    if not _is_system_admin(actor):
        raise SeedSourceError(
            "FORBIDDEN_SCOPE", "installing the default catalog is SYSTEM_ADMIN-only"
        )

    from app.services.seed.default_source import ensure_default_source

    if not _baked_bundle_present():
        raise SeedSourceError(
            "PACK_NOT_FOUND",
            "the image-baked default catalog is not available "
            "(the P1.8 baseline lock is not published yet)",
        )
    baked = await _load_baked_pack_typed()

    source = await ensure_default_source(session)
    await session.flush()
    sync = await sync_source(session, source, actor=actor)
    await session.commit()
    await session.refresh(source)
    version = (
        await session.execute(
            select(SeedSourceVersion)
            .where(SeedSourceVersion.source_id == source.id)
            .order_by(SeedSourceVersion.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if version is None:
        raise SeedSourceError("PACK_NOT_FOUND", "the baked bundle registered no version")
    if version.status is SeedVersionStatus.REVOKED and version.digest != baked.digest:
        raise SeedSourceError(
            "VERSION_NOT_APPROVED",
            "the default source's newest version is revoked and does not match the "
            "baked pack — refusing to re-approve a different digest",
        )

    if not apply:
        plan = await plan_version(session, source, version)
        view = await source_view(session, source)
        version_view = next(
            (item for item in view["versions"] if item["id"] == str(version.id)),
            version.to_dict(),
        )
        return {
            "status": "preview",
            "sync": sync,
            "version": version_view,
            "source": view,
            "plan": plan.to_doc(),
        }

    if version_id is not None and version_id != str(version.id):
        raise SeedSourceError(
            "VERSION_MISMATCH",
            f"the preview pinned version {version_id}, but the source now offers "
            f"{version.id} — preview the new pack again",
        )
    if digest is not None and digest != version.digest:
        raise SeedSourceError(
            "DIGEST_DRIFT",
            f"the preview pinned digest {digest[:12]}…, but the source now offers "
            f"{version.digest[:12]}… — preview the new pack again",
        )

    if version.status is SeedVersionStatus.REVOKED:
        await approve_version(session, version, actor=actor, allow_revoked=True)
        await session.commit()
    elif version.status is SeedVersionStatus.PENDING:
        await approve_version(session, version, actor=actor)
        await session.commit()
    elif version.status is not SeedVersionStatus.APPROVED:
        raise SeedSourceError(
            "VERSION_NOT_APPROVED",
            f"the default version is {version.status.value if version.status else '?'}",
        )
    outcome = await apply_version(session, source, version, actor=actor)
    await session.refresh(source)
    runs = {str(k): str(v) for k, v in outcome.runs.items()}
    statuses = {str(k): s.value if s else None for k, s in outcome.statuses.items()}
    if any(
        status not in (SeedRunStatus.OK, SeedRunStatus.PARTIAL)
        for status in outcome.statuses.values()
    ):
        stage_stats = {
            str(k): v.get("stage_stats") for k, v in outcome.stats.items() if isinstance(v, dict)
        }
        raise SeedSourceError(
            "APPLY_FAILED",
            "the default catalog apply did not complete "
            f"(runs={runs}, statuses={statuses}, stage_stats={stage_stats})",
        )
    if source.retired or not source.enabled:
        source.retired = False
        source.enabled = True
        await log_audit_action(
            tenant_id=source.tenant_id,
            user_id=getattr(actor, "user_id", None),
            action="seed.source.enable",
            resource_type="seed_source",
            resource_id=source.id,
            outcome="ok",
            new_value={"enabled": True, "retired": False, "reason": "install_default"},
            required=True,
            session=session,
        )
    return {
        "status": "installed",
        "sync": sync,
        "version_id": str(version.id),
        "digest": version.digest,
        "runs": runs,
        "statuses": statuses,
        "stats": outcome.stats,
        "source": await source_view(session, source),
    }


# -- adopt / disable / retire --------------------------------------------------


async def adopt_updates(
    session: AsyncSession, source: SeedSource, *, actor, seed_key: str | None = None
) -> dict:
    """The explicit "update available" adoption (ADR 0056 assumption 5).

    Clears ``user_modified`` on the provenance rows this source's versions
    last wrote (optionally only ``seed_key``) and re-applies the current
    version — the formerly frozen rows now plan UPDATE and the pack content
    wins. The clears commit before the re-apply: the applier plans on its
    own lock-holding connection, so an uncommitted ``user_modified=False``
    would be invisible to the re-plan and adoption would be a no-op. Rows
    the pack no longer differs on stay untouched.

    The re-apply's failure is audited exactly like its success — one
    ``seed.source.adopt`` row either way (outcome ``error`` with the
    failure) — and then surfaces as a typed ``ADOPT_APPLY_FAILED``. The
    committed clears are never left un-audited state.
    """
    await session.refresh(source)
    if source.current_version_id is None:
        raise SeedSourceError("VERSION_NOT_APPROVED", "the source has no current approved version")
    stmt = (
        select(SeedItemProvenance)
        .join(SeedSourceVersion, SeedSourceVersion.id == SeedItemProvenance.source_version_id)
        .where(
            SeedSourceVersion.source_id == source.id,
            SeedItemProvenance.user_modified.is_(True),
        )
    )
    if seed_key:
        stmt = stmt.where(SeedItemProvenance.seed_key == seed_key)
    rows = (await session.execute(stmt)).scalars().all()
    for prov in rows:
        prov.user_modified = False
    await session.commit()
    version = await session.get(SeedSourceVersion, source.current_version_id)
    outcome = None
    failure: str | None = None
    if version is not None:
        try:
            pack = await pack_for_version(session, source, version)
            outcome = await SeedPackApplier().apply(
                [PackApplication(source=source, version=version, pack=pack)]
            )
        except Exception as exc:
            await session.rollback()
            failure = str(exc)[:400]
    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None),
        action="seed.source.adopt",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="error" if failure is not None else "ok",
        new_value={
            "cleared": len(rows),
            "seed_key": seed_key,
            "version_id": str(source.current_version_id),
            "statuses": {
                str(k): s.value if s else None
                for k, s in (outcome.statuses.items() if outcome else [])
            },
            "error": failure,
        },
        required=True,
        session=session,
    )
    if failure is not None:
        raise SeedSourceError(
            "ADOPT_APPLY_FAILED",
            f"the re-apply failed after clearing {len(rows)} frozen row(s) — "
            "the freeze-clears stand; fix the pack and re-adopt. Cause: " + failure,
        )
    return {"cleared": len(rows), "seed_key": seed_key}


async def set_enabled(
    session: AsyncSession, source: SeedSource, enabled: bool, *, actor
) -> SeedSource:
    """Enable/disable a source (a disabled source provides no keys and is
    hidden from the planners). The bundled lane cannot be disabled — it is
    the boot lane; a retired source cannot be re-enabled (create a new one)."""
    if source.kind is SeedSourceKind.BUNDLED and not enabled:
        raise SeedSourceError("BUNDLED_IMMUTABLE", "the bundled boot lane cannot be disabled")
    if source.retired:
        if enabled:
            raise SeedSourceError(
                "SOURCE_RETIRED",
                "a retired source cannot be re-enabled — create a new source instead",
            )
        return source
    source.enabled = bool(enabled)
    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None),
        action="seed.source.enable" if enabled else "seed.source.disable",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="ok",
        new_value={"enabled": bool(enabled)},
        required=True,
        session=session,
    )
    return source


async def retire_source(session: AsyncSession, source: SeedSource, *, actor) -> dict:
    """Retire a source: its items are retired (only where nothing else
    provides them and no patient/user data references the row), the source is
    disabled — rows are never deleted.

    The item set comes from the source's **run history** (the durable claim
    record): provenance alone undercounts once a higher-priority source has
    taken a key over (the provenance row follows the winner). The per-item
    outcome is recorded as run items of a dedicated apply-mode run on the
    current version. The apply lane's advisory lock is held for the whole
    retirement (a concurrent apply of this source waits, exactly as it
    would behind another apply) — released when the caller's transaction
    ends.
    """
    if source.kind is SeedSourceKind.BUNDLED:
        raise SeedSourceError("BUNDLED_IMMUTABLE", "the bundled lane cannot be retired")
    for key in _apply_lane_lock_keys(source):
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
    await session.refresh(source)
    if source.retired:
        return {"retired": 0, "kept": 0}
    version_ids = (
        (
            await session.execute(
                select(SeedSourceVersion.id)
                .where(SeedSourceVersion.source_id == source.id)
                .order_by(SeedSourceVersion.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    retired, kept = 0, 0
    run: SeedImportRun | None = None
    if version_ids:
        claims = (
            await session.execute(
                select(
                    SeedImportRunItem.entity_type,
                    SeedImportRunItem.entity_id,
                    SeedImportRunItem.seed_key,
                )
                .join(SeedImportRun, SeedImportRun.id == SeedImportRunItem.run_id)
                .where(
                    SeedImportRun.source_version_id.in_(version_ids),
                    SeedImportRun.mode == SeedRunMode.APPLY,
                    SeedImportRun.status.in_((SeedRunStatus.OK, SeedRunStatus.PARTIAL)),
                    SeedImportRunItem.action.in_(APPLY_ACTIONS),
                    SeedImportRunItem.entity_id.is_not(None),
                )
                .distinct()
            )
        ).all()
        anchor_id = source.current_version_id or (version_ids[0] if version_ids else None)
        run = SeedImportRun(
            source_version_id=anchor_id,
            mode=SeedRunMode.APPLY,
            status=SeedRunStatus.RUNNING,
            plan={},
            stats={"action": "retire_source", "source_id": str(source.id)},
        )
        session.add(run)
        await session.flush()
        from app.services.seed.applier import _retire_entity
        from app.services.seed.planner import SeedPackPlanner

        patient_guard = SeedPackPlanner(
            session, source, None, ParsedPack(manifest={}, digest="", files={})
        )
        for entity_type, entity_id, seed_key in sorted(claims, key=lambda c: (c[0], str(c[1]))):
            still_provided = await _other_source_provides(
                session,
                exclude_source_id=source.id,
                entity_type=entity_type,
                seed_key=seed_key or "",
                entity_id=entity_id,
            )
            if still_provided:
                kept += 1
                session.add(
                    SeedImportRunItem(
                        run_id=run.id,
                        entity_type=entity_type,
                        entity_id=entity_id,
                        seed_key=seed_key,
                        action=SeedItemAction.NOOP,
                        conflict={"reason": "still_provided_by_active_source"},
                    )
                )
                continue
            if entity_id is not None and await patient_guard._patient_referenced(
                entity_type, entity_id
            ):
                kept += 1
                session.add(
                    SeedImportRunItem(
                        run_id=run.id,
                        entity_type=entity_type,
                        entity_id=entity_id,
                        seed_key=seed_key,
                        action=SeedItemAction.SKIP,
                        conflict={"reason": "patient_referenced"},
                    )
                )
                continue
            prov = await _get_provenance_row(session, entity_type, entity_id)
            if prov is not None:
                prov.state = SeedItemState.RETIRED
            await _retire_entity(session, entity_type, entity_id)
            retired += 1
            session.add(
                SeedImportRunItem(
                    run_id=run.id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    seed_key=seed_key,
                    action=SeedItemAction.RETIRE,
                    conflict={"reason": "retire_source"},
                )
            )
        run.status = SeedRunStatus.OK
        run.stats = {**run.stats, "retired": retired, "kept": kept}
        run.finished_at = datetime.now(UTC)
    source.enabled = False
    source.retired = True
    await log_audit_action(
        tenant_id=source.tenant_id,
        user_id=getattr(actor, "user_id", None),
        action="seed.source.retire",
        resource_type="seed_source",
        resource_id=source.id,
        outcome="ok",
        new_value={"retired": retired, "kept": kept, "enabled": False, "source_retired": True},
        required=True,
        session=session,
    )
    return {"retired": retired, "kept": kept}


async def _get_provenance_row(
    session: AsyncSession, entity_type: str, entity_id: uuid.UUID
) -> SeedItemProvenance | None:
    """The provenance row of one entity (``None`` = never seed-written)."""
    return (
        await session.execute(
            select(SeedItemProvenance).where(
                SeedItemProvenance.entity_type == entity_type,
                SeedItemProvenance.entity_id == entity_id,
            )
        )
    ).scalar_one_or_none()


async def _other_source_provides(
    session: AsyncSession,
    *,
    exclude_source_id: uuid.UUID,
    entity_type: str,
    seed_key: str,
    entity_id: uuid.UUID | None,
) -> bool:
    """Whether another enabled, approved source last applied this key
    successfully (the retire-only-when-unclaimed rule; matched per entity
    id so another tenant's overlay claim never blocks)."""
    from app.models.enums import SeedRunStatus as _RunStatus
    from app.models.enums import SeedVersionStatus as _VersionStatus

    stmt = (
        select(SeedImportRunItem.id)
        .join(SeedImportRun, SeedImportRun.id == SeedImportRunItem.run_id)
        .join(SeedSourceVersion, SeedSourceVersion.id == SeedImportRun.source_version_id)
        .join(SeedSource, SeedSource.id == SeedSourceVersion.source_id)
        .where(
            SeedImportRunItem.entity_type == entity_type,
            SeedImportRunItem.seed_key == seed_key,
            SeedImportRunItem.action.in_(APPLY_ACTIONS),
            SeedImportRun.mode == SeedRunMode.APPLY,
            SeedImportRun.status.in_((_RunStatus.OK, _RunStatus.PARTIAL)),
            SeedSourceVersion.status == _VersionStatus.APPROVED,
            SeedSource.enabled.is_(True),
            SeedSource.id != exclude_source_id,
        )
        .limit(1)
    )
    if entity_id is not None:
        stmt = stmt.where(SeedImportRunItem.entity_id == entity_id)
    return (await session.execute(stmt)).first() is not None


# -- views --------------------------------------------------------------------


async def list_sources_for_actor(session: AsyncSession, actor) -> list[dict]:
    """The actor's sources with version + latest-run summaries (system admins
    see everything; a tenant admin sees own-tenant overlays)."""
    stmt = select(SeedSource).order_by(SeedSource.priority, SeedSource.created_at)
    if not _is_system_admin(actor):
        tenant_id = getattr(actor, "tenant_id", None)
        stmt = stmt.where(
            SeedSource.scope == SeedSourceScope.TENANT,
            SeedSource.tenant_id == tenant_id,
        )
    sources = (await session.execute(stmt)).scalars().all()
    views = [await source_view(session, source) for source in sources]
    if _is_system_admin(actor):
        from app.services.seed import catalog_admin_service

        baseline = await _baked_default_fact()
        active_default = any(
            view.get("kind") == SeedSourceKind.DEFAULT.value and not view.get("retired")
            for view in views
        )
        for view in views:
            if view.get("kind") == SeedSourceKind.DEFAULT.value:
                view["update_available"] = _default_update_available(view, baseline)
        if not active_default:
            # The image default is *available* before any DB row exists, or
            # installable again after its source row was retired: the tile is
            # synthesised from the baked bundle or shipped snapshot (no boot
            # write, never auto-approved). Absent both → no tile.
            tile = catalog_admin_service.available_default_tile(baseline)
            if tile is not None:
                views.insert(0, tile)
        for view in views:
            if view.get("synthetic"):
                continue
            behind, reason = _behind_baseline_fact(view, baseline)
            view["behind_baseline"] = behind
            view["behind_baseline_reason"] = reason
    return views


def _behind_baseline_fact(
    view: dict[str, Any], baseline: dict[str, Any] | None
) -> tuple[bool, str | None]:
    """Whether an installed source's current version is behind the baseline.

    A *provisional* baseline is the authoring snapshot, not a published tag
    (P1.8): comparing against it would flag every source as behind an
    unpublished placeholder, so the signal is skipped until the tag exists.
    """
    if baseline is None or baseline.get("provisional"):
        return False, None
    current_id = view.get("current_version_id")
    current = next(
        (v for v in view.get("versions", []) if str(v.get("id")) == str(current_id)),
        None,
    )
    if current is None:
        return False, None
    from app.services.seed.discovery import is_behind

    return is_behind(
        baseline_version=baseline.get("version"),
        current_version=current.get("pack_version"),
        baseline_digest=baseline.get("digest"),
        current_digest=current.get("digest"),
        baseline_tag=baseline.get("tag"),
        current_approved_at=current.get("approved_at"),
    )


async def _baked_default_fact() -> dict[str, Any] | None:
    """The baseline pack's id/version/digest, or ``None`` when absent.

    Prefers the image-baked bundle; the shipped official snapshot is the
    fetch-free fallback when the image has no bundle (plan 80 P2.4/P2.6).
    A present-but-corrupt bundle is a typed ``PACK_INVALID`` — it must not be
    mistaken for "no bundle" and silently replaced by the provisional
    snapshot. Read off the event loop: the bundle reader re-validates every
    item file.
    """
    from app.services.seed import official_index

    if not _baked_bundle_present():
        try:
            snapshot = official_index.load_official_snapshot()
        except official_index.SeedIndexError:
            return None
        if snapshot is None:
            return None
        selected = official_index.select_pack(snapshot["packs"])
        if selected is None:
            return None
        return {
            "id": selected.get("id"),
            "version": selected.get("version"),
            "digest": official_index.normalize_digest(selected.get("digest")),
            "tag": snapshot.get("tag"),
            "commit": snapshot.get("commit"),
            "provisional": bool(snapshot.get("provisional")),
            "baked": False,
            "role": selected.get("role", "catalog"),
            "notices": [],
            "third_party": [],
        }
    pack = await _load_baked_pack_typed()
    manifest = pack.manifest
    return {
        "id": manifest.get("id"),
        "version": manifest.get("version"),
        "digest": pack.digest,
        "tag": None,
        "commit": None,
        "provisional": False,
        "baked": True,
        "role": manifest.get("role", "catalog"),
        "notices": list(manifest.get("notices") or []),
        "third_party": list(manifest.get("third_party") or []),
    }


def _default_update_available(view: dict, baked: dict[str, Any] | None) -> dict[str, Any] | None:
    """``{from,to,digest}`` when the baked pack differs from the installed one.

    The admin decides: this is a read-only fact, never an auto-apply
    (plan 80 §5.10/§5.12).
    """
    if baked is None:
        return None
    current_id = view.get("current_version_id")
    current = next(
        (v for v in view.get("versions", []) if str(v.get("id")) == str(current_id)),
        None,
    )
    from_digest = current.get("digest") if current else None
    if from_digest == baked.get("digest"):
        return None
    return {
        "from": current.get("pack_version") if current else None,
        "to": baked.get("version"),
        "digest": baked.get("digest"),
    }


async def source_view(session: AsyncSession, source: SeedSource) -> dict:
    """One source's admin view: the row plus version summaries (each with
    its manifest-derived pack metadata — id/version/scope/priority and the
    declared file + item counts the Sources table renders — and the latest
    run's mode/status: the history + PARTIAL probe)."""
    # A pending UPDATE with a server-side `onupdate` (e.g. set_enabled /
    # retire_source) expires `updated_at` on flush; `to_dict()` below is sync
    # and must not trigger a lazy load outside the greenlet.
    await session.flush()
    if sa_inspect(source).expired_attributes:
        await session.refresh(source)
    versions = (
        (
            await session.execute(
                select(SeedSourceVersion)
                .where(SeedSourceVersion.source_id == source.id)
                .order_by(SeedSourceVersion.created_at.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    latest_runs = await _latest_runs(session, [v.id for v in versions])
    return {
        **source.to_dict(),
        "current_version_id": str(source.current_version_id) if source.current_version_id else None,
        "versions": [
            {
                **v.to_dict(),
                "is_current": source.current_version_id == v.id,
                **_pack_summary(v.manifest),
                "latest_run": latest_runs.get(v.id),
            }
            for v in versions
        ],
    }


def _pack_summary(manifest: dict | None) -> dict:
    """The manifest-derived summary of one pack version: ``pack_id`` /
    ``pack_version`` / ``pack_scope`` / ``pack_priority`` plus the declared
    ``pack_files`` / ``pack_items`` counts (the item counts the Sources
    table shows without loading the pack)."""
    manifest = manifest or {}
    item_files = manifest.get("item_files")
    files = len(item_files) if isinstance(item_files, list) else None
    return {
        "pack_id": manifest.get("id"),
        "pack_version": manifest.get("version"),
        "pack_scope": manifest.get("scope"),
        "pack_priority": manifest.get("priority"),
        "pack_role": manifest.get("role", "catalog"),
        "pack_license": manifest.get("license"),
        "pack_files": files,
        "pack_notices": list(manifest.get("notices") or []),
    }


async def _latest_runs(session: AsyncSession, version_ids) -> dict:
    """``version_id → {run_id, mode, status, started_at, stats}`` of the most
    recent run per version (one window-function query, no N+1)."""
    if not version_ids:
        return {}
    rows = (
        await session.execute(
            text(
                """
                SELECT DISTINCT ON (r.source_version_id)
                       r.source_version_id AS vid, r.id AS run_id, r.mode AS mode,
                       r.status AS status, r.started_at AS started_at, r.stats AS stats
                FROM seed_import_runs r
                WHERE r.source_version_id = ANY(:vids)
                ORDER BY r.source_version_id, r.started_at DESC, r.created_at DESC
                """
            ),
            {"vids": [str(v) for v in version_ids]},
        )
    ).mappings()
    out = {}
    for row in rows:
        out[uuid.UUID(str(row["vid"]))] = {
            "run_id": str(row["run_id"]),
            "mode": row["mode"],
            "status": row["status"],
            "started_at": row["started_at"].isoformat() if row["started_at"] else None,
            "stats": row["stats"] or {},
        }
    return out


# -- deferred refs (the sync task's retry surface) -----------------------------


async def pending_deferred_count(session: AsyncSession, source: SeedSource) -> int:
    """This source's pending deferred refs (the "unresolved" count a UI can
    surface next to the versions)."""
    from sqlalchemy import func

    return (
        await session.execute(
            select(func.count())
            .select_from(SeedDeferredRef)
            .join(SeedSourceVersion, SeedSourceVersion.id == SeedDeferredRef.source_version_id)
            .where(
                SeedSourceVersion.source_id == source.id,
                SeedDeferredRef.status == SeedDeferredStatus.PENDING,
            )
        )
    ).scalar_one()
