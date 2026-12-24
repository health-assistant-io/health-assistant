# Troubleshooting

Common problems and where to fix them. Developer-side diagnostics for stuck
OCR and extraction tasks live in the
[Task debugging guide](../dev/task-debugging-guide.md) and the
[Integration SDK developer FAQ](../dev/sdk/troubleshooting-and-faq.md).

## Ports and health checks

The installer checks every published host port before it pulls or starts
anything, and names the `.env` variable to change. The defaults are:

| Port | Variable | Default |
|---|---|---|
| 8090 | `HTTP_PORT` | 8090 — the single public port (nginx) |
| 5432 | `POSTGRES_PORT` | 5432 (loopback) |
| 6379 | `REDIS_PORT` | 6379 (loopback) |
| 8000 | `BACKEND_PORT` | 8000 (loopback) |
| 3000 | `FRONTEND_PORT` | 3000 (loopback) |
| 5555 | `FLOWER_PORT` | 5555 (loopback) |

Change the variable in `.env` and re-run `./scripts/install.sh`, or let the
installer pick free ports itself:

```bash
./scripts/install.sh --auto-ports
```

Find what is holding a port with `ss -ltnp | grep ':6379'` or
`lsof -i :6379`.

**Health checks.** The stack exposes liveness at `/health` and readiness at
`/ready`. After startup expect HTTP 200 from readiness:

```bash
curl -fsS -i http://127.0.0.1:8090/ready
```

If the backend does not become healthy, inspect the backend and migration logs:

```bash
docker compose --env-file .env -f docker/docker-compose.standalone.yml logs backend --tail=100
docker compose --env-file .env -f docker/docker-compose.standalone.yml logs migrate --tail=50
```

