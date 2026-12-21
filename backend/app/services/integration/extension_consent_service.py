"""The version-bound consent model (plan 7 W3 — ADR-0040 consent law).

Consent binds to a manifest DIGEST: the imported lane through
``extension_source_versions.digest`` and official bundled T1 entries through
``catalog_entry_versions.manifest_digest`` — one shared ledger
(``extension_consents``) with a CHECK enforcing exactly one target column.
An upgraded extension re-prompts for what is new, while capabilities that did
not change carry their grants forward as new rows (the browser-permission
model). The 8C change-summary surface renders the delta between the RUNNING
version's declared capabilities and the incoming version's — new capabilities
demand a decision, unchanged ones stay granted, and removed ones are reported
without re-prompting.

x-secret slots seal PER VERSION through the existing credential seam for the
imported lane: the sealed payload carries the version digest it was sealed
for, so an upgrade reports the slots stale instead of silently reusing secret
material resolved for content that is no longer running. Official T1 entries
use the immutable ``catalog_entry_versions`` row and the separate
``_catalog_*`` credential binding instead (never these imported-lane helpers).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions import lifecycle
from app.extensions.errors import ExtensionError
from app.models.enums import ExtensionConsentDecision, ExtensionVersionStatus
from app.models.extension_catalog_model import CatalogEntryVersion
from app.models.extension_source_model import (
    ExtensionConsent,
    ExtensionSource,
    ExtensionSourceVersion,
)

DECIDED_BY_CARRY_OVER = "carry-over"
ConsentVersion = ExtensionSourceVersion | CatalogEntryVersion


@dataclass(frozen=True)
class ConsentTarget:
    """The normalized consent target shared by both version lanes."""

    column_name: str
    id: UUID
    digest: str
    envelope: dict[str, Any]
    official: bool
    status: ExtensionVersionStatus | None
    extension_id: str
    source_id: UUID | None = None


def _envelope_of(version: ConsentVersion) -> dict[str, Any]:
    raw = cast(Mapping[str, Any] | None, version.envelope)
    return dict(raw) if isinstance(raw, Mapping) else {}


def resolve_consent_target(
    *,
    version: ConsentVersion | None = None,
    catalog_entry_version: CatalogEntryVersion | None = None,
) -> ConsentTarget:
    """Validate exactly one consent target and normalize it for shared helpers.

    ``version`` accepts either lane's row (imported ``ExtensionSourceVersion``
    or official ``CatalogEntryVersion``) for backward compatibility; passing
    both ``version`` and ``catalog_entry_version`` (or neither) is the typed
    ``invalid``.
    """
    if (version is None) == (catalog_entry_version is None):
        raise ExtensionError(
            "invalid",
            "exactly one consent target (version or catalog_entry_version) is required",
        )
    target = version if version is not None else catalog_entry_version
    if isinstance(target, CatalogEntryVersion):
        envelope = _envelope_of(target)
        return ConsentTarget(
            column_name="catalog_entry_version_id",
            id=cast(UUID, target.id),
            digest=cast(str, target.manifest_digest),
            envelope=envelope,
            official=True,
            status=None,
            extension_id=cast(str, target.extension_id),
        )
    if isinstance(target, ExtensionSourceVersion):
        envelope = _envelope_of(target)
        return ConsentTarget(
            column_name="version_id",
            id=cast(UUID, target.id),
            digest=cast(str, target.digest),
            envelope=envelope,
            official=False,
            status=cast(ExtensionVersionStatus | None, target.status),
            extension_id=str(envelope.get("id") or ""),
            source_id=cast(UUID, target.source_id),
        )
    raise ExtensionError("invalid", "unsupported consent target")


def _target_for(version: ConsentVersion) -> ConsentTarget:
    if isinstance(version, CatalogEntryVersion):
        return resolve_consent_target(catalog_entry_version=version)
    return resolve_consent_target(version=version)


def _consent_column(target: ConsentTarget):
    if target.column_name == "catalog_entry_version_id":
        return ExtensionConsent.catalog_entry_version_id
    return ExtensionConsent.version_id


def declared_capabilities(version: ConsentVersion) -> set[str]:
    raw_capabilities = _envelope_of(version).get("capabilities") or []
    return {str(capability) for capability in raw_capabilities}


def disclosure_for(version: ConsentVersion) -> dict[str, str]:
    """The tier's disclosure VERBATIM from the vendored charter, with its
    key — the surface renders this text, never a paraphrase. Official T1
    bundled code has no import disclosure; imported rows keep the charter
    text unchanged."""
    if isinstance(version, CatalogEntryVersion):
        return {}
    text, key = lifecycle.disclosure_for_tier(_imported_tier(version))
    return {"disclosureKey": key, "disclosure": text}


def _imported_tier(version: ExtensionSourceVersion) -> str:
    from app.extensions import contract

    return contract.derive_tier(_envelope_of(version), bundled=False)


def _decision_value(raw: Any) -> str:
    if isinstance(raw, ExtensionConsentDecision):
        return raw.value
    return str(raw)


async def _decision_rows_for_target(
    db: AsyncSession, *, tenant_id: UUID, user_id: UUID, target: ConsentTarget
) -> dict[str, str]:
    rows = (
        (
            await db.execute(
                select(ExtensionConsent).where(
                    ExtensionConsent.tenant_id == tenant_id,
                    ExtensionConsent.user_id == user_id,
                    _consent_column(target) == target.id,
                )
            )
        )
        .scalars()
        .all()
    )
    return {str(row.capability): _decision_value(row.decision) for row in rows}


async def _extension_version_history(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    official: bool,
    extension_id: str,
    source_id: UUID | None = None,
    exclude_id: UUID | None = None,
) -> list[ConsentVersion]:
    """The extension's content-version history, newest first, scoped per lane.

    Official history stays within one extension's ``catalog_entry_versions``;
    imported history is scoped to the incoming version's ``source_id`` and
    that source's owning tenant (or a system-level source with
    ``tenant_id IS NULL``, which is shared catalog content visible to every
    tenant) so another tenant-owned source can never leak decisions into
    effective decisions or carry-over. Consent rows themselves remain strictly
    tenant-scoped.
    """
    if official:
        stmt = select(CatalogEntryVersion).where(CatalogEntryVersion.extension_id == extension_id)
        if exclude_id is not None:
            stmt = stmt.where(CatalogEntryVersion.id != exclude_id)
        stmt = stmt.order_by(CatalogEntryVersion.created_at.desc(), CatalogEntryVersion.id.desc())
        return list((await db.execute(stmt)).scalars().all())
    if not extension_id or source_id is None:
        return []
    stmt = (
        select(ExtensionSourceVersion)
        .join(ExtensionSource, ExtensionSourceVersion.source_id == ExtensionSource.id)
        .where(
            ExtensionSourceVersion.source_id == source_id,
            or_(
                ExtensionSource.tenant_id == tenant_id,
                ExtensionSource.tenant_id.is_(None),
            ),
            ExtensionSourceVersion.envelope["id"].astext == extension_id,
        )
    )
    if exclude_id is not None:
        stmt = stmt.where(ExtensionSourceVersion.id != exclude_id)
    stmt = stmt.order_by(
        ExtensionSourceVersion.first_seen_at.desc(),
        ExtensionSourceVersion.created_at.desc(),
        ExtensionSourceVersion.id.desc(),
    )
    return list((await db.execute(stmt)).scalars().all())


def _history_running_capabilities(history: list[ConsentVersion]) -> set[str]:
    return declared_capabilities(history[0]) if history else set()


async def resolve_effective_decisions(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    user_id: UUID,
    version: ConsentVersion | None = None,
    catalog_entry_version: CatalogEntryVersion | None = None,
    extension_id: str | None = None,
    official: bool | None = None,
    declared: set[str] | frozenset[str] | None = None,
    running: ConsentVersion | None = None,
) -> dict[str, str]:
    """Resolve the effective decisions for one content version.

    Current explicit rows win. For capabilities not decided on the target,
    an unchanged declared capability inherits the most recent prior decision
    operating on the extension's content-version history (newest to oldest):
    only capabilities declared by the immediately preceding/running version
    are eligible, the first explicit decision row encountered decides
    (including a denial, so an explicit denial is never resurrected by an
    older grant), and a capability removed in the previous version and
    re-added later is not eligible and needs fresh consent. All consent reads
    are tenant-scoped; imported history is additionally source-scoped.
    """
    target: ConsentTarget | None = None
    target_version: ConsentVersion | None = None
    if version is not None or catalog_entry_version is not None:
        target = resolve_consent_target(
            version=version, catalog_entry_version=catalog_entry_version
        )
        target_version = cast(
            ConsentVersion, version if version is not None else catalog_entry_version
        )
        declared_set = declared_capabilities(target_version) if declared is None else set(declared)
        target_official = target.official
        target_extension_id = target.extension_id
        target_id: UUID | None = target.id
        target_source_id: UUID | None = target.source_id
    else:
        if extension_id is None or official is None:
            raise ExtensionError(
                "invalid",
                "effective decisions require a version target or extension_id with lane",
            )
        declared_set = set(declared or ())
        target_official = official
        target_extension_id = extension_id
        target_id = None
        target_source_id = None

    current = (
        await _decision_rows_for_target(db, tenant_id=tenant_id, user_id=user_id, target=target)
        if target is not None
        else {}
    )
    history = await _extension_version_history(
        db,
        tenant_id=tenant_id,
        official=target_official,
        extension_id=target_extension_id,
        source_id=target_source_id,
        exclude_id=target_id,
    )
    if running is not None:
        running_target = _target_for(running)
        if running_target.official != target_official:
            raise ExtensionError(
                "invalid",
                "effective decisions require running and incoming versions in the same lane",
            )
        if not target_official and running_target.source_id != target_source_id:
            raise ExtensionError(
                "invalid",
                "effective decisions require running and incoming versions "
                "from the same imported source",
            )
        if not target_official and not any(item.id == running.id for item in history):
            raise ExtensionError(
                "invalid",
                "running version is not in the incoming version's imported history",
            )
        history = [running] + [item for item in history if item.id != running.id]

    eligible = declared_set & _history_running_capabilities(history)
    remaining = set(eligible)
    previous: dict[str, str] = {}
    for prior in history:
        if not remaining:
            break
        prior_target = _target_for(prior)
        decisions = await _decision_rows_for_target(
            db, tenant_id=tenant_id, user_id=user_id, target=prior_target
        )
        if not decisions:
            continue
        for capability in sorted(remaining):
            if capability in decisions:
                previous[capability] = decisions[capability]
                remaining.discard(capability)

    effective = {
        capability: decision
        for capability, decision in previous.items()
        if capability in declared_set
    }
    effective.update(
        {
            capability: decision
            for capability, decision in current.items()
            if capability in declared_set
        }
    )
    return effective


async def consent_delta(
    db: AsyncSession,
    *,
    user_id: UUID,
    tenant_id: UUID,
    incoming: ConsentVersion,
    running: ConsentVersion | None,
) -> dict[str, Any]:
    """The 8C change-summary: what changed between the running digest and
    the incoming one, which capabilities need a decision, and which grants
    survive unchanged. Works for imported or official targets; both must be
    in the same consent lane."""
    incoming_target = _target_for(incoming)
    running_target = _target_for(running) if running else None
    if running_target is not None and running_target.official != incoming_target.official:
        raise ExtensionError(
            "invalid",
            "consent delta requires running and incoming versions in the same lane",
        )
    incoming_caps = declared_capabilities(incoming)
    running_caps = declared_capabilities(running) if running else set()
    grants: set[str] = set()
    if running is not None:
        effective = await resolve_effective_decisions(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            version=incoming,
            running=running,
        )
        grants = {
            capability
            for capability, decision in effective.items()
            if decision == ExtensionConsentDecision.GRANTED.value
        }
    running_envelope = _envelope_of(running) if running else {}
    incoming_envelope = _envelope_of(incoming)

    added = sorted(incoming_caps - running_caps)
    removed = sorted(running_caps - incoming_caps)
    unchanged = sorted(incoming_caps & running_caps)
    return {
        "versionId": str(incoming.id),
        "incomingDigest": incoming_target.digest,
        "runningDigest": running_target.digest if running_target else None,
        "version": {
            "from": running_envelope.get("version") if running else None,
            "to": incoming_envelope.get("version"),
        },
        "capabilitiesAdded": added,
        "capabilitiesRemoved": removed,
        "capabilitiesUnchanged": unchanged,
        "keptGrants": sorted(capability for capability in unchanged if capability in grants),
        "requiresReConsent": bool(added),
        "status": incoming_target.status.value if incoming_target.status else None,
        **disclosure_for(incoming),
    }


async def granted_capabilities(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    user_id: UUID,
    version: ConsentVersion | None = None,
    catalog_entry_version: CatalogEntryVersion | None = None,
) -> set[str]:
    target = resolve_consent_target(version=version, catalog_entry_version=catalog_entry_version)
    column = _consent_column(target)
    rows = (
        (
            await db.execute(
                select(ExtensionConsent).where(
                    ExtensionConsent.tenant_id == tenant_id,
                    ExtensionConsent.user_id == user_id,
                    column == target.id,
                    ExtensionConsent.decision == ExtensionConsentDecision.GRANTED,
                )
            )
        )
        .scalars()
        .all()
    )
    return {str(row.capability) for row in rows}


async def record_decisions(
    db: AsyncSession,
    *,
    user_id: UUID,
    tenant_id: UUID,
    version: ConsentVersion | None = None,
    catalog_entry_version: CatalogEntryVersion | None = None,
    decisions: dict[str, str],
    decided_by: UUID | None,
    echo: dict[str, Any] | None = None,
) -> list[ExtensionConsent]:
    """Write one consent row per (user, target, capability).

    The host-derived consent echo is verified FIRST (a forged version is
    refused typed); every decided capability must be declared by the
    target's envelope — deciding an undeclared capability is the typed
    ``invalid``. Decisions never carry over silently: they bind to THIS
    digest. The target is either the imported version or the official
    catalog-entry version (exactly one).
    """
    target = resolve_consent_target(version=version, catalog_entry_version=catalog_entry_version)
    if echo is not None:
        lifecycle.verify_consent_echo(echo, target.envelope, target.digest)
    declared = declared_capabilities_from_envelope(target.envelope)
    unknown = sorted(set(decisions) - declared)
    if unknown:
        raise ExtensionError(
            "invalid",
            f"capabilities {unknown} are not declared by version "
            f"{(target.envelope or {}).get('version')!r} — refusing to record",
        )
    column = _consent_column(target)
    decided_values: dict[str, str] = {}
    validated: list[tuple[str, ExtensionConsentDecision]] = []
    now = datetime.now(UTC)
    for capability, raw in sorted(decisions.items()):
        try:
            decision = ExtensionConsentDecision(raw)
        except ValueError:
            raise ExtensionError(
                "invalid",
                f"consent decision must be one of "
                f"{[member.value for member in ExtensionConsentDecision]} — got {raw!r}",
            ) from None
        validated.append((capability, decision))
        decided_values[capability] = decision.value
    if not validated:
        return []
    target_kwargs = (
        {"catalog_entry_version_id": target.id} if target.official else {"version_id": target.id}
    )
    conflict_constraint = (
        "uq_extension_consents_user_catalog_cap"
        if target.official
        else "uq_extension_consents_user_version_cap"
    )
    for capability, decision in validated:
        stmt = (
            pg_insert(ExtensionConsent)
            .values(
                id=uuid4(),
                tenant_id=tenant_id,
                user_id=user_id,
                capability=capability,
                decision=decision,
                scope_json={},
                decided_at=now,
                decided_by=decided_by,
                **target_kwargs,
            )
            .on_conflict_do_update(
                constraint=conflict_constraint,
                set_={
                    "decision": decision,
                    "decided_at": now,
                    "decided_by": decided_by,
                },
            )
        )
        await db.execute(stmt)
    await db.flush()
    rows = list(
        (
            await db.execute(
                select(ExtensionConsent)
                .where(
                    ExtensionConsent.tenant_id == tenant_id,
                    ExtensionConsent.user_id == user_id,
                    column == target.id,
                    ExtensionConsent.capability.in_(sorted(decided_values)),
                )
                .order_by(ExtensionConsent.capability)
            )
        )
        .scalars()
        .all()
    )
    if rows and target.official:
        from app.services.audit.audit_service import log_audit_action

        await log_audit_action(
            tenant_id=tenant_id,
            user_id=decided_by or user_id,
            action="integration.consent_recorded",
            resource_type="catalog_entry_version",
            resource_id=target.id,
            outcome="ok",
            new_value={
                "extensionId": target.extension_id,
                "manifestDigest": target.digest,
                "decisions": decided_values,
            },
            required=True,
            session=db,
        )
    return rows


def declared_capabilities_from_envelope(envelope: Mapping[str, Any]) -> set[str]:
    raw_capabilities = (envelope or {}).get("capabilities") or []
    return {str(capability) for capability in raw_capabilities}


async def carry_over_grants(
    db: AsyncSession,
    *,
    user_id: UUID,
    tenant_id: UUID,
    running: ConsentVersion | None = None,
    incoming: ConsentVersion | None = None,
    catalog_entry_version: CatalogEntryVersion | None = None,
    declared: set[str] | frozenset[str] | None = None,
    exclude_capabilities: set[str] | None = None,
) -> list[ExtensionConsent]:
    """Persist carried GRANTED rows for unchanged capabilities on the new digest.

    Uses the canonical :func:`resolve_effective_decisions` semantics: only
    capabilities declared by the immediately preceding/running version inherit
    the most recent prior decision, current explicit rows and excluded
    capabilities are never overwritten, and an explicit denial is never
    resurrected as a grant. Works for both lanes; the official carry-over is
    audited in the same transaction.
    """
    if incoming is not None and catalog_entry_version is not None:
        raise ExtensionError(
            "invalid",
            "carry-over accepts exactly one incoming target",
        )
    target_version = incoming if incoming is not None else catalog_entry_version
    if target_version is None:
        raise ExtensionError(
            "invalid",
            "carry-over requires an incoming version or catalog_entry_version",
        )
    target = _target_for(target_version)
    declared_set = set(declared) if declared is not None else declared_capabilities(target_version)
    if isinstance(target_version, CatalogEntryVersion):
        effective = await resolve_effective_decisions(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            catalog_entry_version=target_version,
            declared=declared_set,
            running=running,
        )
    else:
        effective = await resolve_effective_decisions(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            version=target_version,
            declared=declared_set,
            running=running,
        )
    current = await _decision_rows_for_target(
        db, tenant_id=tenant_id, user_id=user_id, target=target
    )
    undecided = declared_set - set(current)
    if exclude_capabilities:
        undecided -= set(exclude_capabilities)
    granted = sorted(
        capability
        for capability in undecided
        if effective.get(capability) == ExtensionConsentDecision.GRANTED.value
    )
    if not granted:
        return []
    now = datetime.now(UTC)
    values = [
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "user_id": user_id,
            "version_id": target.id if not target.official else None,
            "catalog_entry_version_id": target.id if target.official else None,
            "capability": capability,
            "decision": ExtensionConsentDecision.GRANTED,
            "scope_json": {},
            "decided_at": now,
            "decided_by": None,
        }
        for capability in granted
    ]
    index_elements = (
        ["user_id", "catalog_entry_version_id", "capability"]
        if target.official
        else ["user_id", "version_id", "capability"]
    )
    inserted_ids = list(
        (
            await db.execute(
                pg_insert(ExtensionConsent)
                .values(values)
                .on_conflict_do_nothing(index_elements=index_elements)
                .returning(ExtensionConsent.id)
            )
        )
        .scalars()
        .all()
    )
    if not inserted_ids:
        return []
    rows = list(
        (
            await db.execute(
                select(ExtensionConsent)
                .where(
                    ExtensionConsent.tenant_id == tenant_id,
                    ExtensionConsent.id.in_(inserted_ids),
                )
                .order_by(ExtensionConsent.capability)
            )
        )
        .scalars()
        .all()
    )
    if rows and target.official:
        from app.services.audit.audit_service import log_audit_action

        await log_audit_action(
            tenant_id=tenant_id,
            user_id=user_id,
            action="integration.consent_recorded",
            resource_type="catalog_entry_version",
            resource_id=cast(UUID, target.id),
            outcome="ok",
            new_value={
                "extensionId": target.extension_id,
                "manifestDigest": target.digest,
                "carriedOver": sorted(str(row.capability) for row in rows),
                "decidedBy": DECIDED_BY_CARRY_OVER,
            },
            required=True,
            session=db,
        )
    return rows


async def create_baseline_grants(
    db: AsyncSession,
    *,
    user_id: UUID,
    tenant_id: UUID,
    catalog_entry_version: CatalogEntryVersion,
    decided_at: datetime | None = None,
) -> list[ExtensionConsent]:
    """One-time pre-ledger baseline grants for an official catalog version.

    Only runs when the user has NO consent rows yet for this baseline version
    (existing explicit decisions stay untouched); writes GRANTED rows for the
    target's declared capabilities with ``decided_by=None`` and audits
    ``integration.consent_baseline`` in the same transaction.

    Callers outside baseline reconciliation must hold the singleton
    ``integration_catalog_state`` row lock (or otherwise serialize) around
    this call: the initial existence check is a fast path while the inserts
    themselves are ``ON CONFLICT DO NOTHING`` so a concurrent duplicate never
    raises a unique violation and never auto-grants on top of an explicit row
    committed by the lock holder.
    """
    if not isinstance(catalog_entry_version, CatalogEntryVersion):
        raise ExtensionError("invalid", "baseline grants require a catalog entry version")
    existing = (
        await db.execute(
            select(ExtensionConsent.id)
            .where(
                ExtensionConsent.tenant_id == tenant_id,
                ExtensionConsent.user_id == user_id,
                ExtensionConsent.catalog_entry_version_id == catalog_entry_version.id,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return []
    capabilities = sorted(declared_capabilities(catalog_entry_version))
    if not capabilities:
        return []
    now = decided_at or datetime.now(UTC)
    values: list[dict[str, Any]] = []
    for capability in capabilities:
        values.append(
            {
                "id": uuid4(),
                "tenant_id": tenant_id,
                "user_id": user_id,
                "version_id": None,
                "catalog_entry_version_id": catalog_entry_version.id,
                "capability": capability,
                "decision": ExtensionConsentDecision.GRANTED,
                "scope_json": {},
                "decided_at": now,
                "decided_by": None,
            }
        )
    inserted_ids: list[UUID] = list(
        (
            await db.execute(
                pg_insert(ExtensionConsent)
                .values(values)
                .on_conflict_do_nothing(
                    index_elements=["user_id", "catalog_entry_version_id", "capability"]
                )
                .returning(ExtensionConsent.id)
            )
        )
        .scalars()
        .all()
    )
    if not inserted_ids:
        return []
    rows = list(
        (
            await db.execute(
                select(ExtensionConsent)
                .where(
                    ExtensionConsent.tenant_id == tenant_id,
                    ExtensionConsent.id.in_(inserted_ids),
                )
                .order_by(ExtensionConsent.capability)
            )
        )
        .scalars()
        .all()
    )
    inserted_capabilities = sorted(str(row.capability) for row in rows)
    from app.services.audit.audit_service import log_audit_action

    await log_audit_action(
        tenant_id=tenant_id,
        user_id=user_id,
        action="integration.consent_baseline",
        resource_type="catalog_entry_version",
        resource_id=cast(UUID, catalog_entry_version.id),
        outcome="ok",
        new_value={
            "extensionId": catalog_entry_version.extension_id,
            "manifestDigest": catalog_entry_version.manifest_digest,
            "version": catalog_entry_version.version,
            "capabilities": inserted_capabilities,
            "decidedBy": None,
        },
        required=True,
        session=db,
    )
    return rows


async def pending_consents(
    db: AsyncSession, *, user_id: UUID, tenant_id: UUID
) -> list[dict[str, Any]]:
    """Approved versions with no consent rows yet for this user — the
    consent inbox the 8C surface renders. Imported lane only (official
    consent is driven by the install/enable/update flow, never this inbox)."""
    versions = (
        (
            await db.execute(
                select(ExtensionSourceVersion)
                .join(ExtensionSource, ExtensionSourceVersion.source_id == ExtensionSource.id)
                .where(
                    ExtensionSourceVersion.status == ExtensionVersionStatus.APPROVED,
                    or_(
                        ExtensionSource.tenant_id == tenant_id,
                        ExtensionSource.tenant_id.is_(None),
                    ),
                )
                .order_by(ExtensionSourceVersion.first_seen_at.desc())
            )
        )
        .scalars()
        .all()
    )
    pending: list[dict[str, Any]] = []
    for version in versions:
        decided = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.tenant_id == tenant_id,
                        ExtensionConsent.user_id == user_id,
                        ExtensionConsent.version_id == version.id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if decided is not None:
            continue
        pending.append(
            {
                "versionId": str(version.id),
                "digest": version.digest,
                "extensionId": (version.envelope or {}).get("id"),
                "version": (version.envelope or {}).get("version"),
                "capabilities": sorted(declared_capabilities(version)),
                **disclosure_for(version),
            }
        )
    return pending


def declared_secret_slots(version: ExtensionSourceVersion) -> list[dict[str, Any]]:
    """The version's x-secret declarations: manifest ``secrets[]`` slots and
    ``configSchema`` properties marked ``x-secret: true`` — slot NAMES only,
    never values (the x-secret law). Imported lane only."""
    envelope: Mapping[str, Any] = _envelope_of(version)
    slots: dict[str, dict[str, Any]] = {}
    for entry in envelope.get("secrets") or []:
        if isinstance(entry, dict) and entry.get("id"):
            slots[str(entry["id"])] = {
                "slot": str(entry["id"]),
                "purpose": entry.get("purpose"),
                "domains": [str(domain) for domain in entry.get("domains") or []],
            }
    properties = ((envelope.get("configSchema") or {}).get("properties")) or {}
    for name, field in properties.items():
        if isinstance(field, dict) and field.get("x-secret") is True:
            slots.setdefault(str(name), {"slot": str(name), "purpose": None, "domains": []})
    return sorted(slots.values(), key=lambda slot: slot["slot"])


VERSION_DIGEST_KEY = "_version_digest"


def stamp_version_secrets(payload: dict[str, Any], version: ExtensionSourceVersion) -> dict:
    """The per-version seal stamp: the credential payload records the digest
    it was sealed FOR (the config-flow/consent flow seals through the
    existing credential seam with this payload). Imported lane only —
    official T1 uses the ``_catalog_*`` binding from ``integration_credentials``."""
    return {**payload, VERSION_DIGEST_KEY: version.digest}


def version_secret_state(
    stored_payload: dict[str, Any] | None, version: ExtensionSourceVersion
) -> str:
    """``missing`` (no sealed payload), ``stale`` (sealed for a different
    digest — an upgrade must re-bind), or ``sealed`` (bound to THIS
    digest). Imported lane only."""
    if not stored_payload:
        return "missing"
    if stored_payload.get(VERSION_DIGEST_KEY) != version.digest:
        return "stale"
    return "sealed"
