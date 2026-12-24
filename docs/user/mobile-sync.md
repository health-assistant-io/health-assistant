# Mobile Sync — Android Companion App

The Health Assistant Android companion app keeps your self-hosted health
records platform in sync with the health data already on your phone. It reads
from Android **Health Connect** (heart rate, steps, weight, SpO₂, sleep),
pushes the readings through the **Health Assistant Bridge** integration, and
routes them to the right place — high-frequency vitals land in the telemetry
store; point-in-time measurements become FHIR observations. It is also a
**full two-way client**: medications, allergies, vaccines, clinical events,
doctors, and documents can be read and managed from the phone. Open source,
privacy-first, no third-party cloud: your data moves between your phone and
your server, never anywhere else.

> The app lives in a sibling repo (`app/`). The Bridge integration, the Kotlin
> SDK, and the backend push path live in this repo (`core/`). This doc covers
> the sync architecture; the wire contract is in
> [`backend/app/extensions/builtin/health_assistant_bridge/docs/`](https://github.com/health-assistant-io/health-assistant/tree/main/backend/app/extensions/builtin/health_assistant_bridge/docs/).

---

## How it connects

The app treats **one Bridge integration instance as its single connection
identity**: one base URL, one instance UUID, one **mandatory HMAC secret** (auto-provisioned at instance creation, shown once), bound to
**one patient** on the server. The app never holds the user's login token.
Onboard by scanning a QR code, pasting a connection code, or entering the
details manually; the app probes `GET /status`, stores the credential in
encrypted storage (Keystore-backed), and enters the app.

Everything — metric push *and* reads — flows through the Bridge's two-way API
proxy. Every path is HMAC-signed (`METHOD\n<path>\n<timestamp>\n<raw_body>`)
once the credential is stored — including `GET /status`, whose signed tier
returns the full discovery payload (cursor, SDK versions, server version,
feature flags). The sole unsigned call is the pre-pairing `GET /status`
probe, answered with a minimal `{status, server_time}` liveness payload.

---

## The sync pipeline

```text
Health Connect ──▶ HealthConnectSource ──▶ HealthSyncPipeline ──▶ SQLite outbox
                  (1-day walking window)   (map RawSample →          (/sync items)
                                            bridge ClientRecord)            │
                                                                              ▼
                          SyncCoordinator.drain() → BridgeSyncSender → POST /sync
                          (1000-record grouped batches, looped + chained)      │
                                                                              ▼
                                   Backend: FHIR Observation + telemetry split (is_telemetry)
```

- **Pluggable sources.** A `HealthDataSource` interface is the plugin contract.
  `HealthConnectSource` (reads the 5 HC record types) is the first
  implementation; `ManualEntrySource` is a full plugin source (manual sample
  entry across all Health Connect types), not a stub.
  Future sources (Fitbit, Withings, manual entry) register identically.
- **Offline-first outbox.** Every reading is persisted to a SQLite outbox
  *before* it's sent. The `SyncCoordinator` drains it in 1000-record batches,
  groups `/sync` records into one payload, retries transient failures with
  full-jitter backoff, and dead-letters permanent ones. State machine:
  `PENDING → IN_FLIGHT → SYNCED | DEAD_LETTER`. Retries are idempotent (a
  client UUID on every item; the backend dedups).
- **Read-before-drain, in a loop.** The `SyncWorker` reads Health Connect, then
  drains the outbox in a ~5-minute loop, reporting live progress each batch. If
  items remain it chains another pass (`ExistingWorkPolicy.APPEND_OR_REPLACE` —
  it never cancels the in-flight run). "Sync now" uses `KEEP`, so tapping it
  while a sync is running is a no-op.
- **Cursors + history window.** Each data type resumes from a per-type cursor
  (the last successful read), so only **new** readings are pulled after the
  first sync. The first sync's backfill is bounded by a selectable history
  window — **last 7 days by default** (also 30 days, 3 months, 1 year, or all
  history) — and reads one day at a time so a single pass never floods memory.

The backend routes by biomarker: high-frequency vitals (heart rate, steps,
SpO₂) are flagged `is_telemetry` and land in the TimescaleDB telemetry store;
point-in-time measurements (weight) become FHIR observations. The data lands
exactly where the web app's charts and analytics read from.

---

## Reading data back

The same Bridge connection reads the data the app pushed (and everything else
the bound patient has). Two read paths serve the app's native Home cards and
Insights charts:

- **`GET /observations/latest?limit=`** — the latest value **per biomarker**,
  FHIR observations and telemetry merged into one list (newest first). A dense
  heart-rate series never crowds out the other biomarkers.
- **`GET /observations?biomarker=&since=&until=`** — the time series for one
  biomarker. `biomarker` accepts the LOINC code or the slug. Telemetry-flagged
  biomarkers (heart rate, steps, SpO₂) are served from the telemetry store; all
  others from FHIR observations. Same response shape for both sources.

`GET /biomarkers?limit=` enumerates the patient's full biomarker catalog —
telemetry and instance-only lab biomarkers alike — with unit, reference range,
and `is_telemetry` so the app can drive Home/Insights from it instead of a
hardcoded list of data types.

**`GET /analytics/cgm`** returns server-computed glucose summary analytics for
the bound patient — the Glucose screen's analytics card shows server values
(no client clinical math). Query parameters: `days` (1..90, default 14) or
`start_date`/`end_date`, optional `biomarker_code`, `timezone` (IANA, default
UTC), and threshold overrides `very_low`/`low`/`high`/`very_high`. The
`schemaVersion: 1` payload matches the web endpoint: window, source,
thresholds, metrics (TIR, below/above range, mean, GMI estimate, CV/SD,
burden/episodes), 48-bin AGP modal-day data, quality and disclaimer; empty
windows return `metrics: null` with `agp.available: false, reason: "no_data"`
and AGP requires at least 5 days and 70% coverage. The route is gated by
`BRIDGE_CGM_ANALYTICS_ENABLED` (off → typed `404 feature_disabled`,
advertised as `surface_flags.cgm_analytics` and `bridge_features.cgm_analytics`),
requires `clinical:read` plus live bound-patient reach, and passes invalid
params through as typed `400` codes (`cgm_invalid_window`,
`cgm_invalid_thresholds`, `cgm_invalid_timezone`,
`cgm_reading_limit_exceeded`, `cgm_biomarker_not_glucose`). An older core that omits the route/flag or a
disabled surface is treated as analytics unavailable: the app keeps the raw
glucose curve without an error UI; unknown response fields are ignored. The
card offers a 7/14/30/90-day period selector (default 14), shows the
informational disclaimer, and discloses that GMI is an estimate, not a lab
HbA1c.

Every observation row carries the same fields regardless of source:
`effective_datetime`, `code`, `raw_value`/`normalized_value`/`normalized_unit`,
a flat `{low, high}` `reference_range`, `interpretation`, `relative_score`,
`biomarker_id`, `biomarker_slug`, and `biomarker_value_type` (STATE biomarkers
also carry `value_string` / `value_codeable_concept`). Telemetry rows synthesize
this shape from the biomarker definition, so a client never branches on source.

---

## Two-way health records

The same Bridge connection is a full record client for the bound patient — all paths HMAC-signed through the API proxy:

- **Examinations** — list, create, update, delete (plus occurrences), so a visit recorded on the phone lands in the same examination timeline the web app shows.
- **Treatments** — medications, allergies, and vaccines: full CRUD against the same catalog-backed endpoints the web UI uses.
- **Clinical events & doctors** — read clinical events and manage doctor records.
- **Documents** — list, upload, fetch text/preview, and delete; uploads flow into the same OCR/extraction pipeline as web uploads.
- **Changes feed** — `GET /changes` returns what changed since a cursor, so an offline-first client can incrementally refresh without re-pulling everything.
- **Notifications** — the Kotlin SDK also wraps the notification inbox, preferences, triggers, and Web Push device registration.

The wire contract (request/response shapes for every path above) lives in
[`backend/app/extensions/builtin/health_assistant_bridge/docs/`](https://github.com/health-assistant-io/health-assistant/tree/main/backend/app/extensions/builtin/health_assistant_bridge/docs/).

---

## Control & observability

Two native Compose screens give you full control over what syncs and how it's
doing:

- **Sync settings** — toggle the Health Connect source, pick which data types
  sync (each requested with the least Health Connect privilege needed), choose
  the sync frequency, and set how far back the first sync reads. Advanced
  options include background reads (Android 14+), the battery-optimization
  whitelist, and a "reset cursors" action.
- **Monitoring** — a live progress bar with throughput and ETA, per-biomarker
  synced/failed counts (in a details popup), the latest reading observed per
  type, the outbox snapshot, a dead-letter list with per-item retry, and a
  "clear outbox" action for when a backlog is unwanted.

---

## Devices & apps (device catalog + connected apps)

**Profile › Devices & apps** is the phone-side device surface. It has two
sections:

- **Connected apps** reads Health Connect's contributor applications
  (`getContributorApplicationsInfo()`) and resolves each app's label/icon via
  `PackageManager` (falling back to the package name when app info is
  unavailable or the package is uninstalled/sync-bridge). Record types per
  origin come from bounded, cached, time-windowed Health Connect queries (a
  30-day scan; newest 50 per type), with an explicit footnote that the list
  is bounded. Copy is truthful: Health Connect permissions are granted **per
  record type globally, not per app**, and the screen links to the existing
  Health Connect permission flow. States cover loading, no contributors,
  permission-missing, update-required, empty and error.
- **Supported devices** renders the official device catalog grouped by
  category with search and a category filter; a top-bar refresh action appears
  when connected. The bundled catalog is a generated copy of core
  `devices.json` (synced by the app repo's `scripts/sync-device-catalog.py`;
  `--check` catches drift — core remains the single source of truth).
  Device detail explains the Android route derived from route kind/status
  (Health Connect companion-app steps, cloud "Connect on your server",
  Gadgetbridge guidance, planned notice); iOS-only routes are omitted on
  Android; raw catalog research notes are never shown. Companion-app store
  links open only after https/store host validation in Custom Tabs; a cloud
  route opens the configured core base URL only through the existing
  `WebAppLauncher` Custom Tabs path (falling back to the base URL and
  explaining when the route is blocked or planned).

**Refresh and cache.** The screen renders the bundled catalog immediately and
attempts a signed bridge `GET /catalog` refresh on every open and via the
refresh action (single in-flight guard). A successful answer updates the
device catalog and the installed/enabled/revoked/incompatible/T1
core-upgrade overlay, cached per server in app-private DataStore storage
(the app-private `ha_device_catalog` preferences store; not encrypted, keyed
by the response's `catalogEtag`/`catalogVersion`; cleared on connection purge
or server change). A 6-hour TTL only seeds the pre-refresh stale marker; a
failed refresh marks the cached overlay stale immediately and keeps the
last-good overlay; the bundled catalog stays the silent fallback whenever
the route is absent, the server's `BRIDGE_CATALOG_ENABLED` kill-switch is off
(`404 feature_disabled` / absent `surface_flags.catalog`), the response is
malformed/oversize, or catalog answers `503 catalog_unavailable`. Old cores
that omit the route are treated as unreported; unknown response fields are
ignored (forward tolerance).

---

## Privacy & security

- **Single credential, patient-scoped.** The app holds `base_url` +
  `integration_id` + the **mandatory** `api_secret` — never the user's login token. The
  Bridge instance is bound to one patient, and every backend read path filters
  by `integration.patient_id`.
- **At rest.** Credentials are stored in `EncryptedSharedPreferences`
  (AES-GCM values, AES256-SIV keys, Keystore-backed master key).
- **In transit.** HMAC-SHA256 on every signed path with a ±5 min replay window.
  Enforce HTTPS off-LAN.
- **No third-party cloud.** Data moves between your phone and your server only.

---

## Requirements & device notes

- **Android 9+ (API 28).** Health Connect is requested at runtime, per data
  type, with least privilege.
- **Health Connect must be installed** (it's built into Android 14+; on earlier
  versions the app offers the Play Store install flow).
- **MIUI / Xiaomi devices:** enable **Install via USB** and **USB debugging
  (Security settings)** in Developer Options, or installs are blocked. Some
  MIUI builds also restrict background activity launches — if the app doesn't
  come to the foreground from a deep link, check the battery/autostart settings.

## See also

- [Integrations Framework](../dev/integrations-framework.md) · [integration SDK](../dev/sdk/overview.md) — the SDK the Bridge uses.
- [API Access Layers](../dev/api-layers.md) — the three API surfaces, incl. the bridge proxy.
- [`backend/app/extensions/builtin/health_assistant_bridge/docs/`](https://github.com/health-assistant-io/health-assistant/tree/main/backend/app/extensions/builtin/health_assistant_bridge/docs/) — the bridge wire contract.
