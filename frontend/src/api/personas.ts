/**
 * Typed persona API client (plan 87c §4.8.1/§4.9, T4).
 * Media asset references (`asset_id`/`url`) complement portable data URLs.
 *
 * The switcher is presentational (the library `persona-switcher`); this module
 * is the app-side contract: typed bootstrap/list/switch/default calls and the
 * typed error codes the switch endpoint answers with. No persona prompt text
 * is cached or persisted here — the list lives in component state only.
 */
import api from './axios';

export type PersonaScope = 'user' | 'tenant' | 'system';
export type PersonaStatus = 'draft' | 'published' | 'archived';
export type ToolRuleMode = 'inherit' | 'allow' | 'deny';

export interface PersonaToolRule {
  tool_key: string;
  mode: ToolRuleMode;
}

export interface PersonaVersion {
  id: string;
  version: number;
  default_locale: string;
  prompt_template: string;
  template_engine: string;
  response_language: string;
  language_notes: string;
  variables_schema: Record<string, unknown>;
  generation_config: Record<string, unknown>;
  content_hash: string;
  published_at: string | null;
  created_at: string | null;
  tool_rules: PersonaToolRule[];
  skill_defaults: PersonaSkill[];
}

/** One visible, published skill-pack version the editor can pin. */
export interface SkillCatalogVersion {
  id: string;
  version: number;
  activation: string;
  capabilities: string[];
  instructions_template: string;
}

export interface SkillCatalogEntry {
  id: string;
  key: string;
  name: string;
  description: string;
  scope: PersonaScope;
  status: PersonaStatus;
  version: SkillCatalogVersion;
  current: boolean;
}

export interface PersonaAvatar {
  data_url?: string;
  asset_id?: string;
  url?: string;
}

export interface PersonaTag {
  label: string;
  icon?: string | null;
  image_url?: string | null;
  asset_id?: string;
  url?: string;
}

export interface PersonaTagInput {
  label: string;
  icon?: string;
  image_url?: string;
  asset_id?: string;
  url?: string;
}

export interface PersonaMediaAsset {
  asset_id: string;
  kind: 'avatar' | 'tag';
  url: string;
  thumb_url: string;
  width: number;
  height: number;
  bytes: number;
  content_type: string;
  sha256: string;
}

export interface Persona {
  id: string;
  key: string;
  seed_key: string | null;
  scope: PersonaScope;
  tenant_id: string | null;
  user_id: string | null;
  name: string;
  description: string;
  icon: string;
  accent: string;
  avatar: PersonaAvatar | null;
  tags: PersonaTag[];
  default_locale: string;
  status: PersonaStatus;
  copyable: boolean;
  forked_from_id: string | null;
  created_by?: string | null;
  source_description?: string | null;
  current_version_id: string | null;
  has_draft: boolean;
  draft_revision: number | null;
  draft_hash: string | null;
  created_at: string | null;
  updated_at: string | null;
  current_version: PersonaVersion | null;
  /** List/bootstrap omitted heavy media to stay under the media budget. */
  media_omitted?: boolean;
}

export interface PersonaDefault {
  scope: string;
  persona_id: string | null;
  locked: boolean;
}

export interface PersonaTool {
  tool_key: string;
  name: string;
  description: string;
  category: string;
  risk_class: string;
  persona_selectable: boolean;
  always_on: boolean;
  available: boolean;
  locked: boolean;
  locked_decision: string | null;
}

export interface PersonaLocale {
  id: string;
  locale: string;
  revision: number;
  name: string;
  description: string;
  language_notes: string;
  status: string;
  source: string;
  source_hash: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  content_hash: string;
}

export interface PersonaSkill {
  skill_key: string;
  activation: 'always' | 'off' | string;
  variables: Record<string, unknown>;
  priority: number;
  skill_version_id: string | null;
}

export interface PersonaToolsResponse {
  tools: PersonaTool[];
  rules: PersonaToolRule[];
  unavailable_tools: string[];
}

