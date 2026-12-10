from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.enums import Role
from app.models.patient_access_grant import GrantPermission
from app.schemas.user import TokenData
from app.services.audit.audit_service import audit_read, log_audit_action
from app.services.auth.access import check_patient_access
from app.services.fhir.fhir_service import (
    create_observation,
    delete_observation,
    enrich_observation_payload,
    get_observation,
    list_observations,
    update_observation,
)

router = APIRouter(prefix="/observations", tags=["observations"])


@router.get("")
async def list_observations_endpoint(
    patient_id: str = Query(None),
    code: str = Query(None),
    start_date: str = Query(None),
    end_date: str = Query(None),
    limit: int = Query(100),
    offset: int = Query(0),
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List observations (with filtering and pagination)"""
    if patient_id:
        await check_patient_access(patient_id, current_user, db)
    elif current_user.role == Role.USER.value:
        return {"items": [], "total": 0}

    observations = await list_observations(
        current_user.tenant_id,
        patient_id,
        code,
        start_date,
        end_date,
        limit=limit,
        offset=offset,
    )
    return observations


@router.post("")
async def create_observation_endpoint(
    observation_data: dict,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Create a new observation"""
    patient_id = observation_data.get("patient_id")
    subject = observation_data.get("subject", {})
    if not patient_id and subject and "reference" in subject:
        ref = subject["reference"]
        if "Patient/" in ref:
            patient_id = ref.split("/")[-1]

    if patient_id:
        await check_patient_access(patient_id, current_user, db, required=GrantPermission.WRITE)
    elif current_user.role == Role.USER.value:
        raise HTTPException(status_code=400, detail="Patient reference required")

    if patient_id and not subject:
        observation_data["subject"] = {"reference": f"Patient/{patient_id}"}

    observation = await create_observation(observation_data, current_user.tenant_id)
    await log_audit_action(
        required=True,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="create_observation",
        resource_type="Observation",
        resource_id=getattr(observation, "id", None),
        new_value=observation_data,
    )
    return observation


@router.put("/{observation_id}")
async def update_observation_endpoint(
    observation_id: str,
    updates: dict,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update an existing observation's mutable fields (value, unit,
    effective_datetime, method, comment). Identity fields (biomarker_id,
    patient_id, code, subject) are not patched — re-assigning a biomarker
    requires delete + re-create.
    """
    existing = await get_observation(observation_id, current_user.tenant_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Observation not found")

    # Patient-scoped row-level check (grant-aware; narrows an assigned MANAGER too).
    patient_id = existing.patient_id
    if patient_id:
        await check_patient_access(
            str(patient_id), current_user, db, required=GrantPermission.WRITE
        )

    updated = await update_observation(observation_id, updates, current_user.tenant_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Observation not found")
    await log_audit_action(
        required=True,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="update_observation",
        resource_type="Observation",
        resource_id=observation_id,
        new_value=updates,
    )
    return updated


@router.get("/{observation_id}")
@audit_read("Observation", id_param="observation_id")
async def get_observation_endpoint(
    observation_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get observation by ID (tenant-scoped at the service layer)"""
    observation = await get_observation(observation_id, current_user.tenant_id)
    if not observation:
        raise HTTPException(status_code=404, detail="Observation not found")

    # The response carries the API-resolved range + provenance (BUG-015), so
    # the UI renders the same range the status was computed from.
    observation = await enrich_observation_payload(db, observation)

    # API-M2 (audit 2026-08): restricted roles may only read observations of
    # reachable patients (own + grants) — same gate as PUT.
    def _field(name):
        if isinstance(observation, dict):
            return observation.get(name)
        return getattr(observation, name, None)

    patient_id = _field("patient_id")
    if not patient_id:
        subject = _field("subject") or {}
        if isinstance(subject, dict):
            subject_ref = subject.get("reference", "")
            if isinstance(subject_ref, str) and subject_ref.startswith("Patient/"):
                patient_id = subject_ref.split("/", 1)[1]
    if patient_id:
        await check_patient_access(str(patient_id), current_user, db)
    return observation


@router.delete("/{observation_id}")
async def delete_observation_endpoint(
    observation_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete observation by ID"""
    observation = await get_observation(observation_id, current_user.tenant_id)
    if not observation:
        raise HTTPException(status_code=404, detail="Observation not found")

    patient_id = observation.patient_id
    if not patient_id:
        subject = observation.subject
        if subject and "reference" in subject:
            ref = subject["reference"]
            if "Patient/" in ref:
                patient_id = ref.split("/")[-1]

    if patient_id:
        await check_patient_access(patient_id, current_user, db, required=GrantPermission.WRITE)

    prior_snapshot = observation.to_dict() if hasattr(observation, "to_dict") else None
    success = await delete_observation(observation_id, current_user.tenant_id)
    if not success:
        raise HTTPException(status_code=404, detail="Observation not found")
    await log_audit_action(
        required=True,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="delete_observation",
        resource_type="Observation",
        resource_id=observation.id if hasattr(observation, "id") else None,
        old_value=prior_snapshot,  # gate-allow: *, audit diff
    )
    return {"message": "Observation deleted successfully"}
