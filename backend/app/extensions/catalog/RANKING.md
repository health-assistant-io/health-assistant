# Ranked device catalog — research note

`devices.json` (schemaVersion 1, dated `updated: 2026-12-19`) is the curated,
model-level device catalog for Health Assistant: 32 devices across six
categories, listed in ranked order within each category. This note records how
the list was ranked, the provenance of the market figures, the route-status
rules the parser enforces, and which entries still need verification before
shipping. The data file is the product surface; this note is the reasoning.

## Ranking method

The catalog is ordered first by category and then by market prevalence within
each category, adjusted toward devices that have a working or realistic route
into Health Assistant. The ranking is **segment-informed, not per-model sales
data**: vendors do not publish unit sales for individual model numbers, so the
order within a vendor family is pragmatic (most common current models first)
and can be corrected by editing the JSON without a schema change.

Category order matches the schema order: `wearables`, `rings_bands`,
`blood_pressure`, `scales_body`, `cgm_glucose`, `oximetry_thermometry`.

## Sources and provenance

All figures below came from an earlier research pass and were **not
re-retrieved on 2026-12-19** (this follow-up pass had no external search); they
are **secondary summaries** of syndicated market trackers. The primary IDC and
Omdia reports are paid and were not directly accessed; do not present these
links as primary sources or use any number in external marketing copy before
checking the primary report.

- **IDC Worldwide Quarterly Wearable Device Tracker, Q2 2026** — figures as
  reported by secondary summaries of the tracker (for example the fitness
  wearable statistics summary at
  <https://www.rirlift.com/blog/fitness-wearable-statistics>, link recorded in
  an earlier pass and not re-retrieved on 2026-12-19). Reported: ~148M
  wearables shipped, smartwatch shipments −4.2% YoY; Huawei the top smartwatch
  vendor at 18.8% vs Apple at 17.2%; Xiaomi at 45.9% of wrist bands; Oura at
  67% of rings; Garmin at 27.9% of remaining categories. Primary tracker report
  not directly linked; figure provenance is a third-party summary.
- **Smart Analytics Global, Q2 2026 wrist wearables** — market summary page at
  <https://smartanalyticsglobal.com/sag-global-wrist-wearable-market-q2-2026>
  (link recorded in an earlier pass, not re-retrieved on 2026-12-19).
  Reported: Huawei 19%, Xiaomi 18%, Apple 16% of all wrist wearables; true
  smartwatch Apple 46%, Huawei 23%, Garmin 12%; screenless bands Whoop 54%,
  Amazfit 21%, Polar 14%. Secondary market-research summary; underlying panel
  data not audited.
- **Omdia, Q3 2026 smartwatch figures** — figures as reported in a secondary
  smartwatch statistics summary at
  <https://axis-intelligence.com/smartwatch-statistics> (link recorded in an
  earlier pass, not re-retrieved on 2026-12-19). Reported wrist-wear units:
  Apple 8.1M, Huawei 7.1M, Xiaomi 4.3M, Samsung 3.5M, Garmin 2.7M. Primary
  Omdia report not directly linked; treat as secondary provenance.

## Ranked coverage by category

### wearables (8 entries)

Apple Watch, Samsung Galaxy Watch, Garmin Forerunner/Venu/Fenix, Google Pixel
Watch, Fitbit Charge/Versa/Sense/Inspire, Huawei Watch, Polar Vantage/Grit,
Withings ScanWatch.

Rationale: Apple leads true smartwatch share (46% per the Smart Analytics
Global summary; 8.1M units per the Omdia summary) while Huawei leads total
smartwatch shipments in the IDC Q2 2026 summary (18.8%) and ranks second in the
Omdia units; Samsung and Garmin follow in those summaries. Pixel Watch and
Fitbit are grouped because Fitbit's platform is moving to Google Health.
Withings ScanWatch is included because the bundled Withings connector maps its
measure data.

### rings_bands (6 entries)

Oura Ring, WHOOP Strap, Ultrahuman Ring AIR, Xiaomi Smart Band, Amazfit Band /
Bip, Huawei Band.

Rationale: Oura accounts for ~67% of rings in the IDC Q2 2026 summary; Whoop
accounts for 54% of screenless bands and Amazfit 21% in the Smart Analytics
Global Q2 2026 summary; Xiaomi represents 45.9% of wrist bands in the IDC
summary and 18% of all wrist wearables there. Ultrahuman and Huawei Band round
out the ring/band field. Screenless bands and smart rings share one category
because their setup path (companion app relay) is the same.

