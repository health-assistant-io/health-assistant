# Getting started

Health Assistant is a self-hosted, open-source health records platform. Keep
lab results, documents, medications and measurements together on a server you
control, switch between people, check a result against earlier readings and
choose who can access each record.

> **For personal record keeping.** Health Assistant is not certified for
> clinical use. Do not rely on it for diagnosis or treatment decisions.

## Quick start

1. **Install and open the app.** Follow the [installation guide](install.md)
   or the [server installation guide](../dev/installation.md). A fresh
   install redirects to the first-run administrator wizard at `/setup`; enter
   the active setup token from the installer or backend log, then create the
   first administrator and organization.
2. **Sign in and pick a person.** After sign-in, use the person switcher in
   the header to select or create the active person at `/patients`. Most pages
   stay empty until a person is selected.
3. **Optional: connect an AI provider.** Go to **Settings → AI
   Configuration** (`/settings/ai-config`) to add an OpenAI-compatible
   provider, register models and assign tasks. The app works without AI; you
   enter records manually instead of extracting them from documents.
4. **Upload a lab report.** Use **Create → New examination** or
   **Examinations → Smart & bulk upload** (`/examinations/upload`) to attach a
   PDF, image or photo. Processing runs in the background and the results
   appear under **Documents** (`/documents`) and **Biomarkers**
   (`/biomarkers`).
5. **Read your results.** Open **Biomarkers** (`/biomarkers`) for normalized
   values, reference-range flagging and trends, then open an examination
   (`/examinations/:id`) to see its documents, notes and linked results in one
   place.

**The AI never writes your record.** AI-proposed changes open a review card;
you edit and approve, and only then does the write happen through the same
endpoint a manual action would use.

## User guide

### Start here

- [Self-hosted installation](install.md) — release installer, production
  deployment, HTTPS and the security checklist.
- [Getting started guide](getting-started-guide.md) — from first login to a
  working record: person, upload, trends, treatments, journeys and AI chat.
- [Guided onboarding (setup wizard)](setup-wizard.md) — the reopenable
  checklist that tracks configuration per role and per patient.
- [Visual tour](visual-tour.md) — screenshots of the main pages.

### Operations and data

- [Operations: install, update and restore](operations.md) — product-specific
  install, update, rollback, backup and restore commands.
- [Backup, restore and migration](backup-and-migration.md) — encrypted
  archives, off-host destinations, the data-key rule and the restore drill.
- [Export and import](export-import.md) — FHIR R4B Bundle and BagIt-style ZIP
  exports with integrity checks.
- [Glossary](glossary.md) — the load-bearing product terms in plain language.
- [Frequently asked questions](faq.md) — install, setup, AI, data, backups,
  integrations, Android and privacy.
- [Troubleshooting](troubleshooting.md) — ports and health checks, setup
  token, login and roles, AI configuration, uploads and OCR, integrations,
  calendars, backup and restore.

### Integrations and devices

- [Connecting an integration](connect-integrations.md) — the catalog, config
  flow, OAuth, access tokens and machine secrets.
- [What you grant when you connect](integration-security.md) — declared
  capabilities, patient binding, encrypted secrets and the audit trail.
- [Integration troubleshooting](integration-troubleshooting.md) — symptom,
  cause and fix tables.
- [Cloud calendars](cloud-calendars.md) — publish examinations and clinical
  events with redaction and attributable-only inbound.
- [Mobile sync (Android)](mobile-sync.md) — Health Connect data through the
  Health Assistant Bridge.

### Settings, AI and personas

- [Personas and scoped behavior presets](personas.md) — versioned behavior
  presets that can narrow tools and choose a reply language.
- [AI system and configuration](ai-system.md) — providers, models, task
  assignments, the agentic assistant and human-in-the-loop proposals.

Looking for architecture, API, deployment or the extension SDK? Start at the
[developer guide](../dev/README.md).
