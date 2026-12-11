"""Merged, cursor-paginated patient timeline (bridge W3.0.6).

The timeline is a read-only projection of the bound patient's record across
eight sources: observations, examinations, documents, clinical events,
clinical-event occurrences, medication start and stop dates, vaccines and
medication dose occurrences. Each row is normalised to one
:class:`TimelineItem` wire shape and the sources are merged in a single newest
-first order.

Cursor design
-------------
The sort key is ``(timestamp, rank, id)`` all descending. ``rank`` is the
source's fixed position in :data:`_SOURCES`, so equal timestamps across
sources still order deterministically; ``id`` breaks the remaining tie inside
one source. The opaque cursor is the base64url encoding of the last item's
``{t, k, i}``. Every source applies the *exact* predicate that follows the
cursor, so a page never repeats or skips a row even when a newer row is
inserted between two page requests (the newer row sorts before the cursor and
is excluded from the next page).

The caller owns permission checks: this module filters hard on tenant +
patient only. Document rows are included only when the caller passes
``include_documents=True`` (the bridge decides that from ``DOCUMENT_READ``).
"""

from __future__ import annotations

import base64
import binascii
import datetime
import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager

from app.core.errors import ValidationError
from app.models.clinical_event import ClinicalEvent, ClinicalEventOccurrence
from app.models.document_model import DocumentModel
from app.models.examination_model import ExaminationModel
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Observation
from app.models.fhir.vaccine import PatientImmunization
from app.models.medication_dose_event import MedicationDoseEvent


@dataclass(frozen=True)
class _Source:
    """One timeline source: model, fixed rank, sort expression and filters.

    Most sources own ``tenant_id``/``patient_id`` directly. A child table
    (``clinical_event_occurrences``) carries neither, so ``tenant_column`` /
    ``patient_column`` may name the parent's columns while ``joins`` supplies
    the parent join; ``extra_clauses`` carries the source's own visibility and
    null-date predicates.
    """

    name: str
    rank: int
    model: Any
    date_expr: Any
    soft_deleted: bool = True
    tenant_column: Any = None
    patient_column: Any = None
    joins: tuple[Any, ...] = ()
    extra_clauses: tuple[Any, ...] = ()
    load_options: tuple[Any, ...] = ()


#: Fixed source order. A higher rank sorts *later* on an equal timestamp, which
#: makes the global order total and keeps a cursor meaningful across sources.
_SOURCES: tuple[_Source, ...] = (
    _Source(
        "clinical_event_occurrence",
        9,
        ClinicalEventOccurrence,
        ClinicalEventOccurrence.occurred_at,
        soft_deleted=False,
        tenant_column=ClinicalEvent.tenant_id,
        patient_column=ClinicalEvent.patient_id,
        joins=(ClinicalEventOccurrence.event,),
        extra_clauses=(ClinicalEvent.deleted_at.is_(None),),
        load_options=(contains_eager(ClinicalEventOccurrence.event),),
    ),
    _Source(
        "medication_stop",
        8,
        Medication,
        Medication.end_date,
        extra_clauses=(Medication.end_date.is_not(None),),
    ),
    _Source(
        "medication_start",
        7,
        Medication,
        Medication.start_date,
        extra_clauses=(Medication.start_date.is_not(None),),
    ),
    _Source(
        "vaccine",
        6,
        PatientImmunization,
        PatientImmunization.administered_at,
        extra_clauses=(PatientImmunization.administered_at.is_not(None),),
    ),
    _Source(
        "clinical_event",
        5,
        ClinicalEvent,
        func.coalesce(ClinicalEvent.onset_date, ClinicalEvent.created_at),
    ),
    _Source("document", 4, DocumentModel, DocumentModel.created_at),
    _Source("dose", 3, MedicationDoseEvent, MedicationDoseEvent.scheduled_at, False),
    _Source(
        "examination",
        2,
        ExaminationModel,
        func.coalesce(ExaminationModel.examination_date, ExaminationModel.created_at),
    ),
    _Source(
        "observation",
        1,
        Observation,
        func.coalesce(Observation.effective_datetime, Observation.created_at),
    ),
)

_TYPE_ALIASES: dict[str, str] = {
    "observation": "observation",
    "observations": "observation",
    "examination": "examination",
    "examinations": "examination",
    "document": "document",
    "documents": "document",
    "clinical_event": "clinical_event",
    "clinical_events": "clinical_event",
    "clinical-event": "clinical_event",
    "clinical-events": "clinical_event",
    "event": "clinical_event",
    "events": "clinical_event",
    "clinical_event_occurrence": "clinical_event_occurrence",
    "clinical_event_occurrences": "clinical_event_occurrence",
    "clinical-event-occurrence": "clinical_event_occurrence",
    "clinical-event-occurrences": "clinical_event_occurrence",
    "occurrence": "clinical_event_occurrence",
    "occurrences": "clinical_event_occurrence",
    "medication_start": "medication_start",
    "medication-start": "medication_start",
    "medication_started": "medication_start",
    "medication_stop": "medication_stop",
    "medication-stop": "medication_stop",
    "medication_stopped": "medication_stop",
    "vaccine": "vaccine",
    "vaccines": "vaccine",
    "immunization": "vaccine",
    "immunizations": "vaccine",
    "dose": "dose",
    "doses": "dose",
}

