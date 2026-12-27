"""Clinical Event service — the single chokepoint for clinical-event mutations.

Module-level async functions (same style as ``fhir_service``). The endpoint
(``api/v1/endpoints/clinical_events.py``) is a thin HTTP adapter; the FHIR
facade and the import path can also call these so that link-sync, soft-delete,
notification, and access semantics are consistent across every write surface.

Layering: this module imports the ``check_*_access`` helpers from
``app.services.auth.access``. Those helpers raise domain exceptions
(``NotFoundError``/``AuthorizationError``/``ValidationError``) on denial, which
this service lets propagate; the global ``DomainError`` handler maps each to its
HTTP status, so the same code path is reusable from a Celery task or the facade
without coupling to the router (audit C2).
"""

import datetime as _dt
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.authz.permissions import Permission
from app.core.errors import DomainError
from app.models.biomarker_model import (
    BiomarkerDefinition,
    Unit,
)
from app.models.clinical_event import (
    ClinicalEvent,
    ClinicalEventOccurrence,
    ClinicalEventType,
    EventAnatomyLink,
    EventExaminationLink,
    EventObservationLink,
)
from app.models.concept_model import ConceptEdge
from app.models.enums import (
    ClinicalEventStatus,
    ConceptProvenance,
    ConceptRelationType,
    EdgeApprovalStatus,
    EdgeEndpointType,
)
from app.models.fhir.patient import Observation
from app.models.patient_access_grant import GrantPermission
from app.schemas.clinical_event import (
    ClinicalEventCreate,
    ClinicalEventOccurrenceCreate,
    ClinicalEventUpdate,
)
from app.schemas.user import TokenData
from app.services.auth.access import (
    apply_patient_scope,
    check_event_access,
    check_examination_access,
    check_observation_access,
    check_patient_access,
    require_principal_permission,
)

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


async def emit_event_notification(
    event: "ClinicalEvent",
    action: str,
    current_user: TokenData,
) -> None:
    """Emit a clinical-event lifecycle notification (best-effort).

    Failures are logged and never abort the parent write. ``action`` is one of
    ``created`` | ``updated`` | ``resolved`` | ``deleted``. This is the single
    chokepoint for lifecycle notifications across REST, the FHIR facade, and
    the import path.
    """
    from app.models.enums import (
        NotificationCategory,
        NotificationSeverity,
        NotificationSource,
        NotificationType,
        RecipientKind,
    )
    from app.services.notifications.notification_service import emit

    severity = NotificationSeverity.WARNING if action == "deleted" else NotificationSeverity.INFO
    title_map = {
        "created": f"New clinical event: {event.title}",
        "updated": f"Clinical event updated: {event.title}",
        "resolved": f"Clinical event resolved: {event.title}",
        "deleted": f"Clinical event removed: {event.title}",
    }
    body_map = {
        "created": "A new clinical event was recorded.",
        "updated": "A clinical event was updated.",
        "resolved": "A clinical event was marked as resolved.",
        "deleted": "A clinical event was deleted.",
    }
    try:
        await emit(
            source=NotificationSource.CLINICAL,
            type=NotificationType.CLINICAL_EVENT,
            category=NotificationCategory.CLINICAL_EVENT,
            severity=severity,
            title=title_map.get(action, f"Clinical event: {event.title}"),
            body=body_map.get(action, ""),
            patient_id=event.patient_id,
            tenant_id=current_user.tenant_id,
            targets=[{"kind": RecipientKind.PATIENT.value, "id": str(event.patient_id)}],
            payload={
                "event_id": str(event.id),
                "action": action,
                "actions": [
                    {
                        "id": "view",
                        "label": "View event",
                        "type": "link",
                        "url": "/events",
                        "style": "primary",
                    }
                ],
            },
            source_ref={"event_id": str(event.id), "action": action},
            sender_user_id=current_user.user_id,
            link_communication=True,
        )
    except Exception:
        logger.exception("Clinical-event notification emit failed (action=%s)", action)


