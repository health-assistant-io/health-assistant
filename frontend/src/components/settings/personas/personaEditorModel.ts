import type { TFunction } from 'i18next';
import {
  BookOpen,
  Briefcase,
  Compass,
  Focus,
  GraduationCap,
  HeartPulse,
  MessageCircle,
  Search,
  Sparkles,
  WandSparkles,
  type LucideIcon,
} from 'lucide-react';

import type {
  Persona,
  PersonaLocale,
  PersonaScope,
  PersonaSkill,
  PersonaTagInput,
  PersonaTool,
  PersonaWritePayload,
  ToolRuleMode,
} from '../../../api/personas';
import { SHIPPED_LOCALES } from '../../../lib/locales';
import {
  avatarContractFromDraft,
  avatarDraftFieldsFromContract,
  fromLibraryTag,
  tagInputFromContract,
  toLibraryTag,
  type LibraryPersonaTag,
  type PersonaAvatarAssetRef,
} from '../../../lib/personaMedia';
import type { ToolAccessItem } from './personaUi';

export { fromLibraryTag, toLibraryTag };
export type { LibraryPersonaTag, PersonaAvatarAssetRef };

export const PERSONA_NAME_MAX = 40;
export const PERSONA_DESCRIPTION_MAX = 120;
export const PERSONA_NOTES_MAX = 500;
export const PROMPT_SOFT_MAX = 4000;
export const PROMPT_HARD_MAX = 8192;
export const PERSONA_LOCALE_NAME_MAX = 40;
export const PERSONA_LOCALE_DESCRIPTION_MAX = 120;
export const PERSONA_LOCALE_NOTES_MAX = 500;
export const PERSONA_MAX_TAGS = 8;

/** Contract icon vocabulary (backend `PersonaIcon` literal). */
export const PERSONA_ICON_OPTIONS: Array<{
  key: string;
  icon: LucideIcon;
  labelKey: string;
  fallback: string;
}> = [
  { key: 'sparkles', icon: Sparkles, labelKey: 'persona_editor.icon_sparkles', fallback: 'Sparkles' },
  { key: 'compass', icon: Compass, labelKey: 'persona_editor.icon_compass', fallback: 'Compass' },
  { key: 'briefcase', icon: Briefcase, labelKey: 'persona_editor.icon_briefcase', fallback: 'Briefcase' },
  { key: 'graduation-cap', icon: GraduationCap, labelKey: 'persona_editor.icon_graduation_cap', fallback: 'Graduation cap' },
  { key: 'heart-pulse', icon: HeartPulse, labelKey: 'persona_editor.icon_heart_pulse', fallback: 'Heart pulse' },
  { key: 'search', icon: Search, labelKey: 'persona_editor.icon_search', fallback: 'Search' },
  { key: 'focus', icon: Focus, labelKey: 'persona_editor.icon_focus', fallback: 'Focus' },
  { key: 'book-open', icon: BookOpen, labelKey: 'persona_editor.icon_book_open', fallback: 'Book open' },
  { key: 'message-circle', icon: MessageCircle, labelKey: 'persona_editor.icon_message_circle', fallback: 'Message circle' },
  { key: 'wand', icon: WandSparkles, labelKey: 'persona_editor.icon_wand', fallback: 'Wand' },
];

/** Curated icon map — full contract vocabulary, mirrored by the switcher. */
export const PERSONA_ICONS: Record<string, LucideIcon> = Object.fromEntries(
  PERSONA_ICON_OPTIONS.map((option) => [option.key, option.icon]),
);

export const PERSONA_ACCENTS = ['primary', 'ai', 'success', 'warning', 'neutral'] as const;
export type PersonaAccent = (typeof PERSONA_ACCENTS)[number];

export function iconByName(name: string): LucideIcon {
  return PERSONA_ICONS[name] ?? Sparkles;
}

export function accentByName(name: string): PersonaAccent {
  return (PERSONA_ACCENTS as readonly string[]).includes(name)
    ? (name as PersonaAccent)
    : 'neutral';
}

