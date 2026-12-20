# Integration troubleshooting

Symptom → cause → fix. The developer-side diagnostics are a page of
their own for extension authors.

## Connecting and status

| Symptom | Cause | Fix |
|---|---|---|
| "Integration is not enabled by system admin." on connect | your deployment's admin disabled the integration | Ask the admin to re-enable it (**Admin → Integrations**) |
| Integrations page says the official catalog is unavailable | the bundled official catalog failed verification on this server (or the page fell back to the already-installed list) | The page still manages installed integrations; check server logs/admin catalog status and install a build whose bundled catalog verifies. A signed remote source that fails keeps the last-good or bundled catalog |
| An integration is marked revoked and cannot be enabled | a signed catalog revocation covers it (bundled or remote) | Revocation is authoritative while it is in the catalog / known-revocation set; existing data is preserved and can be uninstalled |
| The instance sits *pending* with an "Authorize" banner | OAuth flow not finished (or it failed) | Click the banner to re-run authorization; check the FHIR server accepts dynamic client registration |
| Withings authorize fails or returns to the wrong page | callback URL mismatch, wrong client id/secret, or revoked app access | Register your deployment's exact `{APP_URL}/api/v1/integrations/withings/oauth/callback` in the Withings partner console and set `APP_URL` to your public base URL; re-run **Authorize** |
| Withings sleep/activity data is missing | the instance was authorized before 1.1.0 with only `user.metrics` | Click **Authorize** again to grant `user.activity`; the config and sealed credential stay intact |
| Instance shows `error` after a sync | upstream rejected our credentials (token expired/revoked, wrong key) or the integration was revoked | Re-authorize or re-enter the credential; the detail names the failure class. Revoked integrations stay disabled and show the reason |
| Instance shows *paused* and stops syncing | the pause switch was flipped | **Resume** in the integration list; resume re-checks revocation/compatibility/consent first |
| Sync Now says "try again in a moment" | a sync is already running for that instance | Wait; it's protecting against double-writes |
| Sync Now returns `429 circuit_open` / `circuit_probe_throttled` | five consecutive sync failures opened the circuit breaker (900 s cooldown), or a manual probe was attempted within 60 s of the last failure | Wait for the cooldown; a manual Sync Now is the explicit probe (one per 60 s); check the instance diagnostics panel for the failing stream/error class |
| Sync says `partial`, some records dropped | malformed data failed FHIR validation before landing | See the sync detail / Debug Console; fix data shape at the source |

## Bridging (mobile / custom clients)

| Symptom | Cause | Fix |
|---|---|---|
| Client gets 401 "no X-Api-Signature header" | client didn't sign — the connection requires the machine secret | Re-pair: **Show pairing code** → reconfigure the app with the connection code |
| Client gets 401/400 "Invalid or expired request signature" | stale secret (rotated) or device clock skew | Regenerate the pairing code / sync the clock (±5-min window) |
| Pairing code shows, app rejects it | old secret — rotation invalidates previous codes | Regenerate + re-scan |
| Pushed lab report appears twice | your sender reuses no stable report id | Send the upstream's stable id as the exam `id` — re-pushes then dedup |
| Cursor stuck / full re-pull wanted | client not sending a fresh cursor, or you want history again | Use the **Reset Sync Cursor** action on the instance |

## Data surprises

| Symptom | Cause | Fix |
|---|---|---|
| Heart rate not on the biomarker list but counted | heart rate is telemetry-routed (TimescaleDB) | It merges into dashboards/trends; per-reading raw data lives in the telemetry store |
| Mood / blood-type rows show text values | categorical observations are stored as strings (`valueString`) on purpose | — |
| "AI mapping service is currently unavailable" | the AI provider used for ontology mapping isn't reachable | Check **Settings → AI**; already-cached mappings still let syncs land |

## Admin catalog source (system administrators)

| Symptom | Cause | Fix |
|---|---|---|
| `POST /admin/integrations/catalog/source` returns `400 catalog_source_invalid` / `URI_INVALID` / `NET_DENIED` | mode/interval invalid, or the URL is not a valid https URL (userinfo, query, fragment, whitespace and non-https schemes are refused; a URL is allowed only in `remote` mode) | Use `bundled`/`offline` without a URL, or a plain https URL with no query/userinfo for `remote`; `refreshIntervalMinutes` accepts 1–10080 |
| `POST .../catalog/refresh` returns `429 catalog_refresh_rate_limited` | manual admin refreshes are limited to one per 60 s | Wait at least 60 s (the hourly beat also refreshes when `autoRefresh` is on) |
| `POST .../catalog/refresh` returns `409 catalog_refresh_locked` / `catalog_refresh_not_configured` / `catalog_source_changed` | another refresh holds the Redis lock / the source is not `remote` with a URL / the source changed while fetching | Retry later; configure a remote URL; retry after the source change |
| `POST .../catalog/import` returns `409 catalog_stale` or `catalog_conflict` | the document is older than the last-good catalog, or has the same `(generatedAt, catalogVersion)` key with a different digest | Import a newer signed catalog; an explicit audited `force=true` overrides ordering (revocations still only accumulate) |
| A refresh fails but the app still works | failures are fail-closed: `lastError` is recorded, the last-good catalog is kept, then the bundled catalog | Check `GET /admin/integrations/catalog/source` status and audit events (`integration_catalog.refresh_failed` etc.); the admin page never crashes on a bad catalog |

## FAQ

**Can I connect the same integration twice?** Yes, within the
integration's per-user cap — one instance per patient or per account.

**Where did the machine secret requirement come from?** Security
hardening: a URL's UUID identifies a connection but proves nothing; all
machine traffic is signed.

**Who may see my integrations?** Their instances belong to the user that
created them; data lands on the bound patient; tenant admins see the
audit trail, not your config secrets.

**Can I turn off just one alert type?** Yes — a per-kind mute rides both
each notification (inline "Turn off this kind") and the instance's
Notifications tab.
