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
  PersonaVersion,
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

const PERSONA_VARIABLE_SET = new Set(PERSONA_VARIABLES);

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
          ...(value.source === 'machine' ? { source: 'machine' } : {}),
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
        ...(value.source === 'machine' ? { source: 'machine' as const } : {}),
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
const VARIABLE_KEY_RE = /^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$/;
const BACKEND_TOKEN_RE =
  /\{\{[ \t\n\r\f\v]*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)[ \t\n\r\f\v]*\}\}/g;
const DATA_URL_RE = /^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$/;

function validSha(value: unknown): string | null {
  return typeof value === 'string' && SHA256_RE.test(value) ? value : null;
}

function validTimestamp(value: unknown): string | null {
  return typeof value === 'string' && TIMESTAMP_RE.test(value) ? value : null;
}

function validLocale(value: unknown, fallback = 'en'): string {
  return typeof value === 'string' && LOCALE_RE.test(value) ? value : fallback;
}

function truncateCodePoints(value: string, max: number): string {
  const chars = Array.from(value);
  return chars.length <= max ? value : chars.slice(0, max).join('');
}

function casefoldPython(value: string): string {
  return value
    .toLowerCase()
    .replace(/ß/g, 'ss')
    .replace(/ς/g, 'σ')
    .replace(/ſ/g, 's');
}

/** Mirror backend ``normalize_name``: trim + NFKC + casefold + collapse spaces. */
export function normalizePersonaName(value: string): string {
  const nfkc = String(value ?? '').normalize('NFKC').trim();
  return casefoldPython(nfkc).trim().split(/\s+/).filter(Boolean).join(' ');
}

function legalPersonaName(value: string): string {
  return String(value ?? '').trim().split(/\s+/).filter(Boolean).join(' ');
}

/** Mirror backend ``slugify_key`` exactly (including non-ASCII names). */
export function slugifyPersonaKey(name: string): string {
  const normalized = normalizePersonaName(name);
  const ascii = Array.from(normalized.normalize('NFKD'))
    .filter((char) => char.codePointAt(0)! <= 0x7f)
    .join('');
  let base = ascii
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  base = truncateCodePoints(base, 64).replace(/^-+|-+$/g, '');
  if (base.length < 2) base = `${base || 'p'}-persona`;
  base = truncateCodePoints(base, 64).replace(/^-+|-+$/g, '');
  if (base.length < 2) base = 'persona';
  if (!SLUG_RE.test(base)) base = 'persona';
  return base;
}

function compareCodePoints(a: string, b: string): number {
  const left = Array.from(a);
  const right = Array.from(b);
  const length = Math.min(left.length, right.length);
  for (let index = 0; index < length; index += 1) {
    const diff = left[index].codePointAt(0)! - right[index].codePointAt(0)!;
    if (diff !== 0) return diff;
  }
  return left.length - right.length;
}

function pythonNumber(value: number, key?: string): string {
  if (Number.isNaN(value)) return 'NaN';
  if (!Number.isFinite(value)) return value > 0 ? 'Infinity' : '-Infinity';
  if (Object.is(value, -0)) return '-0.0';
  if (Number.isInteger(value)) {
    if (key === 'temperature' || key === 'top_p') return `${value}.0`;
    return String(value);
  }
  const text = String(value);
  const match = /^(-?)(\d)(?:\.(\d+))?e([+-])(\d+)$/.exec(text);
  if (match) {
    const [, sign, lead, tail, expSign, expDigits] = match;
    const mantissa = tail ? `${lead}.${tail}` : lead;
    return `${sign}${mantissa}e${expSign}${expDigits.padStart(2, '0')}`;
  }
  return text;
}

/** Python ``json.dumps(..., sort_keys=True, ensure_ascii=False)`` formatting. */
function pythonJson(value: unknown, key?: string): string {
  if (value === null || value === undefined) return 'null';
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'number') return pythonNumber(value, key);
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (Array.isArray(value)) return `[${value.map((item) => pythonJson(item)).join(', ')}]`;
  const record = value as Record<string, unknown>;
  const entries = Object.keys(record)
    .filter((entry) => record[entry] !== undefined)
    .sort(compareCodePoints)
    .map((entry) => `${JSON.stringify(entry)}: ${pythonJson(record[entry], entry)}`);
  return `{${entries.join(', ')}}`;
}

