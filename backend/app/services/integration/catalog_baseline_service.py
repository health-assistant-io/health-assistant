"""One-time official catalog baseline reconciliation (ADR-0089 D3).

On the first boot of the ledger-introducing release the reconciler freezes the
previous release's bundled manifests into ``catalog_entry_versions``, records
the one-time ``state.baseline`` marker on the ``integration_catalog_state``
singleton and recognises pre-ledger T1 instances that predate consent/credential
binding:

* existing ``user_integrations`` rows with ``created_at <= reconciledAt``
  whose ``provider`` maps to a frozen snapshot extension and that have no
  consent rows for ``(user, baseline version)`` receive GRANTED baseline rows
  for the snapshot capabilities (``decided_by = None``, audited
  ``integration.consent_baseline``);
* their ``integration_credentials`` payloads without the official
  ``_catalog_*`` binding are restamped via :func:`restamp_credential` with
  the snapshot binding (audited ``integration.credential_baseline_stamp``;
  revoked slots skipped, decrypt failures recorded without aborting).

All writes — marker, baseline versions, grants, restamps and required audit
rows — ride ONE transaction that holds ``SELECT ... FOR UPDATE`` on the
``'default'`` state row. A concurrent replica blocks on that lock / the
insert conflict and, after the first commits, observes the marker and no-ops.
The marker's ``reconciledAt`` is the database transaction timestamp, never
the application clock. After the marker exists the function is a no-op.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import settings
from app.extensions.catalog.baseline import (
    BASELINE_SNAPSHOT_SCHEMA_VERSION,
    BaselineExtension,
    BaselineSnapshot,
    baseline_snapshot_digest,
    load_baseline_snapshot,
)
from app.models.extension_catalog_model import (
    CatalogEntryVersion,
    catalog_entry_version_id,
    load_or_create_catalog_state,
)
from app.models.user_integration import IntegrationCredential, UserIntegration
from app.services.audit.audit_service import log_audit_action
from app.services.integration.extension_consent_service import create_baseline_grants
from app.services.integration.integration_credentials import (
    CATALOG_BINDING_KEY,
    CATALOG_BINDING_OFFICIAL_T1,
    CATALOG_MANIFEST_DIGEST_KEY,
    SECRET_DECLARATION_DIGEST_KEY,
    RestampOutcome,
    official_catalog_binding_if_bundled,
    restamp_credential,
)

logger = logging.getLogger(__name__)


def _baseline_binding_extra(extension: BaselineExtension) -> dict[str, str]:
    return {
        CATALOG_BINDING_KEY: CATALOG_BINDING_OFFICIAL_T1,
        CATALOG_MANIFEST_DIGEST_KEY: extension.manifest_digest,
        SECRET_DECLARATION_DIGEST_KEY: extension.secret_declaration_digest,
    }


def _marker_manifests(snapshot: BaselineSnapshot) -> list[dict[str, Any]]:
    ordered = [
        snapshot.extensions[extension_id]
        for extension_id in snapshot.order
        if extension_id in snapshot.extensions
    ]
    return [
        {
            "extension_id": extension.extension_id,
            "manifest_digest": extension.manifest_digest,
            "version": extension.version,
            "contract_version": extension.contract_version,
            "envelope": dict(extension.envelope),
            "capabilities": list(extension.capabilities),
            "secret_declaration_digest": extension.secret_declaration_digest,
        }
        for extension in ordered
    ]


def _baseline_marker(snapshot: BaselineSnapshot, reconciled_at: datetime) -> dict[str, Any]:
    snapshot_digest = snapshot.raw_digest or baseline_snapshot_digest()
    return {
        "schemaVersion": BASELINE_SNAPSHOT_SCHEMA_VERSION,
        "releaseVersion": settings.VERSION,
        "reconciledAt": reconciled_at.astimezone(UTC).isoformat(),
        "snapshotDigest": snapshot_digest,
        "manifests": _marker_manifests(snapshot),
    }


async def _upsert_baseline_versions(
    db: AsyncSession, snapshot: BaselineSnapshot
) -> dict[tuple[str, str], CatalogEntryVersion]:
    values: list[dict[str, Any]] = []
    ids: list[Any] = []
    for extension_id in snapshot.order:
        extension = snapshot.extensions.get(extension_id)
        if extension is None:
            continue
        version_id = catalog_entry_version_id(extension.extension_id, extension.manifest_digest)
        ids.append(version_id)
        values.append(
            {
                "id": version_id,
                "extension_id": extension.extension_id,
                "version": extension.version,
                "manifest_digest": extension.manifest_digest,
                "envelope": dict(extension.envelope),
                "contract_version": extension.contract_version,
                "secret_declaration_digest": extension.secret_declaration_digest,
            }
        )
    if not values:
        return {}
    await db.execute(pg_insert(CatalogEntryVersion).values(values).on_conflict_do_nothing())
    rows = (
        (await db.execute(select(CatalogEntryVersion).where(CatalogEntryVersion.id.in_(ids))))
        .scalars()
        .all()
    )
    return {(row.extension_id, row.manifest_digest): row for row in rows}


def _extension_id_for_provider(provider: Any) -> str:
    return str(provider).replace("_", "-")


async def _audit_credential_stamp(
    db: AsyncSession,
    integration: UserIntegration,
    credential: IntegrationCredential,
    extension: BaselineExtension,
    outcome: RestampOutcome,
) -> None:
    audit_outcome = "ok" if outcome is RestampOutcome.STAMPED else outcome.value
    await log_audit_action(
        tenant_id=cast(UUID | None, integration.tenant_id),
        user_id=cast(UUID | None, integration.user_id),
        action="integration.credential_baseline_stamp",
        resource_type="integration_credential",
        resource_id=cast(UUID | None, credential.id),
        outcome=audit_outcome,
        new_value={
            "kind": str(cast(Any, credential.kind)),
            "extensionId": extension.extension_id,
            "manifestDigest": extension.manifest_digest,
            "secretDeclarationDigest": extension.secret_declaration_digest,
            "outcome": outcome.value,
        },
        required=True,
        session=db,
    )


async def reconcile_official_catalog_baseline(
    db: AsyncSession,
    *,
    snapshot: BaselineSnapshot | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Run the atomic, locked baseline reconciliation on ``db``.

    ``db`` is the caller's AsyncSession. By default the function owns the
    transaction boundary (single lock + commit, rolling back on failure);
    pass ``commit=False`` to leave the commit/rollback to the caller while
    still holding the same locked transaction. Returns a summary dict.
    """
    frozen = snapshot if snapshot is not None else load_baseline_snapshot()
    try:
        state_row = await load_or_create_catalog_state(db, for_update=True)
        state = dict(state_row.state or {})
        existing_baseline = state.get("baseline")
        if isinstance(existing_baseline, dict) and existing_baseline:
            if commit:
                await db.commit()
            return {
                "status": "already_reconciled",
                "reconciledAt": existing_baseline.get("reconciledAt"),
                "snapshotDigest": existing_baseline.get("snapshotDigest"),
                "releaseVersion": existing_baseline.get("releaseVersion"),
            }

        reconciled_at: datetime = (
            await db.execute(select(func.transaction_timestamp()))
        ).scalar_one()
        if reconciled_at.tzinfo is None:
            reconciled_at = reconciled_at.replace(tzinfo=UTC)

        version_rows = await _upsert_baseline_versions(db, frozen)

        candidate_integrations = (
            (
                await db.execute(
                    select(UserIntegration)
                    .where(
                        cast(
                            "ColumnElement[bool]",
                            UserIntegration.created_at <= reconciled_at,
                        )
                    )
                    .order_by(UserIntegration.created_at, UserIntegration.id)
                )
            )
            .scalars()
            .all()
        )

        matched_integrations: list[tuple[UserIntegration, BaselineExtension]] = []
        for integration in candidate_integrations:
            extension_id = _extension_id_for_provider(integration.provider)
            extension = frozen.extensions.get(extension_id)
            if extension is None:
                continue
            matched_integrations.append((integration, extension))

        baseline_grant_rows = 0
        credentials_stamped = 0
        credentials_skipped_revoked = 0
        credentials_error = 0

        for integration, extension in matched_integrations:
            version_row = version_rows.get((extension.extension_id, extension.manifest_digest))
            if version_row is None:
                continue
            created = await create_baseline_grants(
                db,
                user_id=cast(UUID, integration.user_id),
                tenant_id=cast(UUID, integration.tenant_id),
                catalog_entry_version=version_row,
                decided_at=reconciled_at,
            )
            baseline_grant_rows += len(created)

            credentials = (
                (
                    await db.execute(
                        select(IntegrationCredential)
                        .where(IntegrationCredential.user_integration_id == integration.id)
                        .order_by(IntegrationCredential.kind, IntegrationCredential.id)
                    )
                )
                .scalars()
                .all()
            )
            binding = _baseline_binding_extra(extension)
            for credential in credentials:
                outcome = await restamp_credential(
                    db,
                    integration,
                    cast(Any, credential.kind),
                    binding,
                    skip_if_stamped=True,
                )
                if outcome is RestampOutcome.UNCHANGED or outcome is RestampOutcome.MISSING:
                    continue
                await _audit_credential_stamp(db, integration, credential, extension, outcome)
                if outcome is RestampOutcome.STAMPED:
                    credentials_stamped += 1
                elif outcome is RestampOutcome.SKIPPED_REVOKED:
                    credentials_skipped_revoked += 1
                elif outcome is RestampOutcome.ERROR:
                    credentials_error += 1

        marker = _baseline_marker(frozen, reconciled_at)
        new_state = dict(state_row.state or {})
        new_state["baseline"] = marker
        cast(Any, state_row).state = new_state
        flag_modified(state_row, "state")
        await db.flush()

        if commit:
            await db.commit()
        return {
            "status": "reconciled",
            "reconciledAt": marker["reconciledAt"],
            "snapshotDigest": marker["snapshotDigest"],
            "releaseVersion": marker["releaseVersion"],
            "baselineVersions": len(version_rows),
            "preLedgerInstances": len(matched_integrations),
            "baselineGrantRows": baseline_grant_rows,
            "credentialsStamped": credentials_stamped,
            "credentialsSkippedRevoked": credentials_skipped_revoked,
            "credentialsError": credentials_error,
        }
    except Exception:
        if commit:
            await db.rollback()
        raise


