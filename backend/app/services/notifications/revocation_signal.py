"""The W3.0.14 revocation signal: one fixed, PHI-free security event.

When an integration a patient's app depends on is disabled or deleted, a share
grant is revoked, or a time-limited grant expires, the patient's owner receives
one ``SECURITY_EVENT`` notification. The body is a constant (no name, no id, no
clinical value) and the payload carries only the stable code ``access_revoked``
plus the connection/grant id the app uses to purge local state.

Emission is patient-owner scoped: a patient without an owner account has no
recipient, and the grantee/grantor inboxes are deliberately untouched (the
existing grant notifications cover those parties). The dedupe key names the
revoked subject, so a retried delete or a disable that reaches the same
connector twice collapses into one event.
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.enums import (
    NotificationCategory,
    NotificationSeverity,
    NotificationSource,
    NotificationType,
)
from app.models.fhir.patient import Patient
from app.services.notifications.notification_service import emit

logger = logging.getLogger(__name__)

ACCESS_REVOKED_CODE = "access_revoked"
ACCESS_REVOKED_BODY = "Access to your record changed"
ACCESS_REVOKED_TITLE = "Security notice"

#: A retried revoke or a double hook collapses inside this window. Long enough
#: to absorb a retry, short enough that a later real revocation still lands.
_ACCESS_REVOKED_DEDUP_TTL_SECONDS = 300


async def _patient_owner_id(tenant_id: UUID, patient_id: UUID) -> UUID | None:
    """The account that owns the patient record (never a grantee)."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Patient.user_id).where(
                Patient.id == patient_id,
                Patient.tenant_id == tenant_id,
            )
        )
        return result.scalar_one_or_none()


async def emit_access_revoked(
    *,
    tenant_id: UUID,
    patient_id: UUID,
    connection_id: UUID | str | None = None,
    grant_id: UUID | str | None = None,
) -> None:
    """Emit the deduped ``access_revoked`` signal to the patient's owner.

    Best-effort: a failed lookup or emission must never break the revocation
    that triggered it. ``connection_id`` and ``grant_id`` are both id-shaped,
    never PHI, and one is required to keep the dedupe key meaningful.
    """
    subject = connection_id or grant_id or patient_id
    try:
        owner_id = await _patient_owner_id(tenant_id, patient_id)
        if owner_id is None:
            return

        payload = {"code": ACCESS_REVOKED_CODE}
        if connection_id is not None:
            payload["connection_id"] = str(connection_id)
        if grant_id is not None:
            payload["grant_id"] = str(grant_id)

        await emit(
            source=NotificationSource.SYSTEM,
            type=NotificationType.SECURITY_EVENT,
            category=NotificationCategory.SECURITY,
            severity=NotificationSeverity.WARNING,
            title=ACCESS_REVOKED_TITLE,
            body=ACCESS_REVOKED_BODY,
            tenant_id=tenant_id,
            patient_id=patient_id,
            targets=[{"kind": "USER", "id": str(owner_id)}],
            payload=payload,
            source_ref={"code": ACCESS_REVOKED_CODE},
            dedup_key=f"access_revoked:{subject}",
            dedup_ttl_seconds=_ACCESS_REVOKED_DEDUP_TTL_SECONDS,
        )
    except Exception as exc:
        # Class name only: the exception text may carry an id or SQL.
        logger.error("Revocation signal failed (%s)", exc.__class__.__name__)


__all__ = [
    "ACCESS_REVOKED_BODY",
    "ACCESS_REVOKED_CODE",
    "ACCESS_REVOKED_TITLE",
    "emit_access_revoked",
]
