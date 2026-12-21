import * as crypto from "crypto";

import type {
  Allergy,
  DoseEventCreateRequest,
  AllergyCreateRequest,
  AllergyUpdateRequest,
  BiomarkerSummary,
  BridgeStatus,
  CatalogResponse,
  CGMResponse,
  ChangesResponse,
  ChatMessage,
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
  PreferenceToggleResult,
  ReadAllResult,
  ReadEnvelope,
  ResolveTaskRequest,
  ResolveTaskResult,
  SearchRequest,
  SearchResponse,
  SessionListResponse,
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
  TranscriptionResult,
  TranscribeRequest,
  TriggerCreateRequest,
  TriggerCreateResult,
  UnreadCount,
  Vaccine,
  VaccineCreateRequest,
  VaccineUpdateRequest,
} from "./generated-models";

// The generated layer is the shipped model layer (B1.3) — these are
// type-only re-exports for existing callers, not a second declaration.
export type {
  Allergy,
  AllergyCreateRequest,
  AllergyUpdateRequest,
  BiomarkerSummary,
  BridgeStatus,
  CatalogResponse,
  CGMResponse,
  ChangesResponse,
  ChatMessage,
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
  MedicationCreateRequest,
  MedicationUpdateRequest,
  MessagesResponse,
  MetricMappingRequest,
  MobilePushTarget,
  NotificationKind,
  NotificationTrigger,
  ObservationPoint,
  PreferenceToggleResult,
  ReadAllResult,
  ReadEnvelope,
  ResolveTaskRequest,
  ResolveTaskResult,
  SearchRequest,
  SearchResponse,
  SessionListResponse,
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
  TranscriptionResult,
  TranscribeRequest,
  TriggerCreateRequest,
  TriggerCreateResult,
  UnreadCount,
  Vaccine,
  VaccineCreateRequest,
  VaccineUpdateRequest,
} from "./generated-models";

/** Backwards-compatible name for the generated `ChatMessage`. */
export type BridgeChatMessage = ChatMessage;
/** Backwards-compatible name for the generated `MapRequest`. */
export type MapRequestPayload = MapRequest;
/** Backwards-compatible name for the generated `MapResponse`. */
export type MapResponsePayload = MapResponse;
/** Backwards-compatible name for the generated `SyncRequest`. */
export type SyncPayload = SyncRequest;

export const SDK_VERSION = "1.4.0";

// Default per-request timeout (30s). The client passes an AbortSignal derived
// from this so a stalled backend can't hang a long-lived client process.
export const DEFAULT_TIMEOUT_MS = 30_000;
// Max attempts on transient network/5xx errors (simple full-jitter backoff,
// capped at 8s).
export const DEFAULT_MAX_RETRIES = 3;
const BACKOFF_CEILING_MS = 8_000;

export interface BridgeClientOptions {
  /** HMAC secret. When set, requests are signed (X-Api-Signature) —
   * including the full `/status` discovery tier. */
  apiSecret?: string;
  /** Per-request timeout in ms (default 30000). */
  timeoutMs?: number;
  /** Max attempts on transient network/5xx errors (default 3). */
  maxRetries?: number;
}

const RETRYABLE_STATUS = new Set([429, 500, 502, 503, 504]);

/**
 * Thrown by `request`/`requestLines` on a non-2xx response — for streams
 * always BEFORE the first emission. `code` is the stable error code decoded
 * from the typed detail envelope `{detail: {code, message}}`; undefined for
 * older servers that answer with a plain-string detail (the raw body stays
 * available as `body`). The closed vocabulary (`not_found`/404,
 * `integration_revoked`/404|403, `turn_conflict`/409, `hitl_conflict`/409,
 * `validation`/400) is documented in the bridge docs' Errors table — switch
 * on `err.code` (a revoked connection is `integration_revoked`).
 */
export class BridgeException extends Error {
  /** The HTTP status code. */
  readonly statusCode: number;
  /** The raw response body text. */
  readonly body: string;
  /** Stable error code from the typed detail envelope (undefined when the
   *  detail is a plain string). */
  readonly code?: string;

  constructor(statusCode: number, body: string, code?: string) {
    super(`HTTP ${statusCode}: ${body}`);
    this.name = "BridgeException";
    this.statusCode = statusCode;
    this.body = body;
    this.code = code;
  }

  /** Decode a raw error body into a BridgeException — the typed
   *  `{detail: {code, message}}` envelope yields `code`; a plain-string (or
   *  non-JSON) detail leaves it undefined. */
  static from(statusCode: number, body: string): BridgeException {
    let code: string | undefined;
    try {
      const detail = (JSON.parse(body) as { detail?: unknown }).detail;
      if (
        detail !== null &&
        typeof detail === "object" &&
        typeof (detail as { code?: unknown }).code === "string"
      ) {
        code = (detail as { code: string }).code;
      }
    } catch {
      code = undefined;
    }
    return new BridgeException(statusCode, body, code);
  }
}

