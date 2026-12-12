"""Deterministic visit-summary assembly and its 24-hour cache (W3.4 / W3.0.13).

The summary is a **projection of the patient's record**, never a
re-derivation: every item carries the id of the row it came from
(observation, examination, document, medication, allergy, vaccine,
clinical-event or dose-event id). There is no model call and no generated
prose in this module — the deterministic reading order lives in
:data:`SECTION_ORDER` and every label is a fixed vocabulary string.

The cache key is ``(tenant_id, patient_id, since, format,
narrative_version)``. A row is served only while it is younger than
``CACHE_RETENTION`` **and** no newer ``patient_summary_state.summary_dirty_at``
watermark exists; a newer watermark deletes the row and regenerates. Grant
transitions call :func:`invalidate_visit_summary_cache` directly. The bytes
live only in the ``visit_summary_cache`` row (no object storage).
"""

from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError, ValidationError
from app.models.clinical_event import ClinicalEvent
from app.models.document_model import DocumentModel
from app.models.enums import (
    AllergyClinicalStatus,
    ClinicalEventStatus,
    ImmunizationStatus,
    MedicationStatus,
)
from app.models.examination_model import ExaminationModel
from app.models.fhir.allergy import AllergyIntolerance
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Observation, Patient
from app.models.fhir.vaccine import PatientImmunization
from app.models.visit_summary import (
    SUMMARY_FORMATS,
    SUMMARY_NARRATIVE_VERSION,
    PatientSummaryState,
    VisitSummaryCache,
)
from app.services.biomarkers.reference_ranges import lab_range_from_observation

#: The reading order the screen, the HTML renderer and the PDF renderer share.
SECTION_ORDER: tuple[str, ...] = (
    "changes_since",
    "active_conditions",
    "current_medications",
    "allergies",
    "vaccines",
    "out_of_range_results",
    "recent_visits",
    "open_questions",
)

#: The fixed sub-order inside ``changes_since``.
CHANGE_ORDER: tuple[str, ...] = (
    "observations",
    "examinations",
    "documents",
    "medications",
    "allergies",
    "vaccines",
)

SECTION_TITLES: dict[str, str] = {
    "changes_since": "Changes since",
    "active_conditions": "Active conditions",
    "current_medications": "Current medications",
    "allergies": "Allergies",
    "vaccines": "Vaccines",
    "out_of_range_results": "Latest out-of-range results",
    "recent_visits": "Recent visits",
    "open_questions": "Questions to ask",
}

CHANGE_TITLES: dict[str, str] = {
    "observations": "New results",
    "examinations": "New examinations",
    "documents": "New documents",
    "medications": "New medications",
    "allergies": "New allergies",
    "vaccines": "New vaccines",
}

CACHE_RETENTION = dt.timedelta(hours=24)

#: The spec's maximum anchor window: no earlier than the last 12 months.
MAX_SUMMARY_WINDOW = dt.timedelta(days=366)

#: Spec caps (UX spec §3.4): 8 changes total, 5 vaccines, 5 visits, 10 results.
MAX_CHANGES = 8
MAX_VACCINES = 5
MAX_RECENT_VISITS = 5
MAX_OUT_OF_RANGE = 10

#: Defensive caps on the uncapped sections and on one patient's cache rows
#: (a bounded `since` still allows many day-granular keys).
MAX_SECTION_ITEMS = 100
MAX_CACHE_ROWS_PER_PATIENT = 8

#: A surface cap: a dense record cannot make one summary unbounded. The
#: out-of-range scan reads at most this many newest observations.
_OUT_OF_RANGE_SCAN_LIMIT = 500

_OUT_OF_RANGE_STATES = frozenset({"Low", "High", "Abnormal", "Critical"})


@dataclass(frozen=True)
class CachedArtifact:
    """One fresh cache row returned by :func:`get_cached_summary`."""

    render_format: str
    content: str | bytes
    cached_at: dt.datetime


