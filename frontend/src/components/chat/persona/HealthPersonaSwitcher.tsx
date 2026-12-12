import React, {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
} from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import {
  Activity,
  Brain,
  ClipboardList,
  HeartPulse,
  ShieldCheck,
  Sparkles,
  Stethoscope,
  type LucideIcon,
} from 'lucide-react';

import {
  findLanguage,
  findLocaleOption,
  PersonaSwitcher,
  type PersonaAccent,
  type PersonaItem,
  type PersonaSwitcherLabels,
} from '../../ui/persona';
import type { Persona, PersonaScope } from '../../../api/personas';
import { usePersonaControllerContext } from './usePersonaController';

export interface HealthPersonaSwitcherHandle {
  open: () => void;
}

const ICONS: Record<string, LucideIcon> = {
  sparkles: Sparkles,
  stethoscope: Stethoscope,
  clipboard: ClipboardList,
  'clipboard-list': ClipboardList,
  heart: HeartPulse,
  'heart-pulse': HeartPulse,
  activity: Activity,
  brain: Brain,
  shield: ShieldCheck,
  'shield-check': ShieldCheck,
};

const ACCENTS: PersonaAccent[] = ['primary', 'ai', 'success', 'warning', 'neutral'];

function scopeOf(scope: PersonaScope): PersonaItem['scope'] {
  if (scope === 'user') return 'user';
  if (scope === 'tenant') return 'organization';
  return 'system';
}

function accentOf(accent: string): PersonaAccent {
  return (ACCENTS as string[]).includes(accent) ? (accent as PersonaAccent) : 'neutral';
}

function languageLabel(code: string | null | undefined): string | undefined {
  if (!code || code === 'auto') return undefined;
  const option = findLocaleOption(code);
  return option?.nativeName ?? findLanguage(code)?.nativeName ?? code;
}

function iconOf(persona: Persona): LucideIcon {
  return ICONS[persona.icon] ?? Sparkles;
}

function toolsSummary(persona: Persona, t: TFunction): string {
  const rules = persona.current_version?.tool_rules ?? [];
  const count = rules.filter((rule) => rule.mode !== 'inherit').length;
  return count === 0
    ? t('ai_chat.persona.no_extra_tools')
    : t('ai_chat.persona.tools_summary', { count });
}

/**
 * App adapter over the library `PersonaSwitcher` (plan 87c §4.9). Health owns
 * the personas/default/pending state (the `PersonaController`) and the labels;
 * the library owns grouping, search, dialog focus trap and row semantics.
 *
 * The page and the drawer both render this same adapter. The `/persona`
 * command asks the mounted instance to open through `requestOpen()`; the
 * imperative `open()` is a test/consumer affordance.
 */
export const HealthPersonaSwitcher = forwardRef<
  HealthPersonaSwitcherHandle,
  { surface: 'page' | 'drawer'; size?: 'sm' | 'md'; className?: string }
