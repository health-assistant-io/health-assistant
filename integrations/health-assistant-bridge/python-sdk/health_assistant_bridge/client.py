import base64
import logging
import random
import time
from typing import Iterator, List, Optional
from urllib.parse import urlencode

import requests

from . import __version__
from .generated_models import (
    Allergy,
    DoseEventCreateRequest,
    AllergyCreateRequest,
    AllergyUpdateRequest,
    BiomarkerSummary,
    BridgeStatus,
    CatalogResponse,
    CGMResponse,
    ChangesResponse,
    ChatTurnRequest,
    ChatTurnResult,
    ClinicalEventCreateRequest,
    ClinicalEventDetail,
    ClinicalEventOccurrenceRequest,
    ClinicalEventSummary,
    ClinicalEventUpdateRequest,
    DeleteResult,
    DeviceConfirmRequest,
    DeviceConfirmResult,
    DeviceDeleteResult,
    DeviceRegistrationPending,
    DeviceRegistrationRequest,
    Doctor,
    DoctorCreateRequest,
    DoctorUpdateRequest,
    DocumentExtractionStatus,
    DocumentSummary,
    DocumentText,
    DocumentUpdateRequest,
    DocumentUploadRequest,
    DocumentUploadResult,
    ExamExtractionStatus,
    ExaminationCreate,
    ExaminationCreated,
    ExaminationDetail,
    ExaminationSummary,
    ExaminationUpdateRequest,
    ExtractionJob,
    ExtractionLogEntry,
    GrantSummary,
    InboxResponse,
    MapRequest,
    MapResponse,
    Medication,
    MedicationDoseEvent,
    MedicationCreateRequest,
    MedicationUpdateRequest,
    MessagesResponse,
    MetricMappingRequest,
    MobilePushTarget,
    NotificationKind,
    NotificationTrigger,
    ObservationPoint,
    PreferenceToggleRequest,
    PreferenceToggleResult,
    ReadAllResult,
    ReadEnvelope,
    ResolveTaskRequest,
    ResumeRequest,
    ResolveTaskResult,
    SearchRequest,
    SearchResponse,
    SessionListResponse,
    SessionRenameRequest,
    SessionRenameResult,
    ShareLinkCreated,
    ShareLinkCreateRequest,
    ShareLinkSummary,
    StatusAck,
    SuccessAck,
    SummaryRequest,
    SummaryResponse,
    SyncRequest,
    SyncResponse,
    TimelineItem,
    TimelineRequest,
    TranscribeRequest,
    TranscriptionResult,
    TriggerCreateRequest,
    TriggerCreateResult,
    UnreadCount,
    Vaccine,
    VaccineCreateRequest,
    VaccineUpdateRequest,
)
from .signing import sign_request

logger = logging.getLogger(__name__)