/** Strip one trailing CR so `\r\n`-framed lines match the Kotlin
 *  `readUTF8Line` contract. */
function stripTrailingCarriageReturn(line: string): string {
  return line.endsWith("\r") ? line.slice(0, -1) : line;
}

/**
 * Build the HMAC signature headers for a signed request, mirroring the
 * server's canonical form:
 *   METHOD\n<path>\n<timestamp>\n<raw_body>
 *
 * @param secret The plaintext API secret configured on the bridge instance.
 * @param method HTTP method (POST/GET/...).
 * @param path The API path component after the integration id, with a
 *   leading "/" (e.g. "/sync").
 * @param rawBody The exact request body bytes the signature covers.
 * @param timestamp Override the epoch-second timestamp (mainly for tests).
 * @returns The X-Api-Signature and X-Api-Timestamp headers.
 */
export function signRequest(
  secret: string,
  method: string,
  path: string,
  rawBody: Buffer,
  timestamp: number = Math.floor(Date.now() / 1000),
): Record<string, string> {
  if (!secret) {
    throw new Error("apiSecret is required to sign a request.");
  }
  const ts = String(timestamp);
  const canonical =
    method.toUpperCase() + "\n" + path + "\n" + ts + "\n" + rawBody.toString("utf8");
  const digest = crypto.createHmac("sha256", secret).update(canonical).digest("hex");
  return { "X-Api-Signature": digest, "X-Api-Timestamp": ts };
}

/**
 * Client for the Health Assistant Bridge two-way API proxy (Node/TypeScript
 * twin of the Kotlin `BridgeClient`). Every route in `bridge-api.schema.json`
 * has exactly one method here (writes included); list routes return
 * `ReadEnvelope<T>` and single reads return their typed component. Every
 * request is HMAC-signed when `apiSecret` is set, through the one private
 * `request()`/`signedHeaders()` pair.
 *
 * ## Retry matrix
 *
 * Two request classes, selected by the private `request()`'s `retry` option:
 *
 * - **Retried** (default): reads (`getStatus`, every typed getter),
 *   `/sync`, and idempotent mutations (Phase-6 writes keyed on
 *   `client_request_id` / `id`, notification read/dismiss, session rename),
 *   plus the read-only voice-input {@link transcribe} POST (audio is
 *   ephemeral server-side — a replay just re-transcribes).
 *   429/5xx answers and transient fetch failures are retried with
 *   full-jitter backoff (up to `maxRetries` attempts). Retrying is safe
 *   because a replay either converges (idempotent writes) or was never
 *   applied.
 * - **Never retried**: the AI turn POSTs — {@link chat}, and every stream
 *   that goes through {@link requestLines} (`POST /ai/chat/stream` via
 *   {@link chatStream} and `POST /ai/sessions/{id}/resume` via
 *   {@link resumeStream}). A turn POST is not idempotent: replaying it
 *   after a transport failure duplicates the user message and the LLM spend
 *   (and a partially-delivered answer cannot be resumed mid-stream). Those
 *   paths are single-attempt by construction: a 429/5xx response and any
 *   network failure — including one before the request was dispatched —
 *   surface to the caller without a second attempt. **Recovery is starting
 *   a NEW turn** (re-send the message, or {@link resumeStream} for a
 *   HITL continuation); the server-side single-flight turn lock keeps that
 *   new turn from colliding with one that is still running.
 */
export class HealthAssistantBridgeClient {
  private baseUrl: string;
  private integrationId: string;
  private apiSecret?: string;
  private timeoutMs: number;
  private maxRetries: number;

  constructor(baseUrl: string, integrationId: string, options: BridgeClientOptions = {}) {
    this.baseUrl = baseUrl.replace(/\/$/, "");
    this.integrationId = integrationId;
    this.apiSecret = options.apiSecret;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.maxRetries = options.maxRetries ?? DEFAULT_MAX_RETRIES;
  }

  private get apiUrl(): string {
    return (
      this.baseUrl +
      "/api/v1/integrations/health_assistant_bridge/api/" +
      this.integrationId
    );
  }

  // --- discovery / ingest ------------------------------------------------

  /**
   * Two-tier status probe. Without an `apiSecret` it is the unsigned
   * pre-pairing probe — the server answers the minimal
   * `{status, server_time}` shape. With `apiSecret` set the request is
   * HMAC-signed and returns the full discovery payload: cursor, latest
   * SDK versions, frontend origin, server version, and the
   * `bridge_features` flags.
   */
  async getStatus(): Promise<BridgeStatus> {
    const data = await this.json<BridgeStatus>("GET", "/status");
    if (data.latest_sdks?.ts && data.latest_sdks.ts !== SDK_VERSION) {
      console.warn(
        "[Health Assistant Bridge] Notice: You are using SDK version " +
          SDK_VERSION +
          ", but the latest available is " +
          data.latest_sdks.ts +
          ". Please consider updating.",
      );
    }
    return data;
  }

