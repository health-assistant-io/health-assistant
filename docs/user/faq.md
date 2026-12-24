# Frequently asked questions

Short answers for the questions that come up most often. Each answer links to
the guide that covers the details.

## Installation and HTTPS

**How do I install Health Assistant?** Run the release installer on a Linux
server with Docker and Compose v2. The installer verifies the release bundle,
generates `.env`, pulls the pinned images, starts the stack and waits until
`/health` and `/ready` answer. It publishes port `8090` by default and binds
to loopback for local access. See the [installation guide](install.md) and the
[server installation steps](../dev/installation.md).

**Do I need HTTPS?** Yes before exposing an instance to the internet — health
data, login credentials and bearer tokens must never cross the network in
cleartext. Choose in-stack TLS with `nginx-TLS.conf` or terminate TLS at your
own proxy, then set `APP_URL`/`FRONTEND_URL` to the public HTTPS origins and
set `HA_COOKIE_SECURE=true`. See [TLS](install.md#tls) and the
[security checklist](install.md#security-checklist).

## Setup wizard

**What is the difference between `/setup` and `/setup/wizard`?** `/setup` is
the one-time first-run administrator wizard that claims a fresh instance and
creates the first admin account. `/setup/wizard` is the guided onboarding
checklist that every user sees afterwards and can reopen any time. Its
completion is computed from live data rather than stored in a state table. See
[Guided onboarding](setup-wizard.md) and
[First administrator](../dev/installation.md#first-administrator).

**Where is the setup token?** The first-run wizard asks for a one-time token
protecting a fresh instance. The installer writes an environment token by
default (`SETUP_TOKEN_MODE=env`); `log`, `time` and `disabled` modes also
exist. Treat the token and startup log as private. See
[Setup-token modes](install.md#setup-token-modes) and
[Troubleshooting](troubleshooting.md#setup-token).

## AI provider

**Is AI required?** No. You can create every record manually — a biomarker
value, an examination, medications, allergies, vaccines and clinical events.
AI adds document extraction, the chat assistant and Magic Fill. See
[Entering data by hand](getting-started-guide.md#entering-data-by-hand-no-ai-needed).

**Which providers are supported?** Connect an OpenAI-compatible provider
(OpenAI itself, a local model via vLLM/Ollama, or a self-hosted gateway) in
**Settings → AI Configuration** (`/settings/ai-config`). Add the provider,
register its models and assign tasks; the API key is encrypted at rest and
masked in every response. If no provider is configured, the pipeline can fall
back to `OPENAI_*` environment variables. See
[AI system and configuration](ai-system.md).

**Does the AI write to my record?** No. The assistant proposes write actions
as review cards; you edit and approve before the write happens through the
canonical REST endpoint. See
[HITL proposals](ai-system.md#41-human-in-the-loop-hitl-proposals).

## Data, backups and export

**Where does my data live?** Records and uploaded files live on the server
you run. Documents and local uploads stay in the uploads volume unless you
configure object storage; backups stay wherever you direct them. See
[Operations](operations.md) and [Object storage](../dev/storage.md).

**How do I back up and restore?** `scripts/backup.sh` produces an encrypted
archive with a database dump, local uploads and a manifest, and records a
`backup_runs` ledger row. Restore always goes into a throwaway target with
`scripts/restore.sh`; cutover is a separate step. The `HA_DATA_KEY` in the
root `.env` encrypts columns at rest and must travel with the restore — see
[the data-key rule](backup-and-migration.md#the-data-key-rule) and the
[restore drill](backup-and-migration.md#restore-drill).

**Can I export my records?** Yes. Administration users can export a FHIR R4B
Bundle plus a BagIt-style ZIP from `/settings/export-import`. Exports include
integrity checks and can be imported into a fresh instance. See
[Export and import](export-import.md).

## Integrations and Android

**How do integrations work?** Open **Settings → Integrations**, review the
permissions derived from the bundled integration manifest, create an instance
bound to one patient, fill the config form and authorize when OAuth is
required. Machine secrets for bridges and webhooks are shown once. See
[Connecting an integration](connect-integrations.md) and
[What you grant when you connect](integration-security.md).

**How does the Android app connect?** The companion app reads Android Health
Connect data (heart rate, steps, weight, SpO₂, sleep) and pushes it through
the Health Assistant Bridge integration to your server. It keeps one Bridge
instance as its connection identity, never holds your login token, stores its
credential in encrypted storage and sends data only between your phone and
your server — no third-party cloud. See [Mobile sync](mobile-sync.md).

**Why does the client get a 401 or another integration error?** A 401 on a
signed bridge or webhook request usually means the machine secret is missing
or rotated, or the device clock is outside the ±5-minute window. Re-pair with
**Show pairing code** and check the device clock. See
[Integration troubleshooting](integration-troubleshooting.md) and
[Troubleshooting](troubleshooting.md#integrations).

## Privacy and telemetry

**Does anything leave my server?** Health Assistant is self-hosted, and the
Android sync moves data only between your phone and your server. Two things
can send data out when you enable them: hosted AI providers receive health
information from documents or chat, and integrations call their upstream
services according to the capabilities you grant. Records, uploaded files,
backups, logs and setup tokens stay under your control. See [What you grant
when you connect](integration-security.md) and
[Privacy and data](install.md#security-checklist).

**What does "telemetry" mean here?** In these guides, telemetry is
high-frequency health data such as heart rate, steps or SpO₂ stored in the
TimescaleDB time-series store so it does not bloat the clinical record store.
See [Telemetry and TimescaleDB](../dev/telemetry-and-aggregation.md) and the
[glossary](glossary.md).

## Still stuck?

See [Troubleshooting](troubleshooting.md) for ports and health checks, the
setup token, login and roles, AI configuration, uploads and OCR, integrations,
calendars, and backup and restore.
