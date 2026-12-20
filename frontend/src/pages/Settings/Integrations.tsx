import React, { useState, useEffect, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import {
  integrationService,
  type ActiveIntegration,
  type CatalogIntegrationEntry,
  type CatalogPayload,
  type IntegrationManifest,
  type UninstallResult,
} from '../../services/integrationService';
import { Search, LayoutGrid, Plug, Settings } from 'lucide-react';
import ConfigFlowModal from '../../components/integrations/ConfigFlowModal';
import IntegrationDocsDialog from '../../components/integrations/IntegrationDocsDialog';
import BrowseIntegrationsModal from '../../components/integrations/BrowseIntegrationsModal';
import CloudCalendarsCard from '../../components/integrations/CloudCalendarsCard';
import CatalogInstallFlow from '../../components/integrations/CatalogInstallFlow';
import CatalogIntegrationsSection from '../../components/integrations/CatalogIntegrationsSection';
import DeviceCatalogSection from '../../components/integrations/DeviceCatalogSection';
import UninstallIntegrationDialog from '../../components/integrations/UninstallIntegrationDialog';
import {
  catalogDomainOf,
  catalogEntryStatus,
  errorDetailOf,
  makeTranslate,
  reasonMessage,
} from '../../components/integrations/catalogCopy';
import {
  instanceGroups,
  manifestFromCatalogEntry,
} from '../../components/integrations/integrationViews';
import {
  IntegrationInstancesList,
  type IntegrationInstanceView,
} from '../../components/ui/integrations';
import { Button } from '../../components/ui/Button';
import { NoPatientState } from '../../components/ui/NoPatientState';
import { PageHeader } from '../../components/ui/PageHeader';
import { usePatientStore } from '../../store/slices/patientSlice';

type FlowStep = 'details' | 'permissions' | 'configure';

const Integrations: React.FC = () => {
  const { t: rawT, i18n } = useTranslation();
  const t = makeTranslate(rawT);
  const { currentPatient } = usePatientStore();
  const [catalog, setCatalog] = useState<CatalogPayload | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(true);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [catalogUnavailable, setCatalogUnavailable] = useState(false);
  const [fallbackAvailable, setFallbackAvailable] = useState<IntegrationManifest[]>([]);
  const [fallbackActive, setFallbackActive] = useState<ActiveIntegration[]>([]);
  const [selectedDomain, setSelectedDomain] = useState<string | null>(null);
  const [docsDomain, setDocsDomain] = useState<string | null>(null);
  const [browseOpen, setBrowseOpen] = useState(false);
  const [flowEntry, setFlowEntry] = useState<CatalogIntegrationEntry | null>(null);
  const [flowInitialStep, setFlowInitialStep] = useState<FlowStep>('details');
  const [flowMissing, setFlowMissing] = useState<string[]>([]);
  const [installingId, setInstallingId] = useState<string | null>(null);
  const [removing, setRemoving] = useState<{ id: string; name: string } | null>(null);
  const [toggleBusyId, setToggleBusyId] = useState<string | null>(null);
  const [pageError, setPageError] = useState<string | null>(null);
  const [pageFix, setPageFix] = useState<{ label: string; onFix: () => void } | null>(null);
  const [pageStatus, setPageStatus] = useState<string | null>(null);

  const loadData = async (options: { silent?: boolean } = {}) => {
    if (!currentPatient) return;
    const silent = options.silent === true;
    if (!silent) setCatalogLoading(true);
    setCatalogError(null);
    setCatalogUnavailable(false);
    try {
      const payload = await integrationService.getCatalog(currentPatient.id);
      if (
        !payload ||
        typeof payload !== 'object' ||
        !payload.catalog ||
        !Array.isArray(payload.catalog.integrations)
      ) {
        setCatalogUnavailable(true);
        setCatalogError(
          t(
            'integrationCatalog.catalog.unavailable',
            'The official integration catalog is unavailable right now.',
          ),
        );
        setCatalog(null);
        await loadFallback(currentPatient.id);
      } else {
        setCatalog(payload);
        setFallbackAvailable([]);
        setFallbackActive([]);
      }
    } catch (error) {
      const info = errorDetailOf(error);
      const unavailable = info.code === 'catalog_unavailable' || info.status === 503;
      setCatalogUnavailable(unavailable);
      setCatalogError(
        unavailable
          ? t(
              'integrationCatalog.catalog.unavailable',
              'The official integration catalog is unavailable right now.',
            )
          : t(
              'integrationCatalog.catalog.error',
              'Could not load the official integration catalog.',
            ),
      );
      setCatalog(null);
      await loadFallback(currentPatient.id);
    } finally {
      if (!silent) setCatalogLoading(false);
    }
  };

  const loadFallback = async (patientId: string) => {
    try {
      const [availData, activeData] = await Promise.all([
        integrationService.getAvailable(),
        integrationService.getActive(patientId),
      ]);
      setFallbackAvailable(Array.isArray(availData) ? availData : []);
      setFallbackActive(Array.isArray(activeData) ? activeData : []);
    } catch (error) {
      console.error('Failed to load fallback integrations', error);
      setFallbackAvailable([]);
      setFallbackActive([]);
    }
  };

  useEffect(() => {
    void loadData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentPatient]);

  const catalogEntries = useMemo(
    () =>
      (catalog?.catalog?.integrations ?? []).filter(
        (entry): entry is CatalogIntegrationEntry =>
          Boolean(entry) && typeof entry === 'object' && typeof entry.id === 'string',
      ),
    [catalog],
  );
  const overlayInstalled = useMemo(
    () => catalog?.overlay?.installed ?? [],
    [catalog],
  );
  const catalogDevices = useMemo(() => {
    const devices = catalog?.catalog?.devices?.devices;
    return Array.isArray(devices) ? devices.filter((device) => Boolean(device) && typeof device.id === 'string') : [];
  }, [catalog]);

  const manifests = useMemo(
    () => catalogEntries.map((entry) => manifestFromCatalogEntry(entry, i18n?.language)),
    [catalogEntries, i18n?.language],
  );
  const activeForGroups = catalog ? overlayInstalled : fallbackActive;
  const availableForGroups = catalog ? manifests : fallbackAvailable;
  const groups = useMemo(
    () => instanceGroups(activeForGroups, availableForGroups),
    [activeForGroups, availableForGroups],
  );

  const statusesForEntry = (entry: CatalogIntegrationEntry): string[] => {
    const domain = catalogDomainOf(entry.id);
    return overlayInstalled
      .filter((instance) => instance.domain === domain)
      .map((instance) => String(instance.status ?? ''));
  };

  const openFlow = (
    entry: CatalogIntegrationEntry,
    step: FlowStep = 'details',
    missing: string[] = [],
  ) => {
    setFlowEntry(entry);
    setFlowInitialStep(step);
    setFlowMissing(missing);
    setInstallingId(entry.installed ? null : entry.id);
  };

  const handleToggleEnabled = async (
    instance: IntegrationInstanceView,
    enabled: boolean,
  ) => {
    if (!currentPatient) return;
    setToggleBusyId(instance.id);
    setPageError(null);
    setPageFix(null);
    setPageStatus(null);
    try {
      if (enabled) {
        await integrationService.resumeIntegration(instance.id, currentPatient.id);
      } else {
        await integrationService.pauseIntegration(instance.id, currentPatient.id);
      }
      setPageStatus(
        enabled
          ? t('integrationCatalog.list.resumed', 'Integration resumed.')
          : t('integrationCatalog.list.pausedStatus', 'Integration paused.'),
      );
      await loadData({ silent: true });
    } catch (error) {
      const info = errorDetailOf(error);
      const code = info.code ?? '';
      const message =
        info.code || info.reasonKey
          ? reasonMessage(info.reasonKey ?? info.code, t)
          : info.message ||
              t('integrationCatalog.list.toggleError', 'Could not update the integration.');
      setPageError(message);
      if (code === 'consent_required') {
        const domain = String(
          instance.metadata?.domain ?? instance.extensionId ?? '',
        );
        const entry = catalogEntries.find((item) => catalogDomainOf(item.id) === domain);
        if (entry) {
          setPageFix({
            label: t('integrationCatalog.list.reviewPermissions', 'Review permissions'),
            onFix: () => openFlow(entry, 'permissions', info.missingCapabilities ?? []),
          });
        }
      } else if (
        code === 'integration_revoked' ||
        code === 'catalog_unavailable' ||
        code === 'catalog_entry_mismatch'
      ) {
        setPageFix({
          label: t('integrationCatalog.catalog.retry', 'Try again'),
          onFix: () => {
            setPageError(null);
            setPageFix(null);
            void loadData();
          },
        });
      }
    } finally {
      setToggleBusyId(null);
    }
  };

  const handleRemoved = (_result: UninstallResult) => {
    setPageStatus(t('integrationCatalog.uninstall.removedStatus', 'Integration removed.'));
    void loadData({ silent: true });
  };

  if (!currentPatient) return <NoPatientState icon={Plug} contextKey="integrations" />;

  const header = (
    <PageHeader
      title={t('common.integrations', 'Integrations')}
      subtitle={t('integrations.subtitle', 'Manage your connected health data sources.')}
      icon={<Plug className="w-8 h-8" />}
    />
  );

  if (catalogLoading) {
    return (
      <div className="mx-auto max-w-5xl px-4 py-8">
        {header}
        <CloudCalendarsCard />
        <div
          role="status"
          aria-live="polite"
          aria-busy="true"
          className="flex min-h-[200px] items-center justify-center rounded-lg border border-gray-200 bg-white text-sm text-gray-500 shadow-sm dark:border-dark-border dark:bg-dark-surface dark:text-gray-400"
        >
          {t('integrationCatalog.catalog.loading', 'Loading official integrations…')}
        </div>
      </div>
    );
  }

  const connectedDomains = new Set(activeForGroups.map((i) => i.domain));

  return (
    <div className="mx-auto max-w-5xl px-4 py-8">
      {header}

      <CloudCalendarsCard />

      {catalogError && (
        <div
          role="alert"
          aria-live="assertive"
          data-testid="catalog-unavailable-banner"
          className="mb-6 flex flex-wrap items-start justify-between gap-3 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200"
        >
          <div>
            <p className="font-medium">{catalogError}</p>
            {catalogUnavailable && (
              <p className="mt-0.5 text-xs">
                {t(
                  'integrationCatalog.catalog.unavailableHint',
                  'You can still manage integrations already installed on this server.',
                )}
              </p>
            )}
            {catalogUnavailable && (
              <p className="mt-0.5 text-xs">
                {t(
                  'integrationCatalog.catalog.fallbackNotice',
                  'Showing integrations already installed on this server.',
                )}
              </p>
            )}
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => void loadData()}
            data-testid="catalog-banner-retry"
          >
            {t('integrationCatalog.catalog.retry', 'Try again')}
          </Button>
        </div>
      )}

      {pageError && (
        <div
          role="alert"
          aria-live="assertive"
          data-testid="integrations-page-error"
          className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300"
        >
          <span>{pageError}</span>
          {pageFix && (
            <Button variant="outline" size="sm" onClick={pageFix.onFix} data-testid="integrations-page-error-fix">
              {pageFix.label}
            </Button>
          )}
        </div>
      )}
      <div aria-live="polite" className="mb-4 min-h-0 text-sm text-emerald-700 dark:text-emerald-300" data-testid="integrations-page-status">
        {pageStatus}
      </div>

      {catalog && (
        <>
          <div className="mb-8 overflow-hidden rounded-lg border border-gray-200 bg-white shadow-sm dark:border-dark-border dark:bg-dark-surface">
            <div className="border-b border-gray-200 px-4 py-5 dark:border-dark-border sm:px-6">
              <h2 className="text-lg font-semibold text-gray-900 dark:text-white">
                {t('integrationCatalog.catalog.yourTitle', 'Your Integrations')}
              </h2>
              <p className="mt-1 text-sm text-gray-500 dark:text-gray-400">
                {t('integrations.subtitle', 'Manage your connected health data sources.')}
              </p>
            </div>
            <div className="px-4 py-4 sm:px-6">
              <IntegrationInstancesList
                groups={groups}
                busy={toggleBusyId !== null}
                labels={{
                  emptyLabel: t('integrations.list.empty', 'No active integrations found.'),
                  enableAriaLabel: t('integrations.list.enableAria', 'Enable'),
                  tombstoneLabel: t('integrations.list.remove', 'Remove'),
                  parkedLabel: t('integrationCatalog.status.paused', 'Paused'),
                  conditionLabels: {
                    'needs-config': t('integrations.list.needsConfig', 'needs config'),
                    'needs-secret': t('integrations.list.needsSecret', 'needs secret'),
                  },
                  lastSuccessLabel: t('integrations.list.lastSynced', 'Last synced'),
                  failuresLabel: t('integrations.list.failures', 'consecutive failures'),
                  statusLabels: {
                    ok: t('integrations.list.statusOk', 'Connected'),
                    degraded: t('integrations.list.statusDegraded', 'Degraded'),
                    failing: t('integrations.list.statusFailing', 'Error — requires attention'),
                    stale: t('integrations.list.statusStale', 'Pending setup'),
                  },
                }}
                onToggleEnabled={(instance, enabled) =>
                  void handleToggleEnabled(instance, enabled)
                }
                onTombstone={(instance) =>
                  setRemoving({
                    id: instance.id,
                    name: instance.name,
                  })
                }
                renderInstanceActions={(instance) => (
                  <Link
                    to={`/settings/integrations/${instance.id}`}
                    className="inline-flex items-center rounded-sm border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 shadow-xs hover:bg-gray-50 focus:outline-hidden dark:border-gray-600 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-700"
                  >
                    <Settings className="mr-1 h-4 w-4" aria-hidden="true" />
                    {t('integrations.list.details', 'Details')}
                  </Link>
                )}
              />
            </div>
          </div>

          <CatalogIntegrationsSection
            entries={catalogEntries}
            overlayInstalled={overlayInstalled}
            installingId={installingId}
            onOpenEntry={(entry) => openFlow(entry, 'details')}
          />

          <DeviceCatalogSection
            devices={catalogDevices}
            integrations={catalogEntries}
            onConnectIntegration={(entry) => openFlow(entry, 'details')}
          />
        </>
      )}

      {!catalog && catalogError && (
        <>
          <div className="mb-8 overflow-hidden rounded-lg border border-gray-200 bg-white shadow-sm dark:border-dark-border dark:bg-dark-surface">
            <div className="border-b border-gray-200 px-4 py-5 dark:border-dark-border sm:px-6">
              <h2 className="text-lg font-semibold text-gray-900 dark:text-white">
                {t('integrationCatalog.catalog.yourTitle', 'Your Integrations')}
              </h2>
            </div>
            <div className="px-4 py-4 sm:px-6">
              <IntegrationInstancesList
                groups={groups}
                busy={toggleBusyId !== null}
                labels={{
                  emptyLabel: t('integrations.list.empty', 'No active integrations found.'),
                  enableAriaLabel: t('integrations.list.enableAria', 'Enable'),
                  tombstoneLabel: t('integrations.list.remove', 'Remove'),
                  parkedLabel: t('integrationCatalog.status.paused', 'Paused'),
                  conditionLabels: {
                    'needs-config': t('integrations.list.needsConfig', 'needs config'),
                    'needs-secret': t('integrations.list.needsSecret', 'needs secret'),
                  },
                  lastSuccessLabel: t('integrations.list.lastSynced', 'Last synced'),
                  failuresLabel: t('integrations.list.failures', 'consecutive failures'),
                  statusLabels: {
                    ok: t('integrations.list.statusOk', 'Connected'),
                    degraded: t('integrations.list.statusDegraded', 'Degraded'),
                    failing: t('integrations.list.statusFailing', 'Error — requires attention'),
                    stale: t('integrations.list.statusStale', 'Pending setup'),
                  },
                }}
                onToggleEnabled={(instance, enabled) =>
                  void handleToggleEnabled(instance, enabled)
                }
                onTombstone={(instance) => setRemoving({ id: instance.id, name: instance.name })}
                renderInstanceActions={(instance) => (
                  <Link
                    to={`/settings/integrations/${instance.id}`}
                    className="inline-flex items-center rounded-sm border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 shadow-xs hover:bg-gray-50 focus:outline-hidden dark:border-gray-600 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-700"
                  >
                    <Settings className="mr-1 h-4 w-4" aria-hidden="true" />
                    {t('integrations.list.details', 'Details')}
                  </Link>
                )}
              />
            </div>
          </div>

          <div className="rounded-lg border border-gray-200 bg-white shadow-sm dark:border-dark-border dark:bg-dark-surface">
            <div className="flex flex-col justify-between gap-4 p-6 sm:flex-row sm:items-center sm:p-8">
              <div className="flex items-start gap-4">
                <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl bg-blue-50 dark:bg-blue-900/30">
                  <LayoutGrid className="h-6 w-6 text-blue-600 dark:text-blue-400" aria-hidden="true" />
                </div>
                <div>
                  <h2 className="text-xl font-bold text-gray-900 dark:text-white">
                    {t('integrations.browse.title', 'Browse & Connect')}
                  </h2>
                  <p className="mt-1 text-sm text-gray-500 dark:text-gray-400">
                    {t(
                      'integrationCatalog.catalog.fallbackBrowseHint',
                      'Browse integrations already installed on this server.',
                    )}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setBrowseOpen(true)}
                className="inline-flex shrink-0 items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white shadow-xs transition-colors hover:bg-blue-700"
              >
                <Search className="h-4 w-4" aria-hidden="true" />
                {t('integrations.browse.title', 'Browse & Connect')}
              </button>
            </div>
          </div>
        </>
      )}

      {removing && (
        <UninstallIntegrationDialog
          integrationId={removing.id}
          patientId={currentPatient.id}
          name={removing.name}
          onClose={() => setRemoving(null)}
          onRemoved={handleRemoved}
        />
      )}

      <BrowseIntegrationsModal
        open={browseOpen}
        available={fallbackAvailable}
        connectedDomains={connectedDomains}
        onClose={() => setBrowseOpen(false)}
        onAdd={(domain) => {
          setBrowseOpen(false);
          setSelectedDomain(domain);
        }}
        onDocs={(domain) => {
          setBrowseOpen(false);
          setDocsDomain(domain);
        }}
      />

      {selectedDomain && (
        <ConfigFlowModal
          domain={selectedDomain}
          onClose={() => setSelectedDomain(null)}
          onSuccess={() => {
            setSelectedDomain(null);
            void loadData({ silent: true });
          }}
          onConsentRequired={(missing) => {
            setSelectedDomain(null);
            const entry = catalogEntries.find(
              (item) => catalogDomainOf(item.id) === selectedDomain,
            );
            if (entry) openFlow(entry, 'permissions', missing);
          }}
        />
      )}

      {docsDomain && (
        <IntegrationDocsDialog
          domain={docsDomain}
          onClose={() => setDocsDomain(null)}
        />
      )}

      {flowEntry && (
        <CatalogInstallFlow
          entry={flowEntry}
          status={catalogEntryStatus(flowEntry, statusesForEntry(flowEntry))}
          initialStep={flowInitialStep}
          missingCapabilities={flowMissing}
          onClose={() => {
            setFlowEntry(null);
            setInstallingId(null);
            setFlowMissing([]);
          }}
          onChanged={() => {
            setInstallingId(null);
            void loadData({ silent: true });
          }}
        />
      )}
    </div>
  );
};

export default Integrations;