_RANK_BY_NAME = {source.name: source.rank for source in _SOURCES}
_NAME_BY_RANK = {source.rank: source.name for source in _SOURCES}

DEFAULT_LIMIT = 50
MAX_LIMIT = 100


def _encode_cursor(item: dict[str, Any]) -> str:
    payload = {
        "t": item["date"],
        "k": item["type"],
        "i": item["id"],
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime.datetime, int, UUID]:
    """Decode an opaque cursor; a malformed one is a 400 (never a silent reset)."""
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        when = _parse_datetime(payload["t"])
        source = _TYPE_ALIASES[str(payload["k"])]
        item_id = UUID(str(payload["i"]))
    except (KeyError, ValueError, TypeError, binascii.Error, json.JSONDecodeError) as exc:
        raise ValidationError("Invalid timeline cursor") from exc
    if when is None:
        raise ValidationError("Invalid timeline cursor")
    return when, _RANK_BY_NAME[source], item_id


def _parse_datetime(raw: Any) -> datetime.datetime | None:
    """Parse an ISO 8601 date/datetime; naive values are UTC."""
    if raw is None or raw == "":
        return None
    try:
        value = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValidationError("Invalid timeline timestamp") from exc
    return value if value.tzinfo is not None else value.replace(tzinfo=datetime.UTC)


def _normalize_types(types: Any) -> set[str] | None:
    """Normalise the ``type`` filter to the closed source vocabulary."""
    if types is None:
        return None
    if isinstance(types, str):
        raw = [part.strip() for part in types.split(",")]
    elif isinstance(types, (list, tuple, set)):
        raw = [str(part).strip() for part in types]
    else:
        raw = [str(types).strip()]
    wanted: set[str] = set()
    for value in raw:
        if not value:
            continue
        lowered = value.lower()
        if lowered in {"medication", "medications"}:
            # One user-facing "medication" filter selects both synthetic
            # start/stop rows.
            wanted.update({"medication_start", "medication_stop"})
            continue
        name = _TYPE_ALIASES.get(lowered)
        if name is None:
            raise ValidationError(f"Unknown timeline type: {value}")
        wanted.add(name)
    return wanted or None


def _code_text(code: Any) -> str | None:
    """The human label of a FHIR CodeableConcept, never a raw value."""
    if not isinstance(code, dict):
        return None
    text = code.get("text")
    if isinstance(text, str) and text.strip():
        return text
    for coding in code.get("coding") or []:
        if not isinstance(coding, dict):
            continue
        display = coding.get("display") or coding.get("code")
        if display:
            return str(display)
    return None


def _observation_item(row: Observation, when: datetime.datetime) -> dict[str, Any]:
    value = row.value_quantity if isinstance(row.value_quantity, dict) else None
    if value is not None and value.get("value") is not None:
        unit = value.get("unit") or ""
        subtitle = f"{value['value']} {unit}".strip()
    else:
        subtitle = row.value_string
    return {
        "type": "observation",
        "id": str(row.id),
        "title": _code_text(row.code),
        "subtitle": subtitle,
        "date": when.isoformat(),
    }


def _examination_item(row: ExaminationModel, when: datetime.datetime) -> dict[str, Any]:
    return {
        "type": "examination",
        "id": str(row.id),
        "title": "Examination",
        "subtitle": row.extraction_status,
        "date": when.isoformat(),
    }


def _document_item(row: DocumentModel, when: datetime.datetime) -> dict[str, Any]:
    return {
        "type": "document",
        "id": str(row.id),
        "title": row.filename,
        "subtitle": row.status,
        "date": when.isoformat(),
    }


def _clinical_event_item(row: ClinicalEvent, when: datetime.datetime) -> dict[str, Any]:
    status = row.status.value if hasattr(row.status, "value") else row.status
    return {
        "type": "clinical_event",
        "id": str(row.id),
        "title": row.title,
        "subtitle": status,
        "date": when.isoformat(),
    }


def _dose_item(row: MedicationDoseEvent, when: datetime.datetime) -> dict[str, Any]:
    status = row.status.value if hasattr(row.status, "value") else row.status
    return {
        "type": "dose",
        "id": str(row.id),
        "title": "Medication dose",
        "subtitle": status,
        "date": when.isoformat(),
    }


def _vaccine_item(row: PatientImmunization, when: datetime.datetime) -> dict[str, Any]:
    status = row.status.value if hasattr(row.status, "value") else row.status
    code = row.vaccine_code if isinstance(row.vaccine_code, dict) else None
    return {
        "type": "vaccine",
        "id": str(row.id),
        "title": _code_text(code) or "Vaccine",
        "subtitle": status,
        "date": when.isoformat(),
    }


