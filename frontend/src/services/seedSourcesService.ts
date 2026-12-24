import api from '../api/axios';

/**
 * The seed source lane client (ADR 0056 — `/admin/seed-sources`).
 *
 * Every failure is a typed detail object `{"code": ..., "message": ...}`
 * (see `docs/dev/api.md` §`admin/seed-sources`); `seedApiError` extracts it for
 * the UI's error banners. All calls are server-enforced — this client only
 * shapes payloads and reads views.
 */

export type SeedSourceKind = 'default' | 'bundled' | 'file' | 'git' | 'registry';
export type SeedPackRole = 'catalog' | 'supplement' | 'overlay';
export type SeedSourceScope = 'system' | 'tenant';
export type SeedVersionStatus = 'pending' | 'approved' | 'rejected' | 'revoked';
export type SeedRunStatus = 'ok' | 'partial' | 'failed' | 'conflicted' | 'running';

export interface SeedRunSummary {
  run_id: string;
  mode: 'plan' | 'apply' | null;
  status: SeedRunStatus | null;
  started_at: string | null;
  stats: Record<string, number>;
}

export interface SeedSourceVersion {
  id: string;
  source_id: string;
  digest: string;
  commit_sha: string | null;
  etag: string | null;
  status: SeedVersionStatus;
  reason: string | null;
  approved_by: string | null;
  approved_at: string | null;
  contract_version: string | null;
  created_at: string;
  updated_at: string;
  pack_id: string | null;
  pack_version: string | null;
  pack_scope: string | null;
  pack_priority: number | null;
  pack_role?: SeedPackRole | null;
  /** The licence the pack declares (shown for an operator import). */
  pack_license?: string | null;
  pack_files: number | null;
  pack_notices?: Array<Record<string, unknown>>;
  is_current: boolean;
  latest_run: SeedRunSummary | null;
}

export interface SeedSource {
  id: string;
  tenant_id: string | null;
  kind: SeedSourceKind;
  uri: string | null;
  ref_spec: string | null;
  subpath: string | null;
  priority: number;
  scope: SeedSourceScope;
  enabled: boolean;
  /** Terminal retired state (distinct from a temporary disable). */
  retired?: boolean;
  /** SYSTEM_ADMIN-only waiver of the public pack-licence allowlist. */
  operator_import: boolean;
  auth_secret_ref: string | null;
  current_version_id: string | null;
  last_check_at: string | null;
  last_error: string | null;
  created_at: string | null;
  updated_at: string | null;
  versions: SeedSourceVersion[];
  /** The image-baked default is *available* before any DB row exists. */
  synthetic?: boolean;
  available?: boolean;
  /** True for a tile synthesised from the app-shipped official snapshot. */
  snapshot?: boolean;
  /** True when the snapshot predates the first published tag (kept optional). */
  provisional?: boolean;
  /** False for a snapshot tile — it is discovery-only, install reads the bundle. */
  installable?: boolean;
  install_endpoint?: string | null;
  pack_id?: string | null;
  pack_version?: string | null;
  pack_role?: SeedPackRole | null;
  digest?: string | null;
  notices?: Array<Record<string, unknown>>;
  third_party?: Array<Record<string, unknown>>;
  /** Present on the installed `default` source when the baked pack moved. */
  update_available?: {
    from: string | null;
    to: string | null;
    digest: string;
  } | null;
  /** True when this source's applied version trails the shipped baseline. */
  behind_baseline?: boolean;
  /** Why it trails: a newer version, or the same version with a new digest. */
  behind_baseline_reason?: 'newer_version' | 'same_version_digest_change' | null;
}

/** One pack as published in a repository index (the snapshot/discovery shape). */
export interface SeedUpdatePack {
  id: string;
  path: string;
  manifest: string;
  itemTypes: string[];
  license: string;
  role?: SeedPackRole;
  version: string;
  digest: string;
}

/** One discovered release tag (index read at that tag). */
export interface SeedUpdateCandidate {
  tag: string;
  commit: string;
  version: string | null;
  pack_id: string | null;
  pack_path: string | null;
  digest: string;
  published_digest: string;
  role: SeedPackRole;
  same_version: boolean;
  digest_changed: boolean;
}

export interface SeedUpdateCheck {
  source_id: string;
  uri: string;
  current_ref: string | null;
  current_version: string | null;
  current_digest: string | null;
  baseline: {
    id?: string | null;
    version?: string | null;
    digest?: string | null;
    tag?: string | null;
    commit?: string | null;
    provisional?: boolean;
  } | null;
  behind_baseline: boolean;
  behind_baseline_reason: 'newer_version' | 'same_version_digest_change' | null;
  digest_drift: boolean;
  candidates: SeedUpdateCandidate[];
  errors: Array<{ tag: string; code: string; message: string }>;
  truncated: boolean;
}

