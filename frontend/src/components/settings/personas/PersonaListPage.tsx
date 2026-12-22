import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Layers, Lock, LockOpen, Plus } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import {
  archivePersona,
  deletePersonaForScope,
  duplicatePersona,
  duplicatePersonaForScope,
  getAdminDefault,
  getPersonaBootstrap,
  listAdminPersonas,
  listPersonas,
  personaErrorDetail,
  setAdminDefault,
  setAdminDefaultLock,
  setPersonaDefault,
  type Persona,
  type PersonaDefault,
  type PersonaScope,
} from '../../../api/personas';
import { personaEditorPath } from '../../../config/settingsRoutes';
import { formatDate } from '../../../lib/dateFormats';
import { avatarDisplayFields, toLibraryTag } from '../../../lib/personaMedia';
import { findLocaleOption, localeLabel } from '../../../lib/uiLanguages';
import { useAccessStore } from '../../../store/slices/accessSlice';
import {
  Badge,
  Button,
  Combobox,
  ConfirmationModal,
  PersonaCardGrid,
  PersonaTagChip,
  SearchInput,
  SettingsPageHeader,
  matchesPersonaQuery,
  personaMatchesTags,
  uniquePersonaTags,
  type PersonaCardItem,
} from './personaUi';
import { PersonaToolPolicyCard } from './PersonaToolPolicyCard';
import {
  accentByName,
  iconByName,
  personaCanDuplicate,
  scopeLabelKey,
  statusLabelKey,
} from './personaEditorModel';

const PAGE_SIZE = 25;

type PendingAction =
  | { kind: 'delete'; persona: Persona }
  | { kind: 'archive'; persona: Persona }
  | null;

function cardScope(scope: PersonaScope): PersonaCardItem['scope'] {
  if (scope === 'user') return 'user';
  if (scope === 'tenant') return 'organization';
  return 'system';
}

function replyLanguageOf(persona: Persona): string | undefined {
  const code = persona.current_version?.response_language;
  if (!code || code === 'auto') return undefined;
  return localeLabel(code)?.nativeName ?? findLocaleOption(code)?.nativeName ?? code;
}

interface PersonaListPageProps {
  scope: 'user' | 'tenant' | 'system';
}

/**
 * Settings → Personas (user) and the tenant/system admin list (plan 87c
 * §4.9/§4.10, plan 247 §3). Cards, confirmation and header are library
 * components; this page owns loading/error/empty state, row actions,
 * filtering/paging, default/lock and the scope-derived route.
 */
