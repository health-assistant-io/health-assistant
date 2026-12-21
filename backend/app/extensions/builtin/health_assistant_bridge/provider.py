# ruff: noqa: E501 -- pre-existing long lines, moved verbatim from integrations/; reflow when touched
import contextlib
import datetime
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.ai.schemas.nlp import MetricMappingRequest
from app.core.authz.permissions import Permission
from app.core.config import settings
from app.core.errors import DomainError
from app.extensions.sdk import BaseHealthProvider, BridgeError
from app.extensions.sdk.observation_builder import ObservationBuilder
from app.models.enums import ExtractionOrigin, IntegrationSyncStream
from app.models.user_integration import UserIntegration
from app.schemas.fhir.observation import ObservationCreate

logger = logging.getLogger(__name__)

# Per-request document upload byte cap for the bridge's /documents path.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

#: Table-driven errors shared by the bridge CGM resolve/query calls: incoming
#: ``CGMQueryError.code`` (or the reading-limit code) → ``(status, code)``.
#: Unknown query codes fall back to ``(400, "validation")``. The schema
#: exporter collects these codes alongside literal ``BridgeError`` sites.
BRIDGE_TABLE_ERRORS: dict[str, tuple[int, str]] = {
    "cgm_invalid_window": (400, "cgm_invalid_window"),
    "cgm_invalid_thresholds": (400, "cgm_invalid_thresholds"),
    "cgm_invalid_timezone": (400, "cgm_invalid_timezone"),
    "cgm_biomarker_not_glucose": (400, "cgm_biomarker_not_glucose"),
    "cgm_reading_limit_exceeded": (400, "cgm_reading_limit_exceeded"),
}


def _cgm_bridge_error(code: str, message: str) -> BridgeError:
    status, bridge_code = BRIDGE_TABLE_ERRORS.get(code, (400, "validation"))
    return BridgeError(status, bridge_code, message)


#: BRG-005: hard cap on the number of records one ``POST /sync`` may carry
#: (flat ``records`` plus every examination's nested records). A larger batch
#: is rejected with HTTP 413 ``payload_too_large`` rather than processed in one
#: transaction under the 40 MiB body cap.
MAX_SYNC_RECORDS = 1000

#: ADR-0089 §6 response size budget for the signed ``GET /catalog`` route.
MAX_CATALOG_RESPONSE_BYTES = 256 * 1024

#: BRG-012: the only proposal-kind resolver the bridge credential may
#: resolve. ``record_only`` is the resolver of the read-only ``ask_user`` card
#: (``app/extensions/hitl-proposal-kinds.json``): resolution records the answer
#: and writes no record. Every other resolver names a write path, so a leaked
#: bridge secret must not resolve it — the guard denies by default.
HITL_BRIDGE_READ_ONLY_PROPOSAL_RESOLVERS = frozenset({"record_only"})

# ``BRIDGE_FEATURES`` and ``BRIDGE_SURFACE_FLAGS`` are derived from the route
# descriptor table further down (single source of truth for route metadata).


def enabled_bridge_surfaces(settings: Any) -> list[str]:
    """The kill-switch surface names currently turned on for this server."""
    return [name for name, flag in BRIDGE_SURFACE_FLAGS.items() if getattr(settings, flag, False)]


def _flatten_reference_range(raw: Any) -> dict[str, float] | None:
    """Normalize a stored ``reference_range`` to the flat ``{low, high}`` shape.

    The bridge push writes the flat shape, but FHIR-imported / OCR / REST rows
    store the FHIR list shape ``[{low: {value, unit}, high: {...}}, ...]``.
    Returns None when nothing meaningful remains.
    """
    if isinstance(raw, list):
        if not raw:
            return None
        raw = raw[0]
    if not isinstance(raw, dict):
        return None

    low = raw.get("low")
    high = raw.get("high")
    if isinstance(low, dict):
        low = low.get("value")
    if isinstance(high, dict):
        high = high.get("value")

    out: dict[str, float] = {}
    if low is not None:
        with contextlib.suppress(TypeError, ValueError):
            out["low"] = float(low)
    if high is not None:
        with contextlib.suppress(TypeError, ValueError):
            out["high"] = float(high)
    return out or None


def _relative_score(value: float | None, low: float | None, high: float | None) -> float | None:
    """Relative position of a value within its reference range (0.0-1.0).

    Mirrors ``ObservationBuilder.build()``: (value - low) / (high - low),
    clamped to [0.0, 1.0]; 0.5 when the range is incomplete (missing bound or
    high <= low). None for non-numeric values.
    """
    if value is None:
        return None
    if low is None or high is None or high <= low:
        return 0.5
    score = (value - low) / (high - low)
    return max(0.0, min(1.0, score))


def _outcome_buckets(items: Any) -> list[dict[str, Any]]:
    """Group ingest-report entries into ``[{code, count}]`` buckets.

    The sync response is a machine surface: the engine's structs carry a
    display string, a patient id and (for duplicates) a timestamp — none of
    which may cross the wire. Only the metric code and its count do.
    """
    counts: dict[str | None, int] = {}
    for item in items:
        code = item.get("code") if isinstance(item, dict) else getattr(item, "code", None)
        counts[code] = counts.get(code, 0) + 1
    return [{"code": code, "count": count} for code, count in counts.items()]


def _sync_outcome(report: Any) -> dict[str, list[dict[str, Any]]]:
    """The three outcome buckets a ``/sync`` answer carries."""
    rejected = _outcome_buckets(report.rejections)
    uncovered = report.rejected - len(report.rejections)
    if uncovered > 0:
        rejected.append({"code": None, "count": uncovered})
    return {
        "rejected": rejected,
        "mapping_gaps": _outcome_buckets(report.mapping_gaps),
        "possible_duplicates": _outcome_buckets(report.possible_duplicates),
    }


def _sync_debug_summary(sync_payload: Any) -> dict[str, Any]:
    """Counts/codes only — never values, notes or record bodies.

    ``/sync`` carries PHI (blood pressure, glucose, clinical notes). The debug
    sink may record the shape of the batch (how many records of each type, how
    many carried an id or a coded value), but a log line must never be a copy
    of the patient's data (W1 exit evaluation; BRG-014).
    """
    flat = list(sync_payload.records or [])
    exams = list(sync_payload.examinations or [])
    nested = [record for exam in exams for record in (exam.records or [])]
    all_records = flat + nested
    record_types: dict[str, int] = {}
    for record in all_records:
        record_types[record.type] = record_types.get(record.type, 0) + 1
    return {
        "client_version": sync_payload.client_version,
        "source_system": sync_payload.source_system,
        "records": len(all_records),
        "examinations": len(exams),
        "record_types": record_types,
        "with_external_id": sum(1 for record in all_records if record.external_id),
        "with_coded_value": sum(1 for record in all_records if record.value_codeable_concept),
    }


def _sync_failure_detail(exc: BaseException) -> dict[str, str]:
    """Machine-only failure identity — never the raw exception text.

    SQLAlchemy/asyncpg exceptions embed the SQL statement and its bound
    parameters (values, notes, ids). A server log, the debug sink and
    ``integration_sync_logs.error_message`` therefore get only the exception
    class and the stable charter code.
    """
    from app.extensions.errors import machine_error_detail

    return {
        "code": machine_error_detail(exc)["code"],
        "error_type": type(exc).__name__,
    }


def _active_rows(rows: Any) -> list[Any]:
    """The non-soft-deleted members of a loaded relationship collection.

    The section endpoints (`/documents`, `/medications`, …) all filter
    ``deleted_at IS NULL`` — the exam counts and detail sections use the
    same envelope so the card counts always match what the sections list.
    """
    return [r for r in (rows or []) if r.deleted_at is None]


def _observation_point_from_telemetry(
    row: dict[str, Any], b_def: Any, patient_id: UUID
) -> dict[str, Any]:
    """Map a telemetry row + its BiomarkerDefinition to the ObservationPoint shape.

    The bridge read contract must not branch on source (FHIR vs telemetry), so
    the synthesized row mirrors ``Observation.to_dict()`` field-for-field, with
    the same flat ``reference_range`` normalization applied everywhere.
    """
    from app.models.enums import CodingSystem

    value = row.get("value")
    raw_value = row.get("raw_value", value)
    unit = row.get("unit")
    code = getattr(b_def, "code", None)

    system = getattr(b_def, "coding_system", None)
    if isinstance(system, str):
        system = (
            CodingSystem(system)
            if system in CodingSystem._value2member_map_
            else CodingSystem.CUSTOM
        )
    if system is None:
        system = CodingSystem.CUSTOM
    system_url = getattr(system, "fhir_system", None)

    vt = getattr(b_def, "value_type", None)
    if hasattr(vt, "value"):
        vt = vt.value

    return {
        "id": str(row.get("id")),
        "tenant_id": str(row.get("tenant_id")) if row.get("tenant_id") else None,
        "status": "final",
        "category": None,
        "code": {"coding": [{"system": system_url, "code": code}], "text": b_def.name},
        "subject": {"reference": f"Patient/{patient_id}"},
        "effective_datetime": row.get("timestamp"),
        "value_quantity": {"value": value, "unit": unit} if value is not None else None,
        "value_string": None,
        "value_codeable_concept": None,
        "reference_range": _flatten_reference_range(
            {"low": b_def.reference_range_min, "high": b_def.reference_range_max}
        ),
        "interpretation": None,
        "component": None,
        "comment": None,
        "performer": None,
        "biomarker_id": str(b_def.id),
        "biomarker_slug": getattr(b_def, "slug", None),
        "biomarker_info": getattr(b_def, "info", None),
        "biomarker_aliases": getattr(b_def, "aliases", None) or [],
        "biomarker_value_type": vt,
        "biomarker_supports_multi_state": getattr(b_def, "supports_multi_state", False),
        "biomarker_reference_range_min": b_def.reference_range_min,
        "biomarker_reference_range_max": b_def.reference_range_max,
        "raw_value": raw_value,
        "normalized_value": value,
        "lab_reference_range": None,
        "normalized_unit": unit,
        "relative_score": _relative_score(
            value, b_def.reference_range_min, b_def.reference_range_max
        ),
        "method": None,
        "examination_id": None,
        "document_id": None,
        "patient_id": str(row.get("patient_id")) if row.get("patient_id") else None,
    }


def _effective_datetime_key(row: dict[str, Any]) -> datetime.datetime:
    """Sort key for the merged read: ISO ``effective_datetime`` -> UTC datetime."""
    ts = row.get("effective_datetime")
    if not ts:
        return datetime.datetime.min.replace(tzinfo=datetime.UTC)
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.datetime.min.replace(tzinfo=datetime.UTC)