async def backfill_official_credential_bindings(
    db: AsyncSession, *, commit: bool = True
) -> dict[str, Any]:
    """Stamp the current official binding onto pre-H2 unstamped credential rows.

    Instances created after the baseline marker but before official credential
    binding enforcement (H2) have readable credential slots with no
    ``_catalog_*`` keys. This idempotent boot pass scans bundled-provider
    credentials and restamps only rows missing the binding with the current
    bundled binding; already-stamped rows (including frozen-baseline
    pre-ledger rows) are left untouched, while revoked and unreadable slots are skipped
    without mutation. It never raises for a bad slot; the caller keeps boot
    fail-soft around any unexpected database error.
    """
    counts: dict[str, int] = {
        "scanned": 0,
        "stamped": 0,
        "unchanged": 0,
        "skippedNonOfficial": 0,
        "skippedRevoked": 0,
        "skippedUnreadable": 0,
        "missing": 0,
    }
    try:
        await load_or_create_catalog_state(db, for_update=True)
        rows = (
            await db.execute(
                select(IntegrationCredential, UserIntegration)
                .join(
                    UserIntegration,
                    IntegrationCredential.user_integration_id == UserIntegration.id,
                )
                .order_by(
                    UserIntegration.provider,
                    IntegrationCredential.kind,
                    IntegrationCredential.id,
                )
            )
        ).all()
        binding_cache: dict[str, dict[str, str] | None] = {}
        for credential, integration in rows:
            counts["scanned"] += 1
            provider = str(integration.provider)
            if provider not in binding_cache:
                binding_cache[provider] = official_catalog_binding_if_bundled(provider)
            binding = binding_cache[provider]
            if binding is None:
                counts["skippedNonOfficial"] += 1
                continue
            outcome = await restamp_credential(
                db,
                integration,
                cast(Any, credential.kind),
                binding,
                skip_if_stamped=True,
            )
            if outcome is RestampOutcome.STAMPED:
                counts["stamped"] += 1
                try:
                    await log_audit_action(
                        tenant_id=cast(UUID | None, integration.tenant_id),
                        user_id=cast(UUID | None, integration.user_id),
                        action="integration.credential_binding_backfill",
                        resource_type="integration_credential",
                        resource_id=cast(UUID | None, credential.id),
                        outcome="ok",
                        new_value={
                            "kind": str(cast(Any, credential.kind)),
                            "provider": provider,
                            "manifestDigest": binding[CATALOG_MANIFEST_DIGEST_KEY],
                            "secretDeclarationDigest": binding[SECRET_DECLARATION_DIGEST_KEY],
                            "outcome": outcome.value,
                        },
                        required=False,
                        session=db,
                    )
                except Exception:  # pragma: no cover - best effort audit
                    logger.exception("Backfill audit failed for credential %s", credential.id)
            elif outcome is RestampOutcome.UNCHANGED:
                counts["unchanged"] += 1
            elif outcome is RestampOutcome.SKIPPED_REVOKED:
                counts["skippedRevoked"] += 1
            elif outcome is RestampOutcome.ERROR:
                counts["skippedUnreadable"] += 1
            elif outcome is RestampOutcome.MISSING:
                counts["missing"] += 1
        if commit:
            await db.commit()
        if counts["stamped"] or counts["skippedUnreadable"]:
            logger.info("Official credential binding backfill complete: %s", counts)
        else:
            logger.debug("Official credential binding backfill complete: %s", counts)
        return {"status": "completed", **counts}
    except Exception:
        if commit:
            await db.rollback()
        raise


__all__ = ["backfill_official_credential_bindings", "reconcile_official_catalog_baseline"]
