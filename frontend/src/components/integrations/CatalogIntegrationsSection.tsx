import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, ArrowRight, CheckCircle2, PauseCircle, Search } from 'lucide-react';
import { Button } from '../ui/Button';
import CatalogAssetIcon from './CatalogAssetIcon';
import {
  catalogDomainOf,
  catalogEntryStatus,
  localizedDisplay,
  makeTranslate,
  reasonMessage,
  stateLabel,
} from './catalogCopy';
import type {
  ActiveIntegration,
  CatalogIntegrationEntry,
} from '../../services/integrationService';

interface Props {
  entries: CatalogIntegrationEntry[];
  overlayInstalled: ActiveIntegration[];
  installingId?: string | null;
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  onOpenEntry: (entry: CatalogIntegrationEntry) => void;
  onManageEntry: (entry: CatalogIntegrationEntry) => void;
}

const CatalogIntegrationsSection: React.FC<Props> = ({
  entries,
  overlayInstalled,
  installingId = null,
  loading = false,
  error = null,
  onRetry,
  onOpenEntry,
  onManageEntry,
}) => {
  const { t: rawT, i18n } = useTranslation();
  const t = makeTranslate(rawT);
  const [query, setQuery] = useState('');

  const normalized = query.trim().toLowerCase();
  const statusesByDomain = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const instance of overlayInstalled) {
      const rows = map.get(instance.domain) ?? [];
      if (typeof instance.status === 'string') rows.push(instance.status);
      map.set(instance.domain, rows);
    }
    return map;
  }, [overlayInstalled]);

  const decorated = useMemo(
    () =>
      entries.map((entry) => {
        const display = localizedDisplay(entry.display, i18n?.language ?? 'en');
        const title = display.title || t('integrationCatalog.catalog.untitled', 'Integration');
        const status = catalogEntryStatus(
          entry,
          statusesByDomain.get(catalogDomainOf(entry.id)) ?? [],
        );
        const searchText = [title, display.summary, display.description, entry.id, ...(entry.capabilities ?? [])]
          .filter((part): part is string => typeof part === 'string')
          .join(' ')
          .toLowerCase();
        return { entry, display, title, status, searchText };
      }),
    [entries, statusesByDomain, i18n?.language, t],
  );

  const visible = normalized
    ? decorated.filter((item) => item.searchText.includes(normalized))
    : decorated;

  return (
    <section
      aria-labelledby="official-catalog-heading"
      data-testid="catalog-integrations-section"
      className="mb-8 overflow-hidden rounded-lg border border-gray-200 bg-white shadow-sm dark:border-dark-border dark:bg-dark-surface"
    >
      <div className="border-b border-gray-200 px-4 py-5 dark:border-dark-border sm:px-6">
        <h2
          id="official-catalog-heading"
          className="text-lg font-semibold text-gray-900 dark:text-white"
        >
          {t('integrationCatalog.catalog.title', 'Official integrations')}
        </h2>
        <p className="mt-1 text-sm text-gray-500 dark:text-gray-400">
          {t(
            'integrationCatalog.catalog.subtitle',
            'Install official integrations from the signed catalog.',
          )}
        </p>
      </div>

      <div className="space-y-4 px-4 py-4 sm:px-6">
        {loading ? (
          <div
            role="status"
            aria-live="polite"
            aria-busy="true"
            data-testid="catalog-loading"
            className="py-8 text-center text-sm text-gray-500 dark:text-gray-400"
          >
            {t('integrationCatalog.catalog.loading', 'Loading official integrations…')}
          </div>
        ) : error ? (
          <div
            role="alert"
            aria-live="assertive"
            data-testid="catalog-error"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300"
          >
            <span>{error}</span>
            {onRetry && (
              <Button variant="outline" size="sm" onClick={onRetry} data-testid="catalog-retry">
                {t('integrationCatalog.catalog.retry', 'Try again')}
              </Button>
            )}
          </div>
        ) : entries.length === 0 ? (
          <p
            data-testid="catalog-empty"
            className="py-8 text-center text-sm text-gray-500 dark:text-gray-400"
          >
            {t('integrationCatalog.catalog.empty', 'No integrations in the catalog yet.')}
          </p>
        ) : (
          <>
            <div>
              <label
                htmlFor="catalog-search"
                className="mb-1 block text-xs font-medium text-gray-700 dark:text-gray-200"
              >
                {t('integrationCatalog.catalog.searchLabel', 'Search official integrations')}
              </label>
              <div className="relative max-w-md">
                <Search
                  className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400"
                  aria-hidden="true"
                />
                <input
                  id="catalog-search"
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={t(
                    'integrationCatalog.catalog.searchPlaceholder',
                    'Search integrations',
                  )}
                  className="w-full rounded-lg border border-gray-200 bg-white py-2 pl-9 pr-3 text-sm text-gray-900 focus:border-blue-500 focus:outline-hidden focus:ring-2 focus:ring-blue-500/20 dark:border-dark-border dark:bg-dark-bg dark:text-dark-text"
                />
              </div>
            </div>

            {visible.length === 0 ? (
              <p
                data-testid="catalog-no-matches"
                className="py-6 text-center text-sm text-gray-500 dark:text-gray-400"
              >
                {t('integrationCatalog.catalog.noMatches', 'No matching integrations.')}
              </p>
            ) : (
              <ul className="grid grid-cols-1 gap-3 md:grid-cols-2">
                {visible.map(({ entry, display, title, status }) => {
                  const installing = installingId === entry.id;
                  const unavailable = status.revoked || status.incompatible || status.planned;
                  const reasonKey =
                    status.reasonKey ??
                    (status.revoked ? 'revoked' : status.incompatible ? 'incompatible' : null);
                  const isManage = status.installed && !unavailable;
                  const actionLabel = isManage
                    ? t('integrationCatalog.catalog.manage', 'Manage')
                    : t('integrationCatalog.catalog.install', 'Install');
                  return (
                    <li key={entry.id}>
                      <article
                        data-testid={`catalog-entry-${entry.id}`}
                        className="flex h-full flex-col gap-3 rounded-xl border border-gray-200 p-4 dark:border-dark-border"
                      >
                        <div className="flex items-start gap-3">
                          <CatalogAssetIcon
                            assetId={entry.icon}
                            className="h-11 w-11"
                            iconClassName="h-5 w-5"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <h3 className="text-sm font-semibold text-gray-900 dark:text-white">
                                {title}
                              </h3>
                              {entry.version && (
                                <span className="text-[11px] text-gray-500 dark:text-gray-400">
                                  {entry.version}
                                </span>
                              )}
                            </div>
                            {display.summary && (
                              <p className="mt-1 text-xs text-gray-600 dark:text-gray-300">
                                {display.summary}
                              </p>
                            )}
                            <div className="mt-2 flex flex-wrap items-center gap-1.5">
                              <span
                                data-testid={`catalog-state-${entry.id}`}
                                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                  status.state === 'installed'
                                    ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300'
                                    : status.state === 'paused' ||
                                        status.state === 'planned' ||
                                        status.state === 'pending'
                                      ? 'bg-amber-50 text-amber-800 dark:bg-amber-900/30 dark:text-amber-200'
                                      : status.revoked ||
                                          status.incompatible ||
                                          status.failed ||
                                          status.state === 'expired'
                                        ? 'bg-red-50 text-red-700 dark:bg-red-900/30 dark:text-red-300'
                                        : 'border border-gray-200 text-gray-700 dark:border-dark-border dark:text-gray-200'
                                }`}
                              >
                                {status.state === 'installed' && (
                                  <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
                                )}
                                {status.state === 'paused' && (
                                  <PauseCircle className="h-3 w-3" aria-hidden="true" />
                                )}
                                {stateLabel(installing ? 'installing' : status.state, t)}
                              </span>
                              {status.updateAvailable && (
                                <span
                                  data-testid={`t1-update-badge-${entry.id}`}
                                  className="inline-flex items-center rounded-full border border-blue-200 px-2 py-0.5 text-[11px] font-medium text-blue-700 dark:border-blue-900/40 dark:text-blue-300"
                                >
                                  {t(
                                    'integrationCatalog.status.updateAvailableShort',
                                    'Core upgrade needed',
                                  )}
                                </span>
                              )}
                            </div>
                          </div>
                        </div>

                        {status.updateAvailable && (
                          <p
                            role="status"
                            data-testid={`t1-update-notice-${entry.id}`}
                            className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-xs text-blue-800 dark:border-blue-900/40 dark:bg-blue-900/20 dark:text-blue-200"
                          >
                            {t(
                              'integrationCatalog.status.updateAvailable',
                              'Newer version in the catalog — requires a core upgrade.',
                            )}{' '}
                            {t(
                              'integrationCatalog.catalog.updateNoticeHint',
                              'Bundled integrations update with a core upgrade. There is no in-place update.',
                            )}
                          </p>
                        )}

                        {entry.catalogMismatch && (
                          <p
                            className="flex items-start gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200"
                            data-testid={`catalog-mismatch-${entry.id}`}
                          >
                            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                            <span>
                              {t(
                                'integrationCatalog.catalog.mismatchNotice',
                                'Catalog details did not match the bundled integration; using the bundled version.',
                              )}
                            </span>
                          </p>
                        )}

                        {unavailable && (
                          <p
                            className="text-xs text-red-700 dark:text-red-300"
                            data-testid={`catalog-unavailable-${entry.id}`}
                            role="status"
                          >
                            {status.planned
                              ? t('integrationCatalog.status.planned', 'Planned')
                              : reasonMessage(reasonKey, t)}
                          </p>
                        )}

                        <div className="mt-auto flex items-center justify-end">
                          <Button
                            size="sm"
                            variant={unavailable ? 'outline' : 'default'}
                            disabled={unavailable || installing}
                            onClick={() =>
                              isManage ? onManageEntry(entry) : onOpenEntry(entry)
                            }
                            data-testid={`catalog-action-${entry.id}`}
                          >
                            {actionLabel}
                            <ArrowRight className="ml-1.5 h-3.5 w-3.5" aria-hidden="true" />
                          </Button>
                        </div>
                      </article>
                    </li>
                  );
                })}
              </ul>
            )}
          </>
        )}
      </div>
    </section>
  );
};

export default CatalogIntegrationsSection;