  /**
   * Fetch the signed official catalog + device catalog + bound overlay.
   *
   * A 404 (`feature_disabled` on an older server or with the kill-switch off)
   * is treated as unreported: callers fall back to the bundled device catalog.
   * Unknown response fields are ignored.
   */
  async getCatalog(): Promise<CatalogResponse> {
    return this.json<CatalogResponse>("GET", "/catalog");
  }

  /** Ask the Health Assistant AI to map unrecognized metrics. */
  async requestMapping(metrics: MetricMappingRequest[]): Promise<MapResponse> {
    const payload: MapRequest = { unmapped_metrics: metrics };
    return this.json<MapResponse>("POST", "/map", this.body(payload));
  }

  /** Push data into the Health Assistant platform. */
  async syncData(payload: SyncRequest): Promise<SyncResponse> {
    return this.json<SyncResponse>("POST", "/sync", this.body(payload));
  }

  /** Read the unified incremental-sync delta. */
  async getChanges(
    limit?: number,
    since?: string,
    types?: string,
  ): Promise<ChangesResponse> {
    return this.json<ChangesResponse>(
      "GET",
      this.query("/changes", { limit, since, types }),
    );
  }

  // --- observations / biomarkers ----------------------------------------

  /** List observations, newest first. */
  async readObservations(params: {
    biomarker?: string;
    limit?: number;
    since?: string;
    until?: string;
  } = {}): Promise<ReadEnvelope<ObservationPoint>> {
    return this.json<ReadEnvelope<ObservationPoint>>(
      "GET",
      this.query("/observations", params),
    );
  }

  /** Read the latest observation per biomarker. */
  async readObservationsLatest(
    limit?: number,
  ): Promise<ReadEnvelope<ObservationPoint>> {
    return this.json<ReadEnvelope<ObservationPoint>>(
      "GET",
      this.query("/observations/latest", { limit }),
    );
  }

  /** List biomarkers with their summary counts. */
  async readBiomarkers(limit?: number): Promise<ReadEnvelope<BiomarkerSummary>> {
    return this.json<ReadEnvelope<BiomarkerSummary>>(
      "GET",
      this.query("/biomarkers", { limit }),
    );
  }

  /**
   * Stored glucose CGM summary analytics for the bound patient.
   *
   * A 404 (`feature_disabled`) or absent `surface_flags.cgm_analytics` means
   * the server does not expose analytics; callers keep their raw glucose curve.
   * Unknown response fields are ignored.
   */
  async getCgmAnalytics(params: {
    days?: number;
    start_date?: string;
    end_date?: string;
    biomarker_code?: string;
    timezone?: string;
    very_low?: number;
    low?: number;
    high?: number;
    very_high?: number;
  } = {}): Promise<CGMResponse> {
    return this.json<CGMResponse>("GET", this.query("/analytics/cgm", params));
  }

  // --- clinical reads ----------------------------------------------------

  /** List medications. */
  async readMedications(limit?: number): Promise<ReadEnvelope<Medication>> {
    return this.json<ReadEnvelope<Medication>>(
      "GET",
      this.query("/medications", { limit }),
    );
  }

  /** List allergies. */
  async readAllergies(
    limit?: number,
    active?: boolean,
  ): Promise<ReadEnvelope<Allergy>> {
    return this.json<ReadEnvelope<Allergy>>(
      "GET",
      this.query("/allergies", { active, limit }),
    );
  }

  /** List immunizations. */
  async readVaccines(limit?: number): Promise<ReadEnvelope<Vaccine>> {
    return this.json<ReadEnvelope<Vaccine>>(
      "GET",
      this.query("/vaccines", { limit }),
    );
  }

  /** List clinical events. */
  async readClinicalEvents(
    limit?: number,
    status?: string,
  ): Promise<ReadEnvelope<ClinicalEventSummary>> {
    return this.json<ReadEnvelope<ClinicalEventSummary>>(
      "GET",
      this.query("/clinical-events", { limit, status }),
    );
  }

  /** Read one clinical event. */
  async readClinicalEvent(eventId: string): Promise<ClinicalEventDetail> {
    return this.json<ClinicalEventDetail>(
      "GET",
      `/clinical-events/${eventId}`,
    );
  }

  /** List doctors. */
  async readDoctors(limit?: number): Promise<ReadEnvelope<Doctor>> {
    return this.json<ReadEnvelope<Doctor>>(
      "GET",
      this.query("/doctors", { limit }),
    );
  }

  // --- clinical writes ---------------------------------------------------

  /** List medication dose events. */
  async readDoses(limit?: number): Promise<ReadEnvelope<MedicationDoseEvent>> {
    return this.json<ReadEnvelope<MedicationDoseEvent>>(
      "GET",
      this.query("/doses", { limit }),
    );
  }

  /** Record a dose. A duplicate client_uuid returns the existing row. */
  async createDoseEvent(
    request: DoseEventCreateRequest,
  ): Promise<MedicationDoseEvent> {
    return this.json<MedicationDoseEvent>(
      "POST",
      "/dose-events",
      this.body(request),
    );
  }