export interface PersonaPreview {
  rendered: string;
  language_notes: string;
  token_estimate: number;
  unknown_variables: string[];
}

export interface PersonaDiff {
  from_version: PersonaVersion | null;
  to_version: PersonaVersion;
  changed: string[];
  from_hash: string | null;
  to_hash: string;
}

export interface ToolPolicyRule {
  tool_key: string;
  decision: 'allow' | 'deny';
  locked: boolean;
  config_profile_id: string | null;
}

export interface ToolPolicy {
  scope: string;
  allowlist_mode: 'open' | 'closed' | string;
  rules: ToolPolicyRule[];
}

export interface PersonaLocaleInput {
  locale: string;
  name: string;
  description: string;
  language_notes: string;
  /** Server-owned provenance; clients may only declare generated rows. */
  source?: 'machine';
}

export interface PersonaSkillInput {
  skill_key: string;
  activation: 'always' | 'off';
  variables: Record<string, unknown>;
  priority: number;
  skill_version_id: string | null;
}

/**
 * Create/update write shape. `template_engine` is deliberately absent: the
 * server assigns `restricted` on create (the default) and `PersonaUpdate`
 * rejects unknown/mismatched payload drift on PATCH (plan 247 §1/§2).
 */
export interface PersonaWritePayload {
  name: string;
  description: string;
  icon: string;
  accent: string;
  avatar?: PersonaAvatar | null;
  tags?: PersonaTagInput[];
  prompt_template: string;
  default_locale: string;
  response_language: string;
  language_notes: string;
  tool_rules?: Record<string, ToolRuleMode>;
  skill_defaults?: PersonaSkillInput[];
  locale_variants?: PersonaLocaleInput[];
  generation_config?: Record<string, unknown>;
  phi_attestation?: boolean;
  expected_draft_revision?: number;
}

/** Create-only payload; the engine may be sent explicitly but stays server-assigned. */
export interface PersonaCreatePayload extends Omit<PersonaWritePayload, 'expected_draft_revision'> {
  template_engine?: 'restricted';
}

export interface PersonaBootstrap {
  enabled: boolean;
  localize_available?: boolean;
  localize_disabled_reason?: 'disabled' | 'unassigned' | null;
  personas: Persona[];
  default: PersonaDefault | null;
  pinned: PersonaDefault | null;
  pinned_persona_id?: string | null;
  pinned_status?: string | null;
  pinned_unavailable?: boolean;
  pinned_locale: string | null;
  tool_catalog: PersonaTool[];
  unavailable_tools: string[];
}

export interface SessionPersonaSwitch {
  session_id: string;
  persona_id: string;
  persona_locale: string | null;
  persona: Persona;
}

/**
 * The switch endpoint's closed error vocabulary (plan 87c §4.8.4):
 * `409 pending_hitl|persona_unavailable|persona_forbidden`, `404 persona`,
 * `403 default_locked`.
 */
export type PersonaErrorCode =
  | 'pending_hitl'
  | 'persona_unavailable'
  | 'persona_forbidden'
  | 'default_locked'
  | 'duplicate_name'
  | 'phi_detected'
  | 'phi_attestation_required'
  | 'step_up_required'
  | 'draft_conflict'
  | 'diff_changed'
  | 'name_invalid'
  | 'persona_unavailable'
  | 'switched_admin_read_only'
  | 'media_too_large'
  | 'media_upload_disabled'
  | 'media_disabled'
  | 'media_asset_not_found'
  | 'media_asset_kind_mismatch'
  | 'media_aggregate_too_large'
  | 'media_kind_invalid'
  | 'media_storage_unavailable'
  | 'avatar_invalid'
  | 'avatar_too_large'
  | 'avatar_type_mismatch'
  | 'tag_invalid'
  | 'tag_image_invalid'
  | 'tag_image_too_large'
  | 'tag_image_type_mismatch'
  | 'localize_disabled'
  | 'localize_unassigned'
  | 'localize_rate_limited'
  | 'localize_budget_exceeded'
  | 'localize_in_progress'
  | 'localize_provider_error'
  | 'localize_invalid_output'
  | 'localize_invalid_request'
  | 'locale_invalid'
  | 'locale_unsupported'
  | 'locale_duplicate';

