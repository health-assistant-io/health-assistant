import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Layers, Plus } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

import {
  archivePersona,
  createPersonaForScope,
  deletePersonaForScope,
  duplicatePersona,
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
import { useAccessStore } from '../../../store/slices/accessSlice';
import {
  AdminResourceTable,
  ConfirmationModal,
  SettingsPageHeader,
  type AdminResourceColumn,
  type AdminResourceFilter,
  type AdminResourceRow,
  type AdminResourceSort,
} from './personaUi';
import { PersonaToolPolicyCard } from './PersonaToolPolicyCard';
import { scopeLabelKey, statusLabelKey } from './personaEditorModel';

const PAGE_SIZE = 25;

type PendingAction =
  | { kind: 'delete'; persona: Persona }
  | { kind: 'archive'; persona: Persona }
  | null;

function scopeBadge(scope: PersonaScope) {
  return scope === 'user'
    ? { label: 'user', variant: 'outline' as const }
    : scope === 'tenant'
      ? { label: 'tenant', variant: 'secondary' as const }
      : { label: 'system', variant: 'ai' as const };
}

function statusBadge(status: string) {
  return status === 'published'
    ? { label: status, variant: 'success' as const }
    : status === 'archived'
      ? { label: status, variant: 'outline' as const }
      : { label: status, variant: 'warning' as const };
}

function duplicateName(name: string, t: TFunction): string {
  return t('persona_editor.copy_suffix', { name }).slice(0, 40);
}

interface PersonaListPageProps {
  scope: 'user' | 'tenant' | 'system';
}

/**
 * Settings → Personas (user) and the tenant/system admin list (plan 87c
 * §4.9/§4.10). The table, header and confirmation are library components;
 * this page owns loading/error/empty state, row actions, default/lock and the
 * scope-derived route.
 */
export function PersonaListPage({ scope }: PersonaListPageProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const can = useAccessStore((state) => state.can);
  const writable = can('persona:write');

  const [personas, setPersonas] = useState<Persona[]>([]);
  const [defaultRow, setDefaultRow] = useState<PersonaDefault | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(0);
  const [sort, setSort] = useState<AdminResourceSort | null>(null);
  const [scopeFilter, setScopeFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [pending, setPending] = useState<PendingAction>(null);
  const [busy, setBusy] = useState(false);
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
      } else {
        const [rows, current] = await Promise.all([
          listAdminPersonas(scope),
          getAdminDefault(scope).catch(() => null),
        ]);
        setPersonas(rows);
        setDefaultRow(current);
      }
    } catch {
      setError(t('persona_editor.load_error'));
    } finally {
      setLoading(false);
    }
  }, [scope, t]);

  useEffect(() => {
    void load();
  }, [load]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return personas.filter((persona) => {
      if (needle) {
        const haystack = [
          persona.name,
          persona.description,
          persona.current_version?.response_language ?? '',
        ]
          .join(' ')
          .toLowerCase();
        if (!haystack.includes(needle)) return false;
      }
      if (scope === 'user' && scopeFilter !== 'all' && persona.scope !== scopeFilter) {
        return false;
      }
      if (statusFilter !== 'all' && persona.status !== statusFilter) return false;
      return true;
    });
  }, [personas, query, scope, scopeFilter, statusFilter]);

  const sorted = useMemo(() => {
    if (!sort) return filtered;
    const sign = sort.direction === 'asc' ? 1 : -1;
    return [...filtered].sort((left, right) => {
      if (sort.key === 'name') return sign * left.name.localeCompare(right.name);
      if (sort.key === 'updated_at') {
        return (
          sign *
          String(left.updated_at ?? '').localeCompare(String(right.updated_at ?? ''))
        );
      }
      return 0;
    });
  }, [filtered, sort]);

  const pageRows = sorted.slice(page * PAGE_SIZE, page * PAGE_SIZE + PAGE_SIZE);

  const columns = useMemo<AdminResourceColumn[]>(
    () => [
      { key: 'name', label: t('persona_editor.column_name'), sortable: true },
      { key: 'access', label: t('persona_editor.column_access') },
      { key: 'updated_at', label: t('persona_editor.column_updated'), sortable: true },
    ],
    [t],
  );

  const filters = useMemo<AdminResourceFilter[]>(() => {
    const list: AdminResourceFilter[] = [
      {
        key: 'status',
        label: t('persona_editor.filter_status'),
        value: statusFilter,
        options: [
          { value: 'all', label: t('persona_editor.filter_all') },
          { value: 'draft', label: t('persona_editor.status_draft') },
          { value: 'published', label: t('persona_editor.status_published') },
          { value: 'archived', label: t('persona_editor.status_archived') },
        ],
      },
    ];
    if (scope === 'user') {
      list.unshift({
        key: 'scope',
        label: t('persona_editor.filter_scope'),
        value: scopeFilter,
        options: [
          { value: 'all', label: t('persona_editor.filter_all') },
          { value: 'user', label: t('persona_editor.scope_user') },
          { value: 'tenant', label: t('persona_editor.scope_tenant') },
          { value: 'system', label: t('persona_editor.scope_system') },
        ],
      });
    }
    return list;
  }, [scope, scopeFilter, statusFilter, t]);

  const defaultId = defaultRow?.persona_id ?? null;
  const defaultLocked = Boolean(defaultRow?.locked);

  const rows = useMemo<AdminResourceRow[]>(
    () =>
      pageRows.map((persona) => {
        const editable = scope === 'user' ? persona.scope === 'user' : persona.status !== 'archived';
        const isDefault = defaultId === persona.id;
        return {
          id: persona.id,
          label: persona.name,
          status: {
            label: t(statusLabelKey(persona.status)),
            variant: statusBadge(persona.status).variant,
          },
          scope: {
            label: t(scopeLabelKey(persona.scope)),
            variant: scopeBadge(persona.scope).variant,
          },
          isDefault,
          cells: {
            name: (
              <div className="min-w-0">
                <p className="truncate font-medium text-slate-900 dark:text-dark-text">
                  <bdi>{persona.name}</bdi>
                </p>
                {persona.description && (
                  <p className="truncate text-xs text-slate-500 dark:text-dark-muted">
                    {persona.description}
                  </p>
                )}
              </div>
            ),
            access: (
              <span className="text-xs text-slate-500 dark:text-dark-muted">
                {editable
                  ? t('persona_editor.access_editable')
                  : t('persona_editor.access_readonly')}
              </span>
            ),
            updated_at: (
              <span className="text-xs text-slate-500 dark:text-dark-muted">
                {persona.updated_at
                  ? formatDate(new Date(persona.updated_at), 'medium')
                  : '—'}
              </span>
            ),
          },
        };
      }),
    [defaultId, pageRows, scope, t],
  );

  const runDefault = async (persona: Persona) => {
    if (!writable) return;
    setActionError(null);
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
    }
  };

  const toggleLock = async () => {
    if (scope === 'user' || !writable) return;
    setActionError(null);
    try {
      const next = await setAdminDefaultLock(scope, !defaultLocked);
      setDefaultRow(next);
    } catch {
      setActionError(t('persona_editor.lock_failed'));
    }
  };

  const duplicate = async (persona: Persona) => {
    if (!writable) return;
    setActionError(null);
    try {
      if (persona.scope === 'user' || scope === 'user') {
        const created = await duplicatePersona(persona.id);
        navigate(personaEditorPath('user', created.id));
        return;
      }
      const created = await createPersonaForScope(scope, {
        name: duplicateName(persona.name, t),
        description: persona.description,
        icon: persona.icon,
        accent: persona.accent,
        prompt_template: persona.current_version?.prompt_template ?? '',
        response_language: persona.current_version?.response_language ?? 'auto',
        language_notes: persona.current_version?.language_notes ?? '',
        tool_rules: Object.fromEntries(
          (persona.current_version?.tool_rules ?? []).map((rule) => [
            rule.tool_key,
            rule.mode,
          ]),
        ),
        template_engine: 'restricted',
      });
      navigate(personaEditorPath(scope, created.id));
    } catch {
      setActionError(t('persona_editor.duplicate_failed'));
    }
  };

  const confirmPending = async () => {
    if (!pending) return;
    setBusy(true);
    setActionError(null);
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
    }
  };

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

  return (
    <div className="min-w-0 space-y-4" data-testid={`personas-page-${scope}`}>
      <SettingsPageHeader
        icon={Layers}
        title={title}
        description={description}
        scopeLabel={
          <span className="text-xs uppercase tracking-wide text-slate-500 dark:text-dark-muted">
            {t(scopeLabelKey(scope))}
          </span>
        }
        actions={
          writable ? (
            <button
              type="button"
              onClick={() => navigate(personaEditorPath(scope))}
              className="inline-flex items-center gap-2 rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700"
            >
              <Plus className="h-4 w-4" aria-hidden />
              {t('persona_editor.new')}
            </button>
          ) : undefined
        }
      />

      {defaultRow && (
        <p className="text-sm text-slate-600 dark:text-dark-muted" role="status">
          {defaultLocked
            ? t('persona_editor.default_locked_summary')
            : t('persona_editor.default_summary', {
                scope: t(scopeLabelKey(defaultRow.scope as PersonaScope)),
              })}
        </p>
      )}

      {actionError && (
        <p className="text-sm text-red-600 dark:text-red-400" role="alert">
          {actionError}
        </p>
      )}

      <AdminResourceTable
        caption={title}
        columns={columns}
        rows={rows}
        query={query}
        page={page}
        total={sorted.length}
        pageSize={PAGE_SIZE}
        onQueryChange={(value) => {
          setQuery(value);
          setPage(0);
        }}
        sort={sort}
        onSortChange={setSort}
        filters={filters}
        onFilterChange={(key, value) => {
          if (key === 'scope') setScopeFilter(value);
          if (key === 'status') setStatusFilter(value);
          setPage(0);
        }}
        onPageChange={setPage}
        rowActions={(row) => {
          const persona = personas.find((entry) => entry.id === row.id);
          if (!persona) return null;
          const editable = scope === 'user' ? persona.scope === 'user' : persona.status !== 'archived';
          const isDefault = defaultId === persona.id;
          return (
            <div className="flex flex-wrap items-center justify-end gap-1">
              <button
                type="button"
                onClick={() => navigate(personaEditorPath(scope, persona.id))}
                className="rounded-md px-2 py-1 text-xs font-medium text-blue-700 hover:bg-blue-50 dark:text-blue-300 dark:hover:bg-blue-900/20"
              >
                {editable ? t('common.edit') : t('persona_editor.view')}
              </button>
              {writable && !isDefault && persona.status !== 'archived' && (
                <button
                  type="button"
                  onClick={() => void runDefault(persona)}
                  className="rounded-md px-2 py-1 text-xs text-slate-600 hover:bg-slate-100 dark:text-dark-muted dark:hover:bg-dark-border"
                >
                  {t('persona_editor.make_default')}
                </button>
              )}
              {writable && isDefault && scope !== 'user' && (
                <button
                  type="button"
                  onClick={() => void toggleLock()}
                  className="rounded-md px-2 py-1 text-xs text-slate-600 hover:bg-slate-100 dark:text-dark-muted dark:hover:bg-dark-border"
                >
                  {defaultLocked
                    ? t('persona_editor.unlock_default')
                    : t('persona_editor.lock_default')}
                </button>
              )}
              {writable && persona.copyable && persona.status !== 'archived' && (
                <button
                  type="button"
                  onClick={() => void duplicate(persona)}
                  className="rounded-md px-2 py-1 text-xs text-slate-600 hover:bg-slate-100 dark:text-dark-muted dark:hover:bg-dark-border"
                >
                  {t('persona_editor.duplicate')}
                </button>
              )}
              {writable && scope !== 'user' && persona.status !== 'archived' && (
                <button
                  type="button"
                  onClick={() => setPending({ kind: 'archive', persona })}
                  className="rounded-md px-2 py-1 text-xs text-amber-700 hover:bg-amber-50 dark:text-amber-400 dark:hover:bg-amber-900/20"
                >
                  {t('persona_editor.archive')}
                </button>
              )}
              {writable && (
                <button
                  type="button"
                  onClick={() => setPending({ kind: 'delete', persona })}
                  className="rounded-md px-2 py-1 text-xs text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-900/20"
                >
                  {t('persona_editor.delete')}
                </button>
              )}
            </div>
          );
        }}
        loading={loading}
        error={error}
        onRetry={() => void load()}
        labels={{
          searchLabel: t('persona_editor.search_label'),
          searchPlaceholder: t('persona_editor.search_placeholder'),
          filtersLabel: t('persona_editor.filters'),
          actions: t('persona_editor.actions'),
          status: t('persona_editor.column_status'),
          scope: t('persona_editor.column_scope'),
          defaultBadge: t('persona_editor.default_badge'),
          empty: t('persona_editor.empty'),
          emptyFiltered: t('persona_editor.empty_filtered'),
          loading: t('persona_editor.loading'),
          resultCount: (shown, total) =>
            t('persona_editor.result_count', { shown, total }),
          retry: t('persona_editor.retry'),
          previousPage: t('persona_editor.previous_page'),
          nextPage: t('persona_editor.next_page'),
          page: (current, totalPages) =>
            t('persona_editor.page_of', { page: current, total: totalPages }),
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
}
