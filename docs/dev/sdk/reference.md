# Reference

Tables, not prose. Everything here is extracted from code (the vendored
charter contract modules, the engine, the endpoints) — if one of these
tables is wrong, ask the code, not the table.

## The 15 extension error codes

`ExtensionError` (`app/extensions/errors.py`) — closed enum, detail
capped at 500 chars, `retryable` is a closed sub-vocabulary
(`yes | no | after-delay | after-config-change`); the defaults below are
family law (one source: `app/extensions/polite_http.py`).

| Code | Retryable default | Meaning |
|---|---|---|
| `not-ready` | after-config-change | Engine/model/task unassigned, extension disabled, or surface prerequisites missing. |
| `needs-secret` | after-config-change | A declared secret slot is absent or unresolved — the user must supply it. |
| `invalid` | no | Malformed capability arguments at the boundary (the install-time validator should have caught it earlier). Also: configuration invalid — the user must **reconfigure**. |
| `unsupported` | no | The host does not honor this capability/kind/tier/surface. |
| `io` | no | OS-level failure on an allowed path. |
| `not-found` | no | Unknown id or artifact past retention. |
| `path-denied` | no | Outside the root allowlist / traversal escape. Never retried with the same arguments. |
| `net-denied` | no | The SSRF guard blocked the request (reserved range, forbidden scheme, unallowed host hop). Non-retryable config-class: logged, the instance stays ACTIVE (the historical SSRFBlock semantics). |
| `auth` | after-config-change | Upstream rejected credentials (401/403 class) → the instance flips to **ERROR** (reconnect prompt). Never retried with the same credentials. |
| `rate-limited` | after-delay | 429 engaged; `retry_after_seconds`/`retry_after_ms` surface the `Retry-After` payload → the worker writes `next_retry_at` on the instance's `integration_sync_state` rows (later of the hint and the exponential streak, capped at 1 h; backoff is data — no Redis cooldown key). |
| `unreachable` | yes | Transport-level failure before an HTTP verdict. |
| `protocol` | after-config-change | Wire-shape violation from the endpoint (malformed payload, unexpected content type). |
| `provider` | yes | Upstream server failure (5xx after retries). |
| `budget` | after-config-change | Run/call budget exhausted; work stops cleanly and remains resumable. |
| `canceled` | no | Abort signal or the user canceled. |

## The bridge error vocabulary (`BridgeError`)

The inbound bridge API's client-facing typed errors (closed; adding a
code requires the schema regeneration + this table, same commit — the
published schema's `errors.codes` is extracted from the live code):

| Code | HTTP | Raised when |
|---|---|---|
| `not_found` | 404 | A foreign or missing session/exam/document/etc. row — patient-scoped isolation means "someone else's" and "doesn't exist" are indistinguishable by design. |
| `turn_conflict` | 409 | The session's single-flight turn lock is held (retry with a NEW turn, not a replay). |
| `hitl_conflict` | 409 | The HITL proposal records a different outcome (a repeat of the same decision is idempotent, 200). |
| `validation` | 400 | Malformed input or a failed guard. |
| `stt_failed` | 502 | The upstream speech-to-text provider failed on `/ai/transcribe`. |
| `catalog_unavailable` | 503 | `GET /catalog` — the verified bundled catalog failed verification or the response exceeds the 256 KiB budget; the client falls back to its bundled device catalog. |
| `cgm_invalid_window` | 400 | `GET /analytics/cgm` — invalid `days`/`start_date`/`end_date`, `start >= end`, or a span over 90 days. |
| `cgm_invalid_thresholds` | 400 | `GET /analytics/cgm` — threshold overrides not finite or not satisfying `0 < veryLow < low < high < veryHigh <= 1000`. |
| `cgm_invalid_timezone` | 400 | `GET /analytics/cgm` — `timezone` is not a known IANA timezone name. |
| `cgm_reading_limit_exceeded` | 400 | `GET /analytics/cgm` — the window holds more than 200,000 glucose readings. |
| `cgm_biomarker_not_glucose` | 400 | `GET /analytics/cgm` — an explicit `biomarker_code` is not in the closed CGM family (codes `2339-0`/`2345-7`; normalized slugs `glucose`, `blood-glucose`, `glucose-fasting`, `continuous-glucose`), including unknown selectors and webhook glucose `15074-8`. |