export function PersonaListPage({ scope }: PersonaListPageProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const can = useAccessStore((state) => state.can);
  const writable = can('persona:write');
  const roles = useAccessStore((state) => state.roles);
  const canReadSystemPersonas = roles.includes('SYSTEM_ADMIN');

  const [personas, setPersonas] = useState<Persona[]>([]);
  const [defaultRow, setDefaultRow] = useState<PersonaDefault | null>(null);
  const [inheritedSystemDefault, setInheritedSystemDefault] =
    useState<PersonaDefault | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(0);
  const [scopeFilter, setScopeFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [showAllTags, setShowAllTags] = useState(false);
  const [pending, setPending] = useState<PendingAction>(null);
  const [busy, setBusy] = useState(false);
  const [busyAction, setBusyAction] = useState<{
    id: string;
    action: string;
  } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (scope === 'user') {
        const [rows, bootstrap] = await Promise.all([
          listPersonas(),
          getPersonaBootstrap().catch(() => null),
        ]);
        setPersonas(rows);
        setDefaultRow(bootstrap?.default ?? null);
        setInheritedSystemDefault(null);
      } else {
        const [rows, current, system] = await Promise.all([
          listAdminPersonas(scope),
          getAdminDefault(scope, { skipAuthzToast: true }).catch(() => null),
          scope === 'tenant' && canReadSystemPersonas
            ? getAdminDefault('system', { skipAuthzToast: true }).catch(() => null)
            : Promise.resolve(null),
        ]);
        setPersonas(rows);
        setDefaultRow(current);
        setInheritedSystemDefault(system);
      }
    } catch {
      setError(t('persona_editor.load_error'));
    } finally {
      setLoading(false);
    }
  }, [scope, t, canReadSystemPersonas]);

  useEffect(() => {
    void load();
  }, [load]);

  const tagCatalog = useMemo(
    () =>
      uniquePersonaTags(
        personas.map((persona) => ({
          tags: (persona.tags ?? []).map(toLibraryTag),
        })),
      ),
    [personas],
  );

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return personas.filter((persona) => {
      if (scope === 'user' && scopeFilter !== 'all' && persona.scope !== scopeFilter) {
        return false;
      }
      if (statusFilter !== 'all' && persona.status !== statusFilter) return false;
      const card = {
        name: persona.name,
        description: persona.description,
        replyLanguage: replyLanguageOf(persona),
        statusLabel: t(statusLabelKey(persona.status)),
        tags: (persona.tags ?? []).map(toLibraryTag),
      };
      if (needle && !matchesPersonaQuery(card, needle)) return false;
      if (
        selectedTags.length > 0 &&
        !personaMatchesTags(card, selectedTags.map((tag) => tag.trim().toLowerCase()), 'any')
      ) {
        return false;
      }
      return true;
    });
  }, [personas, query, scope, scopeFilter, selectedTags, statusFilter, t]);

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount - 1);
  const pageRows = useMemo(
    () => filtered.slice(safePage * PAGE_SIZE, safePage * PAGE_SIZE + PAGE_SIZE),
    [filtered, safePage],
  );

  useEffect(() => {
    if (page !== safePage) setPage(safePage);
  }, [page, safePage]);

  const defaultId = defaultRow?.persona_id ?? null;
  const defaultLocked = Boolean(defaultRow?.locked);
  const effectiveDefault = defaultRow ?? inheritedSystemDefault;
  const inheritedFromSystem =
    scope === 'tenant' && inheritedSystemDefault?.persona_id && !defaultRow?.persona_id
      ? inheritedSystemDefault
      : null;

  const cards = useMemo<PersonaCardItem[]>(
    () =>
      pageRows.map((persona) => {
        const editable =
          scope === 'user' ? persona.scope === 'user' : persona.status !== 'archived';
        const isDefault = defaultId === persona.id;
        const draftPending = scope !== 'user' && persona.has_draft;
        const archive = persona.status === 'archived';
        return {
          id: persona.id,
          name: persona.name,
          description: persona.description,
          scope: cardScope(persona.scope),
          icon: iconByName(persona.icon),
          accent: accentByName(persona.accent),
          ...avatarDisplayFields(persona.avatar),
          tags: (persona.tags ?? []).map(toLibraryTag),
          isDefault,
          defaultLocked: isDefault && defaultLocked,
          rowLocked: !editable,
          copyable: personaCanDuplicate(persona, scope),
          archived: archive,
          unavailable: false,
          replyLanguage: replyLanguageOf(persona),
          statusLabel: draftPending
            ? t('persona_editor.draft_pending')
            : t(statusLabelKey(persona.status)),
          statusTone: archive ? 'neutral' : draftPending || persona.status !== 'published' ? 'warning' : 'success',
          meta: persona.updated_at
            ? t('persona_editor.updated_meta', {
                date: formatDate(new Date(persona.updated_at), 'medium'),
              })
            : undefined,
        };
      }),
    [defaultId, defaultLocked, pageRows, scope, t],
  );

  const runDefault = async (persona: Persona) => {
    if (!writable) return;
    setActionError(null);
    setBusyAction({ id: persona.id, action: 'default' });
    try {
      const next =
        scope === 'user'
          ? await setPersonaDefault(persona.id)
          : await setAdminDefault(scope, persona.id);
      setDefaultRow(next);
    } catch (err) {
      const detail = personaErrorDetail(err);
      setActionError(
        detail?.code === 'default_locked'
          ? t('ai_chat.persona.default_locked')
          : t('persona_editor.default_failed'),
      );
    } finally {
      setBusyAction(null);
    }
  };

  const toggleLock = async (persona: Persona) => {
    if (scope === 'user' || !writable) return;
    setActionError(null);
    setBusyAction({
      id: persona.id,
      action: defaultLocked ? 'unlock' : 'lock',
    });
    try {
      const next = await setAdminDefaultLock(scope, !defaultLocked, persona.id);
      setDefaultRow(next);
    } catch {
      setActionError(t('persona_editor.lock_failed'));
    } finally {
      setBusyAction(null);
    }
  };

  const duplicate = async (persona: Persona) => {
    if (!writable) return;
    setActionError(null);
    setBusyAction({ id: persona.id, action: 'duplicate' });
    try {
      if (scope === 'user') {
        const created = await duplicatePersona(persona.id);
        navigate(personaEditorPath('user', created.id));
        return;
      }
      const created = await duplicatePersonaForScope(scope, persona.id);
      navigate(personaEditorPath(scope, created.id));
    } catch {
      setActionError(t('persona_editor.duplicate_failed'));
    } finally {
      setBusyAction(null);
    }
  };

  const confirmPending = async () => {
    if (!pending) return;
    setBusy(true);
    setActionError(null);
    setBusyAction({
      id: pending.persona.id,
      action: pending.kind === 'delete' ? 'delete' : 'archive',
    });
    try {
      if (pending.kind === 'delete') {
        await deletePersonaForScope(scope, pending.persona.id);
      } else {
        await archivePersona(scope as 'tenant' | 'system', pending.persona.id);
      }
      setPending(null);
      await load();
    } catch {
      setActionError(
        pending.kind === 'delete'
          ? t('persona_editor.delete_failed')
          : t('persona_editor.archive_failed'),
      );
    } finally {
      setBusy(false);
      setBusyAction(null);
    }
  };

  const clearFilters = () => {
    setQuery('');
    setScopeFilter('all');
    setStatusFilter('all');
    setSelectedTags([]);
    setPage(0);
  };

  const hasFilters =
    query.trim().length > 0 ||
    selectedTags.length > 0 ||
    statusFilter !== 'all' ||
    (scope === 'user' && scopeFilter !== 'all');

  const title =
    scope === 'user'
      ? t('persona_editor.list_title')
      : scope === 'tenant'
        ? t('persona_editor.admin_tenant_title')
        : t('persona_editor.admin_system_title');
  const description =
    scope === 'user'
      ? t('persona_editor.list_subtitle')
      : scope === 'tenant'
        ? t('persona_editor.admin_tenant_subtitle')
        : t('persona_editor.admin_system_subtitle');

  const visibleTags = showAllTags ? tagCatalog : tagCatalog.slice(0, 6);
  const hiddenTagCount = tagCatalog.length - visibleTags.length;

  const toolbar = (
    <div className="flex min-w-0 flex-col gap-2">
      <SearchInput
        value={query}
        onChange={(value) => {
          setQuery(value);
          setPage(0);
        }}
        placeholder={t('persona_editor.search_placeholder')}
        ariaLabel={t('persona_editor.search_label')}
        clearLabel={t('persona_editor.clear_search')}
      />
      <div className="flex flex-wrap items-end gap-2">
        {scope === 'user' && (
          <div className="w-44 min-w-0 max-sm:w-full">
            <Combobox
              id="persona-list-scope-filter"
              label={t('persona_editor.filter_scope')}
              options={[
                { value: 'all', label: t('persona_editor.filter_all') },
                { value: 'user', label: t('persona_editor.scope_user') },
                { value: 'tenant', label: t('persona_editor.scope_tenant') },
                { value: 'system', label: t('persona_editor.scope_system') },
              ]}
              value={scopeFilter}
              onChange={(value) => {
                setScopeFilter(value);
                setPage(0);
              }}
            />
          </div>
        )}
        <div className="w-44 min-w-0 max-sm:w-full">
          <Combobox
            id="persona-list-status-filter"
            label={t('persona_editor.filter_status')}
            options={[
              { value: 'all', label: t('persona_editor.filter_all') },
              { value: 'draft', label: t('persona_editor.status_draft') },
              { value: 'published', label: t('persona_editor.status_published') },
              { value: 'archived', label: t('persona_editor.status_archived') },
            ]}
            value={statusFilter}
            onChange={(value) => {
              setStatusFilter(value);
              setPage(0);
            }}
          />
        </div>
        {hasFilters && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={clearFilters}
            className="max-sm:min-h-11"
          >
            {t('persona_editor.clear_filters')}
          </Button>
        )}
      </div>
      {tagCatalog.length > 0 && (
        <div
          role="group"
          aria-label={t('persona_editor.filter_tags')}
          className="flex flex-col gap-1"
        >
          <div className="flex flex-wrap items-center gap-1">
            {visibleTags.map((tag) => {
              const active = selectedTags.includes(tag.label);
              return (
                <button
                  key={tag.label}
                  type="button"
                  aria-pressed={active}
                  onClick={() => {
                    setSelectedTags((current) =>
                      current.includes(tag.label)
                        ? current.filter((label) => label !== tag.label)
                        : [...current, tag.label],
                    );
                    setPage(0);
                  }}
                  className={`inline-flex cursor-pointer items-center rounded-full border px-0.5 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--as-focus-ring)] motion-reduce:transition-none max-sm:min-h-11 ${
                    active
                      ? 'border-[var(--as-primary)] bg-[color-mix(in_srgb,var(--as-primary)_12%,transparent)]'
                      : 'border-[var(--as-border)] bg-[var(--as-surface)]'
                  }`}
                >
                  <PersonaTagChip
                    tag={tag}
                    className="border-0 bg-transparent px-1 text-inherit"
                  />
                </button>
              );
            })}
            {tagCatalog.length > 6 && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                aria-expanded={showAllTags}
                onClick={() => setShowAllTags((value) => !value)}
                className="max-sm:min-h-11"
              >
                {showAllTags
                  ? t('persona_editor.show_fewer_tags')
                  : t('persona_editor.show_all_tags', { count: tagCatalog.length })}
                {!showAllTags && hiddenTagCount > 0 ? ` (+${hiddenTagCount})` : ''}
              </Button>
            )}
            {selectedTags.length > 0 && (
              <Badge variant="secondary">
                {t('persona_editor.tags_selected', { count: selectedTags.length })}
              </Badge>
            )}
          </div>
        </div>
      )}
    </div>
  );

  const footer = (
    <div className="flex flex-wrap items-center justify-between gap-2 pt-3">
      <span className="text-xs text-[var(--as-muted-fg)]">
        {t('persona_editor.result_count', {
          from: filtered.length === 0 ? 0 : safePage * PAGE_SIZE + 1,
          to: filtered.length === 0 ? 0 : Math.min(filtered.length, safePage * PAGE_SIZE + PAGE_SIZE),
          total: filtered.length,
        })}
      </span>
      {pageCount > 1 ? (
        <div className="flex items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={safePage <= 0}
            onClick={() => setPage((current) => Math.max(0, current - 1))}
            className="max-sm:min-h-11"
          >
            {t('persona_editor.previous_page')}
          </Button>
          <span className="text-xs text-[var(--as-muted-fg)]">
            {t('persona_editor.page_of', { page: safePage + 1, total: pageCount })}
          </span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={safePage >= pageCount - 1}
            onClick={() => setPage((current) => Math.min(pageCount - 1, current + 1))}
            className="max-sm:min-h-11"
          >
            {t('persona_editor.next_page')}
          </Button>
        </div>
      ) : null}
    </div>
  );

  return (
    <div className="min-w-0 space-y-4" data-testid={`personas-page-${scope}`}>
      <SettingsPageHeader
        icon={Layers}
        title={title}
        description={description}
        scopeLabel={
          <span className="text-xs uppercase tracking-wide text-[var(--as-muted-fg)]">
            {t(scopeLabelKey(scope))}
          </span>
        }
        actions={
          writable ? (
            <Button
              type="button"
              onClick={() => navigate(personaEditorPath(scope))}
              className="gap-2 max-sm:min-h-11"
            >
              <Plus className="size-4" aria-hidden />
              {t('persona_editor.new')}
            </Button>
          ) : undefined
        }
      />

      {effectiveDefault && (
        <p className="text-sm text-[var(--as-muted-fg)]" role="status">
          {effectiveDefault.locked
            ? t('persona_editor.default_locked_summary')
            : t('persona_editor.default_summary', {
                scope: t(scopeLabelKey(effectiveDefault.scope as PersonaScope)),
              })}
          {inheritedFromSystem
            ? ` ${t('persona_editor.default_inherited_system')}`
            : ''}
        </p>
      )}

      {actionError && (
        <p className="text-sm text-[var(--as-danger)]" role="alert">
          {actionError}
        </p>
      )}

      <PersonaCardGrid
        personas={cards}
        onOpen={(item) => navigate(personaEditorPath(scope, item.id))}
        onCreate={
          writable ? () => navigate(personaEditorPath(scope)) : undefined
        }
        onRetry={() => void load()}
        onSetDefault={
          writable && !defaultLocked ? (item) => void runDefaultById(item.id) : undefined
        }
        onDuplicate={writable ? (item) => void duplicateById(item.id) : undefined}
        onDelete={
          writable ? (item) => openPending('delete', item.id) : undefined
        }
        onArchive={
          writable && scope !== 'user'
            ? (item) => openPending('archive', item.id)
            : undefined
        }
        onPublish={
          writable && scope !== 'user'
            ? (item) =>
                navigate(`${personaEditorPath(scope, item.id)}?publish=1`)
            : undefined
        }
        onVersionHistory={
          scope !== 'user'
            ? (item) =>
                navigate(`${personaEditorPath(scope, item.id)}?history=1#persona-section-history`)
            : undefined
        }
        renderActions={(item) => {
          if (
            scope === 'user' ||
            !writable ||
            defaultId !== item.id ||
            defaultRow?.persona_id !== item.id
          ) {
            return null;
          }
          const archived = personas.find((row) => row.id === item.id)?.status === 'archived';
          if (archived) return null;
          return (
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label={
                defaultLocked
                  ? t('persona_editor.unlock_default')
                  : t('persona_editor.lock_default')
              }
              title={
                defaultLocked
                  ? t('persona_editor.unlock_default')
                  : t('persona_editor.lock_default')
              }
              loading={busyAction?.id === item.id && (busyAction.action === 'lock' || busyAction.action === 'unlock')}
              disabled={busyAction?.id === item.id}
              className="size-8 max-sm:size-11"
              onClick={() => {
                const found = personas.find((row) => row.id === item.id);
                if (found) void toggleLock(found);
              }}
            >
              {defaultLocked ? (
                <LockOpen className="size-4" aria-hidden />
              ) : (
                <Lock className="size-4" aria-hidden />
              )}
            </Button>
          );
        }}
        busyAction={(item) =>
          busyAction?.id === item.id ? busyAction.action : null
        }
        loading={loading}
        error={error}
        toolbar={toolbar}
        footer={filtered.length > 0 ? footer : undefined}
        emptyLabel={t('persona_editor.empty')}
        labels={{
          gridLabel: title,
          loading: t('persona_editor.loading'),
          empty: t('persona_editor.empty'),
          emptyDescription: t('persona_editor.empty_description'),
          noResults: t('persona_editor.empty_filtered'),
          noResultsDescription: t('persona_editor.empty_filtered_hint'),
          create: t('persona_editor.new'),
          retry: t('persona_editor.retry'),
          clearFilters: t('persona_editor.clear_filters'),
          clearSearch: t('persona_editor.clear_search'),
          searchLabel: t('persona_editor.search_label'),
          searchPlaceholder: t('persona_editor.search_placeholder'),
          filterByTags: t('persona_editor.filter_tags'),
          tagsCount: (count) => t('persona_editor.tags_selected', { count }),
          tagChipLabel: (tag) => tag.label,
          showAllTags: (count) => t('persona_editor.show_all_tags', { count }),
          showFewerTags: t('persona_editor.show_fewer_tags'),
          actionsNamed: (name) => t('persona_editor.actions_named', { name }),
          editNamed: (name) => t('persona_editor.edit_named', { name }),
          openNamed: (name) => t('persona_editor.edit_named', { name }),
          viewNamed: (name) => t('persona_editor.view_named', { name }),
          duplicateNamed: (name) => t('persona_editor.duplicate_named', { name }),
          defaultNamed: (name) => t('persona_editor.default_named', { name }),
          deleteNamed: (name) => t('persona_editor.delete_named', { name }),
          archiveNamed: (name) => t('persona_editor.archive_named', { name }),
          publishNamed: (name) => t('persona_editor.publish_named', { name }),
          lockNamed: (name) => t('persona_editor.lock_named', { name }),
          unlockNamed: (name) => t('persona_editor.unlock_named', { name }),
          historyNamed: (name) => t('persona_editor.history_named', { name }),
          scopeLabel: (cardScopeValue) => t(`persona_editor.scope_${cardScopeValue === 'organization' ? 'tenant' : cardScopeValue === 'builtin' ? 'system' : cardScopeValue}`),
          defaultBadge: t('persona_editor.default_badge'),
          importedBadge: t('persona_editor.imported_badge'),
          archivedBadge: t('persona_editor.status_archived'),
          unavailableBadge: t('ai_chat.persona.unavailable'),
          managedByOrg: t('ai_chat.persona.managed_by_org'),
          rowLocked: t('persona_editor.access_readonly'),
          replyLanguage: (language) =>
            t('persona_editor.replies_in', { language }),
          secondaryOverflow: (count) =>
            t('persona_editor.secondary_overflow', { count }),
        }}
      />

      {scope !== 'user' && <PersonaToolPolicyCard scope={scope} />}

      <ConfirmationModal
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open) setPending(null);
        }}
        title={
          pending?.kind === 'archive'
            ? t('persona_editor.archive_title')
            : t('persona_editor.delete_title')
        }
        description={
          pending?.kind === 'archive'
            ? t('persona_editor.archive_body')
            : t('persona_editor.delete_body')
        }
        destructive
        busy={busy}
        confirmLabel={
          pending?.kind === 'archive'
            ? t('persona_editor.archive')
            : t('persona_editor.delete')
        }
        cancelLabel={t('common.cancel')}
        typedEcho={
          pending
            ? {
                label: t('persona_editor.confirm_name', { name: pending.persona.name }),
                expected: pending.persona.name,
                inputLabel: t('persona_editor.name'),
                mismatchLabel: t('persona_editor.confirm_mismatch'),
              }
            : undefined
        }
        onConfirm={() => void confirmPending()}
      />
    </div>
  );

  function runDefaultById(id: string) {
    const found = personas.find((row) => row.id === id);
    if (found) return runDefault(found);
    return Promise.resolve();
  }

  function duplicateById(id: string) {
    const found = personas.find((row) => row.id === id);
    if (found) return duplicate(found);
    return Promise.resolve();
  }

  function openPending(kind: 'delete' | 'archive', id: string) {
    const found = personas.find((row) => row.id === id);
    if (found) setPending({ kind, persona: found });
  }
}