  /** Create a medication. */
  async createMedication(request: MedicationCreateRequest): Promise<Medication> {
    return this.json<Medication>("POST", "/medications", this.body(request));
  }

  /** Update a medication. */
  async updateMedication(
    medicationId: string,
    request: MedicationUpdateRequest,
  ): Promise<Medication> {
    return this.json<Medication>(
      "PUT",
      `/medications/${medicationId}`,
      this.body(request),
    );
  }

  /** Delete a medication. */
  async deleteMedication(medicationId: string): Promise<DeleteResult> {
    return this.json<DeleteResult>(
      "DELETE",
      `/medications/${medicationId}`,
      this.emptyBody(),
    );
  }

  /** Create an allergy. */
  async createAllergy(request: AllergyCreateRequest): Promise<Allergy> {
    return this.json<Allergy>("POST", "/allergies", this.body(request));
  }

  /** Update an allergy. */
  async updateAllergy(
    allergyId: string,
    request: AllergyUpdateRequest,
  ): Promise<Allergy> {
    return this.json<Allergy>(
      "PUT",
      `/allergies/${allergyId}`,
      this.body(request),
    );
  }

  /** Delete an allergy. */
  async deleteAllergy(allergyId: string): Promise<DeleteResult> {
    return this.json<DeleteResult>(
      "DELETE",
      `/allergies/${allergyId}`,
      this.emptyBody(),
    );
  }

  /** Create an immunization. */
  async createVaccine(request: VaccineCreateRequest): Promise<Vaccine> {
    return this.json<Vaccine>("POST", "/vaccines", this.body(request));
  }

  /** Update an immunization. */
  async updateVaccine(
    vaccineId: string,
    request: VaccineUpdateRequest,
  ): Promise<Vaccine> {
    return this.json<Vaccine>(
      "PUT",
      `/vaccines/${vaccineId}`,
      this.body(request),
    );
  }

  /** Delete an immunization. */
  async deleteVaccine(vaccineId: string): Promise<DeleteResult> {
    return this.json<DeleteResult>(
      "DELETE",
      `/vaccines/${vaccineId}`,
      this.emptyBody(),
    );
  }

  /** Create a clinical event. */
  async createClinicalEvent(
    request: ClinicalEventCreateRequest,
  ): Promise<ClinicalEventDetail> {
    return this.json<ClinicalEventDetail>(
      "POST",
      "/clinical-events",
      this.body(request),
    );
  }

  /** Update a clinical event. */
  async updateClinicalEvent(
    eventId: string,
    request: ClinicalEventUpdateRequest,
  ): Promise<ClinicalEventDetail> {
    return this.json<ClinicalEventDetail>(
      "PUT",
      `/clinical-events/${eventId}`,
      this.body(request),
    );
  }

  /** Delete a clinical event. */
  async deleteClinicalEvent(eventId: string): Promise<DeleteResult> {
    return this.json<DeleteResult>(
      "DELETE",
      `/clinical-events/${eventId}`,
      this.emptyBody(),
    );
  }

  /** Append an occurrence to a clinical event. */
  async addClinicalEventOccurrence(
    eventId: string,
    request: ClinicalEventOccurrenceRequest,
  ): Promise<ClinicalEventDetail> {
    return this.json<ClinicalEventDetail>(
      "POST",
      `/clinical-events/${eventId}/occurrences`,
      this.body(request),
    );
  }

  /** Create a doctor. */
  async createDoctor(request: DoctorCreateRequest): Promise<Doctor> {
    return this.json<Doctor>("POST", "/doctors", this.body(request));
  }

  /** Update a doctor. */
  async updateDoctor(
    doctorId: string,
    request: DoctorUpdateRequest,
  ): Promise<Doctor> {
    return this.json<Doctor>("PUT", `/doctors/${doctorId}`, this.body(request));
  }

  /** Delete a doctor. */
  async deleteDoctor(doctorId: string): Promise<DeleteResult> {
    return this.json<DeleteResult>(
      "DELETE",
      `/doctors/${doctorId}`,
      this.emptyBody(),
    );
  }

  // --- examinations ------------------------------------------------------

  /** List examinations. */
  async listExaminations(limit?: number): Promise<ReadEnvelope<ExaminationSummary>> {
    return this.json<ReadEnvelope<ExaminationSummary>>(
      "GET",
      this.query("/examinations", { limit }),
    );
  }

  /** Create an examination. */
  async createExamination(request: ExaminationCreate): Promise<ExaminationCreated> {
    return this.json<ExaminationCreated>(
      "POST",
      "/examinations",
      this.body(request),
    );
  }

  /** Read one examination. */
  async readExamination(examId: string): Promise<ExaminationDetail> {
    return this.json<ExaminationDetail>("GET", `/examinations/${examId}`);
  }

