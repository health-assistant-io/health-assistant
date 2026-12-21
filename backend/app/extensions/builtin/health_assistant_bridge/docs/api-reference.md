# API Reference

The bridge exposes **push** endpoints (`/status`, `/catalog`, `/map`, `/sync`)
and **read/management** endpoints (observations, biomarkers, CGM analytics,
examinations, and their documents) under one two-way API proxy:

```
{base_url}/api/v1/integrations/health_assistant_bridge/api/{integration_id}/{path}
```

`{integration_id}` is the bridge instance UUID (part of the URL, bound to one
patient). `{path}` selects the endpoint. All request/response bodies are JSON.

When an `api_secret` is configured, every path — `/map`, `/sync`, all
read/management routes, and the full `/status` discovery tier — requires an
HMAC signature; see [Authentication](authentication.md). `GET /status` alone
also answers **unsigned**, with a minimal liveness payload (least-privilege
by design: an unpaired client learns nothing beyond liveness + server time).

## Machine-readable schema (schema-first authoring)

The served surface is formalized as a published sub-API schema, extracted
from the provider's live route table and payload models
(`backend/scripts/export_bridge_schema.py` — the generator refuses to
restate; routes, request/response components, the typed error vocabulary,
the SSE stream event vocabulary and the `/status` feature-flag handshake
are all derived from code):

```
GET {base_url}/api/v1/integrations/health_assistant_bridge/schema
```

Authenticated (any logged-in user, like the documentation endpoint); carries
no secrets. Authoring loop: **change the provider → regenerate
the schema (`--update`) in the same commit → regenerate the SDK model layers
(`integrations/health-assistant-bridge/scripts/generate_{python_models.py,ts_models.mjs}`)**
— CI runs all three with `--check` and fails on drift. The cross-SDK
fixtures (`schema/fixtures.json`) are generated from the schema and consumed
unchanged by the python, TypeScript and Kotlin conformance suites: the
implementations may differ, the outputs may not. The Errors table below is
machine-pinned by the schema's extracted `BridgeError` vocabulary — adding a
code without the schema update fails CI.

---

## GET /status

Two-tier by design (least-privilege, not a compatibility leftover):

- **Unsigned** (no `X-Api-Signature`) — the pre-pairing connectivity probe
  (QR / paste-code flow). Returns only liveness + the server clock.
- **Signed** (HMAC over `GET\n/status\n<timestamp>\n<empty body>`) — the
  full discovery payload: sync cursor, latest SDK versions, frontend
  origin, server version, and the `bridge_features` flags clients gate on.

All three SDKs sign `/status` automatically once an `api_secret` is set, so
paired clients always see the full tier. Safe to call frequently.

**Headers:** none required for the unsigned probe; the signed tier needs the
standard `X-Api-Signature` + `X-Api-Timestamp` pair.

**Unsigned response (200):**

```json
{ "status": "active", "server_time": 1760000000 }
```

**Signed response (200):**

```json
{
  "status": "active",
  "server_time": 1760000000,
  "integration_id": "00000000-0000-0000-0000-000000000000",
  "last_synced_at": "2026-07-24T12:00:00Z",
  "cursor": "2026-07-24T12:00:00Z",
  "latest_sdks": { "python": "1.4.0", "ts": "1.4.0", "kotlin": "0.6.0" },
  "frontend_base_url": "http://localhost:3000",
  "server_version": "1.2.0",
  "bridge_features": ["exam_enrichment", "ai_assistant", "ai_streaming", "device_catalog", "cgm_analytics"],
  "surface_flags": ["timeline", "search", "summary", "share_links", "grants", "catalog", "cgm_analytics"]
}
```

| Field | Tier | Type | Notes |
|---|---|---|---|
| `status` | both | string | `"active"` when the instance is healthy. |
| `server_time` | both | int | Server clock (epoch seconds) — resync a skewed client clock before signing (the replay window is ±5 min). |
| `integration_id` | signed | string (uuid) | The instance UUID. |
| `last_synced_at` | signed | string\|null | ISO 8601 of the last successful `/sync`. `null` before the first sync. |
| `cursor` | signed | string\|null | The sync cursor the client last pushed. Use this to bound incremental scraping. |
| `latest_sdks` | signed | object\|null | The Python/TS/Kotlin SDK versions the server advertises (from `manifest.json`). Compare against your client's `SDK_VERSION` and warn the user on mismatch. |
| `frontend_base_url` | signed | string\|null | The server's frontend/PWA origin — "Open in browser" deep links over the connection the client already holds. |
| `server_version` | signed | string\|null | The server's own version. Display only — capability gating uses `bridge_features`, never version math. |
| `bridge_features` | signed | string[] | Closed feature-flag vocabulary clients gate on — see below. Empty/absent on older servers: every gated feature degrades to its fallback. |
| `surface_flags` | signed | string[]\|absent | The **enabled** operator kill-switch surfaces: `timeline`, `search`, `summary`, `share_links`, `grants`, `catalog`, `cgm_analytics`. Present (possibly empty) on current servers; absent on older servers, where clients keep the per-route `404 feature_disabled` fallback. |

### `surface_flags` (runtime kill-switches)

These are the runtime values of the routes behind `BRIDGE_*_ENABLED`, not
capabilities. A paired client resolves the whole set in this one signed
request and must not call a route whose name is absent. An empty list means
every gated surface is off; an absent key means the server does not report,
so the client probes once and treats `404 feature_disabled` as off. A later
handshake that adds a name is a normal re-enable.

### `bridge_features` vocabulary

A closed set — the server only ever advertises flags from this table:

| Flag | Since | Gates |
|---|---|---|
| `exam_enrichment` | 2026-10-10 | Enriched exam list/detail — card fields, per-section counts, the `GET /examinations/{id}` detail projection. |
| `ai_assistant` | R7 Phase 1 | The `/ai/*` chat paths — sessions, messages, non-streaming chat, HITL resolve. |
| `ai_streaming` | R7 Phase 2 | `POST /ai/chat/stream` (SSE), and since WS4 the HITL continuation `POST /ai/sessions/{id}/resume` (same stream family). |
| `device_catalog` | 2026-12-20 | The signed `GET /catalog` route — verified official integration catalog + embedded device catalog + bound-scope installed overlay. Gate on the route (`404 feature_disabled`) or `surface_flags.catalog`; an older server omits both and the client uses its bundled device catalog. |
| `cgm_analytics` | 2026-12-21 | The signed `GET /analytics/cgm` route — server-computed CGM glucose summary analytics for the bound patient (same `schemaVersion: 1` payload as the web endpoint). Gate on `surface_flags.cgm_analytics` and the route (`404 feature_disabled`); an older server omits both and the client treats analytics as unavailable while keeping its raw glucose curve. |

**Rule:** adding a flag on the server requires updating this table in the
same commit. Absence is meaningful — a client must treat a missing flag as
"feature unavailable" and degrade gracefully, never error.

---

## GET /catalog

Signed official integration catalog + device catalog + the bridge instance's
installed/enabled overlay. Flattened — there is no `catalog` envelope.
**HMAC required** (`GET\n/catalog\n<timestamp>\n<empty body>`), like every
route except the unsigned `GET /status` liveness probe. Behind the
`BRIDGE_CATALOG_ENABLED` kill-switch (default **off**): when off it answers
`404 feature_disabled`; an older server that predates the route answers
`404/400 feature_disabled` or omits `surface_flags.catalog` (old proxy maps
the unknown route to `400 validation`), and the client treats the catalog as
unreported and falls back to its bundled device catalog.