/**
 * The health variable allowlist (plan 87c §4.5). It deliberately excludes
 * every `patient.*`, `conversation.*`, `page.*`, request/environment value and
 * the internal base prompt. The server owns this list; the editor repeats it
 * only to offer chips and to block an unknown token before the request.
 */
export const PERSONA_VARIABLES: string[] = [
  'now',
  'today',
  'time',
  'timezone',
  'day_of_week',
  'locale',
  'ui_locale',
  'user.display_name',
  'user.first_name',
  'tenant.name',
  'product.name',
  'product.version',
  'response_language',
];

const VARIABLE_LABEL_KEYS: Record<string, string> = {
  now: 'persona_editor.variable_now',
  today: 'persona_editor.variable_today',
  time: 'persona_editor.variable_time',
  timezone: 'persona_editor.variable_timezone',
  day_of_week: 'persona_editor.variable_day_of_week',
  locale: 'persona_editor.variable_locale',
  ui_locale: 'persona_editor.variable_ui_locale',
  'user.display_name': 'persona_editor.variable_user_display_name',
  'user.first_name': 'persona_editor.variable_user_first_name',
  'tenant.name': 'persona_editor.variable_tenant_name',
  'product.name': 'persona_editor.variable_product_name',
  'product.version': 'persona_editor.variable_product_version',
  response_language: 'persona_editor.variable_response_language',
};

export function personaVariableOptions(t: TFunction) {
  return PERSONA_VARIABLES.map((key) => ({
    key,
    label: t(VARIABLE_LABEL_KEYS[key], key),
    description: key,
    group: 'health',
  }));
}

const TOKEN_RE = /\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}/g;

/** Template tokens that are not in the health allowlist. */
export function unknownTemplateTokens(template: string): string[] {
  const found = new Set<string>();
  for (const match of template.matchAll(TOKEN_RE)) {
    if (!PERSONA_VARIABLES.includes(match[1])) found.add(match[1]);
  }
  return [...found].sort();
}