  /** Edit an examination's notes or date. */
  async updateExamination(
    examId: string,
    request: ExaminationUpdateRequest,
  ): Promise<ExaminationDetail> {
    return this.json<ExaminationDetail>(
      "PUT",
      `/examinations/${examId}`,
      this.body(request),
    );
  }

  /** Delete an examination. */
  async deleteExamination(examId: string): Promise<DeleteResult> {
    return this.json<DeleteResult>(
      "DELETE",
      `/examinations/${examId}`,
      this.emptyBody(),
    );
  }

  /** Upload a document to an examination. */
  async uploadExaminationDocument(
    examId: string,
    request: DocumentUploadRequest,
  ): Promise<DocumentUploadResult> {
    return this.json<DocumentUploadResult>(
      "POST",
      `/examinations/${examId}/documents`,
      this.body(request),
    );
  }

  /** List an examination's documents. */
  async listExaminationDocuments(
    examId: string,
  ): Promise<ReadEnvelope<DocumentSummary>> {
    return this.json<ReadEnvelope<DocumentSummary>>(
      "GET",
      `/examinations/${examId}/documents`,
    );
  }

  /** Read an examination's extraction log entries. */
  async listExaminationLogs(examId: string): Promise<ExtractionLogEntry[]> {
    return this.json<ExtractionLogEntry[]>(
      "GET",
      `/examinations/${examId}/logs`,
    );
  }

  /** Read an examination's extraction status. */
  async getExaminationStatus(examId: string): Promise<ExamExtractionStatus> {
    return this.json<ExamExtractionStatus>(
      "GET",
      `/examinations/${examId}/status`,
    );
  }

  // --- documents ---------------------------------------------------------

  /** List documents across examinations. */
  async listDocuments(
    examinationId?: string,
    limit?: number,
  ): Promise<ReadEnvelope<DocumentSummary>> {
    return this.json<ReadEnvelope<DocumentSummary>>(
      "GET",
      this.query("/documents", { examination_id: examinationId, limit }),
    );
  }

  /** Read one document summary. */
  async readDocument(docId: string): Promise<DocumentSummary> {
    return this.json<DocumentSummary>("GET", `/documents/${docId}`);
  }

  /** Upload a standalone document (not attached to an examination). */
  async createDocument(
    request: DocumentUploadRequest,
  ): Promise<DocumentUploadResult> {
    return this.json<DocumentUploadResult>(
      "POST",
      "/documents",
      this.body(request),
    );
  }

  /** Correct a document's metadata. */
  async updateDocument(
    docId: string,
    request: DocumentUpdateRequest,
  ): Promise<DocumentSummary> {
    return this.json<DocumentSummary>(
      "PATCH",
      `/documents/${docId}`,
      this.body(request),
    );
  }

  /** Cross-entity search over the bound patient's records (min 3 chars). */
  async searchRecords(
    q: string,
    types?: string,
    limit?: number,
  ): Promise<SearchResponse> {
    return this.json<SearchResponse>(
      "POST",
      "/search",
      this.body({ q, types, limit }),
    );
  }

  /** Read the merged, newest-first patient timeline (opaque cursor). The
   *  filters travel in the signed body so access logs never record care
   *  dates or the cursor's embedded record id. */
  async readTimeline(params: {
    cursor?: string;
    type?: string;
    from?: string;
    to?: string;
    limit?: number;
  } = {}): Promise<ReadEnvelope<TimelineItem>> {
    return this.json<ReadEnvelope<TimelineItem>>(
      "POST",
      "/timeline",
      this.body(params),
    );
  }

  /** List the bound patient's outbound access grants. */
  async listGrants(): Promise<ReadEnvelope<GrantSummary>> {
    return this.json<ReadEnvelope<GrantSummary>>("GET", "/grants");
  }

  /** Revoke one of the bound patient's access grants (idempotent). */
  async revokeGrant(grantId: string): Promise<GrantSummary> {
    return this.json<GrantSummary>("DELETE", `/grants/${grantId}`);
  }

  /** Render the deterministic visit summary (signed body parameters). */
  async readSummary(params: SummaryRequest = {}): Promise<SummaryResponse> {
    return this.json<SummaryResponse>("POST", "/summary", this.body(params));
  }

  /** List the bound patient's share links (never tokens). */
  async listShareLinks(): Promise<ReadEnvelope<ShareLinkSummary>> {
    return this.json<ReadEnvelope<ShareLinkSummary>>("GET", "/share-links");
  }

  /** Create a frozen share link (passcode returned once). */
  async createShareLink(
    request: ShareLinkCreateRequest,
  ): Promise<ShareLinkCreated> {
    return this.json<ShareLinkCreated>(
      "POST",
      "/share-links",
      this.body(request),
    );
  }

  /** Revoke one of the bound patient's share links. */
  async revokeShareLink(linkId: string): Promise<ShareLinkSummary> {
    return this.json<ShareLinkSummary>("DELETE", `/share-links/${linkId}`);
  }

