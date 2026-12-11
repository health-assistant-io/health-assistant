"""Weekly digest (W2.0c — plan W2.0.4 / W2.3.2 / H15 / H36).

Pins: the beat entry exists, the digest carries counts only (no PHI in the
push-visible title/body/payload), one record per patient per ISO week, the
kill-switch off state sends nothing, and email is opt-in and notice-only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.database import AsyncSessionLocal
from app.models.enums import (
    NotificationChannel,
    NotificationStatus,
    NotificationType,
)
from app.models.examination_model import ExaminationModel
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Observation, Patient
from app.models.notification import Notification, NotificationDelivery
from app.models.patient_access_grant import (
    GrantPermission,
    GrantSource,
    GrantStatus,
    PatientAccessGrant,
)
from app.models.tenant_model import TenantModel
from app.models.user_model import UserModel
from app.services.notifications.digest_service import (
    DIGEST_BODY,
    DIGEST_TITLE,
    build_digest,
    digest_dedup_key,
    run_weekly_digest,
)
from app.services.notifications.email_channel import build_weekly_digest_message

MEDICATION_NAME = "SecretMolName"
PATIENT_NAME = "HospitalPatientName"


def _scheduled_timing(times: list[str] | None = None) -> dict:
    """The exact shape the medication service stores (FHIR ``repeat``)."""
    return {"repeat": {"timeOfDay": times or ["08:00"], "dayOfWeek": []}}


async def _seed(
    *,
    email_opt_in: bool = False,
    quiet_hours: dict | None = None,
    digest_opt_in: bool = True,
) -> dict:
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    grantee_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    medication_id = uuid.uuid4()
    now = datetime.now(UTC)

    async with AsyncSessionLocal() as db:
        settings_json: dict = {}
        if digest_opt_in:
            settings_json["notifications.kinds.DIGEST"] = True
        if email_opt_in:
            settings_json["notifications.channels.EMAIL"] = True
        if quiet_hours is not None:
            settings_json["notifications.quiet_hours"] = quiet_hours
        db.add(TenantModel(id=tenant_id, name="Digest", slug=f"dig-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"dig-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
                settings=settings_json,
            )
        )
        db.add(
            UserModel(
                id=grantee_id,
                email=f"dig-gr-{grantee_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": PATIENT_NAME, "given": ["Test"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()

        # A new, out-of-range result (glucose 20 with no reference range).
        db.add(
            Observation(
                tenant_id=tenant_id,
                patient_id=patient_id,
                status="final",
                code={"text": "Glucose"},
                subject={"reference": f"Patient/{patient_id}"},
                value_quantity={"value": 20.0, "unit": "mmol/L"},
                normalized_value=20.0,
                created_at=now - timedelta(days=1),
            )
        )
        # An upcoming appointment (the appointments stream is examinations).
        db.add(
            ExaminationModel(
                tenant_id=tenant_id,
                patient_id=patient_id,
                examination_date=(now + timedelta(days=2)).date(),
                notes="follow-up",
            )
        )
        # A scheduled, non-PRN medication with a dose tomorrow.
        db.add(
            Medication(
                id=medication_id,
                tenant_id=tenant_id,
                patient_id=patient_id,
                code={"text": MEDICATION_NAME},
                frequency=_scheduled_timing(),
            )
        )
        # A grant expiring inside the window.
        db.add(
            PatientAccessGrant(
                tenant_id=tenant_id,
                patient_id=patient_id,
                grantee_user_id=grantee_id,
                permission=GrantPermission.READ,
                source=GrantSource.ADMIN,
                status=GrantStatus.ACTIVE,
                expires_at=now + timedelta(days=3),
            )
        )
        await db.commit()

    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_id": patient_id,
        "medication_id": medication_id,
        "now": now,
    }


async def _digest_rows(tenant_id) -> list[Notification]:
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Notification).where(
                    Notification.tenant_id == tenant_id,
                    Notification.dedup_key.like("digest:%"),
                )
            )
        ).scalars()
        return list(rows)


# ---------------------------------------------------------------------------
# Beat registration (W2.0.4 — no beat entry existed before)
# ---------------------------------------------------------------------------


def test_digest_and_escalation_beats_are_registered():
    from app.workers.celery_app import celery_app

    schedule = celery_app.conf.beat_schedule
    digest = schedule["weekly-digest-sundays"]
    assert digest["task"] == "app.workers.tasks.run_weekly_digest"
    escalation = schedule["check-missed-dose-escalations-every-5-minutes"]
    assert escalation["task"] == "app.workers.tasks.check_missed_dose_escalations"


def test_digest_dedup_key_is_weekly_and_fits():
    patient = uuid.uuid4()
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    key = digest_dedup_key(patient, now)
    assert key == f"digest:{patient}:2026-W50"
    assert len(key) <= 64
    # A later day of the same ISO week maps to the same digest.
    assert digest_dedup_key(patient, now + timedelta(days=2)) == key


# ---------------------------------------------------------------------------
# The digest
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_digest_emits_one_in_app_record_with_counts_only():
    ctx = await _seed()
    async with AsyncSessionLocal() as db:
        sent = await run_weekly_digest(db, now=ctx["now"], tenant_id=ctx["tenant_id"])

    assert len(sent) == 1
    row = sent[0]
    assert row.type == NotificationType.DIGEST
    summary = row.payload["summary"]
    assert summary["new_results"] >= 1
    assert summary["out_of_range"] >= 1
    assert summary["upcoming_doses"] >= 1
    assert summary["upcoming_appointments"] >= 1
    assert summary["expiring_grants"] >= 1

    # Push copies title/body/payload verbatim — none may carry PHI.
    rendered = f"{row.title} {row.body} {row.payload}"
    assert MEDICATION_NAME not in rendered
    assert PATIENT_NAME not in rendered
    assert row.title == DIGEST_TITLE
    assert row.body == DIGEST_BODY

    async with AsyncSessionLocal() as db:
        in_app = (
            await db.execute(
                select(func.count())
                .select_from(NotificationDelivery)
                .where(
                    NotificationDelivery.notification_id == row.id,
                    NotificationDelivery.channel == NotificationChannel.IN_APP,
                )
            )
        ).scalar_one()
    assert in_app == 1


@pytest.mark.asyncio
async def test_digest_upcoming_doses_read_the_stored_repeat_shape():
    """A scheduled medication stored as FHIR ``repeat`` counts; a PRN one never."""
    ctx = await _seed()
    async with AsyncSessionLocal() as db:
        baseline = await build_digest(
            db, ctx["tenant_id"], ctx["patient_id"], ctx["now"]
        )
    assert baseline["upcoming_doses"] >= 1, "repeat.timeOfDay must be read"

    prn_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Medication(
                id=prn_id,
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_id"],
                code={"text": "AsNeededOnly"},
                frequency={
                    "repeat": {"timeOfDay": ["09:00"], "dayOfWeek": []},
                    "as_needed": True,
                },
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        after = await build_digest(db, ctx["tenant_id"], ctx["patient_id"], ctx["now"])
    assert after["upcoming_doses"] == baseline["upcoming_doses"], "PRN adds no doses"


@pytest.mark.asyncio
async def test_digest_is_idempotent_within_the_week():
    ctx = await _seed()
    async with AsyncSessionLocal() as db:
        first = await run_weekly_digest(db, now=ctx["now"], tenant_id=ctx["tenant_id"])
    async with AsyncSessionLocal() as db:
        second = await run_weekly_digest(
            db, now=ctx["now"] + timedelta(minutes=10), tenant_id=ctx["tenant_id"]
        )

    assert len(first) == 1 and len(second) == 1
    assert second[0].id == first[0].id
    assert len(await _digest_rows(ctx["tenant_id"])) == 1


@pytest.mark.asyncio
async def test_digest_is_opt_in_and_off_by_default():
    """No preference means no digest row at all — not just no delivery."""
    ctx = await _seed(digest_opt_in=False)
    async with AsyncSessionLocal() as db:
        sent = await run_weekly_digest(db, now=ctx["now"], tenant_id=ctx["tenant_id"])
    assert sent == []
    assert await _digest_rows(ctx["tenant_id"]) == []


@pytest.mark.asyncio
async def test_digest_has_a_dedicated_type_and_kind_not_the_scheduled_source():
    from app.models.enums import NotificationSeverity, NotificationSource
    from app.services.notifications.notification_kind_registry import resolve_kind

    async with AsyncSessionLocal() as db:
        meta = await resolve_kind(
            db,
            NotificationSource.SCHEDULED,
            NotificationType.DIGEST,
            {"digest": "weekly"},
            NotificationSeverity.INFO,
        )
    assert meta is not None
    assert meta.kind_id == "digest:weekly"
    assert meta.kind_id != "source:SCHEDULED"
    assert meta.default_enabled is False


@pytest.mark.asyncio
async def test_digest_skips_a_patient_with_nothing_to_report():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Quiet", slug=f"qui-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"qui-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
                settings={"notifications.kinds.DIGEST": True},
            )
        )
        await db.flush()
        db.add(
            Patient(
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Quiet"},
                gender="UNKNOWN",
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        sent = await run_weekly_digest(db, tenant_id=tenant_id)
    assert [row for row in sent if row.tenant_id == tenant_id] == []


# ---------------------------------------------------------------------------
# Kill-switch (W2.0.10)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_digest_kill_switch_off_sends_nothing(monkeypatch):
    ctx = await _seed()
    from app.services.notifications import digest_service

    # Patch the object the service reads, and pass the switch directly so the
    # test cannot depend on which Settings instance is current (a suite-wide
    # get_settings.cache_clear() makes the module singleton and get_settings()
    # diverge).
    monkeypatch.setattr(digest_service.settings, "NOTIFICATION_DIGEST_ENABLED", False)
    async with AsyncSessionLocal() as db:
        sent = await run_weekly_digest(
            db, now=ctx["now"], tenant_id=ctx["tenant_id"], enabled=False
        )
    assert sent == []
    assert await _digest_rows(ctx["tenant_id"]) == []


# ---------------------------------------------------------------------------
# Email: opt-in and notice-only (H36)
# ---------------------------------------------------------------------------


def test_weekly_digest_email_is_notice_only():
    message = build_weekly_digest_message(
        sender="noreply@example.test",
        recipient="owner@example.test",
        frontend_url="https://health.example.test",
    )
    body = message.get_content()
    assert "Sign in" in body
    # The builder takes no summary, so there is no content path to leak.
    assert MEDICATION_NAME not in body
    assert PATIENT_NAME not in body


@pytest.mark.asyncio
async def test_digest_email_is_not_queued_without_opt_in():
    ctx = await _seed(email_opt_in=False)
    async with AsyncSessionLocal() as db:
        sent = await run_weekly_digest(db, now=ctx["now"], tenant_id=ctx["tenant_id"])
    assert len(sent) == 1

    async with AsyncSessionLocal() as db:
        email_rows = (
            await db.execute(
                select(NotificationDelivery).where(
                    NotificationDelivery.notification_id == sent[0].id,
                    NotificationDelivery.channel == NotificationChannel.EMAIL,
                )
            )
        ).scalars()
        assert list(email_rows) == []


@pytest.mark.asyncio
async def test_digest_email_opt_in_records_a_typed_failure_without_smtp():
    ctx = await _seed(email_opt_in=True)
    async with AsyncSessionLocal() as db:
        sent = await run_weekly_digest(db, now=ctx["now"], tenant_id=ctx["tenant_id"])
    assert len(sent) == 1

    async with AsyncSessionLocal() as db:
        delivery = (
            await db.execute(
                select(NotificationDelivery).where(
                    NotificationDelivery.notification_id == sent[0].id,
                    NotificationDelivery.channel == NotificationChannel.EMAIL,
                )
            )
        ).scalar_one()
    # No SMTP in the test env: typed, PHI-free failure — never a stack trace.
    assert delivery.status == NotificationStatus.FAILED
    assert delivery.error == "smtp_unconfigured"


@pytest.mark.asyncio
async def test_digest_email_is_suppressed_by_quiet_hours():
    """Quiet hours drop the EMAIL delivery; the in-app record stays."""
    ctx = await _seed(
        email_opt_in=True,
        # 00:00 → 23:59 covers the test run (no DST edge in UTC).
        quiet_hours={"start": "00:00", "end": "23:59", "timezone": "UTC"},
    )
    async with AsyncSessionLocal() as db:
        sent = await run_weekly_digest(db, now=ctx["now"], tenant_id=ctx["tenant_id"])
    assert len(sent) == 1

    async with AsyncSessionLocal() as db:
        channels = {
            delivery.channel
            for delivery in (
                await db.execute(
                    select(NotificationDelivery).where(
                        NotificationDelivery.notification_id == sent[0].id
                    )
                )
            ).scalars()
        }
    assert NotificationChannel.IN_APP in channels
    assert NotificationChannel.EMAIL not in channels