export function hasUnsupportedSyntax(template: string): boolean {
  return /\{%|%\}|\{#|#\}|\$\{|__class__|<%/.test(template);
}

/** Synthetic preview values — never a caller or patient value. */
export function renderSample(template: string, locale = 'en'): string {
  const values: Record<string, string> = {
    now: '2026-01-01T09:00:00+00:00',
    today: '2026-01-01',
    time: '09:00',
    timezone: 'UTC',
    day_of_week: 'Thursday',
    locale,
    ui_locale: locale,
    'user.display_name': 'Dr. Example',
    'user.first_name': 'Example',
    'tenant.name': 'Example Clinic',
    'product.name': 'Health Assistant',
    'product.version': '0.0.0',
    response_language: 'auto',
  };
  return template.replace(TOKEN_RE, (whole, key: string) => values[key] ?? whole);
}

export function estimateTokens(text: string): number {
  return text.length === 0 ? 0 : Math.max(1, Math.round(text.length / 4));
}

export type LocaleDraft = {
  name: string;
  description: string;
  language_notes: string;
  source?: 'authored' | 'machine' | 'source' | string;
  status?: string;
  reviewed_by?: string | null;
  reviewed_at?: string | null;
  revision?: number;
  content_hash?: string;
  source_hash?: string;
};

export interface PersonaDraft {
  name: string;
  description: string;
  icon: string;
  accent: PersonaAccent;
  /** Portable data URL fallback/import form. */
  avatar: string | null;
  /** Server-mediated asset reference complementing `avatar`. */
  avatar_asset: PersonaAvatarAssetRef | null;
  tags: PersonaTagInput[];
  default_locale: string;
  prompt_template: string;
  response_language: string;
  language_notes: string;
  tool_rules: Record<string, ToolRuleMode>;
  locale_variants: Record<string, LocaleDraft>;
}

export function emptyDraft(): PersonaDraft {
  return {
    name: '',
    description: '',
    icon: 'sparkles',
    accent: 'neutral',
    avatar: null,
    avatar_asset: null,
    tags: [],
    default_locale: 'en',
    prompt_template: '',
    response_language: 'auto',
    language_notes: '',
    tool_rules: {},
    locale_variants: {},
  };
}

export type PersonaLocaleSourceRow = Pick<
  PersonaLocale,
  'locale' | 'name' | 'description' | 'language_notes'
> &
  Partial<
    Pick<
      PersonaLocale,
      | 'source'
      | 'status'
      | 'reviewed_by'
      | 'reviewed_at'
      | 'revision'
      | 'content_hash'
      | 'source_hash'
    >
  >;

export function draftFromPersona(
  persona: Persona,
  locales: PersonaLocaleSourceRow[] = [],
): PersonaDraft {
  const version = persona.current_version;
  const localeVariants: Record<string, LocaleDraft> = {};
  for (const locale of locales) {
    localeVariants[locale.locale] = {
      name: locale.name,
      description: locale.description,
      language_notes: locale.language_notes,
      ...(locale.source ? { source: locale.source } : {}),
      ...(locale.status ? { status: locale.status } : {}),
      reviewed_by: locale.reviewed_by ?? null,
      reviewed_at: locale.reviewed_at ?? null,
      ...(locale.revision !== undefined ? { revision: locale.revision } : {}),
      ...(locale.content_hash ? { content_hash: locale.content_hash } : {}),
      ...(locale.source_hash ? { source_hash: locale.source_hash } : {}),
    };
  }
  const avatarFields = avatarDraftFieldsFromContract(persona.avatar);
  return {
    name: persona.name,
    description: persona.description,
    icon: persona.icon,
    accent: accentByName(persona.accent),
    avatar: avatarFields.avatar,
    avatar_asset: avatarFields.avatar_asset,
    tags: (persona.tags ?? []).map(tagInputFromContract),
    default_locale:
      persona.default_locale || version?.default_locale || 'en',
    prompt_template: version?.prompt_template ?? '',
    response_language: version?.response_language ?? 'auto',
    language_notes: version?.language_notes ?? '',
    tool_rules: Object.fromEntries(
      (version?.tool_rules ?? []).map((rule) => [rule.tool_key, rule.mode]),
    ),
    locale_variants: localeVariants,
  };
}

/**
 * Fingerprint of editable fields only. Server-controlled locale review
 * provenance (source/status/reviewed_at) is excluded so a review transition
 * never leaves the editor permanently dirty.
 */
export function draftFingerprint(draft: PersonaDraft): string {
  const locales = Object.fromEntries(
    Object.entries(draft.locale_variants)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([locale, value]) => [
        locale,
        {
          name: value.name,
          description: value.description,
          language_notes: value.language_notes,
        },
      ]),
  );
  const toolRules = Object.fromEntries(
    Object.entries(draft.tool_rules).sort(([a], [b]) => a.localeCompare(b)),
  );
  return JSON.stringify({
    name: draft.name,
    description: draft.description,
    icon: draft.icon,
    accent: draft.accent,
    avatar: draft.avatar,
    avatar_asset: draft.avatar_asset,
    tags: draft.tags,
    default_locale: draft.default_locale,
    prompt_template: draft.prompt_template,
    response_language: draft.response_language,
    language_notes: draft.language_notes,
    tool_rules: toolRules,
    locale_variants: locales,
  });
}

/** True when a loaded persona can be edited through this surface. */
export function personaEditable(persona: Persona | null, scope: PersonaScope): boolean {
  if (persona === null) return true;
  if (persona.status === 'archived') return false;
  if (scope === 'user') return persona.scope === 'user';
  return persona.scope === scope;
}

/** Delete is owner-only for a user and scope-owned for admins. */
export function personaCanDelete(persona: Persona, scope: PersonaScope): boolean {
  if (persona.status === 'archived') return false;
  if (scope === 'user') return persona.scope === 'user';
  return persona.scope === scope;
}

/**
 * Duplicate needs a published source. Admin drafts are hidden from duplicate
 * (the backend duplicate endpoint copies the newest published version).
 */
