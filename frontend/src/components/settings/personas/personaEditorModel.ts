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
import type { ToolAccessItem } from './personaUi';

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
};

export interface PersonaDraft {
  name: string;
  description: string;
  icon: string;
  accent: PersonaAccent;
  avatar: string | null;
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
      'source' | 'status' | 'reviewed_by' | 'reviewed_at' | 'revision' | 'content_hash'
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
    };
  }
  return {
    name: persona.name,
    description: persona.description,
    icon: persona.icon,
    accent: accentByName(persona.accent),
    avatar: persona.avatar?.data_url ?? null,
    tags: (persona.tags ?? []).map((tag) => ({
      label: tag.label,
      ...(tag.icon ? { icon: tag.icon } : {}),
      ...(tag.image_url ? { image_url: tag.image_url } : {}),
    })),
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
    tags: draft.tags,
    default_locale: draft.default_locale,
    prompt_template: draft.prompt_template,
    response_language: draft.response_language,
    language_notes: draft.language_notes,
    tool_rules: toolRules,
    locale_variants: locales,
  });
}

/** Map API snake_case tags to the library's camelCase shape. */
export function toLibraryTag(tag: {
  label: string;
  icon?: string | null;
  image_url?: string | null;
}): {
  label: string;
  icon?: string;
  imageUrl?: string;
} {
  return {
    label: tag.label,
    ...(tag.icon ? { icon: tag.icon } : {}),
    ...(tag.image_url ? { imageUrl: tag.image_url } : {}),
  };
}

/** Map library camelCase tags back to the API snake_case shape. */
export function fromLibraryTag(tag: {
  label: string;
  icon?: string;
  imageUrl?: string;
}): PersonaTagInput {
  return {
    label: tag.label,
    ...(tag.icon ? { icon: tag.icon } : {}),
    ...(tag.imageUrl ? { image_url: tag.imageUrl } : {}),
  };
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
    avatar: draft.avatar ? { data_url: draft.avatar } : null,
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
