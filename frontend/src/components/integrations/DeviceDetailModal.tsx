import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ExternalLink, Info, Smartphone } from 'lucide-react';
import { Button } from '../ui/Button';
import { Modal } from '../ui/Modal';
import CatalogAssetIcon from './CatalogAssetIcon';
import IntegrationDocsDialog from './IntegrationDocsDialog';
import {
  catalogDomainOf,
  catalogEntryStatus,
  deviceCategoryLabel,
  devicePlatformLabel,
  isSafeSameOriginPath,
  localizedDisplay,
  makeTranslate,
  ownLookup,
  reasonMessage,
  routeKindLabel,
  routeSetupSteps,
  routeStatusLabel,
  validateCatalogLink,
  validateStoreLink,
} from './catalogCopy';
import type {
  CatalogCompanionApp,
  CatalogDevice,
  CatalogDeviceRoute,
  CatalogIntegrationEntry,
  CatalogLink,
} from '../../services/integrationService';

interface Props {
  device: CatalogDevice;
  integrations: CatalogIntegrationEntry[];
  onClose: () => void;
  onConnectIntegration: (entry: CatalogIntegrationEntry) => void;
  onManageEntry: (entry: CatalogIntegrationEntry) => void;
}

const LINK_LABEL_KEY: Record<string, { key: string; fallback: string }> = {
  'vendor-docs': {
    key: 'integrationCatalog.devices.linkKind.vendorDocs',
    fallback: 'Vendor documentation',
  },
  'vendor-site': {
    key: 'integrationCatalog.devices.linkKind.vendorSite',
    fallback: 'Vendor website',
  },
  'vendor-store': {
    key: 'integrationCatalog.devices.linkKind.vendorStore',
    fallback: 'Vendor app store',
  },
};

