"""Medication dose-event service (W2.0a).

The single write/read seam for :class:`MedicationDoseEvent`. The bridge route
and any future session surface share the same patient-access check, tenant
filter and idempotency rule:

* ``(tenant_id, client_uuid)`` is the outbox identity — a replay returns the
  existing row (never a duplicate, never a 409);
* a patient the caller cannot reach answers **404**, not 403, so the surface
  does not leak whether a foreign patient exists;
* every query is tenant-scoped; the medication must belong to the same
  patient.

Escalation (missed-dose) logic deliberately lives elsewhere (W2.0c); this
module only records what the patient reported.
"""

from __future__ import annotations

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authz.permissions import Permission
from app.core.errors import AuthorizationError, NotFoundError
from app.models.fhir.medication import Medication
from app.models.medication_dose_event import MedicationDoseEvent
from app.models.patient_access_grant import GrantPermission
from app.schemas.dose_event import DoseEventCreate
from app.schemas.user import TokenData
from app.services.audit.audit_service import log_audit_action
from app.services.auth.access import (
    check_patient_access,
    require_principal_permission,
)

logger = logging.getLogger(__name__)


async def _require_patient_access(
    patient_id: UUID,
    actor: TokenData,
    db: AsyncSession,
    required: GrantPermission,
) -> None:
    """Patient access with a 404 on denial (no existence leak)."""
    try:
        await check_patient_access(patient_id, actor, db, required=required)
    except AuthorizationError as exc:
        raise NotFoundError("Patient not found") from exc


async def _find_by_client_uuid(
    db: AsyncSession, tenant_id: UUID, client_uuid: str
) -> MedicationDoseEvent | None:
    result = await db.execute(
        select(MedicationDoseEvent).where(
            MedicationDoseEvent.tenant_id == tenant_id,
            MedicationDoseEvent.client_uuid == client_uuid,
        )
    )
    return result.scalar_one_or_none()


async def create_dose_event(
    db: AsyncSession,
    actor: TokenData,
    data: DoseEventCreate,
    *,
    source: str = "app",
) -> tuple[MedicationDoseEvent, bool]:
    """Record one dose action, idempotent on ``client_uuid``.

    Returns ``(row, created)``: ``created`` is ``False`` when the outbox
    replay found the row it wrote before. A duplicate is a success, never a
    conflict.
    """
    patient_id = data.patient_id
    if patient_id is None:
        raise ValueError("DoseEventCreate.patient_id is required.")

    require_principal_permission(actor, Permission.CLINICAL_WRITE)
    await _require_patient_access(patient_id, actor, db, GrantPermission.WRITE)

    existing = await _find_by_client_uuid(db, actor.tenant_id, data.client_uuid)
    if existing is not None:
        if existing.patient_id != patient_id:
            # The outbox id belongs to another patient's record: hide it.
            raise NotFoundError("Dose event not found")
        return existing, False

    medication = await db.execute(
        select(Medication.id).where(
            Medication.id == data.medication_id,
            Medication.tenant_id == actor.tenant_id,
            Medication.patient_id == patient_id,
            Medication.deleted_at.is_(None),
        )
    )
    if medication.scalar_one_or_none() is None:
        raise NotFoundError("Medication not found for this patient")

    principal_id = getattr(actor, "integration_principal_id", None)
    row = MedicationDoseEvent(
        tenant_id=actor.tenant_id,
        patient_id=patient_id,
        medication_id=data.medication_id,
        scheduled_at=data.scheduled_at,
        status=data.status,
        taken_at=data.taken_at,
        skipped_at=data.skipped_at,
        snoozed_until=data.snoozed_until,
        actor_user_id=actor.user_id,
        actor_integration_principal_id=UUID(str(principal_id)) if principal_id else None,
        source=source,
        note=data.note,
        client_uuid=data.client_uuid,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        # A concurrent replay won the unique ``(tenant_id, client_uuid)``
        # race; resolve to the winner instead of surfacing a conflict.
        existing = await _find_by_client_uuid(db, actor.tenant_id, data.client_uuid)
        if existing is not None and existing.patient_id == patient_id:
            return existing, False
        raise

    # Fail-closed audit: the row and its audit entry commit together, so a
    # dose can never exist unrecorded. The diff is id/code-only — never the
    # note, the measured values or the client payload.
    await log_audit_action(
        tenant_id=actor.tenant_id,
        user_id=actor.user_id,
        action="dose_event.create",
        resource_type="medication_dose_event",
        resource_id=row.id,
        outcome="ok",
        new_value={
            "patient_id": str(patient_id),
            "medication_id": str(data.medication_id),
            "status": data.status.value,
            "source": source,
        },
        required=True,
        session=db,
    )
    await db.commit()
    await db.refresh(row)
    return row, True


async def list_dose_events(
    db: AsyncSession,
    actor: TokenData,
    patient_id: UUID,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 500,
) -> list[MedicationDoseEvent]:
    """The patient's dose events in ``[start, end]``, oldest first."""
    require_principal_permission(actor, Permission.CLINICAL_READ)
    await _require_patient_access(patient_id, actor, db, GrantPermission.READ)

    stmt = select(MedicationDoseEvent).where(
        MedicationDoseEvent.tenant_id == actor.tenant_id,
        MedicationDoseEvent.patient_id == patient_id,
    )
    if start is not None:
        stmt = stmt.where(MedicationDoseEvent.scheduled_at >= start)
    if end is not None:
        stmt = stmt.where(MedicationDoseEvent.scheduled_at <= end)
    limit = max(1, min(int(limit), 1000))
    stmt = stmt.order_by(
        MedicationDoseEvent.scheduled_at.asc(), MedicationDoseEvent.id.asc()
    ).limit(limit)
    result = await db.execute(stmt)
    rows = list(result.scalars().all())
    for row in rows:
        # Per-record read audit, ids/codes only; best-effort (a read already
        # happened, so a failed audit must not turn it into an error).
        await log_audit_action(
            tenant_id=actor.tenant_id,
            user_id=actor.user_id,
            action="dose_event.read",
            resource_type="medication_dose_event",
            resource_id=row.id,
            outcome="ok",
            new_value={
                "patient_id": str(row.patient_id),
                "medication_id": str(row.medication_id),
                "status": row.status.value,
            },
        )
    return rows
