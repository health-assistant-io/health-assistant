import api from '../api/axios';

export interface IntegrationManifest {
  domain: string;
  name: string;
  version: string;
  integration_type: string[];
  description?: string;
  author?: string;
  access_type?: 'local' | 'cloud' | 'hybrid';
  categories?: string[];
  icon?: string;
  dependencies?: string[];
  /** Charter envelope fields rendered by the wire manifest (ADR-0040). */
  kind?: string;
  capabilities?: string[];
}

export interface ActiveIntegration {
  id: string;
  domain: string;
  instance_name: string | null;
  status: string;
  last_synced_at: string | null;
  /** Family instance-status surface (ADR-0040 D19) — computed by the backend. */
  sync_status?: {
    status: string;
    last_success_at?: string | null;
    consecutive_failures?: number | null;
    conditions?: string[] | null;
  } | null;
}

/** One row of the system-admin availability list (``GET /admin/integrations``). */
export interface SystemIntegrationRow {
  domain: string;
  name: string;
  version?: string | null;
  is_enabled: boolean;
  on_filesystem: boolean;
  description?: string | null;
  categories?: string[];
  kind?: string | null;
  capabilities?: string[];
}

export interface ConfigFlowSchema {
  step_id: string;
  title: string;
  description?: string;
  data_schema: any;
}

export interface CustomAction {
  id: string;
  label: string;
  style: 'primary' | 'danger' | 'warning' | 'default';
  /** Optional UI hint — e.g. ``"patient_picker"`` opens an interactive
   * modal instead of firing the action and showing a read-only result. */
  modal?: string;
}

// --- Structured display blocks for custom action results ---
// See integrations/sdk/display.py for the canonical contract.

export type DisplayBlockType = 'kv' | 'list' | 'table' | 'json' | 'text' | 'code';

export interface KvBlock {
  type: 'kv';
  title?: string;
  items: Record<string, any>;
}

export interface ListBlock {
  type: 'list';
  title?: string;
  items: string[];
}

export interface TableBlock {
  type: 'table';
  title?: string;
  columns: string[];
  rows: any[][];
}

export interface JsonBlock {
  type: 'json';
  title?: string;
  data: any;
}

export interface TextBlock {
  type: 'text';
  title?: string;
  content: string;
}

export interface CodeBlock {
  type: 'code';
  title?: string;
  content: string;
  language?: string;
}

export type DisplayBlock =
  | KvBlock
  | ListBlock
  | TableBlock
  | JsonBlock
  | TextBlock
  | CodeBlock
  | { type: string; [key: string]: any }; // unknown types fall back to JSON

export interface ActionResult {
  message?: string;
  results?: DisplayBlock[];
  [key: string]: any;
}

// --- Official signed integration catalog (ADR-0089 §6) ---

export interface CatalogDisplay {
  title?: string;
  summary?: string;
  description?: string | null;
  changelog?: string | null;
  locales?: Record<string, Partial<Record<'title' | 'summary' | 'description' | 'changelog', string>>>;
  [key: string]: unknown;
}

export interface CatalogLink {
  kind: string;
  url: string;
}

export interface CatalogCompat {
  apiVersion?: string;
  kindVersion?: number;
  kind?: string;
}

export interface CatalogIntegrationEntry {
  id: string;
  version?: string | null;
  tier?: string | null;
  officialBundled?: boolean;
  availability?: 'bundled' | 'planned' | string;
  manifestDigest?: string | null;
  capabilities?: string[];
  dataClasses?: string[];
  compat?: CatalogCompat | null;
  categories?: string[];
  display?: CatalogDisplay | null;
  icon?: string | null;
  screenshots?: string[];
  docs?: string | null;
  links?: CatalogLink[];
  updateMode?: string | null;
  updateAvailable?: boolean;
  requiresCoreUpgrade?: boolean;
  catalogMismatch?: boolean;
  installed?: boolean;
  enabled?: boolean;
  incompatible?: boolean;
  revoked?: boolean;
  reasonKey?: string | null;
  [key: string]: unknown;
}

export interface CatalogDeviceRoute {
  platform: string;
  kind: string;
  status: string;
  integrationId?: string | null;
  [key: string]: unknown;
}

export interface CatalogCompanionApp {
  packageId: string;
  storeUrl: string;
}

export interface CatalogDevice {
  id: string;
  vendor: string;
  model: string;
  category: string;
  aliases?: string[];
  availability?: 'available' | 'planned' | string;
  routes?: CatalogDeviceRoute[];
  companionApps?: Record<string, CatalogCompanionApp>;
  icon?: string | null;
  notes?: string | null;
  [key: string]: unknown;
}

export interface CatalogDeviceCatalog {
  schemaVersion?: number;
  updated?: string;
  devices?: CatalogDevice[];
  [key: string]: unknown;
}

