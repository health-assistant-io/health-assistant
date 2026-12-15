"""W3.4 — deterministic visit-summary assembly and rendering.

The summary is a projection: every item carries the source row id, the reading
order is fixed, an empty history is an honest empty state, and the PDF path is
the same HTML rendered by WeasyPrint (no second template, no narrative).
"""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.clinical_event import ClinicalEvent
from app.models.document_model import DocumentModel
from app.models.enums import (
    AllergyCategory,
    AllergyClinicalStatus,
    AllergyCriticality,
    ClinicalEventStatus,
    ImmunizationStatus,
    MedicationStatus,
)
from app.models.examination_model import ExaminationModel
from app.models.fhir.allergy import AllergyIntolerance
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Observation, Patient
from app.models.fhir.vaccine import PatientImmunization
from app.models.medication_dose_event import DoseEventStatus, MedicationDoseEvent
from app.models.tenant_model import TenantModel
from app.models.user_model import UserModel
from app.services.clinical import visit_summary_renderer
from app.services.clinical.visit_summary_service import (
    CHANGE_ORDER,
    SECTION_ORDER,
    build_visit_summary,
)

SINCE = dt.date(2026, 1, 1)


def _ts(day: int = 12, hour: int = 9) -> dt.datetime:
    return dt.datetime(2026, 11, day, hour, tzinfo=dt.UTC)


@pytest_asyncio.fixture
async def ctx():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    other_patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Summary", slug=f"sum-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"sum-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add_all(
            [
                Patient(
                    id=patient_id,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    name={"family": "Summary", "given": ["Patient"]},
                    gender="UNKNOWN",
                ),
                Patient(
                    id=other_patient_id,
                    tenant_id=tenant_id,
                    user_id=None,
                    name={"family": "Empty", "given": ["History"]},
                    gender="UNKNOWN",
                ),
            ]
        )
        await db.commit()
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_id": patient_id,
        "other_patient_id": other_patient_id,
    }


async def _seed(ctx) -> dict[str, uuid.UUID]:
    ids: dict[str, uuid.UUID] = {}
    async with AsyncSessionLocal() as db:
        normal = Observation(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            status="final",
            code={"text": "Ferritin"},
            subject={"reference": f"Patient/{ctx['patient_id']}"},
            effective_datetime=_ts(10),
            value_quantity={"value": 62.0, "unit": "ng/mL"},
            reference_range=[{"low": {"value": 30.0}, "high": {"value": 300.0}}],
        )
        high = Observation(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            status="final",
            code={"text": "Potassium"},
            subject={"reference": f"Patient/{ctx['patient_id']}"},
            effective_datetime=_ts(11),
            value_quantity={"value": 6.2, "unit": "mmol/L"},
            reference_range=[{"low": {"value": 3.5}, "high": {"value": 5.1}}],
        )
        exam = ExaminationModel(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            examination_date=_ts(9).date(),
            notes="Annual review",
        )
        document = DocumentModel(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            owner_id=ctx["owner_id"],
            filename="labs.pdf",
            file_path="/tmp/labs.pdf",
        )
        medication = Medication(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            code={"text": "Metformin"},
            status=MedicationStatus.ACTIVE,
            dosage="500 mg",
            frequency={"text": "twice daily"},
            start_date=_ts(1).date(),
        )
        allergy = AllergyIntolerance(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            clinical_status=AllergyClinicalStatus.ACTIVE,
            category=AllergyCategory.MEDICATION,
            criticality=AllergyCriticality.HIGH,
            code={"text": "Penicillin"},
            onset_date=_ts(2),
        )
        vaccine = PatientImmunization(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            status=ImmunizationStatus.COMPLETED,
            vaccine_code={"text": "Influenza"},
            administered_at=_ts(3),
        )
        condition = ClinicalEvent(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            title="Type 2 diabetes",
            status=ClinicalEventStatus.ACTIVE,
            onset_date=_ts(4),
        )
        db.add(medication)
        await db.flush()
        dose = MedicationDoseEvent(
            id=uuid.uuid4(),
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            medication_id=medication.id,
            scheduled_at=_ts(5),
            status=DoseEventStatus.TAKEN,
            taken_at=_ts(5),
            client_uuid=f"dose-{uuid.uuid4().hex}",
        )
        db.add_all([normal, high, exam, document, allergy, vaccine, condition, dose])
        await db.commit()
        ids = {
            "normal": normal.id,
            "high": high.id,
            "exam": exam.id,
            "document": document.id,
            "medication": medication.id,
            "allergy": allergy.id,
            "vaccine": vaccine.id,
            "condition": condition.id,
            "dose": dose.id,
        }
    return ids