def _dedup_by_biomarker(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop cross-source duplicates, keeping the newer row per biomarker.

    The FHIR side dedups by ``biomarker_id`` and the telemetry side by slug, but
    a biomarker with residue in both stores (a failed/in-progress migration)
    would otherwise appear twice. Keyed by ``biomarker_id`` when present, else
    by ``biomarker_slug``, else by row ``id`` (always unique). The newest row
    (by ``effective_datetime``) wins regardless of source, so stale residue is
    dropped whether the biomarker is currently FHIR or telemetry.
    """
    deduped: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = row.get("biomarker_id") or row.get("biomarker_slug") or row.get("id")
        existing = deduped.get(key)
        if existing is None or _effective_datetime_key(row) > _effective_datetime_key(existing):
            deduped[key] = row
    return list(deduped.values())


# --- Payloads for Two-Way Contract ---


class ClientRecord(BaseModel):
    type: str = Field(..., description="'quantitative' or 'categorical'")
    biomarker_id: str | None = Field(None, description="UUID of the mapped biomarker definition")
    code: str | None = None
    coding_system: str = Field(default="custom")
    name: str
    value: float | None = None
    value_string: str | None = None
    value_codeable_concept: dict[str, Any] | None = Field(
        None, description="FHIR valueCodeableConcept for STATE biomarkers"
    )
    unit: str | None = None
    timestamp: str | None = None
    reference_range: dict[str, float] | None = None
    interpretation: str | None = None
    performer: str | None = None
    external_id: str | None = Field(
        None, description="Per-emitted-row stable id (the client computes it)"
    )


class ClientExaminationRecord(BaseModel):
    id: str | None = None  # External ID (e.g., myhealth reportId)
    date: str | None = None  # Result Date
    lab_name: str | None = None  # Map to organization internally
    notes: str | None = None  # Clinician notes
    patient_notes: str | None = None
    category: str | None = None  # e.g., "Blood Test", "LIS Report"
    diagnoses: list[str] | None = Field(default_factory=list)
    impressions: str | None = None
    records: list[ClientRecord] | None = None  # The nested biomarkers


class SyncPayload(BaseModel):
    client_version: str
    source_system: str
    cursor: str | None = None
    records: list[ClientRecord] | None = None
    examinations: list[ClientExaminationRecord] | None = None


class MapRequestPayload(BaseModel):
    unmapped_metrics: list[MetricMappingRequest]


# Declarative route table served by ``handle_api_request``. Each descriptor
# names the HTTP method, literal-or-regex path pattern, and handler method;
# regex named groups are passed to the handler as keyword arguments. Optional
# metadata drives the derived dispatch, kill-switch, patient-read permission,
# feature-vocabulary and surface-flag maps, so route metadata lives in one
# place. Routed handlers share the uniform signature
# ``(integration, request, **named-groups)``.
@dataclass(frozen=True)
class BridgeRoute:
    """One declarative bridge API route descriptor."""

    method: str
    pattern: str | re.Pattern[str]
    handler: str
    #: Kill-switch setting checked before dispatch (404 ``feature_disabled``).
    feature_flag: str | None = None
    #: Handshake feature name advertised in ``bridge_features``.
    feature_name: str | None = None
    #: Surface name advertised in ``/status.surface_flags`` (flag = feature_flag).
    surface: str | None = None
    #: BRG-013 permission gating a patient-scoped read route.
    read_permission: Permission | None = None


#: Order of the surface-flag map in ``/status``; explicit so deriving the map
#: from the route table preserves the wire ordering clients already see.
_SURFACE_FLAG_ORDER: tuple[str, ...] = (
    "timeline",
    "search",
    "summary",
    "share_links",
    "grants",
    "catalog",
    "cgm_analytics",
)

#: Capability flags advertised in ``bridge_features`` that are not tied to one
#: route (enriched exams and assistant paths). Route-derived feature names
#: follow them in ``BRIDGE_FEATURES``.
_NON_ROUTE_BRIDGE_FEATURES: tuple[str, ...] = (
    "exam_enrichment",  # enriched exam list/detail (2026-10-10)
    "ai_assistant",  # /ai/* chat paths (R7 P1)
    "ai_streaming",  # POST /ai/chat/stream SSE (R7 P2)
)


BRIDGE_ROUTES: tuple[BridgeRoute, ...] = (
    BridgeRoute("GET", "status", "_api_status"),
    BridgeRoute(
        "GET",
        "catalog",
        "_api_catalog",
        feature_flag="BRIDGE_CATALOG_ENABLED",
        feature_name="device_catalog",
        surface="catalog",
        read_permission=Permission.PATIENT_READ,
    ),
    BridgeRoute(
        "GET",
        "analytics/cgm",
        "_read_cgm_analytics",
        feature_flag="BRIDGE_CGM_ANALYTICS_ENABLED",
        feature_name="cgm_analytics",
        surface="cgm_analytics",
        read_permission=Permission.CLINICAL_READ,
    ),
    BridgeRoute("POST", "map", "_api_map"),
    BridgeRoute("POST", "sync", "_api_sync"),
    # --- Phase 4: read/management paths (patient-scoped to the bound instance) ---
    BridgeRoute(
        "GET",
        "observations/latest",
        "_read_observations_latest",
        read_permission=Permission.CLINICAL_READ,
    ),
    BridgeRoute(
        "GET", "observations", "_read_observations", read_permission=Permission.CLINICAL_READ
    ),
    BridgeRoute("GET", "biomarkers", "_read_biomarkers", read_permission=Permission.CLINICAL_READ),
    BridgeRoute(
        "GET", "examinations", "_read_examinations", read_permission=Permission.CLINICAL_READ
    ),
    BridgeRoute("POST", "examinations", "_create_examination"),
    BridgeRoute(
        "POST",
        re.compile(r"^examinations/(?P<exam_id>[^/]+)/documents$"),
        "_upload_document",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^examinations/(?P<exam_id>[^/]+)$"),
        "_delete_examination",
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^examinations/(?P<exam_id>[^/]+)$"),
        "_read_examination_detail",
        read_permission=Permission.CLINICAL_READ,
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^examinations/(?P<exam_id>[^/]+)/documents$"),
        "_list_documents",
        read_permission=Permission.DOCUMENT_READ,
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^examinations/(?P<exam_id>[^/]+)/status$"),
        "_examination_extraction_status",
        read_permission=Permission.CLINICAL_READ,
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^examinations/(?P<exam_id>[^/]+)/logs$"),
        "_extraction_logs",
        read_permission=Permission.CLINICAL_READ,
    ),
    BridgeRoute(
        "GET", "documents", "_list_documents_all", read_permission=Permission.DOCUMENT_READ
    ),
    # --- W3.0: bridge write + search surfaces (kill-switched) ---
    BridgeRoute(
        "POST",
        "documents",
        "_upload_document_standalone",
        feature_flag="BRIDGE_DOCUMENT_WRITES_ENABLED",
    ),
    BridgeRoute(
        "PATCH",
        re.compile(r"^documents/(?P<doc_id>[^/]+)$"),
        "_update_document",
        feature_flag="BRIDGE_DOCUMENT_WRITES_ENABLED",
    ),
    BridgeRoute(
        "PUT",
        re.compile(r"^examinations/(?P<exam_id>[^/]+)$"),
        "_update_examination",
        feature_flag="BRIDGE_EXAM_UPDATE_ENABLED",
    ),
    # Cross-entity search (document hits additionally require DOCUMENT_READ in
    # the handler).
    BridgeRoute(
        "POST",
        "search",
        "_search",
        feature_flag="BRIDGE_SEARCH_ENABLED",
        surface="search",
        read_permission=Permission.CLINICAL_READ,
    ),
    # Merged timeline: CLINICAL_READ gates the route; the handler additionally
    # checks DOCUMENT_READ and omits document items when it is absent.
    BridgeRoute(
        "POST",
        "timeline",
        "_read_timeline",
        feature_flag="BRIDGE_TIMELINE_ENABLED",
        surface="timeline",
        read_permission=Permission.CLINICAL_READ,
    ),
    # Outbound grants (owner share management). Listing requires the grant
    # permission plus ADMIN-level patient reach in the handler; revoke is a
    # write with its own permission + ADMIN + grantor check.
    BridgeRoute(
        "GET",
        "grants",
        "_list_grants",
        feature_flag="BRIDGE_GRANTS_ENABLED",
        surface="grants",
        read_permission=Permission.PATIENT_GRANT,
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^grants/(?P<grant_id>[^/]+)$"),
        "_revoke_grant",
        feature_flag="BRIDGE_GRANTS_ENABLED",
        surface="grants",
    ),
    # --- W3.4: deterministic summary + frozen share links (kill-switched) ---
    # Deterministic visit summary: the service is authorization-blind; the
    # handler re-checks the bound patient's reach before touching the cache.
    BridgeRoute(
        "POST",
        "summary",
        "_read_summary",
        feature_flag="BRIDGE_SUMMARY_ENABLED",
        surface="summary",
        read_permission=Permission.CLINICAL_READ,
    ),
    # Share links are owner artifacts minted with a URL: all three routes need
    # ``patient:grant`` + ADMIN reach, never a read permission (a leaked
    # ``clinical:read`` credential must not create a bearer PHI URL). The
    # create/list/revoke handlers add the ADMIN + ownership check.
    BridgeRoute(
        "GET",
        "share-links",
        "_list_share_links",
        feature_flag="BRIDGE_SHARE_ENABLED",
        surface="share_links",
        read_permission=Permission.PATIENT_GRANT,
    ),
    BridgeRoute(
        "POST",
        "share-links",
        "_create_share_link",
        feature_flag="BRIDGE_SHARE_ENABLED",
        surface="share_links",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^share-links/(?P<link_id>[^/]+)$"),
        "_revoke_share_link",
        feature_flag="BRIDGE_SHARE_ENABLED",
        surface="share_links",
    ),
    BridgeRoute("GET", "ai/sessions", "_ai_list_sessions"),
    BridgeRoute("POST", "ai/chat", "_ai_chat"),
    BridgeRoute("POST", "ai/chat/stream", "_ai_chat_stream"),
    BridgeRoute("POST", "ai/transcribe", "_ai_transcribe"),
    BridgeRoute(
        "GET",
        re.compile(r"^ai/sessions/(?P<session_id>[^/]+)/messages$"),
        "_ai_session_messages",
    ),
    BridgeRoute(
        "PATCH",
        re.compile(r"^ai/sessions/(?P<session_id>[^/]+)$"),
        "_ai_rename_session",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^ai/sessions/(?P<session_id>[^/]+)$"),
        "_ai_delete_session",
    ),
    BridgeRoute(
        "POST",
        re.compile(r"^ai/sessions/(?P<session_id>[^/]+)/tasks/(?P<proposal_id>[^/]+)/resolve$"),
        "_ai_resolve_task",
    ),
    BridgeRoute(
        "POST",
        re.compile(r"^ai/sessions/(?P<session_id>[^/]+)/resume$"),
        "_ai_resume_stream",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^documents/(?P<doc_id>[^/]+)$"),
        "_delete_document",
    ),
    BridgeRoute(
        "POST",
        re.compile(r"^documents/(?P<doc_id>[^/]+)/extract$"),
        "_trigger_document_extraction",
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^documents/(?P<doc_id>[^/]+)$"),
        "_read_document_detail",
        read_permission=Permission.DOCUMENT_READ,
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^documents/(?P<doc_id>[^/]+)/content$"),
        "_send_document_content",
        read_permission=Permission.DOCUMENT_READ,
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^documents/(?P<doc_id>[^/]+)/preview$"),
        "_send_document_preview",
        read_permission=Permission.DOCUMENT_READ,
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^documents/(?P<doc_id>[^/]+)/text$"),
        "_read_document_text",
        read_permission=Permission.DOCUMENT_READ,
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^documents/(?P<doc_id>[^/]+)/extract/status$"),
        "_document_extraction_status",
        read_permission=Permission.DOCUMENT_READ,
    ),
    # --- Phase 3: clinical-record read paths (patient-scoped) ---
    BridgeRoute(
        "GET", "medications", "_read_medications", read_permission=Permission.CLINICAL_READ
    ),
    BridgeRoute("GET", "doses", "_read_doses", read_permission=Permission.CLINICAL_READ),
    BridgeRoute("GET", "allergies", "_read_allergies", read_permission=Permission.CLINICAL_READ),
    BridgeRoute("GET", "vaccines", "_read_vaccines", read_permission=Permission.CLINICAL_READ),
    BridgeRoute(
        "GET",
        "clinical-events",
        "_read_clinical_events",
        read_permission=Permission.CLINICAL_READ,
    ),
    BridgeRoute(
        "GET",
        re.compile(r"^clinical-events/(?P<event_id>[^/]+)$"),
        "_read_clinical_event_detail",
        read_permission=Permission.CLINICAL_READ,
    ),
    # Read-only catalogs: not patient-scoped rows, but a narrowed credential
    # must still hold a read permission to enumerate them.
    BridgeRoute("GET", "doctors", "_read_doctors", read_permission=Permission.PATIENT_READ),
    BridgeRoute("GET", "changes", "_changes_since", read_permission=Permission.CLINICAL_READ),
    # --- Phase 6: clinical-record mutations (patient-scoped to the bound instance) ---
    BridgeRoute("POST", "medications", "_create_medication"),
    BridgeRoute("POST", "dose-events", "_create_dose_event"),
    BridgeRoute(
        "PUT",
        re.compile(r"^medications/(?P<medication_id>[^/]+)$"),
        "_update_medication",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^medications/(?P<medication_id>[^/]+)$"),
        "_delete_medication",
    ),
    BridgeRoute("POST", "allergies", "_create_allergy"),
    BridgeRoute(
        "PUT",
        re.compile(r"^allergies/(?P<allergy_id>[^/]+)$"),
        "_update_allergy",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^allergies/(?P<allergy_id>[^/]+)$"),
        "_delete_allergy",
    ),
    BridgeRoute("POST", "vaccines", "_create_vaccine"),
    BridgeRoute(
        "PUT",
        re.compile(r"^vaccines/(?P<vaccine_id>[^/]+)$"),
        "_update_vaccine",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^vaccines/(?P<vaccine_id>[^/]+)$"),
        "_delete_vaccine",
    ),
    BridgeRoute("POST", "clinical-events", "_create_clinical_event"),
    BridgeRoute(
        "PUT",
        re.compile(r"^clinical-events/(?P<event_id>[^/]+)$"),
        "_update_clinical_event",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^clinical-events/(?P<event_id>[^/]+)$"),
        "_delete_clinical_event",
    ),
    BridgeRoute(
        "POST",
        re.compile(r"^clinical-events/(?P<event_id>[^/]+)/occurrences$"),
        "_add_clinical_event_occurrence",
    ),
    BridgeRoute("POST", "doctors", "_create_doctor"),
    BridgeRoute(
        "PUT",
        re.compile(r"^doctors/(?P<doctor_id>[^/]+)$"),
        "_update_doctor",
    ),
    BridgeRoute(
        "DELETE",
        re.compile(r"^doctors/(?P<doctor_id>[^/]+)$"),
        "_delete_doctor",
    ),
    # --- Phase 7: notification inbox + preferences (owner-scoped, NOT patient-scoped) ---
    # The bridge integration is bound to one patient, but notifications are
    # addressed to the *owner* (the user who onboarded the integration).
    # The inbox + preferences therefore key on ``integration.user_id`` +
    # ``integration.tenant_id``, never on ``_bound_patient_id``.
    BridgeRoute("GET", "notifications/inbox", "_notification_inbox"),
    BridgeRoute("GET", "notifications/unread-count", "_notification_unread_count"),
    BridgeRoute("POST", "notifications/read-all", "_notification_read_all"),
    BridgeRoute("GET", "notifications/preferences", "_notification_preferences"),
    BridgeRoute(
        "PUT",
        re.compile(r"^notifications/preferences/(?P<kind_id>[^/]+)$"),
        "_notification_set_preference",
    ),
    BridgeRoute("GET", "notifications/triggers", "_notification_list_triggers"),
    BridgeRoute("POST", "notifications/triggers", "_notification_create_trigger"),
    BridgeRoute(
        "DELETE",
        re.compile(r"^notifications/triggers/(?P<trigger_id>[^/]+)$"),
        "_notification_delete_trigger",
    ),
    BridgeRoute(
        "PATCH",
        re.compile(r"^notifications/(?P<recipient_id>[^/]+)/(?P<action>read|dismiss)$"),
        "_notification_mark",
    ),
    # --- Phase 8: native push device registration (owner-scoped) ---
    BridgeRoute("POST", "notifications/register-device", "_register_push_device"),
    BridgeRoute("POST", "notifications/confirm-device", "_confirm_push_device"),
    BridgeRoute(
        "DELETE",
        re.compile(r"^notifications/register-device/(?P<device_id>[^/]+)$"),
        "_unregister_push_device",
    ),
    BridgeRoute("GET", "devices", "_list_push_devices"),
)


def _validate_bridge_routes(routes: tuple[BridgeRoute, ...]) -> None:
    """Refuse duplicate dispatch rows/handlers and inconsistent surface metadata."""
    keys = [
        (
            route.method,
            route.pattern if isinstance(route.pattern, str) else route.pattern.pattern,
        )
        for route in routes
    ]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate bridge route method/pattern")
    handlers = [route.handler for route in routes]
    if len(handlers) != len(set(handlers)):
        raise ValueError("duplicate bridge route handler")
    surfaces: dict[str, str] = {}
    for route in routes:
        if route.surface is None:
            continue
        if route.feature_flag is None:
            raise ValueError(
                f"bridge route {route.handler!r} declares a surface without a feature flag"
            )
        previous = surfaces.setdefault(route.surface, route.feature_flag)
        if previous != route.feature_flag:
            raise ValueError(f"bridge surface {route.surface!r} mixes feature flags")
    if set(surfaces) != set(_SURFACE_FLAG_ORDER):
        raise ValueError("bridge surface descriptors do not match _SURFACE_FLAG_ORDER")


def _surface_flag_map(routes: tuple[BridgeRoute, ...]) -> dict[str, str]:
    declared: dict[str, str] = {}
    for route in routes:
        if route.surface is not None and route.feature_flag is not None:
            declared[route.surface] = route.feature_flag
    return {surface: declared[surface] for surface in _SURFACE_FLAG_ORDER}


_validate_bridge_routes(BRIDGE_ROUTES)

# Derived exports: keep the historical module-level names and shapes so
# dispatch, schema export and the frozen route-inventory tests all read one
# descriptor table.
_ROUTES: list[tuple[str, str | re.Pattern[str], str]] = [
    (route.method, route.pattern, route.handler) for route in BRIDGE_ROUTES
]

#: W3.0.11: new-surface kill-switches, derived from route descriptors. The
#: dispatcher checks these before the read guard/handler and answers 404
#: ``feature_disabled`` when the flag is off. Only the new routes are gated —
#: the pre-existing document reads and exam read/create/delete stay live
#: regardless.
_ROUTE_FEATURE_FLAGS: dict[str, str] = {
    route.handler: route.feature_flag for route in BRIDGE_ROUTES if route.feature_flag is not None
}

#: BRG-013: every route that reads a patient's record must resolve the
#: integration's scoped principal and require the matching read permission.
#: Derived from the ``read_permission`` descriptors above. A handler absent
#: from this map is either a write, an owner-scoped surface
#: (notifications/inbox/devices), or the liveness probe. The 403/404
#: distinction is owned by
#: :meth:`HealthAssistantBridgeProvider._authorize_patient_read`.
PATIENT_SCOPED_READ_PERMISSIONS: dict[str, Permission] = {
    route.handler: route.read_permission
    for route in BRIDGE_ROUTES
    if route.read_permission is not None
}

# The closed feature-flag vocabulary the signed status handshake serves as
# ``bridge_features`` (flags, not semver math, drive client gating). Single
# source of truth for ``_api_status`` and the exported sub-API schema; route
# features derive from the descriptor table after the non-route capacities.
BRIDGE_FEATURES: list[str] = [
    *_NON_ROUTE_BRIDGE_FEATURES,
    *(route.feature_name for route in BRIDGE_ROUTES if route.feature_name is not None),
]

#: The operator kill-switch surfaces reported on ``/status.surface_flags``.
#: Unlike ``bridge_features`` (always-on capabilities), these are the runtime
#: flag values, so a client can gate a route before its first request.
#: Derived from route descriptors in stable wire order. An older server omits
#: the key entirely; clients then fall back to a 404 ``feature_disabled``
#: probe rather than guessing.
BRIDGE_SURFACE_FLAGS: dict[str, str] = _surface_flag_map(BRIDGE_ROUTES)


class HealthAssistantBridgeProvider(BaseHealthProvider):
    domain = "health_assistant_bridge"

    #: ``POST /map`` runs an LLM extraction call but has no ``ai/`` prefix.
    #: Audit 2026-10-18 F19: charge it to the same per-instance AI bucket as
    #: the chat paths (30/5min) instead of the generic proxy budget.
    ai_api_paths = ("map",)

    async def handle_api_request(
        self, integration: UserIntegration, path: str, method: str, request: Any
    ) -> dict[str, Any]:
        """Handle two-way API requests from headless clients.

        Auth is enforced entirely by the platform endpoint
        (``integration_api_proxy``): an ``api_secret`` is required and the
        route verifies ``X-Api-Signature`` (HMAC-SHA256,
        ``METHOD\\n<path>\\n[<timestamp>\\n]<raw_body>``) plus a mandatory
        ``X-Api-Timestamp`` on **every** path before dispatch reaches this
        handler, failing closed when no secret is configured — only the
        unsigned minimal ``GET /status`` liveness probe is answered without
        a signature. The provider therefore never re-verifies — the
        endpoint is the single auth chokepoint, and a request arriving here
        is already authenticated by a valid HMAC signature.

        Dispatch is table-driven via the module-level ``BRIDGE_ROUTES``
        descriptor table (derived into ``_ROUTES``): the first entry whose
        method matches and whose literal path equals the request path (or
        whose anchored regex matches it) is called with ``integration``,
        ``request`` and the regex's named groups as keyword arguments.
        Unmatched requests raise ``NotImplementedError``.
        """
        await self.log_debug_payload(
            integration,
            f"API Request: {method} /{path}",
            {"path": path, "method": method},
        )

        for route_method, pattern, handler_name in _ROUTES:
            if route_method != method:
                continue
            if isinstance(pattern, str):
                if path == pattern:
                    self._enforce_route_flag(handler_name)
                    await self._guard_patient_read(handler_name, integration)
                    return await getattr(self, handler_name)(integration, request=request)
                continue
            match = pattern.match(path)
            if match is not None:
                self._enforce_route_flag(handler_name)
                await self._guard_patient_read(handler_name, integration)
                return await getattr(self, handler_name)(
                    integration, request=request, **match.groupdict()
                )

        raise NotImplementedError(
            f"Path '{path}' with method '{method}' is not supported by the bridge API."
        )

    @staticmethod
    def route_template(path: str, method: str) -> str | None:
        """BRG-030: the templated route for a request (never a raw id).

        Used by the proxy's audit ledger so one call is attributable to a
        route pattern (``ai/sessions/{session_id}/messages``) without logging
        any path parameter.
        """
        # The signed schema artifact is a documented virtual route (BRG-028):
        # served by the proxy, deliberately absent from ``_ROUTES``.
        if method == "GET" and path == "schema":
            return "schema"
        for route_method, pattern, _handler in _ROUTES:
            if route_method != method:
                continue
            if isinstance(pattern, str):
                if path == pattern:
                    return pattern
                continue
            if pattern.match(path) is not None:
                template = pattern.pattern.removeprefix("^").removesuffix("$")
                return re.sub(r"\(\?P<(\w+)>[^)]*\)", r"{\1}", template)
        return None

    async def _api_status(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """``GET /status``: server version, feature flags, latest SDK versions.

        ``request`` is part of the uniform route-handler signature but is
        unused — status reads only the manifest and the public config.
        """
        # Load the manifest to get the latest SDK versions
        import asyncio
        import json
        import os

        manifest_path = os.path.join(os.path.dirname(__file__), "manifest.json")

        def _read_manifest() -> dict:
            with open(manifest_path) as f:
                return json.load(f)

        sdks = {}
        if os.path.exists(manifest_path):
            try:
                sdks = (await asyncio.to_thread(_read_manifest)).get("sdks", {})
            except (OSError, ValueError) as e:
                logger.error("Failed to read manifest for sdks: %s", e)

        # The frontend/PWA origin for the mobile app's "Open in browser"
        # deep links. Returned here (over the ktor connection the app
        # already uses) so the app doesn't need a second network stack to
        # discover it. Same resolution as GET /api/v1/config/public.
        from app.core.config import settings
        from app.core.database import AsyncSessionLocal
        from app.core.public_config import resolve_public_config

        try:
            async with AsyncSessionLocal() as db:
                public_urls = await resolve_public_config(db)
        except Exception:
            public_urls = await resolve_public_config(None)

        return {
            "status": "active",
            "integration_id": str(integration.id),
            "last_synced_at": integration.last_synced_at.isoformat()
            if integration.last_synced_at
            else None,
            "cursor": self.get_cursor(integration, IntegrationSyncStream.TELEMETRY),
            "latest_sdks": sdks,
            "frontend_base_url": public_urls["frontend_base_url"],
            # Compatibility surface (2026-10-11): the server's own version
            # + the closed feature-flag list the mobile app gates on.
            # Flags (not semver math) drive gating — an older server
            # simply omits `bridge_features` and the app degrades.
            "server_version": settings.VERSION,
            "bridge_features": list(BRIDGE_FEATURES),
            # Runtime kill-switch values, so a paired client resolves the whole
            # surface in one request instead of discovering it by 404s. The
            # key is absent on servers older than this signal.
            "surface_flags": enabled_bridge_surfaces(settings),
        }

    async def _api_catalog(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """``GET /catalog``: verified catalog + device catalog + bound overlay.

        ADR-0089 §6: signed route, flattened (no ``catalog`` envelope). The
        catalog and bundled-manifest permission truth come from the shared
        catalog service; the overlay is scoped strictly to the bridge
        integration row's ``(tenant_id, user_id, patient_id)`` — request input
        never selects a patient or user. No tenant config, credentials,
        tokens, other patients or PHI are included.
        """
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.extensions.catalog.canonical import CanonicalJSONError, canonical_bytes
        from app.models.enums import IntegrationStatus
        from app.services.integration import catalog_service

        patient_id = self._bound_patient_id(integration)
        user_id = getattr(integration, "user_id", None)
        tenant_id = getattr(integration, "tenant_id", None)
        if user_id is None or tenant_id is None:
            raise BridgeError(400, "validation", "Bridge instance is not fully bound.")

        async with AsyncSessionLocal() as db:
            try:
                resolved = await catalog_service.load_effective_catalog(db)
            except catalog_service.CatalogServiceError as exc:
                logger.error("Bridge catalog unavailable: %s", exc.code)
                raise BridgeError(
                    503, "catalog_unavailable", "The integration catalog is unavailable."
                ) from None

            rows = (
                (
                    await db.execute(
                        select(UserIntegration)
                        .where(
                            UserIntegration.tenant_id == tenant_id,
                            UserIntegration.user_id == user_id,
                            UserIntegration.patient_id == patient_id,
                        )
                        .order_by(UserIntegration.provider.asc(), UserIntegration.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            overlay_entries: list[dict[str, Any]] = []
            installed: list[dict[str, Any]] = []
            for row in rows:
                status = getattr(row.status, "value", row.status)
                domain = str(row.provider)
                overlay_entries.append({"domain": domain, "status": str(status)})
                installed.append(
                    {
                        "integrationId": domain.replace("_", "-"),
                        "enabled": status == IntegrationStatus.ACTIVE.value,
                        "status": str(status),
                    }
                )

            try:
                web_payload = catalog_service.build_catalog_payload(
                    resolved,
                    patient_id=str(patient_id),
                    overlay_entries=overlay_entries,
                )
            except catalog_service.CatalogServiceError as exc:
                logger.error("Bridge catalog payload failed: %s", exc.code)
                raise BridgeError(
                    503, "catalog_unavailable", "The integration catalog is unavailable."
                ) from None

        catalog = web_payload["catalog"]
        integrations: list[dict[str, Any]] = []
        for entry in catalog["integrations"]:
            item = dict(entry)
            # T1 newer-version notice fields: consumed defensively so this
            # route stays valid whether or not the catalog service populates
            # them yet (ADR-0089 §8; reconciled at merge).
            item["updateAvailable"] = bool(entry.get("updateAvailable", False))
            item["requiresCoreUpgrade"] = bool(entry.get("requiresCoreUpgrade", False))
            integrations.append(item)

        response = {
            "schemaVersion": 1,
            "feature": "device_catalog",
            "catalogVersion": resolved.catalog.catalog_version,
            "catalogDigest": resolved.catalog.catalog_digest,
            "generatedAt": resolved.catalog.generated_at,
            "integrations": integrations,
            "devices": catalog["devices"],
            "installed": installed,
        }
        try:
            response = catalog_service.add_catalog_etag(response)
            size = len(canonical_bytes(response))
        except (catalog_service.CatalogServiceError, CanonicalJSONError):
            raise BridgeError(
                503, "catalog_unavailable", "The integration catalog is unavailable."
            ) from None
        if size > MAX_CATALOG_RESPONSE_BYTES:
            raise BridgeError(
                503,
                "catalog_unavailable",
                "The integration catalog exceeds the response size limit.",
            )
        return response

    async def _read_cgm_analytics(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """``GET /analytics/cgm``: stored glucose summary analytics.

        Signed route behind ``BRIDGE_CGM_ANALYTICS_ENABLED`` (off → typed
        ``404 feature_disabled``). Strictly scoped to the integration row's
        tenant and bound patient — request input never selects a patient.
        Reuses the web endpoint's validation/query layer so both surfaces
        return the same schema-versioned payload and typed 400 codes.
        """
        from app.core.database import AsyncSessionLocal
        from app.services.analytics.cgm_query import (
            CGMQueryError,
            CGMReadingLimitExceeded,
            get_cgm_analytics,
            resolve_cgm_query,
        )

        patient_id = self._bound_patient_id(integration)
        tenant_id = getattr(integration, "tenant_id", None)
        if tenant_id is None:
            raise BridgeError(400, "validation", "Bridge instance is not fully bound.")
        qp = request.query_params
        try:
            resolved = resolve_cgm_query(
                start_date=qp.get("start_date"),
                end_date=qp.get("end_date"),
                days=qp.get("days"),
                timezone=qp.get("timezone", "UTC"),
                very_low=qp.get("very_low"),
                low=qp.get("low"),
                high=qp.get("high"),
                very_high=qp.get("very_high"),
            )
        except CGMQueryError as exc:
            raise _cgm_bridge_error(exc.code, exc.message) from None

        async with AsyncSessionLocal() as db:
            try:
                return await get_cgm_analytics(
                    db,
                    tenant_id=str(tenant_id),
                    patient_id=patient_id,
                    patient_ref=str(patient_id),
                    start=resolved.start,
                    end=resolved.end,
                    days_in_window=resolved.days,
                    timezone_name=resolved.timezone,
                    biomarker_code=qp.get("biomarker_code"),
                    thresholds=resolved.thresholds,
                )
            except CGMQueryError as exc:
                raise _cgm_bridge_error(exc.code, exc.message) from None
            except CGMReadingLimitExceeded as exc:
                raise _cgm_bridge_error("cgm_reading_limit_exceeded", str(exc)) from None

    async def _api_map(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """``POST /map``: map raw metric names onto catalog entries via LLM."""
        # The client asks the backend to map raw names to existing catalog entries via LLM
        try:
            payload_data = await request.json()
            map_request = MapRequestPayload(**payload_data)
        except (TypeError, ValueError, RuntimeError) as e:
            raise BridgeError(400, "validation", "Invalid payload format.") from e

        return await self._handle_map_request(integration, map_request)

    async def _api_sync(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """``POST /sync``: push client records into the platform.

        BRG-001: a failed ingest is an error response (4xx/5xx + the typed
        envelope), never a 200 with ``success: false`` — SDK retry matrices
        branch on status, so a swallowed failure was never retried. BRG-005:
        at most :data:`MAX_SYNC_RECORDS` records per call.
        """
        # The client pushes data here
        try:
            payload_data = await request.json()
            sync_payload = SyncPayload(**payload_data)
        except (TypeError, ValueError, RuntimeError) as e:
            raise BridgeError(400, "validation", "Invalid Sync payload format.") from e

        total_records = len(sync_payload.records or []) + sum(
            len(exam.records or []) for exam in (sync_payload.examinations or [])
        )
        if total_records > MAX_SYNC_RECORDS:
            raise BridgeError(
                413,
                "payload_too_large",
                f"At most {MAX_SYNC_RECORDS} records per /sync request "
                f"(received {total_records}). Split the batch.",
            )

        debug_summary = _sync_debug_summary(sync_payload)

        # Use universal parsing logic
        builder = self.create_observation_builder(integration)

        try:
            from app.services.integration.integration_ingest import IngestReport

            ingest_report = IngestReport()
            inserted_count = await self._process_and_save_sync_data(
                integration, sync_payload, builder, report=ingest_report
            )

            # Update the cursor if provided by the client
            if sync_payload.cursor:
                self.set_cursor(integration, IntegrationSyncStream.TELEMETRY, sync_payload.cursor)

            outcome = _sync_outcome(ingest_report)
            debug_summary.update(
                {
                    "inserted": inserted_count,
                    "rejected": sum(bucket["count"] for bucket in outcome["rejected"]),
                    "mapping_gaps": sum(bucket["count"] for bucket in outcome["mapping_gaps"]),
                    "possible_duplicates": sum(
                        bucket["count"] for bucket in outcome["possible_duplicates"]
                    ),
                }
            )
            await self.log_debug_payload(
                integration,
                f"Sync Outcome ({sync_payload.source_system})",
                debug_summary,
            )

            return {
                "success": True,
                "metrics_synced": inserted_count,
                "message": "Data synchronized successfully",
                **outcome,
            }
        except (BridgeError, DomainError, ValueError):
            # Typed client errors keep their own status/code — BridgeError and
            # DomainError are mapped by the proxy; a bare ValueError is its 400.
            raise
        except Exception as e:
            # Machine surface: typed code + capped, authored detail — never
            # the raw exception string (audit 2026-10-18 F22). The exception
            # text (and a traceback's final line) can carry SQL bind values,
            # so even the log line carries only the class + stable code. A
            # failed ingest is a 500, not a 200 (BRG-001).
            from app.extensions.errors import machine_error_detail

            failure = machine_error_detail(e)
            logger.error(
                "[%s] Sync failed (type=%s code=%s)",
                self.domain,
                type(e).__name__,
                failure["code"],
            )
            raise BridgeError(500, failure["code"], failure["detail"]) from e

    def _bound_patient_id(self, integration: UserIntegration):
        """The one patient this instance can act on. Every read/create MUST
        filter by this — the resolved actor carries the OWNER's role (which can
        be ADMIN), so patient isolation is this explicit filter, not automatic.
        Mobile-app plan §4 "Patient scoping"."""
        from uuid import UUID

        pid = getattr(integration, "patient_id", None)
        if pid is None:
            raise BridgeError(
                400, "validation", "Bridge instance is not bound to a patient."
            ) from None
        return UUID(str(pid))

    async def _guard_patient_read(self, handler_name: str, integration: UserIntegration) -> None:
        """BRG-013: gate a patient-scoped read on the principal's own scope."""
        permission = PATIENT_SCOPED_READ_PERMISSIONS.get(handler_name)
        if permission is not None:
            await self._authorize_patient_read(integration, permission)

    @staticmethod
    def _enforce_route_flag(handler_name: str) -> None:
        """W3.0.11: a new surface's kill-switch is a 404, never a silent 200."""
        flag = _ROUTE_FEATURE_FLAGS.get(handler_name)
        if flag and not getattr(settings, flag, False):
            raise BridgeError(404, "feature_disabled", "This endpoint is disabled on this server.")

    async def _authorize_patient_read(
        self, integration: UserIntegration, permission: Permission
    ) -> None:
        """Resolve the principal once and enforce both layers of the read scope.

        The HMAC secret authenticates the *instance*; it must not outlive a
        narrowed or revoked principal. This resolves the integration's scoped
        principal (never the owner's whole role), requires the handler's read
        permission (a missing scope is a 403), and verifies the bound patient
        is still inside the credential's reach (a patient outside it answers
        404 — the same as a missing row, so existence does not leak). Reads
        that pass through a service (``/doses``) re-check at that seam; this
        guard is the uniform first gate for every route in
        :data:`PATIENT_SCOPED_READ_PERMISSIONS`.
        """
        from app.core.database import AsyncSessionLocal
        from app.core.errors import AuthorizationError, NotFoundError
        from app.models.patient_access_grant import GrantPermission
        from app.services.auth.access import check_patient_access, require_principal_permission
        from app.services.integration.integration_actor import resolve_integration_actor

        patient_id = self._bound_patient_id(integration)
        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            require_principal_permission(actor, permission)
            try:
                await check_patient_access(patient_id, actor, db, required=GrantPermission.READ)
            except AuthorizationError as exc:
                raise NotFoundError("Patient not found") from exc

    @staticmethod
    def _read_envelope(data: Any, cursor: str | None = None) -> dict[str, Any]:
        return {
            "data": data,
            "cursor": cursor,
            "cached_at": datetime.datetime.now(datetime.UTC).isoformat(),
        }

    async def _read_observations_latest(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """Latest value **per biomarker** (merged FHIR + telemetry).

        Merges ``list_observations_latest`` (one row per FHIR biomarker) with
        ``get_patient_telemetry_latest`` (one row per telemetry slug),
        normalizes both to the same ObservationPoint shape, sorts by effective
        time desc, and caps the merged list at the requested ``limit``.
        """
        from sqlalchemy import or_, select

        from app.core.database import AsyncSessionLocal
        from app.models.biomarker_model import BiomarkerDefinition
        from app.services.fhir.fhir_service import list_observations_latest
        from app.services.telemetry.telemetry_service import get_patient_telemetry_latest

        patient_id = self._bound_patient_id(integration)
        try:
            limit = int(request.query_params.get("limit", "50"))
        except (TypeError, ValueError):
            limit = 50
        items: list[dict[str, Any]] = []
        async with AsyncSessionLocal() as db:
            fhir_result = await list_observations_latest(
                tenant_id=integration.tenant_id, patient_id=patient_id, limit=limit
            )
            for row in fhir_result.get("items", []):
                row["reference_range"] = _flatten_reference_range(row.get("reference_range"))
                items.append(row)

            try:
                tele_rows = await get_patient_telemetry_latest(
                    db,
                    tenant_id=integration.tenant_id,
                    patient_id=patient_id,
                    limit=limit,
                )
            except Exception:
                logger.exception(
                    "Telemetry latest read failed for integration %s; returning FHIR-only",
                    integration.id,
                )
                tele_rows = []
            if tele_rows:
                slugs = [r["slug"] for r in tele_rows if r.get("slug")]
                defs: dict[str, Any] = {}
                if slugs:
                    res = await db.execute(
                        select(BiomarkerDefinition).where(
                            or_(
                                BiomarkerDefinition.tenant_id == integration.tenant_id,
                                BiomarkerDefinition.tenant_id.is_(None),
                            ),
                            BiomarkerDefinition.slug.in_(slugs),
                        )
                    )
                    defs = {b.slug: b for b in res.scalars().all()}
                for row in tele_rows:
                    b_def = defs.get(row.get("slug"))
                    if b_def is None:
                        continue
                    items.append(_observation_point_from_telemetry(row, b_def, patient_id))

        # Dedup across sources: a biomarker with residue in both stores (a
        # failed/in-progress migration) must appear once — the newer row wins.
        items = _dedup_by_biomarker(items)
        items.sort(key=_effective_datetime_key, reverse=True)
        return self._read_envelope(items[:limit])

    async def _read_observations(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.fhir.fhir_service import (
            list_observations,
            resolve_biomarker_definition,
        )
        from app.services.telemetry.telemetry_service import get_patient_telemetry_series

        patient_id = self._bound_patient_id(integration)
        qp = request.query_params
        try:
            limit = min(int(qp.get("limit", "200")), 500)
        except (TypeError, ValueError):
            limit = 200
        biomarker = qp.get("biomarker")
        async with AsyncSessionLocal() as db:
            if biomarker:
                b_def = await resolve_biomarker_definition(db, integration.tenant_id, biomarker)
                if b_def is not None and b_def.is_telemetry:
                    try:
                        rows = await get_patient_telemetry_series(
                            db,
                            tenant_id=integration.tenant_id,
                            patient_id=patient_id,
                            slug=b_def.slug,
                            start_date=qp.get("since"),
                            end_date=qp.get("until"),
                            limit=limit,
                        )
                    except Exception:
                        logger.exception(
                            "Telemetry series read failed for integration %s "
                            "(slug=%s); falling back to FHIR",
                            integration.id,
                            b_def.slug,
                        )
                        rows = []
                    if rows:
                        items = [
                            _observation_point_from_telemetry(row, b_def, patient_id)
                            for row in rows
                        ]
                        return self._read_envelope(items)
            result = await list_observations(
                tenant_id=integration.tenant_id,
                patient_id=patient_id,
                code=biomarker,
                start_date=qp.get("since"),
                end_date=qp.get("until"),
                limit=limit,
            )
        items = result.get("items", [])
        for row in items:
            row["reference_range"] = _flatten_reference_range(row.get("reference_range"))
        return self._read_envelope(items)

    async def _read_biomarkers(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        from sqlalchemy import or_, select

        from app.core.database import AsyncSessionLocal
        from app.models.biomarker_model import BiomarkerDefinition

        try:
            limit = min(int(request.query_params.get("limit", "500")), 1000)
        except (TypeError, ValueError):
            limit = 500
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                select(BiomarkerDefinition)
                .where(
                    or_(
                        BiomarkerDefinition.tenant_id == integration.tenant_id,
                        BiomarkerDefinition.tenant_id.is_(None),
                    )
                )
                .order_by(BiomarkerDefinition.name.asc())
                .limit(limit)
            )
            items = []
            for b in res.scalars().all():
                coding_system = getattr(b, "coding_system", None)
                if hasattr(coding_system, "value"):
                    coding_system = coding_system.value
                vt = getattr(b, "value_type", None)
                if hasattr(vt, "value"):
                    vt = vt.value
                items.append(
                    {
                        "id": str(b.id),
                        "name": b.name,
                        "slug": getattr(b, "slug", None),
                        "code": b.code,
                        "coding_system": coding_system,
                        # ``preferred_unit`` is the relationship — the old
                        # ``default_unit`` getattr always returned None.
                        "unit": b.preferred_unit.symbol if b.preferred_unit else None,
                        "is_telemetry": bool(getattr(b, "is_telemetry", False)),
                        "reference_range_min": b.reference_range_min,
                        "reference_range_max": b.reference_range_max,
                        "value_type": vt,
                        "info": getattr(b, "info", None),
                    }
                )
        return self._read_envelope(items)

    async def _read_examinations(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.examination_model import ExaminationModel

        patient_id = self._bound_patient_id(integration)
        try:
            limit = min(int(request.query_params.get("limit", "50")), 200)
        except (TypeError, ValueError):
            limit = 50
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                select(ExaminationModel)
                .where(
                    ExaminationModel.tenant_id == integration.tenant_id,
                    ExaminationModel.patient_id == patient_id,
                    ExaminationModel.deleted_at.is_(None),
                )
                # nullslast: offline-created exams may have no date yet — they
                # must not jump the newest-first queue (Postgres DESC defaults
                # to NULLS FIRST).
                .order_by(ExaminationModel.examination_date.desc().nullslast())
                .limit(limit)
            )
            items = [self._examination_summary(e) for e in res.scalars().all()]
        return self._read_envelope(items)

    @staticmethod
    def _examination_summary(e: Any) -> dict[str, Any]:
        """The list-projection item for `GET /examinations`: the thin
        shape plus the card fields the mobile app renders (category, lab,
        diagnoses, progress, per-section counts). The selectin relationships
        on the model are already eager-loaded, so this adds no queries."""
        return {
            "id": str(e.id),
            "examination_date": e.examination_date.isoformat() if e.examination_date else None,
            "notes": e.notes,
            "patient_notes": e.patient_notes,
            "extraction_status": e.extraction_status,
            "extraction_progress": e.extraction_progress,
            "diagnoses": e.diagnoses if isinstance(e.diagnoses, list) else [],
            "category": e.category,
            "lab_name": e.organization.name if e.organization else None,
            "observation_count": len(_active_rows(e.observations)),
            "medication_count": len(_active_rows(e.medications)),
            "document_count": len(_active_rows(e.documents)),
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "updated_at": e.updated_at.isoformat() if e.updated_at else None,
        }

    async def _read_examination_detail(
        self, integration: UserIntegration, exam_id: str, request: Any
    ) -> dict[str, Any]:
        from sqlalchemy.orm import selectinload

        from app.core.database import AsyncSessionLocal
        from app.models.clinical_event import EventExaminationLink
        from app.models.examination_model import ExaminationModel

        async with AsyncSessionLocal() as db:
            e = await self._bound_examination(
                db,
                integration,
                exam_id,
                options=(
                    # The event links are a plain backref (lazy "select") —
                    # eager-load them so the journeys section is reachable
                    # in the async context without a lazy-load blowup.
                    selectinload(ExaminationModel.event_links).selectinload(
                        EventExaminationLink.event
                    ),
                ),
            )
            return {
                **self._examination_summary(e),
                "impressions": e.impressions,
                "error_message": e.error_message,
                "external_id": e.external_id,
                "observations": [self._exam_observation(o) for o in _active_rows(e.observations)],
                "doctors": [self._doctor_to_dict(d) for d in (e.doctors or [])],
                "medications": [self._medication_to_dict(m) for m in _active_rows(e.medications)],
                "clinical_events": e._serialize_clinical_events(),
            }

    @staticmethod
    def _exam_observation(o: Any) -> dict[str, Any]:
        """Project one exam-linked FHIR observation for the detail payload:
        the value/unit/reference-range/interpretation block the mobile app
        renders in its lab-results section (keeps the wire lean — the full
        `to_dict()` carries education Markdown the app fetches from
        `GET /biomarkers` instead)."""
        d = o.to_dict()
        return {
            "id": d.get("id"),
            "effective_datetime": d.get("effective_datetime"),
            "code": d.get("code"),
            "raw_value": d.get("raw_value"),
            "normalized_value": d.get("normalized_value"),
            "normalized_unit": d.get("normalized_unit"),
            "value_string": d.get("value_string"),
            "reference_range": _flatten_reference_range(d.get("reference_range")),
            "interpretation": d.get("interpretation"),
            "relative_score": d.get("relative_score"),
            "biomarker_id": d.get("biomarker_id"),
            "biomarker_slug": d.get("biomarker_slug"),
            "biomarker_value_type": d.get("biomarker_value_type"),
            "biomarker_reference_range_min": d.get("biomarker_reference_range_min"),
            "biomarker_reference_range_max": d.get("biomarker_reference_range_max"),
            "document_id": d.get("document_id"),
        }

    async def _bound_examination(
        self,
        db,
        integration: UserIntegration,
        exam_id: str,
        *,
        options: tuple = (),
    ):
        """Load an examination scoped to the bound patient; raises ValueError if
        the id is malformed, belongs to a different patient, or is soft-deleted.
        The linchpin of patient isolation for the `/examinations/{id}/*` paths
        (plan §4). `options` adds eager loads (the journeys selectinload on the
        detail read) on top of the model's built-in selectin relationships."""
        from uuid import UUID

        from sqlalchemy import select

        from app.models.examination_model import ExaminationModel

        patient_id = self._bound_patient_id(integration)
        try:
            eid = UUID(exam_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid examination id: {exam_id}") from None
        res = await db.execute(
            select(ExaminationModel)
            .where(
                ExaminationModel.id == eid,
                ExaminationModel.tenant_id == integration.tenant_id,
                ExaminationModel.patient_id == patient_id,
                ExaminationModel.deleted_at.is_(None),
            )
            .options(*options)
        )
        e = res.scalars().one_or_none()
        if e is None:
            raise BridgeError(404, "not_found", "Examination not found for this patient.")
        return e

    async def _list_documents(
        self, integration: UserIntegration, exam_id: str, request: Any
    ) -> dict[str, Any]:
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.document_model import DocumentModel

        patient_id = self._bound_patient_id(integration)
        async with AsyncSessionLocal() as db:
            exam = await self._bound_examination(db, integration, exam_id)
            res = await db.execute(
                select(DocumentModel)
                .where(
                    DocumentModel.examination_id == exam.id,
                    DocumentModel.tenant_id == integration.tenant_id,
                    DocumentModel.patient_id == patient_id,
                    DocumentModel.deleted_at.is_(None),
                )
                .order_by(DocumentModel.created_at.desc())
            )
            items = [await self._document_summary(d) for d in res.scalars().all()]
        return self._read_envelope(items)

    async def _document_summary(self, d: Any) -> dict[str, Any]:
        """Build the metadata dict for a document, enriched with
        ``content_type`` (MIME-guessed from the filename), ``file_size``
        (the object's size, ``None`` if the object is missing), and
        ``examination_id``. Used by every document list/detail path so
        the wire shape is identical across ``GET /documents``,
        ``GET /documents/{id}``, and ``GET /examinations/{id}/documents``.
        """
        import mimetypes

        from app.storage.documents import DocumentStorage

        content_type, _ = mimetypes.guess_type(d.filename or "")
        content_type = content_type or "application/octet-stream"
        file_size = None
        storage = DocumentStorage()
        info = await storage.astat_key(storage.object_key(d))
        if info is not None:
            file_size = info.size
        else:
            fallback = storage.fallback_path(d)
            if fallback is not None and fallback.exists():
                try:
                    file_size = fallback.stat().st_size
                except OSError:
                    file_size = None
        return {
            "id": str(d.id),
            "filename": d.filename,
            "status": d.status,
            "progress": d.progress,
            "external_id": d.external_id,
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "content_type": content_type,
            "file_size": file_size,
            "examination_id": str(d.examination_id) if d.examination_id else None,
        }

    async def _bound_document(self, db: Any, integration: UserIntegration, doc_id: str):
        """Load a document scoped to the bound patient; raises ``ValueError``
        if the id is malformed or belongs to a different patient (or another
        tenant, or has been soft-deleted). The linchpin of patient isolation
        for the ``/documents/{id}/*`` paths — mirrors ``_bound_examination``.
        """
        from uuid import UUID

        from sqlalchemy import select

        from app.models.document_model import DocumentModel

        patient_id = self._bound_patient_id(integration)
        try:
            did = UUID(doc_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid document id: {doc_id}") from None
        res = await db.execute(
            select(DocumentModel).where(
                DocumentModel.id == did,
                DocumentModel.tenant_id == integration.tenant_id,
                DocumentModel.patient_id == patient_id,
                DocumentModel.deleted_at.is_(None),
            )
        )
        d = res.scalars().one_or_none()
        if d is None:
            raise BridgeError(404, "not_found", "Document not found for this patient.")
        return d

    async def _list_documents_all(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """Patient-wide document list. Optional ``?examination_id=`` filter
        narrows to one exam; ``?limit=`` caps the page (max 500, default 100).
        Newest first."""
        from uuid import UUID

        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.document_model import DocumentModel

        patient_id = self._bound_patient_id(integration)
        qp = request.query_params
        try:
            limit = min(int(qp.get("limit", "100")), 500)
        except (TypeError, ValueError):
            limit = 100
        stmt = select(DocumentModel).where(
            DocumentModel.tenant_id == integration.tenant_id,
            DocumentModel.patient_id == patient_id,
            DocumentModel.deleted_at.is_(None),
        )
        exam_filter = qp.get("examination_id")
        if exam_filter:
            try:
                stmt = stmt.where(DocumentModel.examination_id == UUID(exam_filter))
            except ValueError:
                raise BridgeError(
                    400, "validation", f"Invalid examination_id: {exam_filter}"
                ) from None
        stmt = stmt.order_by(DocumentModel.created_at.desc()).limit(limit)
        async with AsyncSessionLocal() as db:
            res = await db.execute(stmt)
            items = [await self._document_summary(d) for d in res.scalars().all()]
        return self._read_envelope(items)

    async def _read_document_detail(
        self, integration: UserIntegration, doc_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            d = await self._bound_document(db, integration, doc_id)
            return await self._document_summary(d)

    async def _read_document_text(
        self, integration: UserIntegration, doc_id: str, request: Any
    ) -> dict[str, Any]:
        """The OCR-extracted Markdown text of a document (mobile rich content).
        Returns ``{id, extracted_text, status, truncated}``; the text is capped
        at 512 KiB with ``truncated: true``. Scoped via ``_bound_document``."""
        from app.core.database import AsyncSessionLocal

        max_chars = 512 * 1024
        async with AsyncSessionLocal() as db:
            d = await self._bound_document(db, integration, doc_id)
            text = d.extracted_text or ""
            return {
                "id": str(d.id),
                "extracted_text": text[:max_chars],
                "status": d.status,
                "truncated": len(text) > max_chars,
            }

    async def _send_document_content(
        self, integration: UserIntegration, doc_id: str, request: Any
    ) -> Any:
        """Binary content of a document's stored file. Returns a
        ``fastapi.responses.Response`` with the bytes pre-loaded (rather than a
        streaming ``FileResponse``) so any caller — the platform proxy, direct
        tests, future non-ASGI contexts — can read ``response.body`` directly.
        The 25 MiB upload cap bounds the memory cost. The bridge's single HMAC
        credential authenticates the call; the patient filter on
        ``_bound_document`` enforces isolation."""
        import mimetypes
        from urllib.parse import quote

        from fastapi.responses import Response

        from app.core.database import AsyncSessionLocal
        from app.services.documents.document_service import sanitize_upload_filename
        from app.storage.documents import DocumentStorage
        from app.storage.object_storage import safe_download_filename

        async with AsyncSessionLocal() as db:
            d = await self._bound_document(db, integration, doc_id)
            filename = d.filename
            content_type, _ = mimetypes.guess_type(filename or "")
            storage = DocumentStorage()
            content = await storage.aread(d)
        if content is None:
            raise BridgeError(404, "not_found", "Document file not found.")
        safe_name = safe_download_filename(sanitize_upload_filename(filename, fallback="document"))
        disposition = (
            f"inline; filename=\"{safe_name}\"; filename*=UTF-8''{quote(safe_name, safe='')}"
        )
        return Response(
            content=content,
            media_type=content_type or "application/octet-stream",
            headers={"Content-Disposition": disposition},
        )

    async def _send_document_preview(
        self, integration: UserIntegration, doc_id: str, request: Any
    ) -> Any:
        """JPEG preview of a document (proxies the existing
        ``endpoints/documents.py`` conversion logic). For images, the stored
        bytes are returned with their guessed MIME. For PDF/DICOM,
        ``convert_to_images`` renders JPEG page renders; ``?page=N`` selects
        a page (default 0; clamped to ``[0, len(images))``).
        """
        import mimetypes

        from fastapi.responses import Response

        from app.core.database import AsyncSessionLocal
        from app.storage.documents import DocumentStorage

        async with AsyncSessionLocal() as db:
            d = await self._bound_document(db, integration, doc_id)
            filename = d.filename
            storage = DocumentStorage()
        try:
            page = int(request.query_params.get("page", "0"))
        except (TypeError, ValueError):
            page = 0

        # Images: serve as-is.
        if (filename or "").lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")):
            content_type, _ = mimetypes.guess_type(filename)
            data = await storage.aread(d)
            if data is None:
                raise BridgeError(404, "not_found", "Document file not found.")
            return Response(content=data, media_type=content_type or "image/jpeg")

        # PDF / DICOM: render to JPEG via the OCR conversion helper. The
        # source is materialized for the conversion only.
        from app.ai.processors.ocr.utils import convert_to_images

        try:
            async with storage.amaterialize(d) as file_path:
                images = await convert_to_images(file_path)
        except Exception:
            logger.exception("Bridge document preview conversion failed (doc_id=%s)", doc_id)
            raise ValueError("Failed to generate preview image.") from None
        if not images:
            raise ValueError("Failed to generate preview image.")
        if page < 0 or page >= len(images):
            page = 0
        return Response(
            content=images[page],
            media_type="image/jpeg",
            headers={
                "X-Total-Pages": str(len(images)),
                "X-Current-Page": str(page),
            },
        )

    # --- Phase 3: clinical-record read paths (patient-scoped) -------------

    async def _read_medications(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`GET /medications` — the bound patient's medication instances.
        Newest by ``start_date`` desc (NULLs last). The patient's full history
        including inactive meds; the client filters if it wants only active."""
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.fhir.medication import Medication

        patient_id = self._bound_patient_id(integration)
        try:
            limit = min(int(request.query_params.get("limit", "200")), 500)
        except (TypeError, ValueError):
            limit = 200
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                select(Medication)
                .where(
                    Medication.tenant_id == integration.tenant_id,
                    Medication.patient_id == patient_id,
                    Medication.deleted_at.is_(None),
                )
                .order_by(Medication.start_date.desc().nullslast())
                .limit(limit)
            )
            items = [
                {
                    "id": str(m.id),
                    "status": m.status.value if hasattr(m.status, "value") else m.status,
                    "intent": m.intent.value if hasattr(m.intent, "value") else m.intent,
                    "code": m.code,
                    "start_date": m.start_date.isoformat() if m.start_date else None,
                    "end_date": m.end_date.isoformat() if m.end_date else None,
                    "dosage": m.dosage,
                    "frequency": m.frequency,
                    "reason": m.reason,
                    "note": m.note,
                    "examination_id": str(m.examination_id) if m.examination_id else None,
                    "source_integration_id": str(m.source_integration_id)
                    if m.source_integration_id
                    else None,
                    "external_id": m.external_id,
                    "created_at": m.created_at.isoformat() if m.created_at else None,
                    "updated_at": m.updated_at.isoformat() if m.updated_at else None,
                }
                for m in res.scalars().all()
            ]
        return self._read_envelope(items)

    async def _read_doses(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """``GET /doses`` — the bound patient's reported dose actions.

        Optional ``?from=``/``?to=`` bound ``scheduled_at`` (ISO 8601, inclusive)
        and ``?limit=`` caps the page. Oldest scheduled first so the app's
        daily view and adherence math read one consistent order.
        """
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.dose_event_service import list_dose_events
        from app.services.integration.integration_actor import resolve_integration_actor

        def _parse(raw: str | None) -> datetime.datetime | None:
            if not raw:
                return None
            try:
                value = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except (TypeError, ValueError) as exc:
                raise BridgeError(400, "validation", "Invalid dose timestamp.") from exc
            return value if value.tzinfo is not None else value.replace(tzinfo=datetime.UTC)

        patient_id = self._bound_patient_id(integration)
        try:
            limit = max(1, min(int(request.query_params.get("limit", "500")), 1000))
        except (TypeError, ValueError):
            limit = 500
        start = _parse(request.query_params.get("from"))
        end = _parse(request.query_params.get("to"))
        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            rows = await list_dose_events(db, actor, patient_id, start=start, end=end, limit=limit)
        return self._read_envelope([row.to_dict() for row in rows])

    async def _read_allergies(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`GET /allergies` — the bound patient's allergy-intolerance instances.
        ``?active=true`` (the default) filters to active+verified; pass
        ``?active=false`` for the full history (including resolved)."""
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.fhir.allergy import AllergyIntolerance

        patient_id = self._bound_patient_id(integration)
        try:
            limit = min(int(request.query_params.get("limit", "200")), 500)
        except (TypeError, ValueError):
            limit = 200
        active_only = request.query_params.get("active", "true").lower() != "false"
        stmt = select(AllergyIntolerance).where(
            AllergyIntolerance.tenant_id == integration.tenant_id,
            AllergyIntolerance.patient_id == patient_id,
            AllergyIntolerance.deleted_at.is_(None),
        )
        if active_only:
            stmt = stmt.where(AllergyIntolerance.clinical_status == "ACTIVE")
        stmt = stmt.order_by(AllergyIntolerance.onset_date.desc().nullslast()).limit(limit)
        async with AsyncSessionLocal() as db:
            res = await db.execute(stmt)
            items = [
                {
                    "id": str(a.id),
                    "clinical_status": a.clinical_status.value
                    if hasattr(a.clinical_status, "value")
                    else a.clinical_status,
                    "verification_status": a.verification_status,
                    "category": a.category.value if hasattr(a.category, "value") else a.category,
                    "criticality": a.criticality.value
                    if hasattr(a.criticality, "value")
                    else a.criticality,
                    "code": a.code,
                    "onset_date": a.onset_date.isoformat() if a.onset_date else None,
                    "resolved_date": a.resolved_date.isoformat() if a.resolved_date else None,
                    "last_occurrence": a.last_occurrence.isoformat() if a.last_occurrence else None,
                    "note": a.note,
                    "reactions": a.reactions,
                    "source_integration_id": str(a.source_integration_id)
                    if a.source_integration_id
                    else None,
                    "external_id": a.external_id,
                    "created_at": a.created_at.isoformat() if a.created_at else None,
                    "updated_at": a.updated_at.isoformat() if a.updated_at else None,
                }
                for a in res.scalars().all()
            ]
        return self._read_envelope(items)

    async def _read_vaccines(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`GET /vaccines` — the bound patient's immunizations, newest first."""
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.fhir.vaccine import PatientImmunization

        patient_id = self._bound_patient_id(integration)
        try:
            limit = min(int(request.query_params.get("limit", "200")), 500)
        except (TypeError, ValueError):
            limit = 200
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                select(PatientImmunization)
                .where(
                    PatientImmunization.tenant_id == integration.tenant_id,
                    PatientImmunization.patient_id == patient_id,
                    PatientImmunization.deleted_at.is_(None),
                )
                .order_by(PatientImmunization.administered_at.desc().nullslast())
                .limit(limit)
            )
            items = [
                {
                    "id": str(v.id),
                    "status": v.status.value if hasattr(v.status, "value") else v.status,
                    "vaccine_code": v.vaccine_code,
                    "administered_at": v.administered_at.isoformat() if v.administered_at else None,
                    "dose_number": v.dose_number,
                    "lot_number": v.lot_number,
                    "manufacturer": v.manufacturer,
                    "location": v.location,
                    "note": v.note,
                    "examination_id": str(v.examination_id) if v.examination_id else None,
                    "source_integration_id": str(v.source_integration_id)
                    if v.source_integration_id
                    else None,
                    "external_id": v.external_id,
                    "created_at": v.created_at.isoformat() if v.created_at else None,
                    "updated_at": v.updated_at.isoformat() if v.updated_at else None,
                }
                for v in res.scalars().all()
            ]
        return self._read_envelope(items)

    async def _read_clinical_events(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """`GET /clinical-events` — flat list (no nested relations, fast).
        ``?status=active`` filters to currently-active events. Use
        `GET /clinical-events/{id}` for the full nested detail."""
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.clinical_event import ClinicalEvent

        patient_id = self._bound_patient_id(integration)
        try:
            limit = min(int(request.query_params.get("limit", "100")), 500)
        except (TypeError, ValueError):
            limit = 100
        status = request.query_params.get("status")
        stmt = select(ClinicalEvent).where(
            ClinicalEvent.tenant_id == integration.tenant_id,
            ClinicalEvent.patient_id == patient_id,
            ClinicalEvent.deleted_at.is_(None),
        )
        if status:
            stmt = stmt.where(ClinicalEvent.status == status)
        stmt = stmt.order_by(ClinicalEvent.onset_date.desc().nullslast()).limit(limit)
        async with AsyncSessionLocal() as db:
            res = await db.execute(stmt)
            items = [self._clinical_event_summary(e) for e in res.scalars().all()]
        return self._read_envelope(items)

    async def _read_clinical_event_detail(
        self, integration: UserIntegration, event_id: str, request: Any
    ) -> dict[str, Any]:
        """`GET /clinical-events/{id}` — full nested detail via the model's
        ``to_dict()`` (type_details, examinations, observations, anatomy_links).
        Patient-scoped via ``_bound_clinical_event``. Eager-loads the same
        relationship chain ``clinical_event_service._event_eager_loads`` loads
        so ``to_dict()`` doesn't hit lazy-load N+1s (which would fail under
        async — MissingGreenlet)."""
        from uuid import UUID

        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from app.core.database import AsyncSessionLocal
        from app.models.biomarker_model import BiomarkerDefinition
        from app.models.clinical_event import (
            ClinicalEvent,
            ClinicalEventType,
            EventExaminationLink,
            EventObservationLink,
        )
        from app.models.fhir.patient import Observation

        patient_id = self._bound_patient_id(integration)
        try:
            eid = UUID(event_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid clinical event id: {event_id}") from None
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                select(ClinicalEvent)
                .options(
                    selectinload(ClinicalEvent.type_entity).selectinload(
                        ClinicalEventType.category_concept
                    ),
                    selectinload(ClinicalEvent.examination_links).selectinload(
                        EventExaminationLink.examination
                    ),
                    selectinload(ClinicalEvent.observation_links)
                    .selectinload(EventObservationLink.observation)
                    .selectinload(Observation.biomarker)
                    .selectinload(BiomarkerDefinition.preferred_unit),
                    selectinload(ClinicalEvent.occurrence_links),
                    selectinload(ClinicalEvent.anatomy_links),
                )
                .where(
                    ClinicalEvent.id == eid,
                    ClinicalEvent.tenant_id == integration.tenant_id,
                    ClinicalEvent.patient_id == patient_id,
                    ClinicalEvent.deleted_at.is_(None),
                )
            )
            e = res.scalars().one_or_none()
            if e is None:
                raise BridgeError(404, "not_found", "Clinical event not found for this patient.")
            return e.to_dict()

    @staticmethod
    def _clinical_event_summary(e: Any) -> dict[str, Any]:
        """Flat list item for clinical events — no nested relations. The detail
        endpoint returns the full ``to_dict()``; this keeps the list fast (no
        N+1 over type/anatomy/observations)."""
        status = e.status.value if hasattr(e.status, "value") else e.status
        coding_system = (
            e.coding_system.value if hasattr(e.coding_system, "value") else e.coding_system
        )
        type_entity = getattr(e, "type_entity", None)
        return {
            "id": str(e.id),
            "patient_id": str(e.patient_id) if e.patient_id else None,
            "tenant_id": str(e.tenant_id) if e.tenant_id else None,
            "type_id": str(e.type_id) if e.type_id else None,
            "type_name": getattr(type_entity, "name", None),
            "type_slug": getattr(type_entity, "slug", None),
            "type_icon": getattr(type_entity, "icon", None),
            "type_color": getattr(type_entity, "color", None),
            "status": status,
            "title": e.title,
            "description": e.description,
            "onset_date": e.onset_date.isoformat() if e.onset_date else None,
            "resolved_date": e.resolved_date.isoformat() if e.resolved_date else None,
            "coding_system": coding_system,
            "code": e.code,
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "updated_at": e.updated_at.isoformat() if e.updated_at else None,
        }

    async def _bound_clinical_event(self, db: Any, integration: UserIntegration, event_id: str):
        """Load a clinical event scoped to the bound patient (mirrors
        ``_bound_examination`` / ``_bound_document``)."""
        from uuid import UUID

        from sqlalchemy import select

        from app.models.clinical_event import ClinicalEvent

        patient_id = self._bound_patient_id(integration)
        try:
            eid = UUID(event_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid clinical event id: {event_id}") from None
        res = await db.execute(
            select(ClinicalEvent).where(
                ClinicalEvent.id == eid,
                ClinicalEvent.tenant_id == integration.tenant_id,
                ClinicalEvent.patient_id == patient_id,
                ClinicalEvent.deleted_at.is_(None),
            )
        )
        e = res.scalars().one_or_none()
        if e is None:
            raise BridgeError(404, "not_found", "Clinical event not found for this patient.")
        return e

    async def _read_doctors(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`GET /doctors` — tenant-wide doctor address book (the bound patient's
        owner's tenant). Doctors aren't patient-scoped (they're shared within a
        tenant); the bridge returns what the owner's role permits. Specialty
        concept is selectin-loaded on the model."""
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.doctor_model import DoctorModel

        try:
            limit = min(int(request.query_params.get("limit", "200")), 500)
        except (TypeError, ValueError):
            limit = 200
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                select(DoctorModel)
                .where(DoctorModel.tenant_id == integration.tenant_id)
                .order_by(DoctorModel.name.asc())
                .limit(limit)
            )
            items = [
                {
                    "id": str(d.id),
                    "name": d.name,
                    "specialty_concept_id": str(d.specialty_concept_id)
                    if d.specialty_concept_id
                    else None,
                    "specialty": d.specialty,
                    "license_number": d.license_number,
                    "email": d.email,
                    "phone": d.phone,
                    "telecom": d.telecom,
                    "address": d.address,
                    "office_number": d.office_number,
                    "office_details": d.office_details,
                }
                for d in res.scalars().all()
            ]
        return self._read_envelope(items)

    # --- Phase 4: mutations + extraction status --------------------------

    # --- Phase 5: unified /changes delta + mutations --------------------

    # ------------------------------------------------------------------
    # AI assistant bridging (R7 Phase 1 — non-streaming). The actor is the
    # integration's owner (resolve_integration_actor); every path pins the
    # patient context to the bound patient so the chat can never leak
    # another patient's data through the integration identity.
    # ------------------------------------------------------------------

    async def _ai_actor_and_patient(self, db, integration: UserIntegration) -> tuple[Any, str]:
        """Resolve the AI actor and enforce ``ai:use`` on it.

        The bridge proxy authenticates by HMAC signature and never runs the
        route gate, so an integration principal without ``ai:use`` could
        otherwise reach the chat/assistant paths (and their model budget).
        The check lives here because every chat-family handler resolves the
        actor through this one helper.
        """
        from app.core.authz.permissions import Permission
        from app.services.auth.access import require_principal_permission
        from app.services.integration.integration_actor import resolve_integration_actor

        actor = await resolve_integration_actor(db, integration)
        require_principal_permission(actor, Permission.AI_USE)
        return actor, str(self._bound_patient_id(integration))

    async def _ai_owned_session(
        self,
        db,
        integration: UserIntegration,
        session_id: str,
        actor: Any = None,
        patient_id: str | None = None,
    ):
        """Load a chat session owned by the integration's user AND bound to
        the integration's patient (ValueError otherwise — the same isolation
        envelope as every other bridge path). Callers that already resolved
        the actor (the chat turn paths) pass ``actor``/``patient_id`` to
        skip the redundant ``resolve_integration_actor`` round-trip."""
        from uuid import UUID as _UUID

        from app.services.chat.chat_session_service import ChatSessionService

        try:
            sid = _UUID(session_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid session id: {session_id}") from None
        if actor is None or patient_id is None:
            actor, patient_id = await self._ai_actor_and_patient(db, integration)
        svc = ChatSessionService(db)
        session = await svc.get_owned_session(sid, actor.user_id, integration.tenant_id)
        if session is None or str(session.patient_id) != patient_id:
            raise BridgeError(404, "not_found", "Chat session not found for this patient.")
        return svc, actor, session

    @staticmethod
    async def _chat_turn_payload(request: Any) -> tuple[str, str | None]:
        """Validate the shared ``/ai/chat`` body: a non-blank ``message`` of
        at most 8000 chars plus an optional ``session_id``. Returns
        ``(message, session_id-or-None)``; guard violations raise
        ``BridgeError`` (400 ``validation``)."""
        payload = await request.json()
        message = (payload.get("message") or "").strip()
        if not message:
            raise BridgeError(400, "validation", "message is required")
        if len(message) > 8000:
            raise BridgeError(400, "validation", "message is too long (8000 char cap)")
        session_id = payload.get("session_id")
        return message, str(session_id) if session_id else None

    async def _ai_list_sessions(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        from uuid import UUID

        from app.core.database import AsyncSessionLocal
        from app.services.chat.chat_session_service import ChatSessionService

        async with AsyncSessionLocal() as db:
            actor, patient_id = await self._ai_actor_and_patient(db, integration)
            svc = ChatSessionService(db)
            sessions = await svc.list_sessions(
                actor.user_id, integration.tenant_id, patient_id=UUID(patient_id)
            )
            return {
                "data": [
                    {
                        "id": str(s.id),
                        "title": s.title,
                        "patient_id": str(s.patient_id) if s.patient_id else None,
                        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                    }
                    for s in sessions
                ]
            }

    async def _ai_session_messages(
        self, integration: UserIntegration, session_id: str, request: Any
    ) -> dict[str, Any]:
        """`GET /ai/sessions/{id}/messages?limit=` — the session's messages,
        newest first. ``limit`` defaults to 200 and is capped at 500 (this
        endpoint plus the stream's `session` frame cover history sync;
        unbounded reads are retired)."""
        from uuid import UUID

        from app.core.database import AsyncSessionLocal

        try:
            limit = max(1, min(int(request.query_params.get("limit", "200")), 500))
        except (TypeError, ValueError):
            limit = 200
        async with AsyncSessionLocal() as db:
            svc, actor, _session = await self._ai_owned_session(db, integration, session_id)
            messages = await svc.get_session_messages(
                UUID(session_id),
                actor.user_id,
                integration.tenant_id,
                limit=limit,
                newest_first=True,
            )
            return {"data": [self._ai_message_dict(m) for m in messages]}

    @staticmethod
    def _ai_message_dict(m: Any) -> dict[str, Any]:
        return {
            "id": str(m.id),
            "role": m.role,
            "content": m.content,
            "tasks": m.tasks or [],
            "citations": m.citations or [],
            "created_at": m.created_at.isoformat() if m.created_at else None,
        }

    async def _ai_chat(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`POST /ai/chat` — one non-streaming chat turn (task_type=chat).
        Body: `{message, session_id?}`. The patient context is pinned to the
        bound patient server-side; a client-supplied session_id must already
        belong to it. The response also carries the turn's persisted
        assistant row (`message_id` + its `tasks`/`citations`) so HITL cards
        render without a messages refetch — the engine saves that row before
        `assist` returns. The max-iterations path (success False, no
        assistant row) answers `message_id: null` with empty arrays."""
        from uuid import UUID

        from app.ai.assistance.service import AIAssistanceService
        from app.core.database import AsyncSessionLocal
        from app.services.chat.chat_session_service import ChatSessionService

        message, session_id = await self._chat_turn_payload(request)

        context: dict[str, Any] = {}
        async with AsyncSessionLocal() as db:
            actor, patient_id = await self._ai_actor_and_patient(db, integration)
            if session_id:
                await self._ai_owned_session(
                    db, integration, session_id, actor=actor, patient_id=patient_id
                )
                context["session_id"] = session_id
            context["patient_id"] = patient_id

            service = AIAssistanceService(db)
            result = await service.assist(
                task_type="chat",
                user_input=message,
                context=context,
                tenant_id=integration.tenant_id,
                user_id=actor.user_id,
                stream=False,
            )

            message_id: str | None = None
            tasks: list[Any] = []
            citations: list[Any] = []
            result_session_id = result.get("session_id")
            if result_session_id:
                svc = ChatSessionService(db)
                messages = await svc.get_session_messages(
                    UUID(str(result_session_id)),
                    actor.user_id,
                    integration.tenant_id,
                )
                last_assistant = next(
                    (m for m in reversed(messages) if m.role == "assistant"), None
                )
                if last_assistant is not None:
                    message_id = str(last_assistant.id)
                    tasks = last_assistant.tasks or []
                    citations = last_assistant.citations or []
            await db.commit()
        return {
            "message": result.get("message"),
            "session_id": (str(result["session_id"]) if result.get("session_id") else None),
            "success": bool(result.get("success", True)),
            "message_id": message_id,
            "tasks": tasks,
            "citations": citations,
        }

    async def _ai_chat_stream(self, integration: UserIntegration, request: Any):
        """`POST /ai/chat/stream` — the SSE twin of the PWA `/stream` chat:
        family vocabulary frames (`session`/`delta`/`task`/`citation`/
        `interrupt` + flow lifecycle), one streaming turn per session (the
        shared single-flight lock), error frames identical to the web client.

        The stream skeleton (the DB-session lifetime, the turn lock, the
        error-frame mapping) lives in ``_sse_turn_stream``; this handler
        owns the chat payload validation and the service call shape.
        """
        from app.ai.assistance.service import AIAssistanceService

        message, session_id = await self._chat_turn_payload(request)

        context: dict[str, Any] = {}

        async def prepare(db):
            actor, patient_id = await self._ai_actor_and_patient(db, integration)
            if session_id:
                await self._ai_owned_session(
                    db, integration, session_id, actor=actor, patient_id=patient_id
                )
                context["session_id"] = session_id
            context["patient_id"] = patient_id
            service = AIAssistanceService(db)

            async def frames():
                return await service.assist(
                    task_type="chat",
                    user_input=message,
                    context=context,
                    tenant_id=integration.tenant_id,
                    user_id=actor.user_id,
                    stream=True,
                )

            return (UUID(context["session_id"]) if session_id else None), frames

        return await self._sse_turn_stream(integration, prepare)

    async def _sse_turn_stream(self, integration: UserIntegration, prepare):
        """Shared SSE-turn skeleton for the bridge's streaming AI paths.

        ``prepare(db)`` runs against the helper's own ``AsyncSessionLocal``
        (ownership/patient isolation first) and returns
        ``(lock_session_id, frames_factory)``; an exception from it
        propagates before any stream starts (``BridgeError`` → its typed
        HTTP status through the proxy, bare ``ValueError`` → 400). The
        session's turn lock is acquired whenever ``lock_session_id`` is
        known — always for resume, for chat-stream when the client pinned a
        session — and a conflict is mapped to ``BridgeError`` 409
        ``turn_conflict`` (the PWA endpoint's own mapping is unchanged).
        ``frames_factory()`` is awaited INSIDE the event generator, so the
        service call only starts when iteration does, and must return the
        async iterator to stream: ``AIAssistanceService.assist`` is awaited
        before iterating, while ``resume_after_hitl`` is an async GENERATOR
        function — calling it already returns the iterator and awaiting it
        would raise.

        The generator maps ``ValueError`` to the terminal guard
        ``flow_failed`` frame, any other exception to a logged generic
        frame, and its ``finally`` releases the lock (owner token) and
        closes the DB session — one session for the whole stream. Frames
        flow through :func:`sse_keep_alive` (a ``: keep-alive`` comment
        every :data:`SSE_HEARTBEAT_SECONDS` of idleness) and the response
        carries the shared SSE headers and the ``text/event-stream`` media
        type (exempt from gzip middleware); the integration proxy passes
        the ``StreamingResponse`` through untouched.
        """
        from fastapi.responses import StreamingResponse

        from app.ai.assistance.turns import (
            SSE_RESPONSE_HEADERS,
            TurnConflictError,
            acquire_turn,
            release_turn,
            sse_keep_alive,
            stream_error_frame,
        )
        from app.core.database import AsyncSessionLocal

        db = AsyncSessionLocal()
        try:
            lock_session_id, frames = await prepare(db)
        except Exception:
            await db.close()
            raise

        lock_token = None
        if lock_session_id is not None:
            try:
                lock_token = await acquire_turn(lock_session_id)
            except TurnConflictError as e:
                await db.close()
                raise BridgeError(409, "turn_conflict", str(e)) from e

        async def event_generator():
            try:
                async for frame in sse_keep_alive(await frames()):
                    yield frame
            except ValueError as e:
                # Intentional guard violation — localized, user-facing.
                yield stream_error_frame(e)
            except Exception as e:
                logger.exception("Bridge chat stream failed for integration %s", integration.id)
                yield stream_error_frame(e)
            finally:
                if lock_session_id is not None:
                    await release_turn(lock_session_id, lock_token)
                await db.close()

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers=SSE_RESPONSE_HEADERS,
        )

    async def _ai_resume_stream(self, integration: UserIntegration, session_id: str, request: Any):
        """`POST /ai/sessions/{id}/resume` — the SSE twin of the PWA HITL
        resume: after the client resolves task cards (REST commit first,
        then `.../tasks/{proposal_id}/resolve`), stream the agent's
        continuation turn. Body `{message_id?}` mirrors the PWA
        `HitlResumeRequest` (selectors only — outcomes are read from the
        server-side proposal rows, never trusted from the body). Isolation
        via `_ai_owned_session` first, then the session's turn lock is
        ALWAYS taken (the session id is known); a concurrent turn on the
        session is rejected with `BridgeError` 409 `turn_conflict` before
        the stream starts.
        Guard violations inside the stream arrive as terminal
        `flow_failed` frames with `code:"guard"`."""
        from app.ai.assistance.service import AIAssistanceService

        payload = await request.json()
        message_id = None
        if payload.get("message_id") is not None:
            try:
                message_id = UUID(str(payload["message_id"]))
            except ValueError:
                raise BridgeError(
                    400, "validation", f"Invalid message_id: {payload['message_id']}"
                ) from None

        async def prepare(db):
            _svc, actor, _session = await self._ai_owned_session(db, integration, session_id)
            service = AIAssistanceService(db)

            async def frames():
                return service.resume_after_hitl(
                    session_id=UUID(session_id),
                    tenant_id=integration.tenant_id,
                    user_id=actor.user_id,
                    message_id=message_id,
                )

            return UUID(session_id), frames

        return await self._sse_turn_stream(integration, prepare)

    async def _ai_rename_session(
        self, integration: UserIntegration, session_id: str, request: Any
    ) -> dict[str, Any]:
        """`PATCH /ai/sessions/{id}` — rename a chat session. Body `{title}`
        (non-blank, ≤200 chars — mirrors the PWA `ChatSessionTitleUpdate`
        contract). Returns `{id, title, updated_at}`."""
        from uuid import UUID

        from app.core.database import AsyncSessionLocal

        payload = await request.json()
        title = (payload.get("title") or "").strip()
        if not title:
            raise BridgeError(400, "validation", "title is required")
        if len(title) > 200:
            raise BridgeError(400, "validation", "title is too long (200 char cap)")
        async with AsyncSessionLocal() as db:
            svc, actor, _session = await self._ai_owned_session(db, integration, session_id)
            session = await svc.rename_session(
                UUID(session_id), actor.user_id, integration.tenant_id, title
            )
        return {
            "id": str(session.id),
            "title": session.title,
            "updated_at": session.updated_at.isoformat() if session.updated_at else None,
        }

    async def _ai_delete_session(
        self, integration: UserIntegration, session_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            svc, actor, _session = await self._ai_owned_session(db, integration, session_id)
            await svc.delete_session(UUID(session_id), actor.user_id)
        return {"success": True}

    async def _ai_resolve_task(
        self,
        integration: UserIntegration,
        session_id: str,
        proposal_id: str,
        request: Any,
    ) -> dict[str, Any]:
        """`POST /ai/sessions/{id}/tasks/{proposal_id}/resolve` — record the
        human resolution of a HITL card (mirrors the PWA endpoint's contract:
        the client commits any write via REST FIRST; this only records the
        outcome + leaves the agent-awareness note). Body:
        `{status: "confirmed"|"dismissed", result?, error?}`."""
        from app.core.database import AsyncSessionLocal
        from app.services.proposals.hitl_resolver import HitlResolutionConflict, resolve_chat_task

        payload = await request.json()
        status = (payload.get("status") or "").lower()
        if status not in ("confirmed", "dismissed"):
            raise BridgeError(400, "validation", "status must be 'confirmed' or 'dismissed'")
        async with AsyncSessionLocal() as db:
            svc, actor, _session = await self._ai_owned_session(db, integration, session_id)

            # BRG-012: a bridge secret must not self-approve a write. The
            # resolution itself records an outcome (the client committed any
            # write through REST first), but only read-only cards (`ask_user`,
            # resolver `record_only`) may be resolved over the machine
            # credential; every write-kind card must be resolved in the app.
            # The guard denies by default: a malformed id, a proposal that is
            # not visible to this session/tenant/user, and a row with an
            # unknown resolver are all refusals, never a fall-through.
            from app.services.proposals import proposal_service

            try:
                proposal_uuid = UUID(str(proposal_id))
            except (TypeError, ValueError) as exc:
                raise BridgeError(
                    400,
                    "validation",
                    "proposal_id must be a UUID",
                ) from exc
            row, _message = await proposal_service.get_chat_proposal(
                db,
                proposal_id=proposal_uuid,
                session_id=UUID(session_id),
                tenant_id=integration.tenant_id,
                user_id=actor.user_id,
            )
            if row is None:
                raise BridgeError(
                    404,
                    "not_found",
                    "Task proposal not found for this session.",
                )
            resolver = row.kind.resolver if row.kind is not None else None
            if resolver not in HITL_BRIDGE_READ_ONLY_PROPOSAL_RESOLVERS:
                raise BridgeError(
                    403,
                    "hitl_write_forbidden",
                    "Write proposals must be resolved in the app; the bridge "
                    "credential may only answer read-only cards.",
                )

            try:
                task = await resolve_chat_task(
                    svc,
                    session_id=UUID(session_id),
                    proposal_id=proposal_id,
                    status=status,
                    final_payload=payload.get("final_payload"),
                    result=payload.get("result"),
                    error=payload.get("error"),
                    user_id=actor.user_id,
                    tenant_id=integration.tenant_id,
                )
            except HitlResolutionConflict as e:
                raise BridgeError(409, "hitl_conflict", str(e)) from e
            await db.commit()
        return {"success": True, "task": task}

    async def _ai_transcribe(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`POST /ai/transcribe` — speech-to-text for mobile voice input
        (the PWA ``/ai-assistance/transcribe`` contract over the bridge
        identity; STT is a gateway task per ADR-0018 — the same service
        layer, no provider SDK imports outside ``app/ai/``).

        Body: ``{data: base64, mime?}`` (the documents base64 pattern). A
        full mime with parameters (``audio/webm;codecs=opus``) is
        normalized to the bare subtype before the shared
        ``ALLOWED_AUDIO_MIME`` allowlist check; an absent mime is allowed
        (``audio/webm`` assumed), mirroring the PWA. Size is capped at
        ``settings.AI_STT_MAX_AUDIO_BYTES``; guard violations are typed
        400 ``validation``. Owner-scoped (``resolve_integration_actor`` —
        no patient pinning): transcription never reads or writes patient
        data.

        The audio is **ephemeral**: decoded in memory, streamed to the
        tenant's STT target, and discarded — no DB rows, no files, no
        object storage; the gateway's rate budget + audit trail are the
        only ledger. The transcribed text runs through
        ``check_user_input_safety`` (non-blocking audit correlation,
        context ``bridge_transcription``) exactly like the PWA, and the
        reply is ``{text, success}`` (``success`` false when the provider
        transcribed nothing). An upstream STT failure answers 502
        ``stt_failed``.
        """
        import base64
        import binascii

        from app.ai.assistance.service import AIAssistanceService
        from app.ai.assistance.stt import ALLOWED_AUDIO_MIME, TranscriptionError, transcribe_audio
        from app.core.config import settings
        from app.core.database import AsyncSessionLocal
        from app.services.integration.integration_actor import resolve_integration_actor
        from app.utils.prompt_guard import check_user_input_safety

        payload = await request.json()
        data_b64 = payload.get("data")
        if data_b64 is None or not isinstance(data_b64, str):
            raise BridgeError(400, "validation", "Missing base64 'data' field.") from None
        try:
            audio = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, TypeError, ValueError):
            raise BridgeError(400, "validation", "Invalid base64 'data'.") from None
        if not audio:
            raise BridgeError(400, "validation", "Empty audio recording.") from None

        raw_mime = str(payload.get("mime") or "").split(";")[0].strip().lower()
        if raw_mime and raw_mime not in ALLOWED_AUDIO_MIME:
            raise BridgeError(
                400,
                "validation",
                "Unsupported audio format. Use WebM/Opus, OGG, MP4, or WAV.",
            )

        max_bytes = settings.AI_STT_MAX_AUDIO_BYTES
        if len(audio) > max_bytes:
            limit_mb = max_bytes / (1024 * 1024)
            raise BridgeError(
                400,
                "validation",
                f"Audio exceeds the {limit_mb:.0f} MiB limit.",
            )

        mime_for_provider = raw_mime or "audio/webm"

        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            from app.core.authz.permissions import Permission
            from app.services.auth.access import require_principal_permission

            require_principal_permission(actor, Permission.AI_USE)
            service = AIAssistanceService(db)
            try:
                target = await service.ai_provider_service.get_stt_target(
                    tenant_id=actor.tenant_id, user_id=actor.user_id
                )
            except TranscriptionError as e:
                logger.warning("STT target resolution failed: %s", e)
                raise BridgeError(
                    400,
                    "validation",
                    "Speech-to-text is not configured for this account.",
                ) from e

        try:
            text = await transcribe_audio(
                audio,
                filename="recording.webm",
                mime_type=mime_for_provider,
                target=target,
            )
        except TranscriptionError as e:
            # 502 class (audit 2026-10-18 F22): a stable client message, not
            # the upstream/provider exception text.
            logger.warning("STT upstream failed: %s", e)
            raise BridgeError(
                502,
                "stt_failed",
                "Speech-to-text failed upstream. Try again later.",
            ) from e

        if text:
            check_user_input_safety(text, context="bridge_transcription")
        return {"text": text, "success": bool(text)}

    async def _changes_since(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`GET /changes?since=<cursor>&types=<csv>&limit=` — unified delta for
        two-way incremental sync. One round-trip replaces N per-type reads;
        powers the app's pull-to-refresh + the 15-min wake-up poll.

        Each requested type is queried by ``(updated_at, id) > since`` AND the
        bound patient + tenant + ``deleted_at IS NULL``. BRG-002: when a type
        hits ``limit`` the read fetches one extra row, returns ``truncated``
        for that type and holds the cursor at the last delivered row (a
        ``"<updated_at>|<id>"`` keyset token) instead of advancing past rows it
        did not return. The client echoes the cursor as the next ``since``; a
        plain ISO ``since`` is still accepted. No row is ever skipped (at the
        cost of re-delivering a boundary row when several types truncate at
        once).

        **Limitation:** soft-deletes (medications/allergies/etc.) and hard-
        deletes (examinations/documents) are NOT represented — the client must
        periodically do a full re-sync to discover deletions.

        Types (CSV): ``medications``, ``allergies``, ``vaccines``,
        ``clinical_events``, ``documents``, ``examinations``. Default: all six.
        """
        from sqlalchemy import and_, or_, select

        from app.core.database import AsyncSessionLocal
        from app.models.clinical_event import ClinicalEvent
        from app.models.document_model import DocumentModel
        from app.models.examination_model import ExaminationModel
        from app.models.fhir.allergy import AllergyIntolerance
        from app.models.fhir.medication import Medication
        from app.models.fhir.vaccine import PatientImmunization

        patient_id = self._bound_patient_id(integration)
        qp = request.query_params

        # Parse `since`: either a plain ISO timestamp (backward compatible) or
        # the compound "<updated_at>|<id>" cursor returned by a truncated read.
        since_str = qp.get("since")
        since_id: UUID | None = None
        if since_str:
            token = str(since_str).strip()
            iso_part = token
            if "|" in token:
                iso_part, _, id_part = token.partition("|")
                try:
                    since_id = UUID(id_part)
                except ValueError:
                    raise BridgeError(
                        400, "validation", f"Invalid 'since' cursor: {since_str}"
                    ) from None
            try:
                since = datetime.datetime.fromisoformat(iso_part.replace("Z", "+00:00"))
                if since.tzinfo is None:
                    since = since.replace(tzinfo=datetime.UTC)
            except ValueError:
                raise BridgeError(
                    400, "validation", f"Invalid 'since' ISO 8601: {since_str}"
                ) from None
        else:
            since = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=7)

        try:
            limit = min(int(qp.get("limit", "500")), 2000)
        except (TypeError, ValueError):
            limit = 500
        limit = max(limit, 1)

        types_param = qp.get("types", "")
        requested = (
            {t.strip() for t in types_param.split(",") if t.strip()} if types_param else None
        )
        ALL_TYPES = (
            "medications",
            "allergies",
            "vaccines",
            "clinical_events",
            "documents",
            "examinations",
        )
        to_query = requested if requested else set(ALL_TYPES)
        unknown = to_query - set(ALL_TYPES)
        if unknown:
            raise BridgeError(
                400,
                "validation",
                f"Unknown /changes types: {sorted(unknown)}. Valid: {list(ALL_TYPES)}",
            )

        def after_keyset(model: Any) -> Any:
            if since_id is None:
                return model.updated_at > since
            return or_(
                model.updated_at > since,
                and_(model.updated_at == since, model.id > since_id),
            )

        # type-key → (model, serializer). Serialized shapes are unchanged.
        sources = {
            "medications": (
                Medication,
                lambda m: {
                    "id": str(m.id),
                    "updated_at": m.updated_at.isoformat() if m.updated_at else None,
                    "status": m.status.value if hasattr(m.status, "value") else m.status,
                    "code_text": (m.code or {}).get("text") if isinstance(m.code, dict) else None,
                    "start_date": m.start_date.isoformat() if m.start_date else None,
                },
            ),
            "allergies": (
                AllergyIntolerance,
                lambda a: {
                    "id": str(a.id),
                    "updated_at": a.updated_at.isoformat() if a.updated_at else None,
                    "clinical_status": a.clinical_status.value
                    if hasattr(a.clinical_status, "value")
                    else a.clinical_status,
                    "code_text": (a.code or {}).get("text") if isinstance(a.code, dict) else None,
                },
            ),
            "vaccines": (
                PatientImmunization,
                lambda v: {
                    "id": str(v.id),
                    "updated_at": v.updated_at.isoformat() if v.updated_at else None,
                    "status": v.status.value if hasattr(v.status, "value") else v.status,
                    "administered_at": v.administered_at.isoformat() if v.administered_at else None,
                },
            ),
            "clinical_events": (
                ClinicalEvent,
                lambda e: {
                    "id": str(e.id),
                    "updated_at": e.updated_at.isoformat() if e.updated_at else None,
                    "status": e.status.value if hasattr(e.status, "value") else e.status,
                    "title": e.title,
                    "onset_date": e.onset_date.isoformat() if e.onset_date else None,
                },
            ),
            "documents": (
                DocumentModel,
                lambda d: {
                    "id": str(d.id),
                    "updated_at": d.updated_at.isoformat() if d.updated_at else None,
                    "filename": d.filename,
                    "status": d.status,
                    "examination_id": str(d.examination_id) if d.examination_id else None,
                },
            ),
            "examinations": (
                ExaminationModel,
                lambda e: {
                    "id": str(e.id),
                    "updated_at": e.updated_at.isoformat() if e.updated_at else None,
                    "examination_date": e.examination_date.isoformat()
                    if e.examination_date
                    else None,
                    "extraction_status": e.extraction_status,
                },
            ),
        }

        data: dict[str, list[dict[str, Any]]] = {}
        truncated: dict[str, bool] = dict.fromkeys(to_query, False)
        delivered_max: tuple[datetime.datetime, UUID] | None = None
        truncated_bound: tuple[datetime.datetime, UUID] | None = None

        async with AsyncSessionLocal() as db:
            for key in ALL_TYPES:
                if key not in to_query:
                    continue
                model, serialize = sources[key]
                res = await db.execute(
                    select(model)
                    .where(
                        model.tenant_id == integration.tenant_id,
                        model.patient_id == patient_id,
                        after_keyset(model),
                        model.deleted_at.is_(None),
                    )
                    .order_by(model.updated_at.asc(), model.id.asc())
                    .limit(limit + 1)
                )
                rows = res.scalars().all()
                if len(rows) > limit:
                    truncated[key] = True
                    rows = rows[:limit]
                if not rows:
                    continue
                data[key] = [serialize(r) for r in rows]
                last = (rows[-1].updated_at, rows[-1].id)
                delivered_max = last if delivered_max is None else max(delivered_max, last)
                if truncated[key]:
                    truncated_bound = (
                        last if truncated_bound is None else min(truncated_bound, last)
                    )

        # Hold the cursor at the earliest undelivered boundary so no row is
        # skipped; only advance to the batch max when nothing was truncated.
        if truncated_bound is not None:
            cursor = f"{truncated_bound[0].isoformat()}|{truncated_bound[1]}"
        elif delivered_max is not None:
            cursor = delivered_max[0].isoformat()
        else:
            cursor = None
        return {
            "data": data,
            "cursor": cursor,
            "cached_at": datetime.datetime.now(datetime.UTC).isoformat(),
            "since": str(since_str) if since_str else since.isoformat(),
            "truncated": truncated,
        }

    async def _delete_examination(
        self, integration: UserIntegration, exam_id: str, request: Any
    ) -> dict[str, Any]:
        """`DELETE /examinations/{id}` — hard delete (matches the PWA endpoint).
        Removes all linked documents (file unlink + row delete), defensively
        bulk-deletes orphan observations + medications, then deletes the exam
        row. Patient-scoped via `_bound_examination`. Celery cumulative
        extraction is **not** re-triggered (the exam is going away)."""
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.examination_service import delete_examination
        from app.services.integration.integration_actor import resolve_integration_actor

        async with AsyncSessionLocal() as db:
            exam = await self._bound_examination(db, integration, exam_id)
            actor = await resolve_integration_actor(db, integration)
            # The canonical seam owns document/file + FHIR cleanup and the
            # scoped-credential guard, so the bridge cannot delete through a
            # read-only principal.
            await delete_examination(db, exam, actor)
        return {
            "id": exam_id,
            "deleted": True,
            "message": "Examination and all related clinical data and documents deleted.",
        }

    async def _delete_document(
        self, integration: UserIntegration, doc_id: str, request: Any
    ) -> dict[str, Any]:
        """`DELETE /documents/{id}` — hard delete (file unlink + row delete +
        raw-SQL observation cleanup). Patient-scoped via `_bound_document` so a
        cross-patient attempt fails *before* any side effects."""
        from app.core.database import AsyncSessionLocal
        from app.services.documents.document_service import delete_document
        from app.services.integration.integration_actor import resolve_integration_actor

        async with AsyncSessionLocal() as db:
            d = await self._bound_document(db, integration, doc_id)
            actor = await resolve_integration_actor(db, integration)
            # delete_document commits internally; the bound-document check
            # above already established patient scope, and the actor guard
            # refuses a read-only principal.
            await delete_document(str(d.id), db, actor, trigger_cumulative=True)
        return {"id": doc_id, "deleted": True, "message": "Document deleted."}

    async def _trigger_document_extraction(
        self, integration: UserIntegration, doc_id: str, request: Any
    ) -> dict[str, Any]:
        """`POST /documents/{id}/extract` — dispatch the OCR/NLP pipeline.
        Patient-scoped via `_bound_document`. Returns the bridge-equivalent of
        the PWA endpoint shape (``{job_id, message}``). The OCR task runs
        asynchronously; poll ``GET /documents/{id}/extract/status``."""
        from app.core.database import AsyncSessionLocal
        from app.services.documents.document_service import trigger_extraction

        async with AsyncSessionLocal() as db:
            d = await self._bound_document(db, integration, doc_id)
            job_id = await trigger_extraction(str(d.id), db)
        return {"job_id": job_id, "message": "Extraction started."}

    async def _document_extraction_status(
        self, integration: UserIntegration, doc_id: str, request: Any
    ) -> dict[str, Any]:
        """`GET /documents/{id}/extract/status` — the live OCR row state."""
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            d = await self._bound_document(db, integration, doc_id)
            return {
                "id": str(d.id),
                "status": d.status,
                "progress": d.progress,
                "error_message": d.error_message,
            }

    async def _examination_extraction_status(
        self, integration: UserIntegration, exam_id: str, request: Any
    ) -> dict[str, Any]:
        """`GET /examinations/{id}/status` — the exam-level extraction state
        plus the per-document status array (mirrors the PWA endpoint)."""
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.document_model import DocumentModel

        async with AsyncSessionLocal() as db:
            e = await self._bound_examination(db, integration, exam_id)
            res = await db.execute(
                select(DocumentModel)
                .where(
                    DocumentModel.examination_id == e.id,
                    DocumentModel.tenant_id == integration.tenant_id,
                    DocumentModel.deleted_at.is_(None),
                )
                .order_by(DocumentModel.created_at.asc())
            )
            docs = [
                {
                    "id": str(d.id),
                    "filename": d.filename,
                    "status": d.status,
                    "progress": d.progress,
                    "include_in_extraction": d.include_in_extraction,
                }
                for d in res.scalars().all()
            ]
            return {
                "id": str(e.id),
                "extraction_status": e.extraction_status,
                "extraction_progress": e.extraction_progress,
                "error_message": getattr(e, "error_message", None),
                "documents": docs,
            }

    async def _extraction_logs(
        self, integration: UserIntegration, exam_id: str, request: Any
    ) -> list[dict[str, Any]]:
        """`GET /examinations/{id}/logs` — the TaskLog rows for the exam and
        its documents. Patient-scoped via `_bound_examination`; the tenant
        filter on the log query is the integration's tenant."""
        from sqlalchemy import or_, select

        from app.core.database import AsyncSessionLocal
        from app.models.document_model import DocumentModel
        from app.models.task_log import TaskLog

        async with AsyncSessionLocal() as db:
            e = await self._bound_examination(db, integration, exam_id)
            doc_ids = [
                row[0]
                for row in (
                    await db.execute(
                        select(DocumentModel.id).where(DocumentModel.examination_id == e.id)
                    )
                ).all()
            ]
            doc_id_strs = [str(d) for d in doc_ids]
            stmt = (
                select(TaskLog)
                .where(
                    TaskLog.tenant_id == integration.tenant_id,
                    or_(
                        TaskLog.resource_id == e.id,
                        TaskLog.resource_id.in_(doc_ids) if doc_ids else False,
                        TaskLog.task_id == str(e.id),
                        TaskLog.task_id.in_(doc_id_strs) if doc_id_strs else False,
                    ),
                )
                .order_by(TaskLog.created_at.asc())
            )
            res = await db.execute(stmt)
            return [
                {
                    "id": str(log.id),
                    "task_name": log.task_name,
                    "task_id": log.task_id,
                    "resource_id": str(log.resource_id) if log.resource_id else None,
                    "level": log.level,
                    "stage": log.stage,
                    "message": log.message,
                    "data": log.data,
                    "created_at": log.created_at.isoformat() if log.created_at else None,
                }
                for log in res.scalars().all()
            ]

    async def _upload_document(
        self, integration: UserIntegration, exam_id: str, request: Any
    ) -> dict[str, Any]:
        """Upload a document (base64 JSON) for an examination. Idempotent via the
        existing ``(tenant, patient, integration, external_id)`` dedup: pass a
        client ``id``/``client_request_id`` and a re-upload after a network blip
        returns the same row (no re-write, no OCR re-dispatch)."""
        import base64

        from fastapi import HTTPException

        from app.core.database import AsyncSessionLocal
        from app.services.documents.document_service import (
            ingest_document_bytes,
            validate_upload_magic,
        )

        patient_id = self._bound_patient_id(integration)
        payload = await request.json()
        client_id = payload.get("id") or payload.get("client_request_id")
        filename = payload.get("filename") or "upload.bin"
        data_b64 = payload.get("data")
        if not data_b64:
            raise BridgeError(400, "validation", "Missing base64 'data' field.")
        try:
            content = base64.b64decode(data_b64, validate=True)
        except (TypeError, ValueError):
            raise BridgeError(400, "validation", "Invalid base64 'data'.") from None
        if len(content) > MAX_UPLOAD_BYTES:
            raise BridgeError(
                400,
                "validation",
                f"Upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB cap.",
            )
        try:
            validate_upload_magic(filename, content)
        except HTTPException as exc:
            raise BridgeError(400, "validation", str(exc.detail)) from exc
        include_in_extraction = bool(payload.get("include_in_extraction", False))
        from app.services.integration.integration_actor import resolve_integration_actor

        async with AsyncSessionLocal() as db:
            exam = await self._bound_examination(db, integration, exam_id)
            actor = await resolve_integration_actor(db, integration)
            doc = await ingest_document_bytes(
                filename=filename,
                content=content,
                content_type=payload.get("content_type"),
                tenant_id=integration.tenant_id,
                patient_id=patient_id,
                owner_id=integration.user_id,
                db=db,
                examination_id=exam.id,
                include_in_extraction=include_in_extraction,
                source_integration_id=integration.id,
                external_id=client_id,
                principal=actor,
            )
        return {
            "id": str(doc.id),
            "external_id": client_id,
            "filename": doc.filename,
            "status": doc.status,
            "progress": doc.progress,
        }

    async def _upload_document_standalone(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """`POST /documents` — patient-only standalone upload (W3.0.1).

        Reuses ``document_service.upload_document`` (the REST upload seam) so
        the same extension allowlist, storage write, OCR dispatch and audit
        path apply. The patient is pinned server-side from the bound
        instance; a client ``patient_id`` is ignored. 25 MiB cap → 413.
        """
        import base64
        import io

        from fastapi import HTTPException
        from starlette.datastructures import Headers, UploadFile

        from app.core.database import AsyncSessionLocal
        from app.models.patient_access_grant import GrantPermission
        from app.services.audit.audit_service import log_audit_action
        from app.services.auth.access import check_patient_access, require_principal_permission
        from app.services.documents.document_service import (
            sanitize_upload_filename,
            upload_document,
            validate_upload_magic,
        )
        from app.services.integration.integration_actor import resolve_integration_actor

        patient_id = self._bound_patient_id(integration)
        payload = await request.json()
        client_id = payload.get("id") or payload.get("client_request_id")
        filename = sanitize_upload_filename(payload.get("filename"), fallback="upload.bin")
        data_b64 = payload.get("data")
        if not data_b64:
            raise BridgeError(400, "validation", "Missing base64 'data' field.")
        try:
            content = base64.b64decode(data_b64, validate=True)
        except (TypeError, ValueError):
            raise BridgeError(400, "validation", "Invalid base64 'data'.") from None
        if len(content) > MAX_UPLOAD_BYTES:
            raise BridgeError(
                413,
                "payload_too_large",
                f"Upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB cap.",
            )
        try:
            validate_upload_magic(filename, content)
        except HTTPException as exc:
            raise BridgeError(400, "validation", str(exc.detail)) from exc
        include_in_extraction = bool(payload.get("include_in_extraction", False))
        content_type = payload.get("content_type") or "application/octet-stream"
        upload = UploadFile(
            file=io.BytesIO(content),
            filename=filename,
            headers=Headers({"content-type": content_type}),
        )

        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            require_principal_permission(actor, Permission.DOCUMENT_WRITE)
            await check_patient_access(patient_id, actor, db, required=GrantPermission.WRITE)
            try:
                doc = await upload_document(
                    upload,
                    str(patient_id),
                    integration.user_id,
                    integration.tenant_id,
                    db,
                    None,
                    include_in_extraction,
                    principal=actor,
                    source_integration_id=integration.id,
                    external_id=client_id,
                )
            except HTTPException as exc:
                if exc.status_code >= 500:
                    raise
                code = "payload_too_large" if exc.status_code == 413 else "validation"
                raise BridgeError(exc.status_code, code, str(exc.detail)) from exc
            await log_audit_action(
                required=True,
                tenant_id=integration.tenant_id,
                user_id=integration.user_id,
                action="create_document",
                resource_type="Document",
                resource_id=str(doc.id),
                new_value={
                    "patient_id": str(patient_id),
                    "include_in_extraction": include_in_extraction,
                },
            )
        return {
            "id": str(doc.id),
            "external_id": client_id,
            "filename": doc.filename,
            "status": doc.status,
            "progress": doc.progress,
        }

    async def _update_examination(
        self, integration: UserIntegration, exam_id: str, request: Any
    ) -> dict[str, Any]:
        """`PUT /examinations/{id}` — notes/date edit (W3.0.2).

        Reuses the REST ``update_examination`` service path (audit included).
        The bridge payload is narrowed to the editable fields, so an
        integration cannot move the examination to another patient. The
        response is the full examination detail, so ``CLINICAL_READ`` is
        required as well; both permissions are checked before the write, so a
        write-only credential never edits and then fails the read.
        """
        from app.core.database import AsyncSessionLocal
        from app.schemas.examination import ExaminationUpdate
        from app.services.auth.access import require_principal_permission
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        allowed = {
            key: payload[key]
            for key in ("notes", "patient_notes", "examination_date")
            if key in payload
        }
        if not allowed:
            raise BridgeError(400, "validation", "No updatable fields supplied.")
        try:
            data = ExaminationUpdate(**allowed)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid examination payload.") from e
        async with AsyncSessionLocal() as db:
            await self._bound_examination(db, integration, exam_id)
            actor = await resolve_integration_actor(db, integration)
            require_principal_permission(actor, Permission.CLINICAL_WRITE)
            require_principal_permission(actor, Permission.CLINICAL_READ)
            from app.api.v1.endpoints.examinations import (
                update_examination as update_examination_endpoint,
            )

            await update_examination_endpoint(exam_id, data, actor, db)
        return await self._read_examination_detail(integration, exam_id, request)

    async def _update_document(
        self, integration: UserIntegration, doc_id: str, request: Any
    ) -> dict[str, Any]:
        """`PATCH /documents/{id}` — metadata correction (W3.0.3).

        Reuses the REST ``update_document_endpoint`` seam (audit + extraction
        re-trigger included). The bound-document loader runs first so a
        cross-patient id is a 404 before any side effect; a client cannot
        move the row to another patient (``DocumentUpdate`` has no
        ``patient_id`` and an ``examination_id`` must be reachable too).
        """
        from fastapi import HTTPException

        from app.core.database import AsyncSessionLocal
        from app.core.errors import AuthorizationError, NotFoundError, ValidationError
        from app.schemas.document import DocumentUpdate
        from app.services.auth.access import require_principal_permission
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        allowed_fields = {"examination_id", "include_in_extraction"}
        unsupported = set(payload) - allowed_fields
        if unsupported:
            raise BridgeError(422, "validation", "Unsupported document field.")
        if not payload:
            raise BridgeError(400, "validation", "No updatable fields supplied.")
        try:
            data = DocumentUpdate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid document payload.") from e
        async with AsyncSessionLocal() as db:
            await self._bound_document(db, integration, doc_id)
            actor = await resolve_integration_actor(db, integration)
            require_principal_permission(actor, Permission.DOCUMENT_WRITE)
            if data.examination_id is not None:
                await self._bound_examination(db, integration, str(data.examination_id))
            from app.api.v1.endpoints.documents import (
                update_document_endpoint as update_document_endpoint,
            )

            try:
                await update_document_endpoint(doc_id, data, actor, db)
            except HTTPException as exc:
                if exc.status_code >= 500:
                    raise
                if exc.status_code == 404:
                    raise NotFoundError(str(exc.detail)) from exc
                if exc.status_code == 403:
                    raise AuthorizationError(str(exc.detail)) from exc
                raise ValidationError(str(exc.detail)) from exc
            d = await self._bound_document(db, integration, doc_id)
            return await self._document_summary(d)

    async def _search(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`POST /search` — cross-entity patient search (W3.0.4).

        The query travels in the signed JSON body, never the URL: uvicorn's
        access log records the request line, so a query string would leak
        search terms to every log/proxy that sees it. Body: ``{q, types,
        limit}``. Always scoped to the bound patient + tenant. The bridge
        requires a 3-character query (a trigram index cannot serve 2); the web
        REST stays at 2. Document hits additionally require ``DOCUMENT_READ``:
        a clinical-read-only credential gets the clinical hits and no document
        rows rather than a failed search.
        """
        from app.core.database import AsyncSessionLocal
        from app.core.errors import AuthorizationError
        from app.services.auth.access import require_principal_permission
        from app.services.instances.instance_search_service import search_instances
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        q = str(payload.get("q") or "").strip()
        if len(q) < 3:
            raise BridgeError(422, "validation", "Search query must be at least 3 characters.")
        types_raw = payload.get("types")
        if isinstance(types_raw, list):
            types = [str(t).strip() for t in types_raw if str(t).strip()]
        elif isinstance(types_raw, str):
            types = [t.strip() for t in types_raw.split(",") if t.strip()]
        else:
            types = None
        try:
            limit = int(payload.get("limit", 5))
        except (TypeError, ValueError):
            limit = 5
        limit = max(1, min(limit, 20))
        patient_id = self._bound_patient_id(integration)
        async with AsyncSessionLocal() as db:
            hits = await search_instances(
                db=db,
                tenant_id=integration.tenant_id,
                patient_id=patient_id,
                q=q,
                types=types,
                limit_per_type=limit,
            )
            if any(hit.get("type") == "document" for hit in hits):
                actor = await resolve_integration_actor(db, integration)
                try:
                    require_principal_permission(actor, Permission.DOCUMENT_READ)
                except AuthorizationError:
                    hits = [hit for hit in hits if hit.get("type") != "document"]
        return {"results": hits}

    async def _read_timeline(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`POST /timeline` — merged, cursor-paginated patient timeline (W3.0.6).

        Filters travel in the signed JSON body — ``{cursor, type, from, to,
        limit}`` — never the URL, so uvicorn's access log cannot record care
        dates or the cursor's embedded record id.

        The route maps to ``CLINICAL_READ``. Documents are a second permission
        layer: the handler re-authorises ``DOCUMENT_READ`` before merging and
        omits document items when it is absent (a clinical-read-only credential
        still gets the 200 clinical timeline; a document-read-only credential
        fails the map's ``CLINICAL_READ`` with 403). ``cursor`` is opaque;
        ``type`` / ``from`` / ``to`` are optional filters.
        """
        from app.core.database import AsyncSessionLocal
        from app.core.errors import AuthorizationError, ValidationError
        from app.services.clinical.timeline_service import (
            DEFAULT_LIMIT,
            MAX_LIMIT,
            build_timeline,
        )

        patient_id = self._bound_patient_id(integration)
        payload = await request.json()

        # The map already enforced CLINICAL_READ. Document items are a second
        # permission layer: a credential without DOCUMENT_READ still gets the
        # clinical timeline, just without document rows.
        include_documents = True
        try:
            await self._authorize_patient_read(integration, Permission.DOCUMENT_READ)
        except AuthorizationError:
            include_documents = False

        try:
            limit = max(1, min(int(payload.get("limit", DEFAULT_LIMIT)), MAX_LIMIT))
        except (TypeError, ValueError):
            limit = DEFAULT_LIMIT
        try:
            async with AsyncSessionLocal() as db:
                page = await build_timeline(
                    db,
                    tenant_id=integration.tenant_id,
                    patient_id=patient_id,
                    cursor=payload.get("cursor"),
                    types=payload.get("type") or payload.get("types"),
                    from_=payload.get("from"),
                    to=payload.get("to"),
                    limit=limit,
                    include_documents=include_documents,
                )
        except ValidationError as exc:
            raise BridgeError(400, "validation", str(exc)) from exc
        return self._read_envelope(page["items"], page["next_cursor"])

    async def _grantee_labels(self, db: Any, grants: list[Any]) -> dict[Any, str]:
        """Resolve display labels for the grant ledger (owner-visible only)."""
        from sqlalchemy import select

        from app.models.doctor_model import DoctorModel
        from app.models.user_model import UserModel

        labels: dict[Any, str] = {}
        user_ids = {g.grantee_user_id for g in grants if g.grantee_user_id is not None}
        doctor_ids = {g.grantee_doctor_id for g in grants if g.grantee_doctor_id is not None}
        if user_ids:
            rows = await db.execute(
                select(UserModel.id, UserModel.full_name, UserModel.email).where(
                    UserModel.id.in_(user_ids)
                )
            )
            for user_id, full_name, email in rows.all():
                labels[user_id] = full_name or email
        if doctor_ids:
            rows = await db.execute(
                select(DoctorModel.id, DoctorModel.name).where(DoctorModel.id.in_(doctor_ids))
            )
            for doctor_id, name in rows.all():
                labels[doctor_id] = name
        return labels

    @staticmethod
    def _grant_summary(grant: Any, label: str | None) -> dict[str, Any]:
        """One outbound grant as the owner sees it — no PHI beyond the web app."""
        return {
            "id": str(grant.id),
            "grantee_label": label,
            "grantee_user_id": str(grant.grantee_user_id) if grant.grantee_user_id else None,
            "grantee_doctor_id": str(grant.grantee_doctor_id) if grant.grantee_doctor_id else None,
            "permission": grant.permission.value
            if hasattr(grant.permission, "value")
            else grant.permission,
            "source": grant.source.value if hasattr(grant.source, "value") else grant.source,
            "status": grant.status.value if hasattr(grant.status, "value") else grant.status,
            "granted_at": grant.granted_at.isoformat() if grant.granted_at else None,
            "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
        }

    async def _list_grants(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`GET /grants` — the bound patient's outbound grant ledger (W3.0.7).

        Patient-scoped via ``list_patient_grants(tenant_id, patient_id)``; a
        grant for any other patient — same tenant included — never appears.
        Grant management is a privileged surface: the credential must hold
        ``PATIENT_GRANT`` (a read-only credential does not) and ADMIN-level
        reach on the bound patient, matching the web owner/ADMIN surface.
        """
        from app.core.database import AsyncSessionLocal
        from app.models.patient_access_grant import GrantPermission
        from app.services.auth.access import (
            check_patient_access,
            require_principal_permission,
        )
        from app.services.auth.patient_grants import list_patient_grants
        from app.services.integration.integration_actor import resolve_integration_actor

        patient_id = self._bound_patient_id(integration)
        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            require_principal_permission(actor, Permission.PATIENT_GRANT)
            await check_patient_access(patient_id, actor, db, required=GrantPermission.ADMIN)
            grants = await list_patient_grants(db, integration.tenant_id, patient_id)
            labels = await self._grantee_labels(db, grants)
            items = [
                self._grant_summary(
                    grant,
                    labels.get(grant.grantee_user_id) or labels.get(grant.grantee_doctor_id),
                )
                for grant in grants
            ]
        return self._read_envelope(items)

    async def _revoke_grant(
        self, integration: UserIntegration, request: Any, grant_id: str
    ) -> dict[str, Any]:
        """`DELETE /grants/{id}` — revoke one of the bound patient's grants.

        A destructive write needs the grant-management permission (a
        ``patient:read`` credential cannot perform it) and ADMIN-level reach on
        the bound patient. The move itself goes through ``revoke_grant`` so the
        grantor rules from the web path apply too.

        Idempotent: a grant already settled (revoked/expired/declined) is
        returned unchanged. Tenant- and patient-scoped: another patient's grant
        (same tenant included) is a hidden 404. Newly settled grants write an
        audit row whose payload is id-shaped (no free text, no PHI).
        """
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.patient_access_grant import (
            GrantPermission,
            GrantStatus,
            PatientAccessGrant,
        )
        from app.services.auth.access import (
            check_patient_access,
            require_principal_permission,
        )
        from app.services.auth.patient_grants import revoke_grant
        from app.services.integration.integration_actor import resolve_integration_actor

        patient_id = self._bound_patient_id(integration)
        try:
            resolved_id = UUID(str(grant_id))
        except (TypeError, ValueError):
            raise BridgeError(404, "not_found", "Access grant not found.") from None

        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            require_principal_permission(actor, Permission.PATIENT_GRANT)
            await check_patient_access(patient_id, actor, db, required=GrantPermission.ADMIN)
            grant = (
                await db.execute(
                    select(PatientAccessGrant).where(
                        PatientAccessGrant.id == resolved_id,
                        PatientAccessGrant.tenant_id == integration.tenant_id,
                        PatientAccessGrant.patient_id == patient_id,
                    )
                )
            ).scalar_one_or_none()
            if grant is None:
                raise BridgeError(404, "not_found", "Access grant not found.")
            settled = {GrantStatus.REVOKED, GrantStatus.EXPIRED, GrantStatus.DECLINED}
            if grant.status not in settled:
                # The service owns the transition, audit row and notification.
                grant = await revoke_grant(db, grant.id, actor)
            labels = await self._grantee_labels(db, [grant])
            summary = self._grant_summary(
                grant,
                labels.get(grant.grantee_user_id) or labels.get(grant.grantee_doctor_id),
            )
        return summary

    @staticmethod
    def _summary_locale(request: Any) -> str:
        """The app's creation locale (``Accept-Language`` first tag), clamped."""
        from app.core.i18n import accept_language_locale

        raw = getattr(request, "headers", None)
        value = raw.get("accept-language") if raw is not None else None
        return accept_language_locale(value)

    @staticmethod
    def _summary_source(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "kind": item.get("source_type"),
            "id": item.get("source_id"),
            "date": item.get("date"),
            "label": item.get("source_origin") or item.get("source_type"),
        }

    @classmethod
    def _summary_item(cls, item: dict[str, Any], *, verb: str | None = None) -> dict[str, Any]:
        """One app-shaped item; ``source.id`` is always present for provenance."""
        reference = item.get("reference_range")
        range_payload = None
        if isinstance(reference, dict) and (
            reference.get("low") is not None or reference.get("high") is not None
        ):
            range_payload = {"low": reference.get("low"), "high": reference.get("high")}
        status = item.get("status")
        if isinstance(status, str):
            status = status.lower()
            if status not in {"high", "low", "normal"}:
                status = "none"
        else:
            status = "none"
        out: dict[str, Any] = {
            "label": item.get("name")
            or item.get("title")
            or item.get("category")
            or item.get("document_type")
            or "Record",
            "value": item.get("value"),
            "unit": item.get("unit"),
            "status": status,
            "range": range_payload,
            "date": item.get("date"),
            "source": cls._summary_source(item),
        }
        if verb is not None:
            out["verb"] = verb
        return out

    @classmethod
    def _summary_payload(
        cls,
        payload: dict[str, Any],
        *,
        display_name: str | None,
        locale: str,
        requested_format: str,
    ) -> dict[str, Any]:
        """Map the deterministic service projection onto the app contract (§10)."""
        change_verbs = {
            "observations": "new_result",
            "examinations": "new_visit",
            "documents": "new_document",
            "medications": "started",
            "allergies": "new_allergy",
            "vaccines": "new_vaccine",
        }
        changes = []
        raw_changes = payload.get("changes_since") or {}
        for kind in payload.get("change_order") or tuple(raw_changes):
            for item in raw_changes.get(kind) or []:
                changes.append(cls._summary_item(item, verb=change_verbs.get(kind, kind)))
        changes.sort(key=lambda row: str(row.get("date") or ""), reverse=True)

        def section(kind: str, items: list[dict[str, Any]]) -> dict[str, Any]:
            return {"kind": kind, "items": items}

        sections = [
            section("changes", changes),
            section(
                "conditions",
                [cls._summary_item(item) for item in payload.get("active_conditions") or []],
            ),
            section(
                "medications",
                [cls._summary_item(item) for item in payload.get("current_medications") or []],
            ),
            section(
                "allergies",
                [cls._summary_item(item) for item in payload.get("allergies") or []],
            ),
            section(
                "vaccines",
                [cls._summary_item(item) for item in payload.get("vaccines") or []],
            ),
            section(
                "results",
                [cls._summary_item(item) for item in payload.get("out_of_range_results") or []],
            ),
            section(
                "visits",
                [cls._summary_item(item) for item in payload.get("recent_visits") or []],
            ),
        ]
        return {
            "patient": {"display_name": display_name},
            "since": payload.get("since"),
            "generated_at": payload.get("generated_at"),
            "locale": locale,
            "format": requested_format,
            "has_data": bool(payload.get("has_data")),
            "diff_unavailable": False,
            "sections": sections,
            "counts": {},
        }

    async def _read_summary(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """``POST /summary`` — the deterministic projection the app renders.

        Body ``{since, format}`` (never a query string: access logs record the
        request line). The service is authorization-blind, so the route
        re-checks the principal's ``CLINICAL_READ`` and the bound patient's
        live reach **before** touching the cache.
        """
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.core.errors import ValidationError
        from app.models.fhir.patient import Patient
        from app.services.auth.patient_grants import patient_display_name
        from app.services.clinical.visit_summary_service import MAX_SUMMARY_WINDOW
        from app.services.clinical.visit_summary_service import (
            get_or_render_visit_summary as get_or_render,
        )

        payload = await request.json()
        if request.query_params:
            raise BridgeError(
                422, "validation", "Summary parameters travel in the signed body, not the URL."
            )
        if not isinstance(payload, dict):
            raise BridgeError(422, "validation", "Invalid summary payload.")
        requested_format = str(payload.get("format") or "html").lower()
        if requested_format not in {"html", "pdf"}:
            raise BridgeError(422, "validation", "format must be html or pdf.")
        patient_id = self._bound_patient_id(integration)
        body_locale = payload.get("locale")
        if body_locale is not None:
            from app.core.i18n import normalize_locale

            if not isinstance(body_locale, str) or not re.fullmatch(
                r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", body_locale.strip()
            ):
                raise BridgeError(422, "validation", "locale must be a language tag.")
            locale = normalize_locale(body_locale.strip())
        else:
            locale = self._summary_locale(request)
        since = payload.get("since")
        if not since:
            since = (datetime.datetime.now(datetime.UTC).date() - MAX_SUMMARY_WINDOW).isoformat()

        # Ownership before the cache: a revoked/narrowed principal must not
        # receive a cached artifact it asked for a moment earlier.
        await self._authorize_patient_read(integration, Permission.CLINICAL_READ)

        async with AsyncSessionLocal() as db:
            try:
                _content, raw = await get_or_render(
                    db,
                    tenant_id=integration.tenant_id,
                    patient_id=patient_id,
                    since=since,
                    render_format="html",
                    include_payload=True,
                )
            except ValidationError as exc:
                raise BridgeError(422, "validation", str(exc)) from exc
            patient = (
                await db.execute(
                    select(Patient.name).where(
                        Patient.id == patient_id,
                        Patient.tenant_id == integration.tenant_id,
                        Patient.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
        if raw is None:
            raise BridgeError(500, "summary_unavailable", "Summary could not be assembled.")
        return self._summary_payload(
            raw,
            display_name=patient_display_name(patient),
            locale=locale,
            requested_format=requested_format,
        )

    async def _share_owner(self, db: Any, integration: UserIntegration) -> UUID:
        """The patient a connector may mint/revoke links for.

        Requires ``patient:grant`` and ADMIN reach on the patient. A record
        linked to a user may only be shared by that user: the connector's
        accountable human is ``integration.user_id`` (never the machine
        principal), so a grant holder — even ADMIN-level — cannot mint a
        bearer PHI URL for someone else's record. An unowned record
        (``user_id IS NULL``, the normal shape on a self-hosted instance
        where the admin creates records) has no other owner to protect, so
        ADMIN reach alone makes the caller its custodian.
        """
        from sqlalchemy import select

        from app.core.errors import AuthorizationError
        from app.models.fhir.patient import Patient
        from app.models.patient_access_grant import GrantPermission
        from app.services.auth.access import check_patient_access, require_principal_permission
        from app.services.integration.integration_actor import resolve_integration_actor

        patient_id = self._bound_patient_id(integration)
        actor = await resolve_integration_actor(db, integration)
        require_principal_permission(actor, Permission.PATIENT_GRANT)
        await check_patient_access(patient_id, actor, db, required=GrantPermission.ADMIN)
        owner_id = (
            await db.execute(
                select(Patient.user_id).where(
                    Patient.id == patient_id,
                    Patient.tenant_id == integration.tenant_id,
                    Patient.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if owner_id is not None and owner_id != integration.user_id:
            raise AuthorizationError("Only the patient's owner may manage share links")
        return patient_id

    async def _list_share_links(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """``GET /share-links`` — dates and status only, no token/prefix."""
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.share_link_service import link_summary, list_share_links

        async with AsyncSessionLocal() as db:
            patient_id = await self._share_owner(db, integration)
            rows = await list_share_links(
                db, tenant_id=integration.tenant_id, patient_id=patient_id
            )
            items = [link_summary(row) for row in rows]
        return self._read_envelope(items)

    async def _create_share_link(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """``POST /share-links`` — freeze a snapshot, return the code once."""
        from app.core.database import AsyncSessionLocal
        from app.core.errors import ValidationError
        from app.services.clinical.share_link_service import (
            DEFAULT_EXPIRY_DAYS,
            DEFAULT_PASSCODE_LENGTH,
            LOCKOUT_MINUTES,
            create_share_link,
            link_summary,
        )

        payload = await request.json()
        if not isinstance(payload, dict):
            raise BridgeError(422, "validation", "Invalid share-link payload.")
        try:
            expiry_days = int(payload.get("expiry_days", DEFAULT_EXPIRY_DAYS))
            passcode_length = int(payload.get("passcode_length", DEFAULT_PASSCODE_LENGTH))
        except (TypeError, ValueError) as exc:
            raise BridgeError(
                422, "validation", "expiry_days and passcode_length must be integers."
            ) from exc

        body_locale = payload.get("locale")
        if body_locale is not None:
            from app.core.i18n import normalize_locale

            if not isinstance(body_locale, str) or not re.fullmatch(
                r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", body_locale.strip()
            ):
                raise BridgeError(422, "validation", "locale must be a language tag.")
            locale = normalize_locale(body_locale.strip())
        else:
            locale = self._summary_locale(request)

        async with AsyncSessionLocal() as db:
            patient_id = await self._share_owner(db, integration)
            try:
                created = await create_share_link(
                    db,
                    tenant_id=integration.tenant_id,
                    patient_id=patient_id,
                    created_by_user_id=integration.user_id,
                    created_by_integration_id=integration.id,
                    expiry_days=expiry_days,
                    passcode_length=passcode_length,
                    since=payload.get("since"),
                    locale=locale,
                )
            except ValidationError as exc:
                raise BridgeError(422, "validation", str(exc)) from exc
            await db.commit()
            summary = link_summary(created.link)
        return {
            **summary,
            "max_attempts": created.link.max_attempts,
            "lockout_minutes": LOCKOUT_MINUTES,
            "since": created.since,
            "locale": created.locale,
            "url": created.url,
            "passcode": created.passcode,
        }

    async def _revoke_share_link(
        self, integration: UserIntegration, request: Any, link_id: str
    ) -> dict[str, Any]:
        """``DELETE /share-links/{id}`` — revoke immediately (idempotent)."""
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.share_link import ShareLink
        from app.services.clinical.share_link_service import link_summary, revoke_share_link

        try:
            resolved_id = UUID(str(link_id))
        except (TypeError, ValueError):
            raise BridgeError(404, "not_found", "Share link not found.") from None

        async with AsyncSessionLocal() as db:
            patient_id = await self._share_owner(db, integration)
            link = (
                await db.execute(
                    select(ShareLink).where(
                        ShareLink.id == resolved_id,
                        ShareLink.tenant_id == integration.tenant_id,
                        ShareLink.patient_id == patient_id,
                    )
                )
            ).scalar_one_or_none()
            if link is None:
                raise BridgeError(404, "not_found", "Share link not found.")
            await revoke_share_link(db, link=link, revoked_by_user_id=integration.user_id)
            await db.commit()
            summary = link_summary(link)
        return summary

    async def _create_examination(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.fhir.organization import OrganizationModel
        from app.schemas.examination import ExaminationCreate
        from app.services.clinical.examination_service import create_examination
        from app.services.integration.integration_actor import resolve_integration_actor

        payload_data = await request.json()
        client_id = payload_data.get("id") or payload_data.get("client_request_id")
        patient_id = self._bound_patient_id(integration)
        exam_date = None
        if payload_data.get("date"):
            with contextlib.suppress(ValueError):
                exam_date = datetime.datetime.fromisoformat(
                    payload_data["date"].replace("Z", "+00:00")
                ).date()
        async with AsyncSessionLocal() as db:
            org_id = None
            lab_name = payload_data.get("lab_name")
            if lab_name:
                org = (
                    await db.execute(
                        select(OrganizationModel).where(
                            OrganizationModel.tenant_id == integration.tenant_id,
                            OrganizationModel.name == lab_name,
                        )
                    )
                ).scalar_one_or_none()
                if not org:
                    org = OrganizationModel(tenant_id=integration.tenant_id, name=lab_name)
                    db.add(org)
                    await db.flush()
                org_id = org.id
            actor = await resolve_integration_actor(db, integration)
            payload = ExaminationCreate(
                patient_id=patient_id,
                examination_date=exam_date,
                notes=payload_data.get("notes"),
                patient_notes=payload_data.get("patient_notes"),
                category=payload_data.get("category"),
                organization_id=org_id,
                diagnoses=payload_data.get("diagnoses") or [],
                impressions=payload_data.get("impressions"),
                auto_extract_metadata=False,
                extraction_status="completed",
            )
            exam = await create_examination(
                db,
                actor,
                payload,
                source_integration_id=integration.id,
                external_id=client_id,
            )
            await db.commit()
        return {"id": str(exam.id), "external_id": client_id}

    def _parse_records(
        self,
        records: list[ClientRecord],
        builder: ObservationBuilder,
        integration_id: str,
        instance_name: str,
        examination_id: str | None = None,
    ) -> list[ObservationCreate]:
        observations = []
        for record in records:
            # The ObservationBuilder is stateful and mutated in place by every
            # set_* call (each returns ``self``). Reset per record so a
            # conditionally-set field (reference range, interpretation, value)
            # from the previous record doesn't leak into the next — the
            # documented gotcha (SDK skill §10.4).
            builder.reset()
            dt = datetime.datetime.now(datetime.UTC)
            if record.timestamp:
                with contextlib.suppress(ValueError):
                    dt = datetime.datetime.fromisoformat(record.timestamp.replace("Z", "+00:00"))

            from app.models.enums import CodingSystem

            system_map = {
                "loinc": CodingSystem.LOINC,
                "snomed": CodingSystem.SNOMED,
                "custom": CodingSystem.CUSTOM,
            }
            coding_system = system_map.get(record.coding_system.lower(), CodingSystem.CUSTOM)

            # Extract biomarker ID directly if provided
            biomarker_id = None
            if hasattr(record, "biomarker_id") and record.biomarker_id:
                try:
                    from uuid import UUID

                    biomarker_id = UUID(record.biomarker_id)
                except ValueError:
                    pass

            code_str = record.code or "unknown"

            obs_builder = builder.set_biomarker(
                code_str,
                record.name,
                coding_system=coding_system,
                biomarker_id=biomarker_id,
            ).set_effective_date(dt)

            codeable = record.value_codeable_concept or {}
            codings = codeable.get("coding") or []
            first_coding = codings[0] if codings and isinstance(codings[0], dict) else {}
            if first_coding.get("code") and first_coding.get("system"):
                obs_builder.set_value_codeable_concept(
                    first_coding["code"],
                    first_coding["system"],
                    first_coding.get("display"),
                )
            elif record.type == "quantitative" and record.value is not None:
                obs_builder.set_value(record.value, record.unit or "", record.unit or "")
            elif record.type == "categorical" and record.value_string:
                obs_builder.set_value_string(record.value_string)

            if record.reference_range:
                obs_builder.set_reference_range(
                    low=record.reference_range.get("low"),
                    high=record.reference_range.get("high"),
                )

            if record.interpretation:
                obs_builder.set_interpretation(record.interpretation)

            obs = obs_builder.build()

            if record.external_id:
                obs.external_id = record.external_id

            # Ensure the performer explicitly links to this integration instance so it appears in the UI
            obs.performer = [
                {
                    "type": "Integration",
                    "display": record.performer or instance_name or "Health Assistant Bridge",
                    "reference": f"Integration/{integration_id}",
                }
            ]

            if examination_id:
                from uuid import UUID

                with contextlib.suppress(ValueError):
                    obs.examination_id = (
                        UUID(examination_id) if isinstance(examination_id, str) else examination_id
                    )
                # Bridge-supplied examination records are client/user data, not
                # AI extraction output: stamp MANUAL explicitly (BUG-007) so a
                # later re-extraction of this examination preserves them.
                obs.origin = ExtractionOrigin.MANUAL

            observations.append(obs)

        return observations

    async def _handle_map_request(
        self, integration: UserIntegration, map_request: MapRequestPayload
    ) -> dict[str, Any]:
        from sqlalchemy import select

        from app.ai.providers.service import AIProviderService
        from app.core.database import AsyncSessionLocal
        from app.models.biomarker_model import BiomarkerDefinition

        async with AsyncSessionLocal() as db:
            # 1. Fetch existing biomarkers
            bio_defs = await db.execute(
                select(BiomarkerDefinition).where(
                    BiomarkerDefinition.tenant_id == integration.tenant_id
                )
            )
            existing_bios = bio_defs.scalars().all()

            catalog_str = "\n".join(
                [
                    f"ID: {b.id} | Name: {b.name} | Code: {b.code} | Aliases: {', '.join(b.aliases or [])}"
                    for b in existing_bios
                ]
            )

            # 2. Setup LLM Orchestrator
            ai_service = AIProviderService(db)
            try:
                nlp_extractor = await ai_service.get_nlp_extractor(
                    tenant_id=integration.tenant_id, user_id=integration.user_id
                )
            except Exception:
                logger.error("Failed to get NLP extractor for mapping")
                raise ValueError("AI mapping service is currently unavailable.") from None

            # 3. Delegate to central NLP component
            try:
                result = await nlp_extractor.map_external_metrics(
                    raw_metrics=map_request.unmapped_metrics,
                    existing_catalog_str=catalog_str,
                )
                return result.model_dump()
            except NotImplementedError:
                # Re-raise NotImplementedError to be caught by the router and returned as 400
                raise
            except Exception as e:
                logger.error("LLM Mapping failed: %s", e)
                if integration.is_debug_enabled:
                    try:
                        await self.log_debug_payload(
                            integration,
                            "AI Mapping Error",
                            {"error": str(e)},
                            level="error",
                        )
                    except Exception as log_err:
                        logger.debug("Debug payload logging failed: %s", log_err)
                raise ValueError(f"Failed to perform AI mapping: {e!s}") from None

    async def _process_and_save_sync_data(
        self,
        integration: UserIntegration,
        sync_payload: SyncPayload,
        builder: ObservationBuilder,
        report: Any | None = None,
    ) -> int:
        """Helper to process and save observations and examinations to DB.

        ``report`` is an optional ``IngestReport`` out-param: when given, the
        funnel's outcome (written/updated/deduped/rejected/gaps/duplicates) is
        merged into it so ``/sync`` can return the per-code outcome buckets.
        """
        if not sync_payload.records and not sync_payload.examinations:
            return 0

        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.fhir import Observation
        from app.models.fhir.organization import OrganizationModel
        from app.models.user_integration import IntegrationSyncLog
        from app.schemas.examination import ExaminationCreate
        from app.services.clinical.examination_service import create_examination
        from app.services.integration.integration_actor import resolve_integration_actor

        count = 0
        start_time = datetime.datetime.now(datetime.UTC)

        async with AsyncSessionLocal() as db:
            try:
                observations_data = []

                # 1. Process Examinations via the canonical service (E.2).
                # Previously the bridge inlined ~80 LOC of dedup + direct
                # ORM construction here, including a stale category field
                # name that doesn't exist on the live model (the column
                # was renamed when categories moved into the unified
                # taxonomy) — so the bridge silently dropped the category
                # on every exam it created. Routing through
                # ``examination_service.create_examination`` fixes that
                # and gets dedup + category resolution + audit provenance
                # for free. The integration actor (workstream D) gives
                # the service a TokenData to write under.
                if sync_payload.examinations:
                    actor = await resolve_integration_actor(db, integration)
                    for client_exam in sync_payload.examinations:
                        # Org resolution stays provider-side — the service
                        # handles patient / category / dedup / doctors, not
                        # organization management.
                        org_id = None
                        if client_exam.lab_name:
                            org_stmt = select(OrganizationModel).where(
                                OrganizationModel.tenant_id == integration.tenant_id,
                                OrganizationModel.name == client_exam.lab_name,
                            )
                            org = (await db.execute(org_stmt)).scalar_one_or_none()
                            if not org:
                                org = OrganizationModel(
                                    tenant_id=integration.tenant_id,
                                    name=client_exam.lab_name,
                                )
                                db.add(org)
                                await db.flush()
                            org_id = org.id

                        # Parse the upstream date string.
                        exam_date = None
                        if client_exam.date:
                            with contextlib.suppress(ValueError):
                                exam_date = datetime.datetime.fromisoformat(
                                    client_exam.date.replace("Z", "+00:00")
                                ).date()

                        # The service handles category resolution (text →
                        # concept_id via MedicalProcessingService), dedup on
                        # (tenant, patient, source_integration_id,
                        # external_id), patient validation, and audit
                        # provenance. We just build the payload and pass
                        # source_integration_id + external_id explicitly.
                        payload = ExaminationCreate(
                            patient_id=integration.patient_id,
                            examination_date=exam_date,
                            notes=client_exam.notes,
                            patient_notes=client_exam.patient_notes,
                            category=client_exam.category,
                            organization_id=org_id,
                            diagnoses=client_exam.diagnoses or [],
                            impressions=client_exam.impressions,
                            # Bridge already has structured records —
                            # disable the LLM extraction pipeline.
                            auto_extract_metadata=False,
                            extraction_status="completed",
                        )
                        exam = await create_examination(
                            db,
                            actor,
                            payload,
                            source_integration_id=integration.id,
                            external_id=client_exam.id,
                        )

                        if client_exam.records:
                            exam_obs = self._parse_records(
                                client_exam.records,
                                builder,
                                str(integration.id),
                                integration.instance_name,
                                examination_id=str(exam.id),
                            )
                            observations_data.extend(exam_obs)

                # 2. Process Flat Records
                if sync_payload.records:
                    flat_obs = self._parse_records(
                        sync_payload.records,
                        builder,
                        str(integration.id),
                        integration.instance_name,
                    )
                    observations_data.extend(flat_obs)

                # 3. Handle all parsed observations
                observations = []
                for obs_data in observations_data:
                    obs_dict = (
                        obs_data.model_dump(exclude_unset=True)
                        if hasattr(obs_data, "model_dump")
                        else obs_data.dict(exclude_unset=True)
                        if hasattr(obs_data, "dict")
                        else obs_data
                    )
                    obs = Observation(**obs_dict)
                    observations.append(obs)

                # audit B3 (the third persist path): the SDK builder emits
                # only the FHIR ``subject``, so the relational patient_id must
                # be re-derived before the split — telemetry rows copy
                # ``obs.patient_id`` and would land NULL otherwise (run_sync
                # and the webhook endpoint already coerce; this path skipped
                # it, so bridge-pushed wearable data was patient-invisible in
                # multi-patient tenants).
                from app.services.fhir.fhir_helpers import coerce_observation_patient_ids

                coerce_observation_patient_ids(observations)

                if observations:
                    # One inbound path (plan 8 W2): the ingest funnel owns
                    # validation, biomarker mapping, dedup, the FHIR/telemetry
                    # split (canonical units + device registration) and
                    # mapping-gap recording. Previously this block inlined a
                    # stale split copy that constructed removed long-format
                    # kwargs; the funnel is the single seam now.
                    from app.services.integration.integration_ingest import ingest_observations

                    ingest_report = await ingest_observations(
                        db,
                        integration,
                        observations,
                        provider_name=integration.provider,
                        instance_name=integration.instance_name,
                    )
                    count += ingest_report.written
                    if report is not None:
                        report.merge(ingest_report)
                    if ingest_report.deduped:
                        logger.info(
                            "bridge sync: %d duplicate observation(s) skipped for %s",
                            ingest_report.deduped,
                            integration.id,
                        )
                    if ingest_report.has_mapping_gaps:
                        logger.warning(
                            "bridge sync: %d observation(s) stored raw (no catalog mapping) for %s",
                            len(ingest_report.mapping_gaps),
                            integration.id,
                        )

                # We do NOT db.add(integration) here because it is already attached
                # to the outer session provided by the FastAPI Dependency `Depends(get_db)`.
                # If we add it to the inner `AsyncSessionLocal()`, SQLAlchemy throws an error.
                integration.last_synced_at = datetime.datetime.now(datetime.UTC)

                sync_log = IntegrationSyncLog(
                    integration_id=integration.id,
                    tenant_id=integration.tenant_id,
                    status="success",
                    records_synced=count,
                    started_at=start_time,
                    completed_at=integration.last_synced_at,
                )
                db.add(sync_log)

                await db.commit()
            except Exception as e:
                await db.rollback()
                failure = _sync_failure_detail(e)
                logger.error(
                    "Error saving data from bridge (type=%s code=%s)",
                    failure["error_type"],
                    failure["code"],
                )

                if integration.is_debug_enabled:
                    try:
                        await self.log_debug_payload(
                            integration,
                            "Bridge Save Error",
                            failure,
                            level="error",
                        )
                    except Exception as log_err:
                        logger.debug("Debug payload logging failed: %s", log_err)

                sync_log = IntegrationSyncLog(
                    integration_id=integration.id,
                    tenant_id=integration.tenant_id,
                    status="failed",
                    records_synced=0,
                    started_at=start_time,
                    completed_at=datetime.datetime.now(datetime.UTC),
                    error_class="io",
                    error_message=f"{failure['error_type']}: {failure['code']}",
                )
                db.add(sync_log)
                await db.commit()
                raise

        return count

    def get_custom_actions(self) -> list[dict[str, str]]:
        return [
            {
                "id": "get_api_details",
                "label": "Connection Details",
                "style": "primary",
            },
            {"id": "reset_cursor", "label": "Reset Sync Cursor", "style": "warning"},
        ]

    async def execute_custom_action(
        self, integration: UserIntegration, action_id: str, **kwargs
    ) -> dict[str, Any]:
        from app.extensions.sdk import code_block, kv_block

        if action_id == "get_api_details":
            api_path = f"/api/v1/integrations/{self.domain}/api/{integration.id}"
            api_url = f"{api_path}"  # relative; the host is the backend base URL
            return {
                "message": "Bridge API is ready. See the Connection Details below.",
                "results": [
                    kv_block(
                        "Connection Details",
                        {
                            "Instance ID": str(integration.id),
                            "Instance Name": integration.instance_name or "(unnamed)",
                            "Domain": self.domain,
                            "API Base Path": api_url,
                            "Status endpoint": f"{api_url}/status",
                            "Sync endpoint": f"{api_url}/sync",
                            "Map endpoint": f"{api_url}/map",
                        },
                    ),
                    code_block(
                        "Example: check status",
                        f"curl http://<backend-host>:8000{api_url}/status",
                        language="bash",
                    ),
                ],
            }

        if action_id == "reset_cursor":
            self.clear_cursor(integration, IntegrationSyncStream.TELEMETRY)
            return {
                "message": "Sync cursor has been reset. The client will pull all historical data on the next sync."
            }

        raise NotImplementedError(f"Action '{action_id}' is not supported.") from None

    # --- Phase 6: clinical-record mutations + bound-* helpers --------------
    #
    # Each resource follows the same shape: POST creates (idempotent on a
    # client-supplied ``id``/``client_request_id`` → ``external_id``), PUT
    # updates, DELETE soft-deletes (or hard-deletes for doctors). Every
    # patient-scoped path resolves ``_bound_patient_id`` first; mutations on
    # an existing row go through a ``_bound_*`` loader that re-verifies the
    # tenant + patient before any side effect, so a cross-patient attempt
    # fails *before* the service call.

    async def _bound_medication(self, db: Any, integration: UserIntegration, medication_id: str):
        """Load a medication scoped to the bound patient (mirrors
        ``_bound_examination``). Soft-deleted rows are excluded."""
        from uuid import UUID

        from sqlalchemy import select

        from app.models.fhir.medication import Medication

        patient_id = self._bound_patient_id(integration)
        try:
            mid = UUID(medication_id)
        except ValueError:
            raise BridgeError(
                400, "validation", f"Invalid medication id: {medication_id}"
            ) from None
        res = await db.execute(
            select(Medication).where(
                Medication.id == mid,
                Medication.tenant_id == integration.tenant_id,
                Medication.patient_id == patient_id,
                Medication.deleted_at.is_(None),
            )
        )
        m = res.scalars().one_or_none()
        if m is None:
            raise BridgeError(404, "not_found", "Medication not found for this patient.")
        return m

    async def _bound_allergy(self, db: Any, integration: UserIntegration, allergy_id: str):
        from uuid import UUID

        from sqlalchemy import select

        from app.models.fhir.allergy import AllergyIntolerance

        patient_id = self._bound_patient_id(integration)
        try:
            aid = UUID(allergy_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid allergy id: {allergy_id}") from None
        res = await db.execute(
            select(AllergyIntolerance).where(
                AllergyIntolerance.id == aid,
                AllergyIntolerance.tenant_id == integration.tenant_id,
                AllergyIntolerance.patient_id == patient_id,
                AllergyIntolerance.deleted_at.is_(None),
            )
        )
        a = res.scalars().one_or_none()
        if a is None:
            raise BridgeError(404, "not_found", "Allergy not found for this patient.")
        return a

    async def _bound_vaccine(self, db: Any, integration: UserIntegration, vaccine_id: str):
        from uuid import UUID

        from sqlalchemy import select

        from app.models.fhir.vaccine import PatientImmunization

        patient_id = self._bound_patient_id(integration)
        try:
            vid = UUID(vaccine_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid vaccine id: {vaccine_id}") from None
        res = await db.execute(
            select(PatientImmunization).where(
                PatientImmunization.id == vid,
                PatientImmunization.tenant_id == integration.tenant_id,
                PatientImmunization.patient_id == patient_id,
                PatientImmunization.deleted_at.is_(None),
            )
        )
        v = res.scalars().one_or_none()
        if v is None:
            raise BridgeError(404, "not_found", "Immunization not found for this patient.")
        return v

    async def _bound_doctor(self, db: Any, integration: UserIntegration, doctor_id: str):
        """Load a tenant-scoped doctor. Doctors aren't patient-scoped — the
        bridge returns/acts on what the owner's role permits within the
        tenant."""
        from uuid import UUID

        from sqlalchemy import select

        from app.models.doctor_model import DoctorModel

        try:
            did = UUID(doctor_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid doctor id: {doctor_id}") from None
        res = await db.execute(
            select(DoctorModel).where(
                DoctorModel.id == did,
                DoctorModel.tenant_id == integration.tenant_id,
            )
        )
        d = res.scalars().one_or_none()
        if d is None:
            raise BridgeError(404, "not_found", "Doctor not found in this tenant.")
        return d

    @staticmethod
    def _medication_to_dict(m: Any) -> dict[str, Any]:
        return {
            "id": str(m.id),
            "status": m.status.value if hasattr(m.status, "value") else m.status,
            "intent": m.intent.value if hasattr(m.intent, "value") else m.intent,
            "code": m.code,
            "start_date": m.start_date.isoformat() if m.start_date else None,
            "end_date": m.end_date.isoformat() if m.end_date else None,
            "dosage": m.dosage,
            "frequency": m.frequency,
            "reason": m.reason,
            "note": m.note,
            "examination_id": str(m.examination_id) if m.examination_id else None,
            "source_integration_id": str(m.source_integration_id)
            if m.source_integration_id
            else None,
            "external_id": m.external_id,
            "created_at": m.created_at.isoformat() if m.created_at else None,
            "updated_at": m.updated_at.isoformat() if m.updated_at else None,
        }

    @staticmethod
    def _allergy_to_dict(a: Any) -> dict[str, Any]:
        return {
            "id": str(a.id),
            "clinical_status": a.clinical_status.value
            if hasattr(a.clinical_status, "value")
            else a.clinical_status,
            "verification_status": a.verification_status,
            "category": a.category.value if hasattr(a.category, "value") else a.category,
            "criticality": a.criticality.value
            if hasattr(a.criticality, "value")
            else a.criticality,
            "code": a.code,
            "onset_date": a.onset_date.isoformat() if a.onset_date else None,
            "resolved_date": a.resolved_date.isoformat() if a.resolved_date else None,
            "last_occurrence": a.last_occurrence.isoformat() if a.last_occurrence else None,
            "note": a.note,
            "reactions": a.reactions,
            "source_integration_id": str(a.source_integration_id)
            if a.source_integration_id
            else None,
            "external_id": a.external_id,
            "created_at": a.created_at.isoformat() if a.created_at else None,
            "updated_at": a.updated_at.isoformat() if a.updated_at else None,
        }

    @staticmethod
    def _vaccine_to_dict(v: Any) -> dict[str, Any]:
        return {
            "id": str(v.id),
            "status": v.status.value if hasattr(v.status, "value") else v.status,
            "vaccine_code": v.vaccine_code,
            "administered_at": v.administered_at.isoformat() if v.administered_at else None,
            "dose_number": v.dose_number,
            "lot_number": v.lot_number,
            "manufacturer": v.manufacturer,
            "location": v.location,
            "note": v.note,
            "examination_id": str(v.examination_id) if v.examination_id else None,
            "source_integration_id": str(v.source_integration_id)
            if v.source_integration_id
            else None,
            "external_id": v.external_id,
            "created_at": v.created_at.isoformat() if v.created_at else None,
            "updated_at": v.updated_at.isoformat() if v.updated_at else None,
        }

    @staticmethod
    def _doctor_to_dict(d: Any) -> dict[str, Any]:
        return {
            "id": str(d.id),
            "name": d.name,
            "specialty_concept_id": str(d.specialty_concept_id) if d.specialty_concept_id else None,
            "specialty": d.specialty,
            "license_number": d.license_number,
            "email": d.email,
            "phone": d.phone,
            "telecom": d.telecom,
            "address": d.address,
            "office_number": d.office_number,
            "office_details": d.office_details,
        }

    async def _create_medication(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """`POST /medications` — add a patient medication. Idempotent on
        ``id``/``client_request_id`` → ``external_id`` (the service enforces
        a partial unique index on ``(source_integration_id, external_id)``)."""
        from app.core.database import AsyncSessionLocal
        from app.schemas.medication import MedicationRecordCreate
        from app.services.clinical.medication_service import add_patient_medication
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        client_id = payload.get("id") or payload.get("client_request_id")
        patient_id = self._bound_patient_id(integration)
        payload["patient_id"] = str(patient_id)
        try:
            data = MedicationRecordCreate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid medication payload.") from e
        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            m = await add_patient_medication(
                db,
                actor,
                data,
                source_integration_id=integration.id,
                external_id=client_id,
            )
        return self._medication_to_dict(m)

    async def _create_dose_event(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """``POST /dose-events`` — record a taken/skipped/snoozed dose.

        Idempotent on ``client_uuid``: a replay returns the row the outbox
        already wrote (200), never a 409. The patient is the instance's bound
        patient — a payload ``patient_id`` cannot widen it. A patient outside
        the principal's reach answers 404 (no existence leak).
        """
        from app.core.database import AsyncSessionLocal
        from app.schemas.dose_event import DoseEventCreate
        from app.services.clinical.dose_event_service import create_dose_event
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        patient_id = self._bound_patient_id(integration)
        payload["patient_id"] = str(patient_id)
        try:
            data = DoseEventCreate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid dose-event payload.") from e
        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            row, _created = await create_dose_event(db, actor, data, source="app")
        return row.to_dict()

    async def _update_medication(
        self, integration: UserIntegration, medication_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.schemas.medication import MedicationRecordUpdate
        from app.services.clinical.medication_service import update_patient_medication
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        try:
            data = MedicationRecordUpdate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid medication payload.") from e
        async with AsyncSessionLocal() as db:
            m = await self._bound_medication(db, integration, medication_id)
            actor = await resolve_integration_actor(db, integration)
            updated = await update_patient_medication(db, m.id, actor, data)
        if updated is None:
            raise BridgeError(404, "not_found", "Medication not found for this patient.")
        return self._medication_to_dict(updated)

    async def _delete_medication(
        self, integration: UserIntegration, medication_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.medication_service import delete_patient_medication
        from app.services.integration.integration_actor import resolve_integration_actor

        async with AsyncSessionLocal() as db:
            m = await self._bound_medication(db, integration, medication_id)
            actor = await resolve_integration_actor(db, integration)
            await delete_patient_medication(db, m.id, actor)
        return {"id": medication_id, "deleted": True, "message": "Medication deleted."}

    async def _create_allergy(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.schemas.allergy import AllergyIntoleranceCreate
        from app.services.clinical.allergy_service import add_patient_allergy
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        client_id = payload.get("id") or payload.get("client_request_id")
        patient_id = self._bound_patient_id(integration)
        payload["patient_id"] = str(patient_id)
        try:
            data = AllergyIntoleranceCreate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid allergy payload.") from e
        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            a = await add_patient_allergy(
                db,
                actor,
                data,
                source_integration_id=integration.id,
                external_id=client_id,
            )
        return self._allergy_to_dict(a)

    async def _update_allergy(
        self, integration: UserIntegration, allergy_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.schemas.allergy import AllergyIntoleranceUpdate
        from app.services.clinical.allergy_service import update_patient_allergy
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        try:
            data = AllergyIntoleranceUpdate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid allergy payload.") from e
        async with AsyncSessionLocal() as db:
            a = await self._bound_allergy(db, integration, allergy_id)
            actor = await resolve_integration_actor(db, integration)
            updated = await update_patient_allergy(db, a.id, actor, data)
        if updated is None:
            raise BridgeError(404, "not_found", "Allergy not found for this patient.")
        return self._allergy_to_dict(updated)

    async def _delete_allergy(
        self, integration: UserIntegration, allergy_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.allergy_service import delete_patient_allergy
        from app.services.integration.integration_actor import resolve_integration_actor

        async with AsyncSessionLocal() as db:
            a = await self._bound_allergy(db, integration, allergy_id)
            actor = await resolve_integration_actor(db, integration)
            await delete_patient_allergy(db, a.id, actor)
        return {"id": allergy_id, "deleted": True, "message": "Allergy deleted."}

    async def _create_vaccine(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.schemas.vaccine import PatientImmunizationCreate
        from app.services.clinical.vaccine_service import add_patient_immunization
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        client_id = payload.get("id") or payload.get("client_request_id")
        patient_id = self._bound_patient_id(integration)
        payload["patient_id"] = str(patient_id)
        try:
            data = PatientImmunizationCreate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid vaccine payload.") from e
        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            v = await add_patient_immunization(
                db,
                actor,
                data,
                source_integration_id=integration.id,
                external_id=client_id,
            )
        return self._vaccine_to_dict(v)

    async def _update_vaccine(
        self, integration: UserIntegration, vaccine_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.schemas.vaccine import PatientImmunizationUpdate
        from app.services.clinical.vaccine_service import update_patient_immunization
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        try:
            data = PatientImmunizationUpdate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid vaccine payload.") from e
        async with AsyncSessionLocal() as db:
            v = await self._bound_vaccine(db, integration, vaccine_id)
            actor = await resolve_integration_actor(db, integration)
            updated = await update_patient_immunization(db, v.id, actor, data)
        if updated is None:
            raise BridgeError(404, "not_found", "Immunization not found for this patient.")
        return self._vaccine_to_dict(updated)

    async def _delete_vaccine(
        self, integration: UserIntegration, vaccine_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.vaccine_service import delete_patient_immunization
        from app.services.integration.integration_actor import resolve_integration_actor

        async with AsyncSessionLocal() as db:
            v = await self._bound_vaccine(db, integration, vaccine_id)
            actor = await resolve_integration_actor(db, integration)
            await delete_patient_immunization(db, v.id, actor)
        return {"id": vaccine_id, "deleted": True, "message": "Immunization deleted."}

    async def _create_clinical_event(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """`POST /clinical-events` — create a clinical event. Returns the
        service's ``to_dict()`` (fully eager-loaded). Idempotent on
        ``id``/``client_request_id`` → ``external_id``."""
        from app.core.database import AsyncSessionLocal
        from app.schemas.clinical_event import ClinicalEventCreate
        from app.services.clinical.clinical_event_service import create_event
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        client_id = payload.get("id") or payload.get("client_request_id")
        patient_id = self._bound_patient_id(integration)
        payload["patient_id"] = str(patient_id)
        try:
            data = ClinicalEventCreate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid clinical event payload.") from e
        async with AsyncSessionLocal() as db:
            actor = await resolve_integration_actor(db, integration)
            result = await create_event(
                db,
                actor,
                data,
                source_integration_id=integration.id,
                external_id=client_id,
            )
        return result

    async def _update_clinical_event(
        self, integration: UserIntegration, event_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.schemas.clinical_event import ClinicalEventUpdate
        from app.services.clinical.clinical_event_service import update_event
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        try:
            data = ClinicalEventUpdate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid clinical event payload.") from e
        async with AsyncSessionLocal() as db:
            await self._bound_clinical_event(db, integration, event_id)
            actor = await resolve_integration_actor(db, integration)
            result = await update_event(db, event_id, actor, data)
        return result

    async def _delete_clinical_event(
        self, integration: UserIntegration, event_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.clinical_event_service import soft_delete_event
        from app.services.integration.integration_actor import resolve_integration_actor

        async with AsyncSessionLocal() as db:
            await self._bound_clinical_event(db, integration, event_id)
            actor = await resolve_integration_actor(db, integration)
            await soft_delete_event(db, event_id, actor)
        return {
            "id": event_id,
            "deleted": True,
            "message": "Clinical event deleted.",
        }

    async def _add_clinical_event_occurrence(
        self, integration: UserIntegration, event_id: str, request: Any
    ) -> dict[str, Any]:
        """`POST /clinical-events/{id}/occurrences` — log a recurrence."""
        from app.core.database import AsyncSessionLocal
        from app.schemas.clinical_event import ClinicalEventOccurrenceCreate
        from app.services.clinical.clinical_event_service import add_occurrence
        from app.services.integration.integration_actor import resolve_integration_actor

        payload = await request.json()
        try:
            data = ClinicalEventOccurrenceCreate(**payload)
        except (TypeError, ValueError) as e:
            raise BridgeError(400, "validation", "Invalid occurrence payload.") from e
        async with AsyncSessionLocal() as db:
            await self._bound_clinical_event(db, integration, event_id)
            actor = await resolve_integration_actor(db, integration)
            result = await add_occurrence(db, event_id, actor, data)
        return result

    async def _create_doctor(self, integration: UserIntegration, request: Any) -> dict[str, Any]:
        """`POST /doctors` — add a tenant-scoped doctor. The service takes
        individual kwargs (no Pydantic schema); the bridge forwards the
        recognized fields from the JSON payload."""
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.doctor_service import create_doctor

        payload = await request.json()
        name = payload.get("name")
        if not name:
            raise BridgeError(400, "validation", "Doctor 'name' is required.")
        async with AsyncSessionLocal() as db:
            d = await create_doctor(
                integration.tenant_id,
                integration.user_id,
                name,
                specialty=payload.get("specialty"),
                license_number=payload.get("license_number"),
                email=payload.get("email"),
                phone=payload.get("phone"),
                telecom=payload.get("telecom"),
                address=payload.get("address"),
                office_number=payload.get("office_number"),
                office_details=payload.get("office_details"),
                user_id=integration.user_id,
                db=db,
            )
        return self._doctor_to_dict(d)

    async def _update_doctor(
        self, integration: UserIntegration, doctor_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.doctor_service import update_doctor

        payload = await request.json()
        allowed = (
            "name",
            "specialty",
            "license_number",
            "email",
            "phone",
            "telecom",
            "address",
            "office_number",
            "office_details",
        )
        kwargs = {k: v for k, v in payload.items() if k in allowed}
        if not kwargs:
            raise BridgeError(400, "validation", "No updatable fields supplied.")
        async with AsyncSessionLocal() as db:
            await self._bound_doctor(db, integration, doctor_id)
            updated = await update_doctor(doctor_id, integration.tenant_id, db, **kwargs)
        if updated is None:
            raise BridgeError(404, "not_found", "Doctor not found in this tenant.")
        return self._doctor_to_dict(updated)

    async def _delete_doctor(
        self, integration: UserIntegration, doctor_id: str, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.clinical.doctor_service import delete_doctor

        async with AsyncSessionLocal() as db:
            await self._bound_doctor(db, integration, doctor_id)
            await delete_doctor(doctor_id, integration.tenant_id, db)
        return {"id": doctor_id, "deleted": True, "message": "Doctor deleted."}

    # --- Phase 7: notification inbox + preferences ------------------------
    #
    # Notifications are addressed to the integration's *owner* (the user who
    # onboarded the connection), NOT to the bound patient — a single user
    # owns multiple patients (their child, an elderly parent), and the inbox
    # is one-per-user. Every handler therefore keys on ``integration.user_id``
    # + ``integration.tenant_id``; ``_bound_patient_id`` is intentionally
    # NOT called here.
    #
    # The fan-out side (emit / push dispatch) is reused unchanged — these
    # handlers are pure readers + mutators on top of the existing services.

    async def _notification_inbox(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """`GET /notifications/inbox` — the bound patient's inbox slice.

        BRG-010: the bridge credential is pinned to one patient, so the inbox
        is forced to that patient; a caller-supplied ``?patient_id=`` is
        ignored (it previously let the credential read any patient the owner
        could see). Optional filters ``?status=``, ``?category=``, ``?source=``,
        ``?limit=`` (default 50), ``?offset=``.
        """
        from app.core.database import AsyncSessionLocal
        from app.services.notifications.notification_service import get_inbox

        qp = request.query_params
        try:
            limit = min(int(qp.get("limit", "50")), 200)
        except (TypeError, ValueError):
            limit = 50
        try:
            offset = max(int(qp.get("offset", "0")), 0)
        except (TypeError, ValueError):
            offset = 0
        patient_id = self._bound_patient_id(integration)
        async with AsyncSessionLocal():
            items, total = await get_inbox(
                integration.user_id,
                integration.tenant_id,
                status=qp.get("status"),
                category=qp.get("category"),
                source=qp.get("source"),
                patient_id=patient_id,
                limit=limit,
                offset=offset,
            )
        return self._read_envelope(
            items, cursor=str(offset + limit) if offset + limit < total else None
        ) | {"total": total}

    async def _notification_unread_count(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.notifications.notification_service import get_unread_count

        async with AsyncSessionLocal():
            count = await get_unread_count(integration.user_id, integration.tenant_id)
        return {"unread_count": count}

    async def _notification_read_all(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.notifications.notification_service import mark_all_read

        async with AsyncSessionLocal():
            n = await mark_all_read(integration.user_id, integration.tenant_id)
        return {"status": "success", "marked_read": n}

    async def _notification_mark(
        self,
        integration: UserIntegration,
        recipient_id: str,
        action: str,
        request: Any,
    ) -> dict[str, Any]:
        """`PATCH /notifications/{recipient_id}/read|dismiss`."""
        from uuid import UUID

        from app.core.database import AsyncSessionLocal
        from app.services.notifications.notification_service import (
            mark_dismissed,
            mark_read,
        )

        try:
            rid = UUID(recipient_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid recipient id: {recipient_id}") from None
        async with AsyncSessionLocal():
            ok = (
                await mark_read(rid, integration.user_id, integration.tenant_id)
                if action == "read"
                else await mark_dismissed(rid, integration.user_id, integration.tenant_id)
            )
        if not ok:
            raise BridgeError(
                404,
                "not_found",
                f"Notification recipient {recipient_id} not found for this user.",
            )
        return {"status": "success"}

    async def _notification_preferences(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.notifications.notification_preferences_service import (
            NotificationPreferencesService,
        )

        async with AsyncSessionLocal() as db:
            svc = NotificationPreferencesService(db)
            items = await svc.get_all(integration.user_id, integration.tenant_id)
        return self._read_envelope(items)

    async def _notification_set_preference(
        self,
        integration: UserIntegration,
        kind_id: str,
        request: Any,
    ) -> dict[str, Any]:
        from app.core.database import AsyncSessionLocal
        from app.services.notifications.notification_preferences_service import (
            NotificationPreferencesService,
        )

        payload = await request.json()
        enabled = payload.get("enabled")
        if enabled is None:
            raise BridgeError(400, "validation", "'enabled' (boolean) is required.")
        async with AsyncSessionLocal() as db:
            svc = NotificationPreferencesService(db)
            meta = await svc.set(
                integration.user_id,
                integration.tenant_id,
                kind_id,
                bool(enabled),
            )
        return {
            "status": "success",
            "kind_id": kind_id,
            "enabled": bool(enabled),
            "label": getattr(meta, "label", None),
            "mutable": getattr(meta, "mutable", None),
        }

    async def _notification_list_triggers(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """`GET /notifications/triggers` — biomarker-threshold rules for the
        bound patient. (Scheduled medication reminders live on the device in
        the mobile app's WorkManager; the server-side rule surface is for
        "alert me when biomarker X crosses Y".)"""
        from app.services.notifications.notification_rule_service import list_rules

        patient_id = self._bound_patient_id(integration)
        qp = request.query_params
        try:
            limit = min(int(qp.get("limit", "100")), 500)
        except (TypeError, ValueError):
            limit = 100
        try:
            offset = max(int(qp.get("offset", "0")), 0)
        except (TypeError, ValueError):
            offset = 0
        rules = await list_rules(
            integration.tenant_id,
            patient_id=patient_id,
            limit=limit,
            offset=offset,
        )
        items = [
            {
                "id": str(r.id),
                "rule_type": r.rule_type,
                "biomarker_id": str(r.biomarker_id) if r.biomarker_id else None,
                "operator": r.operator,
                "value": r.value,
                "severity": r.severity,
                "enabled": r.enabled,
                "cooldown_minutes": r.cooldown_minutes,
                "title_template": r.title_template,
                "body_template": r.body_template,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rules
        ]
        return self._read_envelope(items)

    async def _notification_create_trigger(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        from app.services.notifications.notification_rule_service import create_rule

        patient_id = self._bound_patient_id(integration)
        payload = await request.json()
        payload["patient_id"] = str(patient_id)
        if not payload.get("rule_type"):
            raise BridgeError(400, "validation", "'rule_type' is required.")
        rule = await create_rule(payload, integration.tenant_id)
        if rule is None:
            raise BridgeError(400, "validation", "Could not create trigger (invalid payload).")
        return {
            "id": str(rule.id),
            "rule_type": rule.rule_type,
            "biomarker_id": str(rule.biomarker_id) if rule.biomarker_id else None,
            "operator": rule.operator,
            "value": rule.value,
            "enabled": rule.enabled,
        }

    async def _notification_delete_trigger(
        self, integration: UserIntegration, trigger_id: str, request: Any
    ) -> dict[str, Any]:
        from uuid import UUID

        from app.services.notifications.notification_rule_service import delete_rule

        try:
            tid = UUID(trigger_id)
        except ValueError:
            raise BridgeError(400, "validation", f"Invalid trigger id: {trigger_id}") from None
        ok = await delete_rule(tid, integration.tenant_id)
        if not ok:
            raise BridgeError(
                404,
                "not_found",
                f"Trigger {trigger_id} not found in this tenant.",
            )
        return {"id": trigger_id, "deleted": True, "message": "Trigger deleted."}

    # --- Phase 8: native push device registration -------------------------

    @staticmethod
    def _validate_push_endpoint(platform: str, endpoint_url: str) -> None:
        """Reject a malformed or dangerous registration target (no SSRF surface).

        UnifiedPush is an HTTPS URL the device controls; FCM is an opaque
        registration token. Both are length-capped so a registration cannot
        smuggle a huge payload into the column.
        """
        if platform == "unifiedpush":
            parsed = urlparse(endpoint_url)
            if parsed.scheme != "https" or not parsed.hostname:
                raise BridgeError(
                    400,
                    "validation",
                    "endpoint_url must be an https URL for the unifiedpush platform.",
                )
            if len(endpoint_url) > 2048:
                raise BridgeError(400, "validation", "endpoint_url is too long (2048 char cap).")
        else:
            if len(endpoint_url) > 4096:
                raise BridgeError(
                    400, "validation", "FCM registration token is too long (4096 char cap)."
                )

    async def _register_push_device(self, integration: UserIntegration, request: Any) -> Any:
        """`POST /notifications/register-device` — challenge-gated registration.

        A caller-supplied ``endpoint_url`` on the bridge credential could let a
        leaked secret redirect the owner's notifications, so the endpoint is
        not trusted on registration alone. The row is stored **pending**,
        bound to this integration, with a one-time random ``challenge_id``; the
        server pushes ``{"type":"endpoint_challenge","challenge":<id>}`` (no
        PHI) to that endpoint and answers ``202 {pending, challenge_id}``. The
        endpoint becomes a delivery target only after the caller proves it
        received the challenge via ``POST /notifications/confirm-device``.
        Re-registering an **already-confirmed** endpoint with the same device
        id and the same endpoint URL is a capability heartbeat: it refreshes
        ``last_seen_at`` / ``reminders_enabled`` / ``timezone`` and returns
        ``200 {confirmed: true}`` without a challenge. A changed endpoint URL
        (a new endpoint) and a pending target still take the challenge path.
        See ``mobile_push_service.register_device``.
        """
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.notification import MobilePushTarget
        from app.services.notifications.mobile_push_service import (
            register_device,
            send_fcm,
            send_unifiedpush,
        )

        payload = await request.json()
        device_id = (payload.get("device_id") or "").strip()
        platform = (payload.get("platform") or "").strip().lower()
        endpoint_url = (payload.get("endpoint_url") or "").strip()
        if not device_id:
            raise BridgeError(400, "validation", "'device_id' is required.")
        if len(device_id) > 255:
            raise BridgeError(400, "validation", "'device_id' is too long (255 char cap).")
        if platform not in ("unifiedpush", "fcm"):
            raise BridgeError(400, "validation", "'platform' is required ('unifiedpush' or 'fcm').")
        if not endpoint_url:
            raise BridgeError(400, "validation", "'endpoint_url' is required.")
        self._validate_push_endpoint(platform, endpoint_url)
        reminders_enabled = payload.get("reminders_enabled", False)
        if reminders_enabled is None:
            reminders_enabled = False
        if not isinstance(reminders_enabled, bool):
            raise BridgeError(400, "validation", "'reminders_enabled' must be a boolean.")

        # Additive timezone contract: the app reports the IANA zone it
        # schedules in, so the server resolves the same wall clock. An
        # unknown zone is a typed 400, never stored as-is.
        from app.core.timezones import valid_timezone

        raw_timezone = payload.get("timezone")
        timezone = None
        if raw_timezone is not None:
            if not isinstance(raw_timezone, str):
                raise BridgeError(400, "validation", "'timezone' must be an IANA zone name.")
            timezone = valid_timezone(raw_timezone)
            if timezone is None:
                raise BridgeError(400, "validation", "'timezone' is not a known IANA zone.")

        challenge = secrets.token_urlsafe(32)
        async with AsyncSessionLocal() as db:
            existing = (
                await db.execute(
                    select(MobilePushTarget).where(
                        MobilePushTarget.user_id == integration.user_id,
                        MobilePushTarget.device_id == device_id,
                        MobilePushTarget.tenant_id == integration.tenant_id,
                    )
                )
            ).scalar_one_or_none()
            # Heartbeat: a confirmed target re-registering the exact same
            # endpoint refreshes its capabilities without a new challenge.
            # Any endpoint change (or a pending row) stays challenge-gated —
            # a leaked credential must never make a new URL trusted.
            is_heartbeat = (
                existing is not None
                and existing.is_active is True
                and existing.challenge_id is None
                and existing.endpoint_url == endpoint_url
            )
            target = await register_device(
                db,
                user_id=integration.user_id,
                tenant_id=integration.tenant_id,
                integration_id=integration.id,
                device_id=device_id,
                platform=platform,
                endpoint_url=endpoint_url,
                challenge_id=None if is_heartbeat else challenge,
                encryption_pubkey=payload.get("encryption_pubkey"),
                app_version=(payload.get("app_version") or None),
                user_agent=(payload.get("user_agent") or None),
                reminders_enabled=reminders_enabled,
                timezone=timezone,
            )

        if is_heartbeat:
            return JSONResponse(
                status_code=200,
                content={
                    "confirmed": True,
                    "pending": False,
                    "device_id": target.device_id,
                    "platform": target.platform,
                },
            )

        # Deliver the one-time challenge to the endpoint (reuses the same
        # sender the notification fan-out uses). Best-effort: a transient
        # sender failure leaves the row pending and the client can re-register.
        challenge_payload = {"type": "endpoint_challenge", "challenge": challenge}
        try:
            if target.platform == "unifiedpush":
                await send_unifiedpush(target, challenge_payload)
            else:
                await send_fcm(target, challenge_payload)
        except Exception as e:  # never fail registration on a push error
            logger.warning("Push challenge delivery to device %s failed: %s", target.device_id, e)

        return JSONResponse(
            status_code=202,
            content={"pending": True, "challenge_id": challenge},
        )

    async def _confirm_push_device(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """`POST /notifications/confirm-device` — activate a pending endpoint.

        Body ``{challenge_id}``. The challenge is single-use and scoped to this
        integration: an endpoint registered by another instance, a replay, or a
        random value answers ``409 challenge_invalid``. A match clears the
        challenge and marks the row active so the notification fan-out can
        reach it.
        """
        from sqlalchemy import update

        from app.core.database import AsyncSessionLocal
        from app.models.notification import MobilePushTarget

        payload = await request.json()
        challenge = (payload.get("challenge_id") or "").strip()
        if not challenge:
            raise BridgeError(400, "validation", "'challenge_id' is required.")

        now = datetime.datetime.now(datetime.UTC)
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                update(MobilePushTarget)
                .where(
                    MobilePushTarget.tenant_id == integration.tenant_id,
                    MobilePushTarget.integration_id == integration.id,
                    MobilePushTarget.challenge_id == challenge,
                )
                .values(
                    is_active=True,
                    challenge_id=None,
                    last_seen_at=now,
                    updated_at=now,
                )
                .returning(
                    MobilePushTarget.id,
                    MobilePushTarget.device_id,
                    MobilePushTarget.platform,
                )
            )
            row = res.first()
            if row is None:
                await db.rollback()
                raise BridgeError(
                    409,
                    "challenge_invalid",
                    "Unknown or already-used endpoint challenge.",
                )
            await db.commit()
        return {
            "confirmed": True,
            "device_id": row.device_id,
            "platform": row.platform,
        }

    async def _unregister_push_device(
        self, integration: UserIntegration, device_id: str, request: Any
    ) -> dict[str, Any]:
        """`DELETE /notifications/register-device/{device_id}` — soft-deactivate
        a device (sign-out / lost-device). Hard-delete is not exposed; the row
        is retained so a re-registration of the same device id is detected."""
        from app.core.database import AsyncSessionLocal
        from app.services.notifications.mobile_push_service import unregister_device

        async with AsyncSessionLocal() as db:
            ok = await unregister_device(
                db,
                user_id=integration.user_id,
                device_id=device_id,
            )
        if not ok:
            raise BridgeError(
                404,
                "not_found",
                f"Device '{device_id}' not found for this user (or already inactive).",
            )
        return {
            "device_id": device_id,
            "deleted": True,
            "message": "Device unregistered.",
        }

    async def _list_push_devices(
        self, integration: UserIntegration, request: Any
    ) -> dict[str, Any]:
        """`GET /devices` — the 'Where am I signed in' list. Endpoint URLs
        are masked (the dispatch task reads the raw column; the bridge never
        echoes a usable credential back)."""
        from app.core.database import AsyncSessionLocal
        from app.services.notifications.mobile_push_service import list_devices

        async with AsyncSessionLocal() as db:
            targets = await list_devices(db, user_id=integration.user_id, include_inactive=False)
        return self._read_envelope([t.to_dict() for t in targets])