function sha256Hex(message: string): string {
  const bytes = new TextEncoder().encode(message);
  const paddedLength = (((bytes.length + 9 + 63) >> 6) << 6);
  const data = new Uint8Array(paddedLength);
  data.set(bytes);
  data[bytes.length] = 0x80;
  const view = new DataView(data.buffer);
  const bitLength = bytes.length * 8;
  view.setUint32(paddedLength - 8, Math.floor(bitLength / 0x100000000), false);
  view.setUint32(paddedLength - 4, bitLength % 0x100000000, false);
  const k = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
    0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
    0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
    0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
    0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
    0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
    0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
    0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
    0xc67178f2,
  ];
  const rotr = (value: number, amount: number) =>
    ((value >>> amount) | (value << (32 - amount))) >>> 0;
  let h0 = 0x6a09e667;
  let h1 = 0xbb67ae85;
  let h2 = 0x3c6ef372;
  let h3 = 0xa54ff53a;
  let h4 = 0x510e527f;
  let h5 = 0x9b05688c;
  let h6 = 0x1f83d9ab;
  let h7 = 0x5be0cd19;
  for (let offset = 0; offset < data.length; offset += 64) {
    const w = new Uint32Array(64);
    for (let index = 0; index < 16; index += 1) {
      w[index] = view.getUint32(offset + index * 4, false);
    }
    for (let index = 16; index < 64; index += 1) {
      const s0 =
        rotr(w[index - 15], 7) ^ rotr(w[index - 15], 18) ^ (w[index - 15] >>> 3);
      const s1 =
        rotr(w[index - 2], 17) ^ rotr(w[index - 2], 19) ^ (w[index - 2] >>> 10);
      w[index] = (w[index - 16] + s0 + w[index - 7] + s1) >>> 0;
    }
    let a = h0;
    let b = h1;
    let c = h2;
    let d = h3;
    let e = h4;
    let f = h5;
    let g = h6;
    let h = h7;
    for (let index = 0; index < 64; index += 1) {
      const s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + s1 + ch + k[index] + w[index]) >>> 0;
      const s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (s0 + maj) >>> 0;
      h = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }
    h0 = (h0 + a) >>> 0;
    h1 = (h1 + b) >>> 0;
    h2 = (h2 + c) >>> 0;
    h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0;
    h5 = (h5 + f) >>> 0;
    h6 = (h6 + g) >>> 0;
    h7 = (h7 + h) >>> 0;
  }
  return [h0, h1, h2, h3, h4, h5, h6, h7]
    .map((word) => word.toString(16).padStart(8, '0'))
    .join('');
}

interface NormalizedSkillDefault {
  skill_key: string;
  skill_version_id: string | null;
  activation: string;
  variables: Record<string, string | number | boolean>;
  priority: number;
}

export interface PersonaPreviewHashInput {
  prompt_template: string;
  response_language: string;
  language_notes: string;
  tool_rules: Record<string, ToolRuleMode>;
  generation_config?: Record<string, unknown>;
  default_locale?: string;
  skill_defaults?: NormalizedSkillDefault[];
  locale_variants?: Array<{
    locale: string;
    name: string;
    description: string;
    language_notes: string;
  }>;
  identity?: Record<string, unknown> | null;
}

/** Mirror backend ``builtins.content_hash`` (canonical Python JSON + SHA-256). */
export function personaPackContentHash(input: PersonaPreviewHashInput): string {
  const payload: Record<string, unknown> = {
    prompt_template: input.prompt_template,
    response_language: input.response_language,
    language_notes: input.language_notes,
    tool_rules: Object.entries(input.tool_rules).sort(([a], [b]) => compareCodePoints(a, b)),
  };
  if (input.generation_config && Object.keys(input.generation_config).length > 0) {
    payload.generation_config = input.generation_config;
  }
  if (input.default_locale && input.default_locale !== 'en') {
    payload.default_locale = input.default_locale;
  }
  if (input.skill_defaults && input.skill_defaults.length > 0) {
    payload.skill_defaults = input.skill_defaults
      .map((item) => ({
        skill_key: item.skill_key,
        activation: item.activation,
        variables: item.variables ?? {},
        priority: Math.trunc(Number(item.priority) || 0),
        skill_version_id: item.skill_version_id ? String(item.skill_version_id) : null,
      }))
      .sort((a, b) => compareCodePoints(String(a.skill_key), String(b.skill_key)));
  }
  if (input.locale_variants && input.locale_variants.length > 0) {
    payload.locale_variants = input.locale_variants
      .map((item) => ({
        locale: item.locale,
        name: item.name,
        description: item.description || '',
        language_notes: item.language_notes || '',
      }))
      .sort((a, b) =>
        compareCodePoints(
          casefoldPython(String(a.locale)),
          casefoldPython(String(b.locale)),
        ),
      );
  }
  if (input.identity !== undefined && input.identity !== null) {
    payload.identity = input.identity;
  }
  return sha256Hex(pythonJson(payload));
}

