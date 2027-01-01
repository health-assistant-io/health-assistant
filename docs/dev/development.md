# Health Assistant — Development Guide

This guide covers local development for Health Assistant — a self-hosted, open-source health records platform built on FastAPI, React, and PostgreSQL/TimescaleDB. See [ARCHITECTURE.md](architecture.md) for the system design.

## Development Setup

### Quick Start

1. **Install Docker** and Docker Compose on your system if you haven't already.
2. **Clone the project:**
   ```bash
   git clone https://github.com/health-assistant-io/health-assistant.git
   cd health-assistant
   ```
3. **Configure the environment:**
   Copy the Docker environment example file to `.env` in the root directory and update it with your specific values (e.g., adding `OPENAI_API_KEY`):
   ```bash
   cp .env.example .env
   ```
4. **Start the database:**
   ```bash
   docker compose --env-file .env -f docker/docker-compose.dev-db.yml up -d
   ```
5. **Start the development application:**
   Run the unified development script:
   ```bash
   ./scripts/run-dev.sh
   ```
6. **Access the application:**
   Once the script finishes starting the services, open your web browser and navigate to:
   - **Main Application (Frontend):** [http://localhost:3000](http://localhost:3000) - *This is the main user interface where you will interact with the Health Assistant.*
   - **API Documentation (Backend):** [http://localhost:8000/docs](http://localhost:8000/docs) - *Interactive developer documentation for the backend API.*
   - **Flower (Celery Monitoring):** [http://localhost:5555](http://localhost:5555) - *Real-time view of background workers, queues, and task history.*

   **Worktrees:** `.env` (and `backend/.env.test`) are untracked and are not
   shared between git worktrees. Copy the primary checkout's `.env`, or pass
   `--env-file /path/to/primary/.env`. `run-dev.sh` now fails fast when no
   environment is configured, when the configured Postgres/Redis port does
   not match the running dev containers, or when the service is unreachable —
   instead of letting Alembic and the worker retry a default
   `localhost:5432`. Use `--no-env-check` only for a deliberately external
   database/cache.

   The unified script (`scripts/run-dev.sh`) runs every dev process under
   [honcho](https://github.com/nickstenxing/honcho) using `Procfile.dev`:
   `backend`, `worker`, `beat`, `flower`, and `frontend`. A single `Ctrl+C`
   cleanly stops all of them, and if any process crashes honcho stops the
   others so you see the error immediately in the foreground. To start just
   one process (e.g. the worker): `honcho start worker -f Procfile.dev`.

   **Dev admin credentials:** the script provisions
   `admin@healthassistant.local` / `devadmin12345` (SYSTEM_ADMIN) so you
   can skip login — the password satisfies the minimum-length-10 policy
   (the old `admin123` no longer validates).
   The dev DB connects as `POSTGRES_USER=neuronection_health_owner` (H6 role
   rename) — if an older checkout's `.env` still says `admin`, update it.

   **Testing the first-run setup wizard:** pass `--no-admin` and start
   from a clean DB:

   ```bash
   ./scripts/reset-dev-db.sh -y --migrate
   ```

   ```bash
   ./scripts/run-dev.sh --no-admin
   ```

   The app now has zero users, so visiting http://localhost:3000 redirects
   to `/setup`. (Dev/test instances skip the setup token; production requires it.)

   **Wiping the dev database:** when a migration diverges from your local
   schema or seed data gets into a bad state, `scripts/reset-dev-db.sh`
   stops the dev Postgres + Redis containers, removes their volumes, and
   brings up a fresh empty database + cache (it confirms before destroying
   anything and waits for Postgres to be healthy). Flags: `-y` (skip
   confirm), `--keep-redis`, `--no-start`, `--migrate`, `--purge-dangling`.
   Pair with `./scripts/run-dev.sh` afterwards — it re-applies the bundled
   seed pack on the fresh DB.

   ```bash
   ./scripts/reset-dev-db.sh -y        # wipe + restart the dev DB stack
   ./scripts/reset-dev-db.sh -y --migrate   # also apply migrations so pytest works immediately
   ```

### Alternative: All-in-Docker Development

If you prefer to run the entire development stack (including the backend and frontend code) inside Docker containers with mounted volumes, you can use the `run-docker.sh` script or the `docker-compose.dev.yml` file directly:

```bash
# Using the helper script:
./scripts/run-docker.sh

# Or using docker compose directly:
docker compose --env-file .env -f docker/docker-compose.dev.yml up --build
```
*(Note: This approach isolates your environment completely, but hot-reloading may be slightly slower depending on your operating system's file-sharing performance with Docker).*

### Environment Configuration
- **Backend**: AI features need a provider — `OPENAI_API_KEY` is the quickest path, but any OpenAI-compatible endpoint works and providers can be configured per tenant at runtime (see [AI_SYSTEM.md](../user/ai-system.md)). Everything else runs without one.
- **Frontend**: Configured via `VITE_API_URL`.

Requirements: **Python 3.12+** (uv manages the backend environment — `uv sync --frozen`, `uv run …`) and **Node 26+** for the frontend.

### Manual Start

The recommended path is `./scripts/run-dev.sh` (it manages all 5 processes
under honcho). If you need to start services individually, you must replicate
its environment manually — and remember that running only `uvicorn` without
the worker means background jobs (OCR, export, import, notifications,
integration sync) will silently queue and never run.

#### Backend

```bash
cd backend
# (uv manages the environment)
export PYTHONPATH=.:../   # ../ so `integrations.*` resolves
uvicorn app.main:app --reload
```

#### Frontend

```bash
cd frontend
pnpm run dev
```

#### Celery Worker + Beat + Flower

```bash
cd backend
# (uv manages the environment)
export PYTHONPATH=.:../

celery -A app.workers.celery_app worker --loglevel=info
# In a separate shell:
celery -A app.workers.celery_app beat --loglevel=info
# And another for monitoring (http://localhost:5555):
celery -A app.workers.celery_app flower --port=5555
```

## Testing

### Backend

The `pytest` suite tests the FastAPI backend endpoints asynchronously.

```bash
# Run the entire test suite
./backend/run-tests.sh

# With coverage
./backend/run-tests.sh --coverage

# One file (plain or tests/-prefixed form both work)
./backend/run-tests.sh test_x.py
```

`run-tests.sh` also accepts `tests/test_x.py` and a directory
(`tests/` or a subdirectory such as `fixtures`); both file forms resolve to
the same file.

### Frontend

```bash
# Unit tests (vitest + jsdom; CI runs exactly this — non-watch)
pnpm exec vitest run

# Build check
pnpm run build

# Lint check
pnpm run lint

# UX viewport/a11y matrix (advisory CI job)
# Requires the demo API/app running with HA_DEMO_EMAIL / HA_DEMO_PASSWORD set.
pnpm run test:ux -- --grep "@baseline"
pnpm run test:ux -- --grep "@perf"   # writes scrubbed test-results/ux-perf-summary.json
pnpm run test:ux:negative
pnpm run test:ux:mutate
```

### Brand assets

Product/public repositories expose approved matte 3D PNG renders and raster
derivatives only — no SVG logo or favicon files live under `assets/brand/` or
`frontend/public/` (editable SVG sources stay in the private design kit).

`assets/brand/` is the tracked canonical raster copy of the approved
health-assistant brand kit (`icon-512.png`, `icon-192.png`, `icon-32.png`,
`icon-16.png`, `favicon.ico`, `apple-touch-icon.png`; the smaller icons are
deterministic LANCZOS derivatives of the approved 512 px render). Never
hand-edit the derived files in `frontend/public/` (`icon.png`, `icon-16.png`,
`icon-32.png`, `pwa-192.png`, `pwa-512.png`, `pwa-192-maskable.png`,
`pwa-512-maskable.png`, `favicon.ico`, `apple-touch-icon.png`); regenerate
them:

```bash
# Rewrite the copied + Pillow-derived raster assets
bash scripts/sync-brand.sh

# Drift gate (no writes; also checks maskable/opaque pixels and no SVG logos)
bash scripts/sync-brand.sh --check
```

The script uses `$PYTHON` when set, else `backend/.venv/bin/python` when
present, else `python3`; Pillow is required (`pillow` is already in the backend
dependency set; the system Python may also have it). `frontend/src/tests/brandAssets.test.ts`
verifies the committed canonical/derived bytes, PNG dimensions/opacity,
manifest/HTML paths, PNG-only UI references and the absence of SVG brand
assets in the frontend Vitest suite.

### Internationalization (i18n)

The UI ships `en` (source of truth), `el`, `es`, `de`, `fr`, `zh-Hans` and `ru`,
catalogued as one nested-namespace JSON file per locale under
`frontend/src/locales/` (`en.json`, `el.json`, …). The manager is the family
tool, kept byte-identical to the family translation template by the wiring
drift gate — edit `scripts/translations/translations.toml`, never the script.

```bash
# CI gate: fails on a missing, empty or orphan key in any shipped locale
python3 scripts/translations/check_translations.py
# H3-substitute Chinese gate (Traditional characters, 您/你 mixing, placeholders)
node scripts/check-zh-hans.mjs --self-test && node scripts/check-zh-hans.mjs
# inside frontend/: pnpm i18n · pnpm i18n:review · pnpm i18n:fix

# LLM flows (-fix/-review) need TRANSLATION_API_KEY / TRANSLATION_MODEL in .env;
# bootstrap the file with --init-env. Prompts and family glossaries live in
# scripts/translations/prompts/ — repo additions go in *.local.* files only.
```

Rules that keep the catalogue honest:

- Every `t('key')` must exist in `en.json`; `frontend/src/tests/i18n.audit.test.ts`
  enforces that plus CLDR-complete key parity for every shipped locale
  (`es`/`fr` add `_many`, `zh-Hans` carries `_other` only, `ru` adds `_few`/`_many`), identical
  interpolation placeholders, and a **floor for every dynamic family** (a
  ``t(`prefix.${value}`)`` shape must match catalogue keys or be listed as
  deliberately value-driven).
- Every key the **backend** emits for rendered copy — catalog `label_key`,
  settings definitions/categories/options, setup step titles and descriptions,
  seeded event type/category slugs — is validated by
  `backend/tests/test_frontend_i18n_keys.py`. These server-emitted keys render
  as raw keys when the catalogue lacks them, and no dictionary or TSX scan can
  see them.
- Reference-catalog values (languages, countries) are **not** translation keys
  (the family language policy): enum options carry no `label_key` and resolve through
  `languageOptionLabel()` / `languageDisplayName()`.
- Dates and numbers go through `frontend/src/lib/dateFormats.ts`
  (`formatDate(date, DATE_SHORT)`, `formatTimestamp`, `formatNumber`,
  `uiLocale()`). Never write a raw date-fns pattern (`'MMM d'`) or a
  locale-less `toLocale*String()`: `src/tests/i18n.dateFormats.test.ts` fails on
  both, because they follow the browser locale instead of the app language.
- Hardcoded copy is capped: `src/tests/i18n.literals.test.ts` compares JSX text
  nodes and `title`/`placeholder`/`aria-label`/`alt` literals against
  `i18n.literals.baseline.json`. New copy must pass through `t()`; after a
  conversion, lower the baseline with
  `I18N_LITERALS_UPDATE=1 pnpm exec vitest run src/tests/i18n.literals.test.ts`.
- Every key must be **reachable**: `python3 scripts/translations/inventory.py`
  classifies the catalogue as static / server / dynamic / dead, and
  `--check` fails CI on an unreachable key — a stale key survives renames and
  keeps lying about completeness. `--write-baseline` records a deliberate
  deferral; the baseline starts empty and should stay that way.
- The hardcoded copy class is the one no dictionary gate can see. It is capped
  by `i18n.literals.test.ts` (see above) and must be converted, not deferred.
- The shipped languages live in **one locale registry**
  (`src/lib/locales.ts`); `src/tests/i18n.registry.test.ts` pins the i18n
  resources, the language menus, `translations.toml` and the backend
  `localization.language` enum together, so a locale cannot be registered on
  one side only.
- A `zh-TW`/`zh-HK`/`zh-MO`/`zh-Hant` browser tag resolves to `zh-Hans` (the
  only Chinese catalogue). `TraditionalChineseNotice` shows the signed H14
  copy once, with an English switch and a labelled dismiss; dismissal and an
  explicit language choice persist in `localStorage`.
- Do not pass an English default (`t('key', 'English')`) for a string that
  should be translated — add the key instead. A missing key renders the raw
  key string in the UI.
- Some keys are dynamic (`setup.step_desc.<step id>`, `events.type.<slug>.name`)
  and must therefore be present for every backend-registered id/slug.
- Keys contain no `.` except as the nesting separator; step ids that carry a
  dot are joined with `__` at the call site.
- A shipped locale is complete — the picker's English fallback is not a
  release tolerance.

## Development Workflow

### 1. Backend Development
- Server auto-reloads on code changes.
- API docs: http://localhost:8000/docs
- Check terminal for reloader logs.

### 2. Frontend Development
- Vite provides HMR (Hot Module Replacement).
- Check browser console for errors.
- Use React DevTools for state debugging.

## Seed System

All reference/catalog data (medications, clinical event types, allergies, anatomy, the taxonomy, the default biomarker catalog, biomarker panel memberships) ships as a **seed pack**. Its **one authoring home is the published seeds repository** (`health-assistant-seeds`); the app carries no second catalog copy and resolves the home through `seed_content_home` (`HA_SEEDS_DIR`, then the image-baked `HA_SEED_BUNDLE_DIR`, then a sibling checkout). The image bakes the published, lock-verified pack at `/app/seed_bundle`, pinned by `backend/seed_bundle.lock.json` to `v2026.12.04.3`, and the build fails closed on a wrong or absent lock. Boot writes **no** catalog rows — it seeds only the app-required vocabularies (`retention_policies`, `proposal_kinds`, `ai_task_defs`); the SYSTEM_ADMIN install of the image-baked `default` source (`install-default`) applies it through the planner/applier lane (audited, one transaction per stage, provenance, precedence, deferred-reference retries and retirement — see [SEEDING_AND_DEMOS.md §0b](seeding-and-demos.md)). The stage order is declared in `_SEED_STAGE_NAMES` so dependencies land first (e.g. `concepts` before `concept_edges`; `body_parts` before `concept_edges` which resolve anatomy slugs).

Each stage returns a standard stats contract `{added, updated, skipped, errors}` and is **idempotent** — re-runs reconcile existing rows to the JSON (including a concept's multi-kind tags), so editing the pack and re-applying is the normal way to evolve catalog data. Seed files use a standard `{metadata, items}` envelope.

To re-run a single stage against a running DB (without restarting the app):
```bash
cd backend && # (uv manages the environment)
export PYTHONPATH=.:../
python -c "
import asyncio
from app.core.database import AsyncSessionLocal
from app.services.seed.service import SeedService

async def main():
    async with AsyncSessionLocal() as session:
        print(await SeedService().seed_concepts(session))
        await session.commit()

asyncio.run(main())
"
```
(replace `seed_concepts` with any of the `_SEED_STAGE_NAMES` methods; the
seeder takes the session and never commits — the caller owns the
transaction.)

**Exporting an instance back to seeds** — the inverse of seeding. Build the
canonical taxonomy/anatomy/catalog in a running instance (UI + AI), then
snapshot it into the seeds repository pack. `SeedExportService`
(`backend/app/services/seed/seed_export_service.py`) emits the identity-keyed
format for all seed files; output is deterministic so the diff is clean.
```bash
python scripts/export_seeds.py --dry-run           # preview counts
python scripts/export_seeds.py                     # global -> resolved loose home (backed up)
python scripts/export_seeds.py --source TENANT_ID  # a template tenant as source
python scripts/unpack_seeds_zip.py seeds.zip --dir <loose-tree>  # unpack a downloaded ZIP
```
There's also a UI path for instances on another machine: the **Export seeds**
button in the Catalogs workspace toolbar (`/catalogs`, SYSTEM_ADMIN-gated)
downloads a ZIP, which you transfer to the dev machine and unpack. See
[SEEDING_AND_DEMOS.md §7](seeding-and-demos.md#7-exporting-an-instance-back-to-seeds).

See [SEEDING_AND_DEMOS.md](seeding-and-demos.md) for the anatomy graph, demo data, and screenshot-friendly frozen-date seeding.

## Extending Clinical Events

The clinical events system is metadata-driven. To add new clinical event categories or types:

1.  **Edit the Seed File**: Add the new configuration to the seeds repository pack's `items/clinical_event_types/clinical_event_types.json`.
    -   Each item declares a `category_slug` (resolves to an `event_category` concept) and a `metadata_schema`.
    -   The `metadata_schema` is **validated** by the typed Pydantic model (`app/schemas/clinical_event.py:MetadataSchema`) on seed load and on API create — a malformed field raises a precise error instead of silently rendering nothing.
2.  **Sync with Database**:
    ```bash
    cd backend && # (uv manages the environment)
    export PYTHONPATH=$PYTHONPATH:.
    python -c "import asyncio; from app.core.database import AsyncSessionLocal; from app.services.seed.service import SeedService; asyncio.run(SeedService().seed_clinical_event_types())"
    ```
3.  **UI Auto-Generation**: The `ClinicalEventModal` will automatically render the new category as a tab and the `DynamicMetadataForm` will generate the input fields based on the schema you defined.

### Field types (`metadata_schema.fields[]`)

Each field is a typed descriptor. The `type` discriminator drives an exhaustive renderer switch in `DynamicMetadataForm` (adding a new type without a render branch is a compile error).

| `type` | Render | Field-specific keys |
|---|---|---|
| `text` | Text input | `required` |
| `number` | Number input + optional scale badge | `min`, `max`, `required` |
| `date` | Date picker | `required` |
| `boolean` | Toggle switch | `required` |
| `catalog-select` | **`CatalogField` → `CatalogItemPicker`** (search any catalog) | `catalogs` (required), `concept_kind`, `multi`, `relation` |

### Authoring a `catalog-select` field

A `catalog-select` field lets the user pick from one or more catalogs (biomarker, medication, allergy, anatomy, vaccine, concept) via the same reusable picker that powers the catalog workspace. The picked value is stored in `event_metadata[field.name]` as `{type, id, label}` (single) or an array of those (when `multi: true`).

```jsonc
// Pick a single anatomy site (the legacy "body-parts" use case)
{"name": "body_location", "label": "Body Location",
 "type": "catalog-select", "catalogs": ["anatomy"], "multi": false,
 "relation": "primary_site"}

// Pick multiple related medications/allergies
{"name": "triggers", "label": "Related triggers",
 "type": "catalog-select", "catalogs": ["medication", "allergy"], "multi": true}

// Pick an examination category concept (narrowed by ConceptKind)
{"name": "category", "label": "Category",
 "type": "catalog-select", "catalogs": ["concept"],
 "concept_kind": "examination_category", "multi": false}
```

**Constraints (enforced server-side, fail-loud):**
- `catalog-select` requires a non-empty `catalogs` list.
- `concept_kind` may only be set when `catalogs` is exactly `["concept"]` (a kind filter is meaningless for other catalogs).

The `concept_kind` filter is applied by `search_catalogs(kind=…)` (`GET /catalogs/search?kind=…`), which powers examination-category / event-category / specialty pickers from the same endpoint.

## Extending Notifications

The notification framework is unified and multi-source — every kind of notice (scheduled reminders, biomarker thresholds, HITL proposals, integration sync, clinical events, system broadcasts) flows through one `notification_service.emit()` API. For detailed instructions on adding a new source or wiring new triggers, see [NOTIFICATION_SYSTEM.md](notification-system.md).

## Project Versioning

We utilize a centralized semantic versioning manager script located in
`scripts/version_manager.py` to synchronize versions across backend configs,
APIs, frontend packages, and installation docs.

> **Changelog rule:** every user-visible change adds **one bullet** under
> `## [Unreleased]` in `CHANGELOG.md` at commit time. Do this proactively — do
> not wait to be asked.

> **Push policy:** the version manager defaults to **local-only**. Use `--git`
> to stage + commit + tag locally, and **stop there**. Do **not** add `--push`
> unless you explicitly want to publish to the online repository (it pushes to
> **every** configured remote and triggers CI/CD — Docker image builds + GitHub
> Release automation). When in doubt, ask before pushing.

The full release workflow (RC/final flow, catch-up procedure, GitHub Release
automation, remote cadence) is maintained **locally**, outside this repository.

### Versioning Commands:
- **Show Current Version**:
  ```bash
  python3 scripts/version_manager.py show
  ```
- **Set Explicit Version**:
  ```bash
  python3 scripts/version_manager.py set 0.3.0-rc.2
  ```
- **Automatically Bump Version**:
  ```bash
  python3 scripts/version_manager.py bump [major | minor | patch | rc]
  ```
  *   `major`: Promotes to next major release (e.g. `0.3.0` -> `1.0.0`)
  *   `minor`: Promotes to next minor release (e.g. `0.3.0` -> `0.4.0`)
  *   `patch`: Promotes to next patch release or removes release candidate suffix (e.g. `0.3.0` -> `0.3.1`, `0.3.0-rc.2` -> `0.3.0`)
  *   `rc`: Sets or increments release candidate number on the upcoming release (e.g. `0.3.0` -> `0.3.1-rc.1`, `0.3.0-rc.1` -> `0.3.0-rc.2`)

### Git flags (local-first by default):
- `--git` or `-g` (**default stop point**): stages updated files (version files
  + `CHANGELOG.md`), commits them with
  `chore(release): bump version to X.Y.Z`, and creates an annotated git tag
  `vX.Y.Z` — **locally only**. No push.
- `--push` or `-p` (**opt-in — only when you explicitly want to publish**):
  pushes both the new commit and the release tag to **every** configured remote,
  which triggers:
  - **Docker image builds** (`.github/workflows/docker-publish.yml`) —
    publishes backend + frontend images to `ghcr.io`.
  - **GitHub Release** (`.github/workflows/release.yml`) — creates a
    GitHub Release with notes extracted from `CHANGELOG.md`, automatically
    marked as a **prerelease** for RC/beta/alpha versions.
- **Catch-up (commit + tag the version already in `config.py`)**:
  ```bash
  python3 scripts/version_manager.py release --git
  ```
  Use this when you ran `set`/`bump` without `--git`, or edited
  `CHANGELOG.md` after the version bump. Add `--push` only if you want to
  publish.

**Examples:**
```bash
# Bump patch version, local commit + local tag (DEFAULT — no push)
python3 scripts/version_manager.py bump patch --git

# Bump RC version, local commit + local tag (DEFAULT — no push)
python3 scripts/version_manager.py bump rc --git

# Catch-up: you forgot --git earlier, or edited CHANGELOG after bump (local only)
python3 scripts/version_manager.py release --git

# ONLY when you explicitly want to publish to the online repository + trigger CI:
python3 scripts/version_manager.py release --git --push
```

## Key Files

### Backend (`backend/app/`)
- `main.py`: Entry point.
- `core/`: Config, Security, Database connection.
- `api/v1/endpoints/`: Route handlers.
- `services/`: Business logic & Database operations.
- `models/`: SQLAlchemy models (Core + FHIR).
- `ai/`: AI/ML pipeline — provider factory (`providers/`), OCR (`processors/ocr/`), structured extraction (`processors/nlp/`), the medical processing service (`pipeline/`), the agentic chat loop (`agents/`), chat tools (`tools/`), and Pydantic schemas (`schemas/`).
- `processors/`: Legacy NLP helpers and importers (most AI logic now lives under `ai/`).
- `workers/`: Background tasks.

### Frontend (`frontend/src/`)
- `App.tsx`: Routing.
- `components/ui/`: Immersion & Reusable components.
- `pages/`: View components.
- `store/`: Zustand state management.
- `services/`: API abstraction layer.

## Known Issues
1. **DICOM**: Local conversion requires `pydicom` and `numpy` in the environment.

## Code Style
- **Backend**: PEP 8, Type hints, Google-style docstrings.
- **Frontend**: Functional components, TypeScript for all props/state, Tailwind for layout.

## Contributor recipes

Recipes for the most common extension points. Each lives here so the user-facing docs stay operator-focused.

### Extending the setup wizard

Steps are pluggable evaluators in `backend/app/services/setup/setup_checklist_service.py`:

```python
async def my_evaluator(db, user: TokenData, scope: dict) -> StepResult:
    completed = ...  # boolean derived from live data
    return _step(
        "my_namespace.my_step",     # stable id
        "setup.steps.my_namespace.my_step",  # i18n key
        "redirect",                 # redirect | inline_form | external_config | derived
        completed=completed,
        optional=False,
        payload_hint={"route": "/my-page"},
    )
```

Add it to the right registry tuple — `ROLE_CHECKLISTS[Role.ADMIN]` for role steps, `ENTITY_CHECKLISTS["patient"]` for patient-entity steps. The endpoint, schema, and frontend pick it up automatically (the wizard is data-driven). Guided multi-page steps use `"external_config"` with a `payload_hint={"sub_steps": [{"id", "done", "route"}, …]}` — the frontend's `GuidedExternalStep` renders the checklist with no frontend code. Add the step's title/description to `frontend/src/locales/en.json` and every shipped locale file under `setup.steps` / `setup.step_desc` (step description keys use `__` where the step id has a `.`); `inline_form` steps also register a section component in `components/setup/sections/registry.ts`. Finish with `python3 scripts/translations/check_translations.py` — it fails on any locale gap. Patient-entity steps run after `check_patient_access` (`USER` → own patient only).

Key files: `setup_checklist_service.py` (evaluator registries + extension-catalog builder), `schemas/setup_checklist.py`, `api/v1/endpoints/setup_checklist.py`, `services/fhir/fhir_extensions.py`, the seeds pack's `items/omb_race_ethnicity/omb_race_ethnicity.json`; frontend: `pages/Setup/RoleSetupWizard.tsx`, `pages/Patients/PatientSetupWizard.tsx`, `components/setup/**` (drawer, layout, stepper, step renderers, inline sections + registry), `services/setupService.ts`, `types/setup.ts`.

### Adding a new notification source

The unified model means **you don't add new "types of notifications" — you add new sources that call `emit`**:

1. Pick or add a `NotificationSource` enum value in `backend/app/models/enums.py` (new `NotificationType`/`NotificationCategory` values work the same way; migration required).
2. Call `emit` from your service:

```python
from app.services.notifications.notification_service import emit
from app.models.enums import (
    NotificationSource, NotificationType, NotificationCategory,
    NotificationSeverity, RecipientKind,
)

await emit(
    source=NotificationSource.BILLING,
    type=NotificationType.SYSTEM_BROADCAST,
    category=NotificationCategory.SYSTEM,
    severity=NotificationSeverity.WARNING,
    title="Invoice overdue",
    body="Your subscription invoice is 7 days overdue.",
    tenant_id=tenant_uuid,
    targets=[{"kind": RecipientKind.USER.value, "id": str(user_id)}],
    payload={"invoice_id": str(invoice_id)},
)
```

3. (Frontend) add a category icon case in `frontend/src/components/layout/NotificationBell.tsx` if you added a category.

The bell, WebSocket fan-out, inbox, admin feed, delivery log, and detail modals all light up automatically — they're driven by the unified tables. See [NOTIFICATION_SYSTEM.md](notification-system.md) for the operator view.

### Taxonomy internals (schema + naming)

The taxonomy schema is part of the Alembic baseline (`alembic/versions/0001_baseline.py`). Legacy link tables (`biomarker_relationships`, `biomarker_event_correlations`, `anatomy_relations`) were folded into `concept_edges` — biomarker↔biomarker → `CORRELATES_WITH`, biomarker↔event-type → `MONITORS` (with `correlation_type`/`description` on the edge's `properties` JSONB); the clinical-event binding endpoints and the recommended-biomarker insight query `concept_edges`. Concept FK naming is pinned by `backend/tests/test_concept_fk_naming_convention.py`.

## Translation coverage laws

The family i18n contract is not only "every key is translated". These laws
cover the failure modes a dictionary gate cannot see; each is enforced or
audited in CI:

- **Unreachable key** — a key can be complete in every locale and still never
  render. `scripts/translations/inventory.py --check` fails when a catalogue
  key has no static consumer.
- **Server-emitted keys** — backend labels render as raw keys in the UI unless
  the key exists in the frontend catalogue; `tests/test_frontend_i18n_keys.py`
  pins every server-emitted key.
- **Dynamic family** — a `t(`prefix.${value}`)` shape must match catalogue keys
  or be declared value-driven, or the family silently empties out; the audit
  lists each dynamic family and its allowed values.
- **Hardcoded copy** — copy that never calls `t()` is invisible to every
  dictionary gate; it carries an explicit budget and a documented list until a
  lint rule can gate it (`docs/STATUS.md`).
- **Locale registry** — the shipped-locale list drifts between i18n, menus, the
  gate config and the backend enum; `SHIPPED_LOCALES` is the one source and
  `i18n.registry.test.ts` pins the resources, TOML, enum and UI map to it.