>(function HealthPersonaSwitcher({ surface, size = 'md', className }, ref) {
  const persona = usePersonaControllerContext();
  const { t } = useTranslation();
  const rootRef = useRef<HTMLDivElement>(null);

  const openPicker = useCallback(() => {
    const trigger = rootRef.current?.querySelector<HTMLButtonElement>(
      '[data-as="persona-trigger"]',
    );
    if (trigger && !trigger.disabled) {
      trigger.click();
    }
  }, []);

  useImperativeHandle(ref, () => ({ open: openPicker }), [openPicker]);

  const lastSignal = useRef(persona.openSignal);
  useEffect(() => {
    if (persona.openSignal !== lastSignal.current) {
      lastSignal.current = persona.openSignal;
      openPicker();
    }
  }, [persona.openSignal, openPicker]);

  const items = useMemo<PersonaItem[]>(
    () =>
      persona.personas.map((row) => ({
        id: row.id,
        name: row.name,
        description: row.description,
        scope: scopeOf(row.scope),
        icon: iconOf(row),
        accent: accentOf(row.accent),
        isDefault: persona.defaultPersona?.persona_id === row.id,
        defaultLocked:
          Boolean(persona.defaultPersona?.locked) &&
          persona.defaultPersona?.persona_id === row.id,
        rowLocked: row.scope !== 'user',
        copyable: row.copyable,
        archived: row.status === 'archived',
        unavailable: false,
        replyLanguage: languageLabel(row.current_version?.response_language),
        toolsSummary: toolsSummary(row, t),
      })),
    [persona.personas, persona.defaultPersona, t],
  );

  const labels = useMemo<Partial<PersonaSwitcherLabels>>(
    () => ({
      trigger: (name) => t('ai_chat.persona.trigger', { name }),
      triggerEmpty: t('ai_chat.persona.trigger_empty'),
      pendingNote: (name) => t('ai_chat.persona.pending_note', { name }),
      panelTitle: t('ai_chat.persona.panel_title'),
      panelDescription: t('ai_chat.persona.panel_description'),
      searchLabel: t('ai_chat.persona.search_label'),
      searchPlaceholder: t('ai_chat.persona.search_placeholder'),
      empty: t('ai_chat.persona.empty'),
      emptyQuery: (query) => t('ai_chat.persona.empty_query', { query }),
      clearSearch: t('ai_chat.persona.clear_search'),
      loading: t('ai_chat.persona.loading'),
      retry: t('ai_chat.persona.retry'),
      currentBadge: t('ai_chat.persona.current'),
      defaultBadge: t('ai_chat.persona.default'),
      pendingBadge: t('ai_chat.persona.pending'),
      archivedBadge: t('ai_chat.persona.archived'),
      unavailableBadge: t('ai_chat.persona.unavailable'),
      managedByOrg: t('ai_chat.persona.managed_by_org'),
      rowLocked: t('ai_chat.persona.row_locked'),
      makeDefault: (name) => t('ai_chat.persona.make_default', { name }),
      duplicate: (name) => t('ai_chat.persona.duplicate', { name }),
      scopeLabel: (scope) => t(`ai_chat.persona.scope.${scope}`),
      rowLabel: (name, scope) => t('ai_chat.persona.row_label', { name, scope }),
      replyLanguage: (language) => t('ai_chat.persona.reply_language', { language }),
      searchToNarrow: t('ai_chat.persona.search_to_narrow'),
    }),
    [t],
  );

  const icons = useMemo(() => ({ trigger: Sparkles }), []);

  if (!persona.enabled) return null;

  const drawerTone =
    surface === 'drawer'
      ? '[&_[data-as=persona-trigger]]:text-white [&_[data-as=persona-trigger]]:hover:bg-white/10 [&_[data-as=persona-trigger]_bdi]:text-white [&_[data-as=persona-trigger]_svg]:text-white/70 [&_[data-as=persona-trigger]]:focus-visible:outline-white'
      : '';

  return (
    <div
      ref={rootRef}
      data-testid={`persona-switcher-${surface}`}
      className={`min-w-0 ${drawerTone} ${className ?? ''}`}
    >
      <PersonaSwitcher
        personas={items}
        currentId={persona.activeId}
        pendingId={persona.pendingId}
        onSelect={(item) => void persona.select(item.id)}
        onSetDefault={
          persona.offline ? undefined : (item) => void persona.makeDefault(item.id)
        }
        loading={persona.loading}
        error={persona.listError}
        onRetry={() => void persona.reload()}
        disabled={persona.offline}
        disabledReason={t('ai_chat.persona.offline')}
        size={size}
        labels={labels}
        icons={icons}
      />
    </div>
  );
});

/**
 * The header identity slot the page and drawer mount (plan 87 UX §3): the
 * library trigger + picker in the chat header, never the conversation title.
 */
export const PersonaHeaderIdentity = HealthPersonaSwitcher;
