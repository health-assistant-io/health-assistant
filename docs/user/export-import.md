# Export & Import (Backup)

Health Assistant can export and re-import data as **backup files**, at three scopes and in three formats. Exports are FHIR R4B-conformant and integrity-checked; imports are validated with [`fhir.resources`](https://pypi.org/project/fhir.resources/) and upserted by natural key with automatic id remapping across tenants.

> **Files**: `backend/app/services/{export/export_service,fhir/fhir_converter}.py + backend/app/services/imports/`, `backend/app/api/v1/endpoints/{export,import_data}.py`, `backend/app/workers/tasks.py` (`export_backup`, `import_backup`), `backend/app/models/export_import_job.py`, `backend/app/schemas/backup.py`.

---

## 1. Scopes

Scopes mirror the FHIR [Bulk Data Access](https://hl7.org/fhir/uv/bulkdata/) levels. Each scope is stored on the export job as a **SMART-compatible scope string** (`smart_scope`) — these are vocabulary-only claims enforced by the platform's existing RBAC + tenant isolation; no separate OAuth2 authorization server is required.

| Scope | SMART claim | Who can request | Coverage |
|---|---|---|---|
| `patient` | `patient/*.rs` | `USER` (single own patient), `MANAGER`, `ADMIN`, `SYSTEM_ADMIN` | One patient (`patient_ids` required, single id for `USER`) |
| `group` | `system/*.rs` | `MANAGER`, `ADMIN`, `SYSTEM_ADMIN` | Multiple patients (`patient_ids` required) |
| `system` | `system/*.cruds` | `ADMIN`, `SYSTEM_ADMIN` | Whole tenant (`patient_ids` ignored) |

`SYSTEM_ADMIN` bypasses all role checks (existing behaviour).

---

## 2. Export types

| Type | File | Contents |
|---|---|---|
| `fhir_only` | `<job_id>.fhir.json` | A single **FHIR R4B `Bundle`** (`type: transaction`). Portable to any FHIR server. Resources: `Patient`, `Observation`, `MedicationStatement`, `AllergyIntolerance`, `Immunization`, `DiagnosticReport`, `Organization`, `Practitioner`, `DocumentReference` (metadata only — no inline binaries). No telemetry, no integrations, no AI config. |
| `full_backup` | `<job_id>.zip` | A **BagIt-style ZIP** containing the FHIR Bundle plus non-FHIR sidecars, raw document files, and a SHA256 manifest. Re-importing this ZIP restores the tenant/patient. Personas and persona media are not included (persona-pack JSON export remains the portable route; uploaded media asset refs are not bundled by this export). |
| `catalog_only` | `<job_id>.catalog.json` | Biomarker/unit definitions, medication/allergy catalogs + clinical-event-type `metadata_schema` definitions. Cross-tenant portable (use to seed a new deployment). |

### ZIP layout (`full_backup`)

```text
<job_id>.zip
├── manifest.json              # BackupManifest: schema_version, exported_at, tenant_id, fhir_version, scope, export_type, smart_scope, counts{}, files[]{path,sha256,size}, options, notes
├── manifest-sha256.txt        # <sha256>  <path>  (BagIt-style, one line per file)
├── bag-info.txt               # tenant id, job id, export timestamp, schema/FHIR version, smart scope
├── fhir/
│   └── bundle.json            # the FHIR R4B transaction Bundle (clinical core)
├── nonfhir/
│   ├── examinations.json
│   ├── clinical_events.json
│   ├── clinical_event_types.json
│   ├── biomarker_definitions.json
│   ├── medication_catalog.json
│   ├── allergy_catalog.json
│   ├── documents.json         # document metadata + _archive_path mapping
│   ├── telemetry.json         # group/system scope only (see §5)
│   ├── integrations.json      # user_integrations incl. encrypted user_config + OAuth tokens
│   ├── notification_triggers.json
│   └── ai_config.json         # system scope + include_ai_config only (restore not supported in v1)
└── documents/                 # raw uploaded files (not base64), referenced by documents.json
    └── <doc_id>.<ext>
```

---

## 3. Endpoints

All under `/api/v1`, JWT-auth required.

### Export

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/export` | Create an export job (body: `BackupRequest`). Enqueues `export_backup` Celery task. Returns `ExportJobResponse`. |
| `GET` | `/export/jobs` | List export jobs for the current tenant. |
| `GET` | `/export/jobs/{job_id}` | Get job status (`PENDING` → `PROCESSING` → `COMPLETED`/`FAILED`/`PARTIAL`). |
| `GET` | `/export/jobs/{job_id}/download` | Download the generated file (JWT-gated, tenant-scoped). |

**`POST /export` body:**
```json
{
  "scope": "patient",
  "export_type": "full_backup",
  "patient_ids": ["<uuid>"],
  "include_documents": true,
  "include_telemetry": true,
  "include_integrations": true,
  "include_ai_config": false
}
```

### Import

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/import/backup` | Upload a ZIP **or** a bare `bundle.json`/`catalog.json`. Enqueues `import_backup` Celery task. Returns `ImportJobResponse`. |
| `GET` | `/import/jobs/{job_id}` | Get backup-import job status + `restore_result` (created/updated counts, manifest verification). |
| `POST` | `/import/fhir` | Synchronous FHIR Bundle import (smaller bundles, no job tracking). A Manager or Admin session may import any bundle; an API token with `import:fhir` must send `patient_id` of a patient it has write access to, and the bundle may hold only that patient's resources (no `Patient` resources), plus practitioners, organizations, devices and locations. |
| `POST` | `/import/csv` | CSV import (legacy). |
| `POST` | `/import/ocr` | OCR extraction. The `ocr` AI task assignment resolves the provider, model and key (scoped resolution, BYOK at rest); the request carries only the file and an optional `patient_id`. |

**`POST /import/backup`** — multipart `file` field. The server detects the format:
- ZIP → verifies manifest SHA256, restores FHIR bundle + sidecars + documents.
- Bare JSON with `resourceType: "Bundle"` → restores as a FHIR transaction.
- Bare JSON with `units`/`biomarkers` keys → upserts the ontology catalog.

---

## 4. FHIR conversion & validation

- **Library**: `fhir.resources==8.2.0` (R4B sub-package, Pydantic-v2-native). Provides *structural* validation (types, cardinality, JSON shape) without a terminology server.
- **`services/fhir/fhir_converter.py`** converts ORM `to_dict()` output (snake_case + app extensions) to canonical FHIR R4B JSON and back:
  - App-only fields (`tenant_id`, `user_id`, `biomarker_id`, `normalized_value`, `dashboard_layout`, `org_type`, …) are stripped from the FHIR output.
  - `Patient.mrn` → `identifier[{system: "urn:healthassistant:mrn"}]`.
  - Enum casing normalized (`Gender.FEMALE` → `"female"`; `MedicationStatus.ACTIVE` → `"active"`).
  - `Medication` ORM → FHIR `MedicationStatement`; `DoctorModel` → FHIR `Practitioner`.
  - Cardinality fixes for R4B: `Organization.type`, `DiagnosticReport.conclusionCode`/`presentedForm`/`category` wrapped as lists; `Observation.comment` → `note`; `MedicationStatement.timing.repeat.timeOfDay` padded to `HH:MM:SS`. (`Observation.interpretation` is now stored natively as the canonical FHIR `0..*` CodeableConcept list — JSONB column — so export is a pass-through; `Observation.component` is also stored + exported natively.)
- Every exported resource carries `meta.versionId`, `meta.lastUpdated`, `meta.source`, and a provenance `meta.tag` (`{system: "https://healthassistant.local/fhir/export", code: "ha-export"}`).
- On import, each entry is validated with `fhir.resources.R4B.get_fhir_model_class(rt).model_validate(...)`; invalid entries are recorded as errors and skipped. All 14 importable FHIR resource types are handled (`Patient`, `Observation`, `MedicationStatement`, `MedicationRequest`, `AllergyIntolerance`, `Immunization`, `DiagnosticReport`, `Organization`, `Practitioner`, `Condition`, `Encounter`, `Device`, `Communication`, `Provenance`; `DocumentReference` is intentionally skipped on import with a warning since binary content lives in the `documents/` sidecar). The FHIR R4 facade exposes 19 resource types overall — see [FHIR_R4_FACADE.md](../dev/fhir-r4-facade.md).

---

## 5. Data integrity

- **SHA256 manifest**: `manifest.json` lists every file with its `sha256` + `size`; `manifest-sha256.txt` is the BagIt-style `"<sha256>  <path>"` duplicate. On import, each file's hash is recomputed and compared → `manifest_verified` flag on the result.
- **Provenance tag**: every FHIR resource carries the `ha-export` `meta.tag`; importers can check it to confirm origin.
- **Round-trip**: export serializes via `fhir.resources`; import validates with the same R4B classes, so the schema is shared. Pydantic field equality + hash match is the integrity guarantee.

---

## 6. Restore behaviour & caveats

- **Transaction verb routing**: the import path honors each entry's `request.method` (FHIR transaction Bundles). `PUT Type/<id>` updates an existing same-tenant row or creates one **with the supplied id** (not a random UUID); `POST` + `ifNoneExist` performs a conditional create (skipped when a match exists — Patient `identifier` → `mrn` lookup today; unsupported forms log a warning and create rather than silently treating "couldn't match" as "no match"); `DELETE` soft-deletes (idempotent on missing id). Entries with no `request` block default to `POST` (create-new) — the historical behaviour. This makes round-tripping third-party EHR / SMART transaction Bundles preserve referential integrity.
- **Upsert by id with cross-tenant remapping**: for each FHIR resource, if the imported `id` already exists **in the same tenant** → update in place; if it exists in a **different tenant** → generate a new UUID, record the remap, **and surface a warning** in the ImportJob result (e.g. `"Patient/<id> already exists in tenant <other>; created new with id <new>"`) so collisions are visible. All reference-bearing fields (`subject`/`patient`/`performer`/`partOf`/`context`/`encounter`/`author`/`device`/`specimen`/`sender`/`recipient`) are rewritten through the remap dict; bare `urn:uuid:` references are routed to the correct resource type via a `FIELD_HINT_TO_TYPE` map + bundle look-ahead (ambiguous hints like `sender`/`recipient` are resolved by finding the referenced resource's type in the bundle).
- **Provenance per entry**: every created/updated/deleted entry records a `Provenance` resource (best-effort — never aborts the import) with the `CREATE`/`UPDATE`/`DELETE` activity code, the importing user as the agent, and an `ImportJob/<id>` reference in `entity_inputs` so bulk-import Provenance is distinguishable from facade-write Provenance.
- **`BundleRestoreResult`**: `ImportService.restore_fhir_bundle` returns a dataclass with `created`/`updated`/`deleted`/`skipped`/`errors`/`warnings`/`id_remap` fields (attribute access). *Breaking change* (was a 5-tuple prior to v0.3.0).
- **Telemetry**: for **patient** scope, telemetry is **excluded** (telemetry rows are tenant-scoped; a note is written to the manifest). For `group`/`system` scope, all tenant telemetry is included. On restore, telemetry rows are re-inserted with the destination tenant id.
- **Documents**: raw files are archived under `documents/<doc_id>.<ext>`; on restore they're written back to `HA_UPLOAD_DIR/<tenant_id>/<new-uuid>.<ext>` and `DocumentModel.file_path` is rebased. OCR `extracted_text`/`entities` are preserved (no re-OCR needed).
- **Personas and persona media**: not part of tenant export/import in v1; the persona-pack JSON preview/export carries portable `data_url` media values, while uploaded content-addressed media assets stay server-managed and must be backed up via `scripts/backup.sh` (uploads volume) or the configured object store.
- **Integrations**: `user_integrations.user_config` is exported **with Fernet-encrypted secrets intact** (the `{"_encrypted": ...}` tokens) plus plaintext OAuth `access_token`/`refresh_token`. **Restoring on a deployment with a different `HA_DATA_KEY` will leave secrets undecryptable** — the rows import, but the integration will fail to authenticate. A warning is added if `HA_DATA_KEY` is unset on the target. To move data across a key change: keep the export-time key in the target's `HA_DATA_KEY_PREVIOUS` (rotation ring — the rows import and decrypt), then re-encrypt under the new key before retiring the old one (see the rotation runbook in the auth-kit's `docs/atrest.md`). Never use the `mask_fields` helper in the export path.
- **AI config** (`ai_config.json`): exported only when `scope=system` and `include_ai_config=true`. **Restore is not supported in v1** (export-only) — a warning is recorded. `api_key` values are exported as-is (they're already plaintext in the DB).
- **Clinical event types / categories**: upserted by `slug` (only inserted if missing; existing definitions are not overwritten).
- **Biomarker catalog**: delegated to `CatalogImportService.import_catalog` (upsert by `slug`/`symbol`).

---

## 7. Job lifecycle (Celery)

Export/import are **async Celery tasks** (long jobs don't block the request):
1. `POST /export` (or `/import/backup`) creates an `ExportJobModel`/`ImportJobModel` row (`PENDING`) and calls `export_backup.delay(job_id)` / `import_backup.delay(job_id, archive_path, user_id)`.
2. The task binds a fresh session to the **worker-scoped shared engine** via `get_async_session()` (the engine is a singleton with `NullPool`, never disposed per task), runs `ExportService.run_export` / `ImportService.run_import`, and updates the job row (`PROCESSING` → `COMPLETED`/`PARTIAL`/`FAILED`).
3. The import task deletes the temp upload file in `finally`.
4. Poll `GET /export/jobs/{id}` (or `/import/jobs/{id}`) for progress; download via `GET /export/jobs/{id}/download`.

Generated files are written to `HA_UPLOAD_DIR/exports/<tenant_id>/`. Cleanup is
policy-driven: the `export_jobs` row in `retention_policies` (default 365
days) removes old job records, and a subject erasure scrubs the job's file
paths, manifest and `patient_ids` for any export that contained the subject
(see §10).

---

## 8. Adding it to a new deployment

`fhir.resources` is in `backend/pyproject.toml`. The `export_jobs` and `import_jobs` tables are created by the Alembic baseline (`0001_baseline`). Run `alembic upgrade head` after pulling.

---

## 9. Frontend UI

Admins reach the feature at **Settings → Export & Import** (`/settings/export-import`, `ADMIN`+). Two tabs — Export (scope, includes, trigger) and Import (upload, dry-run, history) — with a confirmation modal before any mutating run. Job progress polls live from the jobs tables; no page reload needed.

---

## 10. Erasure and exports

Erasure offers the subject's export as a precondition artifact: set
`export_before_erase=true` on `POST /api/v1/data-lifecycle/erasures` (or use
the dry run first) and a `full_backup` job is produced **before** the walker
deletes anything; its id lands in the erasure report. Treat that artifact as
sensitive: it contains the subject's full record.

Erasure then removes export artifacts that referenced the subject:

- patient erasure matches `export_jobs.patient_ids` and unlinks the ZIP and
  manifest, clearing `file_path`/`manifest_path`/`patient_ids` (the job row
  stays as the record);
- user erasure removes the user's export/import job rows and files;
- tenant erasure removes every export artifact of the tenant.

Document files attached to the erased record are unlinked before their rows
disappear. Backups already taken before the erasure are handled by the
erasure ledger replay plus the backup TTL — see `SECURITY.md` (“Data
lifecycle: erasure, retention, backups”).