def _event_eager_loads():
    """The canonical eager-load chain for a fully-serialized ClinicalEvent.

    Centralized so ``list``/``get``/``create``/``update``/``link_*`` all return
    the same relationship depth — previously this chain was duplicated in 5
    places across the endpoint.
    """
    return (
        selectinload(ClinicalEvent.type_entity).selectinload(ClinicalEventType.category_concept),
        selectinload(ClinicalEvent.examination_links).selectinload(
            EventExaminationLink.examination
        ),
        selectinload(ClinicalEvent.observation_links)
        .selectinload(EventObservationLink.observation)
        .selectinload(Observation.biomarker)
        .selectinload(BiomarkerDefinition.preferred_unit),
        selectinload(ClinicalEvent.occurrence_links),
        selectinload(ClinicalEvent.anatomy_links),
    )


async def _refetch_with_relations(db: AsyncSession, event_id: UUID) -> dict[str, Any]:
    """Re-fetch an event with the full eager-load chain and serialize it."""
    result = await db.execute(
        select(ClinicalEvent)
        .where(ClinicalEvent.id == event_id)
        .options(*_event_eager_loads())
        .execution_options(populate_existing=True)
    )
    return result.scalar_one().to_dict()


async def list_events(
    db: AsyncSession,
    current_user: TokenData,
    *,
    patient_id: UUID | None = None,
    examination_id: UUID | None = None,
    status: ClinicalEventStatus | None = None,
    active_on: _dt.date | None = None,
    onset_on: _dt.date | None = None,
    date_range: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List clinical events, tenant-scoped, soft-deletes excluded.

    USER role is restricted to their own patients. ``limit`` is clamped to
    ``MAX_LIMIT``; ``offset`` enables pagination.

    Date filters (mutually composable):

    - ``active_on`` — events whose ``[onset_date, resolved_date]`` interval
      contains the given day. State events (no ``resolved_date``) match if
      ``onset_date <= day``. Powers "what was happening to this patient on X?"
      queries.
    - ``onset_on`` — events whose ``onset_date`` falls on the given calendar day.
    - ``date_range`` — ``"YYYY-MM-DD,YYYY-MM-DD"``: events whose
      ``[onset_date, resolved_date]`` interval overlaps the given range. Used
      for retrospective timeline views.
    """
    limit = max(1, min(limit, MAX_LIMIT))
    offset = max(0, offset)

    query = (
        select(ClinicalEvent)
        .where(
            ClinicalEvent.tenant_id == current_user.tenant_id,
            ClinicalEvent.deleted_at.is_(None),
        )
        .options(*_event_eager_loads())
    )

    if patient_id:
        await check_patient_access(patient_id, current_user, db)
        query = query.where(ClinicalEvent.patient_id == patient_id)
    else:
        # Grant-aware scope (ADR 0054 Phase 2): USER and an assigned-scope
        # MANAGER see own + granted patients only.
        query = await apply_patient_scope(query, ClinicalEvent.patient_id, current_user, db)

    if examination_id:
        query = query.where(
            ClinicalEvent.examination_links.any(
                EventExaminationLink.examination_id == examination_id
            )
        )

    if status:
        query = query.where(ClinicalEvent.status == status)

    # Date filters ----------------------------------------------------------
    if active_on is not None:
        # onset_date <= end_of_day(active_on) AND (resolved_date IS NULL OR resolved_date >= start_of_day)  # noqa: E501 -- long template/message string; reflow when touched
        day_start = _dt.datetime.combine(active_on, _dt.time.min, tzinfo=_dt.UTC)
        day_end = _dt.datetime.combine(active_on, _dt.time.max, tzinfo=_dt.UTC)
        query = query.where(
            ClinicalEvent.onset_date.isnot(None),
            ClinicalEvent.onset_date <= day_end,
            (ClinicalEvent.resolved_date.is_(None)) | (ClinicalEvent.resolved_date >= day_start),
        )

    if onset_on is not None:
        day_start = _dt.datetime.combine(onset_on, _dt.time.min, tzinfo=_dt.UTC)
        day_end = _dt.datetime.combine(onset_on, _dt.time.max, tzinfo=_dt.UTC)
        query = query.where(
            ClinicalEvent.onset_date.isnot(None),
            ClinicalEvent.onset_date >= day_start,
            ClinicalEvent.onset_date <= day_end,
        )

    if date_range is not None:
        range_start_dt, range_end_dt = _parse_date_range(date_range)
        if range_start_dt is not None and range_end_dt is not None:
            # Overlap: event [onset, resolved] intersects [range_start, range_end].
            # State events (resolved IS NULL) are treated as open-ended.
            query = query.where(
                ClinicalEvent.onset_date.isnot(None),
                ClinicalEvent.onset_date <= range_end_dt,
                (ClinicalEvent.resolved_date.is_(None))
                | (ClinicalEvent.resolved_date >= range_start_dt),
            )

    query = (
        query.order_by(
            ClinicalEvent.onset_date.desc().nulls_last(),
            ClinicalEvent.created_at.desc(),
        )
        .limit(limit)
        .offset(offset)
    )

    result = await db.execute(query)
    events = result.scalars().unique().all()
    return [e.to_dict() for e in events]


def _parse_date_range(
    value: str,
) -> tuple[_dt.datetime | None, _dt.datetime | None]:
    """Parse ``"YYYY-MM-DD,YYYY-MM-DD"`` into a (start, end) UTC datetime pair.

    Returns ``(None, None)`` on malformed input; the caller silently skips the
    filter to avoid 500ing on a bad query string.
    """
    if not value or "," not in value:
        return None, None
    parts = value.split(",", 1)
    try:
        start = _dt.date.fromisoformat(parts[0].strip())
        end = _dt.date.fromisoformat(parts[1].strip())
    except ValueError:
        return None, None
    start_dt = _dt.datetime.combine(start, _dt.time.min, tzinfo=_dt.UTC)
    end_dt = _dt.datetime.combine(end, _dt.time.max, tzinfo=_dt.UTC)
    return start_dt, end_dt


async def get_event(db: AsyncSession, event_id: UUID, current_user: TokenData) -> dict[str, Any]:
    """Fetch a single event (access-checked) with full relationships."""
    await check_event_access(event_id, current_user, db)
    return await _refetch_with_relations(db, event_id)


async def create_event(
    db: AsyncSession,
    current_user: TokenData,
    payload: ClinicalEventCreate,
    *,
    source_integration_id: UUID | None = None,
    external_id: str | None = None,
) -> dict[str, Any]:
    """Create an event + initial exam/observation links, notify, and re-fetch.

    Per-link access is checked; links the user can't access are skipped
    (logged) rather than aborting the whole create.

    Integration-sourced dedup (workstream B.1): when **both**
    ``source_integration_id`` and ``external_id`` are supplied, the service
    looks up an existing event with that key for the same patient + tenant
    and returns it as-is rather than creating a duplicate. Mirrors the
    pattern on ``examinations``. UI callers leave both as ``None`` and get
    the original create-always behavior.
    """
    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    await check_patient_access(payload.patient_id, current_user, db, required=GrantPermission.WRITE)

    # The engine passes ``external_id`` as a kwarg; UI callers leave it
    # ``None``. Either way, fall back to ``payload.external_id`` so the
    # dedup key set by the provider on the payload is honored even when the
    # engine forgets to forward it explicitly.
    effective_external_id = external_id or payload.external_id

    if source_integration_id is not None and effective_external_id is not None:
        existing = await _find_integration_event(
            db,
            tenant_id=current_user.tenant_id,
            patient_id=payload.patient_id,
            source_integration_id=source_integration_id,
            external_id=effective_external_id,
        )
        if existing is not None:
            logger.info(
                "create_event: returning existing event %s (dedup hit on "
                "source_integration_id=%s external_id=%r)",
                existing.id,
                source_integration_id,
                effective_external_id,
            )
            return await _refetch_with_relations(db, existing.id)

    # ``external_id`` is part of the schema (so providers can set it on the
    # ``ClinicalEventCreate`` payload they return from ``pull_clinical_events``)
    # but we exclude it from the dump to avoid passing it twice to the ORM
    # constructor (once via event_data spread, once via the explicit kwarg
    # below that mirrors the source_integration_id pattern).
    event_data = payload.model_dump(
        exclude={"examinations", "observations", "external_id", "occurrences"}
    )
    new_event = ClinicalEvent(
        **event_data,
        tenant_id=current_user.tenant_id,
        created_by=current_user.user_id,
        source_integration_id=source_integration_id,
        external_id=effective_external_id,
    )
    db.add(new_event)
    await db.flush()  # assign id

    await _attach_examination_links(db, new_event.id, payload.examinations, current_user)
    await _attach_observation_links(db, new_event.id, payload.observations, current_user)
    _add_occurrences(db, new_event.id, payload.occurrences)

    await db.commit()
    await emit_event_notification(new_event, "created", current_user)
    return await _refetch_with_relations(db, new_event.id)


async def _find_integration_event(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID,
    source_integration_id: UUID,
    external_id: str,
) -> ClinicalEvent | None:
    """Look up an existing integration-sourced event by dedup key.

    The partial unique index ``uq_clinical_event_integration_dedup`` makes
    this lookup fast; in the race window between the SELECT and the
    subsequent INSERT, the index also catches duplicates at the DB layer
    (raising ``IntegrityError``), so concurrent sync attempts can't double-
    insert. Callers that need to handle that race should catch
    ``IntegrityError`` and re-query.
    """
    stmt = select(ClinicalEvent).where(
        ClinicalEvent.tenant_id == tenant_id,
        ClinicalEvent.patient_id == patient_id,
        ClinicalEvent.source_integration_id == source_integration_id,
        ClinicalEvent.external_id == external_id,
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def update_event(
    db: AsyncSession,
    event_id: UUID,
    current_user: TokenData,
    payload: ClinicalEventUpdate,
) -> dict[str, Any]:
    """Partial update with full-replace link sync; notify on resolve/edit."""
    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    event = await check_event_access(event_id, current_user, db, required=GrantPermission.WRITE)

    will_resolve = _detect_resolve_transition(event, payload)

    update_data = payload.model_dump(
        exclude_unset=True, exclude={"examinations", "observations", "occurrences"}
    )
    for key, value in update_data.items():
        setattr(event, key, value)

    if payload.examinations is not None:
        await _sync_examination_links(db, event_id, payload.examinations, current_user)
    if payload.observations is not None:
        await _sync_observation_links(db, event_id, payload.observations, current_user)
    if payload.occurrences is not None:
        await _replace_occurrences(db, event_id, payload.occurrences)

    event.updated_by = current_user.user_id
    # Bump the VersionedMixin version so FHIR meta.versionId advances on each
    # PUT (previously the column was decorative — always 1).
    event.version = (event.version or 1) + 1
    await db.commit()
    await db.refresh(event)

    await emit_event_notification(event, "resolved" if will_resolve else "updated", current_user)
    return await _refetch_with_relations(db, event.id)


async def soft_delete_event(db: AsyncSession, event_id: UUID, current_user: TokenData) -> None:
    """Tombstone an event (set ``deleted_at``) and emit the deletion notice."""
    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    event = await check_event_access(event_id, current_user, db, required=GrantPermission.WRITE)
    event.deleted_at = _dt.datetime.now(_dt.UTC)
    event.updated_by = current_user.user_id
    await db.commit()
    await emit_event_notification(event, "deleted", current_user)


async def link_examination(
    db: AsyncSession,
    event_id: UUID,
    current_user: TokenData,
    examination_id: UUID,
    reason: str | None = None,
) -> dict[str, Any]:
    """Add a single examination link (rejects duplicates)."""
    from fastapi import HTTPException

    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    await check_event_access(event_id, current_user, db, required=GrantPermission.WRITE)
    await check_examination_access(examination_id, current_user, db, required=GrantPermission.WRITE)

    existing = await db.execute(
        select(EventExaminationLink).where(
            EventExaminationLink.event_id == event_id,
            EventExaminationLink.examination_id == examination_id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Examination already linked to this event")

    db.add(
        EventExaminationLink(
            event_id=event_id,
            examination_id=examination_id,
            reason=reason or "Associated visit",
        )
    )
    await db.commit()
    return await _refetch_with_relations(db, event_id)


async def link_observation(
    db: AsyncSession,
    event_id: UUID,
    current_user: TokenData,
    observation_id: UUID,
    notes: str | None = None,
) -> dict[str, Any]:
    """Add a single observation link (rejects duplicates).

    Closes the asymmetry with examinations: previously observation links were
    only manageable via the create/update full-replace payload.
    """
    from fastapi import HTTPException

    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    await check_event_access(event_id, current_user, db, required=GrantPermission.WRITE)
    await check_observation_access(observation_id, current_user, db, required=GrantPermission.WRITE)

    existing = await db.execute(
        select(EventObservationLink).where(
            EventObservationLink.event_id == event_id,
            EventObservationLink.observation_id == observation_id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Observation already linked to this event")

    db.add(EventObservationLink(event_id=event_id, observation_id=observation_id, notes=notes))
    await db.commit()
    return await _refetch_with_relations(db, event_id)


# ---------------------------------------------------------------------------
# Occurrences (Phase 3a)
# ---------------------------------------------------------------------------


def _parse_occurred_at(value: Any) -> _dt.datetime | None:
    """Coerce the wire occurrence timestamp (ISO string or datetime) to UTC."""
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        parsed = value
    elif isinstance(value, _dt.date):
        parsed = _dt.datetime.combine(value, _dt.time.min)
    elif isinstance(value, str):
        try:
            parsed = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=_dt.UTC)


def _occurrence_row(event_id: UUID, item: dict[str, Any]) -> ClinicalEventOccurrence | None:
    """Build one occurrence row from the wire dict, or None when undated."""
    occurred_at = _parse_occurred_at(item.get("occurred_at") or item.get("date"))
    if occurred_at is None:
        return None
    anatomy_id = item.get("anatomy_id")
    try:
        anatomy_uuid = UUID(str(anatomy_id)) if anatomy_id else None
    except (TypeError, ValueError):
        anatomy_uuid = None
    return ClinicalEventOccurrence(
        event_id=event_id,
        occurred_at=occurred_at,
        title=item.get("title"),
        severity=item.get("severity"),
        intensity=item.get("intensity"),
        notes=item.get("notes"),
        anatomy_id=anatomy_uuid,
        metadata_=item.get("metadata") or {},
    )


def _add_occurrences(db: AsyncSession, event_id: UUID, items: list[dict[str, Any]] | None) -> None:
    """Insert occurrence rows for an event (no delete — create path)."""
    for item in items or []:
        row = _occurrence_row(event_id, item)
        if row is not None:
            db.add(row)


async def _replace_occurrences(
    db: AsyncSession, event_id: UUID, items: list[dict[str, Any]] | None
) -> None:
    """Full-replace an event's occurrence rows from the wire list."""
    await db.execute(
        delete(ClinicalEventOccurrence).where(ClinicalEventOccurrence.event_id == event_id)
    )
    _add_occurrences(db, event_id, items)


async def add_occurrence(
    db: AsyncSession,
    event_id: UUID,
    current_user: TokenData,
    payload: ClinicalEventOccurrenceCreate,
) -> dict[str, Any]:
    """Append a discrete occurrence to a journey and re-fetch the event."""
    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    await check_event_access(event_id, current_user, db, required=GrantPermission.WRITE)

    occurrence = ClinicalEventOccurrence(
        event_id=event_id,
        occurred_at=payload.occurred_at,
        title=payload.title,
        severity=payload.severity,
        intensity=payload.intensity,
        notes=payload.notes,
        anatomy_id=payload.anatomy_id,
        metadata_=payload.metadata or {},
    )
    db.add(occurrence)
    await db.commit()
    return await _refetch_with_relations(db, event_id)


async def delete_occurrence(
    db: AsyncSession,
    event_id: UUID,
    occurrence_id: UUID,
    current_user: TokenData,
) -> dict[str, Any]:
    """Remove a single occurrence from a journey (access-checked)."""
    from fastapi import HTTPException

    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    await check_event_access(event_id, current_user, db, required=GrantPermission.WRITE)

    result = await db.execute(
        select(ClinicalEventOccurrence).where(
            ClinicalEventOccurrence.id == occurrence_id,
            ClinicalEventOccurrence.event_id == event_id,
        )
    )
    occurrence = result.scalar_one_or_none()
    if not occurrence:
        raise HTTPException(status_code=404, detail="Occurrence not found")

    await db.delete(occurrence)
    await db.commit()
    return await _refetch_with_relations(db, event_id)


# ---------------------------------------------------------------------------
# Anatomy links (Phase 3b) — promote EventAnatomyLink from dead code
# ---------------------------------------------------------------------------


async def link_anatomy(
    db: AsyncSession,
    event_id: UUID,
    current_user: TokenData,
    anatomy_id: UUID,
    relation_type: str | None = None,
) -> dict[str, Any]:
    """Link an anatomy site to an event (rejects duplicates).

    ``relation_type`` distinguishes ``primary_site`` / ``radiates_to`` /
    ``referred_to``. The (event_id, anatomy_id) pair is unique.
    """
    from fastapi import HTTPException

    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    await check_event_access(event_id, current_user, db, required=GrantPermission.WRITE)

    # Anatomy existence (any tenant — anatomy is reference data).
    from app.models.anatomy_model import AnatomyStructure

    anatomy = (
        await db.execute(select(AnatomyStructure).where(AnatomyStructure.id == anatomy_id))
    ).scalar_one_or_none()
    if not anatomy:
        raise HTTPException(status_code=404, detail="Anatomy structure not found")

    existing = await db.execute(
        select(EventAnatomyLink).where(
            EventAnatomyLink.event_id == event_id,
            EventAnatomyLink.anatomy_id == anatomy_id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Anatomy already linked to this event")

    db.add(
        EventAnatomyLink(
            event_id=event_id,
            anatomy_id=anatomy_id,
            relation_type=relation_type or "primary_site",
        )
    )
    await db.commit()
    return await _refetch_with_relations(db, event_id)


async def unlink_anatomy(
    db: AsyncSession,
    event_id: UUID,
    anatomy_id: UUID,
    current_user: TokenData,
) -> dict[str, Any]:
    """Remove an anatomy link from an event (access-checked)."""
    from fastapi import HTTPException

    require_principal_permission(current_user, Permission.CLINICAL_WRITE)
    await check_event_access(event_id, current_user, db, required=GrantPermission.WRITE)

    result = await db.execute(
        select(EventAnatomyLink).where(
            EventAnatomyLink.event_id == event_id,
            EventAnatomyLink.anatomy_id == anatomy_id,
        )
    )
    link = result.scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=404, detail="Anatomy link not found")

    await db.delete(link)
    await db.commit()
    return await _refetch_with_relations(db, event_id)


# ---------------------------------------------------------------------------
# Journey insights (Phase 4a) — type-driven behavior via ClinicalEventEngine
# ---------------------------------------------------------------------------


async def get_insights(
    db: AsyncSession,
    event_id: UUID,
    current_user: TokenData,
) -> dict[str, Any]:
    """Compute type-driven journey insights for an event.

    Returns the current phase, upcoming/overdue milestones, recommended
    biomarkers (resolved from ``BiomarkerEventCorrelation``), and an overdue
    flag. Pure-computed — no persistence.
    """
    from app.services.clinical.clinical_event_engine import compute_insights

    event = await check_event_access(event_id, current_user, db)

    # Resolve recommended biomarkers + the type template explicitly so the
    # (sync) engine never triggers a lazy load on event.type_entity.
    recommended: list[dict[str, Any]] = []
    type_template = None
    if event.type_id:
        type_template = (
            await db.execute(select(ClinicalEventType).where(ClinicalEventType.id == event.type_id))
        ).scalar_one_or_none()

        # Resolve recommended biomarkers from the concept_edges graph
        # (biomarker MONITORS clinical_event_type), replacing the
        # BiomarkerEventCorrelation table — Phase 3 consolidation.
        mon_edges = (
            (
                await db.execute(
                    select(ConceptEdge).where(
                        ConceptEdge.src_type == EdgeEndpointType.BIOMARKER,
                        ConceptEdge.dst_type == EdgeEndpointType.CLINICAL_EVENT_TYPE,
                        ConceptEdge.dst_id == event.type_id,
                        ConceptEdge.relation == ConceptRelationType.MONITORS,
                        ConceptEdge.status == EdgeApprovalStatus.APPROVED,
                    )
                )
            )
            .scalars()
            .all()
        )
        corr_type_by_bio = {
            e.src_id: (e.properties or {}).get("correlation_type") for e in mon_edges
        }
        bio_ids = list(corr_type_by_bio.keys())

        rows: list = []
        if bio_ids:
            rows = (
                await db.execute(
                    select(BiomarkerDefinition, Unit.symbol.label("unit_symbol"))
                    .outerjoin(Unit, BiomarkerDefinition.preferred_unit_id == Unit.id)
                    .where(BiomarkerDefinition.id.in_(bio_ids))
                )
            ).all()
        for bio, symbol in rows:
            recommended.append(
                {
                    "id": str(bio.id),
                    "slug": bio.slug,
                    "name": bio.name,
                    "preferred_unit_symbol": symbol,
                    "correlation_type": corr_type_by_bio.get(bio.id),
                }
            )

    return compute_insights(
        event, type_template=type_template, recommended_biomarkers=recommended
    ).to_dict()


# ---------------------------------------------------------------------------
# Biomarker ↔ event-type correlations (Phase 4b)
# ---------------------------------------------------------------------------


async def add_correlated_biomarker(
    db: AsyncSession,
    event_type_id: UUID,
    biomarker_id: UUID,
    *,
    actor: TokenData,
    correlation_type: str = "monitoring",
    description: str | None = None,
) -> dict[str, Any]:
    """Link a biomarker to this event type via a concept_edge (MONITORS).

    Idempotent on the (type, biomarker) pair — re-adding updates the
    ``correlation_type``/``description`` (stored on the edge's ``properties``
    JSONB) in place rather than 409-ing. Validates that both the event type and
    biomarker exist. Replaces the BiomarkerEventCorrelation table.
    """
    from fastapi import HTTPException

    require_principal_permission(actor, Permission.CATALOG_CREATE)
    etype = (
        await db.execute(select(ClinicalEventType).where(ClinicalEventType.id == event_type_id))
    ).scalar_one_or_none()
    if not etype:
        raise HTTPException(status_code=404, detail="Clinical event type not found")

    bio = (
        await db.execute(select(BiomarkerDefinition).where(BiomarkerDefinition.id == biomarker_id))
    ).scalar_one_or_none()
    if not bio:
        raise HTTPException(status_code=404, detail="Biomarker not found")

    edge = (
        await db.execute(
            select(ConceptEdge).where(
                ConceptEdge.src_type == EdgeEndpointType.BIOMARKER,
                ConceptEdge.src_id == biomarker_id,
                ConceptEdge.dst_type == EdgeEndpointType.CLINICAL_EVENT_TYPE,
                ConceptEdge.dst_id == event_type_id,
                ConceptEdge.relation == ConceptRelationType.MONITORS,
            )
        )
    ).scalar_one_or_none()
    props = {"correlation_type": correlation_type, "description": description}
    if edge:
        edge.properties = props
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(edge, "properties")
        await db.commit()
        await db.refresh(edge)
        return _correlation_to_dict(edge, bio)

    edge = ConceptEdge(
        src_type=EdgeEndpointType.BIOMARKER,
        src_id=biomarker_id,
        dst_type=EdgeEndpointType.CLINICAL_EVENT_TYPE,
        dst_id=event_type_id,
        relation=ConceptRelationType.MONITORS,
        tenant_id=None,
        source=ConceptProvenance.MANUAL,
        status=EdgeApprovalStatus.APPROVED,
        properties=props,
    )
    db.add(edge)
    await db.commit()
    await db.refresh(edge)
    return _correlation_to_dict(edge, bio)


async def remove_correlated_biomarker(
    db: AsyncSession,
    event_type_id: UUID,
    biomarker_id: UUID,
    *,
    actor: TokenData,
) -> None:
    """Delete the biomarker↔event-type MONITORS edge (404 if not found)."""
    from fastapi import HTTPException

    require_principal_permission(actor, Permission.CATALOG_MODERATE)

    edge = (
        await db.execute(
            select(ConceptEdge).where(
                ConceptEdge.src_type == EdgeEndpointType.BIOMARKER,
                ConceptEdge.src_id == biomarker_id,
                ConceptEdge.dst_type == EdgeEndpointType.CLINICAL_EVENT_TYPE,
                ConceptEdge.dst_id == event_type_id,
                ConceptEdge.relation == ConceptRelationType.MONITORS,
            )
        )
    ).scalar_one_or_none()
    if not edge:
        raise HTTPException(status_code=404, detail="Correlation not found")
    await db.delete(edge)
    await db.commit()


def _correlation_to_dict(edge: ConceptEdge, bio: BiomarkerDefinition) -> dict[str, Any]:
    props = edge.properties or {}
    return {
        "id": str(edge.id),
        "event_type_id": str(edge.dst_id),
        "biomarker_id": str(edge.src_id),
        "correlation_type": props.get("correlation_type"),
        "description": props.get("description"),
        "biomarker": {
            "id": str(bio.id),
            "slug": bio.slug,
            "name": bio.name,
        },
    }


# ---------------------------------------------------------------------------
# Link sync helpers
# ---------------------------------------------------------------------------


def _detect_resolve_transition(event: ClinicalEvent, payload: ClinicalEventUpdate) -> bool:
    """True iff this update flips status to RESOLVED from a non-resolved state."""
    status_dump = payload.model_dump(exclude_unset=True)
    return (
        "status" in status_dump
        and payload.status == ClinicalEventStatus.RESOLVED
        and event.status != ClinicalEventStatus.RESOLVED
    )


async def _attach_examination_links(
    db: AsyncSession,
    event_id: UUID,
    links: list[Any] | None,
    current_user: TokenData,
) -> None:
    """Add initial examination links at create time (best-effort per link).

    Per-link access is checked; failures are logged and skipped rather than
    aborting the create.
    """
    from fastapi import HTTPException

    if not links:
        return
    for link in links:
        try:
            await check_examination_access(link.examination_id, current_user, db)
            db.add(
                EventExaminationLink(
                    event_id=event_id,
                    examination_id=link.examination_id,
                    reason=link.reason or "Initial association",
                )
            )
        except (HTTPException, DomainError):
            logger.warning(
                "Skipping examination link %s: access denied or not found",
                link.examination_id,
            )


async def _attach_observation_links(
    db: AsyncSession,
    event_id: UUID,
    links: list[Any] | None,
    current_user: TokenData,
) -> None:
    """Add initial observation links at create time (best-effort per link)."""
    from fastapi import HTTPException

    if not links:
        return
    for link in links:
        try:
            await check_observation_access(link.observation_id, current_user, db)
            db.add(
                EventObservationLink(
                    event_id=event_id,
                    observation_id=link.observation_id,
                    notes=link.notes,
                )
            )
        except (HTTPException, DomainError):
            logger.warning(
                "Skipping observation link %s: access denied or not found",
                link.observation_id,
            )


async def _sync_examination_links(
    db: AsyncSession,
    event_id: UUID,
    new_links: list[Any],
    current_user: TokenData,
) -> None:
    """Full-replace sync: remove links not in the new list, add/update the rest.

    Reuses the loaded relationship if present, otherwise loads it.
    """
    from fastapi import HTTPException

    event = (
        await db.execute(
            select(ClinicalEvent)
            .where(ClinicalEvent.id == event_id)
            .options(selectinload(ClinicalEvent.examination_links))
        )
    ).scalar_one()

    current = {link.examination_id: link for link in event.examination_links}
    new_ids = {link.examination_id for link in new_links}

    for exam_id in list(current.keys()):
        if exam_id not in new_ids:
            await db.delete(current[exam_id])

    for link in new_links:
        if link.examination_id in current:
            current[link.examination_id].reason = link.reason
            continue
        try:
            await check_examination_access(link.examination_id, current_user, db)
            db.add(
                EventExaminationLink(
                    event_id=event_id,
                    examination_id=link.examination_id,
                    reason=link.reason or "Associated visit",
                )
            )
        except (HTTPException, DomainError):
            logger.warning(
                "Skipping examination link %s: access denied or not found",
                link.examination_id,
            )


async def _sync_observation_links(
    db: AsyncSession,
    event_id: UUID,
    new_links: list[Any],
    current_user: TokenData,
) -> None:
    """Full-replace sync for observation links (mirrors examination sync)."""
    from fastapi import HTTPException

    event = (
        await db.execute(
            select(ClinicalEvent)
            .where(ClinicalEvent.id == event_id)
            .options(selectinload(ClinicalEvent.observation_links))
        )
    ).scalar_one()

    current = {link.observation_id: link for link in event.observation_links}
    new_ids = {link.observation_id for link in new_links}

    for obs_id in list(current.keys()):
        if obs_id not in new_ids:
            await db.delete(current[obs_id])

    for link in new_links:
        if link.observation_id in current:
            current[link.observation_id].notes = link.notes
            continue
        try:
            await check_observation_access(link.observation_id, current_user, db)
            db.add(
                EventObservationLink(
                    event_id=event_id,
                    observation_id=link.observation_id,
                    notes=link.notes,
                )
            )
        except (HTTPException, DomainError):
            logger.warning(
                "Skipping observation link %s: access denied or not found",
                link.observation_id,
            )