export function personaCanDuplicate(
  persona: Persona,
  scope: PersonaScope,
): boolean {
  if (!persona.copyable || persona.status === 'archived') return false;
  if (scope !== 'user' && persona.has_draft) return false;
  if (scope !== 'user' && !persona.current_version_id) return false;
  return true;
}

export function scopeLabelKey(scope: PersonaScope): string {
  return `persona_editor.scope_${scope}`;
}

export function statusLabelKey(status: string): string {
  if (status === 'published' || status === 'archived' || status === 'draft') {
    return `persona_editor.status_${status}`;
  }
  return 'persona_editor.status_draft';
}

const TOOL_GROUP_KEYS: Record<string, string> = {
  data: 'persona_editor.tools_group_data',
  retrieval: 'persona_editor.tools_group_search',
  action: 'persona_editor.tools_group_actions',
  external: 'persona_editor.tools_group_external',
  system: 'persona_editor.tools_group_system',
};

function riskOf(tool: PersonaTool): ToolAccessItem['risk'] {
  // Health's catalog uses category as the PHI signal: read/action tools touch
  // patient data, retrieval tools only look up reference material.
  if (tool.category === 'data' || tool.category === 'action') return 'phi';
  if (tool.category === 'external') return 'external';
  if (tool.risk_class === 'state-changing') return 'state-changing';
  return 'read';
}

export function toolAccessItems(tools: PersonaTool[], t: TFunction): ToolAccessItem[] {
  return tools
    .filter((tool) => tool.always_on || tool.persona_selectable)
    .map((tool) => {
      const managed = tool.locked;
      const reason = managed
        ? tool.locked_decision === 'allow'
          ? t('persona_editor.tools_locked_allow')
          : t('persona_editor.tools_managed')
        : !tool.available
          ? t('persona_editor.tools_unavailable')
          : undefined;
      return {
        key: tool.tool_key,
        label: tool.tool_key,
        description: tool.description || undefined,
        group: t(TOOL_GROUP_KEYS[tool.category] ?? 'persona_editor.tools_group_data'),
        risk: riskOf(tool),
        requiresApproval: tool.category === 'action',
        available: tool.available && !managed,
        reason,
        alwaysOn: tool.always_on,
      };
    });
}

/**
 * Selected rows are every optional tool that is not explicitly denied.
 * Always-on rows are excluded: the API never accepts a rule for them.
 */
export function selectedFromRules(
  tools: PersonaTool[],
  rules: Record<string, ToolRuleMode>,
  touched: boolean,
): string[] {
  const optional = tools.filter((tool) => tool.persona_selectable && !tool.always_on);
  if (!touched && Object.keys(rules).length === 0) {
    return optional.filter((tool) => tool.available).map((tool) => tool.tool_key);
  }
  return optional
    .filter((tool) => tool.available && rules[tool.tool_key] !== 'deny')
    .map((tool) => tool.tool_key);
}

/**
 * Turn the matrix selection into a closed rule set. Selecting tools makes a
 * closed set (allow selected / deny the rest); leaving the matrix untouched
 * inherits the product defaults, represented by an empty rule object.
 */
export function rulesFromSelection(
  tools: PersonaTool[],
  selected: string[],
): Record<string, ToolRuleMode> {
  const chosen = new Set(selected);
  const rules: Record<string, ToolRuleMode> = {};
  for (const tool of tools) {
    if (!tool.persona_selectable || tool.always_on || !tool.available) continue;
    rules[tool.tool_key] = chosen.has(tool.tool_key) ? 'allow' : 'deny';
    if (tool.locked && tool.locked_decision === 'allow') {
      rules[tool.tool_key] = 'allow';
    }
  }
  return rules;
}

export function localeName(locale: string): string {
  const match = SHIPPED_LOCALES.find((entry) => entry.toLowerCase() === locale.toLowerCase());
  return match ?? locale;
}