/** 5 MiB raw upload cap shared with the server media route. */
export const PERSONA_MEDIA_RAW_MAX_BYTES = 5 * 1024 * 1024;

/** Typed local upload rejection (for pre-checks before axios runs). */
export class PersonaMediaUploadError extends Error {
  code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = 'PersonaMediaUploadError';
    this.code = code;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object';
}

/** The typed machine code carried by a persona error body, or null. */
export function personaErrorCode(error: unknown): string | null {
  const response = (error as { response?: { data?: unknown } })?.response;
  if (!isRecord(response?.data)) return null;
  const detail = response.data.detail;
  if (isRecord(detail) && typeof detail.code === 'string') return detail.code;
  return null;
}

export function personaErrorStatus(error: unknown): number | null {
  const status = (error as { response?: { status?: unknown } })?.response?.status;
  return typeof status === 'number' ? status : null;
}

/** Stable media upload failure code from a typed detail body or local guard. */
export function personaMediaErrorCode(error: unknown): string | null {
  if (error instanceof PersonaMediaUploadError) return error.code;
  const detail = personaErrorDetail(error);
  if (detail?.code) return detail.code;
  const direct = (error as { code?: unknown })?.code;
  return typeof direct === 'string' && direct !== 'ERR_NETWORK' ? direct : null;
}

const MEDIA_FALLBACK_503_CODES = new Set([
  'media_upload_disabled',
  'media_disabled',
  'media_storage_unavailable',
]);

/**
 * Only an explicitly unavailable/disabled endpoint or a network offline
 * condition may fall back to the client data-URL encode path. Validation,
 * auth, rate-limit and other server errors surface as typed errors.
 */
export function isPersonaMediaFallbackError(error: unknown): boolean {
  if (error instanceof PersonaMediaUploadError) return false;
  const status = personaErrorStatus(error);
  if (status === 0) return true;
  if (status === 404 || status === 405 || status === 501) return true;
  const code = personaMediaErrorCode(error);
  if (status === 503 && code && MEDIA_FALLBACK_503_CODES.has(code)) return true;
  if (status === null) {
    const rawCode = (error as { code?: unknown })?.code;
    if (
      typeof rawCode === 'string' &&
      ['ERR_NETWORK', 'ECONNABORTED', 'ETIMEDOUT'].includes(rawCode)
    ) {
      return true;
    }
    return !(error as { response?: unknown })?.response;
  }
  return false;
}

export async function getPersonaBootstrap(sessionId?: string | null): Promise<PersonaBootstrap> {
  const response = await api.get<PersonaBootstrap>('/personas/bootstrap', {
    params: sessionId ? { session_id: sessionId } : undefined,
  });
  return response.data;
}

export async function listPersonas(): Promise<Persona[]> {
  const response = await api.get<Persona[]>('/personas');
  return response.data;
}

export interface PersonaMediaUploadOptions {
  signal?: AbortSignal;
  onProgress?: (percent: number | null) => void;
  /** Raw-byte cap override for tests; production always uses 5 MiB. */
  maxBytes?: number;
}

/**
 * Upload a persona avatar or tag logo to the tenant-scoped media route.
 * Sends multipart `file` with the query `kind`; the server validates,
 * re-encodes, strips metadata and returns the content-addressed asset refs.
 */