export interface CatalogStatus {
  empty: boolean;
  catalogs: Array<{
    source_id: string;
    pack_id: string | null;
    pack_version: string | null;
    role: SeedPackRole;
    digest: string;
  }>;
}

export interface SeedPlanEntry {
  stage: string;
  entity_type: string | null;
  seed_key: string | null;
  entity_id: string | null;
  action: 'create' | 'update' | 'noop' | 'skip' | 'conflict' | 'retire';
  content_hash: string | null;
  update_available: boolean;
  conflict: Record<string, unknown> | null;
  warnings: string[];
}

export interface SeedPlanDoc {
  pack: { id: string; version: string; digest: string; scope: string; priority: number };
  source: { id: string; kind: string };
  stages: Record<string, SeedPlanEntry[]>;
  retire: Array<Record<string, unknown>>;
  warnings: string[];
  errors: string[];
  summary: {
    create: number;
    update: number;
    noop: number;
    skip: number;
    conflict: number;
    retire: number;
    warnings: number;
    errors: number;
  };
}

export interface SeedRunItem {
  id: string;
  run_id: string;
  entity_type: string;
  entity_id: string | null;
  seed_key: string | null;
  action: string;
  content_hash: string | null;
  conflict: Record<string, unknown>;
}

export interface SeedRun {
  id: string;
  source_version_id: string;
  mode: 'plan' | 'apply' | null;
  status: SeedRunStatus | null;
  error: string | null;
  stats: Record<string, number>;
  plan: SeedPlanDoc | Record<string, never>;
  started_at: string | null;
  finished_at: string | null;
  digest?: string | null;
  items?: SeedRunItem[];
}

export interface ApplyOutcome {
  mode: 'apply';
  runs: Record<string, string>;
  statuses: Record<string, SeedRunStatus | null>;
  stats: Record<string, unknown>;
}

/** The preview half of the default-catalog door: version registered, plan computed,
 * nothing approved or applied. */
export interface InstallDefaultPreview {
  status: 'preview';
  sync: Record<string, unknown>;
  version: SeedSourceVersion;
  source: SeedSource;
  plan: SeedPlanDoc;
}

/** The install half: the existing sync → approve → apply result. */
export interface InstallDefaultInstalled {
  status: 'installed';
  sync: Record<string, unknown>;
  version_id: string;
  digest: string;
  runs: Record<string, string>;
  statuses: Record<string, SeedRunStatus | null>;
  stats: Record<string, unknown>;
  source: SeedSource;
}

export interface InstallDefaultOptions {
  apply?: boolean;
  versionId?: string;
  digest?: string;
}

export interface CreateSourcePayload {
  kind: Exclude<SeedSourceKind, 'bundled'>;
  priority: number;
  scope?: SeedSourceScope;
  uri?: string | null;
  ref_spec?: string | null;
  subpath?: string | null;
  auth_secret_ref?: string | null;
  tenant_id?: string | null;
  operator_import?: boolean;
}

/** The typed `{code, message}` detail the lane always returns. */
export function seedApiError(err: unknown): { code: string; message: string } | null {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (
    detail &&
    typeof detail === 'object' &&
    typeof (detail as { code?: unknown }).code === 'string' &&
    typeof (detail as { message?: unknown }).message === 'string'
  ) {
    return { code: (detail as { code: string }).code, message: (detail as { message: string }).message };
  }
  return null;
}

export async function listSeedSources(): Promise<SeedSource[]> {
  const { data } = await api.get<SeedSource[]>('/admin/seed-sources');
  return data;
}

export async function createSeedSource(payload: CreateSourcePayload): Promise<SeedSource> {
  const { data } = await api.post<SeedSource>('/admin/seed-sources', payload);
  return data;
}

/** The synthesised available default catalog + catalog-empty banner data. */
export async function getCatalogStatus(): Promise<CatalogStatus> {
  const { data } = await api.get<CatalogStatus>('/admin/catalogs/status');
  return data;
}

/**
 * Prepare or install the image-baked default catalog. With `apply: false`
 * (what the UI does first) the version is registered and planned but nothing
 * is approved or applied; the returned `version`/`digest` are then sent back
 * with `apply: true` to install that exact pack. A bodyless call defaults to
 * the one-shot install (CLI/back-compat). SYSTEM_ADMIN only; an absent baked
 * bundle is a typed `PACK_NOT_FOUND` (handled via `seedApiError`).
 */