/** Payload fields that the current draft can send. */
export function draftToPayload(
  draft: PersonaDraft,
  options: {
    toolRulesTouched: boolean;
    localeVariantsTouched: boolean;
    phiAttestation?: boolean;
    expectedDraftRevision?: number | null;
  },
): PersonaWritePayload {
  const payload: PersonaWritePayload = {
    name: draft.name.trim(),
    description: draft.description.trim(),
    icon: draft.icon,
    accent: draft.accent,
    avatar: avatarContractFromDraft(draft.avatar, draft.avatar_asset),
    tags: draft.tags.map((tag) => fromLibraryTag(toLibraryTag(tag))),
    prompt_template: draft.prompt_template,
    default_locale: draft.default_locale || 'en',
    response_language: draft.response_language,
    language_notes: draft.language_notes,
    phi_attestation: Boolean(options.phiAttestation),
  };
  if (
    options.expectedDraftRevision !== undefined &&
    options.expectedDraftRevision !== null
  ) {
    payload.expected_draft_revision = options.expectedDraftRevision;
  }
  if (options.toolRulesTouched) payload.tool_rules = draft.tool_rules;
  if (options.localeVariantsTouched) {
    payload.locale_variants = Object.entries(draft.locale_variants)
      .filter(([, value]) => value.name.trim().length > 0)
      .map(([locale, value]) => ({
        locale,
        name: value.name.trim(),
        description: value.description.trim(),
        language_notes: value.language_notes.trim(),
      }));
  }
  return payload;
}

export function skillInputs(skills: PersonaSkill[]): Array<{
  skill_key: string;
  activation: 'always' | 'off';
  variables: Record<string, unknown>;
  priority: number;
  skill_version_id: string | null;
}> {
  return skills.map((skill) => ({
    skill_key: skill.skill_key,
    activation: skill.activation === 'always' ? 'always' : 'off',
    variables: skill.variables ?? {},
    priority: skill.priority ?? 0,
    skill_version_id: skill.skill_version_id ?? null,
  }));
}

export function skillLabelKey(skill: PersonaSkill): string {
  return skill.skill_key;
}

/** Visible prefix + overflow count for compact summary rows (`+N`). */
export function summarizeOverflow<T>(
  values: T[],
  max = 2,
): { visible: T[]; overflow: number } {
  const visible = values.slice(0, Math.max(0, max));
  return { visible, overflow: Math.max(0, values.length - visible.length) };
}

const SHA256_RE = /^[0-9a-f]{64}$/;
const TIMESTAMP_RE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z$/;
const LOCALE_RE = /^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$/;
const TOOL_KEY_RE = /^[a-z0-9][a-z0-9._-]{0,127}$/;
const SLUG_RE = /^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/;

function validSha(value: unknown): string | null {
  return typeof value === 'string' && SHA256_RE.test(value) ? value : null;
}

function validTimestamp(value: unknown): string | null {
  return typeof value === 'string' && TIMESTAMP_RE.test(value) ? value : null;
}

function validLocale(value: unknown, fallback = 'en'): string {
  return typeof value === 'string' && LOCALE_RE.test(value) ? value : fallback;
}

function previewKey(draft: PersonaDraft, persona: Persona | null): string {
  if (persona?.key && SLUG_RE.test(persona.key)) return persona.key;
  const slug = draft.name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64)
    .replace(/-+$/g, '');
  if (slug.length >= 2 && SLUG_RE.test(slug)) return slug;
  return 'persona';
}

function previewTags(draft: PersonaDraft): Array<Record<string, string>> {
  const tags: Array<Record<string, string>> = [];
  for (const raw of draft.tags) {
    const label = raw.label.trim().slice(0, 32);
    if (!label) continue;
    const input = fromLibraryTag(toLibraryTag(raw));
    const item: Record<string, string> = { label };
    if (input.icon) item.icon = input.icon.slice(0, 16);
    if (input.asset_id) {
      item.asset_id = input.asset_id;
      if (input.url) item.url = input.url;
    } else if (input.image_url) {
      item.image_url = input.image_url;
    }
    tags.push(item);
    if (tags.length >= 8) break;
  }
  return tags;
}

