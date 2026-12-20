import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Search, Smartphone } from 'lucide-react';
import CatalogAssetIcon from './CatalogAssetIcon';
import DeviceDetailModal from './DeviceDetailModal';
import {
  DEVICE_CATEGORIES,
  deviceCategoryLabel,
  devicePlatformLabel,
  makeTranslate,
  routeKindLabel,
  routeStatusLabel,
} from './catalogCopy';
import type {
  CatalogDevice,
  CatalogDeviceRoute,
  CatalogIntegrationEntry,
} from '../../services/integrationService';

interface Props {
  devices: CatalogDevice[];
  integrations: CatalogIntegrationEntry[];
  loading?: boolean;
  error?: string | null;
  onConnectIntegration: (entry: CatalogIntegrationEntry) => void;
  onManageEntry: (entry: CatalogIntegrationEntry) => void;
}

const DeviceCatalogSection: React.FC<Props> = ({
  devices,
  integrations,
  loading = false,
  error = null,
  onConnectIntegration,
  onManageEntry,
}) => {
  const { t: rawT } = useTranslation();
  const t = makeTranslate(rawT);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<string>('all');
  const [selected, setSelected] = useState<CatalogDevice | null>(null);

  const normalizedQuery = query.trim().toLowerCase();

  const filtered = useMemo(() => {
    return devices.filter((device) => {
      if (category !== 'all' && device.category !== category) return false;
      if (!normalizedQuery) return true;
      const haystack = [
        device.model,
        device.vendor,
        device.id,
        ...(Array.isArray(device.aliases) ? device.aliases : []),
      ]
        .filter((part): part is string => typeof part === 'string')
        .join(' ')
        .toLowerCase();
      return haystack.includes(normalizedQuery);
    });
  }, [devices, category, normalizedQuery]);

  const groups = useMemo(() => {
    const known = new Set<string>(DEVICE_CATEGORIES);
    const order: string[] = [...DEVICE_CATEGORIES];
    for (const device of filtered) {
      if (!known.has(device.category)) {
        known.add(device.category);
        order.push(device.category);
      }
    }
    return order
      .map((cat) => ({
        category: cat,
        devices: filtered.filter((device) => device.category === cat),
      }))
      .filter((group) => group.devices.length > 0);
  }, [filtered]);

  const routeSummary = (route: CatalogDeviceRoute) =>
    `${devicePlatformLabel(route.platform, t)}: ${routeKindLabel(route.kind, t)} — ${routeStatusLabel(route.status, t)}`;

  return (
    <section
      aria-labelledby="device-catalog-heading"
      data-testid="device-catalog-section"
      className="mb-8 rounded-lg border border-gray-200 bg-white shadow-sm dark:border-dark-border dark:bg-dark-surface"
    >
      <div className="border-b border-gray-200 px-4 py-5 dark:border-dark-border sm:px-6">
        <div className="flex items-start gap-3">
          <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-blue-50 dark:bg-blue-900/30">
            <Smartphone className="h-5 w-5 text-blue-600 dark:text-blue-400" aria-hidden="true" />
          </div>
          <div>
            <h2
              id="device-catalog-heading"
              className="text-lg font-semibold text-gray-900 dark:text-white"
            >
              {t('integrationCatalog.devices.title', 'Devices')}
            </h2>
            <p className="mt-0.5 text-sm text-gray-500 dark:text-gray-400">
              {t(
                'integrationCatalog.devices.subtitle',
                'Find how a device connects to Health Assistant on each platform.',
              )}
            </p>
          </div>
        </div>
      </div>

      <div className="space-y-4 px-4 py-4 sm:px-6">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <div className="flex-1">
            <label
              htmlFor="device-catalog-search"
              className="mb-1 block text-xs font-medium text-gray-700 dark:text-gray-200"
            >
              {t('integrationCatalog.devices.searchLabel', 'Search devices')}
            </label>
            <div className="relative">
              <Search
                className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400"
                aria-hidden="true"
              />
              <input
                id="device-catalog-search"
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder={t(
                  'integrationCatalog.devices.searchPlaceholder',
                  'Search by name, brand or model',
                )}
                className="w-full rounded-lg border border-gray-200 bg-white py-2 pl-9 pr-3 text-sm text-gray-900 focus:border-blue-500 focus:outline-hidden focus:ring-2 focus:ring-blue-500/20 dark:border-dark-border dark:bg-dark-bg dark:text-dark-text"
              />
            </div>
          </div>
          <div className="sm:w-64">
            <label
              htmlFor="device-catalog-category"
              className="mb-1 block text-xs font-medium text-gray-700 dark:text-gray-200"
            >
              {t('integrationCatalog.devices.categoryFilter', 'Device category')}
            </label>
            <select
              id="device-catalog-category"
              value={category}
              onChange={(event) => setCategory(event.target.value)}
              className="w-full rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-hidden focus:ring-2 focus:ring-blue-500/20 dark:border-dark-border dark:bg-dark-bg dark:text-dark-text"
            >
              <option value="all">
                {t('integrationCatalog.devices.allCategories', 'All categories')}
              </option>
              {DEVICE_CATEGORIES.map((cat) => (
                <option key={cat} value={cat}>
                  {deviceCategoryLabel(cat, t)}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div aria-live="polite" className="text-xs text-gray-500 dark:text-gray-400" data-testid="device-catalog-count">
          {loading
            ? t('integrationCatalog.devices.loading', 'Loading devices…')
            : t('integrationCatalog.devices.resultCount', 'Showing {{shown}} of {{total}} devices', {
                shown: filtered.length,
                total: devices.length,
              })}
        </div>

        {loading ? (
          <div role="status" className="py-8 text-center text-sm text-gray-500 dark:text-gray-400">
            {t('integrationCatalog.devices.loading', 'Loading devices…')}
          </div>
        ) : error ? (
          <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300">
            {error}
          </div>
        ) : devices.length === 0 ? (
          <p className="py-8 text-center text-sm text-gray-500 dark:text-gray-400" data-testid="device-catalog-empty">
            {t('integrationCatalog.devices.empty', 'No devices in the catalog.')}
          </p>
        ) : filtered.length === 0 ? (
          <p className="py-8 text-center text-sm text-gray-500 dark:text-gray-400" data-testid="device-catalog-no-matches">
            {t('integrationCatalog.devices.noMatches', 'No matching devices.')}
          </p>
        ) : (
          <div className="space-y-5">
            {groups.map((group) => (
              <div key={group.category} data-testid={`device-group-${group.category}`}>
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400">
                  {deviceCategoryLabel(group.category, t)}
                </h3>
                <ul className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {group.devices.map((device) => (
                    <li key={device.id}>
                      <button
                        type="button"
                        onClick={() => setSelected(device)}
                        aria-label={t('integrationCatalog.devices.viewDetails', 'View details for {{name}}', {
                          name: device.model,
                        })}
                        data-testid={`device-card-${device.id}`}
                        className="flex h-full w-full items-start gap-3 rounded-xl border border-gray-200 p-3 text-left transition-colors hover:border-blue-300 hover:bg-blue-50/40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 dark:border-dark-border dark:hover:border-blue-800 dark:hover:bg-blue-900/10"
                      >
                        <CatalogAssetIcon
                          assetId={device.icon}
                          className="h-10 w-10"
                          iconClassName="h-4 w-4"
                        />
                        <span className="min-w-0 flex-1">
                          <span className="block text-sm font-semibold text-gray-900 dark:text-white">
                            {device.model}
                          </span>
                          <span className="block text-xs text-gray-500 dark:text-gray-400">
                            {device.vendor}
                            {' · '}
                            {deviceCategoryLabel(device.category, t)}
                          </span>
                          <span className="mt-1 flex flex-wrap gap-1">
                            <span
                              className={`inline-flex rounded-full px-1.5 py-0.5 text-[10px] font-medium ${
                                device.availability === 'planned'
                                  ? 'bg-amber-50 text-amber-800 dark:bg-amber-900/30 dark:text-amber-200'
                                  : 'bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300'
                              }`}
                            >
                              {device.availability === 'planned'
                                ? t('integrationCatalog.devices.planned', 'Planned')
                                : t('integrationCatalog.devices.available', 'Available')}
                            </span>
                            {(Array.isArray(device.routes) ? device.routes : []).slice(0, 2).map((route, index) => (
                              <span
                                key={`${route.platform}-${route.kind}-${index}`}
                                className="inline-flex rounded-full border border-gray-200 px-1.5 py-0.5 text-[10px] text-gray-600 dark:border-dark-border dark:text-gray-300"
                              >
                                {routeSummary(route)}
                              </span>
                            ))}
                          </span>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </div>

      {selected && (
        <DeviceDetailModal
          device={selected}
          integrations={integrations}
          onClose={() => setSelected(null)}
          onConnectIntegration={(entry) => {
            setSelected(null);
            onConnectIntegration(entry);
          }}
          onManageEntry={(entry) => {
            setSelected(null);
            onManageEntry(entry);
          }}
        />
      )}
    </section>
  );
};

export default DeviceCatalogSection;
