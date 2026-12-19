# Ranked device catalog — research note

`devices.json` (schemaVersion 1) is the curated, model-level device catalog for
Health Assistant: 32 devices across six categories, listed in ranked order
within each category. This note records how the list was ranked, which public
sources informed the order, and which entries still need verification before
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

Sources used for market share and vendor ranking (third-party summaries of
syndicated trackers; verify against the primary reports before using any
number in marketing copy):

- **IDC Worldwide Quarterly Wearable Device Tracker, Q2 2026** — summary at
  <https://www.rirlift.com/blog/fitness-wearable-statistics>; tracker index
  <https://www.idc.com?p=4760>. Reported: ~148M wearables shipped, smartwatch
  shipments −4.2% YoY; Huawei the top smartwatch vendor at 18.8% vs Apple at
  17.2%; Xiaomi at 45.9% of wrist bands; Oura at 67% of rings; Garmin at 27.9%
  of remaining categories.
- **Smart Analytics Global, Q2 2026 wrist wearables** —
  <https://smartanalyticsglobal.com/sag-global-wrist-wearable-market-q2-2026>.
  Reported: Huawei 19%, Xiaomi 18%, Apple 16% of all wrist wearables; true
  smartwatch Apple 46%, Huawei 23%, Garmin 12%; screenless bands Whoop 54%,
  Amazfit 21%, Polar 14%.
- **Omdia, Q3 2026 smartwatch summary** —
  <https://axis-intelligence.com/smartwatch-statistics>. Reported wrist-wear
  units: Apple 8.1M, Huawei 7.1M, Xiaomi 4.3M, Samsung 3.5M, Garmin 2.7M.

## Ranked coverage by category

### wearables (8 entries)

Apple Watch, Samsung Galaxy Watch, Garmin Forerunner/Venu/Fenix, Google Pixel
Watch, Fitbit Charge/Versa/Sense/Inspire, Huawei Watch, Polar Vantage/Grit,
Withings ScanWatch.

Rationale: Apple leads true smartwatch share (46% per Smart Analytics Global;
Omdia 8.1M units) while Huawei leads total smartwatch shipments in IDC's Q2
2026 cut (18.8%) and ranks second in Omdia units; Samsung and Garmin follow in
the Omdia/Smart Analytics rankings. Pixel Watch and Fitbit are grouped because
Fitbit's platform is moving to Google Health. Withings ScanWatch is included
because the bundled Withings connector already maps its measure data.

### rings_bands (6 entries)

Oura Ring, WHOOP Strap, Ultrahuman Ring AIR, Xiaomi Smart Band, Amazfit Band /
Bip, Huawei Band.

Rationale: Oura accounts for ~67% of rings in IDC's Q2 2026 summary; Whoop
accounts for 54% of screenless bands and Amazfit 21% in Smart Analytics
Global's Q2 2026 cut; Xiaomi represents 45.9% of wrist bands in IDC's summary
and 18% of all wrist wearables overall. Ultrahuman and Huawei Band round out
the ring/band field. Screenless bands and smart rings share one category
because their setup path (companion app relay) is the same.

### blood_pressure (4 entries)

Omron Evolv, Omron M7 Intelli IT, Withings BPM Connect, Withings BPM Core.

Rationale: Omron is the dominant connected blood-pressure monitor family; the
Evolv and M7 Intelli IT are its common Bluetooth upper-arm models. Withings
BPM Connect and BPM Core are included because the bundled Withings connector
already maps blood-pressure measures (and BPM Core adds ECG, still to verify).
Home-medical ranking is by clinically common device family rather than
consumer-wearable shipment share; no tracker figure is claimed for this
category.

### scales_body (5 entries)

Withings Body+, Withings Body Comp, Renpho Smart Body Fat Scale, Eufy Smart
Scale, Tanita Body Composition Scale.

Rationale: Withings scales map directly through the bundled Withings cloud
connector (weight and body-fat measures). Renpho, Eufy and Tanita are common
consumer body-composition scales whose companion apps are expected to relay
into Health Connect; their model-level Health Connect support still needs
verification. No syndicated unit-share figure is claimed for scales.