export async function installDefaultCatalog(
  options?: InstallDefaultOptions,
): Promise<InstallDefaultPreview | InstallDefaultInstalled> {
  const { data } = await api.post('/admin/seed-sources/install-default', {
    apply: options?.apply ?? true,
    version_id: options?.versionId ?? null,
    digest: options?.digest ?? null,
  });
  return data;
}

export async function syncSeedSource(sourceId: string): Promise<Record<string, unknown>> {
  const { data } = await api.post(`/admin/seed-sources/${sourceId}/sync`);
  return data;
}

/**
 * Discover newer official tags for a git source (SYSTEM_ADMIN only).
 * Fetches each candidate tag's index — never a pack, never at boot.
 */
export async function checkSeedSourceUpdates(sourceId: string): Promise<SeedUpdateCheck> {
  const { data } = await api.post<SeedUpdateCheck>(`/admin/seed-sources/${sourceId}/check-updates`);
  return data;
}

/** Pin a discovered tag/digest; the normal sync registers a pending version. */
export async function pinSeedSource(
  sourceId: string,
  payload: { ref: string; digest?: string | null; pack_id?: string | null },
): Promise<{
  source: SeedSource;
  sync: Record<string, unknown>;
  version: SeedSourceVersion | null;
  digest: string;
  commit: string;
}> {
  const { data } = await api.post(`/admin/seed-sources/${sourceId}/pin`, payload);
  return data;
}

export async function uploadSeedPack(
  sourceId: string,
  file: File,
  meta: { packId?: string; version?: string; license?: string } = {},
): Promise<SeedSourceVersion> {
  const form = new FormData();
  form.append('file', file);
  if (meta.packId) form.append('pack_id', meta.packId);
  if (meta.version) form.append('version', meta.version);
  if (meta.license) form.append('license', meta.license);
  const { data } = await api.post<SeedSourceVersion>(`/admin/seed-sources/${sourceId}/upload`, form);
  return data;
}

export async function listSeedVersions(sourceId: string): Promise<SeedSourceVersion[]> {
  const { data } = await api.get<SeedSourceVersion[]>(`/admin/seed-sources/${sourceId}/versions`);
  return data;
}

export async function approveSeedVersion(versionId: string): Promise<SeedSourceVersion> {
  const { data } = await api.post(`/admin/seed-sources/versions/${versionId}/approve`);
  return data;
}

export async function rejectSeedVersion(versionId: string, reason?: string): Promise<SeedSourceVersion> {
  const { data } = await api.post(`/admin/seed-sources/versions/${versionId}/reject`, {
    reason: reason ?? null,
  });
  return data;
}

export async function revokeSeedVersion(versionId: string): Promise<Record<string, unknown>> {
  const { data } = await api.post(`/admin/seed-sources/versions/${versionId}/revoke`);
  return data;
}

export async function planSeedVersion(versionId: string): Promise<SeedPlanDoc> {
  const { data } = await api.get<SeedPlanDoc>(`/admin/seed-sources/versions/${versionId}/plan`);
  return data;
}

export async function applySeedVersion(
  versionId: string,
  apply: boolean,
): Promise<{ mode: 'plan'; plan: SeedPlanDoc } | ApplyOutcome> {
  const { data } = await api.post(`/admin/seed-sources/versions/${versionId}/apply`, {
    apply,
  });
  return data;
}

export async function adoptSeedUpdates(
  sourceId: string,
  seedKey?: string,
): Promise<Record<string, unknown>> {
  const { data } = await api.post(`/admin/seed-sources/${sourceId}/adopt`, {
    seed_key: seedKey ?? null,
  });
  return data;
}

export async function setSeedSourceEnabled(sourceId: string, enabled: boolean): Promise<SeedSource> {
  const { data } = await api.post(`/admin/seed-sources/${sourceId}/${enabled ? 'enable' : 'disable'}`);
  return data;
}

export async function retireSeedSource(sourceId: string): Promise<Record<string, unknown>> {
  const { data } = await api.post(`/admin/seed-sources/${sourceId}/retire`);
  return data;
}

export async function listSeedRuns(sourceId: string, limit = 25): Promise<SeedRun[]> {
  const { data } = await api.get<SeedRun[]>(`/admin/seed-sources/${sourceId}/runs`, {
    params: { limit },
  });
  return data;
}

export async function getSeedRun(sourceId: string, runId: string): Promise<SeedRun> {
  const { data } = await api.get<SeedRun>(`/admin/seed-sources/${sourceId}/runs/${runId}`);
  return data;
}
