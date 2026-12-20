import base64
import logging
import warnings
from typing import AsyncIterator, List, Optional
from urllib.parse import urlencode

import httpx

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
    ResolveTaskResult,
    ResumeRequest,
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

# Default per-request timeout. The underlying httpx.AsyncClient is pooled and
# reused across calls (constructed in __init__, closed in aclose()), so a
# stalled backend can't hang a long-lived client process indefinitely.
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
DEFAULT_LIMITS = httpx.Limits(max_keepalive_connections=5, max_connections=10)
# Simple bounded retry on transient network/5xx errors (3 attempts, full-jitter
# backoff capped at 8s) so a flaky network doesn't surface a single-shot
# failure. Per-request, not per-call-session.
DEFAULT_MAX_RETRIES = 3
_BACKOFF_CEILING = 8.0


class AsyncHealthAssistantBridgeClient:
    """Asynchronous client for the Health Assistant Universal Bridge integration.

    Every route in ``bridge-api.schema.json`` has exactly one method here
    (writes included); list routes return ``ReadEnvelope[T]`` and single reads
    return their typed component. All methods share the one ``_request()``
    transport, so signing, retry and timeout behaviour cannot diverge per path.

    Uses a pooled ``httpx.AsyncClient`` (reused across calls) with a default
    30s timeout and simple full-jitter retry on transient errors. Pass an
    ``api_secret`` to HMAC-sign requests — ``/map``, ``/sync``, and the
    full ``/status`` discovery tier.

    Args:
        base_url: Backend base URL (no trailing slash).
        integration_id: The bridge instance UUID (part of the API URL).
        api_secret: Optional HMAC secret. When set, requests are signed
            (including ``GET /status``, which then returns the full
            discovery payload instead of the minimal unsigned probe).
        timeout: Per-request ``httpx.Timeout`` (default 30s).
        max_retries: Max attempts on network/5xx (default 3).
    """

    def __init__(
        self,
        base_url: str,
        integration_id: str,
        *,
        api_secret: Optional[str] = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.integration_id = integration_id
        self.api_secret = api_secret
        self.max_retries = max_retries
        self._client = httpx.AsyncClient(timeout=timeout, limits=DEFAULT_LIMITS)

    async def aclose(self) -> None:
        """Release the pooled HTTP client. Call on shutdown."""
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    @property
    def api_url(self) -> str:
        return f"{self.base_url}/api/v1/integrations/health_assistant_bridge/api/{self.integration_id}"

    # --- discovery / ingest ------------------------------------------------

    async def get_status(self) -> BridgeStatus:
        """Check the connection status and retrieve the current sync cursor.

        Two-tier like the wire contract: signed when an ``api_secret`` is
        set (the server then returns the full discovery payload — cursor,
        SDK versions, server version, feature flags); unsigned it is the
        minimal ``{status, server_time}`` liveness probe.
        """
        status_obj = BridgeStatus.model_validate(
            await self._json_request("GET", "/status")
        )
        if status_obj.latest_sdks and status_obj.latest_sdks.get("python"):
            latest = status_obj.latest_sdks["python"]
            if latest != __version__:
                warnings.warn(
                    f"You are using SDK version {__version__}, but the latest "
                    f"available is {latest}. Please consider updating."
                )
        return status_obj

    async def get_catalog(self) -> CatalogResponse:
        """Fetch the signed official catalog + device catalog + bound overlay.

        A 404 (``feature_disabled`` on an older server or with the flag off)
        means the client falls back to its bundled device catalog.
        """
        return CatalogResponse.model_validate(
            await self._json_request("GET", "/catalog")
        )

    async def request_mapping(
        self, metrics: List[MetricMappingRequest]
    ) -> MapResponse:
        """Ask the Health Assistant AI to map unrecognized metrics."""
        payload = MapRequest(unmapped_metrics=metrics)
        return MapResponse.model_validate(
            await self._json_request("POST", "/map", body=self._body(payload))
        )

    async def sync_data(self, payload: SyncRequest) -> SyncResponse:
        """Push data into the Health Assistant platform."""
        return SyncResponse.model_validate(
            await self._json_request("POST", "/sync", body=self._body(payload))
        )

    async def get_changes(
        self,
        limit: Optional[int] = None,
        since: Optional[str] = None,
        types: Optional[str] = None,
    ) -> ChangesResponse:
        """Read the unified incremental-sync delta."""
        return ChangesResponse.model_validate(
            await self._json_request(
                "GET",
                "/changes",
                params={"limit": limit, "since": since, "types": types},
            )
        )

    # --- observations / biomarkers ----------------------------------------

    async def read_observations(
        self,
        biomarker: Optional[str] = None,
        limit: Optional[int] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
    ) -> ReadEnvelope[ObservationPoint]:
        """List observations, newest first."""
        return self._envelope(
            ObservationPoint,
            await self._json_request(
                "GET",
                "/observations",
                params={
                    "biomarker": biomarker,
                    "limit": limit,
                    "since": since,
                    "until": until,
                },
            ),
        )

    async def read_observations_latest(
        self, limit: Optional[int] = None
    ) -> ReadEnvelope[ObservationPoint]:
        """Read the latest observation per biomarker."""
        return self._envelope(
            ObservationPoint,
            await self._json_request(
                "GET", "/observations/latest", params={"limit": limit}
            ),
        )

    async def read_biomarkers(
        self, limit: Optional[int] = None
    ) -> ReadEnvelope[BiomarkerSummary]:
        """List biomarkers with their summary counts."""
        return self._envelope(
            BiomarkerSummary,
            await self._json_request("GET", "/biomarkers", params={"limit": limit}),
        )

    async def get_cgm_analytics(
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
    ) -> CGMResponse:
        """Read stored glucose CGM summary analytics for the bound patient.

        A 404 (``feature_disabled``) or absent ``surface_flags.cgm_analytics``
        means the server does not expose analytics; callers keep their raw
        glucose curve. Unknown response fields are ignored.
        """
        return CGMResponse.model_validate(
            await self._json_request(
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
            )
        )

    # --- clinical reads ----------------------------------------------------

    async def read_medications(
        self, limit: Optional[int] = None
    ) -> ReadEnvelope[Medication]:
        """List medications."""
        return self._envelope(
            Medication,
            await self._json_request("GET", "/medications", params={"limit": limit}),
        )

    async def read_allergies(
        self, active: Optional[bool] = None, limit: Optional[int] = None
    ) -> ReadEnvelope[Allergy]:
        """List allergies."""
        return self._envelope(
            Allergy,
            await self._json_request(
                "GET", "/allergies", params={"active": active, "limit": limit}
            ),
        )

    async def read_vaccines(
        self, limit: Optional[int] = None
    ) -> ReadEnvelope[Vaccine]:
        """List immunizations."""
        return self._envelope(
            Vaccine,
            await self._json_request("GET", "/vaccines", params={"limit": limit}),
        )

    async def read_clinical_events(
        self, limit: Optional[int] = None, status: Optional[str] = None
    ) -> ReadEnvelope[ClinicalEventSummary]:
        """List clinical events."""
        return self._envelope(
            ClinicalEventSummary,
            await self._json_request(
                "GET",
                "/clinical-events",
                params={"limit": limit, "status": status},
            ),
        )

    async def read_clinical_event(self, event_id: str) -> ClinicalEventDetail:
        """Read one clinical event."""
        return ClinicalEventDetail.model_validate(
            await self._json_request("GET", f"/clinical-events/{event_id}")
        )

    async def read_doctors(
        self, limit: Optional[int] = None
    ) -> ReadEnvelope[Doctor]:
        """List doctors."""
        return self._envelope(
            Doctor,
            await self._json_request("GET", "/doctors", params={"limit": limit}),
        )

    # --- clinical writes ---------------------------------------------------

    async def read_doses(
        self,
        patient_id: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> ReadEnvelope[MedicationDoseEvent]:
        """List medication dose events."""
        return self._envelope(
            MedicationDoseEvent,
            await self._json_request(
                "GET",
                "/doses",
                params={
                    "patient_id": patient_id,
                    "since": since,
                    "until": until,
                    "limit": limit,
                },
            ),
        )

    async def create_dose_event(
        self, request: DoseEventCreateRequest
    ) -> MedicationDoseEvent:
        """Record a dose. A duplicate client_uuid returns the existing row."""
        return MedicationDoseEvent.model_validate(
            await self._json_request(
                "POST", "/dose-events", body=self._body(request)
            )
        )

    async def create_medication(
        self, request: MedicationCreateRequest
    ) -> Medication:
        """Create a medication."""
        return Medication.model_validate(
            await self._json_request(
                "POST", "/medications", body=self._body(request)
            )
        )

    async def update_medication(
        self, medication_id: str, request: MedicationUpdateRequest
    ) -> Medication:
        """Update a medication."""
        return Medication.model_validate(
            await self._json_request(
                "PUT",
                f"/medications/{medication_id}",
                body=self._body(request),
            )
        )

    async def delete_medication(self, medication_id: str) -> DeleteResult:
        """Delete a medication."""
        return DeleteResult.model_validate(
            await self._json_request(
                "DELETE", f"/medications/{medication_id}", body=b""
            )
        )

    async def create_allergy(self, request: AllergyCreateRequest) -> Allergy:
        """Create an allergy."""
        return Allergy.model_validate(
            await self._json_request("POST", "/allergies", body=self._body(request))
        )

    async def update_allergy(
        self, allergy_id: str, request: AllergyUpdateRequest
    ) -> Allergy:
        """Update an allergy."""
        return Allergy.model_validate(
            await self._json_request(
                "PUT", f"/allergies/{allergy_id}", body=self._body(request)
            )
        )

    async def delete_allergy(self, allergy_id: str) -> DeleteResult:
        """Delete an allergy."""
        return DeleteResult.model_validate(
            await self._json_request("DELETE", f"/allergies/{allergy_id}", body=b"")
        )

    async def create_vaccine(self, request: VaccineCreateRequest) -> Vaccine:
        """Create an immunization."""
        return Vaccine.model_validate(
            await self._json_request("POST", "/vaccines", body=self._body(request))
        )

    async def update_vaccine(
        self, vaccine_id: str, request: VaccineUpdateRequest
    ) -> Vaccine:
        """Update an immunization."""
        return Vaccine.model_validate(
            await self._json_request(
                "PUT", f"/vaccines/{vaccine_id}", body=self._body(request)
            )
        )

    async def delete_vaccine(self, vaccine_id: str) -> DeleteResult:
        """Delete an immunization."""
        return DeleteResult.model_validate(
            await self._json_request("DELETE", f"/vaccines/{vaccine_id}", body=b"")
        )

    async def create_clinical_event(
        self, request: ClinicalEventCreateRequest
    ) -> ClinicalEventDetail:
        """Create a clinical event."""
        return ClinicalEventDetail.model_validate(
            await self._json_request(
                "POST", "/clinical-events", body=self._body(request)
            )
        )

    async def update_clinical_event(
        self, event_id: str, request: ClinicalEventUpdateRequest
    ) -> ClinicalEventDetail:
        """Update a clinical event."""
        return ClinicalEventDetail.model_validate(
            await self._json_request(
                "PUT",
                f"/clinical-events/{event_id}",
                body=self._body(request),
            )
        )

    async def delete_clinical_event(self, event_id: str) -> DeleteResult:
        """Delete a clinical event."""
        return DeleteResult.model_validate(
            await self._json_request(
                "DELETE", f"/clinical-events/{event_id}", body=b""
            )
        )

    async def add_clinical_event_occurrence(
        self, event_id: str, request: ClinicalEventOccurrenceRequest
    ) -> ClinicalEventDetail:
        """Append an occurrence to a clinical event."""
        return ClinicalEventDetail.model_validate(
            await self._json_request(
                "POST",
                f"/clinical-events/{event_id}/occurrences",
                body=self._body(request),
            )
        )

    async def create_doctor(self, request: DoctorCreateRequest) -> Doctor:
        """Create a doctor."""
        return Doctor.model_validate(
            await self._json_request("POST", "/doctors", body=self._body(request))
        )

    async def update_doctor(
        self, doctor_id: str, request: DoctorUpdateRequest
    ) -> Doctor:
        """Update a doctor."""
        return Doctor.model_validate(
            await self._json_request(
                "PUT", f"/doctors/{doctor_id}", body=self._body(request)
            )
        )

    async def delete_doctor(self, doctor_id: str) -> DeleteResult:
        """Delete a doctor."""
        return DeleteResult.model_validate(
            await self._json_request("DELETE", f"/doctors/{doctor_id}", body=b"")
        )

    # --- examinations ------------------------------------------------------

    async def list_examinations(
        self, limit: Optional[int] = None
    ) -> ReadEnvelope[ExaminationSummary]:
        """List examinations."""
        return self._envelope(
            ExaminationSummary,
            await self._json_request(
                "GET", "/examinations", params={"limit": limit}
            ),
        )

    async def create_examination(
        self, request: ExaminationCreate
    ) -> ExaminationCreated:
        """Create an examination."""
        return ExaminationCreated.model_validate(
            await self._json_request(
                "POST", "/examinations", body=self._body(request)
            )
        )

    async def read_examination(self, exam_id: str) -> ExaminationDetail:
        """Read one examination."""
        return ExaminationDetail.model_validate(
            await self._json_request("GET", f"/examinations/{exam_id}")
        )

    async def update_examination(
        self, exam_id: str, request: ExaminationUpdateRequest
    ) -> ExaminationDetail:
        """Edit an examination's notes or date."""
        return ExaminationDetail.model_validate(
            await self._json_request(
                "PUT", f"/examinations/{exam_id}", body=self._body(request)
            )
        )

    async def delete_examination(self, exam_id: str) -> DeleteResult:
        """Delete an examination."""
        return DeleteResult.model_validate(
            await self._json_request(
                "DELETE", f"/examinations/{exam_id}", body=b""
            )
        )

    async def upload_examination_document(
        self, exam_id: str, request: DocumentUploadRequest
    ) -> DocumentUploadResult:
        """Upload a document to an examination."""
        return DocumentUploadResult.model_validate(
            await self._json_request(
                "POST",
                f"/examinations/{exam_id}/documents",
                body=self._body(request),
            )
        )

    async def list_examination_documents(
        self, exam_id: str
    ) -> ReadEnvelope[DocumentSummary]:
        """List an examination's documents."""
        return self._envelope(
            DocumentSummary,
            await self._json_request("GET", f"/examinations/{exam_id}/documents"),
        )

    async def list_examination_logs(
        self, exam_id: str
    ) -> List[ExtractionLogEntry]:
        """Read an examination's extraction log entries."""
        payload = await self._json_request("GET", f"/examinations/{exam_id}/logs")
        return [ExtractionLogEntry.model_validate(entry) for entry in payload]

    async def get_examination_status(
        self, exam_id: str
    ) -> ExamExtractionStatus:
        """Read an examination's extraction status."""
        return ExamExtractionStatus.model_validate(
            await self._json_request("GET", f"/examinations/{exam_id}/status")
        )

    # --- documents ---------------------------------------------------------

    async def list_documents(
        self, examination_id: Optional[str] = None, limit: Optional[int] = None
    ) -> ReadEnvelope[DocumentSummary]:
        """List documents across examinations."""
        return self._envelope(
            DocumentSummary,
            await self._json_request(
                "GET",
                "/documents",
                params={"examination_id": examination_id, "limit": limit},
            ),
        )

    async def read_document(self, doc_id: str) -> DocumentSummary:
        """Read one document summary."""
        return DocumentSummary.model_validate(
            await self._json_request("GET", f"/documents/{doc_id}")
        )

    async def create_document(
        self, request: DocumentUploadRequest
    ) -> DocumentUploadResult:
        """Upload a standalone document (not attached to an examination)."""
        return DocumentUploadResult.model_validate(
            await self._json_request("POST", "/documents", body=self._body(request))
        )

    async def update_document(
        self, doc_id: str, request: DocumentUpdateRequest
    ) -> DocumentSummary:
        """Correct a document's metadata."""
        return DocumentSummary.model_validate(
            await self._json_request(
                "PATCH", f"/documents/{doc_id}", body=self._body(request)
            )
        )

    async def search_records(
        self, q: Optional[str] = None, types: Optional[str] = None, limit: Optional[int] = None
    ) -> SearchResponse:
        """Cross-entity search over the bound patient's records (min 3 chars)."""
        body = SearchRequest(q=q or "", types=types, limit=limit)
        return SearchResponse.model_validate(
            await self._json_request(
                "POST", "/search", body=self._body(body)
            )
        )

    async def read_timeline(
        self,
        cursor: Optional[str] = None,
        type: Optional[str] = None,
        from_: Optional[str] = None,
        to: Optional[str] = None,
        limit: Optional[int] = None,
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
            await self._json_request(
                "POST", "/timeline", body=self._body(body)
            ),
        )

    async def list_grants(self) -> ReadEnvelope[GrantSummary]:
        """List the bound patient's outbound access grants."""
        return self._envelope(
            GrantSummary,
            await self._json_request("GET", "/grants"),
        )

    async def revoke_grant(self, grant_id: str) -> GrantSummary:
        """Revoke one of the bound patient's access grants (idempotent)."""
        return GrantSummary.model_validate(
            await self._json_request("DELETE", f"/grants/{grant_id}", body=b"")
        )

    async def read_summary(self, request: SummaryRequest) -> SummaryResponse:
        """Render the deterministic visit summary (signed body parameters)."""
        return SummaryResponse.model_validate(
            await self._json_request(
                "POST", "/summary", body=self._body(request)
            )
        )

    async def list_share_links(self) -> ReadEnvelope[ShareLinkSummary]:
        """List the bound patient's share links (never tokens)."""
        return self._envelope(
            ShareLinkSummary,
            await self._json_request("GET", "/share-links"),
        )

    async def create_share_link(
        self, request: ShareLinkCreateRequest
    ) -> ShareLinkCreated:
        """Create a frozen share link (passcode returned once)."""
        return ShareLinkCreated.model_validate(
            await self._json_request(
                "POST", "/share-links", body=self._body(request)
            )
        )

    async def revoke_share_link(self, link_id: str) -> ShareLinkSummary:
        """Revoke one of the bound patient's share links."""
        return ShareLinkSummary.model_validate(
            await self._json_request(
                "DELETE", f"/share-links/{link_id}", body=b""
            )
        )

    async def get_document_content(self, doc_id: str) -> bytes:
        """Download the stored file bytes."""
        return await self._request_bytes("GET", f"/documents/{doc_id}/content")

    async def get_document_preview(
        self, doc_id: str, page: Optional[int] = None
    ) -> bytes:
        """Download a rendered page preview."""
        return await self._request_bytes(
            "GET", f"/documents/{doc_id}/preview", params={"page": page}
        )

    async def get_document_text(self, doc_id: str) -> DocumentText:
        """Read a document's extracted text."""
        return DocumentText.model_validate(
            await self._json_request("GET", f"/documents/{doc_id}/text")
        )

    async def get_extraction_status(
        self, doc_id: str
    ) -> DocumentExtractionStatus:
        """Read a document's extraction status."""
        return DocumentExtractionStatus.model_validate(
            await self._json_request("GET", f"/documents/{doc_id}/extract/status")
        )

    async def trigger_extraction(self, doc_id: str) -> ExtractionJob:
        """Start document extraction."""
        return ExtractionJob.model_validate(
            await self._json_request(
                "POST", f"/documents/{doc_id}/extract", body=b""
            )
        )

    async def delete_document(self, doc_id: str) -> DeleteResult:
        """Delete a document."""
        return DeleteResult.model_validate(
            await self._json_request("DELETE", f"/documents/{doc_id}", body=b"")
        )

    # --- AI ----------------------------------------------------------------

    async def list_sessions(self) -> SessionListResponse:
        """List chat sessions."""
        return SessionListResponse.model_validate(
            await self._json_request("GET", "/ai/sessions")
        )

    async def get_messages(
        self, session_id: str, limit: Optional[int] = None
    ) -> MessagesResponse:
        """Read a session's messages, newest first."""
        return MessagesResponse.model_validate(
            await self._json_request(
                "GET",
                f"/ai/sessions/{session_id}/messages",
                params={"limit": limit},
            )
        )

    async def rename_session(
        self, session_id: str, title: str
    ) -> SessionRenameResult:
        """Rename a chat session."""
        request = SessionRenameRequest(title=title)
        return SessionRenameResult.model_validate(
            await self._json_request(
                "PATCH", f"/ai/sessions/{session_id}", body=self._body(request)
            )
        )

    async def delete_session(self, session_id: str) -> SuccessAck:
        """Delete a chat session."""
        return SuccessAck.model_validate(
            await self._json_request(
                "DELETE", f"/ai/sessions/{session_id}", body=b""
            )
        )

    async def chat(
        self, message: str, session_id: Optional[str] = None
    ) -> ChatTurnResult:
        """Run one non-streaming chat turn."""
        request = (
            ChatTurnRequest(message=message)
            if session_id is None
            else ChatTurnRequest(message=message, session_id=session_id)
        )
        return ChatTurnResult.model_validate(
            await self._json_request(
                "POST", "/ai/chat", body=self._body(request), retry=False
            )
        )

    async def chat_stream(
        self, message: str, session_id: Optional[str] = None
    ) -> AsyncIterator[str]:
        """Stream one chat turn, yielding raw SSE lines."""
        request = (
            ChatTurnRequest(message=message)
            if session_id is None
            else ChatTurnRequest(message=message, session_id=session_id)
        )
        async for line in self._stream_lines(
            "POST", "/ai/chat/stream", self._body(request)
        ):
            yield line

    async def transcribe(self, audio: bytes, mime: str) -> TranscriptionResult:
        """Transcribe ephemeral audio bytes."""
        request = TranscribeRequest(
            data=base64.b64encode(audio).decode("ascii"), mime=mime
        )
        return TranscriptionResult.model_validate(
            await self._json_request(
                "POST", "/ai/transcribe", body=self._body(request)
            )
        )

    async def resolve_task(
        self,
        session_id: str,
        proposal_id: str,
        request: ResolveTaskRequest,
    ) -> ResolveTaskResult:
        """Resolve a HITL proposal card."""
        return ResolveTaskResult.model_validate(
            await self._json_request(
                "POST",
                f"/ai/sessions/{session_id}/tasks/{proposal_id}/resolve",
                body=self._body(request),
            )
        )

    async def resume_stream(
        self, session_id: str, message_id: Optional[str] = None
    ) -> AsyncIterator[str]:
        """Stream the HITL continuation turn, yielding raw SSE lines."""
        body = (
            b"{}"
            if message_id is None
            else self._body(ResumeRequest(message_id=message_id))
        )
        async for line in self._stream_lines(
            "POST", f"/ai/sessions/{session_id}/resume", body
        ):
            yield line

    # --- notifications -----------------------------------------------------

    async def get_inbox(
        self,
        category: Optional[str] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
    ) -> InboxResponse:
        """Read the notification inbox."""
        return InboxResponse.model_validate(
            await self._json_request(
                "GET",
                "/notifications/inbox",
                params={
                    "category": category,
                    "limit": limit,
                    "offset": offset,
                    "source": source,
                    "status": status,
                },
            )
        )

    async def get_unread_count(self) -> UnreadCount:
        """Read the unread notification count."""
        return UnreadCount.model_validate(
            await self._json_request("GET", "/notifications/unread-count")
        )

    async def mark_all_read(self) -> ReadAllResult:
        """Mark every notification read."""
        return ReadAllResult.model_validate(
            await self._json_request("POST", "/notifications/read-all", body=b"")
        )

    async def mark_notification(
        self, recipient_id: str, action: str
    ) -> StatusAck:
        """Mark one notification ``read`` or ``dismiss``."""
        if action not in {"read", "dismiss"}:
            raise ValueError("action must be 'read' or 'dismiss'")
        return StatusAck.model_validate(
            await self._json_request(
                "PATCH",
                f"/notifications/{recipient_id}/{action}",
                body=b"",
            )
        )

    async def get_preferences(self) -> ReadEnvelope[NotificationKind]:
        """List notification preferences."""
        return self._envelope(
            NotificationKind,
            await self._json_request("GET", "/notifications/preferences"),
        )

    async def set_preference(
        self, kind_id: str, enabled: bool
    ) -> PreferenceToggleResult:
        """Toggle one notification preference."""
        request = PreferenceToggleRequest(enabled=enabled)
        return PreferenceToggleResult.model_validate(
            await self._json_request(
                "PUT",
                f"/notifications/preferences/{kind_id}",
                body=self._body(request),
            )
        )

    async def list_triggers(
        self, limit: Optional[int] = None, offset: Optional[int] = None
    ) -> ReadEnvelope[NotificationTrigger]:
        """List notification triggers."""
        return self._envelope(
            NotificationTrigger,
            await self._json_request(
                "GET",
                "/notifications/triggers",
                params={"limit": limit, "offset": offset},
            ),
        )

    async def create_trigger(
        self, request: TriggerCreateRequest
    ) -> TriggerCreateResult:
        """Create a notification trigger."""
        return TriggerCreateResult.model_validate(
            await self._json_request(
                "POST", "/notifications/triggers", body=self._body(request)
            )
        )

    async def delete_trigger(self, trigger_id: str) -> DeleteResult:
        """Delete a notification trigger."""
        return DeleteResult.model_validate(
            await self._json_request(
                "DELETE", f"/notifications/triggers/{trigger_id}", body=b""
            )
        )

    # --- devices -----------------------------------------------------------

    async def list_devices(self) -> ReadEnvelope[MobilePushTarget]:
        """List registered push devices."""
        return self._envelope(
            MobilePushTarget,
            await self._json_request("GET", "/devices"),
        )

    async def register_device(
        self, request: DeviceRegistrationRequest
    ) -> DeviceRegistrationPending:
        """Register a push device (challenge round-trip)."""
        return DeviceRegistrationPending.model_validate(
            await self._json_request(
                "POST", "/notifications/register-device", body=self._body(request)
            )
        )

    async def confirm_device(
        self, request: DeviceConfirmRequest
    ) -> DeviceConfirmResult:
        """Confirm a push-device challenge."""
        return DeviceConfirmResult.model_validate(
            await self._json_request(
                "POST", "/notifications/confirm-device", body=self._body(request)
            )
        )

    async def unregister_device(self, device_id: str) -> DeviceDeleteResult:
        """Unregister a push device."""
        return DeviceDeleteResult.model_validate(
            await self._json_request(
                "DELETE",
                f"/notifications/register-device/{device_id}",
                body=b"",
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

    async def _json_request(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        params: Optional[dict] = None,
        retry: bool = True,
    ):
        signed_path = self._path(path, params)
        request_kwargs = {}
        if body is not None:
            request_kwargs["content"] = body
        response = await self._request(
            method,
            f"{self.api_url}{signed_path}",
            headers=self._signed_headers(method, signed_path, body or b""),
            retry=retry,
            **request_kwargs,
        )
        return response.json()

    async def _request_bytes(
        self, method: str, path: str, params: Optional[dict] = None
    ) -> bytes:
        signed_path = self._path(path, params)
        response = await self._request(
            method,
            f"{self.api_url}{signed_path}",
            headers=self._signed_headers(method, signed_path, b""),
        )
        return response.content

    async def _stream_lines(
        self, method: str, path: str, body: bytes = b""
    ) -> AsyncIterator[str]:
        """Yield raw SSE lines; AI turn POSTs are never retried."""
        headers = self._signed_headers(method, path, body)
        async with self._client.stream(
            method,
            f"{self.api_url}{path}",
            content=body if body else None,
            headers=headers,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                yield line

    def _signed_headers(self, method: str, path: str, raw_body: bytes) -> dict:
        """Return ``Content-Type`` + (when an api_secret is set) HMAC headers.

        The body is sent as the EXACT raw bytes the signature covers (via
        ``content=raw_body``), never re-serialized, so the MAC always matches.
        """
        headers = {"Content-Type": "application/json"}
        if self.api_secret:
            headers.update(sign_request(self.api_secret, method, path, raw_body))
        return headers

    async def _request(
        self, method: str, url: str, retry: bool = True, **kwargs
    ) -> httpx.Response:
        """Issue a request with simple full-jitter retry on transient errors.

        ``retry=False`` makes the call single-attempt — the non-idempotent AI
        chat turn, matching the TypeScript client's ``{retry: false}``.

        Follow-up (not B1.3): write retries carry no idempotency header; the
        server dedupes only on a body ``id``/``client_request_id``.
        """
        import asyncio
        import random

        attempts = self.max_retries if retry else 1
        attempt = 0
        while True:
            try:
                response = await self._client.request(method, url, **kwargs)
            except (httpx.RequestError, httpx.TimeoutException) as e:
                attempt += 1
                if attempt >= attempts:
                    raise
                wait = random.uniform(0.0, min(_BACKOFF_CEILING, 2 ** attempt))
                logger.warning("Network error %s %s (attempt %d/%d): %s", method, url, attempt, attempts, e)
                await asyncio.sleep(wait)
                continue
            if response.status_code in (429, 500, 502, 503, 504):
                attempt += 1
                if attempt >= attempts:
                    response.raise_for_status()
                wait = random.uniform(0.0, min(_BACKOFF_CEILING, 2 ** attempt))
                await asyncio.sleep(wait)
                continue
            response.raise_for_status()
            return response