### cgm_glucose (5 entries)

Dexcom G7, Dexcom G6, Dexcom One, FreeStyle Libre 2, FreeStyle Libre 3.

Rationale: Dexcom and Abbott are the two large direct-to-consumer CGM
families. Dexcom is first because the Dexcom API v3 connector is the planned
cloud path; the G7, G6 and One entries all reference the `dexcom` planned
integration id. Abbott FreeStyle Libre 2/3 are listed with `availability:
planned` and `no_public_api` cloud routes because Abbott offers no public
patient API (clinic/aggregator integrations only). Clinical value (CGM) drove
placing this category before oximetry/thermometry even though the device
count is lower.

### oximetry_thermometry (4 entries)

Withings Thermo, Withings BeamO, Masimo MightySat, Wellue O2Ring.

Rationale: Withings Thermo is the connected thermometer with a supported
measure-mapping path through the bundled Withings cloud connector (body
temperature measure types 12/71). BeamO is marked planned pending availability
and API verification. Masimo MightySat and Wellue O2Ring represent common
connected pulse oximeters; both need companion-app relay verification. No unit
share is claimed for this category.

## Route status conventions

Status lives on each route, not on the device (a model can be relay-supported
on Android and cloud-planned on iOS):

- `supported` — a shipped connector/route works today (Withings cloud measure
  categories).
- `via_relay` — data reaches Health Assistant through Health Connect on
  Android (or Apple Health/HealthKit on iOS) written by the vendor companion
  app; the host already reads that record type from the relay.
- `planned` — listed and designed, not yet usable (future connector, future
  iOS app, or unverified companion-app support).
- `no_public_api` — no public patient-facing API exists for that route.

Cloud routes carry an `integrationId` from the known integration set
(`withings` shipped; `dexcom`, `oura`, `whoop`, `google-health`, `omron`
planned). A `no_public_api` cloud route carries no `integrationId`.

## Verify before shipping

These claims are flagged in `notes` in `devices.json` and must be checked
against vendor documentation (or confirmed with device testing) before the
catalog UI presents them as working routes:

1. **Huawei Health → Health Connect** — write support is unclear; Gadgetbridge
   fallback also needs supported-model and export-path verification.
2. **Xiaomi (Mi Fitness / Zepp Life) → Health Connect** — write support
   unclear; Gadgetbridge fallback needs verification.
3. **Amazfit (Zepp app) → Health Connect** — write support unclear;
   Gadgetbridge fallback needs verification.
4. **Dexcom G7 → Health Connect** — contested in the field; do not present as
   a working relay until verified. Dexcom API v3 partner application is the
   planned cloud route (G6, G7, Dexcom One; regional/model eligibility for
   Dexcom One must be checked).
5. **Abbott FreeStyle Libre 2/3** — no public patient API; cloud route is
   clinic/aggregator only. Health Connect relay is not assumed.
6. **Fitbit Web API** — retired 2026-09-30 (endpoints/OAuth off 2026-11-02);
   Google Health API v4 is the successor. Do not build or document a Fitbit
   Web API connector; Google Health API v4 requires its own verification and
   approval.
7. **Ultrahuman Ring AIR** — Health Connect/HealthKit write support unverified.
8. **Renpho / Eufy / Tanita scales** — Health Connect write support varies by
   model and region; verify before presenting as relay-supported.
9. **Masimo MightySat / Wellue O2Ring / Withings BeamO** — no public patient
   API assumed for Masimo; relay support and BeamO API exposure unverified.
10. **Withings app → Health Connect** — the bundled Withings cloud route is
    the supported path; the Health Connect relay via the Withings app is
    marked `via_relay` but should be verified.
11. **Companion app package ids** — Google Play package ids should be
    re-checked at release time (Google's Fitbit-to-Google Health app
    transition may change the Pixel Watch companion package).

## Trademark and asset policy

Device and vendor names are used nominatively as plain text (trademarks belong
to their owners). No vendor logos or externally hosted images are shipped:
`icon` fields, when present, are bundled asset-key slugs validated by the
catalog parser; external URLs are rejected. Companion-app links are validated
https Play Store URLs with validated package ids.