function previewGeneration(raw: Record<string, unknown> | undefined): {
  temperature: number;
  top_p: number;
  max_tokens: number;
  stop: string[];
} {
  const config = raw ?? {};
  const temperature =
    typeof config.temperature === 'number' && Number.isFinite(config.temperature)
      ? Math.min(2, Math.max(0, config.temperature))
      : 0.7;
  const topP =
    typeof config.top_p === 'number' && Number.isFinite(config.top_p)
      ? Math.min(1, Math.max(0, config.top_p))
      : 1;
  const maxTokens =
    typeof config.max_tokens === 'number' && Number.isFinite(config.max_tokens)
      ? Math.min(65536, Math.max(1, Math.trunc(config.max_tokens)))
      : 2048;
  const stop = Array.isArray(config.stop)
    ? config.stop
        .filter((item): item is string => typeof item === 'string' && item.length >= 1)
        .map((item) => item.slice(0, 64))
        .slice(0, 4)
    : [];
  return { temperature, top_p: topP, max_tokens: maxTokens, stop };
}

function previewVariablesSchema(
  raw: Record<string, unknown> | undefined,
): Record<string, { type: 'string' | 'number' | 'boolean'; required: boolean; description: string }> {
  const out: Record<
    string,
    { type: 'string' | 'number' | 'boolean'; required: boolean; description: string }
  > = {};
  for (const [key, value] of Object.entries(raw ?? {})) {
    if (!/^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$/.test(key)) continue;
    if (!value || typeof value !== 'object') continue;
    const entry = value as Record<string, unknown>;
    const type =
      entry.type === 'number' || entry.type === 'boolean' ? entry.type : 'string';
    out[key] = {
      type,
      required: Boolean(entry.required),
      description: typeof entry.description === 'string' ? entry.description.slice(0, 200) : '',
    };
    if (Object.keys(out).length >= 64) break;
  }
  return out;
}

function previewToolRules(draft: PersonaDraft): Array<{ tool_key: string; mode: ToolRuleMode }> {
  return Object.entries(draft.tool_rules)
    .filter(([key, mode]) => TOOL_KEY_RE.test(key) && (mode === 'inherit' || mode === 'allow' || mode === 'deny'))
    .sort(([a], [b]) => a.localeCompare(b))
    .slice(0, 200)
    .map(([tool_key, mode]) => ({ tool_key, mode }));
}

function previewSkillDefaults(persona: Persona | null): Array<Record<string, unknown>> {
  const rows = persona?.current_version?.skill_defaults ?? [];
  const out: Array<Record<string, unknown>> = [];
  for (const row of rows) {
    if (!row.skill_key || !TOOL_KEY_RE.test(row.skill_key)) continue;
    const activation =
      row.activation === 'available' || row.activation === 'manual' || row.activation === 'off'
        ? row.activation
        : 'always';
    const variables: Record<string, string | number | boolean> = {};
    for (const [key, value] of Object.entries(row.variables ?? {})) {
      if (!TOOL_KEY_RE.test(key)) continue;
      if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
        variables[key] = value;
      }
      if (Object.keys(variables).length >= 64) break;
    }
    out.push({
      skill_key: row.skill_key,
      skill_version_id: typeof row.skill_version_id === 'string' ? row.skill_version_id : null,
      activation,
      variables,
      priority: Number.isInteger(row.priority) ? Math.min(1000, Math.max(0, row.priority)) : 0,
    });
    if (out.length >= 20) break;
  }
  return out;
}