def _utcnow(now: dt.datetime | None) -> dt.datetime:
    return now if now is not None else dt.datetime.now(dt.UTC)


def _normalize_since(value: dt.date | dt.datetime | str) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value)
        except ValueError as exc:
            raise ValidationError("since must be an ISO date (YYYY-MM-DD)") from exc
    raise ValidationError("since must be an ISO date (YYYY-MM-DD)")


def _validate_since_window(since_date: dt.date, now: dt.datetime) -> None:
    """Bound the anchor: not in the future, not older than 12 months."""
    today = now.date()
    if since_date > today:
        raise ValidationError("since must not be in the future")
    if since_date < today - MAX_SUMMARY_WINDOW:
        raise ValidationError("since is older than the 12-month maximum")


def normalize_summary_since(
    value: dt.date | dt.datetime | str, *, now: dt.datetime | None = None
) -> dt.date:
    """The public anchor validator: ISO date, not future, within 12 months."""
    since_date = _normalize_since(value)
    _validate_since_window(since_date, _utcnow(now))
    return since_date


def _validate_format(render_format: str) -> str:
    if render_format not in SUMMARY_FORMATS:
        raise ValidationError(f"Unsupported summary format: {render_format}")
    return render_format


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def _code_text(code: Any) -> str | None:
    if not isinstance(code, dict):
        return None
    text_value = code.get("text")
    if isinstance(text_value, str) and text_value.strip():
        return text_value
    for coding in code.get("coding") or []:
        if not isinstance(coding, dict):
            continue
        display = coding.get("display") or coding.get("code")
        if display:
            return str(display)
    return None


def _enum_value(value: Any) -> str | None:
    return value.value if hasattr(value, "value") else (str(value) if value is not None else None)


def _plain_text(value: str | None, *, limit: int = 240) -> str | None:
    """Strip rich-text tags for the artifact; the record view shows this text."""
    if not value:
        return None
    text = re.sub(r"<[^>]+>", " ", value)
    text = " ".join(html.unescape(text).split())
    return text[:limit] or None


def _observation_value(observation: Observation) -> tuple[Any, str | None]:
    quantity = observation.value_quantity if isinstance(observation.value_quantity, dict) else None
    if quantity is not None and quantity.get("value") is not None:
        return quantity["value"], quantity.get("unit")
    if observation.value_string:
        return observation.value_string, None
    if isinstance(observation.value_codeable_concept, dict):
        return _code_text(observation.value_codeable_concept), None
    return None, None


def _numeric_value(observation: Observation) -> float | None:
    for value in (observation.normalized_value, observation.raw_value):
        if value is not None:
            return value
    quantity = observation.value_quantity if isinstance(observation.value_quantity, dict) else None
    if quantity is not None and quantity.get("value") is not None:
        try:
            return float(quantity["value"])
        except (TypeError, ValueError):
            return None
    return None


def _reference_range(observation: Observation) -> dict[str, Any] | None:
    """The stored range for one observation, never a recomputed one.

    The observation's printed lab range wins over its FHIR range; when both
    are absent the patient's biomarker definition is the last stored source.
    """
    resolved = lab_range_from_observation(observation)
    if resolved is not None and (
        resolved.low is not None or resolved.high is not None or resolved.text
    ):
        return {
            "low": resolved.low,
            "high": resolved.high,
            "text": resolved.text,
            "source": resolved.source,
        }
    biomarker = getattr(observation, "biomarker", None)
    if biomarker is not None and (
        biomarker.reference_range_min is not None or biomarker.reference_range_max is not None
    ):
        return {
            "low": biomarker.reference_range_min,
            "high": biomarker.reference_range_max,
            "text": None,
            "source": "biomarker",
        }
    return None


