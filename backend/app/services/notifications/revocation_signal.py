"""The W3.0.14 revocation signal: one fixed, PHI-free security event.

When an integration a patient's app depends on is disabled or deleted, a share
grant is revoked, or a time-limited grant expires, the patient's owner receives
one ``SECURITY_EVENT`` notification. The body is a constant (no name, no id, no
clinical value) and the payload carries only the stable code ``access_revoked``,
the event class and the id it names.

The two classes are deliberately different intents:

* ``subject="connection"`` + ``purge=true`` + ``connection_id`` — only an
  integration-level revocation. The app may purge that one connection.
* ``subject="grant"`` + ``purge=false`` + ``grant_id`` — a share for *someone
  else* changed. The owner's own device must not wipe itself, so no
  ``connection_id`` is ever sent here.

Emission is patient-owner scoped: a patient without an owner account (or whose
owner lives in another tenant) has no recipient, and the grantee/grantor
inboxes are deliberately untouched (the existing grant notifications cover
those parties). The dedupe key names the revoked subject, so a retried delete
or a disable that reaches the same connector twice collapses into one event.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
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
from app.models.user_model import UserModel
from app.services.notifications.notification_service import emit

logger = logging.getLogger(__name__)

ACCESS_REVOKED_CODE = "access_revoked"
ACCESS_REVOKED_BODY = "Access to your record changed"
ACCESS_REVOKED_TITLE = "Security notice"

#: A retried revoke or a double hook collapses inside this window. Long enough
#: to absorb a retry, short enough that a later real revocation still lands.
_ACCESS_REVOKED_DEDUP_TTL_SECONDS = 300


async def _patient_owner_id(tenant_id: UUID, patient_id: UUID) -> UUID | None:
    """The account that owns the patient record (never a grantee).

    The owner row is joined on ``(id, tenant_id)``: a ``Patient.user_id`` that
    points at another tenant's user must resolve to nobody, never to that
    user's inbox.
    """
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Patient.user_id)
            .join(UserModel, UserModel.id == Patient.user_id)
            .where(
                Patient.id == patient_id,
                Patient.tenant_id == tenant_id,
                UserModel.tenant_id == tenant_id,
            )
        )
        return result.scalar_one_or_none()


async def emit_access_revoked(
    *,
    tenant_id: UUID,
    patient_id: UUID,
    connection_id: UUID | str | None = None,
    grant_id: UUID | str | None = None,
    retire_push_target_ids: Sequence[UUID] | None = None,
) -> None:
    """Emit the deduped ``access_revoked`` signal to the patient's owner.

    Exactly one of ``connection_id`` (integration revoked) or ``grant_id``
    (share revoked/expired) must be supplied; with neither there is no stable
    dedupe subject, so the call logs and skips rather than risk collapsing a
    real revocation into another one. Best-effort: a failed lookup or emission
    must never break the revocation that triggered it.

    ``retire_push_target_ids`` names the mobile registrations that were bound
    to the revoked connection. They ride the notification's server-only
    ``source_ref`` so the push worker still reaches a target that the delete
    deactivated, then keeps it retired — see ``emit_access_revoked`` callers
    and ``mobile_push_service.dispatch``.
    """
    if connection_id is not None:
        subject = f"connection:{connection_id}"
        payload = {
            "code": ACCESS_REVOKED_CODE,
            "subject": "connection",
            "purge": True,
            "connection_id": str(connection_id),
            "i18n": {"key": "access_revoked", "params": {}},
        }
        source_ref: dict = {"code": ACCESS_REVOKED_CODE, "subject": "connection"}
        if retire_push_target_ids:
            source_ref["retire_push_target_ids"] = [
                str(target_id) for target_id in retire_push_target_ids
            ]
    elif grant_id is not None:
        subject = f"grant:{grant_id}"
        payload = {
            "code": ACCESS_REVOKED_CODE,
            "subject": "grant",
            "purge": False,
            "grant_id": str(grant_id),
            "i18n": {"key": "access_revoked", "params": {}},
        }
        source_ref = {"code": ACCESS_REVOKED_CODE, "subject": "grant"}
    else:
        logger.warning("Revocation signal skipped: no connection_id or grant_id")
        return

    try:
        owner_id = await _patient_owner_id(tenant_id, patient_id)
        if owner_id is None:
            return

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
            source_ref=source_ref,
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