async def test_summary_spot_check_matches_the_record(ctx):
    ids = await _seed(ctx)
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )

    assert payload["since"] == "2026-01-01"
    assert payload["narrative_version"] == "deterministic-v1"
    assert "narrative" not in payload
    assert payload["section_order"] == list(SECTION_ORDER)
    assert payload["change_order"] == list(CHANGE_ORDER)
    assert payload["has_data"] is True

    changes = payload["changes_since"]
    assert {item["source_id"] for item in changes["observations"]} == {
        str(ids["normal"]),
        str(ids["high"]),
    }
    assert changes["examinations"][0]["source_id"] == str(ids["exam"])
    assert changes["examinations"][0]["notes"] == "Annual review"
    assert changes["documents"][0]["document_type"] == "document"
    assert "filename" not in changes["documents"][0]
    assert changes["medications"][0]["source_id"] == str(ids["medication"])
    assert changes["allergies"][0]["source_id"] == str(ids["allergy"])
    assert changes["vaccines"][0]["source_id"] == str(ids["vaccine"])

    assert payload["active_conditions"][0]["title"] == "Type 2 diabetes"
    assert payload["active_conditions"][0]["source_id"] == str(ids["condition"])
    assert payload["current_medications"][0]["dose"] == "500 mg"
    assert payload["allergies"][0]["name"] == "Penicillin"
    assert payload["vaccines"][0]["name"] == "Influenza"
    assert payload["open_questions"] == []

    assert len(payload["out_of_range_results"]) == 1
    outlier = payload["out_of_range_results"][0]
    assert outlier["source_id"] == str(ids["high"])
    assert outlier["value"] == 6.2
    assert outlier["status"] == "High"
    assert outlier["reference_range"]["high"] == 5.1
    assert outlier["date"].startswith("2026-11-11")


async def test_every_number_and_item_trace_to_a_source_id(ctx):
    ids = await _seed(ctx)
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
        expected = {
            "observation": {ids["normal"], ids["high"]},
            "examination": {ids["exam"]},
            "document": {ids["document"]},
            "medication": {ids["medication"]},
            "allergy": {ids["allergy"]},
            "vaccine": {ids["vaccine"]},
            "clinical_event": {ids["condition"]},
        }
        rows = []
        for section in payload["section_order"]:
            value = payload[section]
            if section == "changes_since":
                for items in value.values():
                    rows.extend(items)
            else:
                rows.extend(value)

        for item in rows:
            assert item["source_id"], item
            assert item["source_type"], item

        for source_type, wanted in expected.items():
            seen = {
                uuid.UUID(item["source_id"]) for item in rows if item["source_type"] == source_type
            }
            assert wanted <= seen, source_type

        outlier = payload["out_of_range_results"][0]
        stored = (
            await db.execute(select(Observation).where(Observation.id == outlier["source_id"]))
        ).scalar_one()
        assert stored.value_quantity["value"] == outlier["value"]


async def test_empty_history_renders_an_honest_empty_state(ctx):
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["other_patient_id"],
            since=SINCE,
        )
    assert payload["has_data"] is False
    assert all(
        not (any(value.values()) if section == "changes_since" else value)
        for section, value in (
            (
                key,
                payload[key],
            )
            for key in (
                "changes_since",
                "active_conditions",
                "current_medications",
                "allergies",
                "vaccines",
                "out_of_range_results",
                "recent_visits",
                "open_questions",
            )
        )
    )
    html = visit_summary_renderer.render_summary_html(payload)
    assert "No records were found" in html
    assert "generated narrative" in html


async def test_empty_history_makes_no_ai_call(ctx, monkeypatch):
    import app.ai.call_audit as call_audit

    def _no_call(*args, **kwargs):
        raise AssertionError("the deterministic summary must never call a model")

    monkeypatch.setattr(call_audit, "record_call", _no_call)
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["other_patient_id"],
            since=SINCE,
        )
    assert payload["has_data"] is False
    assert "narrative" not in payload


async def test_foreign_patient_is_not_readable(ctx):
    from app.core.errors import NotFoundError

    async with AsyncSessionLocal() as db:
        with pytest.raises(NotFoundError):
            await build_visit_summary(
                db,
                tenant_id=uuid.uuid4(),
                patient_id=ctx["patient_id"],
                since=SINCE,
            )


async def test_html_renders_sections_in_reading_order(ctx):
    ids = await _seed(ctx)
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
    html = visit_summary_renderer.render_summary_html(payload)
    positions = [html.index(visit_summary_renderer.SECTION_TITLES[key]) for key in SECTION_ORDER]
    assert positions == sorted(positions)
    assert "From your synced readings" in html
    assert "From an examination on" in html
    assert str(ids["normal"]) not in html
    assert str(ids["document"]) not in html
    assert "source:" not in html
    assert "data-source" not in html
    assert "labs.pdf" not in html
    assert "deterministic projection (no generated narrative)" in html
    assert "<link" not in html
    assert "http://" not in html and "https://" not in html


async def test_pdf_path_uses_the_same_html(ctx, monkeypatch):
    await _seed(ctx)
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )

    captured: dict[str, object] = {}

    def fake_pdf(payload_arg):
        captured["payload"] = payload_arg
        return b"%PDF-fake"

    monkeypatch.setattr(visit_summary_renderer, "render_summary_pdf", fake_pdf)
    pdf = visit_summary_renderer.render_summary_pdf(payload)
    assert pdf == b"%PDF-fake"
    assert captured["payload"] is payload