export async function uploadPersonaMedia(
  kind: 'avatar' | 'tag',
  file: File,
  options: PersonaMediaUploadOptions = {},
): Promise<PersonaMediaAsset> {
  const cap = options.maxBytes ?? PERSONA_MEDIA_RAW_MAX_BYTES;
  if (file.size > cap) {
    throw new PersonaMediaUploadError(
      'media_too_large',
      'Image upload exceeds the 5 MiB raw limit.',
    );
  }
  const form = new FormData();
  form.append('file', file, file.name);
  const response = await api.post<PersonaMediaAsset>('/personas/media', form, {
    params: { kind },
    signal: options.signal,
    onUploadProgress: (event) => {
      if (!options.onProgress) return;
      if (typeof event.total === 'number' && event.total > 0) {
        options.onProgress(Math.round((event.loaded / event.total) * 100));
      } else if (typeof event.progress === 'number') {
        options.onProgress(Math.round(event.progress * 100));
      } else {
        options.onProgress(null);
      }
    },
  });
  options.onProgress?.(100);
  return response.data;
}

export async function switchSessionPersona(
  sessionId: string,
  payload: { persona_id: string; locale?: string },
): Promise<SessionPersonaSwitch> {
  const response = await api.post<SessionPersonaSwitch>(
    `/chat/sessions/${sessionId}/persona`,
    payload,
  );
  return response.data;
}

export async function setPersonaDefault(personaId: string): Promise<PersonaDefault> {
  const response = await api.put<PersonaDefault>('/personas/default', {
    persona_id: personaId,
  });
  return response.data;
}

/** The typed machine detail carried by a persona error body, or null. */
export interface PersonaErrorDetail {
  code: string;
  message: string;
  fields: Array<Record<string, unknown>>;
}

export function personaErrorDetail(error: unknown): PersonaErrorDetail | null {
  const response = (error as { response?: { data?: unknown } })?.response;
  if (!isRecord(response?.data)) return null;
  const detail = response.data.detail;
  if (!isRecord(detail) || typeof detail.code !== 'string') return null;
  return {
    code: detail.code,
    message: typeof detail.message === 'string' ? detail.message : '',
    fields: Array.isArray(detail.fields)
      ? detail.fields.filter(isRecord)
      : [],
  };
}

/**
 * Base path for the persona surface. The `user` scope is the public
 * `/personas` router; tenant/system editing lives on the two admin routers
 * (plan 87c §4.8.1). The scope is derived from the surface, never from a
 * client-supplied owner.
 */
const ADMIN_BASE = {
  tenant: '/admin/personas',
  system: '/admin/system/personas',
} as const;

function baseFor(scope: PersonaScope): string {
  return scope === 'user' ? '/personas' : ADMIN_BASE[scope];
}

export async function listAdminPersonas(scope: 'tenant' | 'system'): Promise<Persona[]> {
  const response = await api.get<Persona[]>(baseFor(scope));
  return response.data;
}

export async function getPersonaForScope(
  scope: PersonaScope,
  personaId: string,
): Promise<Persona> {
  const response = await api.get<Persona>(`${baseFor(scope)}/${personaId}`);
  return response.data;
}

export async function createPersonaForScope(
  scope: PersonaScope,
  payload: PersonaCreatePayload,
): Promise<Persona> {
  const response = await api.post<Persona>(baseFor(scope), payload);
  return response.data;
}

export async function updatePersonaForScope(
  scope: PersonaScope,
  personaId: string,
  payload: PersonaWritePayload,
): Promise<Persona> {
  const response = await api.patch<Persona>(`${baseFor(scope)}/${personaId}`, payload);
  return response.data;
}

export async function deletePersonaForScope(
  scope: PersonaScope,
  personaId: string,
): Promise<void> {
  await api.delete(`${baseFor(scope)}/${personaId}`);
}

export async function duplicatePersona(
  personaId: string,
  name?: string,
): Promise<Persona> {
  const response = await api.post<Persona>(
    `/personas/${personaId}/duplicate`,
    name ? { name } : {},
  );
  return response.data;
}

/** Duplicate an org persona within its own scope (tenant/system admin). */
export async function duplicatePersonaForScope(
  scope: PersonaScope,
  personaId: string,
  name?: string,
): Promise<Persona> {
  const response = await api.post<Persona>(
    `${baseFor(scope)}/${personaId}/duplicate`,
    name ? { name } : {},
  );
  return response.data;
}