**Response (200):**

```json
{
  "schemaVersion": 1,
  "feature": "device_catalog",
  "catalogVersion": "2026-12-19.1",
  "catalogDigest": "sha256:<hex of the verified signed catalog>",
  "catalogEtag": "sha256:<hex of the canonical response minus catalogEtag>",
  "generatedAt": "2026-12-19T00:00:00Z",
  "integrations": [
    {
      "id": "withings", "version": "1.1.0", "tier": "Official",
      "installed": true, "enabled": true,
      "updateAvailable": false, "requiresCoreUpgrade": false,
      "incompatible": false, "revoked": false,
      "compat": { "apiVersion": "extension/v1", "kindVersion": 1, "kind": "connector" },
      "display": { "title": "Withings", "summary": "…", "description": null, "changelog": null, "locales": {} }
    }
  ],
  "devices": { "schemaVersion": 1, "devices": [ … ] },
  "installed": [ { "integrationId": "withings", "enabled": true, "status": "ACTIVE" } ]
}
```

| Field | Type | Notes |
|---|---|---|
| `schemaVersion` | int | `1`; additive fields keep `1`, breaking changes bump it. |
| `feature` | string | `"device_catalog"` — lets a client identify the payload without reading `surface_flags`. |
| `catalogVersion` / `generatedAt` | string | From the verified signed catalog. |
| `catalogDigest` | string | Same `sha256:<hex>` as the web `/api/v1/integrations/catalog` payload (the verified signed object). |
| `catalogEtag` | string | `sha256:<hex>` of the canonical response without `catalogEtag` — client cache keying. |
| `integrations[]` | object[] | Catalog entries with bundled-manifest permission truth (`capabilities`, `dataClasses`, `compat`, `display`, `icon`, …) and caller-scoped `installed`/`enabled`. `updateAvailable`/`requiresCoreUpgrade` are the T1 newer-version notice (a newer version arrives only with a core upgrade). `incompatible`/`revoked` refuse install/enable; `reasonKey` is a message key (never remote display text). |
| `devices` | object | Same embedded device-catalog shape as the web response: `{schemaVersion: 1, devices: [...]}` with per-route `platform`/`kind`/`status`, optional typed `companionApps`, optional `icon`/`notes`. |
| `installed[]` | object[] | `{integrationId, enabled, status}` for the bridge instance's own `(tenant_id, user_id, patient_id)` only — same user's other patients and other users' instances are excluded. `integrationId` is the catalog entry id (provider domain with `_` → `-`). |

**Scoping & safety:** the route resolves the bridge integration's scoped
principal and requires `patient:read` (`403` without it) and a bound patient
inside the credential's live read reach (`404` outside it — hidden, like a
missing row). The handler uses only the integration row's
`(tenant_id, user_id, patient_id)`; request input never selects a patient or
user. The response never contains tenant config, credentials/tokens, other
patients, PHI or raw remote error detail; catalog text is plain text. The
response budget is **≤256 KiB** — an oversize catalog answers typed
`503 catalog_unavailable`. Resolution failure (bad bundled signature/baseline)
answers the same typed `503 catalog_unavailable`, never a stack trace.

**Caching & compatibility:** the route and proxy currently emit no
`Cache-Control` header; a future server may optionally answer
`Cache-Control: private, max-age=300` (never shared caching). Conditional
`If-None-Match` is optional and the ETag is `catalogEtag`. Clients should
cache by `catalogEtag`/`catalogVersion` rather than relying on response
header caching. Unknown response fields are **ignored** (all
SDK model layers decode with extra-field tolerance). An old core that lacks
the route returns `404/400 feature_disabled` or omits `surface_flags.catalog`;
the client treats it as `ServerFeatures.Unreported` and keeps its bundled
`devices.json`/catalog. The generated Python/TS/Kotlin models are pinned by
the schema and fixture wall; the golden example lives at
`integrations/health-assistant-bridge/conformance/fixtures/catalog.json`.

---

## GET /analytics/cgm

Signed stored-glucose summary analytics for the bridge instance's bound
patient. The response is the **same schema-versioned payload as the web
`GET /api/v1/analytics/cgm` endpoint** (`schemaVersion: 1`). **HMAC required**
(`GET\n/analytics/cgm[?query]\n<timestamp>\n<empty body>`). Behind the
`BRIDGE_CGM_ANALYTICS_ENABLED` kill-switch (default **off**): when off the
route answers `404 feature_disabled`; `surface_flags.cgm_analytics` is
advertised only when on (older servers omit the route and the flag).
An older core/off flag → the client treats analytics as unavailable and keeps
the raw glucose curve, with no error UI. Unknown response fields are ignored.

**Query parameters** (all optional; validated identically to the web endpoint):

| Param | Type | Notes |
|---|---|---|
| `days` | integer | Window ending now UTC when no explicit bounds are given; default `14`, range `1..90`. |
| `start_date` / `end_date` | string | ISO-8601 date or datetime (naive UTC; date-only `end_date` covers the whole UTC day). Max span 90 days. |
| `biomarker_code` | string | LOINC code or slug (e.g. `2339-0` or `glucose`); omitted resolves the glucose family with Blood Glucose `2339-0` preferred and `glucose-fasting` (`2345-7`) fallback. |
| `timezone` | string | IANA timezone used for AGP binning; default `UTC`. |
| `very_low`, `low`, `high`, `very_high` | number | mg/dL threshold overrides satisfying `0 < veryLow < low < high < veryHigh <= 1000`; defaults `54`/`70`/`180`/`250`. |

`patient_id` is **not** accepted: the handler always uses the integration
row's bound `(tenant_id, patient_id)`; any request-supplied `patient_id` is
ignored. The route requires `clinical:read` on the scoped principal (`403`
without it) and a bound patient inside the credential's live reach (`404`
outside it — hidden like a missing row).

**Response (200):** same keys as the web endpoint — `schemaVersion: 1`,
`patientId`, `window`, `source`, `unit` (`"mg/dL"`), `thresholds`, `metrics`
(mean glucose, sample SD, CV%, GMI estimate, time in range/below/above,
hypo/hyper burden), `agp` (`available`, `reason`, minimums, days, coverage,
48 × 30-minute bins), `quality` and the informational `disclaimer`. An empty
window returns `200` with `metrics: null`, `agp.available: false`,
`agp.reason: "no_data"` and zeroed quality counts. The response is bounded by
the 200,000-reading query cap and the fixed 48-bin shape (well under the
catalog budget); it contains no secrets, credentials, tenant config or other
patients' data.

