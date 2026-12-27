/**
 * Plan 0022 W5 — canonical pure read-only guard policy.
 *
 * Builtins-only module shared by `ux-helpers.ts` (re-exported unchanged),
 * `w5-manual-session.mjs` and `w5-closure-check.mjs` (single allowlist anchor).
 * No network, no exec, no filesystem writes.
 */
import { createHash } from 'node:crypto';

export const DEFAULT_FRONTEND_URL = 'http://127.0.0.1:5173';
export const DEFAULT_API_URL = 'http://127.0.0.1:8000/api/v1';
export const SHIPPED_LOCALES = ['en', 'el', 'es', 'de', 'fr', 'zh-Hans'];
export const MAX_REFRESH_PER_CONTEXT = 8;
export const GUARD_SUITES = ['matrix', 'popup', 'capture', 'manual'];
export const W5_MANUAL_IDS = ['config/public', 'patients', 'patients/limit'];

const entry = (method, pathTemplate, justification, guardReportKey, options = {}) => ({
  method,
  pathTemplate,
  justification,
  sideEffectFree: options.sideEffectFree !== false,
  sideEffect: options.sideEffect ?? 'none',
  bound: options.bound ?? 50,
  guardReportKey,
});

/**
 * Positive read allowlist. Every GET entry has a non-empty justification; the
 * explicit bounded side-effect entries carry guardReportKey + upper bound.
 * Kept deterministic: `ALLOWLIST_SHA256` is the canonical anchor digest.
 */
