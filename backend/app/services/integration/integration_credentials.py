"""Sealed connector credentials: one slot per ``(integration, kind)``.

Secret material never lives in ``user_config``. A credential is a row whose
``sealed_blob`` is the family at-rest cipher wrapper
(``{"_encrypted": token, "_kid": fingerprint}``) produced with the integration
id as cipher context — a blob copied into another instance cannot decrypt.
``kid`` mirrors the wrapper's fingerprint as a typed column so a rotation
census is a plain query.

Failure semantics are fail-closed and typed (charter vocabulary): a missing,
revoked, expired or unreadable credential raises :class:`CredentialError`
(charter code ``auth``, recorded on sync-state as the engine-only
``credential`` class). The sync engine calls :func:`require_credentials`
before any pull, so revocation stops data flow instead of running
unauthenticated.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions.errors import ExtensionError
from app.extensions.sdk.secrets import SecretCipher
from app.models.enums import IntegrationCredentialKind
from app.models.user_integration import IntegrationCredential

logger = logging.getLogger(__name__)

CATALOG_BINDING_KEY = "_catalog_binding"
CATALOG_MANIFEST_DIGEST_KEY = "_catalog_manifest_digest"
SECRET_DECLARATION_DIGEST_KEY = "_secret_declaration_digest"
CATALOG_BINDING_OFFICIAL_T1 = "official-t1"
CATALOG_BINDING_KEYS = (
    CATALOG_BINDING_KEY,
    CATALOG_MANIFEST_DIGEST_KEY,
    SECRET_DECLARATION_DIGEST_KEY,
)


class RestampOutcome(StrEnum):
    """Typed outcome of :func:`restamp_credential` (no mutation on failure)."""

    STAMPED = "stamped"
    SKIPPED_REVOKED = "skipped_revoked"
    ERROR = "error"
    MISSING = "missing"
    UNCHANGED = "unchanged"


class CredentialError(ExtensionError):
    """A credential cannot be used — always the charter ``auth`` code.

    The engine records ``last_error_class = credential`` (the engine-only
    class) while the wire code stays ``auth`` so the instance flips to
    ``ERROR`` and the UI offers a reconnect.
    """

    def __init__(self, detail: str) -> None:
        super().__init__("auth", detail)


def _kind_value(kind: IntegrationCredentialKind | str) -> str:
    return kind.value if isinstance(kind, IntegrationCredentialKind) else str(kind)


def _seal(payload: dict[str, Any], *, context: str) -> tuple[str, str]:
    cipher = SecretCipher.from_settings()
    wrapper = cipher.encrypt_value(payload, context=context)
    kid = str(wrapper.get("_kid") or cipher.primary_tag)
    return json.dumps(wrapper, separators=(",", ":")), kid


def _unseal(sealed_blob: str, *, context: str) -> dict[str, Any]:
    cipher = SecretCipher.from_settings()
    try:
        wrapper = json.loads(sealed_blob)
        value = cipher.decrypt_value(wrapper, context=context)
    except Exception as exc:
        raise CredentialError(
            "Stored credential cannot be decrypted (missing/rotated data key?)"
        ) from exc
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {"value": value}
    if not isinstance(value, dict):
        return {"value": value}
    return value


async def _load(
    db: AsyncSession,
    integration: Any,
    kind: IntegrationCredentialKind | str,
) -> IntegrationCredential | None:
    result = await db.execute(
        select(IntegrationCredential).where(
            IntegrationCredential.user_integration_id == integration.id,
            IntegrationCredential.kind == _kind_value(kind),
        )
    )
    return result.scalars().one_or_none()


async def seal_credential(
    db: AsyncSession,
    integration: Any,
    kind: IntegrationCredentialKind | str,
    payload: dict[str, Any],
    *,
    scopes: list[str] | None = None,
    access_expires_at: datetime | None = None,
    refresh_expires_at: datetime | None = None,
) -> IntegrationCredential:
    """Create or rotate the ``(integration, kind)`` credential slot.

    Rotation reseals in place under the current primary key's ``_kid`` and
    stamps ``rotated_at``; a revoked slot becomes usable again (the caller
    has just re-authorized).
    """
    now = datetime.now(UTC)
    payload = _stamp_official_binding(integration, payload)
    sealed_blob, kid = _seal(payload, context=str(integration.id))
    row = await _load(db, integration, kind)
    if row is None:
        row = IntegrationCredential(
            tenant_id=integration.tenant_id,
            user_integration_id=integration.id,
            kind=_kind_value(kind),
            sealed_blob=sealed_blob,
            kid=kid,
            scopes=list(scopes or []),
            access_expires_at=access_expires_at,
            refresh_expires_at=refresh_expires_at,
        )
        db.add(row)
    else:
        row.sealed_blob = sealed_blob
        row.kid = kid
        row.scopes = list(scopes or [])
        row.access_expires_at = access_expires_at
        row.refresh_expires_at = refresh_expires_at
        row.rotated_at = now
        row.revoked_at = None
    await db.flush()
    return row


async def read_credential(
    db: AsyncSession,
    integration: Any,
    kind: IntegrationCredentialKind | str,
) -> dict[str, Any]:
    """Decrypt and return the credential payload; fail closed when unusable."""
    row = await _load(db, integration, kind)
    if row is None:
        raise CredentialError(f"No {_kind_value(kind)} credential is stored for this instance.")
    if row.revoked_at is not None:
        raise CredentialError("The stored credential was revoked — reconnect the source.")
    payload = _unseal(row.sealed_blob, context=str(integration.id))
    _validate_official_binding(integration, payload)
    return payload


async def read_credential_for_reauthorization(
    db: AsyncSession,
    integration: Any,
    kind: IntegrationCredentialKind | str,
) -> dict[str, Any]:
    """Decrypt a slot for an OAuth reauthorization flow only.

    Reauthorization must recover the stored client secret from a slot whose
    official catalog binding is unstamped or stale (the pre-upgrade state or a
    manifest change) so the provider can complete the token exchange and
    reseal under the current binding. This still fails closed on a missing,
    revoked or unreadable credential; normal runtime reads and
    :func:`require_credentials` stay strict.
    """
    row = await _load(db, integration, kind)
    if row is None:
        raise CredentialError(f"No {_kind_value(kind)} credential is stored for this instance.")
    if row.revoked_at is not None:
        raise CredentialError("The stored credential was revoked — reconnect the source.")
    return _unseal(row.sealed_blob, context=str(integration.id))


async def restamp_credential(
    db: AsyncSession,
    integration: Any,
    kind: IntegrationCredentialKind | str,
    extra: dict[str, Any],
    *,
    skip_if_stamped: bool = False,
) -> RestampOutcome:
    """Merge ``extra`` into an existing sealed payload without rotating its slot.

    Only ``sealed_blob`` and ``kid`` change: scopes, access/refresh expiry,
    ``rotated_at`` and ``revoked_at`` are never touched (``seal_credential``
    remains the create/re-auth/rotation API). A revoked slot is skipped with
    no mutation (``skipped_revoked``); a decryption failure leaves the row
    untouched and returns ``error`` for the caller to audit. With
    ``skip_if_stamped=True`` a payload that already carries every ``extra``
    key returns ``unchanged`` without resealing.
    """
    row = await _load(db, integration, kind)
    if row is None:
        return RestampOutcome.MISSING
    if row.revoked_at is not None:
        return RestampOutcome.SKIPPED_REVOKED
    try:
        payload = _unseal(row.sealed_blob, context=str(integration.id))
    except CredentialError:
        return RestampOutcome.ERROR
    if skip_if_stamped and all(key in payload for key in extra):
        return RestampOutcome.UNCHANGED
    merged = {**payload, **extra}
    sealed_blob, kid = _seal(merged, context=str(integration.id))
    row.sealed_blob = sealed_blob
    row.kid = kid
    await db.flush()
    return RestampOutcome.STAMPED


def is_catalog_stamped(payload: dict[str, Any] | None) -> bool:
    """True when a payload carries the complete official catalog binding."""
    return isinstance(payload, dict) and all(key in payload for key in CATALOG_BINDING_KEYS)


def _official_bindings_for_provider(provider: Any) -> list[dict[str, str]] | None:
    """Accepted official bindings for a bundled provider, or None if non-bundled.

    The current image manifest binding is always accepted. The frozen baseline
    snapshot binding for the same extension is accepted only as a pre-ledger
    exception until the slot's next rotation/reauthorization, which stamps the
    current binding; a baseline-stamped pre-ledger slot keeps working in the
    meantime.
    """
    from app.extensions.catalog.baseline import load_baseline_snapshot, secret_declaration_digest
    from app.extensions.catalog.parse_catalog import BundledManifest, load_bundled_manifests

    normalized = str(provider).replace("-", "_")
    extension_id: str | None = None
    binding: BundledManifest | None = None
    for candidate_id, candidate in load_bundled_manifests().items():
        if candidate_id.replace("-", "_") == normalized:
            extension_id = candidate_id
            binding = candidate
            break
    if binding is None or extension_id is None:
        return None
    accepted = [
        {
            CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
            CATALOG_MANIFEST_DIGEST_KEY: binding.manifest_digest,
            SECRET_DECLARATION_DIGEST_KEY: secret_declaration_digest(binding.envelope),
        }
    ]
    baseline = load_baseline_snapshot().extensions.get(extension_id)
    if baseline is not None:
        accepted.append(
            {
                CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
                CATALOG_MANIFEST_DIGEST_KEY: baseline.manifest_digest,
                SECRET_DECLARATION_DIGEST_KEY: baseline.secret_declaration_digest,
            }
        )
    return accepted


def official_catalog_binding(provider: str) -> dict[str, str]:
    """The official T1 binding extra derived from the bundled manifest.

    Maps the product provider alias (underscored ``UserIntegration.provider``)
    back to the bundled envelope id, derives ``manifest_digest`` from the raw
    bundled manifest bytes and ``secret_declaration_digest`` from the envelope's
    declared secret slots — no DB version lookup required, so W2/W3/catalog
    code can stamp at seal time from ``integration.provider``.
    """
    from app.extensions.catalog.baseline import secret_declaration_digest
    from app.extensions.catalog.parse_catalog import load_bundled_manifests

    normalized = str(provider).replace("-", "_")
    extension_id: str | None = None
    binding = None
    for candidate_id, candidate in load_bundled_manifests().items():
        if candidate_id.replace("-", "_") == normalized:
            extension_id = candidate_id
            binding = candidate
            break
    if binding is None or extension_id is None:
        raise ExtensionError(
            "invalid",
            f"provider {provider!r} has no bundled manifest binding",
        )
    return {
        CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
        CATALOG_MANIFEST_DIGEST_KEY: binding.manifest_digest,
        SECRET_DECLARATION_DIGEST_KEY: secret_declaration_digest(binding.envelope),
    }


def official_catalog_binding_for_integration(integration: Any) -> dict[str, str]:
    """The official binding extra for one integration instance."""
    return official_catalog_binding(str(getattr(integration, "provider", "")))


def official_catalog_binding_if_bundled(provider: Any) -> dict[str, str] | None:
    """The current official binding for a bundled provider, else ``None``."""
    bindings = _official_bindings_for_provider(provider)
    return bindings[0] if bindings else None


def _stamp_official_binding(integration: Any, payload: dict[str, Any]) -> dict[str, Any]:
    bindings = _official_bindings_for_provider(getattr(integration, "provider", ""))
    if bindings is None:
        return dict(payload)
    return {**payload, **bindings[0]}


def _validate_official_binding(integration: Any, payload: dict[str, Any]) -> None:
    bindings = _official_bindings_for_provider(getattr(integration, "provider", ""))
    if bindings is None:
        return
    if not is_catalog_stamped(payload):
        raise CredentialError(
            "The stored credential is missing the official catalog binding — reconnect the source."
        )
    for expected in bindings:
        if all(payload.get(key) == value for key, value in expected.items()):
            return
    raise CredentialError(
        "The stored credential no longer matches the bundled integration manifest — "
        "reconnect the source."
    )


async def revoke_credential(
    db: AsyncSession,
    integration: Any,
    kind: IntegrationCredentialKind | str | None = None,
) -> int:
    """Revoke one slot (or every slot); subsequent reads fail closed.

    The ciphertext is left intact for the erasure job to shred (plan 6) — a
    revoked credential is unusable, not necessarily forgotten.
    """
    if kind is None:
        result = await db.execute(
            select(IntegrationCredential).where(
                IntegrationCredential.user_integration_id == integration.id
            )
        )
        rows = list(result.scalars().all())
    else:
        row = await _load(db, integration, kind)
        rows = [row] if row is not None else []
    now = datetime.now(UTC)
    for row in rows:
        row.revoked_at = now
    await db.flush()
    return len(rows)


async def require_credentials(db: AsyncSession, integration: Any) -> None:
    """Fail-closed gate the engine runs before pulling.

    Instances with no credential rows are credential-less by design (tokenless
    FHIR servers, HMAC-only inbound bridges) and pass. Any row that is
    revoked, unreadable, or an expired OAuth refresh raises
    :class:`CredentialError`.
    """
    result = await db.execute(
        select(IntegrationCredential).where(
            IntegrationCredential.user_integration_id == integration.id
        )
    )
    rows = list(result.scalars().all())
    if not rows:
        return
    now = datetime.now(UTC)
    for row in rows:
        kind = row.kind.value if isinstance(row.kind, IntegrationCredentialKind) else str(row.kind)
        if row.revoked_at is not None:
            raise CredentialError(f"The {kind} credential was revoked — reconnect the source.")
        if kind == IntegrationCredentialKind.OAUTH2.value:
            refresh_expires_at = row.refresh_expires_at
            if refresh_expires_at is not None and refresh_expires_at <= now:
                raise CredentialError("The OAuth refresh token expired — reconnect the source.")
        payload = _unseal(row.sealed_blob, context=str(integration.id))
        _validate_official_binding(integration, payload)


async def credentials_summary(db: AsyncSession, integration: Any) -> list[dict[str, Any]]:
    """Read-model projection — never includes the sealed payload."""
    result = await db.execute(
        select(IntegrationCredential).where(
            IntegrationCredential.user_integration_id == integration.id
        )
    )
    out = []
    for row in result.scalars().all():
        kind = row.kind.value if isinstance(row.kind, IntegrationCredentialKind) else str(row.kind)
        out.append(
            {
                "kind": kind,
                "kid": row.kid,
                "scopes": list(row.scopes or []),
                "access_expires_at": row.access_expires_at,
                "refresh_expires_at": row.refresh_expires_at,
                "rotated_at": row.rotated_at,
                "revoked_at": row.revoked_at,
            }
        )
    return out


def credential_id(integration_id: UUID) -> str:
    """The cipher context for one integration's credential slots."""
    return str(integration_id)
