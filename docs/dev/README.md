# Developer guide

Developer and operator documentation for Health Assistant — the self-hosted,
open-source health records platform. Start with the local setup, then read the
architecture, API and extension SDK guides. The user-facing guides live in the
[user guide](../user/README.md).

## Start here

- [Development guide](development.md) — local backend, frontend, Celery
  worker, testing, migrations and code style.
- [Server installation](installation.md) — release installer, manual Compose,
  configuration reference, first administrator and updates.
- [Deployment](deployment.md) — the production deployment contract: credential
  split, one-shot migrate and provisioning, `/health` + `/ready`, cookies,
  Flower and backups.
- [CI/CD deployment](ci-cd-setup.md) — pipeline setup, required secrets and
  deployment caveats.
- [Seeding and demo data](seeding-and-demos.md) — seed packs, the catalog
  pipeline, FHIR Bundle imports and demo-mode seeding.
- [Task debugging guide](task-debugging-guide.md) — diagnose stuck document
  OCR and examination extraction tasks.

## Architecture and data

- [Architecture overview](architecture.md) — FastAPI backend, PostgreSQL and
  TimescaleDB data model, FHIR storage and the React frontend.
- [Users, tenants and roles](tenancy-and-user-management.md) — tenant
  isolation, organizational hierarchy, role-based access and identity linking.
- [Ontology and catalog](ontology-catalog.md) — the JSON clinical ontology
  catalog format and bulk import.
- [Taxonomy and knowledge graph](taxonomy.md) — multi-kind concepts,
  polymorphic edges and graph traversal.
- [Coding systems](coding-systems.md) — the coding-system registry, FHIR
  system URIs and seed-pack validation.
- [Clinical events and journeys](clinical-events.md) — longitudinal event
  blueprints, custom fields and occurrences.
- [Notification system](notification-system.md) — multi-source fan-out,
  alert rules, Web Push, reminders and WebSocket delivery.
- [Telemetry and TimescaleDB](telemetry-and-aggregation.md) — the telemetry
  split, dynamic biomarker routing and dashboard aggregation.
- [State biomarkers](state-biomarkers.md) — qualitative and categorical
  biomarker values, allowed states and multi-state panels.
- [Health Connect type map](health-connect-type-map.md) — the contract between
  the Android Health Connect reader and the server catalog.

## AI and extraction

- [Document extraction pipeline](extraction-pipeline.md) — triggers, OCR and
  two-pass NLP stages, reference-range and unit rules, catalog auto-creation
  and failure recovery.
- [Extraction limitations and known gaps](extraction-gaps.md) — the known
  limitations of the extraction pipeline with owners and status.

## APIs and integrations

- [API access layers](api-layers.md) — the internal domain REST API, the
  public FHIR R4 facade and the Integrations Framework.
- [REST API reference](api.md) — the domain API endpoint reference,
  authentication, resources and FHIR endpoints.
- [FHIR R4 facade](fhir-r4-facade.md) — conformance resources,
  CapabilityStatement, search Bundles, Provenance and OperationOutcome.
- [Integrations framework](integrations-framework.md) — the pluggable
  framework for wearables, labs, webhooks and FHIR servers.
- [Cloud calendars — implementation](cloud-calendars.md) — host map, mapping
  law, security invariants and tests.

## Extension SDK

The Integration SDK is a ten-chapter doc set under `dev/sdk/`:

- [Overview](sdk/overview.md)
- [Quickstart](sdk/quickstart.md)
- [Core concepts](sdk/core-concepts.md)
- [Install lifecycle internals](sdk/installation-and-modes.md)
- [Authoring and configuration](sdk/authoring-and-configuration.md)
- [Examples and use cases](sdk/examples-and-use-cases.md)
- [Security and gotchas](sdk/security-and-gotchas.md)
- [Reference](sdk/reference.md)
- [Versioning and migration](sdk/versioning-and-migration.md)
- [Developer diagnostics and FAQ](sdk/troubleshooting-and-faq.md)

## Operations

- [Object storage — implementation](storage.md) — keys, bootstrap, worker
  materialization, PHI presign limits, backup boundary and tests.
- [Operations: install, update and restore](../user/operations.md) — the
  product-specific install, update, rollback, backup and restore commands.
- [Backup, restore and migration](../user/backup-and-migration.md) — the
  data-key rule, off-host destinations and the restore drill.