export async function getPersonaLocales(personaId: string): Promise<PersonaLocale[]> {
  const response = await api.get<PersonaLocale[]>(`/personas/${personaId}/locales`);
  return response.data;
}

/** Locales for a specific (draft) version on the active scope's surface. */
export async function getPersonaLocalesForScope(
  scope: PersonaScope,
  personaId: string,
  versionId?: string | null,
): Promise<PersonaLocale[]> {
  const response = await api.get<PersonaLocale[]>(`${baseFor(scope)}/${personaId}/locales`, {
    params: versionId ? { version_id: versionId } : undefined,
  });
  return response.data;
}

export async function putPersonaLocales(
  personaId: string,
  locales: PersonaLocaleInput[],
): Promise<PersonaLocale[]> {
  const response = await api.put<PersonaLocale[]>(`/personas/${personaId}/locales`, {
    locales,
  });
  return response.data;
}

export async function getPersonaTools(personaId: string): Promise<PersonaToolsResponse> {
  const response = await api.get<PersonaToolsResponse>(`/personas/${personaId}/tools`);
  return response.data;
}

export async function listPersonaTools(): Promise<PersonaToolsResponse> {
  const response = await api.get<PersonaToolsResponse>('/personas/tools');
  return response.data;
}

/** Visible, published skill packs the persona editor can pin. */
export async function listSkillCatalog(): Promise<SkillCatalogEntry[]> {
  const response = await api.get<SkillCatalogEntry[]>('/personas/skills/catalog');
  return response.data;
}

export async function putPersonaTools(
  personaId: string,
  toolRules: Record<string, ToolRuleMode>,
): Promise<PersonaToolsResponse> {
  const response = await api.put<PersonaToolsResponse>(`/personas/${personaId}/tools`, {
    tool_rules: toolRules,
  });
  return response.data;
}

export interface PersonaLocalizeSource {
  name: string;
  description: string;
  language_notes: string;
}

export interface PersonaLocalizeRequest {
  source_locale: string;
  source: PersonaLocalizeSource;
  target_locales: string[];
  phi_attestation?: boolean;
  persona_id?: string;
}

export interface PersonaLocalizedLocale {
  locale: string;
  name: string;
  description: string;
  language_notes: string;
  source: 'machine';
  warnings?: string[];
}

export interface PersonaLocalizeResponse {
  localizations: PersonaLocalizedLocale[];
}

/**
 * Stateless AI metadata localization (ADR-0087). No persona/locale/version
 * state is persisted; callers apply the returned rows to their local draft.
 */
export async function localizePersona(
  scope: PersonaScope,
  payload: PersonaLocalizeRequest,
): Promise<PersonaLocalizeResponse> {
  const response = await api.post<PersonaLocalizeResponse>(
    `${baseFor(scope)}/localize`,
    payload,
  );
  return response.data;
}

export async function getPersonaToolsForScope(
  scope: PersonaScope,
  personaId: string,
): Promise<PersonaToolsResponse> {
  const response = await api.get<PersonaToolsResponse>(`${baseFor(scope)}/${personaId}/tools`);
  return response.data;
}

export async function getPersonaSkills(personaId: string): Promise<PersonaSkill[]> {
  const response = await api.get<PersonaSkill[]>(`/personas/${personaId}/skills`);
  return response.data;
}

export async function putPersonaSkills(
  personaId: string,
  skills: PersonaSkillInput[],
): Promise<PersonaSkill[]> {
  const response = await api.put<PersonaSkill[]>(`/personas/${personaId}/skills`, {
    skills,
  });
  return response.data;
}

export async function previewPersona(
  personaId: string,
  locale?: string,
): Promise<PersonaPreview> {
  const response = await api.post<PersonaPreview>(`/personas/${personaId}/preview`, {
    locale,
    values: {},
  });
  return response.data;
}