Wire shape: `{"detail": {"code": ..., "message": ...}}`; legacy servers
answer plain-string `{"detail": "..."}` (SDKs decode both shapes —
`code` is `null`/`undefined` for the plain-string form).

## Status vocabularies

**Instance status** (`UserIntegration.status`): `ACTIVE` · `PENDING`
(awaits OAuth) · `PAUSED` (user-paused; sync beat, machine routes and
overlay skip it) · `ERROR` (auth failure / revoked; reconnect prompt) ·
`EXPIRED` (credential expired; reconnect prompt).

**Sync status** (`sync_status` on the views + `IntegrationSyncLog`):
`ok` → last sync succeeded · `error` → failure (with
`consecutive_failures`) · per-run statuses `success` / `partial`
(`dropped_invalid > 0`) / `skipped` (another sync holds the lock, or the
backoff/circuit gate is active) / `failed`.

**Bridge `bridge_features` (closed, append-only):** `exam_enrichment` ·
`ai_assistant` · `ai_streaming` · `device_catalog` · `cgm_analytics`.
Absence of a flag = feature unavailable — clients degrade gracefully, never
error.

**Bridge `surface_flags` (runtime kill-switches):** `timeline` · `search` ·
`summary` · `share_links` · `grants` · `catalog` · `cgm_analytics`. The list
carries only the enabled surfaces; absent on older servers, where clients keep
the `404 feature_disabled` fallback. `catalog` gates the signed bridge
`GET /catalog` (`BRIDGE_CATALOG_ENABLED`, default off) — when absent/404 the
client uses its bundled device catalog and ignores unknown response fields.
`cgm_analytics` gates the signed bridge `GET /analytics/cgm`
(`BRIDGE_CGM_ANALYTICS_ENABLED`, default off) — when absent/404 the client
treats server analytics as unavailable and keeps the raw glucose curve.