  /** Download the stored file bytes. */
  async getDocumentContent(docId: string): Promise<Uint8Array> {
    return this.bytes("GET", `/documents/${docId}/content`);
  }

  /** Download a rendered page preview. */
  async getDocumentPreview(docId: string, page?: number): Promise<Uint8Array> {
    return this.bytes("GET", this.query(`/documents/${docId}/preview`, { page }));
  }

  /** Read a document's extracted text. */
  async getDocumentText(docId: string): Promise<DocumentText> {
    return this.json<DocumentText>("GET", `/documents/${docId}/text`);
  }

  /** Read a document's extraction status. */
  async getExtractionStatus(docId: string): Promise<DocumentExtractionStatus> {
    return this.json<DocumentExtractionStatus>(
      "GET",
      `/documents/${docId}/extract/status`,
    );
  }

  /** Start document extraction. */
  async triggerExtraction(docId: string): Promise<ExtractionJob> {
    return this.json<ExtractionJob>(
      "POST",
      `/documents/${docId}/extract`,
      this.emptyBody(),
    );
  }

  /** Delete a document. */
  async deleteDocument(docId: string): Promise<DeleteResult> {
    return this.json<DeleteResult>(
      "DELETE",
      `/documents/${docId}`,
      this.emptyBody(),
    );
  }

  // --- AI ----------------------------------------------------------------

  /** List chat sessions. */
  async listSessions(): Promise<SessionListResponse> {
    return this.json<SessionListResponse>("GET", "/ai/sessions");
  }

  /** The session's messages (`GET /ai/sessions/{id}/messages`), newest
   * first. `limit` defaults to 200 server-side (max 500). */
  async getMessages(
    sessionId: string,
    limit?: number,
  ): Promise<MessagesResponse> {
    return this.json<MessagesResponse>(
      "GET",
      this.query(`/ai/sessions/${sessionId}/messages`, { limit }),
    );
  }

  /** Rename a session (`PATCH /ai/sessions/{id}`) — title non-blank, ≤ 200
   * chars (validated server-side). Idempotent, so the default retry policy
   * applies. Returns the renamed row. */
  async renameSession(sessionId: string, title: string): Promise<SessionRenameResult> {
    return this.json<SessionRenameResult>(
      "PATCH",
      `/ai/sessions/${sessionId}`,
      this.body({ title }),
    );
  }

  /** Delete a session (`DELETE /ai/sessions/{id}`). */
  async deleteSession(sessionId: string): Promise<SuccessAck> {
    return this.json<SuccessAck>(
      "DELETE",
      `/ai/sessions/${sessionId}`,
      this.emptyBody(),
    );
  }

  /** One non-streaming chat turn over `POST /ai/chat`. NEVER auto-retries
   * (`retry: false` — one dispatch): a replayed chat POST would duplicate the
   * user message and the LLM call. Recovery for a failed turn is starting a
   * NEW turn (see the class retry matrix). */
  async chat(message: string, sessionId?: string): Promise<ChatTurnResult> {
    const payload: Record<string, string> = { message };
    if (sessionId) {
      payload.session_id = sessionId;
    }
    const path = "/ai/chat";
    return this.json<ChatTurnResult>("POST", path, this.body(payload), {
      retry: false,
    });
  }

  /**
   * `POST /ai/chat/stream` — one streaming chat turn. Builds and signs the
   * `{message, session_id?}` body and yields the raw SSE lines via
   * {@link requestLines} (`data:` frames, empty separators, `:` comments).
   * Like every AI turn POST this is **never retried** (see the class retry
   * matrix): a failed turn is recovered by starting a NEW turn.
   */
  async *chatStream(message: string, sessionId?: string): AsyncGenerator<string> {
    const payload: Record<string, unknown> =
      sessionId === undefined ? { message } : { message, session_id: sessionId };
    yield* this.requestLines(
      "POST",
      "/ai/chat/stream",
      Buffer.from(JSON.stringify(payload), "utf8"),
    );
  }

  /** Voice input over `POST /ai/transcribe`: base64 `audio` + `mime` (a
   * full mime with parameters, e.g. `audio/webm;codecs=opus`, is
   * normalized and allowlisted server-side; oversize audio or a non-audio
   * mime is a typed 400 `validation`). The audio is **ephemeral**
   * server-side — transcribed and discarded, never persisted — so this is
   * read-only (a replay just re-transcribes) and the default retry policy
   * applies, unlike the AI turn POSTs (see the class retry matrix).
   * Counts toward the `/ai/*` rate budget. */
  async transcribe(audio: Uint8Array, mime: string): Promise<TranscriptionResult> {
    const request: TranscribeRequest = {
      data: Buffer.from(audio).toString("base64"),
      mime,
    };
    return this.json<TranscriptionResult>(
      "POST",
      "/ai/transcribe",
      this.body(request),
    );
  }