export interface CatalogPayload {
  schemaVersion?: number;
  catalogEtag?: string;
  catalog: {
    catalogVersion?: string;
    catalogSchemaVersion?: number;
    catalogDigest?: string;
    source?: string;
    verifiedKeyId?: string;
    generatedAt?: string;
    integrations?: CatalogIntegrationEntry[];
    devices?: CatalogDeviceCatalog;
  };
  overlay?: {
    patientId?: string;
    installed?: ActiveIntegration[];
  };
}

export interface ConsentEcho {
  digest: string;
  capabilities: string[];
  version: string;
  [key: string]: unknown;
}

export interface ConsentPayload {
  extensionId?: string;
  domain?: string;
  version?: string;
  manifestDigest?: string;
  capabilities?: string[];
  dataClasses?: string[];
  decisions?: Record<string, 'granted' | 'denied'>;
  echo?: ConsentEcho;
  [key: string]: unknown;
}

export interface ConsentDecisionRequest {
  decisions: Record<string, 'granted' | 'denied'>;
  echo: ConsentEcho;
}

export interface InstanceLifecycleResult {
  id?: string;
  domain?: string;
  status?: string;
  message?: string;
}

export interface UninstallDataRetention {
  deleted?: string[];
  retained?: string[];
}

export interface UninstallResult {
  message?: string;
  dataRetention?: UninstallDataRetention;
  [key: string]: unknown;
}

export interface DiagnosticsRun {
  status?: string | null;
  startedAt?: string | null;
  completedAt?: string | null;
  recordsSynced?: number | null;
  errorClass?: string | null;
}

export interface DiagnosticsBackoff {
  active?: boolean;
  nextRetryAt?: string | null;
  consecutiveFailures?: number;
}

export interface DiagnosticsRateLimit {
  limited?: boolean;
  nextRetryAt?: string | null;
  retryAfterSeconds?: number;
  lastErrorClass?: string | null;
}

export interface DiagnosticsCircuit {
  state?: string;
  consecutive_failures?: number;
  threshold?: number;
  cooldown_seconds?: number;
  manual_probe_interval_seconds?: number;
  open_until?: string | null;
  retry_after_seconds?: number;
  last_error_class?: string | null;
  last_error_at?: string | null;
  last_success_at?: string | null;
  [key: string]: unknown;
}

export interface DiagnosticsStream {
  stream?: string | null;
  cursor_key?: string | null;
  cursor_kind?: string | null;
  cursor_value?: string | null;
  last_success_at?: string | null;
  last_error_at?: string | null;
  last_error_class?: string | null;
  consecutive_failures?: number | null;
  next_retry_at?: string | null;
  circuit_state?: string | null;
  [key: string]: unknown;
}

export interface IntegrationDiagnostics {
  integrationId?: string;
  domain?: string;
  status?: string;
  generatedAt?: string | null;
  lastRun?: DiagnosticsRun | null;
  lastAttemptAt?: string | null;
  errorClass?: string | null;
  requestCount?: number;
  backoff?: DiagnosticsBackoff;
  rateLimit?: DiagnosticsRateLimit;
  circuit?: DiagnosticsCircuit;
  streams?: DiagnosticsStream[];
  [key: string]: unknown;
}

export interface IntegrationDocsTreeItem {
  id: string;
  file: string;
  title: string;
  description?: string;
  /** Optional audience tag (plan 34 §10.6): 'user' | 'dev' — routes the
   * reader; never gates access. */
  audience?: 'user' | 'dev';
  /** Landing override (plan 34 §10.4): at most one item per tree. */
  index?: boolean;
}

export interface IntegrationDocsTreeCategory {
  /** Closed vocabulary slug (plan 34 §10.1): overview | setup | usage |
   * reference | security | changelog | troubleshooting. */
  category: string;
  /** Optional display override; absent = title-cased slug or the i18n map. */
  title?: string;
  icon?: string;
  items: IntegrationDocsTreeItem[];
}

/** The extensionDocsTree form (plan 34 §10): version + categories,
 * optional i18n label map mirroring the manifest conventions. */
export interface IntegrationDocsTree {
  version: number;
  categories: IntegrationDocsTreeCategory[];
  i18n?: {
    defaultLocale: string;
    locales: Record<string, Record<string, string>>;
  };
}

export interface IntegrationDocumentation {
  markdown: string;
  tree?: IntegrationDocsTree;
}

// Per-integration notification preferences now live in notificationService
// (GET/PUT /notifications/preferences) — the unified kind-based contract.