**Errors:** invalid parameters answer `400` with the typed envelope
`{detail: {code, message}}` using the same codes as the web endpoint:
`cgm_invalid_window`, `cgm_invalid_thresholds`, `cgm_invalid_timezone`,
`cgm_reading_limit_exceeded`, `cgm_biomarker_not_glucose` (see
[Errors](#errors)). Raw exception text is
never returned. The generated Python/TS/Kotlin models and SDK clients are
pinned by the schema and fixture wall; the golden response example lives at
`integrations/health-assistant-bridge/conformance/fixtures/cgm-analytics.json`.

---

## POST /map

Ask the Health Assistant AI to resolve raw metric names to standardized biomarker definitions. **Does not persist anything** — the client must show the proposed mappings to the user, confirm them, and cache them locally before the next `/sync`. See [AI Ontology Mapping](mapping.md).

**Request:**

```json
{
  "unmapped_metrics": [
    { "name": "Natrium (Na)", "code": null },
    { "name": "HCT", "code": null }
  ]
}
```

**Response (200):**

```json
{
  "mappings": [
    {
      "original_name": "Natrium (Na)",
      "action": "map_to_existing",
      "existing_biomarker_id": "uuid-of-sodium-record",
      "new_biomarker_name": null,
      "new_biomarker_code": null,
      "new_biomarker_coding_system": "loinc"
    },
    {
      "original_name": "HCT",
      "action": "create_new",
      "existing_biomarker_id": null,
      "new_biomarker_name": "Hematocrit",
      "new_biomarker_code": "20570-8",
      "new_biomarker_coding_system": "loinc"
    }
  ]
}
```

| `action` | Meaning | What the client does |
|---|---|---|
| `map_to_existing` | The LLM found a matching `BiomarkerDefinition` in the patient's catalog. | Use `existing_biomarker_id` on subsequent `/sync` records for this metric. |
| `create_new` | No existing match — the LLM proposes a new definition with a LOINC/SNOMED code. | Show the proposal to the user; on confirm, record `new_biomarker_*` and (optionally) have the backend create it via a `/sync` record carrying those fields. |

**Errors:** `400` with the typed `validation` envelope when the AI service is
unavailable or the payload is malformed; `422` on a Pydantic validation
failure. `/map` runs an LLM, so it draws from the same per-instance AI budget
as `/ai/*` (`HA_RATELIMIT_AI`, 30 requests / 5 minutes by default).

---

## POST /sync

Push observations and/or examinations into Health Assistant. The endpoint is **idempotent** — but only when you supply the right dedup keys (see below).

**Request — flat records (wearables / telemetry):**

```json
{
  "client_version": "1.2.0",
  "source_system": "smartwatch_extension",
  "cursor": "2026-07-24T12:00:00Z",
  "records": [
    {
      "type": "quantitative",
      "code": "8867-4",
      "coding_system": "loinc",
      "name": "Heart Rate",
      "value": 75.0,
      "unit": "bpm",
      "timestamp": "2026-07-24T11:00:00Z",
      "performer": "Apple Watch",
      "external_id": "health-connect:hr-sample-42:2026-07-24T11:00:00Z"
    }
  ]
}
```

**Request — grouped examinations (lab reports):**

```json
{
  "client_version": "1.2.0",
  "source_system": "health_portal_extension",
  "cursor": "2026-07-24T12:00:00Z",
  "examinations": [
    {
      "id": "report-12345",
      "date": "2026-07-24T00:00:00Z",
      "lab_name": "City General Hospital Laboratory",
      "category": "Biochemical Tests",
      "diagnoses": ["Hypertension"],
      "records": [
        {
          "type": "quantitative",
          "biomarker_id": "uuid-of-sodium-record",
          "code": "2951-2",
          "coding_system": "loinc",
          "name": "Sodium",
          "value": 145.0,
          "unit": "mmol/L",
          "timestamp": "2026-07-24T00:00:00Z",
          "reference_range": { "low": 137.0, "high": 147.0 },
          "interpretation": "INSIDE_LIMIT",
          "performer": "City General Hospital Laboratory"
        }
      ]
    }
  ]
}
```

**Response (200):**

```json
{
  "success": true,
  "metrics_synced": 2,
  "message": "Data synchronized successfully",
  "rejected": [],
  "mapping_gaps": [{ "code": "2711-0", "count": 1 }],
  "possible_duplicates": []
}
```

| Field | Type | Notes |
|---|---|---|
| `success` | bool | `true` on a clean ingest. |
| `metrics_synced` | int | Count of observations + telemetry records actually written. |
| `message` | string | Human-readable summary. |
| `rejected` | `{code, count}[]` | Rows dropped before storage, grouped by the row's own code (`null` when it carried none). No display text, timestamp or patient id. |
| `mapping_gaps` | `{code, count}[]` | Rows stored raw because no catalog mapping applied, grouped by code. |
| `possible_duplicates` | `{code, count}[]` | Rows kept alongside a same-time/same-code reading with another value, grouped by code. |

The three outcome lists are always present (empty when nothing applies) on the
success answer. A client built against an older core must tolerate their
absence; an older client ignores the extra keys.

**Errors:** a failed ingest is **not** a 200 — it answers a 4xx/5xx with the typed envelope `{"detail": {"code", "message"}}` (BRG-001). `400` on a malformed payload or a validation failure; `413` `payload_too_large` when the batch exceeds **1000 records** (flat `records` plus every examination's nested records — split the batch; BRG-005); `500` `io` on an internal failure. For compatibility the error body also carries `success: false` and `error_code` (the same code). Raw exception text is never returned.

### The Universal Data Contract

A `record` is one biomarker reading:

| Field | Type | Required | Notes |
|---|---|---|---|
| `type` | `"quantitative"` \| `"categorical"` | ✅ | `value` vs `value_string` / `value_codeable_concept`. |
| `biomarker_id` | string (uuid)\|null | ❌ | The resolved biomarker definition id from `/map`. Strongly recommended — without it the backend resolves by code/name heuristics. |
| `code` | string\|null | ❌ | The LOINC/SNOMED/custom code. |
| `coding_system` | string | ❌ | `loinc`, `snomed`, or `custom` (default). |
| `name` | string | ✅ | Display name from the portal. |
| `value` | float\|null | ❌ | Required for `type=quantitative`. |
| `value_string` | string\|null | ❌ | Free-text categorical result (no controlled vocabulary). |
| `value_codeable_concept` | `{coding:[{system,code,display}]}`\|null | ❌ | Coded categorical result for STATE biomarkers; the first coding's `system` + `code` must be one of the biomarker's allowed states. |
| `unit` | string\|null | ❌ | Unit (UCUM). |
| `timestamp` | string\|null | ❌ | ISO 8601 of the reading. Defaults to now. |
| `reference_range` | `{low, high}`\|null | ❌ | Reference range (FHIR `referenceRange`). |
| `interpretation` | string\|null | ❌ | e.g. `INSIDE_LIMIT`, `HIGH`. |
| `performer` | string\|null | ❌ | Display name of the source (lab, device). |
| `external_id` | string\|null | ❌ | Per-emitted-row identity: `UUIDv5(namespace, metadata.id + ":" + code/field + ":" + rowTime)`. One Health Connect record that emits several rows must send a distinct id per row. With it, a replay is deduped and a corrected value updates the matching row. |

An `examination` groups records under a lab report / visit:

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | string\|null | **strongly recommended** | The upstream's stable report id — **the dedup key**. Re-syncing the same `id` is a no-op. |
| `date` | string\|null | ❌ | The report/visit date. |
| `lab_name` | string\|null | ❌ | Maps to an Organization; created if missing. |
| `notes` / `patient_notes` | string\|null | ❌ | Clinician / patient notes. |
| `category` | string\|null | ❌ | Free text → resolved to a category concept. |
| `diagnoses` | string[] | ❌ | Problem list for this exam. |
| `impressions` | string\|null | ❌ | Radiology/clinical impressions. |
| `records` | `ClientRecord[]`\|null | ❌ | The nested biomarkers. |

### Cursor handling

The `cursor` in the request body is **opaque to the server** — it's stored as-is in `_sync_state.last_timestamp` and echoed back by `/status`. The client owns its meaning (typically the last scraped timestamp). Send the freshest cursor on each `/sync` so the next `/status` reports it. Stuck? Use the **Reset Sync Cursor** custom action (see [Troubleshooting](troubleshooting.md)).

### Deduplication & Idempotency

- **Grouped examinations**: dedup keys on `(tenant, patient, integration_id, examination.id)`. **Always pass the upstream's stable `id`** (the portal's `reportId` / `encounterId`) — without it every sync creates a duplicate exam. A re-pull of the same upstream file is a no-op: the exam and its nested records are skipped.
- **Flat records**: send `external_id` on every emitted row. Identity is `(patient, source integration, external_id)`: a replay is deduped and a corrected value updates the matching row. Without it the funnel falls back to matching timestamps + values — weaker, and a same-time/same-code row with another value is reported under `possible_duplicates`. For structured lab data, prefer grouped examinations with explicit ids.

## Read & management paths

These let a headless client (mobile app, CLI) **read** the bound patient's data
and **create** examinations / upload documents through the same single
connection identity. All are HMAC-gated when `api_secret` is set. Every
read resolves the integration's **scoped principal** (never the owner's whole
role) and requires the handler's read permission (`clinical:read`,
`document:read`, …); the bound patient must also remain inside the
credential's reach. A missing scope answers `403`, and a foreign patient
answers `404` — the same as a missing row, so existence does not leak.

