"""Medication dose-event ledger (W2.0a).

One row per reported dose action from a patient's device: *taken*,
*skipped* or *snoozed*. The app's offline outbox writes through the bridge;
``client_uuid`` is the outbox identity and is unique per tenant, so a replay
returns the existing row instead of duplicating the record.

``snoozed_until`` is deliberately server-visible (not a local-only flag):
the escalation clock in W2.0c must see the grace window the patient chose.

Tenant scoping is hard (``TenantMixin``); patient access is enforced by the
service seam, not by this table. Retention is ``record`` — erased with the
tenant/patient/medication via the cascade FKs.
"""

import enum

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID

from app.models.base import (
    AuditMixin,
    Base,
    TenantMixin,
    TimestampMixin,
    UUIDMixin,
)


class DoseEventStatus(enum.StrEnum):
    """The closed dose-action vocabulary (the app's three actions)."""

    TAKEN = "taken"
    SKIPPED = "skipped"
    SNOOZED = "snoozed"


STATUSES = tuple(member.value for member in DoseEventStatus)
_STATUS_IN = ", ".join(f"'{value}'" for value in STATUSES)


def _enum_values(obj: object) -> list[str]:
    return [member.value for member in obj]


class MedicationDoseEvent(Base, UUIDMixin, TenantMixin, TimestampMixin, AuditMixin):
    """A patient's reported action for one scheduled medication dose."""

    __tablename__ = "medication_dose_events"

    patient_id = Column(
        UUID(as_uuid=True),
        ForeignKey("fhir_patients.id", ondelete="CASCADE"),
        nullable=False,
    )
    medication_id = Column(
        UUID(as_uuid=True),
        ForeignKey("fhir_medications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    scheduled_at = Column(DateTime(timezone=True), nullable=False)
    status = Column(
        Enum(
            DoseEventStatus,
            native_enum=False,
            values_callable=_enum_values,
            length=16,
            create_constraint=False,
        ),
        nullable=False,
    )
    taken_at = Column(DateTime(timezone=True), nullable=True)
    skipped_at = Column(DateTime(timezone=True), nullable=True)
    # Synced, not local-only: the server's escalation grace window reads this.
    snoozed_until = Column(DateTime(timezone=True), nullable=True)

    # Who reported it: always the accountable user; the principal id is set
    # for a bridge/integration write (never for an interactive session).
    actor_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    actor_integration_principal_id = Column(
        UUID(as_uuid=True),
        ForeignKey("integration_principals.id", ondelete="SET NULL"),
        nullable=True,
    )
    source = Column(String(32), nullable=False, default="app")

    note = Column(Text, nullable=True)

    # The offline outbox identity. Unique per tenant, so a retry after a lost
    # response resolves to the row it already wrote (never a duplicate, never
    # a 409).
    client_uuid = Column(String(128), nullable=False)

    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUS_IN})", name="status_vocabulary"),
        UniqueConstraint(
            "tenant_id",
            "client_uuid",
            name="uq_medication_dose_events_tenant_client_uuid",
        ),
        Index(
            "ix_medication_dose_events_patient_scheduled_at",
            "patient_id",
            "scheduled_at",
        ),
    )

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "tenant_id": str(self.tenant_id),
            "patient_id": str(self.patient_id),
            "medication_id": str(self.medication_id),
            "scheduled_at": self.scheduled_at.isoformat() if self.scheduled_at else None,
            "status": self.status.value if self.status else None,
            "taken_at": self.taken_at.isoformat() if self.taken_at else None,
            "skipped_at": self.skipped_at.isoformat() if self.skipped_at else None,
            "snoozed_until": self.snoozed_until.isoformat() if self.snoozed_until else None,
            "actor_user_id": str(self.actor_user_id) if self.actor_user_id else None,
            "actor_integration_principal_id": str(self.actor_integration_principal_id)
            if self.actor_integration_principal_id
            else None,
            "source": self.source,
            "note": self.note,
            "client_uuid": self.client_uuid,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
