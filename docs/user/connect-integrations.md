# Connecting an integration

Integrations connect Health Assistant to your data sources: wearables,
hospital FHIR servers, custom webhook senders, your own mobile or backend
clients. Every integration is reviewed with the product and ships inside
Health Assistant — nothing third-party is loaded into your server.

## The catalog

**Settings → Integrations** lists what's available from the server's
signed official catalog (bundled with the image; a system admin can opt
into a signed remote source or import one offline — see the
[Integrations Framework](../dev/integrations-framework.md#catalog-operations-runbook)).
Seven integrations ship today:

| Integration | What it does |
|---|---|
| Developer Dummy Data | A reference integration that generates sample data — useful to preview the whole flow |
| Health Assistant Bridge | A signed two-way connection for your mobile app or custom client |
| FHIR Server (Hospital Sync) | Connects to a hospital EHR via OAuth2 (SMART-on-FHIR) or a tokenless local FHIR server |
| FHIR Client (Keyed Pull) | Pulls records from an external FHIR R4 server that issues a static access token |
| Withings | Pulls your Withings scale, blood-pressure monitor, heart-rate/SpO2/temperature measures, activity summaries and sleep summaries/stages through your own Withings partner app (OAuth2) |
| MCP Client | Exposes an external tool server's tools to the AI assistant |
| Universal Webhook | Receives signed webhooks from any sender you control |

A **device catalog** section on the same page lists supported wearable and
home-medical device models grouped by category (searchable and filterable).
Each device shows its connection route per platform — Health Connect relay
(via the vendor companion app), cloud connector, Gadgetbridge, Apple Health
export or HealthKit — and its status, setup steps, and a validated companion
app store link. Cloud routes open the vendor integration's install flow in
one click; relay devices explain the companion app + Health Connect setup.
No vendor logos or remote assets are loaded — icons are bundled.

## Connecting — the flow

1. **Open the integration** from the catalog and read its documentation
   (each card carries a Documentation dialog with setup guidance).
2. **Review permissions** — the official catalog's install flow is
   **Details → Permissions → Configure → Done**. The permission prompt is
   derived only from the bundled integration manifest (capabilities and data
   classes), never from catalog display text. A new capability added by an
   upgrade requires fresh consent; unchanged grants carry over; a denial
   blocks enabling the integration until it is granted. The current-digest
   consent is re-checked before every provider action too — sync, custom and
   notification actions, signed webhook/API traffic and chat tools: an
   already-active instance stops executing (audited) if an update adds a
   capability until you grant it, while unchanged capabilities from a baseline
   keep working.
3. **Create an instance** — a connection bound to one patient. A user
   with several patients (or several wearable accounts) creates one
   instance each; per-user limits apply per integration.
4. **Fill the config form** — what it asks depends on the integration:
   an instance name, a sync interval, which metrics to generate, or only
   a server URL for OAuth integrations.
5. **Authorize** (OAuth integrations only) — the instance sits in
   *pending* with an "Authorize" banner until the server's OAuth
   round-trip finishes with the upstream.
6. **Sync** — "Sync now" pulls immediately; the background cycle
   thereafter follows each instance's own interval.

## Pausing, resuming and uninstalling

- **Pause** stops syncing and machine traffic for that instance while
  keeping its records and configuration; the integration list shows it as
  *paused*. **Resume** re-checks revocation, compatibility and consent
  before re-enabling.
- **Uninstall** removes the instance, its sealed credentials, sync state,
  sync history and debug logs, and keeps stored observations/clinical
  records, consent decisions, audit events, revoked share links and
  deactivated mobile push targets. The confirmation states that
  `dataRetention` split explicitly.
- The instance's **diagnostics** panel shows the latest run, error class,
  request count, backoff/rate-limit state and circuit-breaker state
  (`closed` / `open` / `half_open`). When the breaker is open, background
  retries pause until the cooldown or a probe; a manual **Sync now** is
  allowed as a probe at most once per 60 seconds and answers a typed `429`
  while throttled.
- An integration revoked by the catalog can no longer be installed or
  enabled; an already-active instance is disabled (data preserved) with a
  localized reason. Revocation is re-checked at startup, refresh and every
  execution path.

## Machine secrets (bridges and webhooks)

Connections that *receive* data from machines (the Bridge, webhooks) are
provisioned with an HMAC signing secret at creation. Health Assistant
shows it **exactly once** — in the success box right after you create the
instance. Store it in your client immediately:

- it never appears in plain text again (the UI shows `***`),
- every machine request must be signed with it — unsigned traffic is
  rejected,
- the **Show pairing code** action gives the whole connection string
  (`base_url | integration_id | api_secret`) for the mobile app's
  scanner; regenerating rotates the secret immediately, which signs out
  previously paired devices.

## Access tokens (keyed pulls)

Integrations that *poll* a remote server with a static token (the FHIR
Client) seal the token into the encrypted credential store instead of the
instance configuration:

- the config form's token field is sealed on save — it never appears in
  the stored configuration (the UI shows `***`),
- re-submitting the form with a new token rotates the sealed credential
  in place; leaving it blank keeps the current one,
- **revoking the credential stops the sync immediately** — the instance
  flips to an error state and pulls nothing rather than running
  unauthenticated. Un-revoke or reconnect to resume,
- official integration credential slots are bound to the bundled manifest
  (digest and declared secret slots); a slot that is unstamped or no longer
  matches the shipped manifest fails closed and asks you to reconnect.
  Pre-upgrade unstamped slots are repaired on server startup, and an OAuth
  reauthorization recovers the stored client secret and re-binds the slot to
  the current bundled manifest.

## OAuth connectors (Withings)

The Withings connector uses the same sealed credential store, plus the
standard OAuth consent round-trip:

- the config form asks for **your own Withings partner app's** client id
  (non-secret) and client secret (sealed on save) — you register the
  free partner app at partner.withings.com with your deployment's exact
  callback URL, `{APP_URL}/api/v1/integrations/withings/oauth/callback`
  (for example
  `https://health.example.org/api/v1/integrations/withings/oauth/callback`;
  set `APP_URL` to your canonical public base URL). Withings' free partner
  tier is limited to about **10 linked users** — each self-hosted
  administrator uses their own app,
- the consent request asks for `user.metrics` and `user.activity`
  (`user.activity` covers activity summaries and sleep); an instance
  authorized before connector 1.1.0 keeps its configuration and sealed
  credential and keeps pulling measures — click **Authorize** again to
  grant the wider scope for sleep/activity,
- **Authorize** runs the consent round-trip: Withings' consent page, then
  the access/refresh token pair joins the SAME sealed credential slot as
  the client secret, and the Withings account binding is recorded as
  non-secret metadata,
- the access token **refreshes automatically before every pull** and the
  refresh reseals the slot in place — no manual token management,
- if you revoke the app's access on the Withings side (or the secret
  changes in the partner console), the next refresh fails closed: the
  instance flips to an error state with a reconnect prompt instead of
  pulling with a broken credential. Re-authorize to resume.

## After connecting

- The **instance detail** page shows status, last sync, and the custom
  actions the integration provides (Show Status, Reset Sync Cursor,
  Test Connection, Push now, …).
- **Debug mode** toggles the Debug Console for raw payload inspection.
- **Notifications** tab (when the integration reports kinds) — fine-tune
  which alerts you receive; each notification also carries an inline
  "Turn off this kind".

See also [What you grant when you connect](integration-security.md) and
[Troubleshooting](integration-troubleshooting.md).
