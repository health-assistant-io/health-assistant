# Integrations Framework

Health Assistant includes a pluggable Integrations Framework inspired by Home Assistant. It allows users to securely connect third-party platforms (like wearables, labs, or notifications) through one extension surface. Developers: the **Integration SDK doc set** starts at [`sdk/overview.md`](sdk/overview.md).

The framework implements the family extension charter: extensions are
versioned artifacts with **declared** capabilities, gated at registration,
and tiered by provenance — **T0** declarative data (no code), **T1**
bundled code reviewed and shipped with the product, **T2** imported code
in a sandboxed subprocess, **T3** external processes (MCP). Imported
third-party code never runs in-process. Health ships bundled T1
connectors today and persists the **imported source lane** (T2/T3) end to
end — see [the source lane](#the-imported-extension-source-lane).

---

## Architecture Highlights

1. **Pluggable & Modular**: Each integration lives in its own isolated folder under `backend/app/extensions/builtin/`. The core platform discovers them dynamically.
   > **Scope boundary:** the Integrations Framework is for **per-provider
   > inbound sync** — connecting one specific platform (a wearable, a lab, a
   > hospital portal) that has its own OAuth, polling, or push model. It is
   > deliberately **not** a general-purpose public REST gateway; external
   > REST consumers use the [FHIR R4 facade](fhir-r4-facade.md) with OAuth2
   > + SMART scopes. See [API Access Layers](api-layers.md) for the
   > layer-by-audience breakdown.
2. **Two-Tiered Enablement**:
   - **System Admins** determine if an integration is globally available to the platform.
   - **Users** connect their individual accounts, provide credentials, and control sync preferences. Users can create **multiple instances** of the same integration (e.g., tracking two separate IoT scales).
3. **Dynamic Schema Setup (Config Flow)**: Instead of hardcoding forms in React, integrations expose a JSON Schema. The frontend dynamically generates the setup UI.
4. **Dynamic Documentation Trees**: The framework supports both simple (`README.md`) and complex, multi-page documentation structures. Complex integrations can define a `docs/docs-tree.json` file, which the backend parses and serves to the frontend to render interactive, nested navigation menus directly within the application.
5. **Unified Sync Engine**: A background Celery beat fires `sync_active_integrations` every 60 seconds. Each `UserIntegration` row has its own `sync_interval` (default 15 min) — the beat checks each integration's `last_synced_at + sync_interval` and skips the ones that aren't due yet. Per-integration dedup is enforced via a Redis lock (`sync_lock:{integration_id}`, `SET NX EX 600`) so overlapping beats **or a manual Sync Now** don't double-write Observations/telemetry. Sync cursors and health are **rows** in `integration_sync_state` (one per stream/cursor key), and backoff is data: a failed sync writes `next_retry_at` from the provider's `Retry-After` or an exponential streak, and the next beat reads that column (see [typed errors](sdk/reference.md#the-15-extension-error-codes)). Both the background task and the manual sync endpoint delegate to a shared `IntegrationSyncService.run_sync` pipeline: pull → **ingest funnel** (`services/integration/integration_ingest.py`: observations → biomarker-map/dedup/telemetry-split, documents → document pipeline, appointments → clinical-event surface) → catalog proposals → HITL proposals → notifications → push → flush cursors + stream health → log → commit. Each opt-in stage runs only when the extension's manifest declares the matching charter capability (`push`, `notify`, `chat-tools`) or data class (`document`, `clinical_event`, …) — declared data, gated at registration; provider methods are never probed.
6. **Secure Webhook + API Proxy Routing**: The system provides dedicated inbound routes for integrations that push or two-way-sync data:
   - `POST /api/v1/integrations/{domain}/webhook/{integration_id}` — HMAC-authenticated machine route. A `webhook_secret` is **auto-provisioned at instance creation** (shown once; stored Fernet-encrypted) and is **mandatory** — the UUID routes but never authenticates. Signature: HMAC-SHA256 over the raw body (`X-Webhook-Signature*`); add `X-Webhook-Timestamp` for the replay-proof canonical scheme. Webhook success/failure triggers the same notification dispatch as `run_sync`.
   - `ANY /api/v1/integrations/{domain}/api/{integration_id}/{path}` — generic two-way proxy, HMAC-authenticated with the instance's `api_secret` (`X-Api-Signature` HMAC-SHA256; `X-Api-Timestamp` for replay protection). The UUID identifies the instance but never authenticates it — secret-less traffic is rejected with 401 (fail-closed). See [API.md → Integrations](api.md#integrations); see [the signed routes](sdk/reference.md#endpoints-the-apiv1integrations-prefix)).
   - The HMAC algorithm for both routes lives in a single SDK module — `integrations.sdk.webhook_security` (`verify_hmac_signature`, `verify_canonical_signature`, `get_signature_header`; see [webhook signature verification](sdk/authoring-and-configuration.md#webhook-signature-verification-reusable-helpers)).
7. **Tool Exposure Contract**: Integrations declare the `chat-tools` capability in their manifest and implement `get_tools()` on their provider to expose LangChain tools to the chat assistant. The platform tool aggregator (`app/ai/tools/aggregator.py`; see [tool exposure](sdk/authoring-and-configuration.md#tool-exposure-for-the-chat-assistant)).
8. **Notification Exposure Contract**: Integrations declare the `notify` capability and implement `get_notifications()` on their provider to emit rich, event-driven notifications (threshold alerts, HITL prompts, daily summaries, anomaly flags with action buttons + DisplayBlocks). The platform calls these hooks from `run_sync` and the webhook handler after observations are persisted. Providers can additionally declare their notification **kinds** statically via `get_notification_types()` so users can toggle individual kinds on/off without losing the rest — surfaced in a per-integration "Notifications" tab + the central `/notifications/settings` hub. Each notification carries a backend-stamped `payload.preferences` hint so users can mute a kind inline from the notification itself. Three filter layers compose (per-source ∩ per-channel ∩ per-integration-instance-type); see [notifications](sdk/authoring-and-configuration.md#notifications-event-driven-rich-actionable)).
9. **Secret Encryption**: Integrations declare secret config fields via `get_secret_fields()`; the SDK encrypts them at rest (Fernet); see [secrets](sdk/authoring-and-configuration.md#secret-encryption-at-rest)).
10. **Integration-Driven Write Hooks (Clinical Events & Examinations)**: Integrations can opt-in to pull longitudinal records — FHIR `Condition` / `EpisodeOfCare` (clinical events) and FHIR `Encounter` (examinations) — alongside observations, by declaring the `clinical_event` / `examination` data classes in their manifest's `itemSchema` and implementing the matching `pull_*` hooks. The platform's `run_sync` pipeline checks each declaration, resolves a service-context actor from the integration's owning user (`integration_actor.resolve_integration_actor`), and writes each record through the canonical service (`clinical_event_service.create_event` / `examination_service.create_examination`) — same RBAC, same audit provenance, same tenant scoping as interactive UI writes. Dedup is automatic when the provider sets `external_id` on the payload (partial unique index on `(tenant_id, patient_id, source_integration_id, external_id)` enforces it at the DB layer); see [write hooks](sdk/authoring-and-configuration.md#clinical-events--examinations-write-hooks)).
11. **Catalog Proposal Contributions**: Integrations declare the `catalog_proposal` data class and implement `pull_catalog_proposals` to contribute new catalog entries — biomarker definitions, medication catalog rows, taxonomy concepts, and typed concept edges. The platform's `run_sync` pipeline auto-applies each proposal through `catalog_proposal_service.apply_proposal`, which routes by kind to the canonical write service and stamps `ConceptProvenance.INTEGRATION` on `ConceptEdge.source` (plus a `meta_data["_provenance"]` tag on biomarkers — the model has no dedicated column). Idempotent per kind (slug for biomarkers/concepts, name for medications, endpoints for edges), so re-syncs are no-ops. Closes the gap left by `ConceptProvenance.INTEGRATION` (declared in the enum but unwritten before this hook); see [catalog proposals](sdk/authoring-and-configuration.md#catalog-proposals-auto-applied)).
12. **Integration HITL Proposals (Human-in-the-Loop Review)**: Integrations can opt-in to queue writes for human review instead of auto-applying them — by declaring the `hitl_proposal` data class and implementing `pull_hitl_proposals` (+ optional `handle_proposal_resolution` callback). Each proposal persists as a row in the one `proposals` table (`source='extension'`, `source_ref` = the integration instance, `kind_id` → the seeded `proposal_kinds` contract vocabulary) with status `proposed`. The owner (or a tenant admin) resolves via three endpoints — `GET /api/v1/integrations/instance/{id}/proposals`, `GET .../proposals/{id}`, `POST .../proposals/{id}/resolve` — and on approve the resolver validates the payload against the kind's contract schema and delegates to the kind's resolver: the same `apply_proposal` path as #11 for catalog kinds, or the canonical clinical service for the four patient-record kinds (`create_event`, `create_examination`, `add_medication`, `add_biomarker_to_examination`). Dedup via a tenant-scoped `dedup_key` partial unique index keeps re-syncs from spamming the inbox. The closed state machine is `proposed → approved → applied` (or `failed` / `rejected` / `expired` / `superseded`), and resolve is idempotent — a repeated decision returns the stored result, a conflicting one is 409. See [HITL proposals](sdk/authoring-and-configuration.md#hitl-proposals-human-review).
13. **Document Pull (Opt-in Document Ingestion)**: Integrations that can deliver document bytes upstream — a hospital portal integration pulling scanned lab reports, a fax-to-email gateway, a wearable companion app syncing ECG printouts — declare the `document` data class and implement `pull_documents` to hand them to the platform's OCR + LLM extraction pipeline. The platform's `run_sync` pipeline routes each `DocumentPull` spec through `document_service.ingest_document_bytes` — the same canonical ingestion path the UI upload endpoint uses — and fires the OCR Celery task when requested. Two per-sync caps (`INTEGRATION_MAX_DOCS_PER_SYNC = 20`, `INTEGRATION_MAX_DOC_BYTES_PER_SYNC = 50 MiB`) protect against runaway providers. Documents can be linked to a pulled examination via `examination_external_id` (resolved against the exams pulled in the same sync) and categorized via `category_concept_slug` (resolved via the catalog). When the provider sets `external_id` on the spec, the platform dedups at the DB layer via a partial unique index on `(tenant_id, patient_id, source_integration_id, external_id)` — the same pattern as #10's events/exams; dedup hits return the existing row as-is (no re-file-write, no re-OCR); see [document pull](sdk/authoring-and-configuration.md#document-pull)).

---

## How It Works Under the Hood

### 1. Startup & Discovery
FastAPI initializes the `IntegrationRegistry` during startup. It scans the `backend/app/extensions/builtin/` folders, reads each `manifest.json`, and queries the database (`system_integrations` table) to see which discovered domains are marked `is_enabled=True`. Only enabled integrations have their Python classes loaded into memory.

### 2. User Configuration (Config Flow)
When a user clicks "Add Integration", the frontend requests `/api/v1/integrations/{domain}/config-flow`. The backend returns the JSON schema defined by the integration, and the frontend renders a dynamic form. 

### 3. Persistence & Security
The user's form inputs are saved in the `user_integrations.user_config` JSON column — **configuration only**. Secrets never live there: sealed credential material is one row per `(instance, kind)` in `integration_credentials` (at-rest cipher wrapper + `kid` fingerprint, scopes, expiry, `rotated_at`/`revoked_at`), and sync cursors/health are rows in `integration_sync_state`. A unique UUID is assigned to this connection. Flows that collect a credential slot override `BaseConfigFlow.store_credentials` — the submit endpoint calls it after the instance row exists and before commit, so a flow can seal the slot (and strip its transient carrier from `user_config`); a sealing failure aborts the whole submit rather than falling back to plaintext.

Because the system allows multiple instances of the same integration (e.g., configuring two different Webhook endpoints for two different phones), all instance management, deletions, syncs, and custom actions are routed via this `integration_id` (UUID) rather than the generic `domain`.

### 4. Background Syncing (Polling)
`celery_app.py` has a periodic beat (every 60 s) that triggers `sync_active_integrations` in `tasks.py`. This task loops through all active `UserIntegration` records whose `integration_sync_state.next_retry_at` gate has passed, loads their specific provider instance, and delegates to `IntegrationSyncService.run_sync` — the shared pipeline that runs (in order): runtime consent gate (official bundled providers — the current-digest declared capabilities must all be granted; missing consent refuses before any provider work) → credential gate → pull observations → **ingest funnel** (dedup, biomarker-map, telemetry-split, documents, appointments) → labs (opt-in `lab_report` providers — `pull_labs` through `ingest_labs`, deduped on tenant/patient/code/effective) → catalog proposals (opt-in) → HITL proposals (opt-in) → notifications → push → flush cursors + per-stream health → log → commit. Each integration's per-row `sync_interval` (default 15 min) gates whether the beat actually syncs. The manual Sync Now endpoint (`POST /api/v1/integrations/{id}/sync`) also delegates to `run_sync`.

**Per-integration dedup lock (audit C4):** `run_sync` acquires a Redis lock keyed `sync_lock:{integration_id}` via `SET NX EX 600` (sync hard timeout). If the lock can't be acquired (another worker or a manual sync is already running this integration), the sync is SKIPPED — no duplicate writes. The lock is released in a `finally` block; if the process crashes mid-sync, the 600 s TTL expires it. Redis-down degrades gracefully to the legacy always-sync mode but logs a warning.

**Backoff is data (`next_retry_at`):** when `run_sync` catches a typed `rate-limited` error carrying a `Retry-After` hint, it writes `next_retry_at` on every `integration_sync_state` row of that instance (the later of the hint and the exponential streak, capped at 1 h). A success resets `consecutive_failures` and clears the gate. The beat runs one query per cycle (`backoff_gate`) and skips instances whose retry gate is still in the future — no Redis cooldown key, no code-embedded state, and the manual Sync Now path reuses the same rows.

**Circuit breaker (derived from the same rows):** the error budget is a threshold of `5` consecutive failures on the stream rows; `record_failure` floors `next_retry_at` at `now + 900 s` once the threshold is reached. States are derived from `consecutive_failures` + `next_retry_at` (no parallel table or state):

- **closed** — below the threshold; normal backoff applies.
- **open** — threshold reached and the cooldown gate is still in the future. The beat skips with the typed `circuit_open` reason and `run_sync` returns a typed skipped result for non-manual runs, so a failing connector pauses retries without breaking the sync loop or pages.
- **half-open** — the cooldown elapsed. The next scheduled run is the single probe; **success closes** the breaker (resets `consecutive_failures` and clears `next_retry_at` on **every** sync-state row of the instance, including provider keyed cursor rows, while preserving cursor values), **failure re-arms** the open cooldown. A row with a spent failure budget but no timing columns at all is treated as half-open so it self-heals on the next run.
- **manual Sync Now** is an explicit operator probe and is allowed even while open (the Redis lock still serialises it), throttled to one probe per **60 s** per instance measured from the last failure timestamp; within the interval `run_sync` returns a typed skipped `circuit_probe_throttled` result and the sync endpoint maps circuit skips to typed `429 {code: "circuit_open" | "circuit_probe_throttled"}` (a lock-held skip keeps `409`; the vendor rate-limit backoff remains the backstop). A successful manual run closes the breaker on all rows and a failed one re-arms it.

Diagnostics code can call `circuit_state(row, now)`, `circuit_state_for_rows(rows, now)`, `is_circuit_open(value, now)`, `is_circuit_tripped(value, now)`, `circuit_snapshot(rows, now)` and the async `integration_circuit_snapshot(db, integration, now)` in `services/integration/integration_sync_state.py`; `stream_health` carries the derived `circuit_state` per stream row.

### 5. Webhooks (Push)
When a third party pushes data to the unique `/api/v1/integrations/{domain}/webhook/{integration_id}` URL, the framework intercepts it, loads the specific `UserIntegration` matching that UUID, **verifies the mandatory HMAC signature** (the UUID is only a routing key, never a credential), and hands the payload off to the provider's `handle_webhook()` (see [webhook handlers](sdk/authoring-and-configuration.md#webhook-handlers-opt-in-push)). Every bundled parser schema-validates its payload first (`app/extensions/builtin/webhook/validation.py`: bounded size/depth/nodes, section lists of objects, declared field types) and rejects an invalid delivery with a typed `protocol`/`invalid` error — the route persists a typed failure row (`error_class`) and answers `4xx` with `{"code", "message"}`. Nothing is swallowed: a malformed body, a hostile payload and a parser crash all become visible rows. Failures fire the same auth/data-failure escalation path (owner + tenant admins).

### 6. FHIR Normalization & Telemetry Split
Whether data is pulled or pushed, the framework expects the integration to return standardized FHIR `ObservationCreate` objects. The core engine handles saving these observations to the database and mapping them to the correct semantic Clinical Ontology (Biomarkers).

**Frequency-based routing (FHIR vs TimescaleDB):** observations linked to a `BiomarkerDefinition` flagged `is_telemetry=True` are routed to the `telemetry_data` TimescaleDB hypertable (heart rate, steps, etc.); everything else lands in the standard `fhir_observations` table. CGM-family glucose definitions cannot set `is_telemetry` — they stay in `fhir_observations` and are refused with typed `cgm_telemetry_not_supported` (see the CGM storage boundary below). This routing is the telemetry-split step inside `IntegrationSyncService.run_sync` (`apply_telemetry_split`), which is called by the background task and the manual sync endpoint (both via `run_sync`). The webhook handler inlines the same logic — the only persistence path not currently routed through `run_sync`, but the post-sync notification dispatch is now shared via `post_sync_notifications` (see `integration_sync_service.py`).

The helper stamps the `performer` reference (`Integration/<id>`) on FHIR rows that don't already have one, and emits one **long-format** `TelemetryDataModel` row per telemetry observation (`slug`/`value`/`unit`/`patient_id` columns) — uniform across every biomarker, no dedicated-column or JSONB-catch-all branching.

### 7. Interactive Documentation Rendering
When a user views an integration's details in the UI, the frontend requests `/api/v1/integrations/{domain}/documentation`. The backend checks the integration's root folder for a `docs/docs-tree.json`. If found, it parses the JSON tree and returns it alongside the requested markdown file. The frontend uses this metadata to dynamically render a sidebar navigation menu, allowing users to browse complex SDK references or setup guides without leaving the platform.


## CGM analytics (stored glucose observations)

`GET /api/v1/analytics/cgm` computes server-side glucose summary analytics from
existing `fhir_observations` readings (no separate CGM schema or migration):
canonical mg/dL with `mmol/L` converted through the glucose molar mass, mean,
sample standard deviation, CV%, time in range (default 70–180 mg/dL), time
below/above range, hypo/hyper burden episodes, a GMI estimate, and a 24-hour
Ambulatory Glucose Profile in the requested IANA timezone. Thresholds are
configurable per request within `0 < veryLow < low < high < veryHigh <= 1000`;
AGP is available only with at least 5 distinct local days and 70% coverage of
expected 5-minute readings (288/day). The endpoint is patient-scoped and
returns informational statistics with a disclaimer — no diagnosis or treatment
claims.

The CGM family is a closed server-side vocabulary over the definition's LOINC
code and normalized slug: codes `2339-0` (Blood Glucose) and `2345-7` (Fasting
Glucose), and lowercase kebab-case slugs `glucose`, `blood-glucose`,
`glucose-fasting` and `continuous-glucose`. Display names and aliases never
match. Biomarker responses expose an additive server-computed
`available_reports` list (`["cgm"]` for family definitions, `[]` otherwise) so
clients do not duplicate the predicate; an explicit `biomarker_code` outside
the family returns typed `400 cgm_biomarker_not_glucose`, while a family
selector with no matching data returns the normal empty-window `200`.

The Blood Glucose code `2339-0` (slugs `glucose`/`blood-glucose`) is preferred:
visible definitions first, then patient observations coded `2339-0` (matched by
linked definition id or LOINC code even when the row is mapped to another
definition, such as the shipped seed alias mapping to `glucose-fasting`). Only
when no `2339-0` definitions or observations exist does the source fall back to
`glucose-fasting` (`2345-7`), matching mapped and unmapped rows by definition
id or code. When the Dexcom connector is approved, its estimated glucose values
map to `2339-0` with mg/dL ↔ mmol/L normalization at ingest so they feed this
same analytics endpoint. Webhook glucose events carrying LOINC `15074-8` are
not part of the family and are not mapped by default (an explicit selector is
refused with `cgm_biomarker_not_glucose`).

**Canonical store and telemetry guard:** the canonical CGM store is
`fhir_observations` — durable clinical records with dedup, correction,
soft-delete, retention and access controls. `telemetry_data` is operational
TimescaleDB storage with 730-day drop-chunk retention and no foreign keys, RLS,
soft-delete or external identity. CGM-family definitions cannot enable
`is_telemetry` (`400 cgm_telemetry_not_supported` on create/update, both the
domain and catalog doors, plus proposal apply; AI ontology auto-create skips
the rejected definition with a warning and continues the batch; catalog
restore/import records a per-item failure when a telemetry row would be
relabelled onto a CGM code), and the `migrate_biomarker_data` task refuses a
legacy CGM-family row with `to_telemetry=true` (marking the migration failed)
rather than converting observations and hard-deleting the clinical rows. There
is no SQL union across the two stores; a future durable-stream migration that
gives telemetry dedup/retention/RLS parity is a separate follow-up, not a
silent storage swap.

The same server-computed payload is exposed to mobile over the signed bridge
as `GET analytics/cgm` (`_read_cgm_analytics`), behind
`BRIDGE_CGM_ANALYTICS_ENABLED` (default off → typed `404 feature_disabled`,
advertised as `surface_flags.cgm_analytics` and `bridge_features.cgm_analytics`).
It accepts `days` (1..90, default 14), `start_date`/`end_date`,
`biomarker_code`, `timezone`, and threshold overrides, requires
`clinical:read` and live bound-patient reach (403 without permission, hidden
404 outside reach), ignores any request `patient_id` (scoped strictly to the
integration row's tenant and bound patient), and maps invalid params or a
non-family `biomarker_code` to the same typed 400 codes passed through safely.
Old cores that omit the route or have the flag off are treated as analytics
unavailable; clients keep the raw glucose curve without error UI. The bridge
schema/OpenAPI/fixtures/models/SDK clients are regenerated with the golden
example at
`integrations/health-assistant-bridge/conformance/fixtures/cgm-analytics.json`;
that fixture is also the `CGMResponse` schema example and is validated against
the web endpoint's raw response in the backend tests.

**Adding a report:** report identifiers are a closed server vocabulary (today
`cgm`) computed purely from definition fields with no database lookup. The
declarative availability table lives in the neutral
`backend/app/services/biomarkers/report_registry.py` (one predicate per report
id, returned in declared order), so catalog serializers never import the
analytics domain. A new report is a server release that extends that registry
and adds a target to `frontend/scripts/generate-report-types.mjs` (schema
component → committed output file; `--check` gates every target), then a client
release that adds its registry entry (`label` key, icon, component) and renders
tabs from `available_reports`; clients ignore unknown ids and treat a missing
`available_reports` field (older core) as no report tab. Report UI stays native
per client; there is no shared report renderer.

## Adding a data source (connector framework)

Adding a connector is an **extension plus rows, never a migration**:

1. One directory under `backend/app/extensions/builtin/<name>/` with a manifest
   (declared capabilities + `itemSchema` data classes — registration gates on
   declarations, never on method probing).
2. Sync cursors and health are rows: the provider uses
   `self.get_cursor(integration, stream, key=..., default=...)` /
   `self.set_cursor(integration, stream, value, key=..., kind=...)` /
   `self.clear_cursor(...)`. `stream` is one of the closed data classes
   (`observations`, `documents`, `appointments`, `labs`, `telemetry`);
   `key` names a provider-scoped sub-cursor (a FHIR server pulls several
   resource types under `observations`); `kind` is `timestamp`, `page_token`,
   `etag` or `commit`. The engine hydrates the instance's buffer before the
   run and flushes it in the same transaction — a provider never touches
   `user_config` for state.
3. Credentials: `services/integration/integration_credentials.py` seals a payload under the
   instance id (`seal_credential`), reads it fail-closed (`read_credential`),
   rotates in place under the current key's `_kid` (`rotated_at`) and revokes
   (`revoke_credential`). For bundled official T1 providers, sealing stamps the
   official catalog binding (`_catalog_binding = official-t1`, manifest digest,
   secret-declaration digest) into the sealed payload and reads refuse an
   unstamped or stale official slot with the typed `CredentialError`. The boot
   backfill (`backfill_official_credential_bindings`, audited
   `integration.credential_binding_backfill`) idempotently stamps current
   bindings onto pre-H2 unstamped readable slots while skipping revoked and
   unreadable slots; baseline-reconciled pre-ledger slots stamped with the frozen
   baseline binding are accepted only until their next rotation/reauthorization,
   which stamps the current binding. OAuth `complete_oauth` may use the
   narrowly named `read_credential_for_reauthorization` to recover a client
   secret from a stale/unstamped slot (still failing closed on missing, revoked
   or unreadable credentials) and reseals current bindings; normal runtime
   reads/`require_credentials` stay strict and non-bundled/imported providers
   are unaffected. A revoked/unreadable/expired credential makes `run_sync`
   raise the typed `auth` error before any pull — the sync fails closed and the
   instance flips to `ERROR`. The config-flow seal path is
   `store_credentials` (called after the instance row exists, before commit).
4. OAuth connectors (the Withings pattern): the config flow sets
   `is_oauth = True` and the provider overrides `begin_oauth` /
   `complete_oauth` — the platform routes `/{domain}/oauth/start` and
   `/{domain}/oauth/callback` through them with a one-shot Redis `state`
   (`OAuthStateStore`). The token exchange/refresh ride the guarded
   transport and the WHOLE credential set (client secret + access/refresh
   pair) lives in ONE sealed `oauth2` slot whose `access_expires_at` /
   `refresh_expires_at` columns drive the refresh-before-pull gate: a due
   refresh reseals the slot in place, a failed refresh raises the typed
   `auth` error before any data call.
5. Every write goes through `services/integration/integration_ingest.py`:
   `ingest_observations` (biomarker mapping, dedup, telemetry split,
   mapping-gap recording), `ingest_telemetry` (slug registry + device
   registration + canonical units), `ingest_documents` (the canonical document
   pipeline, OCR via the AI gateway) and `ingest_appointments` (examinations +
   clinical events). Dedup keys are the 2026-07 convention: documents/exams/
   events/observations use `source_integration_id` + `external_id` (a
   corrected observation with the same identity updates its row; a replayed
   one writes nothing); observations without an upstream id fall back to their
   natural key and flag a same-time/same-code row with another value as a
   `possible_duplicate`; telemetry rows dedup on their natural key (patient,
   timestamp, metric identity/value or device).
6. Failures are typed: raise the charter codes (`auth`, `rate-limited`,
   `net-denied`, `protocol`, …). `run_sync` writes an
   `IntegrationSyncLog` row with `error_class` and updates
   `last_error_class`/`consecutive_failures`/`next_retry_at` on the stream
   rows. Providers never return an empty list to hide an error.

## Compatibility policy

Bundled integrations follow a **N-1 minor** compatibility policy: the host
supports the current minor and the immediately preceding minor of the
extension contract (`extension/v1`, kind version `1`), and a manifest outside
that range is refused with a typed incompatible message rather than silently
loaded. New bundled code ships with core upgrades; a catalog entry can only
advertise a newer bundled version as requiring a core upgrade. Data-model
changes stay additive within a minor.

When deciding where a new capability belongs, use this rule: **a new
capability ships as an integration when it talks to an external system,
brings its own data model, or can be optional**; if it is none of those and
is intrinsic to the record platform, it belongs in core. `extension_records`
(extension-owned data tables) is the future home for extension-owned data
and is deferred until a connector in scope needs it.

## Maintainer tooling: scaffold and conformance

Create a new bundled T1 integration skeleton (manifest, provider, config flow,
docs tree and pages, conformance smoke test, curated catalog entry and a
bundled placeholder icon asset) with:

```bash
cd backend
uv run python scripts/scaffold_integration.py acme-health \
  --name "Acme Health" \
  --description "Sync data from Acme Health devices."
```

Real catalog artifacts are release-signed; regenerate and sign the catalog
with `uv run python scripts/generate_integration_catalog.py --write
--sign-key-file <key>` (or verify the drift gate with `--check`).

Check every bundled integration with:

```bash
cd backend
uv run python scripts/check_integration_conformance.py --check
```

The conformance check validates the manifest registration contract, required
layout (provider + config-flow classes, docs tree and pages), the closed
capability and data-class vocabularies, curated/catalog entry binding with the
manifest digest and version, the deterministic catalog drift gate, and the
extension structure probe. `--check` exits non-zero on any drift. Use
`--integration <id>` to scope to one integration or `--repo-root <path>` for
an isolated fixture tree.

---

## Enabling Integrations Globally

Integrations are **enabled by default** (the admin-curated host profile of
the family extension charter): a bundled extension dropped into
`backend/app/extensions/builtin/` is available the moment the registry
discovers it, and only an explicit `is_enabled=false` row written by a
SYSTEM_ADMIN hides it. Disabling (or re-enabling) happens via the Admin
UI at `/admin/system/integrations`, or directly via SQL:

```sql
INSERT INTO system_integrations (domain, is_enabled) 
VALUES ('your_integration_domain', true)
ON CONFLICT (domain) DO UPDATE SET is_enabled = true;
```

---

## Official signed integration catalog and device catalog

The bundled **official catalog** (`backend/app/extensions/catalog/catalog.json`
— generated deterministically from the bundled `manifest.json` bytes plus the
curated metadata and `devices.json`, Ed25519-signed and verified against
`trust-anchor.json`) is the authority for integration metadata and the ranked
device catalog. The complete
[signing guide — why the catalog is signed, architecture, key generation and
custody, signing, rotation, revocation and troubleshooting](https://github.com/health-assistant-io/health-assistant/blob/main/backend/app/extensions/catalog/KEY_ROTATION.md)
covers the trust model, trust-anchor schema, key rotation, emergency key
revocation, entry revocation and baseline-snapshot rules; the ranked device
list, provenance and sources are in the
[device catalog research note](https://github.com/health-assistant-io/health-assistant/blob/main/backend/app/extensions/catalog/RANKING.md).

### Device catalog (`devices.json`)

`backend/app/extensions/catalog/devices.json` is the curated, model-level
device catalog (`schemaVersion: 1`, `updated: YYYY-MM-DD`, 32 devices across
six categories: `wearables`, `rings_bands`, `blood_pressure`, `scales_body`,
`cgm_glucose`, `oximetry_thermometry`; ranked within each category by the
research note). The catalog is capped at ≤200 devices and ≤8 routes per
device (with bounded ids, aliases and string lengths). Status lives on the
**route**, never on the device: a device
carries `id`, `vendor`, `model`, `category`, `aliases`, `availability`
(`available | planned`), `routes[]`, optional `companionApps` per platform
(`{packageId, storeUrl}`), optional bundled `icon` asset id and plain-text
`notes`. Each route declares `platform` (`android | ios`), `kind`
(`health_connect | cloud | gadgetbridge | apple_export | healthkit`) and
`status` (`supported | via_relay | planned | no_public_api`); incoherent
kind/status pairs (for example `health_connect` + `supported`) are rejected.
Cloud routes name the integration module via `integrationId` (shipped
`withings`, or the planned ids `dexcom`, `oura`, `whoop`, `google-health`,
`omron`); a `no_public_api` cloud route carries none.

The parser is strict: unexpected keys are rejected at every object level,
ids/aliases are unique and bounded, enums are closed, `storeUrl` must be
https, and the signed-catalog validator enforces referential integrity (every
`integrationId` resolves to an entry in the same signed payload; a cloud route
with `supported`/`via_relay` requires a bundled integration entry; a device
icon must be a bundled asset id) plus the store-link allowlist (Android
`play.google.com/store/apps/details?id=<packageId>` with the declared package
id; iOS `apps.apple.com/app/<id>`; no arbitrary schemes). The validated device
catalog is embedded in the signed payload, served by the catalog API and the
bridge route, and mirrored by the Android app as a generated bundled copy
(from this same `devices.json`).

### Effective resolution and fail-closed behaviour

On every read the bundled catalog and frozen baseline snapshot are verified
(`catalog.baselineSnapshotDigest == sha256(baseline.snapshot.json)`); a bundled
signature/schema/baseline failure is logged CRITICAL and answers the typed
`503 catalog_unavailable` on catalog endpoints — existing already-registered
providers keep serving and the record platform is not taken down. When the
instance source is `remote` or `offline`, the verified last-good cache is
re-verified under the current anchor (a revoked/expired key or a tampered
cache is discarded) before falling back to the bundled catalog. Permission
authority (capabilities, data classes, version, compatibility) is re-derived
from the image's bundled manifests; catalog text is display-only and remote
submissions cannot change what an extension may access.

### Source, guarded refresh, ordering and offline import

The instance-level source lives in the singleton `integration_catalog_state`
row (`key='default'`, JSONB `source`/`state`) — not `system_settings` — and
every writer serialises on `SELECT … FOR UPDATE` of that row in the same
transaction as the required audit row and one commit. Source modes are
`bundled` (default), `remote` (validated https URL via the extension source
grammar; URL allowed only in remote mode) and `offline` (no URL). The source
also carries `autoRefresh` (default true) and `refreshIntervalMinutes`
(default 360, accepted range 1–10080). A successful offline import switches the
source mode to `offline` so the imported document is effective immediately from
a bundled default or after a reset; changing the URL/mode clears cached
validators, the stale `lastError`/`sourceUrl` status and `lastCheckedAt`,
keeping the verified last-good catalog until a new verified fetch replaces it.

Remote refresh fetches **only** through `polite_http.polite_get` with a literal
`NetGuardConfig(allowed_hosts=frozenset(), allow_private=False,
block_private_ranges=True)` (the product's `INTEGRATION_ALLOW_PRIVATE` /
`INTEGRATION_ALLOWED_HOSTS` / `INTEGRATION_BLOCK_PRIVATE_RANGES` hatches never
apply), exact-host domain scope, DNS-rebinding pinning, redirect revalidation
(max 2), robots/rate limits, a persistent per-host token bucket (documented
per-process; manual admin refreshes are also throttled by a DB-backed 60 s
minimum interval between catalog checks measured from `lastCheckedAt`), JSON
content-type required, 512 KiB response cap and a non-empty
preflight resolution; every HTTP failure/truncation/schema/signature refusal
is typed, audited and leaves the last-good cache untouched. The guarded fetch
and verification run before taking the `FOR UPDATE` row lock; the writer then
re-locks, re-reads the fresh source/state and discards a stale in-flight fetch
if the source URL/mode changed. Conditional GET (`ETag`/`Last-Modified`) treats
`304` as a successful check that updates only `lastCheckedAt`.

Documents are ordered by `(UTC-normalized generatedAt, catalogVersion)`:
strictly newer replaces; an equal key with the same digest is an idempotent
no-op (`lastCheckedAt` only) for a remote refresh — an identical offline
import also switches `source.mode` to `offline` and clears `sourceUrl`; an
equal key with a different digest is refused `catalog_conflict`; an older key
is refused `catalog_stale`. Only an explicit
SYSTEM_ADMIN offline import with `force=true` may install an older/conflicting
document (`integration_catalog.import_forced`). Every accepted document merges
its `revocations[]` into the monotone `state.knownRevocations` high-water set
(≤2000 entries; never dropped by a newer/older document or by `reset`), and the
effective revocation set is the union of bundled revocations, the active
verified catalog and the high-water set. A revoked integration is refused for
install/enable, not registered at boot, and existing ACTIVE instances are
disabled (`integration.revoked_disable`, data preserved). `reset` restores
`bundled` and clears the remote envelope/validators while preserving the
`baseline` marker and `knownRevocations`.

A Celery beat task (`refresh_integration_catalog`, hourly beat) refreshes
only when the source is `remote` and `autoRefresh` is enabled, skips while
`lastCheckedAt` is within `refreshIntervalMinutes` (with a 120 s tolerance so
a tick landing slightly under the interval never skips a beat; the effective
floor is the hourly beat cadence), guarded by the Redis
single-flight lock `integration_catalog:refresh` (`SET token NX EX 300`,
compare-and-delete release of the worker's own token; a held lock skips the
tick). Admin operations (`GET/POST /api/v1/admin/integrations/catalog/{source,
refresh,import,reset}`) are SYSTEM_ADMIN-only (session + CSRF, existing admin
route policy) and audited. `POST .../refresh` takes the Redis
`integration_catalog:refresh` single-flight lock; all four serialize their
state writes on the `SELECT … FOR UPDATE` `integration_catalog_state` row
lock. Source update and reset mutate config/state only (no document
verification); import verifies a bounded signed document through the same
caps and verification path as a remote fetch; none holds the row lock across
network I/O. Manual `POST /api/v1/admin/integrations/catalog/refresh`
additionally enforces a DB-backed **60 s minimum interval between catalog
checks**, measured from `state.lastCheckedAt` (updated by any refresh
success/failure and by an import; `429 catalog_refresh_rate_limited` while
within it); a held lock answers `409
catalog_refresh_locked`, a non-remote source `409 catalog_refresh_not_configured`,
and a source changed mid-fetch `409 catalog_source_changed` (retry). The only
other per-host throttle is the in-process persistent token bucket (6 requests
per minute; see residuals). A cached post-load revocation guard refuses custom
actions, notification actions, manual sync and machine routes for a revoked
provider in every process (with audit + DB disable) even before the next
registry reload.

### Catalog operations runbook

**Configure the source (SYSTEM_ADMIN).**

```bash
# Read the safe source configuration + derived status (no envelope, no secrets)
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" \
  "$BASE/api/v1/admin/integrations/catalog/source"

# Opt into a signed remote source (https only)
curl -s -X POST "$BASE/api/v1/admin/integrations/catalog/source" \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"mode":"remote","url":"https://catalog.example.org/integration-catalog.json","autoRefresh":true,"refreshIntervalMinutes":360}'
```

The URL is validated by the extension-source grammar (https only, 12–512
chars, no userinfo/`@`, query, fragment, backslash or whitespace) both before
saving and before every fetch. It is stored as non-secret configuration and is
visible in the admin status and audit row, so **never put a secret or token in
the URL** (query parameters and userinfo are rejected anyway). Use `mode:
"bundled"` to return to the image default, or `mode: "offline"` (with
`url: null`) after an offline import. Changing URL or mode clears cached
validators, `lastError`, `sourceUrl` and `lastCheckedAt` while keeping the
verified last-good catalog until a new verified fetch replaces it.

**Refresh.**

- The hourly Celery beat refreshes when `mode == "remote"` and `autoRefresh` is
  true, skipping while `lastCheckedAt` is within `refreshIntervalMinutes`
  (120 s tolerance). A held Redis lock skips the tick.
- A manual `POST .../catalog/refresh` is synchronous, single-flight and
  throttled to a 60 s minimum interval between catalog checks, measured from
  `state.lastCheckedAt` — updated by any refresh success/failure and by an
  import (`429 catalog_refresh_rate_limited` while within it); conditional
  GET (`ETag`/`Last-Modified`) treats `304` as success and updates only
  `lastCheckedAt`.
- Every HTTP/transport/format/signature/schema/ordering/cap failure is typed,
  audited, written to `lastError` (bounded safe message) and leaves the
  last-good cache untouched.

**Offline import (air-gapped instances).**

```bash
curl -s -X POST "$BASE/api/v1/admin/integrations/catalog/import" \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  --data-binary @integration-catalog.json
```

The body is the signed envelope (raw object or `{document, force}` wrapper;
≤512 KiB document / ≤576 KiB request buffer), verified before parsing with the
same signature, schema, ordering, revocation and cap rules as a remote fetch.
A successful import switches `source.mode` to `offline` (remote URL cleared) so
the imported document is effective immediately. An older/conflicting document
is refused `409 catalog_stale`/`catalog_conflict` unless an explicit
`force=true` (query or body) is supplied; a forced import is audited
`integration_catalog.import_forced` and still merges revocations monotonically.

**Reset.**

`POST .../catalog/reset` restores the `bundled` source defaults and clears the
remote envelope/validators, while preserving the one-time `baseline` marker and
the monotone `knownRevocations` high-water set; it is audited
`integration_catalog.reset`.

**Check status and audit trail.**

`GET .../catalog/source` returns `{source: {mode, url, autoRefresh,
refreshIntervalMinutes}, status: {available, unavailableCode, source,
sourceUrl, catalogVersion, catalogDigest, verifiedKeyId, generatedAt,
fetchedAt, lastCheckedAt, lastSuccessAt, lastError: {code, message}|null}}` —
never the envelope, credentials or raw remote text. Audit actions on
`integration_catalog`: `source_updated`, `refreshed`, `refresh_failed`,
`state_cap_refused`, `imported`, `import_forced`, `reset`; integration
lifecycle actions: `integration.catalog_install`, `integration.consent_recorded`,
`integration.consent_baseline`, `integration.sync_consent_required`,
`integration.credential_baseline_stamp`,
`integration.credential_binding_backfill`, `integration.enable`,
`integration.pause`, `integration.uninstall`, `integration.revoked_disable`.

**Scenario table.**

| Scenario | Behaviour | Effective catalog / impact | Audit / status |
|---|---|---|---|
| Remote unreachable / 5xx / robots-denied / non-JSON / truncated / oversize / bad signature or schema / stale or conflicting document | Typed refusal; last-good cache untouched; `lastError` recorded | Effective catalog remains last-good, then bundled; existing providers keep serving | `integration_catalog.refresh_failed` (`state_cap_refused` for cap refusals); `lastCheckedAt`/`lastError` updated |
| Cached last-good document fails re-verification (revoked/expired signing key, tampered bytes, stale anchor) | Cache discarded on load (re-verified against current anchor every read) | Falls back to the verified bundled catalog | Logged warning; no new audit row required |
| Bundled catalog signature/schema/baseline failure (CRITICAL) | Catalog endpoints answer typed `503 catalog_unavailable`; install/enable/consent refused; already-registered providers keep serving | Catalog unavailable (fail-closed); record platform unaffected | Logged CRITICAL at startup/verification |
| Older or conflicting document imported without `force` | Refused `409 catalog_stale` / `409 catalog_conflict`; last-good untouched | Effective catalog unchanged | `integration_catalog.refresh_failed`; `lastError` updated |
| Forced offline import (`force=true`) of older/conflicting document | Explicit audited override; document installed, revocations still merged monotonically | Effective catalog becomes the imported document (source `offline`) | `integration_catalog.imported` + `integration_catalog.import_forced` |
| Revocation of an integration entry (bundled via core upgrade, or remote/imported signed document) | Install/enable/consent refused `409 integration_revoked` with `reasonKey`; provider not registered at boot; ACTIVE instances disabled; post-load guard refuses actions, notification actions, manual sync and machine routes | Existing revoked instance is disabled with data preserved; uninstall remains the user's choice | `integration.revoked_disable`; `reasonKey` mapped to host-dictionary copy with English fallback |
| Malformed remote catalog fetched by admin or beat | Request/beat never crashes; typed error returned/recorded; last-good and admin status remain readable | Effective catalog unchanged (last-good → bundled) | `integration_catalog.refresh_failed` |
| Source URL changed while a guarded fetch is in flight | Fetch is discarded after re-locking and re-reading the fresh source/state (`409 catalog_source_changed` for manual refresh) | New source applies; last-good kept until a verified fetch | `integration_catalog.source_updated` for the change |

**What is never leaked.**

- `GET /api/v1/integrations/catalog` returns only the caller's own overlay for
  the requested `patient_id` (scoped exactly like `/integrations/active`), with
  `Cache-Control: private, no-store`; the bridge `GET /catalog` is scoped
  strictly to the bridge integration row's `(tenant_id, user_id, patient_id)`
  and requires `patient:read` plus live patient reach. No tenant configuration,
  credentials/secrets, tokens, other patients' rows or PHI appear in either
  response, the admin source status or the catalog state cache.
- Audit rows and `lastError` carry ids, digests, keyIds, typed codes and
  bounded safe messages — never raw exception text, raw remote payload text,
  credential material or URL credentials.
- Catalog strings are plain text; icons/screenshots are bundled asset ids
  served same-origin (PNG/WebP only); links are typed and host-allowlisted
  (same-origin relative paths or https store/vendor hosts); clients never
  fetch catalog-supplied remote URLs or render catalog text as HTML/Markdown.

**Known residuals.**

- **Eventual revocation consistency:** revocations apply at startup, the next
  successful refresh/import or a manual refresh (bounded by the beat interval
  or a core upgrade for bundled revocations). A stale last-good document
  lacking a brand-new remote revocation stays effective until the next
  verified refresh; an instance already mid-sync can finish its current
  operation.
- **Per-process refresh throttle:** the 6 req/min token bucket is in-process
  (each worker process keeps its own bucket); cross-process manual refresh
  throughput is bounded by the DB-backed 60 s minimum interval between
  catalog checks and the Redis single-flight lock, and a Redis outage
  degrades single-flight to best-effort (row locking still serializes state
  writes).
- **T1 update notice is display-only:** a newer catalog version for a bundled
  integration reports `updateAvailable` / `requiresCoreUpgrade`; there is no
  in-place update/rollback — the newer code arrives only with a core upgrade.
- **`catalogMismatch` is defence-in-depth:** production manifest-digest
  disagreement is refused at whole-document verification
  (`catalog_manifest_digest_mismatch`) before a payload exists; the entry flag
  and `catalog_entry_mismatch` refusal only guard a verifier-bypassed or
  resolved entry.
- **Monotone revocations and forced import:** `knownRevocations` is never
  removed by a new document, a forced import or `reset`; a dedicated audited
  clearing action is not exposed in this release. Only an explicit audited
  `force=true` import can install older metadata (revocations still merge
  monotonically). No cryptographic freshness attestation exists beyond the
  signed `generatedAt`/`catalogVersion` ordering.
- **Signer compromise / trust-anchor changes:** rotation, emergency key
  revocation and entry revocation require a reviewed core release for bundled
  artifacts; a compromised signer can mislead display text/device statuses
  within allowlists or revoke entries, but cannot ship code/config, change
  permission definitions or bypass asset/link allowlists. See the
  [signing key rotation and revocation runbook](https://github.com/health-assistant-io/health-assistant/blob/main/backend/app/extensions/catalog/KEY_ROTATION.md).
- **Air-gapped / self-hosted networks:** remote refresh is off by default;
  leave the source `bundled` or use offline import. Note the catalog fetch
  cannot be relaxed by `INTEGRATION_ALLOW_PRIVATE` / `INTEGRATION_ALLOWED_HOSTS`
  / `INTEGRATION_BLOCK_PRIVATE_RANGES` by design.

### Surfaces

- `GET /api/v1/integrations/catalog?patient_id=*` — session-gated,
  schema-versioned verified catalog metadata + integration entries (with
  bundled-manifest-derived capabilities/compatibility and the T1
  `updateMode: "bundled-with-core"`, `updateAvailable`/`requiresCoreUpgrade`
  display notice: a verified catalog may advertise a semver-newer version for
  a bundled entry whose manifest digest matches the image, which means a core
  upgrade exists — nothing becomes installable/upgradable in place, and the
  bundled manifest remains the permission/version/compat authority) + embedded
  device catalog + the caller's installed/enabled overlay scoped exactly like
  `/integrations/active` (`user_id` + `patient_id`). Manifest-digest mismatch
  is refused fail-closed at the **whole-document** verification layer
  (`catalog_manifest_digest_mismatch`, keeping the last-good/bundled catalog)
  before any payload is built; the entry-level `catalogMismatch` boolean and
  the `catalog_entry_mismatch` consent/install refusal are defensive
  (defence-in-depth for a verifier-bypassed/resolved entry — never the
  production mismatch path). `Cache-Control: private, no-store`, ETag with
  `If-None-Match` 304 support; never tenant config, credentials or other
  patients' rows.
- `GET /api/v1/integrations/catalog/assets/{asset_id}` — serves only
  manifest-listed PNG/WebP files from the bundled asset directory (id regex,
  resolved-path confinement, size/sha256 checks); unknown/traversal ids answer
  typed 404.
- Signed bridge `GET /catalog` (`_api_catalog` in
  `builtin/health_assistant_bridge/provider.py`) — HMAC-authenticated through
  the existing API proxy, behind the `BRIDGE_CATALOG_ENABLED` kill-switch
  (default off → typed `404 feature_disabled`; advertised as
  `surface_flags.catalog` and `bridge_features.device_catalog`). Returns the
  flattened verified catalog + embedded device catalog + `{integrationId,
  enabled, status}` overlay scoped strictly to the bridge integration row's
  `(tenant_id, user_id, patient_id)`; requires `patient:read` and live patient
  reach (hidden 404 outside reach), `catalogEtag` is the canonical response
  SHA-256, the response budget is ≤256 KiB (`503 catalog_unavailable`), and no
  tenant config, credentials, other patients or PHI are included. Regenerated
  in the same commit: bridge schema/OpenAPI/fixtures, `route-methods.json`,
  Python/Kotlin/TS model layers, SDK clients and the golden
  `integrations/health-assistant-bridge/conformance/fixtures/catalog.json`.
  Old cores omit the route; clients treat it as unreported and use their
  bundled `devices.json`/catalog (unknown response fields are ignored).
- Signed bridge `GET /analytics/cgm` (`_read_cgm_analytics` in
  `builtin/health_assistant_bridge/provider.py`) — HMAC-authenticated through
  the existing API proxy, behind the `BRIDGE_CGM_ANALYTICS_ENABLED` kill-switch
  (default off → typed `404 feature_disabled`; advertised as
  `surface_flags.cgm_analytics` and `bridge_features.cgm_analytics`). Returns
  the same `schemaVersion: 1` CGM summary payload as the web endpoint
  (`days`/`start_date`/`end_date`, optional `biomarker_code`, `timezone`,
  threshold overrides), scoped strictly to the integration row's tenant and
  bound patient (request `patient_id` ignored), requiring `clinical:read` and
  live patient reach (hidden 404 outside reach). Invalid query params answer
  the same typed 400 detail `{code, message}` (`cgm_invalid_window`,
  `cgm_invalid_thresholds`, `cgm_invalid_timezone`,
  `cgm_reading_limit_exceeded`, `cgm_biomarker_not_glucose`); no secrets or PHI beyond caller scope and the
  response stays bounded by the 200,000-reading query cap and 48-bin AGP
  shape. Regenerated in the same commit: bridge schema/OpenAPI/fixtures,
  `route-methods.json`, Python/Kotlin/TS model layers, SDK clients and the
  golden
  `integrations/health-assistant-bridge/conformance/fixtures/cgm-analytics.json`.
  Old cores omit the route/flag; clients treat analytics as unavailable and
  keep the raw glucose curve (unknown response fields are ignored).
- `GET /api/v1/admin/integrations/catalog/source` — safe source config and
  derived status (no envelope, no secrets); `POST` updates it; `POST
  /refresh`/`/import`/`/reset` perform the guarded operations above. These
  catalog-admin operations are API routes in this release; the admin
  Integrations screen continues to manage global enable/disable.
- **Web UX:** **Settings → Integrations** loads `GET /api/v1/integrations/catalog`
  with loading/empty/error states and a typed `503 catalog_unavailable`
  fallback to `/available` + `/active`; official entries show available,
  installing, installed, paused, T1 core-upgrade notice, incompatible, revoked
  (host-dictionary `reasonKey` copy with generic English fallback) and failed
  states, the **Details → Permissions → Configure → Done** flow, pause/resume,
  uninstall retention summary and the instance diagnostics panel (last run,
  error class, backoff/rate-limit/circuit state). A grouped, searchable,
  filterable **device catalog** section shows per-platform routes and setup
  steps, validated companion-app/catalog links and cloud-route one-click
  connect.
- **Android UX:** `Profile › Devices & apps` shows Health Connect connected
  apps plus the supported device catalog, with the generated bundled copy as
  the offline fallback and a signed bridge `GET /catalog` refresh (cached
  last-good overlay, stale notice on failed refresh, silent bundled fallback
  when the route is absent, the kill-switch is off or the response is
  unavailable). See [Mobile Sync](../user/mobile-sync.md) for the refresh/cache rules.
  The Glucose screen's analytics card reads signed `GET /analytics/cgm` (period
  selector 7/14/30/90 days, default 14; server values with disclaimer and GMI
  estimate caveat); when the route is absent/`404 feature_disabled` or the
  flag is off it silently keeps the raw glucose curve with no error UI.

### Install, permissions and lifecycle (official bundled entries)

The bundled install flow is **Details → Permissions → Configure → Done**:

1. `GET /api/v1/integrations/{domain}/consent` derives the permission prompt
   from the **bundled manifest** matching the catalog digest only: `{extensionId,
   version, manifestDigest, capabilities, dataClasses, decisions, echo}` where
   `echo = {digest, capabilities, version}`. Catalog display text cannot add,
   remove or reword what is claimed to be accessed.
2. `POST /api/v1/integrations/{domain}/consent` writes digest-bound decisions
   (`{capability: "granted" | "denied"}`) behind that host echo through the
   shared consent ledger (`catalog_entry_versions` + `extension_consents`,
   audited `integration.consent_recorded`) in one transaction. A forged echo,
   missing echo, undeclared capability or bad decision is a typed `invalid`
   refusal with no rows written; revoked, incompatible or digest-mismatched
   entries are refused typed (`integration_revoked` with `reasonKey`,
   `incompatible`, `catalog_entry_mismatch`). Carry-over is limited to
   capabilities declared by the **immediately preceding** official digest and
   then resolves each eligible capability from the most recent prior decision
   row: granted carries forward (`decided_by = null`, audited `carriedOver`),
   an explicit newer denial is never resurrected by an older grant, a
   removed-then-re-added capability requires fresh explicit consent, and a
   partial POST persists the carried rows before recording the posted decisions
   so GET stays complete.
3. `POST /api/v1/integrations/{domain}/config-flow` creating a **new**
   instance requires granted consent for every capability declared by the
   bundled manifest (`409 consent_required` + `missingCapabilities` otherwise)
   and audits `integration.catalog_install` (plus existing audits). Updating an
   existing instance keeps working; unrelated dry-run validation creates
   nothing.
4. `POST /api/v1/integrations/instance/{id}/pause` flips the persisted
   `UserIntegration.status` to `PAUSED` (audited `integration.pause`): the
   sync beat, machine routes and overlay all derive paused from that column —
   paused instances stop syncing, and the catalog entry reports `enabled:
   false` while `installed: true`. An already-paused instance returns
   idempotent `200` before any catalog check; non-bundled providers can be
   paused/resumed with the same revocation check and without the bundled
   consent lane.
5. `POST /api/v1/integrations/instance/{id}/resume` re-checks revocation,
   compatibility and digest, requires granted consent for every capability for
   the current bundled digest (unchanged grants from a prior official digest
   carry forward; newer explicit denials win; newly added capabilities are
   never auto-granted), flips the instance back to `ACTIVE` and audits
   `integration.enable`.
6. `DELETE /api/v1/integrations/instance/{id}` uninstalls (audited
   `integration.uninstall`): integration and patient UUIDs and caller/tenant
   scope are validated; the instance row and its sealed credentials, sync
   state/history and debug logs are deleted; stored observations/clinical
   records, consent decisions, audit events, revoked share links and
   deactivated mobile push targets stay. The response includes a
   `dataRetention {deleted[], retained[]}` summary.
7. OAuth start/callback apply the same catalog/consent/domain gate; a callback
   flips only `PENDING → ACTIVE` and preserves `PAUSED`/`ERROR`/`EXPIRED`
   instances (no reactivation bypass). Custom and notification actions require
   an `ACTIVE` instance (`409 integration_not_active`; revoked still answers
   `integration_revoked`).
8. The current-digest consent gate is re-applied at runtime for official
   bundled providers on every provider-executing surface — `run_sync` before
   the credential gate/pull, custom/notification actions, signed
   webhook/API-proxy routes after their HMAC/revocation checks, approved
   proposal callbacks and chat tool exposure (unsigned minimal `GET /status`
   and disconnect/revoke cleanup remain callable). Baseline-reconciled
   instances pass for their unchanged/frozen capabilities, while a manifest
   that adds (or removed-then-re-adds) a capability refuses with the typed
   `consent_required` outcome (audited PHI-free `integration.sync_consent_required`,
   HTTP surfaces answer `409` with `missingCapabilities`, manual sync answers
   `409 consent_required`) until the missing capability is granted. Config-flow
   updates also require the target instance's provider to match the domain and
   the same consent gate. The same canonical carry-over/effective-decision
   helper backs the official catalog and imported consent lanes; imported
   history is scoped to the version's source and owning tenant and consent-row
   reads/writes are tenant-scoped.

### Diagnostics

`GET /api/v1/integrations/instance/{id}/diagnostics?patient_id=*` (caller-scoped
exactly like `details`) projects only existing `integration_sync_logs` and
`integration_sync_state` rows: `lastRun {status, startedAt, completedAt,
recordsSynced, errorClass}`, `lastAttemptAt`, `errorClass`, `requestCount`
(recorded sync runs), `backoff {active, nextRetryAt, consecutiveFailures}`,
`rateLimit {limited, nextRetryAt, retryAfterSeconds, lastErrorClass}`, and
`circuit` — every field of the merged `integration_circuit_snapshot` helper
(`state`, `consecutive_failures`, `threshold`, `cooldown_seconds`,
`manual_probe_interval_seconds`, `open_until`, `retry_after_seconds`,
`last_error_class`, `last_error_at`, `last_success_at`) — plus per-stream
health (`streams[]` including `circuit_state`). `errorClass` and
`rateLimit.lastErrorClass` follow the latest sync run (a successful latest run
clears a stale error). The circuit breaker is derived from the same
backoff-as-data columns (`consecutive_failures`, `next_retry_at`,
`last_error_at`): threshold 5 consecutive failures, 900 s open cooldown, 60 s
manual-probe interval, `closed | open | half_open`, reset by a success — no
parallel state table/column, no secrets, no raw exception text.

---

## The imported-extension source lane

Bundled T1 connectors are not the only lane: health persists the charter's
**import pipeline** (T2 sandboxed code, T3 external MCP processes) as four
tables, all digest-pinned and fail-closed. The charter is the law; these
rows are health's persistence for it.

### Sources — where content comes from

`extension_sources` is one registered origin: `kind` (`git | file |
registry`), the `uri`, the pinned `ref_spec`, a `trust_tier` of `T2` or
`T3` (the lane's code-only scope), `enabled`, and the fetch bookkeeping
(`last_check_at`/`last_error` — a failed fetch never moves the pins).
Private-repo credentials ride a **secret-slot reference**
(`auth_secret_ref`), never an inline token — the descriptor schema has no
field that could hold one. Descriptors validate against the family
`extension-sources.schema.json`: production stays https-only by structure;
the local `file` kind is the dev/test variant — it is gated off outside
development boots and confined to allowlisted roots
(`HA_EXTENSION_LOCAL_SOURCE_ROOTS`, empty = disabled).

### Versions — immutable digests, approval required

`extension_source_versions` holds **immutable** resolved content: the
content `digest` (sha256 over the regular files — symlinks never
contribute and never execute), the `manifest_digest`, the validated
`envelope` and `contract_version`. Registration runs the ONE family
registration decision (`contract.validate_registration`) with the source's
trust tier as the caller claim — a claim contradicting the provenance
derivation (`entry` declares code: imported ⇒ T2, `+ mcp` ⇒ T3) is the
typed `provenance derives tier …` problem. The outcome is a ROW:

- `pending` — resolved, awaiting the explicit admin approval
  (`POST /api/v1/extensions/sources/versions/{id}/approve`);
- `rejected` — the typed problems stay in the row's `reason`; a
  self-disable is never a log-and-skip (bundled registrations that
  self-disable surface at
  `GET /api/v1/admin/integrations/registration-failures`);
- `revoked` — pulls an approved digest back.

A changed digest is a NEW row requiring re-approval — there is no
auto-apply path at all for code, and the running instance never
auto-upgrades: `active_version` is the latest **approved** row and a
tampered re-import cannot touch it.

### Consent — bound to the digest

`extension_consents` records one `(user, version, capability)` decision
(`granted | denied`). Consent binds to a manifest **digest** via the
version row, so an upgraded extension re-prompts for what is new while
unchanged capabilities carry their grants forward as new rows (the
browser-permission model). Both the imported lane and the official catalog
lane resolve effective decisions/carry-over through the one canonical helper in
`extension_consent_service` (current explicit row wins; unchanged declared
capabilities inherit the most recent prior decision across the content-version
history; a removed-then-re-added capability needs fresh consent; an explicit
denial is never resurrected as a grant; imported history is scoped to the
incoming version's `source_id` and owning tenant — or a system-level source
with `tenant_id IS NULL`, which is shared content visible to every tenant —
while every consent row remains strictly tenant-scoped). The surface contract
also resolves each version through its owning `ExtensionSource`: a
foreign-tenant source version is a typed `404 not_found` before any delta or
decision write, while same-tenant and system-level sources are allowed:

- `GET /api/v1/integrations/consents/pending` — approved versions the user
  has not decided on;
- `GET /api/v1/integrations/consents/versions/{id}/delta` — the 8C
  change-summary: added capabilities force the re-prompt, unchanged ones
  keep their grants, removed ones are reported;
- `POST /api/v1/integrations/consents/versions/{id}` — records decisions
  behind the host-derived consent echo `{digest, capabilities, version}`;
  a forged echo or an undeclared capability is the typed `invalid`.

The charter's disclosures (T2 sandbox / T3 perimeter) render **verbatim**,
keyed by `disclosureKey` — paraphrasing them away is a conformance
failure. Secret fields (`x-secret`) seal per version: the sealed payload
stamps the digest it was sealed for, so an upgrade reports the slots stale
and re-binds instead of silently reusing secret material. The frontend
`ConsentDeltaView` renders exactly this delta.

### Isolation posture — runtime evidence

`extension_isolation_posture` records, per version and host profile, the
`requested_tier` next to the `derived_tier` (`contract.derive_tier` is the
one derivation — a contradiction is queryable evidence) and the graded
containment answer from DETECTION (`isolation.posture()`: `kernel` only
when bubblewrap is real, else `none` — never a constant). The spawn seam
(`app/extensions/runtime/sandbox.py`) composes the three laws: tier is
provenance, the host profile's `t2IsolationByPlatform` is policy data, and
detection is truth. A host that cannot provide the kernel grade answers
the typed `unsupported` with the reason and the remedy — never a silent
spawn below the kernel boundary.

### Capability enforcement — the declaration is the grant

`app/extensions/capabilities.py` turns the manifest into one typed
`CapabilityGrant` and every host seam asks the grant, never the extension
object:

- **T0** is declarative data only — no capabilities, no permissions, no
  code, no database handle.
- **T1** (bundled, reviewed) gets its declared capabilities and data classes
  intersected with the user's current-digest recorded consent at runtime (the
  boot baseline reconciliation supplies unchanged/frozen pre-ledger grants;
  a manifest that adds a capability requires fresh consent before it is
  exercised), and the engine calls only what the grant allows, so a provider
  method that is not declared is never invoked (declaration, not display).
- **T2** (imported + `entry`) gets the declared set **intersected with the
  granted consents**; a capability the user never granted is not in the
  set, and there is no database access — only the host-mediated
  `cap.net.fetch` / `cap.state.*` / `cap.items.emit` / `cap.secrets.need`
  seams. An undeclared or ungranted call is the typed `unsupported`.
- **T3** (imported + `entry` + `mcp`) is a separate out-of-process MCP
  server; the host never hands it a database handle. Tool exposure is
  authorized at the adapter seam: the extension's declared tool risk class
  is mapped through `CapabilityGrant.authorize_tool` (`read-only` → reads,
  `state-changing` → writes, `destructive` → a delete permission) to the
  permission family the declaration carries, and the acting principal — the
  integration's scoped identity, passed in only when one is provisioned —
  must hold at least one of those permissions. When no scoped principal
  exists the adapter makes no permission decision of its own: the call is
  bounded by the chat route's `ai:use` + patient-access gates and the
  per-tool allowlist. A passthrough proxy that declares no data classes
  (the `mcp_client` connector) therefore maps to no permission family at
  all, and those route gates plus the allowlist and result caps are its
  whole database-side boundary; its external effects are outside the
  database-permission model by design.

Integration/extension writes additionally resolve a scoped
`integration_principals` identity: the principal's stored
scopes are re-intersected with its owner's live role and this same
manifest-derived set on every use, so a consent revocation, a demotion or
a manifest change narrows the very next sync.

### Status of the lane

Local (`file`) sources import end-to-end on a dev box: register → sync →
approve → consent → posture. Git and registry descriptors validate and
persist, and their sync answers the typed `not-ready` until their
transport lands (the import pipeline's git lane is career's reference
implementation). Health's charter row currently declares
`t2IsolationByPlatform: {linux: none}` and does not list T2 — so T2
imports land (and are refused) with the typed profile reason until the
charter's health profile admits T2 with the kernel grade; the lane's
persistence, seams and typed refusals are in place either way.