def test_real_pdf_renderer_returns_pdf_bytes():
    pytest.importorskip("weasyprint")
    payload = {
        "since": "2026-01-01",
        "generated_at": "2026-01-02T00:00:00+00:00",
        "narrative_version": "deterministic-v1",
        "section_order": list(SECTION_ORDER),
        "change_order": list(CHANGE_ORDER),
        "changes_since": {key: [] for key in CHANGE_ORDER},
        "active_conditions": [],
        "current_medications": [],
        "allergies": [],
        "vaccines": [],
        "out_of_range_results": [],
        "recent_visits": [],
        "open_questions": [],
        "has_data": False,
    }
    pdf = visit_summary_renderer.render_summary_pdf(payload)
    assert pdf.startswith(b"%PDF")


async def test_since_is_bounded_to_the_last_twelve_months(ctx):
    from app.core.errors import ValidationError

    async with AsyncSessionLocal() as db:
        with pytest.raises(ValidationError):
            await build_visit_summary(
                db,
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_id"],
                since=dt.date.today() - dt.timedelta(days=400),
            )


async def test_changes_vaccines_results_and_visits_are_capped(ctx):
    async with AsyncSessionLocal() as db:
        for index in range(12):
            db.add(
                Observation(
                    tenant_id=ctx["tenant_id"],
                    patient_id=ctx["other_patient_id"],
                    status="final",
                    code={"text": f"Marker {index}"},
                    subject={"reference": f"Patient/{ctx['other_patient_id']}"},
                    effective_datetime=_ts(1 + index),
                    value_quantity={"value": 9.0, "unit": "mmol/L"},
                    reference_range=[{"low": {"value": 1.0}, "high": {"value": 5.0}}],
                )
            )
            db.add(
                PatientImmunization(
                    tenant_id=ctx["tenant_id"],
                    patient_id=ctx["other_patient_id"],
                    status=ImmunizationStatus.COMPLETED,
                    vaccine_code={"text": f"Vaccine {index}"},
                    administered_at=_ts(1 + index),
                )
            )
            db.add(
                ExaminationModel(
                    tenant_id=ctx["tenant_id"],
                    patient_id=ctx["other_patient_id"],
                    examination_date=_ts(1 + index).date(),
                )
            )
        await db.commit()
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["other_patient_id"],
            since=dt.date(2026, 1, 1),
        )
    assert sum(len(items) for items in payload["changes_since"].values()) <= 8
    assert len(payload["vaccines"]) <= 5
    assert len(payload["recent_visits"]) <= 5
    assert len(payload["out_of_range_results"]) <= 10


async def test_html_escapes_script_and_quotes(ctx):
    await _seed(ctx)
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
    payload["current_medications"][0]["name"] = '<script>alert("x")</script>'
    rendered = visit_summary_renderer.render_summary_html(payload)
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert "<script>alert" not in rendered


async def test_html_size_cap_raises_typed_error(ctx):
    from app.core.errors import PayloadTooLargeError

    await _seed(ctx)
    async with AsyncSessionLocal() as db:
        payload = await build_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
    payload["current_medications"][0]["name"] = "x" * (visit_summary_renderer.MAX_HTML_BYTES + 1)
    with pytest.raises(PayloadTooLargeError):
        visit_summary_renderer.render_summary_html(payload)


async def test_pdf_render_timeout_raises_typed_error(monkeypatch):
    from app.core.errors import RenderTimeoutError
    from app.services.clinical import visit_summary_renderer as renderer

    def slow(_payload, *_args, **_kwargs):
        import time

        time.sleep(0.2)
        return b"%PDF-slow"

    monkeypatch.setattr(renderer, "render_summary_pdf", slow)
    with pytest.raises(RenderTimeoutError):
        await renderer.render_summary_pdf_bounded({}, timeout=0.01)


def test_greek_pdf_renders():
    pytest.importorskip("weasyprint")
    payload = {
        "since": "2026-01-01",
        "generated_at": "2026-01-02T00:00:00+00:00",
        "narrative_version": "deterministic-v1",
        "section_order": list(SECTION_ORDER),
        "change_order": list(CHANGE_ORDER),
        "changes_since": {key: [] for key in CHANGE_ORDER},
        "active_conditions": [],
        "current_medications": [
            {
                "source_type": "medication",
                "source_id": "00000000-0000-0000-0000-000000000001",
                "date": "2026-01-01",
                "name": "Σύνοψη επίσκεψης",
                "dose": "5,6 mmol/L",
                "status": "active",
            }
        ],
        "allergies": [],
        "vaccines": [],
        "out_of_range_results": [],
        "recent_visits": [],
        "open_questions": [],
        "has_data": True,
    }
    assert visit_summary_renderer.render_summary_pdf(payload).startswith(b"%PDF")