def _observation_item(observation: Observation, *, status: str | None = None) -> dict[str, Any]:
    value, unit = _observation_value(observation)
    item: dict[str, Any] = {
        "source_type": "observation",
        "source_id": str(observation.id),
        "source_origin": "examination" if observation.examination_id else "synced",
        "date": _iso(observation.effective_datetime or observation.created_at),
        "name": _code_text(observation.code),
        "value": value,
        "unit": unit,
    }
    if status is not None:
        item["status"] = status
    return item


def _examination_item(examination: ExaminationModel) -> dict[str, Any]:
    return {
        "source_type": "examination",
        "source_id": str(examination.id),
        "date": _iso(examination.examination_date or examination.created_at),
        "category": examination.category,
        # ExaminationDetail renders ``examination.notes`` (sanitized); this is
        # the same field, stripped to plain text. ``patient_notes`` is omitted.
        "notes": _plain_text(examination.notes),
        "doctors": [doctor.name for doctor in examination.doctors if doctor.name],
    }


def _document_item(document: DocumentModel) -> dict[str, Any]:
    document_type = (
        document.category_concept.name if document.category_concept else None
    ) or "document"
    return {
        "source_type": "document",
        "source_id": str(document.id),
        "date": _iso(document.created_at),
        "document_type": document_type,
        "status": document.status,
    }


def _medication_item(medication: Medication) -> dict[str, Any]:
    frequency = medication.frequency
    if isinstance(frequency, dict):
        frequency = _code_text(frequency)
    return {
        "source_type": "medication",
        "source_id": str(medication.id),
        "date": _iso(medication.start_date or medication.created_at),
        "name": _code_text(medication.code),
        "dose": medication.dosage,
        "frequency": frequency,
        "status": _enum_value(medication.status),
        "start_date": _iso(medication.start_date),
        "end_date": _iso(medication.end_date),
    }


def _allergy_item(allergy: AllergyIntolerance) -> dict[str, Any]:
    return {
        "source_type": "allergy",
        "source_id": str(allergy.id),
        "date": _iso(allergy.onset_date or allergy.created_at),
        "name": _code_text(allergy.code),
        "category": _enum_value(allergy.category),
        "criticality": _enum_value(allergy.criticality),
        "clinical_status": _enum_value(allergy.clinical_status),
    }


def _vaccine_item(vaccine: PatientImmunization) -> dict[str, Any]:
    return {
        "source_type": "vaccine",
        "source_id": str(vaccine.id),
        "date": _iso(vaccine.administered_at or vaccine.created_at),
        "name": _code_text(vaccine.vaccine_code),
        "dose_number": vaccine.dose_number,
        "status": _enum_value(vaccine.status),
    }


def _condition_item(event: ClinicalEvent) -> dict[str, Any]:
    return {
        "source_type": "clinical_event",
        "source_id": str(event.id),
        "date": _iso(event.onset_date or event.created_at),
        "title": event.title,
        "description": event.description,
        "status": _enum_value(event.status),
        "onset_date": _iso(event.onset_date),
        "resolved_date": _iso(event.resolved_date),
    }