def _medication_item(row: Medication, when: datetime.datetime, *, stopped: bool) -> dict[str, Any]:
    label = _code_text(row.code) or "Medication"
    return {
        "type": "medication_stop" if stopped else "medication_start",
        "id": str(row.id),
        "title": label,
        "subtitle": "Stopped" if stopped else "Started",
        "date": when.isoformat(),
    }


def _medication_start_item(row: Medication, when: datetime.datetime) -> dict[str, Any]:
    return _medication_item(row, when, stopped=False)


def _medication_stop_item(row: Medication, when: datetime.datetime) -> dict[str, Any]:
    return _medication_item(row, when, stopped=True)


def _occurrence_item(row: ClinicalEventOccurrence, when: datetime.datetime) -> dict[str, Any]:
    event = getattr(row, "event", None)
    title = row.title or (getattr(event, "title", None) if event is not None else None)
    subtitle = row.severity
    if subtitle is None and row.intensity is not None:
        subtitle = f"Intensity {row.intensity}"
    return {
        "type": "clinical_event_occurrence",
        "id": str(row.id),
        "title": title or "Clinical event",
        "subtitle": subtitle,
        "date": when.isoformat(),
    }


_ITEM_BUILDERS = {
    "observation": _observation_item,
    "examination": _examination_item,
    "document": _document_item,
    "clinical_event": _clinical_event_item,
    "dose": _dose_item,
    "vaccine": _vaccine_item,
    "medication_start": _medication_start_item,
    "medication_stop": _medication_stop_item,
    "clinical_event_occurrence": _occurrence_item,
}


def _as_datetime(value: Any) -> Any:
    """Normalise a DATE column result to an aware datetime.

    ``Medication.start_date``/``end_date`` are ``DATE``; every other source is
    a timestamp. The merge key compares values, so a bare ``date`` must never
    meet a ``datetime``.
    """
    if isinstance(value, datetime.datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=datetime.UTC)
    if isinstance(value, datetime.date):
        return datetime.datetime.combine(value, datetime.time.min, tzinfo=datetime.UTC)
    return value


def _source_predicate(source: _Source, patient_id: UUID, tenant_id: UUID):
    tenant_column = (
        source.tenant_column if source.tenant_column is not None else source.model.tenant_id
    )
    patient_column = (
        source.patient_column if source.patient_column is not None else source.model.patient_id
    )
    clauses = [
        tenant_column == tenant_id,
        patient_column == patient_id,
        *source.extra_clauses,
    ]
    if source.soft_deleted:
        clauses.append(source.model.deleted_at.is_(None))
    return and_(*clauses)


def _select_source(source: _Source, ts: Any, clauses: list[Any], limit: int):
    """One source's page query, with the joins/options the source declares."""
    stmt = select(source.model, ts.label("timeline_ts"))
    if source.joins:
        stmt = stmt.join(*source.joins)
    if source.load_options:
        stmt = stmt.options(*source.load_options)
    return stmt.where(*clauses).order_by(ts.desc(), source.model.id.desc()).limit(limit)


async def build_timeline(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID,
    cursor: str | None = None,
    types: Any = None,
    from_: Any = None,
    to: Any = None,
    limit: int = DEFAULT_LIMIT,
    include_documents: bool = True,
) -> dict[str, Any]:
    """Merge every timeline source into one cursor page."""
    limit = max(1, min(int(limit), MAX_LIMIT))
    wanted = _normalize_types(types)
    start = _parse_datetime(from_)
    end = _parse_datetime(to)
    if start is not None and end is not None and start > end:
        raise ValidationError("from must not be after to")

    cursor_parts = _decode_cursor(cursor) if cursor else None

    merged: list[tuple[tuple, dict[str, Any]]] = []
    for source in _SOURCES:
        if source.name == "document" and not include_documents:
            continue
        if wanted is not None and source.name not in wanted:
            continue

        ts = source.date_expr
        clauses = [_source_predicate(source, patient_id, tenant_id)]
        if start is not None:
            clauses.append(ts >= start)
        if end is not None:
            clauses.append(ts <= end)
        if cursor_parts is not None:
            when, rank, item_id = cursor_parts
            if source.rank < rank:
                clauses.append(ts <= when)
            elif source.rank == rank:
                clauses.append(
                    or_(ts < when, and_(ts == when, source.model.id < item_id))
                )
            else:
                clauses.append(ts < when)

        rows = (await db.execute(_select_source(source, ts, clauses, limit))).all()
        builder = _ITEM_BUILDERS[source.name]
        for row, when in rows:
            when = _as_datetime(when)
            item = builder(row, when)
            key = (when, source.rank, str(item["id"]))
            merged.append((key, item))

    merged.sort(key=lambda pair: pair[0], reverse=True)
    page = merged[:limit]
    items = [item for _key, item in page]
    next_cursor = _encode_cursor(items[-1]) if len(items) == limit else None
    return {"items": items, "next_cursor": next_cursor}


__all__ = ["build_timeline"]