function previewKey(draft: PersonaDraft, persona: Persona | null): string {
  if (persona?.key && SLUG_RE.test(persona.key)) return persona.key;
  return slugifyPersonaKey(draft.name);
}

function previewAvatar(draft: PersonaDraft): Record<string, string> | null {
  const assetId = draft.avatar_asset?.asset_id;
  if (typeof assetId === 'string' && SHA256_RE.test(assetId)) {
    return { asset_id: assetId, url: `/api/v1/personas/media/${assetId}` };
  }
  const dataUrl = typeof draft.avatar === 'string' ? draft.avatar.trim() : '';
  if (DATA_URL_RE.test(dataUrl)) return { data_url: dataUrl };
  return null;
}

function previewTags(draft: PersonaDraft): Array<Record<string, string>> {
  const tags: Array<Record<string, string>> = [];
  for (const raw of draft.tags) {
    const label = truncateCodePoints(raw.label.trim(), 32);
    if (!label) continue;
    const item: Record<string, string> = { label };
    const icon = typeof raw.icon === 'string' ? raw.icon.trim() : '';
    if (icon) item.icon = truncateCodePoints(icon, 16);
    if (typeof raw.asset_id === 'string' && SHA256_RE.test(raw.asset_id)) {
      item.asset_id = raw.asset_id;
      item.url = `/api/v1/personas/media/${raw.asset_id}`;
    } else if (typeof raw.image_url === 'string' && DATA_URL_RE.test(raw.image_url.trim())) {
      item.image_url = raw.image_url.trim();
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
        .map((item) => truncateCodePoints(item, 64))
        .slice(0, 4)
    : [];
  return { temperature, top_p: topP, max_tokens: maxTokens, stop };
}

function previewVariablesSchema(
  template: string,
  raw: Record<string, unknown> | undefined,
): Record<string, { type: 'string' | 'number' | 'boolean'; required: boolean; description: string }> {
  const out = new Map<
    string,
    { type: 'string' | 'number' | 'boolean'; required: boolean; description: string }
  >();
  for (const [key, value] of Object.entries(raw ?? {})) {
    if (!VARIABLE_KEY_RE.test(key) || !PERSONA_VARIABLE_SET.has(key)) continue;
    if (!value || typeof value !== 'object') continue;
    const entry = value as Record<string, unknown>;
    const type =
      entry.type === 'number' || entry.type === 'boolean' ? entry.type : 'string';
    out.set(key, {
      type,
      required: Boolean(entry.required),
      description: truncateCodePoints(
        typeof entry.description === 'string' ? entry.description : '',
        200,
      ),
    });
    if (out.size >= 64) break;
  }
  for (const match of template.matchAll(BACKEND_TOKEN_RE)) {
    const name = match[1];
    if (!VARIABLE_KEY_RE.test(name) || !PERSONA_VARIABLE_SET.has(name) || out.has(name)) {
      continue;
    }
    if (out.size >= 64) break;
    out.set(name, { type: 'string', required: false, description: '' });
  }
  return Object.fromEntries(
    [...out.entries()].sort(([a], [b]) => compareCodePoints(a, b)),
  );
}

function previewToolRules(draft: PersonaDraft): Array<{ tool_key: string; mode: ToolRuleMode }> {
  return Object.entries(draft.tool_rules)
    .filter(
      ([key, mode]) =>
        TOOL_KEY_RE.test(key) && (mode === 'inherit' || mode === 'allow' || mode === 'deny'),
    )
    .sort(([a], [b]) => compareCodePoints(a, b))
    .slice(0, 200)
    .map(([tool_key, mode]) => ({ tool_key, mode }));
}

function previewSkillDefaults(
  version: PersonaVersion | null | undefined,
): NormalizedSkillDefault[] {
  const rows = version?.skill_defaults ?? [];
  const out: NormalizedSkillDefault[] = [];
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

interface PreviewLocaleVariant {
  locale: string;
  revision: number;
  name: string;
  description: string;
  language_notes: string;
  status: 'draft' | 'published' | 'superseded';
  source: 'authored' | 'machine';
  source_hash: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
}

function previewLocaleVariants(draft: PersonaDraft): PreviewLocaleVariant[] {
  const rows: PreviewLocaleVariant[] = [];
  for (const [rawLocale, value] of Object.entries(draft.locale_variants)) {
    const locale = validLocale(rawLocale, '');
    if (!locale) continue;
    const name = truncateCodePoints(legalPersonaName(value.name), 40);
    if (!name) continue;
    const revision =
      typeof value.revision === 'number' &&
      Number.isInteger(value.revision) &&
      value.revision >= 1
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
      description: truncateCodePoints(value.description.trim(), 120),
      language_notes: truncateCodePoints(value.language_notes.trim(), 500),
      status,
      source: value.source === 'machine' ? 'machine' : 'authored',
      source_hash: validSha(value.source_hash),
      reviewed_by: typeof value.reviewed_by === 'string' ? value.reviewed_by : null,
      reviewed_at: validTimestamp(value.reviewed_at),
    });
    if (rows.length >= 50) break;
  }
  return rows;
}

/**
 * Build the read-only persona-pack preview for the current draft (plan 253).
 *
 * Only contract fields are emitted (no ids hashes/provenance outside the pack
 * schema, no internal secrets). The preview follows the editable draft for
 * identity, prompt, locale variants, tool rules, variables projection and the
 * canonical content hash; server-owned fields that the editor cannot author
 * (`status`, `created_by`, `source_description`, `generation`,
 * `skill_defaults`, `template_engine`, locale provenance/review and
 * timestamps) are shown from the current saved draft/version.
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
  const avatar = previewAvatar(draft);
  const tags = previewTags(draft);
  const name = legalPersonaName(draft.name) || 'Persona';
  const description = truncateCodePoints(draft.description.trim(), 120);
  const icon = PERSONA_ICON_OPTIONS.some((option) => option.key === draft.icon)
    ? draft.icon
    : 'sparkles';
  const accent = PERSONA_ACCENTS.includes(draft.accent) ? draft.accent : 'neutral';
  const responseLanguage =
    draft.response_language && draft.response_language !== 'auto'
      ? validLocale(draft.response_language, 'auto')
      : 'auto';
  const defaultLocale = validLocale(draft.default_locale, 'en');
  const languageNotes = truncateCodePoints(draft.language_notes, 500);
  const promptTemplate = truncateCodePoints(draft.prompt_template, 8192);
  const templateEngine =
    version?.template_engine === 'jinja_sandboxed' && resolvedScope === 'system'
      ? 'jinja_sandboxed'
      : 'restricted';
  const toolRules = previewToolRules(draft);
  const skillDefaults = previewSkillDefaults(version);
  const localeVariants = previewLocaleVariants(draft);
  const generation = previewGeneration(version?.generation_config);
  const ruleMap = Object.fromEntries(toolRules.map((rule) => [rule.tool_key, rule.mode]));
  const hashLocaleVariants = localeVariants.map((row) => ({
    locale: row.locale,
    name: row.name,
    description: row.description,
    language_notes: row.language_notes,
  }));
  const identity = {
    name,
    description,
    icon,
    accent,
    avatar,
    tags,
  };
  const contentHash = personaPackContentHash({
    prompt_template: promptTemplate,
    response_language: responseLanguage,
    language_notes: languageNotes,
    tool_rules: ruleMap,
    generation_config: version?.generation_config ?? {},
    default_locale: defaultLocale,
    skill_defaults: skillDefaults,
    locale_variants: hashLocaleVariants,
    identity,
  });
  const personaSection: Record<string, unknown> = {
    key: previewKey(draft, persona),
    name,
    description,
    icon,
    accent,
    ...(avatar ? { avatar } : {}),
    ...(tags.length > 0 ? { tags } : {}),
    scope: resolvedScope,
    tenant_ref: tenantRef,
    user_ref: userRef,
    scope_ref: null,
    forked_from: null,
    copyable: persona?.copyable ?? true,
    status:
      persona?.status === 'published' ||
      persona?.status === 'archived' ||
      persona?.status === 'draft'
        ? persona.status
        : resolvedScope === 'user'
          ? 'published'
          : 'draft',
    created_by: persona?.created_by ?? null,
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
      default_locale: defaultLocale,
      prompt_template: promptTemplate,
      template_engine: templateEngine,
      variables_schema: previewVariablesSchema(promptTemplate, version?.variables_schema),
      response_language: responseLanguage,
      language_notes: languageNotes,
      generation,
      tool_rules: toolRules,
      skill_defaults: skillDefaults,
      locale_variants: localeVariants,
      content_hash: contentHash,
      published_at: validTimestamp(version?.published_at),
      change_note: '',
    },
  };
}