def _cap_changes(changes: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """Keep the newest ``MAX_CHANGES`` across every category, then regroup."""
    flat: list[tuple[str, int, dict[str, Any], str]] = []
    for rank, key in enumerate(CHANGE_ORDER):
        for item in changes.get(key, []):
            flat.append((str(item.get("date") or ""), rank, item, key))
    flat.sort(key=lambda row: row[0], reverse=True)
    capped: dict[str, list[dict[str, Any]]] = {key: [] for key in CHANGE_ORDER}
    for _date, _rank, item, key in flat[:MAX_CHANGES]:
        capped[key].append(item)
    return capped


def _change_predicate(
    *,
    date_column: Any,
    created_column: Any,
    since_date: dt.date,
    since_dt: dt.datetime,
) -> Any:
    """Rows that are new since ``since`` by clinical date, else creation time."""
    if date_column.type.python_type is dt.date:
        return or_(
            date_column >= since_date,
            and_(date_column.is_(None), created_column >= since_dt),
        )
    return or_(
        date_column >= since_dt,
        and_(date_column.is_(None), created_column >= since_dt),
    )


async def _patient_exists(db: AsyncSession, tenant_id: UUID, patient_id: UUID) -> bool:
    result = await db.execute(
        select(Patient.id).where(
            Patient.id == patient_id,
            Patient.tenant_id == tenant_id,
            Patient.deleted_at.is_(None),
        )
    )
    return result.scalar_one_or_none() is not None


async def build_visit_summary(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID,
    since: dt.date | dt.datetime | str,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Assemble the deterministic summary payload in reading order.

    The caller owns authorization; this function enforces the hard
    tenant/patient pair and raises ``NotFoundError`` for a foreign patient.
    """
    since_date = _normalize_since(since)
    generated_at = _utcnow(now)
    _validate_since_window(since_date, generated_at)
    if not await _patient_exists(db, tenant_id, patient_id):
        raise NotFoundError("Patient not found")

    since_dt = dt.datetime.combine(since_date, dt.time.min, tzinfo=dt.UTC)

    observations = (
        (
            await db.execute(
                select(Observation)
                .where(
                    Observation.tenant_id == tenant_id,
                    Observation.patient_id == patient_id,
                    Observation.deleted_at.is_(None),
                    _change_predicate(
                        date_column=Observation.effective_datetime,
                        created_column=Observation.created_at,
                        since_date=since_date,
                        since_dt=since_dt,
                    ),
                )
                .order_by(
                    func.coalesce(Observation.effective_datetime, Observation.created_at).desc()
                )
                .limit(MAX_CHANGES)
            )
        )
        .scalars()
        .all()
    )

    examinations = (
        (
            await db.execute(
                select(ExaminationModel)
                .where(
                    ExaminationModel.tenant_id == tenant_id,
                    ExaminationModel.patient_id == patient_id,
                    ExaminationModel.deleted_at.is_(None),
                    _change_predicate(
                        date_column=ExaminationModel.examination_date,
                        created_column=ExaminationModel.created_at,
                        since_date=since_date,
                        since_dt=since_dt,
                    ),
                )
                .order_by(
                    ExaminationModel.examination_date.desc().nullslast(),
                    ExaminationModel.created_at.desc(),
                )
                .limit(MAX_CHANGES)
            )
        )
        .scalars()
        .all()
    )

    documents = (
        (
            await db.execute(
                select(DocumentModel)
                .where(
                    DocumentModel.tenant_id == tenant_id,
                    DocumentModel.patient_id == patient_id,
                    DocumentModel.deleted_at.is_(None),
                    DocumentModel.created_at >= since_dt,
                )
                .order_by(DocumentModel.created_at.desc())
                .limit(MAX_CHANGES)
            )
        )
        .scalars()
        .all()
    )

    medications = (
        (
            await db.execute(
                select(Medication)
                .where(
                    Medication.tenant_id == tenant_id,
                    Medication.patient_id == patient_id,
                    Medication.deleted_at.is_(None),
                    _change_predicate(
                        date_column=Medication.start_date,
                        created_column=Medication.created_at,
                        since_date=since_date,
                        since_dt=since_dt,
                    ),
                )
                .order_by(
                    Medication.start_date.desc().nullslast(),
                    Medication.created_at.desc(),
                )
                .limit(MAX_CHANGES)
            )
        )
        .scalars()
        .all()
    )

    allergies = (
        (
            await db.execute(
                select(AllergyIntolerance)
                .where(
                    AllergyIntolerance.tenant_id == tenant_id,
                    AllergyIntolerance.patient_id == patient_id,
                    AllergyIntolerance.deleted_at.is_(None),
                    _change_predicate(
                        date_column=AllergyIntolerance.onset_date,
                        created_column=AllergyIntolerance.created_at,
                        since_date=since_date,
                        since_dt=since_dt,
                    ),
                )
                .order_by(
                    func.coalesce(
                        AllergyIntolerance.onset_date, AllergyIntolerance.created_at
                    ).desc()
                )
                .limit(MAX_CHANGES)
            )
        )
        .scalars()
        .all()
    )

    vaccines = (
        (
            await db.execute(
                select(PatientImmunization)
                .where(
                    PatientImmunization.tenant_id == tenant_id,
                    PatientImmunization.patient_id == patient_id,
                    PatientImmunization.deleted_at.is_(None),
                    _change_predicate(
                        date_column=PatientImmunization.administered_at,
                        created_column=PatientImmunization.created_at,
                        since_date=since_date,
                        since_dt=since_dt,
                    ),
                )
                .order_by(
                    func.coalesce(
                        PatientImmunization.administered_at, PatientImmunization.created_at
                    ).desc()
                )
                .limit(MAX_CHANGES)
            )
        )
        .scalars()
        .all()
    )

    active_conditions = (
        (
            await db.execute(
                select(ClinicalEvent)
                .where(
                    ClinicalEvent.tenant_id == tenant_id,
                    ClinicalEvent.patient_id == patient_id,
                    ClinicalEvent.deleted_at.is_(None),
                    ClinicalEvent.status == ClinicalEventStatus.ACTIVE,
                )
                .order_by(
                    ClinicalEvent.onset_date.desc().nullslast(), ClinicalEvent.created_at.desc()
                )
                .limit(MAX_SECTION_ITEMS)
            )
        )
        .scalars()
        .all()
    )

    today = generated_at.date()
    current_medications = (
        (
            await db.execute(
                select(Medication)
                .where(
                    Medication.tenant_id == tenant_id,
                    Medication.patient_id == patient_id,
                    Medication.deleted_at.is_(None),
                    Medication.status == MedicationStatus.ACTIVE,
                    or_(Medication.start_date.is_(None), Medication.start_date <= today),
                    or_(Medication.end_date.is_(None), Medication.end_date >= today),
                )
                .order_by(Medication.start_date.desc().nullslast(), Medication.created_at.desc())
                .limit(MAX_SECTION_ITEMS)
            )
        )
        .scalars()
        .all()
    )

    active_allergies = (
        (
            await db.execute(
                select(AllergyIntolerance)
                .where(
                    AllergyIntolerance.tenant_id == tenant_id,
                    AllergyIntolerance.patient_id == patient_id,
                    AllergyIntolerance.deleted_at.is_(None),
                    AllergyIntolerance.clinical_status == AllergyClinicalStatus.ACTIVE,
                )
                .order_by(
                    AllergyIntolerance.onset_date.desc().nullslast(),
                    AllergyIntolerance.created_at.desc(),
                )
                .limit(MAX_SECTION_ITEMS)
            )
        )
        .scalars()
        .all()
    )

    all_vaccines = (
        (
            await db.execute(
                select(PatientImmunization)
                .where(
                    PatientImmunization.tenant_id == tenant_id,
                    PatientImmunization.patient_id == patient_id,
                    PatientImmunization.deleted_at.is_(None),
                    PatientImmunization.status == ImmunizationStatus.COMPLETED,
                )
                .order_by(
                    PatientImmunization.administered_at.desc().nullslast(),
                    PatientImmunization.created_at.desc(),
                )
                .limit(MAX_VACCINES)
            )
        )
        .scalars()
        .all()
    )

    recent_visits = (
        (
            await db.execute(
                select(ExaminationModel)
                .where(
                    ExaminationModel.tenant_id == tenant_id,
                    ExaminationModel.patient_id == patient_id,
                    ExaminationModel.deleted_at.is_(None),
                )
                .order_by(
                    ExaminationModel.examination_date.desc().nullslast(),
                    ExaminationModel.created_at.desc(),
                )
                .limit(MAX_RECENT_VISITS)
            )
        )
        .scalars()
        .all()
    )

    out_of_range = await _latest_out_of_range(db, tenant_id=tenant_id, patient_id=patient_id)

    changes_since = _cap_changes(
        {
            "observations": [_observation_item(row) for row in observations],
            "examinations": [_examination_item(row) for row in examinations],
            "documents": [_document_item(row) for row in documents],
            "medications": [_medication_item(row) for row in medications],
            "allergies": [_allergy_item(row) for row in allergies],
            "vaccines": [_vaccine_item(row) for row in vaccines],
        }
    )

    sections = {
        "changes_since": changes_since,
        "active_conditions": [_condition_item(row) for row in active_conditions],
        "current_medications": [_medication_item(row) for row in current_medications],
        "allergies": [_allergy_item(row) for row in active_allergies],
        "vaccines": [_vaccine_item(row) for row in all_vaccines],
        "out_of_range_results": out_of_range,
        "recent_visits": [_examination_item(row) for row in recent_visits],
        "open_questions": [],
    }

    has_data = any(_section_has_data(key, value) for key, value in sections.items())

    return {
        "since": since_date.isoformat(),
        "generated_at": generated_at.isoformat(),
        "patient_id": str(patient_id),
        "narrative_version": SUMMARY_NARRATIVE_VERSION,
        "section_order": list(SECTION_ORDER),
        "change_order": list(CHANGE_ORDER),
        "changes_since": sections["changes_since"],
        "active_conditions": sections["active_conditions"],
        "current_medications": sections["current_medications"],
        "allergies": sections["allergies"],
        "vaccines": sections["vaccines"],
        "out_of_range_results": sections["out_of_range_results"],
        "recent_visits": sections["recent_visits"],
        "open_questions": sections["open_questions"],
        "has_data": has_data,
    }


def _section_has_data(key: str, value: Any) -> bool:
    if key == "changes_since":
        return any(bool(items) for items in value.values())
    return bool(value)


async def _latest_out_of_range(
    db: AsyncSession, *, tenant_id: UUID, patient_id: UUID
) -> list[dict[str, Any]]:
    """The newest observation per marker, kept only when it is out of range."""
    from app.services.analytics import _get_observation_status

    rows = (
        (
            await db.execute(
                select(Observation)
                .where(
                    Observation.tenant_id == tenant_id,
                    Observation.patient_id == patient_id,
                    Observation.deleted_at.is_(None),
                )
                .order_by(
                    func.coalesce(Observation.effective_datetime, Observation.created_at).desc()
                )
                .limit(_OUT_OF_RANGE_SCAN_LIMIT)
            )
        )
        .scalars()
        .all()
    )

    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for observation in rows:
        name = _code_text(observation.code)
        key = (
            str(observation.biomarker_id)
            if observation.biomarker_id
            else (name or str(observation.id))
        )
        if key in seen:
            continue
        seen.add(key)

        reference_range = _reference_range(observation)
        status = await _get_observation_status(
            name or "",
            _numeric_value(observation),
            observation,
            ref_min=(reference_range or {}).get("low"),
            ref_max=(reference_range or {}).get("high"),
        )
        if status not in _OUT_OF_RANGE_STATES:
            continue
        item = _observation_item(observation, status=status)
        item["reference_range"] = reference_range
        items.append(item)
        if len(items) >= MAX_OUT_OF_RANGE:
            break
    return items


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


async def _load_state(db: AsyncSession, tenant_id: UUID, patient_id: UUID) -> dt.datetime | None:
    result = await db.execute(
        select(PatientSummaryState.summary_dirty_at).where(
            PatientSummaryState.tenant_id == tenant_id,
            PatientSummaryState.patient_id == patient_id,
        )
    )
    return result.scalar_one_or_none()


def _cache_key(
    *,
    tenant_id: UUID,
    patient_id: UUID,
    since_date: dt.date,
    render_format: str,
    narrative_version: str,
) -> list[Any]:
    return [
        VisitSummaryCache.tenant_id == tenant_id,
        VisitSummaryCache.patient_id == patient_id,
        VisitSummaryCache.since == since_date,
        VisitSummaryCache.format == render_format,
        VisitSummaryCache.narrative_version == narrative_version,
    ]


async def prune_expired_summary_cache(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID | None = None,
    now: dt.datetime | None = None,
) -> int:
    """Delete rows older than 24 hours; returns the number removed."""
    cutoff = _utcnow(now) - CACHE_RETENTION
    clauses = [
        VisitSummaryCache.tenant_id == tenant_id,
        VisitSummaryCache.cached_at < cutoff,
    ]
    if patient_id is not None:
        clauses.append(VisitSummaryCache.patient_id == patient_id)
    result = await db.execute(delete(VisitSummaryCache).where(*clauses))
    return int(result.rowcount or 0)


async def prune_expired_summary_cache_all(
    db: AsyncSession, *, now: dt.datetime | None = None
) -> int:
    """Delete every expired summary row across tenants (retention job)."""
    cutoff = _utcnow(now) - CACHE_RETENTION
    result = await db.execute(delete(VisitSummaryCache).where(VisitSummaryCache.cached_at < cutoff))
    return int(result.rowcount or 0)


async def get_cached_summary(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID,
    since: dt.date | dt.datetime | str,
    render_format: str = "html",
    narrative_version: str = SUMMARY_NARRATIVE_VERSION,
    now: dt.datetime | None = None,
) -> CachedArtifact | None:
    """Return a fresh cached artifact, or ``None`` when it must regenerate.

    A row older than 24 h is pruned. A row older than the patient's
    ``summary_dirty_at`` watermark is deleted and never served.
    """
    render_format = _validate_format(render_format)
    since_date = _normalize_since(since)
    now = _utcnow(now)
    _validate_since_window(since_date, now)

    await db.execute(
        delete(VisitSummaryCache).where(
            VisitSummaryCache.tenant_id == tenant_id,
            VisitSummaryCache.patient_id == patient_id,
            VisitSummaryCache.cached_at < now - CACHE_RETENTION,
        )
    )

    row = (
        await db.execute(
            select(VisitSummaryCache).where(
                *_cache_key(
                    tenant_id=tenant_id,
                    patient_id=patient_id,
                    since_date=since_date,
                    render_format=render_format,
                    narrative_version=narrative_version,
                )
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None

    dirty_at = await _load_state(db, tenant_id, patient_id)
    if dirty_at is not None and dirty_at > row.cached_at:
        await db.delete(row)
        return None

    content: str | bytes | None = (
        row.rendered_text if render_format == "html" else row.rendered_bytes
    )
    if content is None:
        await db.delete(row)
        return None
    return CachedArtifact(
        render_format=render_format,
        content=content,
        cached_at=row.cached_at,
    )


async def store_cached_summary(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID,
    since: dt.date | dt.datetime | str,
    render_format: str,
    content: str | bytes,
    narrative_version: str = SUMMARY_NARRATIVE_VERSION,
    now: dt.datetime | None = None,
) -> None:
    """Upsert one rendered artifact into the cache row."""
    render_format = _validate_format(render_format)
    since_date = _normalize_since(since)
    now = _utcnow(now)
    _validate_since_window(since_date, now)
    text_value = content if render_format == "html" else None
    bytes_value = content if render_format == "pdf" else None
    if not isinstance(content, (str, bytes)) or not content:
        raise ValidationError("Summary content must be non-empty")

    stmt = pg_insert(VisitSummaryCache).values(
        tenant_id=tenant_id,
        patient_id=patient_id,
        since=since_date,
        format=render_format,
        narrative_version=narrative_version,
        rendered_text=text_value,
        rendered_bytes=bytes_value,
        cached_at=now,
    )
    stmt = stmt.on_conflict_do_update(
        constraint="uq_visit_summary_cache_key",
        set_={
            "rendered_text": text_value,
            "rendered_bytes": bytes_value,
            "cached_at": now,
            "updated_at": text("now()"),
        },
    )
    await db.execute(stmt)

    keep = (
        select(VisitSummaryCache.id)
        .where(
            VisitSummaryCache.tenant_id == tenant_id,
            VisitSummaryCache.patient_id == patient_id,
        )
        .order_by(VisitSummaryCache.cached_at.desc())
        .limit(MAX_CACHE_ROWS_PER_PATIENT)
    )
    await db.execute(
        delete(VisitSummaryCache).where(
            VisitSummaryCache.tenant_id == tenant_id,
            VisitSummaryCache.patient_id == patient_id,
            VisitSummaryCache.id.not_in(keep),
        )
    )


async def invalidate_visit_summary_cache(
    db: AsyncSession, *, tenant_id: UUID, patient_id: UUID
) -> int:
    """Delete every cached artifact for one patient (grant transitions).

    The DELETE runs without autoflush: a grant-create caller has a pending
    INSERT in the session, and flushing it here would raise the duplicate-key
    IntegrityError before the caller's own conflict mapping can catch it.
    """
    with db.no_autoflush:
        result = await db.execute(
            delete(VisitSummaryCache).where(
                VisitSummaryCache.tenant_id == tenant_id,
                VisitSummaryCache.patient_id == patient_id,
            )
        )
    return int(result.rowcount or 0)


async def mark_summary_dirty(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID,
    now: dt.datetime | None = None,
) -> None:
    """Bump the per-patient watermark (also done by the DB triggers)."""
    dirty_at = _utcnow(now)
    stmt = pg_insert(PatientSummaryState).values(
        tenant_id=tenant_id,
        patient_id=patient_id,
        summary_dirty_at=dirty_at,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[PatientSummaryState.patient_id],
        set_={"summary_dirty_at": dirty_at},
    )
    await db.execute(stmt)


async def get_or_render_visit_summary(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID,
    since: dt.date | dt.datetime | str,
    render_format: str = "html",
    narrative_version: str = SUMMARY_NARRATIVE_VERSION,
    now: dt.datetime | None = None,
    include_payload: bool = False,
) -> tuple[str | bytes, dict[str, Any] | None]:
    """Serve the cache or regenerate it from one assembled payload.

    Returns ``(content, payload)``. ``payload`` is ``None`` on a cache hit
    unless ``include_payload`` is true, in which case the same deterministic
    assembly is run so the JSON bridge surface can return the data projection;
    the rendered artifact is still the cached one.
    """
    from app.services.clinical.visit_summary_renderer import (
        render_summary_html,
        render_summary_pdf_bounded,
    )

    render_format = _validate_format(render_format)
    cached = await get_cached_summary(
        db,
        tenant_id=tenant_id,
        patient_id=patient_id,
        since=since,
        render_format=render_format,
        narrative_version=narrative_version,
        now=now,
    )
    if cached is not None:
        payload = (
            await build_visit_summary(
                db, tenant_id=tenant_id, patient_id=patient_id, since=since, now=now
            )
            if include_payload
            else None
        )
        return cached.content, payload

    payload = await build_visit_summary(
        db,
        tenant_id=tenant_id,
        patient_id=patient_id,
        since=since,
        now=now,
    )
    content: str | bytes = (
        render_summary_html(payload)
        if render_format == "html"
        else await render_summary_pdf_bounded(payload)
    )
    await store_cached_summary(
        db,
        tenant_id=tenant_id,
        patient_id=patient_id,
        since=since,
        render_format=render_format,
        content=content,
        narrative_version=narrative_version,
        now=now,
    )
    return content, payload