**`frontend_base_url` / `latest_sdks` / `cursor`:** the signed-status
discovery payload fields (see the bridge's api-reference table).

## Endpoints (the `/api/v1/integrations/` prefix)

| Route | Auth | Purpose |
|---|---|---|
| `GET /available` | user | The extension catalog (bundled, enabled-by-default profile) |
| `GET /active?patient_id=` | user | The caller's instances |
| `GET /{domain}/config-flow` | user | The config UI schema |
| `POST /{domain}/config-flow?patient_id=&integration_id=` | user | Create/update an instance (show-once machine secrets) |
| `GET /instance/{id}/details?patient_id=` | user | Instance detail (`user_config` with secrets masked) |
| `POST /instance/{id}/sync?patient_id=` | user | Manual sync (409 while locked/cooling down) |
| `DELETE /instance/{id}` | user | Delete instance |
| `POST /instance/{id}/action/{action_id}` | user | Custom action (optional JSON body → kwargs) |
| `POST /instance/{id}/rotate-secret` | owner | Rotate a machine secret (show-once) |
| `POST /{domain}/webhook/{integration_id}` | HMAC | Inbound webhook (machine body ≤ 40 MiB) |
| `[ANY] /{domain}/api/{integration_id}/{path}` | HMAC | Two-way API proxy |
| `POST /{domain}/oauth/start` · `GET /{domain}/oauth/callback` | user / state | The OAuth round-trip (SMART DCR + PKCE), provider must offer OAuth |
| `GET /{domain}/documentation` | user | In-app docs (`docs/docs-tree.json` category lists) |
| `GET /{domain}/schema` | user | Published sub-API schema (schema-capable bridges; today `health_assistant_bridge`) — no secrets |
| `GET /integrations/catalog?patient_id=` · `GET /integrations/catalog/assets/{asset_id}` | user | Verified signed official catalog + device catalog + caller-scoped overlay / bundled asset serving |
| `GET/POST /admin/integrations/catalog/source` · `POST /admin/integrations/catalog/{refresh,import,reset}` | SYSTEM_ADMIN | Catalog source config, guarded refresh, offline signed import, bundled reset (audited) |
| `GET/POST /instance/{id}/proposals[...]` | owner / ADMIN+ | HITL proposal list / detail / resolve |
| `POST /{domain}/notification-action/{iid}/{action_id}` | owner | Notification POST-action dispatch |
| `POST /admin/integrations/{domain}/enable|disable` | SYSTEM_ADMIN | Admin gating |
| `GET /admin/integrations` | SYSTEM_ADMIN | Admin catalog w/ enabled rows |

## The sync pipeline stages (in order, per instance run)

`pull` (declared `sync`) → **write-time FHIR validation + biomarker
map** (`validate_and_filter_observations` +
`map_observations_to_biomarkers`, auto-create missing definitions) →
**telemetry/FHIR split** (by `BiomarkerDefinition.is_telemetry`) →
`pull_clinical_events` → `pull_examinations` → `pull_catalog_proposals`
(auto-apply, cap 50/sync; concepts before edges) → `pull_hitl_proposals`
(cap 20/sync, dedup + inbox notification) → `pull_documents` (caps 20
docs / 50 MiB/sync) → `pull_medications` / `pull_allergies` /
`pull_immunizations` → `get_notifications` (≥1 persisted observation) →
`push_data` (declared `push`) → `IntegrationSyncLog` + `last_synced_at`
stamp → commit. Redis lock: `sync_lock:{iid}` around runs. Rate-limit and
failure backoff are DATA on `integration_sync_state` (`next_retry_at`,
`consecutive_failures`), including the derived circuit breaker — no
`sync_cooldown` key.

## Settings knobs (env)

| Name | Default | Governs |
|---|---|---|
| `HA_DATA_KEY` (+ `_PREVIOUS` ring) | — (dev: ephemeral) | The Fernet at-rest key for every secret slot |
| `INTEGRATION_MAX_TOOLS_PER_SESSION` | 20 | Integration tools merged per chat turn |
| `INTEGRATION_ALLOWED_HOSTS` | `""` | SSRF escape hatch (extra allowed hosts; never applies to the official catalog fetch) |
| `INTEGRATION_BLOCK_PRIVATE_RANGES` | `true` | SSRF private-range posture (catalog fetch always blocks private ranges) |
| `INTEGRATION_ALLOW_PRIVATE` | `false` | SSRF private allow (trusted LAN targets; no effect on the official catalog fetch) |
| `BRIDGE_CATALOG_ENABLED` | `false` | Signed bridge `GET /catalog` kill-switch (off → typed `404 feature_disabled`; advertised as `surface_flags.catalog` when on) |
| `BRIDGE_CGM_ANALYTICS_ENABLED` | `false` | Signed bridge `GET /analytics/cgm` kill-switch (off → typed `404 feature_disabled`; advertised as `surface_flags.cgm_analytics` when on) |
| `INTEGRATION_MAX_PROPOSALS_PER_SYNC` | 50 (module constant) | Catalog-proposal cap per sync |
| `INTEGRATION_MAX_HITL_PROPOSALS_PER_SYNC` | 20 (module constant) | HITL cap per sync |
| `INTEGRATION_MAX_DOCS_PER_SYNC` | 20 (module constant) | Document cap per sync |
| `INTEGRATION_MAX_DOC_BYTES_PER_SYNC` | 50 MiB (module constant) | Document byte cap per sync |
| `HA_RATELIMIT_AI` | 30/5min | The web + bridge AI budget (0 = disabled) |
| `MCP_*` | see the MCP table | MCP Client limits/errors/allowlist (mcp_client docs) |

## The driver cadence (workers)

- Celery **beat** fires every 60 s (`sync_active_integrations`) — each
  ACTIVE instance's `sync_interval` (default 15 min) gates whether it
  actually runs on a given tick.
- `pull`-less kinds (bridges, webhook receivers) declare nothing to the
  beat — their ingestion is push-driven by design.
- Manual "Sync Now" and the beat share `run_sync`; the Redis lock makes
  concurrency safe rather than double-writing.
- The official catalog has its own hourly beat (`refresh_integration_catalog`):
  it refreshes only `remote` sources with `autoRefresh` enabled, honours
  `refreshIntervalMinutes` (default 360), and is single-flight via the Redis
  `integration_catalog:refresh` lock. A manual admin refresh is throttled to
  one per 60 s (`429 catalog_refresh_rate_limited`).

## Where to read the code

| Surface | Module |
|---|---|
| error codes + wire shape | `backend/app/extensions/errors.py`, `backend/app/extensions/polite_http.py` |
| the pipeline | `backend/app/services/integration_sync_service.py` |
| the endpoints | `backend/app/api/v1/endpoints/integrations.py`, `admin_integrations.py`, `instances.py` |
| the schema exporter | `backend/scripts/export_bridge_schema.py` |
