"""A medication's schedule must read back as it was saved.

The write path stores the form's ``frequency`` as a FHIR Timing
(``{"repeat": {...}}``). The response model used to look for the flat keys on
that dict, find none, and answer with its defaults: "twice daily" came back as
once daily, and saving the edit form then overwrote the stored value.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.database import AsyncSessionLocal
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.schemas.medication import (
    MedicationRecordCreate,
    MedicationRecordResponse,
    MedicationRecordUpdate,
    MedicationTiming,
)
from app.schemas.user import TokenData
from app.services.clinical import medication_service
from app.services.notifications.medication_timing import form_timing


@pytest.mark.parametrize(
    ("repeat", "expected"),
    [
        ({"frequency": 2, "period": 1, "periodUnit": "d"}, ("daily", 2, 1, "day")),
        ({"frequency": 1, "period": 2, "periodUnit": "d"}, ("interval", 1, 2, "day")),
        ({"frequency": 1, "period": 8, "periodUnit": "h"}, ("interval", 1, 8, "hour")),
        ({"frequency": 1, "period": 1, "periodUnit": "w"}, ("weekly", 1, 1, "week")),
        ({"frequency": 1, "period": 1, "periodUnit": "wk"}, ("weekly", 1, 1, "week")),
        ({"frequency": 1, "period": 3, "periodUnit": "mo"}, ("interval", 1, 3, "month")),
        # A missing count means one; a fractional period has no form equivalent.
        ({"periodUnit": "d"}, ("daily", 1, 1, "day")),
        ({"frequency": 1, "period": 1.5, "periodUnit": "d"}, ("interval", 1, None, "day")),
    ],
)
def test_form_timing_reads_the_repeat_block(repeat, expected):
    timing = MedicationTiming(**form_timing({"repeat": repeat}))
    assert (timing.type, timing.frequency, timing.period, timing.period_unit) == expected


def test_form_timing_keeps_days_times_and_prn():
    timing = form_timing(
        {
            "repeat": {
                "frequency": 1,
                "period": 1,
                "periodUnit": "wk",
                "dayOfWeek": ["mon", "thu"],
                "timeOfDay": ["08:00:00", "20:00"],
            },
            "as_needed": True,
        }
    )
    assert timing["type"] == "specific_days"
    assert timing["days_of_week"] == ["mon", "thu"]
    assert timing["time_of_day"] == ["08:00", "20:00"]
    assert timing["as_needed"] is True


def test_form_timing_leaves_a_flat_dict_alone():
    flat = {"type": "daily", "frequency": 3}
    assert form_timing(flat) is flat


@pytest.mark.asyncio
async def test_twice_daily_survives_save_read_and_edit():
    tenant_id, patient_id = uuid.uuid4(), uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Rb", slug=f"rb-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Readback"},
                gender="UNKNOWN",
            )
        )
        await db.commit()

    user = TokenData(user_id=None, tenant_id=tenant_id, role="ADMIN")
    async with AsyncSessionLocal() as db:
        record = await medication_service.add_patient_medication(
            db,
            user,
            MedicationRecordCreate(
                patient_id=patient_id,
                code={"text": "ReadbackDrug"},
                frequency=MedicationTiming(type="daily", frequency=2),
            ),
        )
        read = MedicationRecordResponse.model_validate(record)
        assert read.frequency is not None
        assert (read.frequency.type, read.frequency.frequency) == ("daily", 2)

        # The edit form sends back what it was given.
        updated = await medication_service.update_patient_medication(
            db, record.id, user, MedicationRecordUpdate(note="edited", frequency=read.frequency)
        )
        assert updated.frequency["repeat"]["frequency"] == 2
        again = MedicationRecordResponse.model_validate(updated)
        assert again.frequency == read.frequency