Common causes are a port conflict or a database volume from a previous install
whose password no longer matches `.env`; deleting `.env` discards the keys and
credentials the data was created with. See the
[installation troubleshooting section](install.md#troubleshooting).

## Setup token

On a fresh install, the first-run admin wizard at `/setup` requires a one-time
setup token so a stranger cannot claim the instance first. The available modes
are:

| Mode | Behaviour |
|---|---|
| `env` (what the installer writes) | Seeds the token from `SETUP_BOOTSTRAP_TOKEN`; the launcher composes the wizard URL with `?token=<value>`. The token lives in the 0600 `.env` and is printed once. |
| `log` | The backend mints a one-time random token and writes it to the container log at first boot. |
| `time` | Tokenless for `SETUP_TOKEN_GRACE_MINUTES` (default 30) after first boot, then required (falls back to `log` if no env token was set). |
| `disabled` | Never requires a token; logs a security warning on every fresh boot. Use only behind a firewall, VPN or loopback bind. |

**Standalone Compose v0.18.0 and earlier** uses the backend's default log
mode, so the link printed by the installer can contain a different token.
Check the latest backend startup log for `FIRST-RUN SETUP REQUIRED` and enter
the token from the current boot:

```bash
docker compose --env-file .env -f docker/docker-compose.standalone.yml logs backend
```

Never paste the token or startup log into an issue or support chat. For
automation without a browser, create the first admin from the CLI:

```bash
docker compose --env-file .env -f docker/docker-compose.standalone.yml exec backend \
  python scripts/create_system_admin.py --email admin@example.com --password securepassword --tenant "My Organization"
```

The email and password above are placeholders; `--password` is required and
must be at least 8 characters. See [Setup-token modes](install.md#setup-token-modes)
and [First administrator](../dev/installation.md#first-administrator).

## Login and roles

- **First run:** a fresh install detects that no admin exists and redirects to
  the first-run wizard instead of the login screen. Returning users sign in
  with the email and password set up during first run.
- **Roles:** `SYSTEM_ADMIN` runs the whole install, `ADMIN` runs a tenant,
  and `MANAGER` and `USER` get progressively narrower views. The role model
  and tenant boundaries are described in
  [Users, tenants and roles](../dev/tenancy-and-user-management.md).
- **Linking a person to your account:** a patient record's `user_id` is set
  by an admin; once linked, the app auto-selects you on login and your linked
  records appear on **Profile** (`/profile`).
- **Sessions:** **Settings → Security → Active sessions** lists signed-in
  devices; **Revoke** signs one device out and **Sign out others** keeps the
  current device. Personal API tokens and SCIM tokens are shown once; rotate
  them if lost. See [Your account sessions and API tokens](integration-security.md#your-account-sessions-and-api-tokens).
- **SSO outage:** an SSO outage can only fail the SSO flow; the local password
  path is untouched. See the [REST API reference](../dev/api.md) for the
  `/auth/sso/*` routes.

## AI configuration

The app runs without AI. If document extraction, chat or Magic Fill fails,
check the provider and task assignment first:

1. Open **Settings → AI Configuration** (`/settings/ai-config`) and confirm
   the provider is active, its models are registered and the tasks are
   assigned. Personal settings inherit from the tenant or instance where not
   overridden.
2. A missing or inactive assignment falls back to the `OPENAI_*` environment
   variables; if neither is set, OCR fails with a clear error.
3. Check what is resolved for a task:

```bash
curl -s http://localhost:8000/api/v1/ai-config/default-for-task/ocr \
  -H "Authorization: Bearer $TOKEN" | jq
curl -s http://localhost:8000/api/v1/ai-config/default-for-task/nlp \
  -H "Authorization: Bearer $TOKEN" | jq
```

A `null` provider or `is_active: false` means the assignment is not ready.
Upstream `401 Unauthorized` means the API key is invalid; rotate it in
**Settings → AI Configuration**. Upstream `429 Too Many Requests` means the
provider rate-limited the call. See [AI system and configuration](ai-system.md)
and [Verify the AI/OCR provider](../dev/task-debugging-guide.md).

## Uploads and OCR

A document moves through `uploaded → processing → completed|failed`, while the
examination moves through extraction phases. A stuck task is almost always one
of: the Celery worker is not running, the upstream OCR/LLM provider is
unreachable, the source file is missing on disk, or the AI configuration is
mis-bound.

- **Watch progress:** open **Task Manager** (`/task-monitor`). A stalled badge
  is visual after 10 minutes; the worker hard task limit is 15 minutes and
  beat cleanup marks stale rows failed after 20 minutes.
- **Check the worker:** `docker compose ps` and
  `docker compose logs --tail=200 celery` (or your service manager). If Celery
  is not running, queued tasks silently accumulate in Redis.
- **Retry:** click **Retry** on the row or call
  `POST /api/v1/task-monitor/documents/retry/{document_id}` /
  `POST /api/v1/task-monitor/examinations/retry/{examination_id}`. Retry
  re-enqueues the task and calls the provider again.
- **Read the error:** `FileNotFoundError` means the source file moved or
  permissions changed; a `pydicom` error means the `.dcm` file is corrupt and
  the file must be re-uploaded; `401` or `429` points at the AI provider.
- **Known extraction limitations:** an unconvertible unit is flagged rather
  than guessed, repeated rows are not de-duplicated within a document, and
  re-extraction replaces the examination's observations. See
  [Extraction limitations](../dev/extraction-gaps.md).

Full triage steps and curl examples are in the
[Task debugging guide](../dev/task-debugging-guide.md). The pipeline and status
vocabulary are in the [extraction pipeline doc](../dev/extraction-pipeline.md).

## Integrations

Symptom → cause → fix for most connection issues:

| Symptom | Cause | Fix |
|---|---|---|
| "Integration is not enabled by system admin." | The deployment admin disabled the integration | Ask the admin to re-enable it in **Admin → Integrations**. |
| Instance sits *pending* with an "Authorize" banner | OAuth flow not finished or failed | Click the banner to re-run authorization; check the upstream accepts the callback. |
| Withings authorize returns to the wrong page | Callback URL mismatch, wrong client id/secret or revoked access | Register `{APP_URL}/api/v1/integrations/withings/oauth/callback` in the Withings partner console and set `APP_URL` to the public base URL. |
| Instance shows `error` after sync | Upstream rejected credentials or the integration was revoked | Re-authorize or re-enter the credential; the detail names the failure class. |
| Instance is *paused* and stops syncing | The pause switch was flipped | **Resume** in the integration list; resume re-checks revocation, compatibility and consent. |
| Sync Now returns `429 circuit_open` / `circuit_probe_throttled` | Consecutive sync failures opened the circuit breaker (900 s cooldown), or a manual probe was attempted within 60 s | Wait for the cooldown and check the instance diagnostics panel. |
| Client gets 401 "no X-Api-Signature header" | The client did not sign the request | Re-pair: **Show pairing code** and reconfigure the app. |
| Client gets "Invalid or expired request signature" | Rotated secret or device clock skew | Regenerate the pairing code or sync the clock (±5-minute window). |
| Cursor stuck or full re-pull wanted | The client is not sending a fresh cursor | Use the **Reset Sync Cursor** action on the instance. |
| "AI mapping service is currently unavailable" | The AI provider used for ontology mapping is unreachable | Check **Settings → AI**; cached mappings still let syncs land. |

See [Integration troubleshooting](integration-troubleshooting.md) and
[Connecting an integration](connect-integrations.md).

## Cloud calendars

- **Status values:** a binding reports `ok`, `degraded`, `failing`, `stale`,
  `needs-auth` or `needs-secret`. A failing sync stops and reports instead of
  retrying forever.
- **Authorization:** OAuth providers (Google, Microsoft) open the provider
  consent screen; app-password providers (Nextcloud, iCloud, Fastmail, CalDAV)
  use a password you create at the provider. Revoke the password there to
  disconnect.
- **Test and reconnect:** use **Test** for a read-only check, **Sync now** to
  run a sync and the trash button to disconnect (which removes the link and
  stored credentials but keeps clinical records).
- **Privacy:** detail is redacted by default (`neutral`); `full` detail is
  opt-in and explicitly confirmed. Inbound events are written only when
  attributable and otherwise appear as unverified suggestions.

See [Cloud calendars](cloud-calendars.md) and the
[implementation notes](../dev/cloud-calendars.md).

## Backup and restore

- **Backup:** `scripts/backup.sh` writes an encrypted archive containing the
  database dump, local uploads and a manifest, and records a `backup_runs`
  ledger row. Off-host runs require `BACKUP_ENCRYPTION_KEY` (OpenSSL) or
  `BACKUP_AGE_RECIPIENT` (age); the key must stay off the VM.
- **Restore is throwaway-target:** `--target` is required, must name a fresh
  disposable database, and the script refuses the live database, `postgres`,
  template and test databases. Confirm non-interactively with `--yes`:

```bash
bash scripts/restore.sh /path/to/<archive>.tar.gz \
  --target <throwaway-db> --with-env --yes
```

- **Uploads and object storage are not restored by the script:** restore or
  re-point the uploads volume/object store separately before cutover.
- **Data key:** `HA_DATA_KEY` in the root `.env` encrypts columns at rest.
  Keep it with the data — restore it with `--with-env` or copy `.env` before
  restoring, then merge the keys you need by hand.
- **Monitor:** backup health reports `ok`, `stale`, `failed`, `unconfigured`
  or `no_scheduler`; run the restore drill after any version change.

See [Backup, restore and migration](backup-and-migration.md) and
[Operations](operations.md#restore).
