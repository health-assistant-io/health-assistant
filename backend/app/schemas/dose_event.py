"""Dose-event write contract (W2.0a — bridge outbox).

The bridge pins ``patient_id`` to the integration's bound patient; the field
exists so the same service seam is callable from a session endpoint later.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.medication_dose_event import DoseEventStatus


class DoseEventCreate(BaseModel):
    """One reported dose action from the app's offline outbox."""

    patient_id: UUID | None = None
    medication_id: UUID
    scheduled_at: datetime
    status: DoseEventStatus = DoseEventStatus.TAKEN
    taken_at: datetime | None = None
    skipped_at: datetime | None = None
    # Snooze is synced, never a local-only flag (plan W2.2.2).
    snoozed_until: datetime | None = None
    note: str | None = Field(default=None, max_length=2000)
    client_uuid: str = Field(min_length=1, max_length=128)

    model_config = ConfigDict(extra="forbid")