# Single default timeout for all calls (30s) — protects against a stalled
# backend hanging the client forever. Override per-call via the ``timeout``
# kwarg (each method forwards ``**kwargs`` to ``requests``).
DEFAULT_TIMEOUT = 30.0
# Simple bounded retry on transient network/5xx errors (3 attempts, full-jitter
# backoff capped at 8s) so a flaky network doesn't surface a single-shot
# failure. Parity with the async client + the TS client.
DEFAULT_MAX_RETRIES = 3
_BACKOFF_CEILING = 8.0
# Statuses worth retrying (rate-limit + the transient server errors).
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class HealthAssistantBridgeClient:
    """Synchronous client for the Health Assistant Universal Bridge integration.

    Every route in ``bridge-api.schema.json`` has exactly one method here
    (writes included); list routes return ``ReadEnvelope[T]`` and single reads
    return their typed component. All methods share the one ``_request()``
    transport, so signing, retry and timeout behaviour cannot diverge per path.

    Args:
        base_url: Backend base URL (no trailing slash), e.g. ``https://ha.example``.
        integration_id: The bridge instance UUID (part of the API URL).
        api_secret: Optional HMAC secret. When set, requests are signed
            (``X-Api-Signature`` + ``X-Api-Timestamp``), including
            ``GET /status`` — which then returns the full discovery
            payload instead of the minimal unsigned probe.
        timeout: Per-request timeout in seconds (default 30).
        max_retries: Max attempts on network/5xx errors (default 3, full-jitter
            backoff). Set to ``1`` to disable retry.
    """

    def __init__(
        self,
        base_url: str,
        integration_id: str,
        *,
        api_secret: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.integration_id = integration_id
        self.api_secret = api_secret
        self.timeout = timeout
        self.max_retries = max(1, max_retries)

    @property
    def api_url(self) -> str:
        return f"{self.base_url}/api/v1/integrations/health_assistant_bridge/api/{self.integration_id}"

    # --- discovery / ingest ------------------------------------------------

    def get_status(self, **kwargs) -> BridgeStatus:
        """Check the connection status and retrieve the current sync cursor.

        Two-tier like the wire contract: signed when an ``api_secret`` is
        set (the server then returns the full discovery payload — cursor,
        SDK versions, server version, feature flags); unsigned it is the
        minimal ``{status, server_time}`` liveness probe.
        """
        status_obj = BridgeStatus.model_validate(
            self._json_request("GET", "/status", **kwargs)
        )
        if status_obj.latest_sdks and status_obj.latest_sdks.get("python"):
            latest = status_obj.latest_sdks["python"]
            if latest != __version__:
                import warnings

                warnings.warn(
                    f"You are using SDK version {__version__}, but the latest "
                    f"available is {latest}. Please consider updating."
                )
        return status_obj

    def get_catalog(self, **kwargs) -> CatalogResponse:
        """Fetch the signed official catalog + device catalog + bound overlay.

        Clients must treat a 404 (``feature_disabled`` on an older server or
        with ``BRIDGE_CATALOG_ENABLED=false``) as "unreported" and fall back to
        their bundled device catalog. Unknown response fields are ignored by
        the generated models.
        """
        return CatalogResponse.model_validate(
            self._json_request("GET", "/catalog", **kwargs)
        )

    def request_mapping(
        self, metrics: List[MetricMappingRequest], **kwargs
    ) -> MapResponse:
        """Ask the Health Assistant AI to map unrecognized metrics."""
        payload = MapRequest(unmapped_metrics=metrics)
        return MapResponse.model_validate(
            self._json_request("POST", "/map", body=self._body(payload), **kwargs)
        )

    def sync_data(self, payload: SyncRequest, **kwargs) -> SyncResponse:
        """Push data into the Health Assistant platform."""
        return SyncResponse.model_validate(
            self._json_request("POST", "/sync", body=self._body(payload), **kwargs)
        )

    def get_changes(
        self,
        limit: Optional[int] = None,
        since: Optional[str] = None,
        types: Optional[str] = None,
        **kwargs,
    ) -> ChangesResponse:
        """Read the unified incremental-sync delta."""
        return ChangesResponse.model_validate(
            self._json_request(
                "GET",
                "/changes",
                params={"limit": limit, "since": since, "types": types},
                **kwargs,
            )
        )

    # --- observations / biomarkers ----------------------------------------

    def read_observations(
        self,
        biomarker: Optional[str] = None,
        limit: Optional[int] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        **kwargs,
    ) -> ReadEnvelope[ObservationPoint]:
        """List observations, newest first."""
        return self._envelope(
            ObservationPoint,
            self._json_request(
                "GET",
                "/observations",
                params={
                    "biomarker": biomarker,
                    "limit": limit,
                    "since": since,
                    "until": until,
                },
                **kwargs,
            ),
        )

    def read_observations_latest(
        self, limit: Optional[int] = None, **kwargs
    ) -> ReadEnvelope[ObservationPoint]:
        """Read the latest observation per biomarker."""
        return self._envelope(
            ObservationPoint,
            self._json_request(
                "GET", "/observations/latest", params={"limit": limit}, **kwargs
            ),
        )

    def read_biomarkers(
        self, limit: Optional[int] = None, **kwargs
    ) -> ReadEnvelope[BiomarkerSummary]:
        """List biomarkers with their summary counts."""
        return self._envelope(
            BiomarkerSummary,
            self._json_request(
                "GET", "/biomarkers", params={"limit": limit}, **kwargs
            ),
        )

    def get_cgm_analytics(
        self,
        days: Optional[int] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        biomarker_code: Optional[str] = None,
        timezone: Optional[str] = None,
        very_low: Optional[float] = None,
        low: Optional[float] = None,
        high: Optional[float] = None,
        very_high: Optional[float] = None,
        **kwargs,
    ) -> CGMResponse:
        """Read stored glucose CGM summary analytics for the bound patient.

        A 404 (``feature_disabled``) or absent ``surface_flags.cgm_analytics``
        means the server does not expose analytics; callers keep their raw
        glucose curve. Unknown response fields are ignored.
        """
        return CGMResponse.model_validate(
            self._json_request(
                "GET",
                "/analytics/cgm",
                params={
                    "days": days,
                    "start_date": start_date,
                    "end_date": end_date,
                    "biomarker_code": biomarker_code,
                    "timezone": timezone,
                    "very_low": very_low,
                    "low": low,
                    "high": high,
                    "very_high": very_high,
                },
                **kwargs,
            )
        )

    # --- clinical reads ----------------------------------------------------

    def read_medications(
        self, limit: Optional[int] = None, **kwargs
    ) -> ReadEnvelope[Medication]:
        """List medications."""
        return self._envelope(
            Medication,
            self._json_request(
                "GET", "/medications", params={"limit": limit}, **kwargs
            ),
        )

    def read_allergies(
        self, active: Optional[bool] = None, limit: Optional[int] = None, **kwargs
    ) -> ReadEnvelope[Allergy]:
        """List allergies."""
        return self._envelope(
            Allergy,
            self._json_request(
                "GET", "/allergies", params={"active": active, "limit": limit}, **kwargs
            ),
        )

    def read_vaccines(
        self, limit: Optional[int] = None, **kwargs
    ) -> ReadEnvelope[Vaccine]:
        """List immunizations."""
        return self._envelope(
            Vaccine,
            self._json_request(
                "GET", "/vaccines", params={"limit": limit}, **kwargs
            ),
        )

    def read_clinical_events(
        self,
        limit: Optional[int] = None,
        status: Optional[str] = None,
        **kwargs,
    ) -> ReadEnvelope[ClinicalEventSummary]:
        """List clinical events."""
        return self._envelope(
            ClinicalEventSummary,
            self._json_request(
                "GET",
                "/clinical-events",
                params={"limit": limit, "status": status},
                **kwargs,
            ),
        )

    def read_clinical_event(self, event_id: str, **kwargs) -> ClinicalEventDetail:
        """Read one clinical event."""
        return ClinicalEventDetail.model_validate(
            self._json_request("GET", f"/clinical-events/{event_id}", **kwargs)
        )

    def read_doctors(
        self, limit: Optional[int] = None, **kwargs
    ) -> ReadEnvelope[Doctor]:
        """List doctors."""
        return self._envelope(
            Doctor,
            self._json_request("GET", "/doctors", params={"limit": limit}, **kwargs),
        )

    # --- clinical writes ---------------------------------------------------

    def read_doses(
        self,
        patient_id: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        limit: Optional[int] = None,
        **kwargs,
    ) -> ReadEnvelope[MedicationDoseEvent]:
        """List medication dose events."""
        return self._envelope(
            MedicationDoseEvent,
            self._json_request(
                "GET",
                "/doses",
                params={
                    "patient_id": patient_id,
                    "since": since,
                    "until": until,
                    "limit": limit,
                },
                **kwargs,
            ),
        )

    def create_dose_event(
        self, request: DoseEventCreateRequest, **kwargs
    ) -> MedicationDoseEvent:
        """Record a dose. A duplicate client_uuid returns the existing row."""
        return MedicationDoseEvent.model_validate(
            self._json_request(
                "POST", "/dose-events", body=self._body(request), **kwargs
            )
        )

    def create_medication(
        self, request: MedicationCreateRequest, **kwargs
    ) -> Medication:
        """Create a medication."""
        return Medication.model_validate(
            self._json_request(
                "POST", "/medications", body=self._body(request), **kwargs
            )
        )

    def update_medication(
        self, medication_id: str, request: MedicationUpdateRequest, **kwargs
    ) -> Medication:
        """Update a medication."""
        return Medication.model_validate(
            self._json_request(
                "PUT",
                f"/medications/{medication_id}",
                body=self._body(request),
                **kwargs,
            )
        )

    def delete_medication(self, medication_id: str, **kwargs) -> DeleteResult:
        """Delete a medication."""
        return DeleteResult.model_validate(
            self._json_request(
                "DELETE", f"/medications/{medication_id}", body=b"", **kwargs
            )
        )

    def create_allergy(self, request: AllergyCreateRequest, **kwargs) -> Allergy:
        """Create an allergy."""
        return Allergy.model_validate(
            self._json_request("POST", "/allergies", body=self._body(request), **kwargs)
        )

    def update_allergy(
        self, allergy_id: str, request: AllergyUpdateRequest, **kwargs
    ) -> Allergy:
        """Update an allergy."""
        return Allergy.model_validate(
            self._json_request(
                "PUT", f"/allergies/{allergy_id}", body=self._body(request), **kwargs
            )
        )

    def delete_allergy(self, allergy_id: str, **kwargs) -> DeleteResult:
        """Delete an allergy."""
        return DeleteResult.model_validate(
            self._json_request("DELETE", f"/allergies/{allergy_id}", body=b"", **kwargs)
        )

    def create_vaccine(
        self, request: VaccineCreateRequest, **kwargs
    ) -> Vaccine:
        """Create an immunization."""
        return Vaccine.model_validate(
            self._json_request("POST", "/vaccines", body=self._body(request), **kwargs)
        )

    def update_vaccine(
        self, vaccine_id: str, request: VaccineUpdateRequest, **kwargs
    ) -> Vaccine:
        """Update an immunization."""
        return Vaccine.model_validate(
            self._json_request(
                "PUT", f"/vaccines/{vaccine_id}", body=self._body(request), **kwargs
            )
        )

    def delete_vaccine(self, vaccine_id: str, **kwargs) -> DeleteResult:
        """Delete an immunization."""
        return DeleteResult.model_validate(
            self._json_request("DELETE", f"/vaccines/{vaccine_id}", body=b"", **kwargs)
        )

    def create_clinical_event(
        self, request: ClinicalEventCreateRequest, **kwargs
    ) -> ClinicalEventDetail:
        """Create a clinical event."""
        return ClinicalEventDetail.model_validate(
            self._json_request(
                "POST", "/clinical-events", body=self._body(request), **kwargs
            )
        )

    def update_clinical_event(
        self, event_id: str, request: ClinicalEventUpdateRequest, **kwargs
    ) -> ClinicalEventDetail:
        """Update a clinical event."""
        return ClinicalEventDetail.model_validate(
            self._json_request(
                "PUT",
                f"/clinical-events/{event_id}",
                body=self._body(request),
                **kwargs,
            )
        )

    def delete_clinical_event(self, event_id: str, **kwargs) -> DeleteResult:
        """Delete a clinical event."""
        return DeleteResult.model_validate(
            self._json_request(
                "DELETE", f"/clinical-events/{event_id}", body=b"", **kwargs
            )
        )

    def add_clinical_event_occurrence(
        self, event_id: str, request: ClinicalEventOccurrenceRequest, **kwargs
    ) -> ClinicalEventDetail:
        """Append an occurrence to a clinical event."""
        return ClinicalEventDetail.model_validate(
            self._json_request(
                "POST",
                f"/clinical-events/{event_id}/occurrences",
                body=self._body(request),
                **kwargs,
            )
        )

    def create_doctor(self, request: DoctorCreateRequest, **kwargs) -> Doctor:
        """Create a doctor."""
        return Doctor.model_validate(
            self._json_request("POST", "/doctors", body=self._body(request), **kwargs)
        )

    def update_doctor(
        self, doctor_id: str, request: DoctorUpdateRequest, **kwargs
    ) -> Doctor:
        """Update a doctor."""
        return Doctor.model_validate(
            self._json_request(
                "PUT", f"/doctors/{doctor_id}", body=self._body(request), **kwargs
            )
        )

    def delete_doctor(self, doctor_id: str, **kwargs) -> DeleteResult:
        """Delete a doctor."""
        return DeleteResult.model_validate(
            self._json_request("DELETE", f"/doctors/{doctor_id}", body=b"", **kwargs)
        )

    # --- examinations ------------------------------------------------------

    def list_examinations(
        self, limit: Optional[int] = None, **kwargs
    ) -> ReadEnvelope[ExaminationSummary]:
        """List examinations."""
        return self._envelope(
            ExaminationSummary,
            self._json_request(
                "GET", "/examinations", params={"limit": limit}, **kwargs
            ),
        )

    def create_examination(
        self, request: ExaminationCreate, **kwargs
    ) -> ExaminationCreated:
        """Create an examination."""
        return ExaminationCreated.model_validate(
            self._json_request(
                "POST", "/examinations", body=self._body(request), **kwargs
            )
        )

    def read_examination(self, exam_id: str, **kwargs) -> ExaminationDetail:
        """Read one examination."""
        return ExaminationDetail.model_validate(
            self._json_request("GET", f"/examinations/{exam_id}", **kwargs)
        )

    def update_examination(
        self, exam_id: str, request: ExaminationUpdateRequest, **kwargs
    ) -> ExaminationDetail:
        """Edit an examination's notes or date."""
        return ExaminationDetail.model_validate(
            self._json_request(
                "PUT", f"/examinations/{exam_id}", body=self._body(request), **kwargs
            )
        )

    def delete_examination(self, exam_id: str, **kwargs) -> DeleteResult:
        """Delete an examination."""
        return DeleteResult.model_validate(
            self._json_request(
                "DELETE", f"/examinations/{exam_id}", body=b"", **kwargs
            )
        )

    def upload_examination_document(
        self, exam_id: str, request: DocumentUploadRequest, **kwargs
    ) -> DocumentUploadResult:
        """Upload a document to an examination."""
        return DocumentUploadResult.model_validate(
            self._json_request(
                "POST",
                f"/examinations/{exam_id}/documents",
                body=self._body(request),
                **kwargs,
            )
        )

    def list_examination_documents(
        self, exam_id: str, **kwargs
    ) -> ReadEnvelope[DocumentSummary]:
        """List an examination's documents."""
        return self._envelope(
            DocumentSummary,
            self._json_request("GET", f"/examinations/{exam_id}/documents", **kwargs),
        )

    def list_examination_logs(
        self, exam_id: str, **kwargs
    ) -> List[ExtractionLogEntry]:
        """Read an examination's extraction log entries."""
        payload = self._json_request("GET", f"/examinations/{exam_id}/logs", **kwargs)
        return [ExtractionLogEntry.model_validate(entry) for entry in payload]

    def get_examination_status(
        self, exam_id: str, **kwargs
    ) -> ExamExtractionStatus:
        """Read an examination's extraction status."""
        return ExamExtractionStatus.model_validate(
            self._json_request("GET", f"/examinations/{exam_id}/status", **kwargs)
        )

    # --- documents ---------------------------------------------------------

    def list_documents(
        self,
        examination_id: Optional[str] = None,
        limit: Optional[int] = None,
        **kwargs,
    ) -> ReadEnvelope[DocumentSummary]:
        """List documents across examinations."""
        return self._envelope(
            DocumentSummary,
            self._json_request(
                "GET",
                "/documents",
                params={"examination_id": examination_id, "limit": limit},
                **kwargs,
            ),
        )

    def read_document(self, doc_id: str, **kwargs) -> DocumentSummary:
        """Read one document summary."""
        return DocumentSummary.model_validate(
            self._json_request("GET", f"/documents/{doc_id}", **kwargs)
        )

    def create_document(
        self, request: DocumentUploadRequest, **kwargs
    ) -> DocumentUploadResult:
        """Upload a standalone document (not attached to an examination)."""
        return DocumentUploadResult.model_validate(
            self._json_request("POST", "/documents", body=self._body(request), **kwargs)
        )

    def update_document(
        self, doc_id: str, request: DocumentUpdateRequest, **kwargs
    ) -> DocumentSummary:
        """Correct a document's metadata."""
        return DocumentSummary.model_validate(
            self._json_request(
                "PATCH", f"/documents/{doc_id}", body=self._body(request), **kwargs
            )
        )

    def search_records(
        self,
        q: Optional[str] = None,
        types: Optional[str] = None,
        limit: Optional[int] = None,
        **kwargs,
    ) -> SearchResponse:
        """Cross-entity search over the bound patient's records (min 3 chars)."""
        body = SearchRequest(q=q or "", types=types, limit=limit)
        return SearchResponse.model_validate(
            self._json_request("POST", "/search", body=self._body(body), **kwargs)
        )

    def read_timeline(
        self,
        cursor: Optional[str] = None,
        type: Optional[str] = None,
        from_: Optional[str] = None,
        to: Optional[str] = None,
        limit: Optional[int] = None,
        **kwargs,
    ) -> ReadEnvelope[TimelineItem]:
        """Read the merged, newest-first patient timeline (opaque cursor).

        The filters travel in the signed body so access logs never record care
        dates or the cursor's embedded record id.
        """
        body = TimelineRequest(
            cursor=cursor, type=type, from_=from_, to=to, limit=limit
        )
        return self._envelope(
            TimelineItem,
            self._json_request("POST", "/timeline", body=self._body(body), **kwargs),
        )

    def list_grants(self, **kwargs) -> ReadEnvelope[GrantSummary]:
        """List the bound patient's outbound access grants."""
        return self._envelope(
            GrantSummary,
            self._json_request("GET", "/grants", **kwargs),
        )

    def revoke_grant(self, grant_id: str, **kwargs) -> GrantSummary:
        """Revoke one of the bound patient's access grants (idempotent)."""
        return GrantSummary.model_validate(
            self._json_request("DELETE", f"/grants/{grant_id}", body=b"", **kwargs)
        )

    def read_summary(self, request: SummaryRequest, **kwargs) -> SummaryResponse:
        """Render the deterministic visit summary (signed body parameters)."""
        return SummaryResponse.model_validate(
            self._json_request("POST", "/summary", body=self._body(request), **kwargs)
        )

    def list_share_links(self, **kwargs) -> ReadEnvelope[ShareLinkSummary]:
        """List the bound patient's share links (never tokens)."""
        return self._envelope(
            ShareLinkSummary,
            self._json_request("GET", "/share-links", **kwargs),
        )

    def create_share_link(
        self, request: ShareLinkCreateRequest, **kwargs
    ) -> ShareLinkCreated:
        """Create a frozen share link (passcode returned once)."""
        return ShareLinkCreated.model_validate(
            self._json_request(
                "POST", "/share-links", body=self._body(request), **kwargs
            )
        )

    def revoke_share_link(self, link_id: str, **kwargs) -> ShareLinkSummary:
        """Revoke one of the bound patient's share links."""
        return ShareLinkSummary.model_validate(
            self._json_request(
                "DELETE", f"/share-links/{link_id}", body=b"", **kwargs
            )
        )

    def get_document_content(self, doc_id: str, **kwargs) -> bytes:
        """Download the stored file bytes."""
        return self._request_bytes("GET", f"/documents/{doc_id}/content", **kwargs)

    def get_document_preview(
        self, doc_id: str, page: Optional[int] = None, **kwargs
    ) -> bytes:
        """Download a rendered page preview."""
        return self._request_bytes(
            "GET", f"/documents/{doc_id}/preview", params={"page": page}, **kwargs
        )

    def get_document_text(self, doc_id: str, **kwargs) -> DocumentText:
        """Read a document's extracted text."""
        return DocumentText.model_validate(
            self._json_request("GET", f"/documents/{doc_id}/text", **kwargs)
        )

    def get_extraction_status(
        self, doc_id: str, **kwargs
    ) -> DocumentExtractionStatus:
        """Read a document's extraction status."""
        return DocumentExtractionStatus.model_validate(
            self._json_request("GET", f"/documents/{doc_id}/extract/status", **kwargs)
        )

    def trigger_extraction(self, doc_id: str, **kwargs) -> ExtractionJob:
        """Start document extraction."""
        return ExtractionJob.model_validate(
            self._json_request(
                "POST", f"/documents/{doc_id}/extract", body=b"", **kwargs
            )
        )

    def delete_document(self, doc_id: str, **kwargs) -> DeleteResult:
        """Delete a document."""
        return DeleteResult.model_validate(
            self._json_request("DELETE", f"/documents/{doc_id}", body=b"", **kwargs)
        )

    # --- AI ----------------------------------------------------------------

    def list_sessions(self, **kwargs) -> SessionListResponse:
        """List chat sessions."""
        return SessionListResponse.model_validate(
            self._json_request("GET", "/ai/sessions", **kwargs)
        )

    def get_messages(
        self, session_id: str, limit: Optional[int] = None, **kwargs
    ) -> MessagesResponse:
        """Read a session's messages, newest first."""
        return MessagesResponse.model_validate(
            self._json_request(
                "GET",
                f"/ai/sessions/{session_id}/messages",
                params={"limit": limit},
                **kwargs,
            )
        )

    def rename_session(
        self, session_id: str, title: str, **kwargs
    ) -> SessionRenameResult:
        """Rename a chat session."""
        request = SessionRenameRequest(title=title)
        return SessionRenameResult.model_validate(
            self._json_request(
                "PATCH",
                f"/ai/sessions/{session_id}",
                body=self._body(request),
                **kwargs,
            )
        )

    def delete_session(self, session_id: str, **kwargs) -> SuccessAck:
        """Delete a chat session."""
        return SuccessAck.model_validate(
            self._json_request(
                "DELETE", f"/ai/sessions/{session_id}", body=b"", **kwargs
            )
        )

    def chat(
        self, message: str, session_id: Optional[str] = None, **kwargs
    ) -> ChatTurnResult:
        """Run one non-streaming chat turn."""
        request = (
            ChatTurnRequest(message=message)
            if session_id is None
            else ChatTurnRequest(message=message, session_id=session_id)
        )
        return ChatTurnResult.model_validate(
            self._json_request(
                "POST",
                "/ai/chat",
                body=self._body(request),
                retry=False,
                **kwargs,
            )
        )

    def chat_stream(
        self, message: str, session_id: Optional[str] = None
    ) -> Iterator[str]:
        """Stream one chat turn, yielding raw SSE lines."""
        request = (
            ChatTurnRequest(message=message)
            if session_id is None
            else ChatTurnRequest(message=message, session_id=session_id)
        )
        yield from self._stream_lines(
            "POST", "/ai/chat/stream", self._body(request)
        )

    def transcribe(self, audio: bytes, mime: str, **kwargs) -> TranscriptionResult:
        """Transcribe ephemeral audio bytes."""
        request = TranscribeRequest(
            data=base64.b64encode(audio).decode("ascii"), mime=mime
        )
        return TranscriptionResult.model_validate(
            self._json_request(
                "POST", "/ai/transcribe", body=self._body(request), **kwargs
            )
        )

    def resolve_task(
        self,
        session_id: str,
        proposal_id: str,
        request: ResolveTaskRequest,
        **kwargs,
    ) -> ResolveTaskResult:
        """Resolve a HITL proposal card."""
        return ResolveTaskResult.model_validate(
            self._json_request(
                "POST",
                f"/ai/sessions/{session_id}/tasks/{proposal_id}/resolve",
                body=self._body(request),
                **kwargs,
            )
        )

    def resume_stream(
        self, session_id: str, message_id: Optional[str] = None
    ) -> Iterator[str]:
        """Stream the HITL continuation turn, yielding raw SSE lines."""
        body = (
            b"{}"
            if message_id is None
            else self._body(ResumeRequest(message_id=message_id))
        )
        yield from self._stream_lines(
            "POST", f"/ai/sessions/{session_id}/resume", body
        )

    # --- notifications -----------------------------------------------------

    def get_inbox(
        self,
        category: Optional[str] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        **kwargs,
    ) -> InboxResponse:
        """Read the notification inbox."""
        return InboxResponse.model_validate(
            self._json_request(
                "GET",
                "/notifications/inbox",
                params={
                    "category": category,
                    "limit": limit,
                    "offset": offset,
                    "source": source,
                    "status": status,
                },
                **kwargs,
            )
        )

    def get_unread_count(self, **kwargs) -> UnreadCount:
        """Read the unread notification count."""
        return UnreadCount.model_validate(
            self._json_request("GET", "/notifications/unread-count", **kwargs)
        )

    def mark_all_read(self, **kwargs) -> ReadAllResult:
        """Mark every notification read."""
        return ReadAllResult.model_validate(
            self._json_request("POST", "/notifications/read-all", body=b"", **kwargs)
        )

    def mark_notification(
        self, recipient_id: str, action: str, **kwargs
    ) -> StatusAck:
        """Mark one notification ``read`` or ``dismiss``."""
        if action not in {"read", "dismiss"}:
            raise ValueError("action must be 'read' or 'dismiss'")
        return StatusAck.model_validate(
            self._json_request(
                "PATCH",
                f"/notifications/{recipient_id}/{action}",
                body=b"",
                **kwargs,
            )
        )

    def get_preferences(self, **kwargs) -> ReadEnvelope[NotificationKind]:
        """List notification preferences."""
        return self._envelope(
            NotificationKind,
            self._json_request("GET", "/notifications/preferences", **kwargs),
        )

    def set_preference(
        self, kind_id: str, enabled: bool, **kwargs
    ) -> PreferenceToggleResult:
        """Toggle one notification preference."""
        request = PreferenceToggleRequest(enabled=enabled)
        return PreferenceToggleResult.model_validate(
            self._json_request(
                "PUT",
                f"/notifications/preferences/{kind_id}",
                body=self._body(request),
                **kwargs,
            )
        )

    def list_triggers(
        self, limit: Optional[int] = None, offset: Optional[int] = None, **kwargs
    ) -> ReadEnvelope[NotificationTrigger]:
        """List notification triggers."""
        return self._envelope(
            NotificationTrigger,
            self._json_request(
                "GET",
                "/notifications/triggers",
                params={"limit": limit, "offset": offset},
                **kwargs,
            ),
        )

    def create_trigger(
        self, request: TriggerCreateRequest, **kwargs
    ) -> TriggerCreateResult:
        """Create a notification trigger."""
        return TriggerCreateResult.model_validate(
            self._json_request(
                "POST", "/notifications/triggers", body=self._body(request), **kwargs
            )
        )

    def delete_trigger(self, trigger_id: str, **kwargs) -> DeleteResult:
        """Delete a notification trigger."""
        return DeleteResult.model_validate(
            self._json_request(
                "DELETE", f"/notifications/triggers/{trigger_id}", body=b"", **kwargs
            )
        )

    # --- devices -----------------------------------------------------------

    def list_devices(self, **kwargs) -> ReadEnvelope[MobilePushTarget]:
        """List registered push devices."""
        return self._envelope(
            MobilePushTarget,
            self._json_request("GET", "/devices", **kwargs),
        )

    def register_device(
        self, request: DeviceRegistrationRequest, **kwargs
    ) -> DeviceRegistrationPending:
        """Register a push device (challenge round-trip)."""
        return DeviceRegistrationPending.model_validate(
            self._json_request(
                "POST",
                "/notifications/register-device",
                body=self._body(request),
                **kwargs,
            )
        )

    def confirm_device(
        self, request: DeviceConfirmRequest, **kwargs
    ) -> DeviceConfirmResult:
        """Confirm a push-device challenge."""
        return DeviceConfirmResult.model_validate(
            self._json_request(
                "POST",
                "/notifications/confirm-device",
                body=self._body(request),
                **kwargs,
            )
        )

    def unregister_device(self, device_id: str, **kwargs) -> DeviceDeleteResult:
        """Unregister a push device."""
        return DeviceDeleteResult.model_validate(
            self._json_request(
                "DELETE",
                f"/notifications/register-device/{device_id}",
                body=b"",
                **kwargs,
            )
        )

    # --- internals ---------------------------------------------------------

    @staticmethod
    def _body(model) -> bytes:
        """Serialise a generated request model to the bytes that get signed."""
        return model.model_dump_json(exclude_unset=True, by_alias=True).encode()

    @staticmethod
    def _envelope(item, payload) -> ReadEnvelope:
        """Validate ``payload`` into ``ReadEnvelope[item]``."""
        return ReadEnvelope[item].model_validate(payload)

    def _path(self, path: str, params: Optional[dict] = None) -> str:
        clean = {
            key: value
            for key, value in (params or {}).items()
            if value is not None
        }
        if not clean:
            return path
        return f"{path}?{urlencode(clean)}"

    def _json_request(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        params: Optional[dict] = None,
        retry: bool = True,
        **kwargs,
    ):
        signed_path = self._path(path, params)
        request_kwargs = dict(kwargs)
        if body is not None:
            request_kwargs["data"] = body
        response = self._request(
            method,
            f"{self.api_url}{signed_path}",
            headers=self._signed_headers(method, signed_path, body or b""),
            retry=retry,
            **request_kwargs,
        )
        return response.json()

    def _request_bytes(
        self,
        method: str,
        path: str,
        params: Optional[dict] = None,
        **kwargs,
    ) -> bytes:
        signed_path = self._path(path, params)
        response = self._request(
            method,
            f"{self.api_url}{signed_path}",
            headers=self._signed_headers(method, signed_path, b""),
            **kwargs,
        )
        return response.content

    def _stream_lines(
        self, method: str, path: str, body: bytes = b""
    ) -> Iterator[str]:
        """Yield raw SSE lines; AI turn POSTs are never retried."""
        response = requests.request(
            method,
            f"{self.api_url}{path}",
            data=body if body else None,
            headers=self._signed_headers(method, path, body),
            timeout=self.timeout,
            stream=True,
        )
        try:
            response.raise_for_status()
            for line in response.iter_lines(decode_unicode=True):
                yield line if line is not None else ""
        finally:
            response.close()

    def _request(
        self, method: str, url: str, retry: bool = True, **kwargs
    ) -> requests.Response:
        """Issue a request with simple full-jitter retry on transient errors.

        Mirrors the async client's retry contract: network errors and the
        retryable status set (429/5xx) are retried up to ``max_retries``
        times with full-jitter exponential backoff capped at
        ``_BACKOFF_CEILING``. Non-retryable 4xx raises immediately via
        ``raise_for_status``. ``retry=False`` makes the call single-attempt
        (the non-idempotent AI chat turn).

        Follow-up (not B1.3): write retries carry no idempotency header; the
        server dedupes only on a body ``id``/``client_request_id``.
        """
        timeout = kwargs.pop("timeout", self.timeout)
        attempts = self.max_retries if retry else 1
        attempt = 0
        while True:
            try:
                response = requests.request(
                    method, url, timeout=timeout, **kwargs
                )
            except requests.RequestException as e:
                attempt += 1
                if attempt >= attempts:
                    raise
                wait = random.uniform(0.0, min(_BACKOFF_CEILING, 2 ** attempt))
                logger.warning(
                    "Network error %s %s (attempt %d/%d): %s",
                    method, url, attempt, attempts, e,
                )
                time.sleep(wait)
                continue
            if response.status_code in _RETRYABLE_STATUS:
                attempt += 1
                if attempt >= attempts:
                    response.raise_for_status()
                wait = random.uniform(0.0, min(_BACKOFF_CEILING, 2 ** attempt))
                time.sleep(wait)
                continue
            response.raise_for_status()
            return response

    def _signed_headers(self, method: str, path: str, raw_body: bytes) -> dict:
        """Return ``Content-Type`` + (when an api_secret is set) HMAC headers.

        The body is sent as the EXACT raw bytes the signature covers (not
        re-serialized by ``requests``), so we pass ``data=raw_body`` and an
        explicit ``Content-Type`` to the caller — never ``json=``."""
        headers = {"Content-Type": "application/json"}
        if self.api_secret:
            headers.update(sign_request(self.api_secret, method, path, raw_body))
        return headers