### Response envelope (reads)

```json
{ "data": [ ... ], "cursor": "...|null", "cached_at": "2026-08-09T12:00:00Z" }
```

| Endpoint | Purpose |
|---|---|
| `GET /observations/latest?limit=` | **Latest value per biomarker** (dashboard cards) — FHIR observations and telemetry (heart rate / steps / SpO₂) merged, one row per biomarker, newest first. |
| `GET /observations?biomarker=&since=&until=&limit=` | Time series for one biomarker (charts). `biomarker` is the LOINC/SNOMED code **or slug**; `since`/`until` are ISO 8601; `limit` ≤ 500. Telemetry-flagged biomarkers (heart rate `8867-4`, steps `55423-8`, SpO₂ `59408-5`, …) are served from the telemetry store; all other biomarkers from FHIR observations. |
| `GET /biomarkers?limit=` | The patient's biomarker catalog (id, name, slug, code, coding system, unit, is_telemetry, reference range, value_type, info). `info` is the Markdown education text. Includes tenant-scoped + global (`tenant_id IS NULL`) definitions, ordered by name. |
| `GET /examinations?limit=` | The patient's examinations (newest first; `limit` ≤ 200; dateless exams sort **last**; soft-deleted exams excluded). Each item: `id`, `examination_date`, `notes`, `patient_notes`, `extraction_status`, `extraction_progress`, `diagnoses[]`, `category`, `lab_name`, `observation_count`, `medication_count`, `document_count`, `created_at`, `updated_at`. Counts cover **active** rows only — they always match what the section endpoints list. |
| `GET /examinations/{id}` | One examination's full detail. The list fields **plus** `impressions`, `error_message`, `external_id`, `observations[]`, `doctors[]`, `medications[]`, `clinical_events[]` (the health journeys this visit belongs to: `{id, title, status, reason}`). Each observation carries `raw_value`/`normalized_value`/`normalized_unit`, `value_string`, the flat `reference_range {low, high}` (row value falling back to the biomarker definition's min/max as `biomarker_reference_range_min/max`; FHIR-imported list-shaped ranges are flattened), `interpretation`, `relative_score`, `code`, `biomarker_id`/`biomarker_slug`/`biomarker_value_type`, `effective_datetime`, and `document_id` — everything a lab-results table needs. Soft-deleted exams read as not-found. |
| `POST /examinations` | Create an examination (offline-friendly). Idempotent on the client `id`. |
| `GET /examinations/{id}/documents` | Documents attached to an examination. |
| `POST /examinations/{id}/documents` | Upload a document for an examination (base64 JSON). Idempotent on the client id. |
| `GET /documents?examination_id=&limit=` | Patient-wide document list (newest first; `limit` ≤ 500, default 100). Optional `?examination_id=` narrows to one exam. |
| `GET /documents/{id}` | One document's metadata (filename, status, progress, `content_type`, `file_size`, `examination_id`). |
| `GET /documents/{id}/content` | The document's binary content (response body is the file's bytes; `Content-Type` from the filename). |
| `GET /documents/{id}/text` | The OCR-extracted Markdown text: `{id, extracted_text, status, truncated}` (capped at 512 KiB). |
| `GET /documents/{id}/preview?page=` | A JPEG page render for PDF/DICOM, or the stored bytes for images. `?page=` selects a page (default 0; clamped). `X-Total-Pages` + `X-Current-Page` headers carry the pagination metadata. |