### blood_pressure (4 entries)

Omron Evolv, Omron M7 Intelli IT, Withings BPM Connect, Withings BPM Core.

Rationale: Omron is the dominant connected blood-pressure monitor family; the
Evolv and M7 Intelli IT are its common Bluetooth upper-arm models. Withings
BPM Connect and BPM Core are included because the bundled Withings connector
maps blood-pressure measures (and BPM Core adds ECG, still to verify).
Home-medical ranking is by clinically common device family rather than
consumer-wearable shipment share; no tracker figure is claimed for this
category.

### scales_body (5 entries)

Withings Body+, Withings Body Comp, Renpho Smart Body Fat Scale, Eufy Smart
Scale, Tanita Body Composition Scale.

Rationale: Withings scales map directly through the bundled Withings cloud
connector (weight and body-fat measures). Renpho, Eufy and Tanita are common
consumer body-composition scales whose companion apps are expected to relay
into Health Connect; their Health Connect routes are marked `planned` until
model/region support is verified. No syndicated unit-share figure is claimed
for scales.

### cgm_glucose (5 entries)

Dexcom G7, Dexcom G6, Dexcom One, FreeStyle Libre 2, FreeStyle Libre 3.

Rationale: Dexcom and Abbott are the two large direct-to-consumer CGM
families. Dexcom is first because the Dexcom API v3 connector is the planned
cloud path; the G7, G6 and One entries all reference the `dexcom` planned
integration id. Abbott FreeStyle Libre 2/3 are listed with `availability:
planned` and `no_public_api` cloud routes because Abbott offers no documented
public patient API (clinic/aggregator integrations only; verify as flagged
below). Clinical value (CGM) drove placing this category before
oximetry/thermometry even though the device count is lower.

### oximetry_thermometry (4 entries)

Withings Thermo, Withings BeamO, Masimo MightySat, Wellue O2Ring.

Rationale: Withings Thermo is the connected thermometer with a supported
measure-mapping path through the bundled Withings cloud connector (body
temperature measure types 12/71). BeamO is marked planned pending availability
and API verification. Masimo MightySat and Wellue O2Ring represent common
connected pulse oximeters; both need companion-app relay verification. No unit
share is claimed for this category.

## Schema and route-status rules

The parser is strict: unexpected keys are rejected at every object level
(top-level, device, route and companion-app entries), aliases must be unique
within a device, `updated` must be an ISO date (`YYYY-MM-DD`), a document holds
at most 200 devices and each device at most 8 routes (ADR-0089 §6), and adding
a field or enum value requires a new `schemaVersion`.

Status lives on each route, not on the device (a model can be relay-supported
on Android and cloud-planned on iOS). Allowed status per route kind (incoherent
pairs are rejected by the parser):

| Route kind | Allowed statuses | Why |
|---|---|---|
| `health_connect` | `via_relay`, `planned` | Android only; relay status when the vendor companion app feeds Health Connect, `planned` when not verified/available. |
| `cloud` | `supported`, `planned`, `no_public_api` | Vendor cloud connector shipped, planned, or no public patient API. `no_public_api` is valid only on cloud routes and carries no `integrationId`. |
| `gadgetbridge` | `planned` only | Android only; Gadgetbridge model support and export path are not shipped/verified yet. |
| `apple_export` | `planned` only | iOS only; Apple Health export import is not shipped yet. |
| `healthkit` | `planned` only | iOS only; the iOS app does not exist yet. |

Status meanings: `supported` — a shipped connector/route path works today
(Withings cloud measure categories); `via_relay` — data reaches Health
Assistant through the platform relay (Health Connect on Android, Apple
Health/HealthKit on iOS) written by the vendor companion app, and the host
already reads that record type; `planned` — listed and designed, not yet
usable (future connector, future iOS app, or unverified companion-app support);
`no_public_api` — no public patient-facing API exists for the route.

Cloud routes carry an `integrationId` from the known integration set:
`withings` is shipped; `dexcom`, `oura`, `whoop`, `google-health` and `omron`
are the **planned integration ids** exported as `PLANNED_INTEGRATION_IDS` from
the parser module so consumers and tests share one source. A `no_public_api`
cloud route carries no `integrationId`.

## Verify before shipping