  /** Resolve a HITL proposal card. */
  async resolveTask(
    sessionId: string,
    proposalId: string,
    request: ResolveTaskRequest,
  ): Promise<ResolveTaskResult> {
    return this.json<ResolveTaskResult>(
      "POST",
      `/ai/sessions/${sessionId}/tasks/${proposalId}/resolve`,
      this.body(request),
    );
  }

  /**
   * `POST /ai/sessions/{id}/resume` — the HITL continuation turn after the
   * user resolved task cards. `messageId` selects which assistant message's
   * resolved tasks are summarized; `undefined` omits the field so the
   * server picks the most recent task-bearing message. Yields the raw SSE
   * lines via {@link requestLines}. Like every AI turn POST this is
   * **never retried** (see the class retry matrix): a failed resume is
   * recovered by starting a new turn.
   */
  async *resumeStream(
    sessionId: string,
    messageId?: string,
  ): AsyncGenerator<string> {
    const payload: Record<string, unknown> =
      messageId === undefined ? {} : { message_id: messageId };
    yield* this.requestLines(
      "POST",
      `/ai/sessions/${sessionId}/resume`,
      Buffer.from(JSON.stringify(payload), "utf8"),
    );
  }

  /** Backwards-compatible name for {@link resumeStream}. */
  async *resumeChatStream(
    sessionId: string,
    messageId?: string,
  ): AsyncGenerator<string> {
    yield* this.resumeStream(sessionId, messageId);
  }

  // --- notifications -----------------------------------------------------

  /** Read the notification inbox. */
  async getInbox(params: {
    category?: string;
    limit?: number;
    offset?: number;
    source?: string;
    status?: string;
  } = {}): Promise<InboxResponse> {
    return this.json<InboxResponse>(
      "GET",
      this.query("/notifications/inbox", params),
    );
  }

  /** Read the unread notification count. */
  async getUnreadCount(): Promise<UnreadCount> {
    return this.json<UnreadCount>("GET", "/notifications/unread-count");
  }

  /** Mark every notification read. */
  async markAllRead(): Promise<ReadAllResult> {
    return this.json<ReadAllResult>(
      "POST",
      "/notifications/read-all",
      this.emptyBody(),
    );
  }

  /** Mark one notification `read` or `dismiss`. */
  async markNotification(
    recipientId: string,
    action: "read" | "dismiss",
  ): Promise<StatusAck> {
    return this.json<StatusAck>(
      "PATCH",
      `/notifications/${recipientId}/${action}`,
      this.emptyBody(),
    );
  }

  /** List notification preferences. */
  async getPreferences(): Promise<ReadEnvelope<NotificationKind>> {
    return this.json<ReadEnvelope<NotificationKind>>(
      "GET",
      "/notifications/preferences",
    );
  }

  /** Toggle one notification preference. */
  async setPreference(
    kindId: string,
    enabled: boolean,
  ): Promise<PreferenceToggleResult> {
    return this.json<PreferenceToggleResult>(
      "PUT",
      `/notifications/preferences/${kindId}`,
      this.body({ enabled }),
    );
  }

  /** List notification triggers. */
  async listTriggers(
    limit?: number,
    offset?: number,
  ): Promise<ReadEnvelope<NotificationTrigger>> {
    return this.json<ReadEnvelope<NotificationTrigger>>(
      "GET",
      this.query("/notifications/triggers", { limit, offset }),
    );
  }

  /** Create a notification trigger. */
  async createTrigger(
    request: TriggerCreateRequest,
  ): Promise<TriggerCreateResult> {
    return this.json<TriggerCreateResult>(
      "POST",
      "/notifications/triggers",
      this.body(request),
    );
  }

  /** Delete a notification trigger. */
  async deleteTrigger(triggerId: string): Promise<DeleteResult> {
    return this.json<DeleteResult>(
      "DELETE",
      `/notifications/triggers/${triggerId}`,
      this.emptyBody(),
    );
  }

  // --- devices -----------------------------------------------------------

  /** List registered push devices. */
  async listDevices(): Promise<ReadEnvelope<MobilePushTarget>> {
    return this.json<ReadEnvelope<MobilePushTarget>>("GET", "/devices");
  }

  /** Register a push device (challenge round-trip). */
  async registerDevice(
    request: DeviceRegistrationRequest,
  ): Promise<DeviceRegistrationPending> {
    return this.json<DeviceRegistrationPending>(
      "POST",
      "/notifications/register-device",
      this.body(request),
    );
  }

  /** Confirm a push-device challenge. */
  async confirmDevice(
    request: DeviceConfirmRequest,
  ): Promise<DeviceConfirmResult> {
    return this.json<DeviceConfirmResult>(
      "POST",
      "/notifications/confirm-device",
      this.body(request),
    );
  }

  /** Unregister a push device. */
  async unregisterDevice(deviceId: string): Promise<DeviceDeleteResult> {
    return this.json<DeviceDeleteResult>(
      "DELETE",
      `/notifications/register-device/${deviceId}`,
      this.emptyBody(),
    );
  }

  // --- transport ---------------------------------------------------------