export async function publishPersona(
  scope: 'tenant' | 'system',
  personaId: string,
  expectedHash?: string,
  changeNote?: string,
  expectedRevision?: number | null,
): Promise<PersonaVersion> {
  const response = await api.post<PersonaVersion>(
    `${baseFor(scope)}/${personaId}/publish`,
    {
      expected_hash: expectedHash,
      ...(expectedRevision !== undefined && expectedRevision !== null
        ? { expected_revision: expectedRevision }
        : {}),
      ...(changeNote ? { change_note: changeNote } : {}),
    },
  );
  return response.data;
}

/** Discard the staged admin draft and revert to published values. */
export async function discardPersonaDraft(
  scope: 'tenant' | 'system',
  personaId: string,
): Promise<Persona> {
  const response = await api.delete<Persona>(`${baseFor(scope)}/${personaId}/draft`);
  return response.data;
}

/** Record a server-controlled review transition on a staged locale. */
export async function reviewPersonaLocale(
  scope: 'tenant' | 'system',
  personaId: string,
  locale: string,
  reviewed = true,
): Promise<PersonaLocale> {
  const response = await api.post<PersonaLocale>(
    `${baseFor(scope)}/${personaId}/locales/${encodeURIComponent(locale)}/review`,
    { reviewed },
  );
  return response.data;
}

export async function archivePersona(
  scope: 'tenant' | 'system',
  personaId: string,
): Promise<Persona> {
  const response = await api.post<Persona>(`${baseFor(scope)}/${personaId}/archive`);
  return response.data;
}

export async function listPersonaVersions(
  scope: 'tenant' | 'system',
  personaId: string,
): Promise<PersonaVersion[]> {
  const response = await api.get<PersonaVersion[]>(
    `${baseFor(scope)}/${personaId}/versions`,
  );
  return response.data;
}

export async function diffPersona(
  scope: 'tenant' | 'system',
  personaId: string,
  options?: { fromVersion?: string | null; toVersion?: string | null },
): Promise<PersonaDiff> {
  const response = await api.get<PersonaDiff>(`${baseFor(scope)}/${personaId}/diff`, {
    params: {
      ...(options?.fromVersion ? { from_version: options.fromVersion } : {}),
      ...(options?.toVersion ? { to_version: options.toVersion } : {}),
    },
  });
  return response.data;
}

export async function restorePersonaVersion(
  scope: 'tenant' | 'system',
  personaId: string,
  versionId: string,
): Promise<PersonaVersion> {
  const response = await api.post<PersonaVersion>(
    `${baseFor(scope)}/${personaId}/restore`,
    { version_id: versionId },
  );
  return response.data;
}

export async function getAdminDefault(
  scope: 'tenant' | 'system',
  options?: { skipAuthzToast?: boolean },
): Promise<PersonaDefault> {
  const response = await api.get<PersonaDefault>(`${baseFor(scope)}/default`, {
    skipAuthzToast: options?.skipAuthzToast,
  } as never);
  return response.data;
}

export async function setAdminDefault(
  scope: 'tenant' | 'system',
  personaId: string,
): Promise<PersonaDefault> {
  const response = await api.put<PersonaDefault>(`${baseFor(scope)}/default`, {
    persona_id: personaId,
  });
  return response.data;
}

export async function setAdminDefaultLock(
  scope: 'tenant' | 'system',
  locked: boolean,
  personaId?: string,
): Promise<PersonaDefault> {
  const response = await api.post<PersonaDefault>(`${baseFor(scope)}/default/lock`, {
    locked,
    persona_id: personaId,
  });
  return response.data;
}

export async function getToolPolicy(scope: 'tenant' | 'system'): Promise<ToolPolicy> {
  const response = await api.get<ToolPolicy>(`${baseFor(scope)}/tool-policy`);
  return response.data;
}

export async function putToolPolicy(
  scope: 'tenant' | 'system',
  payload: { allowlist_mode: 'open' | 'closed'; rules: ToolPolicyRule[] },
): Promise<ToolPolicy> {
  const response = await api.put<ToolPolicy>(`${baseFor(scope)}/tool-policy`, payload);
  return response.data;
}