export const READ_ALLOWLIST = [
  entry('GET', '/api/v1/admin/audit', 'admin.audit_view read (explicit bounded side-effect allowlist; guardReportKey+upper bound)', 'admin.audit.list', { bound: 60, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/patients/:id', '@audit_read read_patient read (explicit bounded side-effect allowlist; guardReportKey+upper bound)', 'patients.detail', { bound: 200, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/examinations/:id', '@audit_read read_examination read (explicit bounded side-effect allowlist; guardReportKey+upper bound)', 'examinations.detail', { bound: 100, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/documents/:id', '@audit_read read_document read (explicit bounded side-effect allowlist; guardReportKey+upper bound)', 'documents.detail', { bound: 100, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/medications/:id', '@audit_read read_medication read (explicit bounded side-effect allowlist; guardReportKey+upper bound)', 'medications.detail', { bound: 100, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/allergies/:id', '@audit_read read_allergy read (explicit bounded side-effect allowlist; guardReportKey+upper bound)', 'allergies.detail', { bound: 100, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/documents/:id/download', 'record_access Document read (explicit bounded side-effect allowlist; guardReportKey+upper bound)', 'documents.download', { bound: 60, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/admin/access-elevations', 'openapi GET read endpoint consumed by demo route inventory', 'admin.access-elevations', { bound: 300 }),
  entry('GET', '/api/v1/admin/audit/retention', 'read-only AuditViewer retention/verify carve-out (GET only; mutating POST/PUT denied)', 'admin.audit.retention', { bound: 30 }),
  entry('GET', '/api/v1/admin/audit/verify', 'read-only AuditViewer retention/verify carve-out (GET only; mutating POST/PUT denied)', 'admin.audit.verify', { bound: 30 }),
  entry('GET', '/api/v1/admin/catalogs/pickers', 'openapi GET read endpoint consumed by demo route inventory', 'admin.catalogs.pickers', { bound: 300 }),
  entry('GET', '/api/v1/admin/catalogs/status', 'openapi GET read endpoint consumed by demo route inventory', 'admin.catalogs.status', { bound: 300 }),
  entry('GET', '/api/v1/admin/integrations', 'openapi GET read endpoint consumed by demo route inventory', 'admin.integrations', { bound: 300 }),
  entry('GET', '/api/v1/admin/integrations/catalog/source', 'openapi GET read endpoint consumed by demo route inventory', 'admin.integrations.catalog.source', { bound: 300 }),
  entry('GET', '/api/v1/admin/integrations/registration-failures', 'openapi GET read endpoint consumed by demo route inventory', 'admin.integrations.registration-failures', { bound: 300 }),
  entry('GET', '/api/v1/admin/personas', 'openapi GET read endpoint consumed by demo route inventory', 'admin.personas', { bound: 300 }),
  entry('GET', '/api/v1/admin/personas/default', 'openapi GET read endpoint consumed by demo route inventory', 'admin.personas.default', { bound: 300 }),
  entry('GET', '/api/v1/admin/personas/tool-policy', 'openapi GET read endpoint consumed by demo route inventory', 'admin.personas.tool-policy', { bound: 300 }),
  entry('GET', '/api/v1/admin/personas/:id', 'openapi GET read endpoint consumed by demo route inventory', 'admin.personas.:id', { bound: 300 }),
  entry('GET', '/api/v1/admin/personas/:id/diff', 'openapi GET read endpoint consumed by demo route inventory', 'admin.personas.:id.diff', { bound: 300 }),
  entry('GET', '/api/v1/admin/personas/:id/locales', 'openapi GET read endpoint consumed by demo route inventory', 'admin.personas.:id.locales', { bound: 300 }),
  entry('GET', '/api/v1/admin/personas/:id/versions', 'openapi GET read endpoint consumed by demo route inventory', 'admin.personas.:id.versions', { bound: 300 }),
  entry('GET', '/api/v1/admin/seed-sources', 'openapi GET read endpoint consumed by demo route inventory', 'admin.seed-sources', { bound: 300 }),
  entry('GET', '/api/v1/admin/seed-sources/versions/:id/plan', 'openapi GET read endpoint consumed by demo route inventory', 'admin.seed-sources.versions.:id.plan', { bound: 300 }),
  entry('GET', '/api/v1/admin/seed-sources/:id/runs', 'openapi GET read endpoint consumed by demo route inventory', 'admin.seed-sources.:id.runs', { bound: 300 }),
  entry('GET', '/api/v1/admin/seed-sources/:id/runs/:id', 'openapi GET read endpoint consumed by demo route inventory', 'admin.seed-sources.:id.runs.:id', { bound: 300 }),
  entry('GET', '/api/v1/admin/seed-sources/:id/versions', 'openapi GET read endpoint consumed by demo route inventory', 'admin.seed-sources.:id.versions', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/personas', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.personas', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/personas/default', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.personas.default', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/personas/tool-policy', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.personas.tool-policy', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/personas/:id', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.personas.:id', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/personas/:id/diff', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.personas.:id.diff', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/personas/:id/locales', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.personas.:id.locales', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/personas/:id/versions', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.personas.:id.versions', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/status', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.status', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/storage', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.storage', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/users', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.users', { bound: 300 }),
  entry('GET', '/api/v1/admin/system/users/:id', 'openapi GET read endpoint consumed by demo route inventory', 'admin.system.users.:id', { bound: 300 }),
  entry('GET', '/api/v1/admin/tenants', 'openapi GET read endpoint consumed by demo route inventory', 'admin.tenants', { bound: 300 }),
  entry('GET', '/api/v1/admin/tenants/:id', 'openapi GET read endpoint consumed by demo route inventory', 'admin.tenants.:id', { bound: 300 }),
  entry('GET', '/api/v1/admin/tenants/:id/audit', 'openapi GET read endpoint consumed by demo route inventory', 'admin.tenants.:id.audit', { bound: 300 }),
  entry('GET', '/api/v1/admin/tenants/:id/scim-tokens', 'openapi GET read endpoint consumed by demo route inventory', 'admin.tenants.:id.scim-tokens', { bound: 300 }),
  entry('GET', '/api/v1/admin/tenants/:id/sso', 'openapi GET read endpoint consumed by demo route inventory', 'admin.tenants.:id.sso', { bound: 300 }),
  entry('GET', '/api/v1/admin/tenants/:id/users', 'openapi GET read endpoint consumed by demo route inventory', 'admin.tenants.:id.users', { bound: 300 }),
  entry('GET', '/api/v1/admin/users', 'openapi GET read endpoint consumed by demo route inventory', 'admin.users', { bound: 300 }),
  entry('GET', '/api/v1/admin/users/:id', 'openapi GET read endpoint consumed by demo route inventory', 'admin.users.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai-assistance/sessions', 'openapi GET read endpoint consumed by demo route inventory', 'ai-assistance.sessions', { bound: 300 }),
  entry('GET', '/api/v1/ai-assistance/sessions/:id/messages', 'openapi GET read endpoint consumed by demo route inventory', 'ai-assistance.sessions.:id.messages', { bound: 300 }),
  entry('GET', '/api/v1/ai-assistance/sessions/:id/tree', 'openapi GET read endpoint consumed by demo route inventory', 'ai-assistance.sessions.:id.tree', { bound: 300 }),
  entry('GET', '/api/v1/ai-assistance/tools', 'openapi GET read endpoint consumed by demo route inventory', 'ai-assistance.tools', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/default-for-task/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.default-for-task.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/models/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.models.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/provider-presets', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.provider-presets', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/providers', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.providers', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/providers/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.providers.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/providers/:id/fetch-external-models', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.providers.:id.fetch-external-models', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/providers/:id/models', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.providers.:id.models', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/providers/:id/with-models', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.providers.:id.with-models', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/summary', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.summary', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/task-assignments', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.task-assignments', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/task-assignments/active/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.task-assignments.active.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/task-assignments/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.task-assignments.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai-config/usage', 'openapi GET read endpoint consumed by demo route inventory', 'ai-config.usage', { bound: 300 }),
  entry('GET', '/api/v1/ai/models/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai.models.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai/prices', 'openapi GET read endpoint consumed by demo route inventory (writes bounded ai.prices.global_read audit rows)', 'ai.prices', { bound: 300, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/ai/providers', 'openapi GET read endpoint consumed by demo route inventory', 'ai.providers', { bound: 300 }),
  entry('GET', '/api/v1/ai/providers/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai.providers.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai/providers/:id/fetch-external-models', 'openapi GET read endpoint consumed by demo route inventory', 'ai.providers.:id.fetch-external-models', { bound: 300 }),
  entry('GET', '/api/v1/ai/providers/:id/models', 'openapi GET read endpoint consumed by demo route inventory', 'ai.providers.:id.models', { bound: 300 }),
  entry('GET', '/api/v1/ai/providers/:id/with-models', 'openapi GET read endpoint consumed by demo route inventory', 'ai.providers.:id.with-models', { bound: 300 }),
  entry('GET', '/api/v1/ai/tasks', 'openapi GET read endpoint consumed by demo route inventory', 'ai.tasks', { bound: 300 }),
  entry('GET', '/api/v1/ai/tasks/active/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai.tasks.active.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai/tasks/:id', 'openapi GET read endpoint consumed by demo route inventory', 'ai.tasks.:id', { bound: 300 }),
  entry('GET', '/api/v1/ai/usage/costs', 'openapi GET read endpoint consumed by demo route inventory (writes bounded ai.costs.global_read audit rows)', 'ai.usage.costs', { bound: 300, sideEffectFree: false, sideEffect: 'bounded' }),
  entry('GET', '/api/v1/allergies/active', 'openapi GET read endpoint consumed by demo route inventory', 'allergies.active', { bound: 300 }),
  entry('GET', '/api/v1/allergies/catalog', 'openapi GET read endpoint consumed by demo route inventory', 'allergies.catalog', { bound: 300 }),
  entry('GET', '/api/v1/allergies/catalog/:id', 'openapi GET read endpoint consumed by demo route inventory', 'allergies.catalog.:id', { bound: 300 }),
  entry('GET', '/api/v1/allergies/catalog/:id/usage', 'openapi GET read endpoint consumed by demo route inventory', 'allergies.catalog.:id.usage', { bound: 300 }),
  entry('GET', '/api/v1/allergies/patient/:id', 'openapi GET read endpoint consumed by demo route inventory', 'allergies.patient.:id', { bound: 300 }),
  entry('GET', '/api/v1/analytics/anomalies', 'openapi GET read endpoint consumed by demo route inventory', 'analytics.anomalies', { bound: 300 }),
  entry('GET', '/api/v1/analytics/available-categories', 'openapi GET read endpoint consumed by demo route inventory', 'analytics.available-categories', { bound: 300 }),
  entry('GET', '/api/v1/analytics/category/:id', 'openapi GET read endpoint consumed by demo route inventory', 'analytics.category.:id', { bound: 300 }),
  entry('GET', '/api/v1/analytics/cgm', 'openapi GET read endpoint consumed by demo route inventory', 'analytics.cgm', { bound: 300 }),
  entry('GET', '/api/v1/analytics/dashboard', 'openapi GET read endpoint consumed by demo route inventory', 'analytics.dashboard', { bound: 300 }),
  entry('GET', '/api/v1/analytics/reference-ranges', 'openapi GET read endpoint consumed by demo route inventory', 'analytics.reference-ranges', { bound: 300 }),
  entry('GET', '/api/v1/analytics/summary', 'openapi GET read endpoint consumed by demo route inventory', 'analytics.summary', { bound: 300 }),
  entry('GET', '/api/v1/analytics/trends', 'openapi GET read endpoint consumed by demo route inventory', 'analytics.trends', { bound: 300 }),
  entry('GET', '/api/v1/anatomy', 'openapi GET read endpoint consumed by demo route inventory', 'anatomy', { bound: 300 }),
  entry('GET', '/api/v1/anatomy/figures', 'openapi GET read endpoint consumed by demo route inventory', 'anatomy.figures', { bound: 300 }),
  entry('GET', '/api/v1/anatomy/figures/:id', 'openapi GET read endpoint consumed by demo route inventory', 'anatomy.figures.:id', { bound: 300 }),
  entry('GET', '/api/v1/anatomy/figures/:id/image', 'openapi GET read endpoint consumed by demo route inventory', 'anatomy.figures.:id.image', { bound: 300 }),
  entry('GET', '/api/v1/anatomy/figures/:id/source-image', 'openapi GET read endpoint consumed by demo route inventory', 'anatomy.figures.:id.source-image', { bound: 300 }),
  entry('GET', '/api/v1/anatomy/:id', 'openapi GET read endpoint consumed by demo route inventory', 'anatomy.:id', { bound: 300 }),
  entry('GET', '/api/v1/anatomy/:id/graph', 'openapi GET read endpoint consumed by demo route inventory', 'anatomy.:id.graph', { bound: 300 }),
  entry('GET', '/api/v1/anatomy/:id/related', 'openapi GET read endpoint consumed by demo route inventory', 'anatomy.:id.related', { bound: 300 }),
  entry('GET', '/api/v1/auth/me', 'core app boot/login/read endpoint (explicit allowlist)', 'auth.me', { bound: 200 }),
  entry('GET', '/api/v1/auth/setup-status', 'openapi GET read endpoint consumed by demo route inventory', 'auth.setup-status', { bound: 300 }),
  entry('GET', '/api/v1/auth/validate', 'openapi GET read endpoint consumed by demo route inventory', 'auth.validate', { bound: 300 }),
  entry('GET', '/api/v1/biomarkers/', 'openapi GET read endpoint consumed by demo route inventory', 'biomarkers.', { bound: 300 }),
  entry('GET', '/api/v1/biomarkers/slug/:id', 'openapi GET read endpoint consumed by demo route inventory', 'biomarkers.slug.:id', { bound: 300 }),
  entry('GET', '/api/v1/biomarkers/states', 'openapi GET read endpoint consumed by demo route inventory', 'biomarkers.states', { bound: 300 }),
  entry('GET', '/api/v1/biomarkers/units', 'openapi GET read endpoint consumed by demo route inventory', 'biomarkers.units', { bound: 300 }),
  entry('GET', '/api/v1/biomarkers/:id', 'openapi GET read endpoint consumed by demo route inventory', 'biomarkers.:id', { bound: 300 }),
  entry('GET', '/api/v1/biomarkers/:id/reference-ranges', 'openapi GET read endpoint consumed by demo route inventory', 'biomarkers.:id.reference-ranges', { bound: 300 }),
  entry('GET', '/api/v1/calendar/bindings', 'openapi GET read endpoint consumed by demo route inventory', 'calendar.bindings', { bound: 300 }),
  entry('GET', '/api/v1/calendar/bindings/:id/logs', 'openapi GET read endpoint consumed by demo route inventory', 'calendar.bindings.:id.logs', { bound: 300 }),
  entry('GET', '/api/v1/calendar/providers', 'openapi GET read endpoint consumed by demo route inventory', 'calendar.providers', { bound: 300 }),
  entry('GET', '/api/v1/catalogs', 'openapi GET read endpoint consumed by demo route inventory', 'catalogs', { bound: 300 }),
  entry('GET', '/api/v1/catalogs/graph', 'openapi GET read endpoint consumed by demo route inventory', 'catalogs.graph', { bound: 300 }),
  entry('GET', '/api/v1/catalogs/relation-types', 'openapi GET read endpoint consumed by demo route inventory', 'catalogs.relation-types', { bound: 300 }),
  entry('GET', '/api/v1/catalogs/search', 'openapi GET read endpoint consumed by demo route inventory', 'catalogs.search', { bound: 300 }),
  entry('GET', '/api/v1/catalogs/:id', 'openapi GET read endpoint consumed by demo route inventory', 'catalogs.:id', { bound: 300 }),
  entry('GET', '/api/v1/catalogs/:id/:id', 'openapi GET read endpoint consumed by demo route inventory', 'catalogs.:id.:id', { bound: 300 }),
  entry('GET', '/api/v1/catalogs/:id/:id/history', 'openapi GET read endpoint consumed by demo route inventory', 'catalogs.:id.:id.history', { bound: 300 }),
  entry('GET', '/api/v1/catalogs/:id/:id/relations', 'openapi GET read endpoint consumed by demo route inventory', 'catalogs.:id.:id.relations', { bound: 300 }),
  entry('GET', '/api/v1/chat/sessions', 'openapi GET read endpoint consumed by demo route inventory', 'chat.sessions', { bound: 300 }),
  entry('GET', '/api/v1/chat/sessions/:id/messages', 'openapi GET read endpoint consumed by demo route inventory', 'chat.sessions.:id.messages', { bound: 300 }),
  entry('GET', '/api/v1/chat/sessions/:id/tree', 'openapi GET read endpoint consumed by demo route inventory', 'chat.sessions.:id.tree', { bound: 300 }),
  entry('GET', '/api/v1/clinical-events', 'openapi GET read endpoint consumed by demo route inventory', 'clinical-events', { bound: 300 }),
  entry('GET', '/api/v1/clinical-events/types', 'openapi GET read endpoint consumed by demo route inventory', 'clinical-events.types', { bound: 300 }),
  entry('GET', '/api/v1/clinical-events/types/:id/biomarkers', 'openapi GET read endpoint consumed by demo route inventory', 'clinical-events.types.:id.biomarkers', { bound: 300 }),
  entry('GET', '/api/v1/clinical-events/:id', 'openapi GET read endpoint consumed by demo route inventory', 'clinical-events.:id', { bound: 300 }),
  entry('GET', '/api/v1/clinical-events/:id/insights', 'openapi GET read endpoint consumed by demo route inventory', 'clinical-events.:id.insights', { bound: 300 }),
  entry('GET', '/api/v1/concept-edges', 'openapi GET read endpoint consumed by demo route inventory', 'concept-edges', { bound: 300 }),
  entry('GET', '/api/v1/concept-edges/schema', 'openapi GET read endpoint consumed by demo route inventory', 'concept-edges.schema', { bound: 300 }),
  entry('GET', '/api/v1/concepts', 'openapi GET read endpoint consumed by demo route inventory', 'concepts', { bound: 300 }),
  entry('GET', '/api/v1/concepts/search', 'openapi GET read endpoint consumed by demo route inventory', 'concepts.search', { bound: 300 }),
  entry('GET', '/api/v1/concepts/:id', 'openapi GET read endpoint consumed by demo route inventory', 'concepts.:id', { bound: 300 }),
  entry('GET', '/api/v1/concepts/:id/neighbors', 'openapi GET read endpoint consumed by demo route inventory', 'concepts.:id.neighbors', { bound: 300 }),
  entry('GET', '/api/v1/config/public', 'core app boot/login/read endpoint (explicit allowlist)', 'config.public', { bound: 200 }),
  entry('GET', '/api/v1/data-lifecycle/erasures', 'openapi GET read endpoint consumed by demo route inventory', 'data-lifecycle.erasures', { bound: 300 }),
  entry('GET', '/api/v1/data-lifecycle/erasures/:id', 'openapi GET read endpoint consumed by demo route inventory', 'data-lifecycle.erasures.:id', { bound: 300 }),
  entry('GET', '/api/v1/data-lifecycle/retention-policies', 'openapi GET read endpoint consumed by demo route inventory', 'data-lifecycle.retention-policies', { bound: 300 }),
  entry('GET', '/api/v1/doctors', 'openapi GET read endpoint consumed by demo route inventory', 'doctors', { bound: 300 }),
  entry('GET', '/api/v1/doctors/:id', 'openapi GET read endpoint consumed by demo route inventory', 'doctors.:id', { bound: 300 }),
  entry('GET', '/api/v1/documents', 'openapi GET read endpoint consumed by demo route inventory', 'documents', { bound: 300 }),
  entry('GET', '/api/v1/documents/:id/dicom-metadata', 'openapi GET read endpoint consumed by demo route inventory', 'documents.:id.dicom-metadata', { bound: 300 }),
  entry('GET', '/api/v1/documents/:id/extract/status', 'openapi GET read endpoint consumed by demo route inventory', 'documents.:id.extract.status', { bound: 300 }),
  entry('GET', '/api/v1/documents/:id/presign', 'openapi GET read endpoint consumed by demo route inventory', 'documents.:id.presign', { bound: 300 }),
  entry('GET', '/api/v1/documents/:id/preview', 'openapi GET read endpoint consumed by demo route inventory', 'documents.:id.preview', { bound: 300 }),
  entry('GET', '/api/v1/examinations', 'openapi GET read endpoint consumed by demo route inventory', 'examinations', { bound: 300 }),
  entry('GET', '/api/v1/examinations/categories', 'openapi GET read endpoint consumed by demo route inventory', 'examinations.categories', { bound: 300 }),
  entry('GET', '/api/v1/examinations/:id/documents', 'openapi GET read endpoint consumed by demo route inventory', 'examinations.:id.documents', { bound: 300 }),
  entry('GET', '/api/v1/examinations/:id/logs', 'openapi GET read endpoint consumed by demo route inventory', 'examinations.:id.logs', { bound: 300 }),
  entry('GET', '/api/v1/examinations/:id/status', 'openapi GET read endpoint consumed by demo route inventory', 'examinations.:id.status', { bound: 300 }),
  entry('GET', '/api/v1/export/jobs', 'openapi GET read endpoint consumed by demo route inventory', 'export.jobs', { bound: 300 }),
  entry('GET', '/api/v1/extensions/sources', 'openapi GET read endpoint consumed by demo route inventory', 'extensions.sources', { bound: 300 }),
  entry('GET', '/api/v1/extensions/sources/versions/:id/posture', 'openapi GET read endpoint consumed by demo route inventory', 'extensions.sources.versions.:id.posture', { bound: 300 }),
  entry('GET', '/api/v1/fhir/R4/metadata', 'openapi GET read endpoint consumed by demo route inventory', 'fhir.R4.metadata', { bound: 300 }),
  entry('GET', '/api/v1/fhir/R4/:id', 'openapi GET read endpoint consumed by demo route inventory', 'fhir.R4.:id', { bound: 300 }),
  entry('GET', '/api/v1/fhir/R4/:id/:id', 'openapi GET read endpoint consumed by demo route inventory', 'fhir.R4.:id.:id', { bound: 300 }),
  entry('GET', '/api/v1/import/jobs', 'openapi GET read endpoint consumed by demo route inventory', 'import.jobs', { bound: 300 }),
  entry('GET', '/api/v1/import/jobs/:id', 'openapi GET read endpoint consumed by demo route inventory', 'import.jobs.:id', { bound: 300 }),
  entry('GET', '/api/v1/instances/search', 'openapi GET read endpoint consumed by demo route inventory', 'instances.search', { bound: 300 }),
  entry('GET', '/api/v1/integration-principals', 'openapi GET read endpoint consumed by demo route inventory', 'integration-principals', { bound: 300 }),
  entry('GET', '/api/v1/integration-principals/permissions', 'openapi GET read endpoint consumed by demo route inventory', 'integration-principals.permissions', { bound: 300 }),
  entry('GET', '/api/v1/integration-principals/:id', 'openapi GET read endpoint consumed by demo route inventory', 'integration-principals.:id', { bound: 300 }),
  entry('GET', '/api/v1/integrations/active', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.active', { bound: 300 }),
  entry('GET', '/api/v1/integrations/available', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.available', { bound: 300 }),
  entry('GET', '/api/v1/integrations/catalog', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.catalog', { bound: 300 }),
  entry('GET', '/api/v1/integrations/catalog/assets/:id', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.catalog.assets.:id', { bound: 300 }),
  entry('GET', '/api/v1/integrations/consents/pending', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.consents.pending', { bound: 300 }),
  entry('GET', '/api/v1/integrations/host-profile', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.host-profile', { bound: 300 }),
  entry('GET', '/api/v1/integrations/instance/:id/details', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.instance.:id.details', { bound: 300 }),
  entry('GET', '/api/v1/integrations/instance/:id/diagnostics', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.instance.:id.diagnostics', { bound: 300 }),
  entry('GET', '/api/v1/integrations/instance/:id/proposals', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.instance.:id.proposals', { bound: 300 }),
  entry('GET', '/api/v1/integrations/instance/:id/proposals/:id', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.instance.:id.proposals.:id', { bound: 300 }),
  entry('GET', '/api/v1/integrations/:id/config-flow', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.:id.config-flow', { bound: 300 }),
  entry('GET', '/api/v1/integrations/:id/consent', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.:id.consent', { bound: 300 }),
  entry('GET', '/api/v1/integrations/:id/documentation', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.:id.documentation', { bound: 300 }),
  entry('GET', '/api/v1/integrations/:id/schema', 'openapi GET read endpoint consumed by demo route inventory', 'integrations.:id.schema', { bound: 300 }),
  entry('GET', '/api/v1/me', 'openapi GET read endpoint consumed by demo route inventory', 'me', { bound: 300 }),
  entry('GET', '/api/v1/me/access', 'openapi GET read endpoint consumed by demo route inventory', 'me.access', { bound: 300 }),
  entry('GET', '/api/v1/me/access/grants', 'openapi GET read endpoint consumed by demo route inventory', 'me.access.grants', { bound: 300 }),
  entry('GET', '/api/v1/me/api-tokens', 'openapi GET read endpoint consumed by demo route inventory', 'me.api-tokens', { bound: 300 }),
  entry('GET', '/api/v1/me/api-tokens/permissions', 'openapi GET read endpoint consumed by demo route inventory', 'me.api-tokens.permissions', { bound: 300 }),
  entry('GET', '/api/v1/me/api-tokens/:id', 'openapi GET read endpoint consumed by demo route inventory', 'me.api-tokens.:id', { bound: 300 }),
  entry('GET', '/api/v1/me/elevations', 'openapi GET read endpoint consumed by demo route inventory', 'me.elevations', { bound: 300 }),
  entry('GET', '/api/v1/me/mfa', 'openapi GET read endpoint consumed by demo route inventory', 'me.mfa', { bound: 300 }),
  entry('GET', '/api/v1/me/mfa/passkeys', 'openapi GET read endpoint consumed by demo route inventory', 'me.mfa.passkeys', { bound: 300 }),
  entry('GET', '/api/v1/me/profile', 'openapi GET read endpoint consumed by demo route inventory', 'me.profile', { bound: 300 }),
  entry('GET', '/api/v1/me/sessions', 'openapi GET read endpoint consumed by demo route inventory', 'me.sessions', { bound: 300 }),
  entry('GET', '/api/v1/medications/catalog', 'openapi GET read endpoint consumed by demo route inventory', 'medications.catalog', { bound: 300 }),
  entry('GET', '/api/v1/medications/catalog/:id', 'openapi GET read endpoint consumed by demo route inventory', 'medications.catalog.:id', { bound: 300 }),
  entry('GET', '/api/v1/medications/catalog/:id/usage', 'openapi GET read endpoint consumed by demo route inventory', 'medications.catalog.:id.usage', { bound: 300 }),
  entry('GET', '/api/v1/medications/patient/:id', 'openapi GET read endpoint consumed by demo route inventory', 'medications.patient.:id', { bound: 300 }),
  entry('GET', '/api/v1/notification-rules', 'openapi GET read endpoint consumed by demo route inventory', 'notification-rules', { bound: 300 }),
  entry('GET', '/api/v1/notification-rules/:id', 'openapi GET read endpoint consumed by demo route inventory', 'notification-rules.:id', { bound: 300 }),
  entry('GET', '/api/v1/notifications/admin', 'openapi GET read endpoint consumed by demo route inventory', 'notifications.admin', { bound: 300 }),
  entry('GET', '/api/v1/notifications/admin/stats', 'openapi GET read endpoint consumed by demo route inventory', 'notifications.admin.stats', { bound: 300 }),
  entry('GET', '/api/v1/notifications/admin/:id/delivery', 'openapi GET read endpoint consumed by demo route inventory', 'notifications.admin.:id.delivery', { bound: 300 }),
  entry('GET', '/api/v1/notifications/inbox', 'openapi GET read endpoint consumed by demo route inventory', 'notifications.inbox', { bound: 300 }),
  entry('GET', '/api/v1/notifications/preferences', 'openapi GET read endpoint consumed by demo route inventory', 'notifications.preferences', { bound: 300 }),
  entry('GET', '/api/v1/notifications/triggers', 'openapi GET read endpoint consumed by demo route inventory', 'notifications.triggers', { bound: 300 }),
  entry('GET', '/api/v1/notifications/unread-count', 'openapi GET read endpoint consumed by demo route inventory', 'notifications.unread-count', { bound: 300 }),
  entry('GET', '/api/v1/notifications/vapid-public-key', 'openapi GET read endpoint consumed by demo route inventory', 'notifications.vapid-public-key', { bound: 300 }),
  entry('GET', '/api/v1/oauth/clients', 'openapi GET read endpoint consumed by demo route inventory', 'oauth.clients', { bound: 300 }),
  entry('GET', '/api/v1/observations', 'openapi GET read endpoint consumed by demo route inventory', 'observations', { bound: 300 }),
  entry('GET', '/api/v1/observations/:id', 'openapi GET read endpoint consumed by demo route inventory', 'observations.:id', { bound: 300 }),
  entry('GET', '/api/v1/organizations', 'openapi GET read endpoint consumed by demo route inventory', 'organizations', { bound: 300 }),
  entry('GET', '/api/v1/organizations/:id', 'openapi GET read endpoint consumed by demo route inventory', 'organizations.:id', { bound: 300 }),
  entry('GET', '/api/v1/patients', 'core app boot/login/read endpoint (explicit allowlist)', 'patients', { bound: 200 }),
  entry('GET', '/api/v1/patients/:id/access', 'openapi GET read endpoint consumed by demo route inventory', 'patients.:id.access', { bound: 300 }),
  entry('GET', '/api/v1/patients/:id/layouts', 'openapi GET read endpoint consumed by demo route inventory', 'patients.:id.layouts', { bound: 300 }),
  entry('GET', '/api/v1/patients/:id/layouts/active', 'openapi GET read endpoint consumed by demo route inventory', 'patients.:id.layouts.active', { bound: 300 }),
  entry('GET', '/api/v1/personas', 'openapi GET read endpoint consumed by demo route inventory', 'personas', { bound: 300 }),
  entry('GET', '/api/v1/personas/bootstrap', 'openapi GET read endpoint consumed by demo route inventory', 'personas.bootstrap', { bound: 300 }),
  entry('GET', '/api/v1/personas/default', 'openapi GET read endpoint consumed by demo route inventory', 'personas.default', { bound: 300 }),
  entry('GET', '/api/v1/personas/media/:id', 'openapi GET read endpoint consumed by demo route inventory', 'personas.media.:id', { bound: 300 }),
  entry('GET', '/api/v1/personas/media/:id/thumb', 'openapi GET read endpoint consumed by demo route inventory', 'personas.media.:id.thumb', { bound: 300 }),
  entry('GET', '/api/v1/personas/skills/catalog', 'openapi GET read endpoint consumed by demo route inventory', 'personas.skills.catalog', { bound: 300 }),
  entry('GET', '/api/v1/personas/tools', 'openapi GET read endpoint consumed by demo route inventory', 'personas.tools', { bound: 300 }),
  entry('GET', '/api/v1/personas/:id', 'openapi GET read endpoint consumed by demo route inventory', 'personas.:id', { bound: 300 }),
  entry('GET', '/api/v1/personas/:id/locales', 'openapi GET read endpoint consumed by demo route inventory', 'personas.:id.locales', { bound: 300 }),
  entry('GET', '/api/v1/personas/:id/skills', 'openapi GET read endpoint consumed by demo route inventory', 'personas.:id.skills', { bound: 300 }),
  entry('GET', '/api/v1/personas/:id/tools', 'openapi GET read endpoint consumed by demo route inventory', 'personas.:id.tools', { bound: 300 }),
  entry('GET', '/api/v1/search', 'openapi GET read endpoint consumed by demo route inventory', 'search', { bound: 300 }),
  entry('GET', '/api/v1/settings/definitions', 'core app boot/login/read endpoint (explicit allowlist)', 'settings.definitions', { bound: 200 }),
  entry('GET', '/api/v1/settings/effective', 'core app boot/login/read endpoint (explicit allowlist)', 'settings.effective', { bound: 200 }),
  entry('GET', '/api/v1/settings/system', 'openapi GET read endpoint consumed by demo route inventory', 'settings.system', { bound: 300 }),
  entry('GET', '/api/v1/settings/tenant', 'openapi GET read endpoint consumed by demo route inventory', 'settings.tenant', { bound: 300 }),
  entry('GET', '/api/v1/settings/user', 'openapi GET read endpoint consumed by demo route inventory', 'settings.user', { bound: 300 }),
  entry('GET', '/api/v1/setup/checklist', 'openapi GET read endpoint consumed by demo route inventory', 'setup.checklist', { bound: 300 }),
  entry('GET', '/api/v1/setup/extension-catalog', 'openapi GET read endpoint consumed by demo route inventory', 'setup.extension-catalog', { bound: 300 }),
  entry('GET', '/api/v1/task-monitor/documents/processing', 'openapi GET read endpoint consumed by demo route inventory', 'task-monitor.documents.processing', { bound: 300 }),
  entry('GET', '/api/v1/task-monitor/examinations/processing', 'openapi GET read endpoint consumed by demo route inventory', 'task-monitor.examinations.processing', { bound: 300 }),
  entry('GET', '/api/v1/task-monitor/stats', 'openapi GET read endpoint consumed by demo route inventory', 'task-monitor.stats', { bound: 300 }),
  entry('GET', '/api/v1/tenants', 'openapi GET read endpoint consumed by demo route inventory', 'tenants', { bound: 300 }),
  entry('GET', '/api/v1/tenants/:id', 'openapi GET read endpoint consumed by demo route inventory', 'tenants.:id', { bound: 300 }),
  entry('GET', '/api/v1/tenants/:id/security-policy', 'openapi GET read endpoint consumed by demo route inventory', 'tenants.:id.security-policy', { bound: 300 }),
  entry('GET', '/api/v1/tools/catalog', 'openapi GET read endpoint consumed by demo route inventory', 'tools.catalog', { bound: 300 }),
  entry('GET', '/api/v1/users', 'openapi GET read endpoint consumed by demo route inventory', 'users', { bound: 300 }),
  entry('GET', '/api/v1/users/me', 'openapi GET read endpoint consumed by demo route inventory', 'users.me', { bound: 300 }),
  entry('GET', '/api/v1/users/:id', 'openapi GET read endpoint consumed by demo route inventory', 'users.:id', { bound: 300 }),
  entry('GET', '/api/v1/vaccines/catalog', 'openapi GET read endpoint consumed by demo route inventory', 'vaccines.catalog', { bound: 300 }),
  entry('GET', '/api/v1/vaccines/catalog/:id', 'openapi GET read endpoint consumed by demo route inventory', 'vaccines.catalog.:id', { bound: 300 }),
  entry('GET', '/api/v1/vaccines/patient/:id', 'openapi GET read endpoint consumed by demo route inventory', 'vaccines.patient.:id', { bound: 300 }),
  entry('GET', '/api/v1/vaccines/:id', 'openapi GET read endpoint consumed by demo route inventory', 'vaccines.:id', { bound: 300 }),
];
// Canonical sorted entries are derived below; no duplicate/override copy permitted.

export const DENIED_MUTATING_PATHS = [
  '/api/v1/admin/audit/export',
  '/api/v1/export',
  '/api/v1/system/defaults',
  '/api/v1/ai/pricing/refresh',
];

export const SORTED_ALLOWLIST_ENTRIES = [...READ_ALLOWLIST].sort((a, b) => {
  const ka = `${a.method} ${a.pathTemplate}`;
  const kb = `${b.method} ${b.pathTemplate}`;
  return ka < kb ? -1 : ka > kb ? 1 : 0;
});

export function allowlistDigest() {
  return createHash('sha256').update(JSON.stringify(SORTED_ALLOWLIST_ENTRIES)).digest('hex');
}

export function getAllowlist() {
  return SORTED_ALLOWLIST_ENTRIES;
}

export function normalizePath(pathname) {
  const clean = String(pathname || '/').replace(/\/+$/, '') || '/';
  return clean
    .split('/')
    .map((seg) => {
      if (!seg) return seg;
      if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(seg)) return ':id';
      if (/^[0-7][0-9a-hjkmnp-tv-z]{25}$/i.test(seg)) return ':id';
      if (/^\d+$/.test(seg)) return ':id';
      if (/^[0-9a-f]{16,}$/i.test(seg)) return ':id';
      if (/^[a-z0-9][a-z0-9._-]{18,}$/i.test(seg) && /\d/.test(seg)) return ':id';
      return seg;
    })
    .join('/');
}

function matchTemplate(template, pathname) {
  const t = template.split('/').filter(Boolean);
  const p = pathname.split('/').filter(Boolean);
  if (t.length !== p.length) return false;
  return t.every((seg, i) => seg === ':id' || seg === p[i]);
}

function pathNormalized(pathname) {
  const norm = normalizePath(pathname);
  return norm.startsWith('/api/v1/') ? norm.slice('/api/v1'.length) : norm;
}

export function findAllowlistEntry(method, pathname) {
  if (method !== 'GET') return null;
  const raw = pathname || '/';
  return SORTED_ALLOWLIST_ENTRIES.find((e) => e.method === 'GET' && matchTemplate(e.pathTemplate, raw)) ?? null;
}

export function isAllowedRead(method, pathname) {
  return Boolean(findAllowlistEntry(method, pathname));
}

export function isDeniedMutatingPath(pathname, method = 'GET') {
  const p = String(pathname || '');
  // Explicit read-only GET carve-outs (plan: GET /admin/audit/retention + GET /admin/audit/verify allowed;
  // mutating /verify or /retention/run POST/PUT/PATCH/DELETE denied regardless of method).
  if ((method === 'GET' || method === 'HEAD') && (p === '/api/v1/admin/audit/retention' || p === '/api/v1/admin/audit/verify' || p === '/api/v1/admin/audit')) return false;
  if (p.startsWith('/api/v1/documents/') && p.endsWith('/download') && p.split('/').length === 6 && method === 'GET') return false;
  if (p === '/api/v1/documents/:id/download') return false;
  // GET /api/v1/export/jobs is a read-only list of export jobs (allowlisted);
  // POST /api/v1/export and export downloads remain denied.
  if ((method === 'GET' || method === 'HEAD') && (p === '/api/v1/export/jobs' || p === '/api/v1/export/jobs/')) return false;
  return DENIED_MUTATING_PATHS.some((d) => p === d || p.startsWith(`${d}/`))
    || /\/(verify|retention\/run|purge|delete|export|mark-read|apply)\b/.test(p);
}

export function isAllowedOrigin(origin, frontendUrl, apiUrl) {
  const allowed = new Set();
  for (const raw of [frontendUrl, apiUrl]) {
    if (!raw) continue;
    try { allowed.add(new URL(raw).origin); } catch { /* ignore */ }
  }
  return allowed.has(origin);
}

export function isStaticPassThrough({ method, url, frontendUrl }) {
  if (method !== 'GET' && method !== 'HEAD') return false;
  try {
    const u = new URL(url);
    const f = new URL(frontendUrl);
    return u.origin === f.origin && !u.pathname.startsWith('/api/');
  } catch { return false; }
}

export function isLoginPost({ method, url, apiUrl }) {
  if (method !== 'POST') return false;
  try {
    const u = new URL(url);
    const a = new URL(apiUrl);
    return u.origin === a.origin && u.pathname === `${a.pathname.replace(/\/$/, '')}/auth/login` && !u.search;
  } catch { return false; }
}

export function isRefreshPost({ method, url, apiUrl }) {
  if (method !== 'POST') return false;
  try {
    const u = new URL(url);
    const a = new URL(apiUrl);
    return u.origin === a.origin && u.pathname === `${a.pathname.replace(/\/$/, '')}/auth/refresh` && !u.search;
  } catch { return false; }
}

export function isAllowedApiRequest({ method, url, frontendUrl, apiUrl, body = '', state, documentDownloadIds = [] }) {
  let u;
  try { u = new URL(url); } catch { return { allowed: false, reason: 'bad-url' }; }
  if (!isAllowedOrigin(u.origin, frontendUrl, apiUrl)) return { allowed: false, reason: 'third-origin' };
  if (!u.pathname.startsWith('/api/')) return { allowed: false, reason: 'not-api' };
  if (isDeniedMutatingPath(u.pathname, method)) return { allowed: false, reason: 'denied-mutating-route' };
  if (isLoginPost({ method, url, apiUrl })) {
    if (state && state.loginPosts >= 1) return { allowed: false, reason: 'second-login' };
    return { allowed: true, kind: 'login' };
  }
  if (isRefreshPost({ method, url, apiUrl })) {
    if (body && String(body).length > 0) return { allowed: false, reason: 'refresh-body' };
    if (state && state.refreshPosts >= MAX_REFRESH_PER_CONTEXT) return { allowed: false, reason: 'refresh-cap' };
    return { allowed: true, kind: 'refresh' };
  }
  if (method === 'GET' || method === 'HEAD') {
    const e = findAllowlistEntry('GET', u.pathname);
    if (!e) return { allowed: false, reason: 'unlisted-get' };
    if (u.pathname.endsWith('/download')) {
      const segs = u.pathname.split('/');
      const id = segs[segs.length - 2];
      if (!documentDownloadIds.includes(id)) return { allowed: false, reason: 'unnamed-download' };
    }
    return { allowed: true, kind: 'get', entry: e };
  }
  return { allowed: false, reason: 'method-not-allowed' };
}

export function isAllowedWsUrl(url, frontendUrl, apiUrl) {
  try {
    const u = new URL(url);
    const f = new URL(frontendUrl);
    const a = new URL(apiUrl);
    const wsOk = u.protocol === 'ws:' || u.protocol === 'wss:';
    if (!wsOk) return { allowed: false, kind: 'denied' };
    if (u.pathname === '/api/v1/ws/notifications' || u.pathname === '/api/v1/ws/tasks') {
      if (u.host === f.host || u.host === a.host) return { allowed: true, kind: 'app' };
    }
    // Vite HMR socket (dev-server channel, non-/api path; frames gated separately)
    if (u.host === f.host && !u.pathname.startsWith('/api/')) {
      return { allowed: true, kind: 'hmr' };
    }
    return { allowed: false, kind: 'denied' };
  } catch { return { allowed: false, kind: 'denied' }; }
}

/** Vite HMR client frames: only documented non-persisting frames (ping). */
export function isAllowedHmrClientFrame(payload) {
  if (payload === undefined || payload === null) return false;
  const s = String(payload).trim();
  if (!s) return false;
  try {
    const obj = JSON.parse(s);
    if (!obj || typeof obj !== 'object') return false;
    if (obj.type === 'ping' && Object.keys(obj).length === 1) return true;
    // Documented non-persisting Vite dev-server HMR client frames only.
    if (obj.type === 'custom' && ['vite:forward-console', 'vite-pwa-plugin:dev-ready'].includes(obj.event)) return true;
    return false;
  } catch { return false; }
}

export function isAllowedAppWsFrame(payload) {
  // Receive-only app sockets: no client->server frames allowed.
  return false;
}

export function newGuardState(extra = {}) {
  return {
    loginPosts: 0,
    refreshPosts: 0,
    distinctUserIpUa: { demo: 0, systemAdmin: 0, total: 0 },
    refreshByContext: 0,
    allowedGetByEndpoint: {},
    localeInterceptions: { count: 0, byLocale: {}, writes: 0 },
    denied: { gets: [], posts: [], ws: [], frames: [] },
    ...extra,
  };
}

export function recordDenied(state, bucket, entry) {
  if (!state.denied[bucket]) state.denied[bucket] = [];
  state.denied[bucket].push(entry);
}

export function recordAllowedGet(state, entry) {
  const key = entry.pathTemplate;
  state.allowedGetByEndpoint[key] = (state.allowedGetByEndpoint[key] ?? 0) + 1;
}

export function allowlistEntryById(id) {
  return SORTED_ALLOWLIST_ENTRIES.find((e) => e.pathTemplate === id) ?? null;
}

export default {
  READ_ALLOWLIST,
  SORTED_ALLOWLIST_ENTRIES,
  allowlistDigest,
  getAllowlist,
  normalizePath,
  findAllowlistEntry,
  isAllowedRead,
  isAllowedApiRequest,
  isAllowedOrigin,
  isAllowedWsUrl,
  isAllowedHmrClientFrame,
  isAllowedAppWsFrame,
  newGuardState,
  recordDenied,
  recordAllowedGet,
  SHIPPED_LOCALES,
  MAX_REFRESH_PER_CONTEXT,
  GUARD_SUITES,
};