Unless stated otherwise, every item below is **unverified as of 2026-12-19**.
External search was not available in this pass, so no vendor deep-link URLs
are recorded here (do not invent or cite an unverified URL). When checking,
use the vendor's official documentation or support portal named in each row
and record the verified URL and date next to the change. Entries marked
`planned` or whose `notes` in `devices.json` state that support is not yet
confirmed must not be presented as working routes until then.

1. **Huawei Health → Health Connect** — `unverified as of 2026-12-19`; write
   support is unclear (device/model-dependent). Check the official Huawei
   Health documentation/support site for Health Connect sync support. The
   Gadgetbridge fallback is also unverified (supported-model list and export
   path; check the Gadgetbridge project's supported-device and export docs).
2. **Xiaomi (Mi Fitness / Zepp Life) → Health Connect** — `unverified as of
   2026-12-19`; check the official Mi Fitness/Zepp Life help documentation for
   Health Connect sync. Gadgetbridge fallback unverified (same Gadgetbridge
   docs as above).
3. **Amazfit (Zepp app) → Health Connect** — `unverified as of 2026-12-19`;
   check the official Zepp app help/support documentation for Health Connect
   sync. Gadgetbridge fallback unverified.
4. **Dexcom G7 → Health Connect** — `unverified as of 2026-12-19`; contested
   in the field. Check the official Dexcom support documentation and the
   Health Connect data-type documentation before presenting a relay. The
   Dexcom API v3 cloud route requires partner access; check the official Dexcom
   developer portal for API v3 eligibility (including Dexcom One regional/model
   availability), also `unverified as of 2026-12-19`.
5. **Abbott FreeStyle Libre 2/3** — `unverified as of 2026-12-19`; no public
   patient API is documented in this pass (clinic/aggregator only), and
   Health Connect relay is not assumed. Check the official Abbott FreeStyle
   support/developer documentation and the Libre app documentation.
6. **Fitbit Web API retirement** — `unverified as of 2026-12-19`; figures
   (support ended 2026-09-30, endpoints/OAuth off 2026-11-02 returning 410
   Gone) come from prior secondary research, not a primary notice re-checked in
   this pass. Check the official Fitbit developer site for the retirement
   notice and the successor Google Health API documentation. Do not build or
   document a Fitbit Web API connector until checked; Google Health API v4
   needs its own verification and approval.
7. **Ultrahuman Ring AIR** — `unverified as of 2026-12-19`; Health
   Connect/HealthKit write support needs checking in Ultrahuman's official app
   help documentation.
8. **Renpho / Eufy / Tanita scales** — `unverified as of 2026-12-19`; Health
   Connect write support varies by model and region. Check each vendor's
   official app/support documentation. Their Health Connect routes are marked
   `planned` in the catalog.
9. **Masimo MightySat / Wellue O2Ring / Withings BeamO** — `unverified as of
   2026-12-19`; check Masimo's official support documentation (no public
   patient API assumed), Wellue's official app/support documentation
   (Health Connect/HealthKit support), and Withings' official product and
   developer documentation for BeamO availability and API measure exposure.
10. **Withings BPM Core ECG** — `unverified as of 2026-12-19`; check Withings'
    developer/API documentation for whether ECG is exposed through the
    measures API.
11. **Companion app package ids** — `unverified as of 2026-12-19`; re-check
    each package id and store listing against Google Play / the App Store at
    release time (especially the Pixel Watch Fitbit-to-Google Health companion
    app transition).
12. **Withings Health Connect relay** — treated as established per the planned
    Android Health Connect relay path (the Withings app writes to Health
    Connect, matching the `via_relay` status); the bundled Withings cloud
    connector remains the supported path and maps the documented measure
    categories. No separate verification flag is attached.

## Store-link validation

The standalone `device_catalog.parse_device_catalog` parser enforces
https-only, no userinfo, whitespace rejection and bounded length for every
`storeUrl`, and validates `packageId` syntax per platform. The full signed
catalog validator (`parse_catalog.load_verified_catalog` /
`_validate_device_links`) additionally enforces the store-link allowlist: an
Android companion link must be
`https://play.google.com/store/apps/details?id=<packageId>` with the query's
only parameter equal to the declared `packageId`, and an iOS link must be an
`https://apps.apple.com/app/...` URL. Any mismatch or other host is refused as
`catalog_reference_invalid`.

## Trademark and asset policy

Device and vendor names are used nominatively as plain text (trademarks belong
to their owners). No vendor logos or externally hosted images are shipped:
`icon` fields, when present, are bundled asset-key slugs validated by the
catalog parser; external URLs are rejected. Companion-app links are validated
https store URLs with validated package ids.
