# Overview

The **Withings** integration connects Health Assistant to a Withings
account — a Body scale, a blood-pressure monitor, a sleep tracking
mat or an activity tracker. It **pulls** the account's measurements on
every sync through OAuth2: you authorize your own Withings partner app
once, and the connector keeps the tokens fresh afterwards.

## Mental model

- One instance = one Withings partner app + one authorized account. The
  account binding (the Withings user id) is recorded after the consent
  round-trip.
- The client secret and both tokens are credentials, not configuration:
  they are sealed into the encrypted credential store and never appear in
  the instance's configuration or the UI.
- The access token **refreshes before every pull** — a sync never runs
  with a stale token, and a broken credential stops the sync instead of
  producing empty results.
- Pulled measurements flow through the same canonical pipelines as every
  other integration — nothing writes around the platform.

## What it pulls

| Withings data | Lands in |
|---|---|
| Weight, body composition (fat %) | Telemetry store (Biomarker Engine) |
| Blood pressure (systolic, diastolic) | Telemetry store |
| Heart rate, SpO2 | Telemetry store |
| Temperature (body) | Telemetry store |
| Activity summary: steps, distance, calories, total calories, daily heart rate | Telemetry/FHIR store (catalog codes) |
| Sleep summary: sleep duration, sleep heart rate, sleep respiratory rate | Telemetry/FHIR store (catalog codes) |
| Sleep series: stage intervals (awake / light / deep / REM) | `sleep-stage` STATE biomarker |

Measurements whose type has no catalog mapping are still stored — as raw
observations with the gap recorded — never dropped.

**Scope and upgrade:** sleep and activity ride Withings' `user.activity`
OAuth scope alongside `user.metrics`. An instance authorized on an earlier
version with only `user.metrics` keeps its sealed credential and keeps
pulling measures — no re-prompt — while sleep/activity stay off until you
click **Authorize** again to grant the wider scope. The scope syntax and
sleep/activity vendor field shapes are **unverified assumptions** to
confirm before rollout — see
[Pull → Unverified vendor assumptions](pull.md#unverified-vendor-assumptions-follow-up-verification-item).

**Withings free tier caveat:** Withings' free partner app tier is limited
to about **10 linked users**. Each self-hosted administrator registers
their own partner app and callback URL
(`{APP_URL}/api/v1/integrations/withings/oauth/callback`, with `APP_URL`
set to the deployment's public base URL — see
[Connection](connection.md#what-you-need)).

## What it deliberately does not pull

Withings fields without a catalog mapping — activity intensity seconds,
elevation, HR zones/min/max, sleep score, snoring and apnea index, and
per-stage duration quantities — are counted and ignored rather than
invented as new catalog vocabulary. Stage membership lands as categorical
`sleep-stage` markers; total sleep duration carries the quantitative
duration.

## When NOT to use it

- You want hospital two-way sync (read **and** write) — use the **FHIR
  Server (Hospital Sync)** integration.
- The source pushes events to you — use the **Universal Webhook**.
- The source is your own mobile app — use the **Health Assistant Bridge**.

See [Pull](pull.md) for cursors, dedup and canonical units.