function previewLocaleVariants(draft: PersonaDraft): Array<Record<string, unknown>> {
  const sourceLocale = validLocale(draft.default_locale, 'en');
  const rows: Array<Record<string, unknown>> = [];
  for (const [rawLocale, value] of Object.entries(draft.locale_variants)) {
    const locale = validLocale(rawLocale, '');
    if (!locale) continue;
    const fallbackName = locale === sourceLocale ? draft.name : '';
    const name = (value.name || fallbackName).trim().slice(0, 40);
    if (!name) continue;
    const revision =
      typeof value.revision === 'number' && Number.isInteger(value.revision) && value.revision >= 1
        ? value.revision
        : 1;
    const status =
      value.status === 'published' || value.status === 'superseded' || value.status === 'draft'
        ? value.status
        : value.reviewed_at
          ? 'published'
          : 'draft';
    rows.push({
      locale,
      revision,
      name,
      description: value.description.slice(0, 120),
      language_notes: value.language_notes.slice(0, 500),
      status,
      source: value.source === 'machine' ? 'machine' : 'authored',
      source_hash: validSha(value.source_hash),
      reviewed_by: typeof value.reviewed_by === 'string' ? value.reviewed_by : null,
      reviewed_at: validTimestamp(value.reviewed_at),
    });
    if (rows.length >= 50) break;
  }
  if (rows.length === 0 && draft.name.trim()) {
    rows.push({
      locale: sourceLocale,
      revision: 1,
      name: draft.name.trim().slice(0, 40),
      description: draft.description.trim().slice(0, 120),
      language_notes: draft.language_notes.slice(0, 500),
      status: 'draft',
      source: 'authored',
      source_hash: null,
      reviewed_by: null,
      reviewed_at: null,
    });
  }
  return rows;
}

/**
 * Build the read-only persona-pack preview for the current draft (plan 253).
 *
 * Only contract fields are emitted (no ids hashes/provenance outside the pack
 * schema, no internal secrets). The display is a convenience over the same
 * server-validated contract shape; it is never a second source of truth.
 */
export function buildPersonaPackPreview(
  draft: PersonaDraft,
  persona: Persona | null,
  scope: PersonaScope,
): Record<string, unknown> {
  const resolvedScope = persona?.scope ?? scope;
  const version = persona?.current_version;
  const tenantRef = resolvedScope === 'tenant' ? persona?.tenant_id ?? 'current-tenant' : null;
  const userRef = resolvedScope === 'user' ? persona?.user_id ?? 'current-user' : null;
  const avatar = avatarContractFromDraft(draft.avatar, draft.avatar_asset);
  const tags = previewTags(draft);
  const responseLanguage =
    draft.response_language && draft.response_language !== 'auto'
      ? validLocale(draft.response_language, 'auto')
      : 'auto';
  const templateEngine =
    version?.template_engine === 'jinja_sandboxed' && resolvedScope === 'system'
      ? 'jinja_sandboxed'
      : 'restricted';
  const personaSection: Record<string, unknown> = {
    key: previewKey(draft, persona),
    name: draft.name.trim().slice(0, 40) || 'Persona',
    description: draft.description.trim().slice(0, 120),
    icon: PERSONA_ICON_OPTIONS.some((option) => option.key === draft.icon)
      ? draft.icon
      : 'sparkles',
    accent: PERSONA_ACCENTS.includes(draft.accent) ? draft.accent : 'neutral',
    ...(avatar ? { avatar } : {}),
    ...(tags.length > 0 ? { tags } : {}),
    scope: resolvedScope,
    tenant_ref: tenantRef,
    user_ref: userRef,
    scope_ref: null,
    forked_from: null,
    copyable: persona?.copyable ?? true,
    status:
      persona?.status === 'published' || persona?.status === 'archived' || persona?.status === 'draft'
        ? persona.status
        : 'draft',
    created_by: persona?.user_id ?? null,
    archived_at: null,
    deleted_at: null,
  };
  return {
    schema_version: 1,
    kind: 'persona-pack',
    persona: personaSection,
    version: {
      version:
        typeof version?.version === 'number' && version.version >= 1 ? version.version : 1,
      default_locale: validLocale(draft.default_locale, 'en'),
      prompt_template: draft.prompt_template,
      template_engine: templateEngine,
      variables_schema: previewVariablesSchema(version?.variables_schema),
      response_language: responseLanguage,
      language_notes: draft.language_notes,
      generation: previewGeneration(version?.generation_config),
      tool_rules: previewToolRules(draft),
      skill_defaults: previewSkillDefaults(persona),
      locale_variants: previewLocaleVariants(draft),
      content_hash: validSha(version?.content_hash) ?? '0'.repeat(64),
      published_at: validTimestamp(version?.published_at),
      change_note: '',
    },
  };
}