  /**
   * Line-by-line reading of a signed streaming response body (SSE): a
   * fetch-based reader (`response.body.getReader()` + `TextDecoder`) that
   * yields each raw line WITHOUT its newline — including empty separator
   * lines and `:` comment frames, matching the Kotlin SDK's `requestLines`
   * contract — so the caller parses the SSE framing itself. Requires a
   * `fetch` with streamable response bodies (Node >= 18; the SDK's
   * `engines` floor already guarantees it).
   *
   * Deliberately NO retry and NO whole-request timeout: the paths streamed
   * through this reader are AI turn POSTs, and a replay after a transport
   * failure would duplicate the turn — the user message and the LLM call —
   * so there is exactly one fetch: a 429/5xx answer throws
   * {@link BridgeException} before the first emission, and a mid-body
   * stream error surfaces to the consumer with no second request. Recovery
   * is the caller starting a NEW turn (see the class retry matrix).
   */
  async *requestLines(
    method: string,
    path: string,
    body?: Buffer,
  ): AsyncGenerator<string> {
    const rawBody = body ?? Buffer.alloc(0);
    const headers = this.signedHeaders(method, path, rawBody);
    const response = await fetch(this.apiUrl + path, {
      method: method,
      headers: headers,
      body: rawBody.length > 0 ? (rawBody as BodyInit) : undefined,
    });
    if (!response.ok) {
      throw BridgeException.from(response.status, await response.text());
    }
    if (!response.body) {
      return;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        pending += decoder.decode(value, { stream: true });
        let newline = pending.indexOf("\n");
        while (newline >= 0) {
          yield stripTrailingCarriageReturn(pending.slice(0, newline));
          pending = pending.slice(newline + 1);
          newline = pending.indexOf("\n");
        }
      }
      pending += decoder.decode();
    } finally {
      await reader.cancel().catch(() => undefined);
      reader.releaseLock();
    }
    if (pending.length > 0) {
      yield stripTrailingCarriageReturn(pending);
    }
  }

  private body(value: unknown): Buffer {
    return Buffer.from(JSON.stringify(value), "utf8");
  }

  private emptyBody(): Buffer {
    return Buffer.alloc(0);
  }

  private query(
    path: string,
    params: Record<string, string | number | boolean | undefined | null>,
  ): string {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null) {
        search.append(key, String(value));
      }
    }
    const qs = search.toString();
    return qs.length > 0 ? `${path}?${qs}` : path;
  }

  private async json<T>(
    method: string,
    path: string,
    rawBody?: Buffer,
    opts?: { retry?: boolean },
  ): Promise<T> {
    const response = await this.request(
      method,
      this.apiUrl + path,
      rawBody ?? Buffer.alloc(0),
      path,
      opts,
    );
    return (await response.json()) as T;
  }

  private async bytes(method: string, path: string): Promise<Uint8Array> {
    const response = await this.request(
      method,
      this.apiUrl + path,
      Buffer.alloc(0),
      path,
    );
    return new Uint8Array(await response.arrayBuffer());
  }

  private signedHeaders(method: string, path: string, rawBody: Buffer): Record<string, string> {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (this.apiSecret) {
      Object.assign(headers, signRequest(this.apiSecret, method, path, rawBody));
    }
    return headers;
  }

  private async request(
    method: string,
    url: string,
    rawBody?: Buffer,
    signPath?: string,
    opts?: { retry?: boolean },
  ): Promise<Response> {
    const headers =
      rawBody && signPath ? this.signedHeaders(method, signPath, rawBody) : {};
    const attempts = opts?.retry === false ? 1 : this.maxRetries;
    for (let attempt = 0; attempt < attempts; attempt++) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), this.timeoutMs);
      try {
        const response = await fetch(url, {
          method: method,
          headers: headers,
          body:
            rawBody && rawBody.length > 0
              ? (rawBody as BodyInit)
              : undefined,
          signal: controller.signal,
        });
        if (!response.ok && RETRYABLE_STATUS.has(response.status) && attempt + 1 < attempts) {
          await this.backoff(attempt);
          continue;
        }
        if (!response.ok) {
          throw BridgeException.from(
            response.status,
            await response.text(),
          );
        }
        return response;
      } catch (err) {
        if (attempt + 1 >= attempts || !this.isTransient(err)) {
          throw err;
        }
        await this.backoff(attempt);
      } finally {
        clearTimeout(timer);
      }
    }
    throw new Error("Request to " + url + " failed after " + attempts + " attempts.");
  }

  private isTransient(err: unknown): boolean {
    if (err instanceof Error) {
      const name = err.name;
      return name === "AbortError" || name === "TypeError" || name === "FetchError";
    }
    return false;
  }

  private backoff(attempt: number): Promise<void> {
    const wait = Math.min(BACKOFF_CEILING_MS, Math.pow(2, attempt) * 1000);
    const jitter = Math.random() * wait;
    return new Promise((resolve) => setTimeout(resolve, jitter));
  }
}