const DeviceDetailModal: React.FC<Props> = ({
  device,
  integrations,
  onClose,
  onConnectIntegration,
  onManageEntry,
}) => {
  const { t: rawT, i18n } = useTranslation();
  const t = makeTranslate(rawT);
  const [docsDomain, setDocsDomain] = useState<string | null>(null);
  const byId = useMemo(() => {
    const map = new Map<string, CatalogIntegrationEntry>();
    for (const entry of integrations) map.set(entry.id, entry);
    return map;
  }, [integrations]);

  const routes = (Array.isArray(device.routes) ? device.routes : []).filter(
    (route): route is CatalogDeviceRoute => Boolean(route) && typeof route === 'object',
  );
  const platforms = (['android', 'ios'] as const).filter((platform) =>
    routes.some((route) => route.platform === platform),
  );
  const deviceLinks = (Array.isArray(device.links) ? device.links : [])
    .map((link) => ({ link, href: validateCatalogLink(link as CatalogLink) }))
    .filter((item): item is { link: CatalogLink; href: string } => Boolean(item.href));

  const renderLink = (link: CatalogLink, href: string) => {
    const label = ownLookup(LINK_LABEL_KEY, link.kind);
    return (
      <li key={href}>
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          data-testid="device-external-link"
          className="inline-flex items-center gap-1 text-xs font-medium text-blue-600 hover:underline dark:text-blue-400"
        >
          <ExternalLink className="h-3 w-3" aria-hidden="true" />
          {label ? t(label.key, label.fallback) : link.kind}
        </a>
      </li>
    );
  };

  const renderRoute = (route: CatalogDeviceRoute, index: number) => {
    const app = device.companionApps
      ? ownLookup(device.companionApps as Record<string, CatalogCompanionApp>, route.platform)
      : undefined;
    const storeHref =
      app && typeof app.storeUrl === 'string'
        ? validateStoreLink(app.storeUrl, route.platform, app.packageId)
        : null;
    const entry = route.integrationId ? byId.get(route.integrationId) : undefined;
    const entryStatus = entry ? catalogEntryStatus(entry) : null;
    const entryDisplay = entry ? localizedDisplay(entry.display, i18n?.language ?? 'en') : null;
    const entryTitle = entryDisplay?.title || (entry ? t('integrationCatalog.catalog.untitled', 'Integration') : '');
    const isCloud = route.kind === 'cloud';
    const isIos = route.platform === 'ios';
    const cloudAvailable =
      isCloud &&
      route.status === 'supported' &&
      Boolean(entry) &&
      Boolean(entryStatus?.canInstall);
    const cloudPlanned =
      isCloud &&
      !cloudAvailable &&
      route.status !== 'no_public_api' &&
      (!entry || entry.availability === 'planned' || route.status === 'planned');

    return (
      <li
        key={`${route.platform}-${route.kind}-${index}`}
        data-testid={`device-route-${route.platform}-${route.kind}`}
        className="rounded-xl border border-gray-200 p-3 dark:border-dark-border"
      >
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-semibold text-gray-900 dark:text-white">
            {routeKindLabel(route.kind, t)}
          </span>
          <span className="inline-flex items-center rounded-full border border-gray-200 px-2 py-0.5 text-xs text-gray-700 dark:border-dark-border dark:text-gray-200">
            {routeStatusLabel(route.status, t)}
          </span>
        </div>

        {route.status === 'no_public_api' ? (
          <p className="mt-2 text-xs text-gray-600 dark:text-gray-300">
            {t(
              'integrationCatalog.devices.noPublicApiDetail',
              'No public patient-facing API is available for this route, so there is nothing to connect.',
            )}
          </p>
        ) : (
          <p className="mt-2 text-xs text-gray-600 dark:text-gray-300">
            {routeSetupSteps(route.kind, t)}
          </p>
        )}

        {route.kind === 'health_connect' && route.status === 'via_relay' && (
          <p className="mt-1.5 text-xs text-gray-500 dark:text-gray-400">
            {app
              ? t(
                  'integrationCatalog.devices.relayHint',
                  '{{app}} writes to Health Connect; Health Assistant reads Health Connect.',
                  { app: app.packageId },
                )
              : t(
                  'integrationCatalog.devices.relayHintGeneric',
                  'The vendor app writes to Health Connect; Health Assistant reads Health Connect.',
                )}
          </p>
        )}

        {!isCloud && app && (
          <div className="mt-3 rounded-lg bg-gray-50 p-2.5 dark:bg-dark-bg">
            <p className="flex items-center gap-1.5 text-xs font-semibold text-gray-800 dark:text-gray-100">
              <Smartphone className="h-3.5 w-3.5" aria-hidden="true" />
              {t('integrationCatalog.devices.companionApp', 'Companion app')}
            </p>
            <p className="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
              {t('integrationCatalog.devices.companionAppPackage', 'Package: {{packageId}}', {
                packageId: app.packageId,
              })}
            </p>
            {storeHref && (
              <a
                href={storeHref}
                target="_blank"
                rel="noopener noreferrer"
                data-testid={`device-store-link-${route.platform}`}
                className="mt-1 inline-flex items-center gap-1 text-xs font-medium text-blue-600 hover:underline dark:text-blue-400"
              >
                <ExternalLink className="h-3 w-3" aria-hidden="true" />
                {t('integrationCatalog.devices.storeLink', 'Open app store page')}
              </a>
            )}
          </div>
        )}

        {isCloud && cloudAvailable && entry && entryStatus && isIos && (
          <p
            className="mt-2 text-xs text-gray-500 dark:text-gray-400"
            data-testid="device-ios-cloud-info"
          >
            {t(
              'integrationCatalog.devices.iosCloudInfo',
              'The {{name}} cloud connector runs on the server and can be connected from the web or Android. The iOS app is not available yet.',
              { name: entryTitle },
            )}
          </p>
        )}

        {isCloud && cloudAvailable && entry && entryStatus && !isIos && (
          <div className="mt-3">
            <Button
              size="sm"
              data-testid={`device-cloud-connect-${entry.id}`}
              onClick={() =>
                entryStatus.installed ? onManageEntry(entry) : onConnectIntegration(entry)
              }
            >
              {entryStatus.installed
                ? t('integrationCatalog.devices.cloudOpen', 'Open {{name}} settings', {
                    name: entryTitle,
                  })
                : t('integrationCatalog.devices.cloudConnect', 'Connect {{name}}', {
                    name: entryTitle,
                  })}
            </Button>
          </div>
        )}

        {isCloud && cloudPlanned && (
          <p className="mt-2 text-xs text-gray-500 dark:text-gray-400" data-testid="device-cloud-unavailable">
            {entry
              ? t(
                  'integrationCatalog.devices.cloudUnavailable',
                  '{{name}} is planned and not available in this release.',
                  { name: entryTitle },
                )
              : t(
                  'integrationCatalog.devices.cloudMissing',
                  'No connector is available for this device route yet.',
                )}
          </p>
        )}

        {isCloud &&
          entry &&
          entryStatus &&
          (entryStatus.revoked || entryStatus.incompatible) &&
          route.status !== 'no_public_api' && (
            <p className="mt-2 text-xs text-red-600 dark:text-red-400" role="status">
              {reasonMessage(entryStatus.reasonKey ?? (entryStatus.revoked ? 'revoked' : 'incompatible'), t)}
            </p>
          )}
      </li>
    );
  };

  return (
    <>
    <Modal
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={device.model}
      description={`${device.vendor} · ${deviceCategoryLabel(device.category, t)}`}
      size="lg"
      closeLabel={t('integrationCatalog.devices.close', 'Close')}
    >
      <div className="space-y-4" data-testid="device-detail-modal">
        <div className="flex items-start gap-3">
          <CatalogAssetIcon assetId={device.icon} className="h-12 w-12" iconClassName="h-5 w-5" />
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold text-gray-900 dark:text-white">
                {device.vendor}
              </span>
              <span className="text-xs text-gray-500 dark:text-gray-400">
                {deviceCategoryLabel(device.category, t)}
              </span>
              <span
                data-testid="device-availability"
                className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${
                  device.availability === 'planned'
                    ? 'bg-amber-50 text-amber-800 dark:bg-amber-900/30 dark:text-amber-200'
                    : 'bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300'
                }`}
              >
                {device.availability === 'planned'
                  ? t('integrationCatalog.devices.planned', 'Planned')
                  : t('integrationCatalog.devices.available', 'Available')}
              </span>
            </div>
            {Array.isArray(device.aliases) && device.aliases.length > 0 && (
              <p className="mt-1 text-xs text-gray-500 dark:text-gray-400">
                {t('integrationCatalog.devices.alsoKnownAs', 'Also known as: {{aliases}}', {
                  aliases: device.aliases.join(', '),
                })}
              </p>
            )}
          </div>
        </div>

        {device.notes && (
          <div>
            <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
              {t('integrationCatalog.devices.notesTitle', 'Notes')}
            </h4>
            <p className="mt-1 whitespace-pre-line text-xs text-gray-600 dark:text-gray-300">
              {device.notes}
            </p>
          </div>
        )}

        <div>
          <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
            {t('integrationCatalog.devices.routesTitle', 'Connection routes')}
          </h4>
          {routes.length === 0 ? (
            <p className="mt-1 text-xs text-gray-500 dark:text-gray-400">
              {t('integrationCatalog.devices.routesEmpty', 'No routes listed for this device.')}
            </p>
          ) : (
            <div className="mt-2 space-y-4">
              {platforms.map((platform) => (
                <div key={platform} data-testid={`device-platform-${platform}`}>
                  <div className="flex items-center gap-2">
                    <h5 className="text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400">
                      {devicePlatformLabel(platform, t)}
                    </h5>
                    {platform === 'ios' && (
                      <span className="inline-flex items-center gap-1 text-[11px] text-gray-500 dark:text-gray-400">
                        <Info className="h-3 w-3" aria-hidden="true" />
                        {t(
                          'integrationCatalog.devices.platformIosOnly',
                          'The iOS app is not available yet. iOS routes are shown for information only.',
                        )}
                      </span>
                    )}
                  </div>
                  <ul className="mt-2 space-y-2">
                    {routes
                      .map((route, index) => ({ route, index }))
                      .filter(({ route }) => route.platform === platform)
                      .map(({ route, index }) => renderRoute(route, index))}
                  </ul>
                </div>
              ))}
            </div>
          )}
        </div>

        {(deviceLinks.length > 0 ||
          integrations.some(
            (entry) =>
              routes.some((route) => route.integrationId === entry.id) &&
              ((entry.links && entry.links.length > 0) || isSafeSameOriginPath(entry.docs)),
          )) && (
          <div>
            <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
              {t('integrationCatalog.devices.linksTitle', 'More information')}
            </h4>
            <ul className="mt-1 space-y-1">
              {deviceLinks.map(({ link, href }) => renderLink(link, href))}
              {integrations
                .filter((entry) => routes.some((route) => route.integrationId === entry.id))
                .map((entry) =>
                  (Array.isArray(entry.links) ? entry.links : [])
                    .map((link) => ({ link, href: validateCatalogLink(link) }))
                    .filter((item): item is { link: CatalogLink; href: string } => Boolean(item.href))
                    .map(({ link, href }) => renderLink(link, href)),
                )}
              {integrations
                .filter(
                  (entry) =>
                    routes.some((route) => route.integrationId === entry.id) &&
                    isSafeSameOriginPath(entry.docs),
                )
                .map((entry) => (
                  <li key={`docs-${entry.id}`}>
                    <button
                      type="button"
                      data-testid="device-docs-link"
                      onClick={() => setDocsDomain(catalogDomainOf(entry.id))}
                      className="inline-flex items-center gap-1 text-xs font-medium text-blue-600 hover:underline dark:text-blue-400"
                    >
                      <ExternalLink className="h-3 w-3" aria-hidden="true" />
                      {t('integrationCatalog.flow.documentation', 'Documentation')}
                    </button>
                  </li>
                ))}
            </ul>
          </div>
        )}

        <div className="flex justify-end border-t border-gray-100 pt-3 dark:border-dark-border">
          <Button variant="outline" size="sm" onClick={onClose}>
            {t('integrationCatalog.devices.close', 'Close')}
          </Button>
        </div>
      </div>
    </Modal>
    {docsDomain && (
      <IntegrationDocsDialog domain={docsDomain} onClose={() => setDocsDomain(null)} />
    )}
    </>
  );
};

export default DeviceDetailModal;
