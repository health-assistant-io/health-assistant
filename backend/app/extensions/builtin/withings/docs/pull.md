# Pull (Streams, Cursors & Canonical Units)

## What a sync does

Each sync cycle (the instance's interval, or a manual **Sync now**)
refreshes the access token if it is expired or about to expire, then runs
one cursor-scoped measure pull and funnels every result through the
platform's single ingest path:

| Pull | Cursor key | Stream |
|---|---|---|
| Withings `measure` groups (`getmeas`) | `measure` | telemetry |
| Withings activity summaries (`v2/measure` `getactivity`) | `activity` | telemetry |
| Withings sleep summary (`v2/sleep` `getsummary`) + series (`get`) | `sleep` | telemetry |

Each cursor is the newest timestamp seen for that stream; the next sync
asks for data from that point forward, and the first sync pulls the
configured initial window (default 90 days). Pagination is bounded per
pull (`more` + `offset`), and every response rides the guarded transport
with the platform's retry/backoff policy.

## Where each measurement lands

| Withings source | Catalog code | Canonical unit |
|---|---|---|
| Weight | LOINC 29463-7 | kg |
| Body fat percentage | LOINC 41982-0 | % |
| Systolic blood pressure | LOINC 8480-6 | mmHg |
| Diastolic blood pressure | LOINC 8462-4 | mmHg |
| Heart rate (measure / activity / sleep) | LOINC 8867-4 | bpm |
| SpO2 | LOINC 59408-5 | % |
| Body temperature | LOINC 8310-5 | °C |
| Activity steps | LOINC 41950-7 (`Number of steps`) | count |
| Activity distance | custom `distance` (`Distance`) | m |
| Activity calories | LOINC 41979-6 (`Calories Burned`) | kcal |
| Activity total calories | custom `total-calories` (`Total Calories`) | kcal |
| Sleep duration | LOINC 93832-4 (`Sleep duration`) | h |
| Sleep respiratory rate | LOINC 9279-1 (`Respiratory rate`) | breaths/min |
| Sleep stage interval | `sleep-stage` STATE biomarker | AWAKE / LIGHT / DEEP / REM |

Custom-named biomarkers match by their catalog display name; the seeded
`sleep-stage` STATE biomarker accepts the app-owned state codes
`AWAKE`, `LIGHT`, `DEEP`, `REM` on
`urn:uuid:health-assistant:custom-state`.

## Unverified vendor assumptions (follow-up verification item)

The sleep and activity mappings below rely on the following vendor API
shapes that were **not** confirmed against live Withings documentation or
a sandbox while implementing this connector. Treat them as assumptions to
verify before a live rollout — if any differs, consent can fail or values
can land in the wrong unit/field:

- **OAuth scope syntax:** `scope=user.metrics,user.activity` is assumed
  comma-delimited with `user.activity` covering both activity and sleep.
  A different delimiter or scope name would break the consent/exchange.
- **Activity endpoint:** `POST https://wbsapi.withings.net/v2/measure`
  with `action=getactivity`, `startdate`/`enddate` epoch seconds and
  `offset`; response `body.activities[]` with `date` epoch, `steps`,
  `distance` (metres), `calories` / `totalcalories` (kcal) and
  `hr_average` (bpm).
- **Sleep endpoints:** `POST https://wbsapi.withings.net/v2/sleep` with
  `action=getsummary` and `action=get`; requests send `data_fields=hr,rr`.
- **Sleep summary shape:** `body.series[].data.sleep_state.total_sleep_time`
  is **seconds**, `data.sleep_hr.avg` is bpm and `data.sleep_rr.avg` is
  breaths/min. If `total_sleep_time` is actually minutes/hours, duration
  would be **60× off**; the mapper guards implausible values (negative,
  >24 h, or exceeding the session span by >1 h) as `bad_fields`, but the
  unit convention itself needs confirmation.
- **Sleep series states:** `state` codes `0`=awake, `1`=light, `2`=deep,
  `3`=REM (string names are also tolerated).
- **Pagination:** response `offset` is interpreted as the **next-page
  offset**, with `more` marking additional pages (bounded to 20 pages per
  pull).

No vendor documentation citation is asserted here; these are code-level
assumptions to confirm against the vendor API before claiming verified
support. Per-stage duration is not stored as a quantity because the
catalog models `sleep-stage` as categorical; total session duration is
stored quantitatively.

The ingest funnel resolves each value against the catalog
(`BiomarkerDefinition`) and stores it with **canonical units**: the
telemetry row keeps the canonical value/unit pair plus the untouched
source pair as provenance, and the device that reported the measurement
is registered (or reused) in the tenant's device registry.

## Dedup — re-syncs write nothing twice

Each emitted row carries a stable `external_id` derived from the Withings
identity (`measure` group id/type, activity date + field, sleep session +
field, sleep-stage interval) so a corrected value updates its row and a
replay writes nothing. Identical measurements are recognized and skipped
at two layers:

- **Cursor**: the next pull only asks for data after the last success per
  stream, so an unchanged account yields nothing to write.
- **Dedup keys**: if the same measurements come back anyway (a cursor
  reset, an expanded window), the ingest funnel drops them on the stable
  identity / natural key. A full re-pull writes zero duplicates.

## Unmapped measure types are kept, never dropped

A measurement whose type has no catalog mapping is still stored — as a
raw observation carrying the Withings measure type — and the sync log
records the gap. Defining the biomarker later maps future pulls; the raw
rows remain as the historical record. Static anthropometrics (height) are
excluded on purpose and counted, not gap-recorded.

## Hostile payloads are rejected, typed

Measure groups that are grossly oversized or have the wrong shape are
rejected before mapping, counted, and reported in the sync's debug log —
a bad record never aborts the sync and never lands as a corrupted row.

## Sleep and activity

Both pull through the same funnel with their own `activity` and `sleep`
cursors:

- **Activity summaries** map steps, distance, calories, total calories and
  the daily heart-rate average to existing catalog codes (see the table
  above). Intensity seconds, elevation and HR zones/min/max are counted
  as ignored fields rather than inventing vocabulary.
- **Sleep summaries** map total sleep time (seconds → hours), sleep heart
  rate and sleep respiratory rate.
- **Sleep stages** from the series endpoint map to the seeded categorical
  `sleep-stage` STATE biomarker (AWAKE / LIGHT / DEEP / REM). Per-stage
  duration is not emitted as a quantity because the catalog defines that
  biomarker as categorical; total sleep duration carries the duration.
- Sleep score, snoring and apnea signals have no catalog mapping and are
  counted as ignored fields. Sleep duration and the vendor field shapes
  above are unverified assumptions — see
  [Unverified vendor assumptions](pull.md#unverified-vendor-assumptions-follow-up-verification-item).

Both streams require the `user.activity` scope. An instance authorized on
an earlier version with only `user.metrics` keeps pulling measures; sleep
and activity begin after you re-run **Authorize** to grant the wider scope.
