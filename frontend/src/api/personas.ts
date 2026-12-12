/**
 * Typed persona API client (plan 87c §4.8.1/§4.9, T4).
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
  status: PersonaStatus;
  copyable: boolean;
  forked_from_id: string | null;
  current_version_id: string | null;
  created_at: string | null;
  updated_at: string | null;
  current_version: PersonaVersion | null;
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

export interface PersonaBootstrap {
  enabled: boolean;
  personas: Persona[];
  default: PersonaDefault | null;
  pinned: PersonaDefault | null;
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
  | 'step_up_required';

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

export async function switchSessionPersona(
  sessionId: string,
  payload: { persona_id: string; locale?: string },
): Promise<SessionPersonaSwitch> {
  const response = await api.post<SessionPersonaSwitch>(
    `/ai-assistance/sessions/${sessionId}/persona`,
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
