<!-- NEURONECTION:HEADER:START -->
<div align="center">

<img src="frontend/public/icon.png" alt="Health Assistant logo" width="96">

# Health Assistant

Manage health records on your own server and pair an Android device.

[![Release](https://img.shields.io/github/v/release/health-assistant-io/health-assistant)](https://github.com/health-assistant-io/health-assistant/releases) [![License](https://img.shields.io/badge/license-Apache--2.0-green.svg)](LICENSE) [![Status: beta](https://img.shields.io/badge/status-beta-yellow.svg)](#scope--limitations) [![Platforms: Docker](https://img.shields.io/badge/platform-Docker-lightgrey.svg)](#quick-start)

**[Self-host](#self-host) · [Documentation](#documentation)**

Part of the <a href="https://neuronection.com/"><picture><source media="(prefers-color-scheme: dark)" srcset="https://neuronection.com/logos/neuronection-dark.png?v=4"><img src="https://neuronection.com/logos/neuronection.png?v=4" height="22" align="middle" alt=""></picture>&nbsp;<picture><source media="(prefers-color-scheme: dark)" srcset="https://neuronection.com/logos/neuronection-wordmark-dark.png?v=4"><img src="https://neuronection.com/logos/neuronection-wordmark.png?v=4" height="14" align="middle" alt="Neuronection"></picture></a> family

<a href="docs/SCREENSHOTS.md"><img src="docs/images/visual-tour.gif" width="720" alt="Health Assistant visual tour"></a>

</div>
<!-- NEURONECTION:HEADER:END -->

## What is Health Assistant?

Keep lab results, documents, medications and measurements together on a server you control. Switch between people, check a result against earlier readings and choose who can access each record.

> **For personal record keeping.** Health Assistant is not certified for clinical use. Do not rely on it for diagnosis or treatment decisions.

<!-- NEURONECTION:INSTALLATION:START -->
## Quick start

### Self-host

Run Health Assistant on your own Linux server with Docker and Compose v2.

<details>
<summary><strong>Requirements</strong></summary>

- Bash 4+, curl, tar, Python 3, OpenSSL and `sha256sum` or `shasum`
- A non-root account that can run Docker without sudo
- 8 GB RAM and a free port (default `8090`)

</details>

#### 1. Prepare the installer folder

Run the steps in the same terminal on the server. Stop if a command fails.

```bash
mkdir -p ~/.local/share/neuronection/installers
cd ~/.local/share/neuronection/installers
```

#### 2. Download the installer

```bash
curl -fLO https://github.com/health-assistant-io/health-assistant/releases/latest/download/health-bootstrap.sh
```

#### 3. Install and start

Review `health-bootstrap.sh` before running it. The installer verifies the release bundle, generates `~/health-assistant/.env` and starts the app on the server's loopback interface.

```bash
bash health-bootstrap.sh -- --bind 127.0.0.1 --app-url http://127.0.0.1:8090
```

<details>
<summary>Optional · Customize <code>.env</code> before the first start</summary>

Instead of the command above, generate the configuration without starting the app.

```bash
bash health-bootstrap.sh -- --bind 127.0.0.1 --app-url http://127.0.0.1:8090 --env-only
```

Open `~/health-assistant/.env` in your editor. Change `HTTP_PORT` if port 8090 is in use. Update `APP_URL` to match. Keep the generated credentials private and unchanged. Save the file, then start the app.

```bash
cd ~/health-assistant
bash scripts/install.sh
```

[Configuration reference](docs/dev/installation.md#configuration-reference-env)

</details>

#### 4. Access the application

Wait for the installer to report success, then [check readiness](docs/dev/installation.md#check-the-first-start). If you changed the port, use it in the URL and SSH tunnel.

| Where you connect from | How to connect |
| --- | --- |
| On the server | [Open Health Assistant](http://127.0.0.1:8090) |
| Another computer | [Open an SSH tunnel](docs/dev/installation.md#connect-to-the-server) |
| A public domain | [Configure HTTPS and a reverse proxy](docs/dev/installation.md#reverse-proxy-bring-your-own) |

> [!IMPORTANT]
> Keep setup links and tokens private. Complete the administrator setup before sharing access.

#### 5. First steps

1. Open [the setup wizard](http://127.0.0.1:8090/setup) and enter the [active setup token](docs/dev/installation.md#first-administrator). Choose your administrator email, password and organization name.
2. Follow the [getting started guide](docs/GETTING_STARTED_GUIDE.md) to create a patient profile.
3. Configure [HTTPS](docs/INSTALL.md#tls) and [backups](docs/BACKUP_AND_MIGRATION.md) before sharing access or [pairing Android](https://github.com/health-assistant-io/health-assistant-android).

**Installation & maintenance**

[Alternative installation methods](docs/dev/installation.md) · [Updates](docs/dev/installation.md#updating-a-bundle-install) · [Backups](docs/dev/installation.md#backups) · [Troubleshooting](docs/dev/installation.md#troubleshooting)
<!-- NEURONECTION:INSTALLATION:END -->

## Features

| Task | What you can do |
| --- | --- |
| [Build a record](docs/GETTING_STARTED_GUIDE.md) | Add a person, upload a lab report and compare biomarker trends. |
| [Connect devices](docs/user/connect-integrations.md) | Link integrations and sync selected measurements from Android. |
| [Review documents](docs/AI_SYSTEM.md) | Configure optional text extraction and check the results against the original. |
| [Review AI proposals](docs/AI_SYSTEM.md#41-human-in-the-loop-hitl-proposals) | Inspect and edit a proposed record change before you approve it. |
| [Exchange records](docs/FHIR_R4_FACADE.md) | Check which FHIR R4 resources and operations the server supports before connecting another system. |
| [Manage reference data](https://github.com/health-assistant-io/health-assistant-seeds) | Review catalog updates and approve the exact pack before applying it. |

<details>
<summary>Supported FHIR R4 resources</summary>

The API at `/api/v1/fhir/R4/` exposes **20 resources** (Patient, Observation, Condition, EpisodeOfCare, Encounter, AllergyIntolerance, MedicationStatement, MedicationRequest, Medication, Substance, Immunization, DiagnosticReport, DocumentReference, Device, Communication, Organization, Practitioner, Provenance, CodeSystem, ValueSet).

</details>

## Supported providers

<!-- NEURONECTION:PROVIDERS:START -->
| Task | Options |
| --- | --- |
| Chat and language models | OpenAI or an OpenAI-compatible endpoint such as a self-hosted vLLM server |
| Document processing | Tesseract for OCR and spaCy for text processing |
<!-- NEURONECTION:PROVIDERS:END -->

[Configure providers and assign models](docs/AI_SYSTEM.md). Review where each task sends data before enabling it for health records.

<!-- NEURONECTION:LANGUAGES:START -->
## Languages

English · Ελληνικά · español · Deutsch · français · 简体中文
<!-- NEURONECTION:LANGUAGES:END -->

<!-- NEURONECTION:DOCUMENTATION:START -->
## Documentation

| Task | Guides |
| --- | --- |
| Get started | [First steps](docs/GETTING_STARTED_GUIDE.md) · [Setup wizard](docs/SETUP_WIZARD.md) · [AI settings](docs/AI_SYSTEM.md) |
| Run a server | [Installation](docs/dev/installation.md) · [Operations](docs/INSTALL.md) · [Backups](docs/BACKUP_AND_MIGRATION.md) |
| Build and contribute | [Development](docs/DEVELOPMENT.md) · [Architecture](docs/ARCHITECTURE.md) · [All guides](docs/README.md) |

[![FastAPI](https://img.shields.io/badge/FastAPI-005571?style=flat&logo=fastapi)](https://fastapi.tiangolo.com/) [![React](https://img.shields.io/badge/React-20232A?style=flat&logo=react&logoColor=61DAFB)](https://react.dev/) [![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat&logo=docker&logoColor=white)](https://www.docker.com/)
<!-- NEURONECTION:DOCUMENTATION:END -->

## Privacy & data

Records and uploaded files live on your infrastructure. Hosted AI services can receive health information from documents or chat. Review [integration permissions](docs/user/integration-security.md) and the [security checklist](docs/INSTALL.md#security-checklist) before connecting services. Keep backups, logs and setup tokens private.

<!-- NEURONECTION:SECURITY:START -->
## Security

Report vulnerabilities privately using the [security policy](SECURITY.md).
<!-- NEURONECTION:SECURITY:END -->

## Scope & limitations

- The [server stack](docs/dev/deployment.md) uses TimescaleDB for time-series data and Celery workers for extraction, reminders and synchronization. Running the API alone leaves background work queued.
- FHIR R4 support is partial. Check the [supported resources](docs/FHIR_R4_FACADE.md) before planning an integration.
- Health Assistant is independent of Home Assistant and Nabu Casa.

### Disclaimer

The app and its AI explanations are informational. Consult a qualified clinician for medical advice. Self-hosting alone does not establish HIPAA or GDPR compliance.

<!-- NEURONECTION:COMMUNITY:START -->
## Community & support

[![Join our Discord](https://img.shields.io/badge/Join_our_Discord-5865F2?logo=discord&logoColor=white)](https://discord.gg/Wfx5J9RZRh)
[![Follow Neuronection on LinkedIn][linkedin-follow-badge]](https://www.linkedin.com/company/144838950/)

- [Report a bug or suggest a feature](https://github.com/health-assistant-io/health-assistant/issues). Leave personal data and credentials out of public posts.
- [Contribute to the project](CONTRIBUTING.md) and read the [code of conduct](CODE_OF_CONDUCT.md).

[linkedin-follow-badge]: https://img.shields.io/badge/Follow_on_LinkedIn-0A66C2?logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0id2hpdGUiPjxwYXRoIGQ9Ik0yMC40NSAyMC40NWgtMy41NXYtNS41N2MwLTEuMzMtLjAzLTMuMDQtMS44NS0zLjA0LTEuODUgMC0yLjE0IDEuNDUtMi4xNCAyLjk0djUuNjdIOS4zNlY5aDMuNDF2MS41NmguMDVjLjQ4LS45IDEuNjQtMS44NSAzLjM3LTEuODUgMy42IDAgNC4yNyAyLjM3IDQuMjcgNS40NnY2LjI4ek01LjM0IDcuNDNhMi4wNiAyLjA2IDAgMSAxIDAtNC4xMiAyLjA2IDIuMDYgMCAwIDEgMCA0LjEyek03LjEyIDIwLjQ1SDMuNTZWOWgzLjU2djExLjQ1ek0yMi4yMiAwSDEuNzdDLjc5IDAgMCAuNzcgMCAxLjcydjIwLjU1QzAgMjMuMjMuNzkgMjQgMS43NyAyNGgyMC40NWMuOTggMCAxLjc4LS43NyAxLjc4LTEuNzNWMS43MkMyNCAuNzcgMjMuMiAwIDIyLjIyIDB6Ii8%2BPC9zdmc%2B
<!-- NEURONECTION:COMMUNITY:END -->

<!-- NEURONECTION:ECOSYSTEM:START -->
---

<div align="center">

<a href="https://neuronection.com/" title="Neuronection family"><picture><source media="(prefers-color-scheme: dark)" srcset="https://neuronection.com/logos/neuronection-dark.png?v=4"><img src="https://neuronection.com/logos/neuronection.png?v=4" height="32" align="middle" alt=""></picture>&nbsp;<picture><source media="(prefers-color-scheme: dark)" srcset="https://neuronection.com/logos/neuronection-wordmark-dark.png?v=4"><img src="https://neuronection.com/logos/neuronection-wordmark.png?v=4" height="21" align="middle" alt="Neuronection"></picture></a>

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="https://neuronection.com/logos/health.png?v=4" height="28" alt="Health Assistant">
      <br>
      <a href="https://neuronection.com/en/health/"><strong>Health Assistant</strong></a> &nbsp;<img src="https://img.shields.io/badge/Current_project-0969da?style=flat" height="17" align="middle" alt="Current project">
      <br><sub>Keep health records on your own server and track changes in lab results over time.</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="https://neuronection.com/logos/career.png?v=4" height="28" alt="Career Assistant">
      <br>
      <a href="https://neuronection.com/en/career/"><strong>Career Assistant</strong></a>
      <br><sub>Compare career paths, find openings and tailor your CV to a role.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center" valign="bottom">
      <a href="https://github.com/health-assistant-io/health-assistant" title="Health Assistant on GitHub"><img src="https://api.iconify.design/mdi/github.svg?color=%230969da" width="18" height="18" align="middle" alt="Health Assistant on GitHub"></a>
      &nbsp;&nbsp;
      <a href="https://health-assistant.io/docs" title="Health Assistant Docs"><img src="https://api.iconify.design/lucide/book-open.svg?color=%230969da" width="17" height="17" align="middle" alt=""> Docs</a>
      &nbsp;&nbsp;
      <a href="https://health-assistant.io" title="Health Assistant Website"><img src="https://api.iconify.design/lucide/globe.svg?color=%230969da" width="17" height="17" align="middle" alt=""> Website</a>
    </td>
    <td width="50%" align="center" valign="bottom">
      <a href="https://github.com/neuronection/career-assistant" title="Career Assistant on GitHub"><img src="https://api.iconify.design/mdi/github.svg?color=%230969da" width="18" height="18" align="middle" alt="Career Assistant on GitHub"></a>
      &nbsp;&nbsp;
      <a href="https://github.com/neuronection/career-assistant/tree/main/docs" title="Career Assistant Docs"><img src="https://api.iconify.design/lucide/book-open.svg?color=%230969da" width="17" height="17" align="middle" alt=""> Docs</a>
      &nbsp;&nbsp;
      <a href="https://neuronection.com/en/career/" title="Career Assistant Website"><img src="https://api.iconify.design/lucide/globe.svg?color=%230969da" width="17" height="17" align="middle" alt=""> Website</a>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="https://neuronection.com/logos/study.png?v=4" height="28" alt="Study Assistant">
      <br>
      <a href="https://neuronection.com/en/study/"><strong>Study Assistant</strong></a>
      <br><sub>Turn course materials into study notes and practice questions.</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="https://neuronection.com/logos/desktop.png?v=4" height="28" alt="Desktop Assistant">
      <br>
      <a href="https://neuronection.com/en/desktop/"><strong>Desktop Assistant</strong></a>
      <br><sub>Use a global shortcut to ask questions by text or voice on Windows, Linux and macOS.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center" valign="bottom">
      <a href="https://github.com/neuronection/study-assistant" title="Study Assistant on GitHub"><img src="https://api.iconify.design/mdi/github.svg?color=%230969da" width="18" height="18" align="middle" alt="Study Assistant on GitHub"></a>
      &nbsp;&nbsp;
      <a href="https://github.com/neuronection/study-assistant/tree/main/docs" title="Study Assistant Docs"><img src="https://api.iconify.design/lucide/book-open.svg?color=%230969da" width="17" height="17" align="middle" alt=""> Docs</a>
      &nbsp;&nbsp;
      <a href="https://neuronection.com/en/study/" title="Study Assistant Website"><img src="https://api.iconify.design/lucide/globe.svg?color=%230969da" width="17" height="17" align="middle" alt=""> Website</a>
    </td>
    <td width="50%" align="center" valign="bottom">
      <a href="https://github.com/neuronection/desktop-assistant" title="Desktop Assistant on GitHub"><img src="https://api.iconify.design/mdi/github.svg?color=%230969da" width="18" height="18" align="middle" alt="Desktop Assistant on GitHub"></a>
      &nbsp;&nbsp;
      <a href="https://github.com/neuronection/desktop-assistant/tree/main/docs" title="Desktop Assistant Docs"><img src="https://api.iconify.design/lucide/book-open.svg?color=%230969da" width="17" height="17" align="middle" alt=""> Docs</a>
      &nbsp;&nbsp;
      <a href="https://neuronection.com/en/desktop/" title="Desktop Assistant Website"><img src="https://api.iconify.design/lucide/globe.svg?color=%230969da" width="17" height="17" align="middle" alt=""> Website</a>
    </td>
  </tr>
</table>

<img src="https://api.iconify.design/lucide/mail.svg?color=%230969da" width="17" height="17" align="middle" alt=""> [info@health-assistant.io](mailto:info@health-assistant.io) · [info@neuronection.com](mailto:info@neuronection.com)

---

**Created and maintained by**<br>
<a href="https://github.com/constLiakos" title="Ilias Chatzopoulos on GitHub"><img src="https://api.iconify.design/mdi/github.svg?color=%230969da" width="18" height="18" align="middle" alt=""> Ilias Chatzopoulos</a>

<a href="https://buymeacoffee.com/neuronection" title="Support Neuronection on Buy Me a Coffee"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" height="36" alt="Buy me a coffee"></a>

</div>
<!-- NEURONECTION:ECOSYSTEM:END -->

<!-- NEURONECTION:LICENSE:START -->
## License

[Apache License 2.0](LICENSE)
<!-- NEURONECTION:LICENSE:END -->
