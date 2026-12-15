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

import {
  findLanguage,
  findLocaleOption,
  PersonaSwitcher,
  type PersonaAccent,
  type PersonaItem,
  type PersonaSwitcherLabels,
  type PersonaTag,
} from '../../ui/persona';
import type { Persona, PersonaScope, PersonaTag as ApiPersonaTag } from '../../../api/personas';
import { usePersonaControllerContext } from './usePersonaController';

export interface HealthPersonaSwitcherHandle {
  open: () => void;
}

/** Contract icon vocabulary (mirrored from the editor palette). */
const ICONS: Record<string, LucideIcon> = {
  sparkles: Sparkles,
  compass: Compass,
  briefcase: Briefcase,
  'graduation-cap': GraduationCap,
  'heart-pulse': HeartPulse,
  search: Search,
  focus: Focus,
  'book-open': BookOpen,
  'message-circle': MessageCircle,
  wand: WandSparkles,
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

/** API snake_case tags -> library camelCase tags. */
function mapTags(tags: ApiPersonaTag[] | undefined): PersonaTag[] {
  return (tags ?? []).map((tag) => ({
    label: tag.label,
    ...(tag.icon ? { icon: tag.icon } : {}),
    ...(tag.image_url ? { imageUrl: tag.image_url } : {}),
  }));
}

function toolsSummary(persona: Persona, t: TFunction): string {
  const rules = persona.current_version?.tool_rules ?? [];
  const count = rules.filter((rule) => rule.mode !== 'inherit').length;
  return count === 0
    ? t('ai_chat.persona.no_extra_tools')
    : t('ai_chat.persona.tools_summary', { count });
}

/**
 * App adapter over the library `PersonaSwitcher` (plan 87c §4.9, plan 247
 * §3). Health owns the personas/default/pending state (the
 * `PersonaController`) and the labels; the library owns grouping, search,
 * tag filters, dialog focus trap and row semantics.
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

  const items = useMemo<PersonaItem[]>(() => {
    const catalog = persona.toolCatalog ?? [];
    const availableToolKeys = new Set(
      catalog
        .filter((tool) => tool.persona_selectable && tool.available && !tool.always_on)
        .map((tool) => tool.tool_key),
    );
    return persona.personas.map((row) => {
      const rules = row.current_version?.tool_rules ?? [];
      let lost: string[] = [];
      if (catalog.length > 0) {
        lost = rules
          .filter((rule) => rule.mode !== 'inherit' && !availableToolKeys.has(rule.tool_key))
          .map((rule) => rule.tool_key);
      }
      if (
        row.id === persona.activeId &&
        (persona.unavailableTools?.length ?? 0) > 0
      ) {
        lost = [...new Set([...lost, ...(persona.unavailableTools ?? [])])];
      }
      const unavailable = row.status !== 'archived' && lost.length > 0;
      return {
        id: row.id,
        name: row.name,
        description: row.description,
        scope: scopeOf(row.scope),
        icon: iconOf(row),
        accent: accentOf(row.accent),
        avatarUrl: row.avatar?.data_url ?? undefined,
        tags: mapTags(row.tags),
        isDefault: persona.defaultPersona?.persona_id === row.id,
        defaultLocked:
          Boolean(persona.defaultPersona?.locked) &&
          persona.defaultPersona?.persona_id === row.id,
        rowLocked: row.scope !== 'user',
        copyable: row.copyable && row.status !== 'archived',
        archived: row.status === 'archived',
        unavailable,
        unavailableReason: unavailable
          ? t('ai_chat.persona.tools_unavailable_reason', {
              tools: lost.join(', '),
            })
          : undefined,
        replyLanguage: languageLabel(row.current_version?.response_language),
        toolsSummary: toolsSummary(row, t),
      };
    });
  }, [persona.personas, persona.defaultPersona, persona.toolCatalog, persona.unavailableTools, persona.activeId, t]);

  const labels = useMemo<Partial<PersonaSwitcherLabels>>(
    () => ({
      trigger: (name) => t('ai_chat.persona.trigger', { name }),
      triggerEmpty: t('ai_chat.persona.trigger_empty'),
      pendingTrigger: (name) => t('ai_chat.persona.pending_trigger', { name }),
      pendingNote: (name) => t('ai_chat.persona.pending_note', { name }),
      panelTitle: t('ai_chat.persona.panel_title'),
      panelDescription: t('ai_chat.persona.panel_description'),
      searchLabel: t('ai_chat.persona.search_label'),
      searchButton: t('ai_chat.persona.search_label'),
      infoButton: t('common.about'),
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
      manage: t('ai_chat.persona.manage'),
      create: t('ai_chat.persona.create'),
      back: t('ai_chat.persona.back'),
      scopeLabel: (scope) => t(`ai_chat.persona.scope.${scope}`),
      rowLabel: (name, scope) => t('ai_chat.persona.row_label', { name, scope }),
      replyLanguage: (language) => t('ai_chat.persona.reply_language', { language }),
      searchToNarrow: t('ai_chat.persona.search_to_narrow'),
      filterByTags: t('ai_chat.persona.filter_by_tags'),
      clearFilters: t('ai_chat.persona.clear_filters'),
      noMatchForTags: (tags) =>
        t('ai_chat.persona.no_match_for_tags', { tags: tags.join(', ') }),
      tagChipLabel: (tag) => tag.label,
      removeTag: (tag) => t('ai_chat.persona.remove_tag', { tag: tag.label }),
      tagsCount: (count) => t('ai_chat.persona.tags_count', { count }),
      showAllTags: (count) => t('ai_chat.persona.show_all_tags', { count }),
      showFewerTags: t('ai_chat.persona.show_fewer_tags'),
    }),
    [t],
  );

  const icons = useMemo(() => ({ trigger: Sparkles }), []);

  if (!persona.enabled) return null;

  return (
    <div
      ref={rootRef}
      data-testid={`persona-switcher-${surface}`}
      className={`min-w-0 ${
        surface === 'drawer' ? 'persona-switcher-on-brand' : ''
      } ${className ?? ''}`}
    >
      <PersonaSwitcher
        personas={items}
        currentId={persona.activeId}
        pendingId={persona.pendingId}
        onSelect={(item) => void persona.select(item.id)}
        onSetDefault={
          persona.offline ? undefined : (item) => void persona.makeDefault(item.id)
        }
        onCreate={persona.onCreate ? () => persona.onCreate?.() : undefined}
        onManage={persona.onManage ? () => persona.onManage?.() : undefined}
        onDuplicate={
          persona.onDuplicate
            ? (item) => void persona.onDuplicate?.(item.id)
            : undefined
        }
        loading={persona.loading}
        error={persona.listError}
        onRetry={() => void persona.reload()}
        disabled={persona.offline}
        disabledReason={t('ai_chat.persona.offline')}
        enableTagFilter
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