export const integrationService = {
  getAvailable: async (): Promise<IntegrationManifest[]> => {
    const response = await api.get('/integrations/available');
    return response.data;
  },

  getActive: async (patientId: string): Promise<ActiveIntegration[]> => {
    const response = await api.get(`/integrations/active?patient_id=${patientId}`);
    return response.data;
  },

  getCatalog: async (patientId: string): Promise<CatalogPayload> => {
    const response = await api.get(`/integrations/catalog?patient_id=${encodeURIComponent(patientId)}`);
    return response.data;
  },

  getCatalogAsset: async (assetId: string): Promise<Blob> => {
    const response = await api.get(
      `/integrations/catalog/assets/${encodeURIComponent(assetId)}`,
      { responseType: 'blob' },
    );
    return response.data;
  },

  getConsent: async (domain: string): Promise<ConsentPayload> => {
    const response = await api.get(`/integrations/${domain}/consent`);
    return response.data;
  },

  recordConsent: async (domain: string, body: ConsentDecisionRequest): Promise<ConsentPayload> => {
    const response = await api.post(`/integrations/${domain}/consent`, body);
    return response.data;
  },

  pauseIntegration: async (integrationId: string, patientId?: string): Promise<InstanceLifecycleResult> => {
    const query = patientId ? `?patient_id=${encodeURIComponent(patientId)}` : '';
    const response = await api.post(`/integrations/instance/${integrationId}/pause${query}`);
    return response.data;
  },

  resumeIntegration: async (integrationId: string, patientId?: string): Promise<InstanceLifecycleResult> => {
    const query = patientId ? `?patient_id=${encodeURIComponent(patientId)}` : '';
    const response = await api.post(`/integrations/instance/${integrationId}/resume${query}`);
    return response.data;
  },

  getDiagnostics: async (integrationId: string, patientId: string): Promise<IntegrationDiagnostics> => {
    const response = await api.get(
      `/integrations/instance/${integrationId}/diagnostics?patient_id=${encodeURIComponent(patientId)}`,
    );
    return response.data;
  },

  getConfigFlow: async (domain: string): Promise<ConfigFlowSchema> => {
    const response = await api.get(`/integrations/${domain}/config-flow`);
    return response.data;
  },

  getDocumentation: async (domain: string, file?: string): Promise<IntegrationDocumentation> => {
    const url = file ? `/integrations/${domain}/documentation?file=${encodeURIComponent(file)}` : `/integrations/${domain}/documentation`;
    const response = await api.get(url);
    return response.data;
  },

  getDetails: async (integrationId: string, patientId: string): Promise<any> => {
    const response = await api.get(`/integrations/instance/${integrationId}/details?patient_id=${patientId}`);
    return response.data;
  },

  submitConfigFlow: async (domain: string, patientId: string, data: any, integrationId?: string): Promise<any> => {
    let url = `/integrations/${domain}/config-flow?patient_id=${patientId}`;
    if (integrationId) {
      url += `&integration_id=${integrationId}`;
    }
    const response = await api.post(url, data);
    return response.data;
  },

  syncIntegration: async (integrationId: string, patientId: string): Promise<any> => {
    const response = await api.post(`/integrations/instance/${integrationId}/sync?patient_id=${patientId}`);
    return response.data;
  },

  removeIntegration: async (integrationId: string, patientId: string): Promise<UninstallResult> => {
    const response = await api.delete(`/integrations/instance/${integrationId}?patient_id=${patientId}`);
    return response.data;
  },

  executeAction: async (
    integrationId: string,
    patientId: string,
    actionId: string,
    input?: Record<string, any>,
  ): Promise<any> => {
    // ``input`` is spread as kwargs into the provider's execute_custom_action.
    // Sent as the JSON body; omitted entirely when no input (backward compatible
    // with actions that take no arguments).
    const response = await api.post(
      `/integrations/instance/${integrationId}/action/${actionId}?patient_id=${patientId}`,
      input ?? {},
    );
    return response.data;
  },

  getDebugLogs: async (integrationId: string, patientId: string): Promise<any[]> => {
    const response = await api.get(`/integrations/instance/${integrationId}/debug-logs?patient_id=${patientId}`);
    return response.data;
  },

  toggleDebugMode: async (integrationId: string, patientId: string): Promise<any> => {
    const response = await api.post(`/integrations/instance/${integrationId}/toggle-debug?patient_id=${patientId}`);
    return response.data;
  },

  listSystemIntegrations: async (): Promise<SystemIntegrationRow[]> => {
    const response = await api.get('/admin/integrations');
    return response.data;
  },

  setSystemIntegrationEnabled: async (domain: string, enabled: boolean): Promise<void> => {
    await api.post(`/admin/integrations/${domain}/${enabled ? 'enable' : 'disable'}`);
  },

  oauthStart: async (domain: string, integrationId: string, patientId: string): Promise<{ authorize_url: string; state: string }> => {
    const response = await api.post(
      `/integrations/${domain}/oauth/start?integration_id=${integrationId}&patient_id=${patientId}`
    );
    return response.data;
  },
};