**Observation item shape.** Every row in `/observations` and `/observations/latest`
carries the same fields regardless of source (FHIR or telemetry), so a client
never branches on source. Key fields: `effective_datetime`, `code` (FHIR
`{coding:[{system, code}]}`), `raw_value`/`normalized_value`/`normalized_unit`,
`reference_range` (**always the flat `{low, high}` object** — FHIR-list shaped
ranges are normalized server-side), `interpretation`, `relative_score`,
`biomarker_id`, `biomarker_slug`, `biomarker_value_type`
(`quantity`\|`state`), and for STATE biomarkers `value_string` /
`value_codeable_concept`. Telemetry rows synthesize the same shape from the
biomarker definition (slug → code/unit/range, `relative_score` computed from the
definition's reference range).

**Errors** follow the bridge convention: `ValueError` → HTTP 400 with a
human-readable `error` string (e.g. an `id` belonging to a different patient
returns *"Examination not found for this patient."*); unknown paths → HTTP 400.

### POST /examinations

```json
{
  "id": "client-generated-uuid-or-stable-id",
  "date": "2026-08-08T00:00:00Z",
  "lab_name": "City General Hospital Laboratory",
  "category": "Biochemical Tests",
  "notes": "Fasting panel",
  "patient_notes": "Minor fatigue",
  "diagnoses": ["Hypertension"],
  "impressions": null
}
```

**Response (200):** `{ "id": "<server uuid>", "external_id": "<your id>" }`.

**Idempotency:** the request flows through `examination_service.create_examination`
with `source_integration_id` + `external_id` = your `id`, so re-sending the same
`id` after a network blip returns the same examination — no duplicate.

### POST /examinations/{id}/documents

Upload a document as base64 JSON. The `id`/`client_request_id` makes it
idempotent via the existing document dedup key
`(tenant, patient, source_integration_id, external_id)` — a re-upload of the
same id returns the same row (no re-write, no OCR re-dispatch).

```json
{
  "id": "client-generated-id",
  "filename": "panel.pdf",
  "content_type": "application/pdf",
  "data": "<base64-encoded bytes>",
  "include_in_extraction": false
}
```

**Response (200):** `{ "id", "external_id", "filename", "status", "progress" }`.

**Limits:** the decoded payload must not exceed **25 MiB** (over → HTTP 400).
The filename extension must be on the upload allowlist (`pdf`, `png`, `jpg`,
`tiff`, `docx`, … — `svg`/`html`/`xml`/`js` are blocked). Set
`include_in_extraction: false` for headless uploads that should not trigger the
OCR/NLP pipeline.

### Document list + content paths

`GET /documents` (and `GET /documents/{id}`) return items with this shape:

```json
{
  "id": "<uuid>",
  "filename": "panel.pdf",
  "status": "uploaded",
  "progress": 0,
  "external_id": "client-id-or-null",
  "created_at": "2026-08-12T...",
  "content_type": "application/pdf",
  "file_size": 1024,
  "examination_id": "<uuid>|null"
}
```

`content_type` is MIME-guessed from the filename (null when unknown); `file_size`
is bytes on disk (null when the file is missing). Both are best-effort metadata
— the canonical content lives at `GET /documents/{id}/content`.

`GET /documents/{id}/content` returns the stored file's bytes as the response
body, with `Content-Type` from the filename. The bridge's HMAC credential
authenticates the call; `_bound_document` enforces that the doc belongs to the
bound patient (cross-patient → HTTP 400 *"Document not found for this patient."*).
Soft-deleted docs (`deleted_at IS NOT NULL`) are excluded everywhere.

`GET /documents/{id}/preview?page=N` returns:
- For images (`.png`/`.jpg`/`.jpeg`/`.webp`/`.gif`/`.bmp`): the stored bytes
  with their guessed MIME (no conversion).
- For PDF / DICOM: a JPEG page render via the same `convert_to_images`
  pipeline the PWA's document preview uses. `?page=N` selects the page
  (default 0; clamped to `[0, len(images))`). `X-Total-Pages` +
  `X-Current-Page` response headers expose the count.

**Kotlin SDK:** `BridgeClient.requestBytes(method, path)` materialises the body
of any signed request as `ByteArray` (throws `BridgeException` on non-2xx).
`getDocumentContent(id)` and `getDocumentPreview(id, page?)` are the typed
conveniences for the two binary paths.

### Clinical-record reads (Phase 3)

| Endpoint | Purpose |
|---|---|
| `GET /medications?limit=` | The bound patient's medication instances (newest by `start_date` desc). |
| `GET /allergies?active=&limit=` | The bound patient's allergy-intolerance instances. `active=true` (default) → only `clinical_status = ACTIVE`; `active=false` → full history. |
| `GET /vaccines?limit=` | The bound patient's immunizations (newest by `administered_at` desc). |
| `GET /clinical-events?status=&limit=` | Flat list of the bound patient's events (no nested relations). `?status=ACTIVE` filters to currently-active. |
| `GET /clinical-events/{id}` | Full nested detail (`to_dict()` shape — `type_details`, `examinations[]`, `observations[]`, `anatomy_links[]`, `occurrences[]`). |
| `GET /doctors?limit=` | The bound owner's tenant-wide doctor address book (doctors are not patient-scoped). |

Each list item mirrors the matching PWA response schema fields (id, status,
code/JSONB payload, dates, audit). All patient-scoped paths filter by the
integration's bound patient + tenant + `deleted_at IS NULL`. Cross-patient →
HTTP 400 *"not found for this patient."*

**Kotlin SDK:** typed readers `getMedications()`, `getAllergies(active)`,
`getVaccines()`, `getClinicalEvents(status)`, `getClinicalEventRaw(id)` (the
detail shape is rich — decode as needed), `getDoctors()`. All return
`ReadEnvelope<T>`.

### Mutations + extraction status (Phase 4)

| Endpoint | Purpose |
|---|---|
| `DELETE /examinations/{id}` | Hard-delete an examination + its documents (file unlink) + defensively clean orphan observations/medications. Patient-scoped. |
| `DELETE /documents/{id}` | Hard-delete a document (file unlink + row delete + observation cleanup). Patient-scoped. |
| `POST /documents/{id}/extract` | Trigger the OCR/NLP extraction pipeline (best-effort Celery dispatch — broker-down is swallowed). Returns `{job_id, message}`. |
| `GET /documents/{id}/extract/status` | Live `{id, status, progress, error_message}` for a document's extraction. |
| `GET /examinations/{id}/status` | Exam-level extraction state plus the per-document status array. |
| `GET /examinations/{id}/logs` | TaskLog entries for the exam + its documents (INFO/WARN/ERROR, stages, data payloads). |

### AI assistant (R7 Phase 1 — non-streaming)

Native chat over the integration identity. The actor is the integration's
owner (same audit identity as every bridge write); **every path pins the
patient context to the bound patient** — sessions of other patients are
invisible, and a client-supplied `session_id` that isn't owned by the
integration's user AND bound to its patient returns HTTP 404
(`not_found`). See [Errors](#errors) for the typed error contract.

**Rate limit:** all `/ai/*` paths share a per-integration budget of **30
requests / 5 minutes** (mirroring the web client's per-user AI budget).
Beyond it the proxy answers **HTTP 429** with a **`Retry-After`** header
(seconds until the fixed window rolls over). Server operators can override
the ceiling — or disable the bucket entirely (`0`) — through the
`HA_RATELIMIT_AI` setting, which governs the web and bridge AI budgets
together. Non-AI bridge paths are not affected by this bucket.

| Endpoint | Purpose |
|---|---|
| `GET /ai/sessions` | The owner's chat sessions for the bound patient, newest first: `{data: [{id, title, patient_id, updated_at}]}`. |
| `GET /ai/sessions/{id}/messages` | The session's messages, **newest first**: `{data: [{id, role, content, tasks, citations, created_at}]}`. `?limit=` caps the page (default 200, max 500) — this endpoint plus the stream's `session` frame cover history sync; unbounded reads are retired. `content` is `{"text": …}`; `tasks` carries HITL proposal cards (`proposal_id`, `task_type`, `title`, `status`, `proposed_payload`). |
| `POST /ai/chat` | One non-streaming chat turn. Body `{message, session_id?}` → `{message, session_id, success, message_id, tasks, citations}`. `message_id`/`tasks`/`citations` come from the turn's persisted assistant row (saved before the turn returns), so **HITL `tasks` cards render immediately without a messages refetch**; the max-iterations path (`success: false`, no assistant row) answers `message_id: null` with empty arrays. The commit-write-then-resolve contract is unchanged: the client still commits any proposed write through the canonical REST endpoint BEFORE resolving. Creates a session on the first turn (title auto-generated); `message` is capped at 8000 chars. The same prompt-injection guard as the PWA chat applies. |
| `POST /ai/chat/stream` | **The SSE twin** of the PWA `/stream` chat (Phase 2): same body, response is `text/event-stream` carrying the family vocabulary + health payload events (`session`, `delta`, `task`, `citation`, `interrupt`, `flow_finished`, `flow_failed`) — one JSON object per `data:` frame, byte-identical to what the web client renders. One streaming turn per session at a time (the shared single-flight lock; a concurrent turn → HTTP 409 `turn_conflict`). The stream holds its own DB session; the proxy passes the `StreamingResponse` through untouched. Mobile-grade transport (WS7): idle stretches emit a `: keep-alive` comment line every 15 s — SSE comments are mandated-ignorable, so consumers must filter for `data:` lines only; the response carries `Cache-Control: no-cache` + `X-Accel-Buffering: no` and is never gzipped. |
| `DELETE /ai/sessions/{id}` | Delete a chat session (scoped). |
| `PATCH /ai/sessions/{id}` | Rename a chat session. Body `{title}` (non-blank, ≤ 200 chars — same contract as the PWA `PATCH /ai-assistance/sessions/{id}`) → `{id, title, updated_at}`. Scoped like every other `/ai/*` path: foreign or cross-patient sessions return HTTP 404 `not_found`; a blank/oversized title returns HTTP 400 `validation`. |
| `POST /ai/sessions/{id}/tasks/{proposal_id}/resolve` | Record the human resolution of a HITL card. Body `{status: "confirmed"\|"dismissed", final_payload?, result?, error?}` → `{success, task}`. Same contract as the PWA endpoint: **the client commits any proposed write through the canonical REST endpoint BEFORE resolving** — this only records the outcome + the agent-awareness note. A repeat resolve fails with HTTP 409 `hitl_conflict`. |
| `POST /ai/sessions/{id}/resume` | **HITL continuation turn (WS4):** after resolving task cards via `.../resolve`, stream the agent's continuation — an SSE response in the same family vocabulary as `/ai/chat/stream` (`delta`/`task`/`citation`/`interrupt` + flow lifecycle; the agent may raise a new `interrupt` card, pausing the flow again). Body `{message_id?}` selects which assistant message's tasks are summarized (default: the most recent task-bearing message; selectors only — outcomes are read server-side from the tasks JSONB). Guards fire before the stream (foreign session → 404 `not_found`, malformed selector or blank guard → 400 `validation`) or inside it as a terminal `flow_failed` frame with `code:"guard"`. One streaming turn per session (the shared single-flight lock; a concurrent turn → HTTP 409 `turn_conflict`). Counts toward the `/ai/*` 30-per-5-min integration bucket. Same mobile-grade transport as `/ai/chat/stream` (WS7): `: keep-alive` comments every 15 s of idleness — ignore `:`-prefixed lines per the SSE spec — plus `Cache-Control: no-cache` + `X-Accel-Buffering: no`, never gzipped. |
| `POST /ai/transcribe` | **Voice input (WS10)** — speech-to-text parity with the PWA `/ai-assistance/transcribe`. Body `{data: base64, mime?}` (the documents base64 pattern); a full mime with parameters (`audio/webm;codecs=opus`) is normalized to the bare subtype before the **shared allowlist** (`audio/webm`, `audio/ogg`, `audio/mp4`, `audio/mpeg`, `audio/x-m4a`, `audio/wav`, `audio/x-wav`, `audio/flac` — the same `app/ai/assistance/stt.py` list the PWA checks; an absent mime defaults to `audio/webm`). The decoded audio is capped at `AI_STT_MAX_AUDIO_BYTES` (20 MiB default — the proxy's 40 MiB machine-body cap bounds the base64 envelope). Guards are typed 400 `validation`: missing/invalid base64, empty audio, a mime outside the allowlist, oversize audio. **The audio is ephemeral:** decoded in memory, streamed to the tenant's STT model (the same gateway task the PWA endpoint uses, resolved for the integration's owner — no patient pinning, transcription never reads or writes patient data), and discarded — no DB rows, no files, no object storage. The transcribed text runs through the same non-blocking prompt-injection guard (audit correlation) and the reply is `{text, success}` (`success` false when nothing was transcribed). An upstream STT failure answers HTTP 502 `stt_failed`. Counts toward the `/ai/*` 30-per-5-min bucket. |

Streaming: **landed for chat in Phase 2** — `POST /ai/chat/stream` returns
SSE (the proxy passes provider `StreamingResponse`s through) — and for the
HITL continuation in WS4 (`POST /ai/sessions/{id}/resume`). Branching
(edit/regenerate) and web-only card kinds remain future phases.

**Kotlin SDK:** typed wrappers exist for the chat paths — `chat(message,
sessionId?)` decodes the rich `ChatTurnResult` (never auto-retries) and
`getMessages(sessionId, limit?)` reads the paged history; `transcribe(audio,
mime)` covers voice input (read-only — retried like every idempotent call).
The generic `BridgeClient.requestText(method, path)` (or `request` for the
raw `HttpResponse`) covers everything else. The TypeScript SDK mirrors all
of them (`chat` / `getMessages` / `transcribe`).

**Retries (SDK behavior):** the SDKs never auto-retry the AI turn POSTs —
`POST /ai/chat`, `POST /ai/chat/stream`, and
`POST /ai/sessions/{id}/resume` travel as a single attempt (both the
Kotlin and TypeScript clients codify this as an explicit retry matrix).
A chat turn is not idempotent: replaying it after a transport failure
would duplicate the user message and the LLM call, and a partially
delivered SSE answer cannot be resumed — so a failed or interrupted turn
surfaces its error (typed `BridgeException` on 429/5xx) and the correct
recovery is to start a **new** turn (re-send the message, or
`.../resume` for a HITL continuation); the server-side single-flight
turn lock keeps that new turn from colliding with one that is still
running. `POST /ai/transcribe` is the exception by design: audio is
ephemeral server-side (a replay just re-transcribes), so it **keeps**
the retry policy. Everything else retries with full-jitter backoff on
429/5xx + transient network errors (reads, `/sync`, idempotent mutations
keyed on `client_request_id` / `id`, session rename, notification
read/dismiss) — so a 429 from the AI bucket above reaches the caller
with its `Retry-After` instead of being silently retried.

**Notes:**
- DELETEs are **hard** (matching the PWA endpoints). The bound patient filter
  rejects cross-patient attempts *before* any side effect.
- `POST /documents/{id}/extract` is idempotent — re-triggering an
  already-extracted doc re-runs OCR.
- The `error_message` on extraction status surfaces broker failures when the
  Celery dispatch couldn't even queue the task.

### Unified delta — `GET /changes` (Phase 5)

```
GET /changes?since=<ISO>&types=<csv>&limit=<int>
```

One round-trip replaces N per-type reads; powers the app's pull-to-refresh +
the 15-min wake-up poll.

- **`since`** (ISO 8601): the cursor from the previous poll's response. Default:
  now − 7 days (bounded first-pull window).
- **`types`** (CSV): subset of `medications,allergies,vaccines,clinical_events,documents,examinations`.
  Default: all six. Unknown names → HTTP 400.
- **`limit`** (int): per-type cap, max 2000, default 500.

**Response:**
```json
{
  "data": {
    "medications": [{"id": "...", "updated_at": "...", "status": "ACTIVE", "code_text": "...", "start_date": "..."}],
    "allergies":    [{"id": "...", "updated_at": "...", "clinical_status": "ACTIVE", "code_text": "..."}],
    "vaccines":     [{"id": "...", "updated_at": "...", "status": "completed", "administered_at": "..."}],
    "clinical_events": [{"id": "...", "updated_at": "...", "status": "ACTIVE", "title": "...", "onset_date": "..."}],
    "documents":    [{"id": "...", "updated_at": "...", "filename": "...", "status": "...", "examination_id": "..."}],
    "examinations": [{"id": "...", "updated_at": "...", "examination_date": "...", "extraction_status": "..."}]
  },
  "cursor": "<opaque; plain ISO, or '<updated_at>|<id>' when a type truncated>|null",
  "cached_at": "...",
  "since": "<the since the server used>",
  "truncated": {"medications": false, "allergies": false, "vaccines": false, "clinical_events": false, "documents": false, "examinations": false}
}
```

**Cursor semantics (BRG-002):** when every requested type fit under `limit`,
`cursor` advances to the batch's `max(updated_at)` and is a plain ISO string.
When a type hits `limit`, the server reads one extra row, sets that type's
`truncated` to `true`, and **holds the cursor at the last delivered row** — a
keyset token `"<updated_at>|<id>"` — so the next poll resumes exactly after it
and no row is skipped. Echo whatever `cursor` you get back as the next
`since` (plain ISO is still accepted, for pre-B0 clients). If several types
truncate at once the cursor is the earliest boundary, so a boundary row may be
re-delivered (idempotent) — but never skipped. A `null` cursor means nothing
changed — re-use the same `since`.

**Limitation:** deletions (soft or hard) are **not** represented in `/changes`.
A soft-deleted row updates `deleted_at` but the query filters on
`deleted_at IS NULL`; a hard-deleted row is gone. The client must periodically
do a full re-sync to discover deletions.

**Kotlin SDK:** `BridgeClient.getChangesRaw(since, types, limit)` returns the
raw JSON string (the response shape diverges from `ReadEnvelope<List<T>>` —
decode as a `JsonObject` with per-type arrays).

### Clinical-record mutations (Phase 6)

POST/PUT/DELETE for the resources Phase 3 made readable. Every
patient-scoped path re-verifies the tenant + patient via a `_bound_*`
loader *before* any side effect — a cross-patient attempt fails with
HTTP 400 before the service is called. Creates accept a client-supplied
`id` (or `client_request_id`) forwarded as `external_id`; re-push is a
no-op (the partial unique index `(source_integration_id, external_id)`
catches the duplicate).

```
POST    /medications                         create (idempotent on external_id)
PUT     /medications/{id}                    update fields
DELETE  /medications/{id}                    soft-delete (filtered out of reads)

POST    /allergies                           create
PUT     /allergies/{id}                      update
DELETE  /allergies/{id}                      soft-delete

POST    /vaccines                            create
PUT     /vaccines/{id}                       update
DELETE  /vaccines/{id}                       soft-delete

POST    /clinical-events                     create (returns to_dict() — rich + nested)
PUT     /clinical-events/{id}                update (returns to_dict())
DELETE  /clinical-events/{id}                soft-delete (sets deleted_at)
POST    /clinical-events/{id}/occurrences    log a recurrence (returns updated event)

POST    /doctors                             create (tenant-scoped, NOT patient-scoped)
PUT     /doctors/{id}                        update
DELETE  /doctors/{id}                        hard-delete
```

**Payload shape:** the create/update body is the resource's own JSON dict
(the same shape the corresponding Phase 3 read returns). Schema validation
happens inside the service layer; bad input → HTTP 400. Enum values: see
the Phase 3 read shapes — `AllergyCategory`/`AllergyCriticality`/
`AllergyClinicalStatus` are uppercase (`MEDICATION`, `HIGH`, `ACTIVE`);
`ImmunizationStatus` is lowercase (`completed`, `entered-in-error`,
`not-done`); `Medication.status` is uppercase (`ACTIVE`/`INTENDED`/…).

**Delete ack:** `{"id": "...", "deleted": true, "message": "..."}`.

**Kotlin SDK:** one `createX`/`updateX(id, payload)`/`deleteX(id)` per
resource (payload is a `JsonObject` built via `buildJsonObject`); clinical
events have a `Raw` variant because their `to_dict()` is rich + nested.

### Notification inbox + preferences + triggers (Phase 7)

Notifications are addressed to the **integration owner** (the user who
onboarded the connection), but the bridge credential is pinned to one patient:
`GET /notifications/inbox` is forced to the **bound patient** (`BRG-010`) and
ignores any caller-supplied `?patient_id=` — a leaked secret must not read
another patient's notifications. The other handlers key on `integration.user_id`
+ `integration.tenant_id`; `_bound_patient_id` is also used by
`GET /notifications/triggers` (biomarker-threshold rules).

```
GET    /notifications/inbox                  bound-patient inbox (patient_id ignored)
       ?status=&category=&source=&limit=&offset=
GET    /notifications/unread-count           {"unread_count": N}
PATCH  /notifications/{recipient_id}/read    {"status": "success"}
PATCH  /notifications/{recipient_id}/dismiss {"status": "success"}
POST   /notifications/read-all               {"status": "success", "marked_read": N}

GET    /notifications/preferences            full preferences hub listing
PUT    /notifications/preferences/{kind_id}  {"enabled": true|false}
       body: {"enabled": bool}

GET    /notifications/triggers               biomarker-threshold rules (bound patient)
POST   /notifications/triggers               create (rule_type required)
DELETE /notifications/triggers/{id}
```

`status`/`category`/`source` filter values follow the enum string values
(`status` is the lowercase `RecipientStatus`: `unread`/`read`/`dismissed`;
`category` is the lowercase `NotificationCategory`: `reminder`/`alert`/
`system`/…; `source` is the uppercase `NotificationSource`: `SYSTEM`/
`INTEGRATION`/…). `kind_id` is the canonical preferences id (`channel:PUSH`,
`source:INTEGRATION`, `integration:{iid}:{tid}`).

Medication / appointment reminders are NOT here — those live on the device
(the mobile app's WorkManager), so they fire even when the server is
unreachable. The bridge surfaces only server-side concepts (threshold rules
that need the data the server holds).

**Kotlin SDK:** `getNotificationInbox`, `getUnreadNotificationCount`,
`markNotificationRead/dismissed`, `markAllNotificationsRead`,
`getNotificationPreferences`, `setNotificationPreference(kindId, enabled)`,
`getNotificationTriggers`, `createNotificationTrigger(payload)`,
`deleteNotificationTrigger(id)`.

### Native push device registration (Phase 8)

One row per (user, device) registered for native push. Sibling to the
PWA's Web Push / VAPID subscriptions. The dispatcher fans out to every **active
(confirmed)** device on each emitted notification. UnifiedPush default
(self-hostable), FCM optional per-device.

**Registration is challenge-gated (`BRG-010`).** Accepting a caller-supplied
`endpoint_url` on the bridge credential without proof would let a leaked
`api_secret` redirect the owner's health notifications to an attacker endpoint.
So `POST /notifications/register-device` stores the endpoint **pending**, bound
to the calling integration, and the server pushes a one-time
`{"type":"endpoint_challenge","challenge":"<id>"}` to it (no PHI). It answers
**202** `{pending: true, challenge_id}`. The endpoint becomes a delivery target
only after the caller proves it received the challenge. A **daily capability
heartbeat** — re-registering an already-confirmed device with the same device
id and the same `endpoint_url` — refreshes `last_seen_at`,
`reminders_enabled` and `timezone` and answers **200** `{confirmed: true,
pending: false, device_id, platform}` without a new challenge. A changed
`endpoint_url` or a pending target still takes the challenge path, so a new
endpoint is never trusted without proof:

```
POST    /notifications/register-device       → 202 {pending, challenge_id}
        body: {device_id, platform, endpoint_url, encryption_pubkey?, app_version?, user_agent?}
POST    /notifications/confirm-device        → 200 {confirmed, device_id, platform}
        body: {challenge_id}
DELETE  /notifications/register-device/{device_id}  soft-deactivate (sign-out)
GET    /devices                              "Where am I signed in" list (masked)
```

`endpoint_url` must be an `https` URL for `unifiedpush` (≤2048 chars) or an FCM
token (≤4096 chars). The challenge is **single-use** and **integration-scoped**:
replaying it, presenting another integration's challenge, or an unknown value
answers **409 `challenge_invalid`**. Re-registering — including changing the
endpoint of an already-active device — resets it to pending with a fresh
challenge, so the previous endpoint stops receiving health notifications until
the new one is confirmed.

**Register payload:** `device_id` (client-stable per-install id), `platform`
(`unifiedpush` | `fcm`), `endpoint_url`, optional `encryption_pubkey`,
`app_version`, `user_agent`, `timezone`. `timezone` is an IANA zone name
(for example `Europe/Athens`); the server validates it against the tz
database and answers `400 validation` for an unknown zone. It is stored on
the device target and used to resolve that patient's reminder/escalation
occurrences; an absent field on re-registration keeps any stored zone, and a
patient with no device zone keeps the user → tenant → UTC fallback.
Re-registering the same `(user, device)` upserts.

**List response:** endpoint URLs are masked (`https://ntfy.example…`);
the bridge never echoes a reusable credential back. The dispatch task
reads the raw column server-side.

**Channel preference is honored upstream:** `notification_service.emit`
drops the PUSH `NotificationDelivery` row when the user has muted PUSH
for the notification's kind, so the dispatch task naturally skips.

**Kotlin SDK:** `registerDevice(DeviceRegistration(...))`,
`unregisterDevice(deviceId)`, `listDevices()`.

## Errors

Every bridge error is programmatically distinguishable — mobile branches on
a stable **code**, never on string-matching messages.

**Typed detail envelope.** When a guard fails, the proxy answers with the
HTTP status carried by the error and a JSON object detail:

```json
{
  "detail": {
    "code": "not_found",
    "message": "Chat session not found for this patient."
  }
}
```

**Code vocabulary (closed set).** Adding a new code requires updating this
table **in the same commit** — and the vocabulary is machine-pinned: the
published schema's `errors.codes` is extracted from the live
`BridgeError(...)` sites, so a code change without the schema regeneration
(`scripts/export_bridge_schema.py --update`) fails the CI drift gate:

| Code | HTTP | Raised when |
|---|---|---|
| `not_found` | 404 | A foreign or missing session / examination / document / clinical event / medication / allergy / vaccine / doctor / notification / device row, or a HITL proposal not visible to the session/tenant/user — patient-scoped isolation means "someone else's" and "doesn't exist" are indistinguishable by design. |
| `integration_revoked` | 404 / 403 | The **connection itself** is gone or off: `404` when the integration instance was deleted, `403` when it exists but is not `ACTIVE` (disabled / expired / errored) or its whole domain was disabled by an admin. Every route — including the unsigned `GET /status` probe — answers it, so the app can tell a genuine revocation apart from a generic `401` (HMAC / timestamp / replay) and purge local state. |
| `turn_conflict` | 409 | The session's single-flight turn lock is held — another chat/resume turn is already streaming (retry after it finishes; a new turn, not a replay). |
| `hitl_conflict` | 409 | The HITL proposal was already resolved (a repeat `resolve` call). |
| `validation` | 400 | Malformed input or a failed guard: blank/oversized `message`/`title`, malformed ids, invalid base64, the upload size cap, unknown `/changes` types, bad enum values, and the `/ai/transcribe` input guards (empty audio, a MIME outside the shared audio allowlist, audio beyond `AI_STT_MAX_AUDIO_BYTES`, an unresolvable STT target). |
| `stt_failed` | 502 | The upstream speech-to-text provider failed on `POST /ai/transcribe` (timeout, auth, non-2xx). The audio was not persisted — retry with a fresh recording. |
| `payload_too_large` | 413 | `POST /sync` carried more than 1000 records (flat + nested examination records). Split the batch. |
| `push_registration_forbidden` | — | _Retired:_ registration is now challenge-gated; see `challenge_invalid`. |
| `challenge_invalid` | 409 | `POST /notifications/confirm-device` with an unknown, already-used, or another integration's endpoint challenge (single-use, integration-scoped). |
| `hitl_write_forbidden` | 403 | `POST /ai/sessions/{id}/tasks/{proposal_id}/resolve` on a proposal whose kind resolver is not the read-only `record_only` (`ask_user`) — a write-kind or unknown-resolver row may only be resolved in the app. The guard denies by default. |
| `replay` | 401 | An identical signed request (same `X-Api-Signature` + `X-Api-Timestamp`) replayed inside the 10-minute window. Retry with a fresh timestamp. |
| `catalog_unavailable` | 503 | `GET /catalog` — the verified bundled catalog failed verification or the response exceeds the 256 KiB budget; the client falls back to its bundled device catalog. |
| `cgm_invalid_window` | 400 | `GET /analytics/cgm` — invalid `days` / `start_date` / `end_date`, `start >= end`, or a window wider than 90 days. |
| `cgm_invalid_thresholds` | 400 | `GET /analytics/cgm` — `very_low` / `low` / `high` / `very_high` not finite or not satisfying `0 < veryLow < low < high < veryHigh <= 1000`. |
| `cgm_invalid_timezone` | 400 | `GET /analytics/cgm` — `timezone` is not a known IANA timezone name. |
| `cgm_reading_limit_exceeded` | 400 | `GET /analytics/cgm` — the window holds more than 200,000 glucose readings. |
| `cgm_biomarker_not_glucose` | 400 | `GET /analytics/cgm` — an explicit `biomarker_code` is not in the closed CGM family (codes `2339-0`/`2345-7`; normalized slugs `glucose`, `blood-glucose`, `glucose-fasting`, `continuous-glucose`), including unknown selectors and webhook glucose `15074-8`. |

**Service-layer refusals.** The proxy also maps the host's domain errors (the
same typed class the web API answers): `403` `forbidden` when the integration's
scoped principal does not hold the read/write/AI permission a handler needs
(for example `clinical:read` on a patient record read, `clinical:write` on a
medication mutation, `document:write` on an upload/delete, or `ai:use` on
`/ai/*`), `404` `not_found`, `409` `conflict` and `400` `validation`. These
come from a domain-error mapping rather than a `BridgeError` site, so — like
`io` below — they are not part of the machine-extracted schema vocabulary.

Unexpected server-side failures answer `500` with the same envelope and the
charter `io` class; the raw exception text stays in the server log:

```json
{ "detail": { "code": "io", "message": "Internal processing error." } }
```

`io` is not a `BridgeError` site, so it is not part of the machine-extracted
schema vocabulary above.

**Legacy shape (older servers only).** This server no longer emits plain-string
details — an untyped provider `ValueError` now answers the typed `validation`
envelope with a stable message. Responses from **older servers** may still use
the historical plain-string detail:

```json
{ "detail": "Failed to generate preview image." }
```

The status is still 400; SDKs decode both shapes — `code` is
`null`/`undefined` for the plain-string form.

**SDK surfaces.** Kotlin: `BridgeException.code` plus the typed subclasses
`NotFoundException` (404), `TurnConflictException` (409/`turn_conflict`),
`HitlConflictException` (409/`hitl_conflict`), thrown from
`requestText` / `requestBytes` / `requestLines` / `chat`. A 404
`integration_revoked` arrives as `NotFoundException` with
`.code == "integration_revoked"`; branch on `code`, not the subclass. TypeScript:
`BridgeException.code` (switch on it — there are no subclasses), thrown
from `request` / `requestLines`. The generated `BridgeErrorCode` union /
`Literal` (Python) and `BRIDGE_ERROR_CODES` include the new code.

**Relationship to SSE `flow_failed` frames.** Errors raised *before* a
stream starts (isolation, lock, payload guards) are the HTTP errors above.
Errors raised *inside* a streaming turn stay **in-band**: the stream ends
with a terminal `flow_failed` frame carrying its own `code`
(`error_type` — `guard`, `connection`, `timeout`, `rate_limit`, …) and the
HTTP status remains 200. That frame vocabulary is unchanged by this
contract and documented with the stream endpoints above.

## See also

- [Overview](overview.md)
- [AI Ontology Mapping](mapping.md) — the `/map` workflow in depth.
- [Authentication](authentication.md) — the HMAC gate on `/map` and `/sync`.
- [Troubleshooting](troubleshooting.md).