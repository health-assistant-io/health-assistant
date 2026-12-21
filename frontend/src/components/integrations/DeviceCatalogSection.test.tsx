import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import DeviceCatalogSection from './DeviceCatalogSection';
import { clearCatalogAssetCache } from './CatalogAssetIcon';
import { integrationService, type CatalogDevice, type CatalogIntegrationEntry } from '../../services/integrationService';

vi.mock('./IntegrationDocsDialog', () => ({
  default: ({ domain, onClose }: { domain: string; onClose: () => void }) => (
    <div data-testid="mock-docs-dialog">
      {domain}
      <button type="button" onClick={onClose}>close docs</button>
    </div>
  ),
}));

vi.mock('../../services/integrationService', () => ({
  integrationService: {
    getCatalogAsset: vi.fn(),
  },
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    i18n: { language: 'en' },
    t: (
      key: string,
      fallbackOrOptions?: string | Record<string, unknown>,
      options?: Record<string, unknown>,
    ) => {
      const template = typeof fallbackOrOptions === 'string' ? fallbackOrOptions : key;
      const opts = typeof fallbackOrOptions === 'string' ? options : fallbackOrOptions;
      if (!opts) return template;
      return template.replace(/{{(\w+)}}/g, (_, name: string) => String(opts[name] ?? ''));
    },
  }),
}));

const integrations: CatalogIntegrationEntry[] = [
  {
    id: 'withings',
    version: '1.1.0',
    availability: 'bundled',
    display: { title: 'Withings', summary: 'Withings connector' },
    installed: false,
    enabled: false,
  },
  {
    id: 'dexcom',
    version: null,
    availability: 'planned',
    display: { title: 'Dexcom', summary: 'Planned CGM' },
    installed: false,
    enabled: false,
  },
];

const devices: CatalogDevice[] = [
  {
    id: 'galaxy-watch',
    vendor: 'samsung',
    model: 'Samsung Galaxy Watch',
    category: 'wearables',
    aliases: ['Galaxy Watch'],
    availability: 'available',
    routes: [{ platform: 'android', kind: 'health_connect', status: 'via_relay' }],
    companionApps: {
      android: {
        packageId: 'com.sec.android.app.shealth',
        storeUrl: 'https://play.google.com/store/apps/details?id=com.sec.android.app.shealth',
      },
    },
    icon: 'galaxy-watch',
  },
  {
    id: 'withings-scanwatch',
    vendor: 'withings',
    model: 'Withings ScanWatch',
    category: 'wearables',
    aliases: ['ScanWatch'],
    availability: 'available',
    routes: [
      { platform: 'android', kind: 'cloud', status: 'supported', integrationId: 'withings' },
      { platform: 'ios', kind: 'cloud', status: 'supported', integrationId: 'withings' },
      { platform: 'android', kind: 'health_connect', status: 'via_relay' },
      { platform: 'ios', kind: 'healthkit', status: 'planned' },
    ],
    companionApps: {
      android: {
        packageId: 'com.withings.wiscale2',
        storeUrl: 'https://play.google.com/store/apps/details?id=com.withings.wiscale2',
      },
    },
    icon: 'withings',
    notes: 'Withings cloud connector maps measures.',
  },
  {
    id: 'dexcom-g7',
    vendor: 'dexcom',
    model: 'Dexcom G7',
    category: 'cgm_glucose',
    aliases: ['G7'],
    availability: 'available',
    routes: [
      { platform: 'android', kind: 'cloud', status: 'planned', integrationId: 'dexcom' },
      { platform: 'ios', kind: 'cloud', status: 'planned', integrationId: 'dexcom' },
    ],
  },
  {
    id: 'freestyle-libre-2',
    vendor: 'abbott',
    model: 'FreeStyle Libre 2',
    category: 'cgm_glucose',
    aliases: ['Libre 2'],
    availability: 'planned',
    routes: [
      { platform: 'android', kind: 'cloud', status: 'no_public_api' },
      { platform: 'ios', kind: 'cloud', status: 'no_public_api' },
    ],
  },
];

function renderSection(overrides: Partial<React.ComponentProps<typeof DeviceCatalogSection>> = {}) {
  const onConnect = overrides.onConnectIntegration ?? vi.fn();
  const onManage = overrides.onManageEntry ?? vi.fn();
  const view = render(
    <DeviceCatalogSection
      devices={overrides.devices ?? devices}
      integrations={overrides.integrations ?? integrations}
      loading={overrides.loading}
      error={overrides.error}
      onConnectIntegration={onConnect}
      onManageEntry={onManage}
    />,
  );
  return { ...view, onConnect, onManage };
}

describe('DeviceCatalogSection — grouped device catalog with routes', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clearCatalogAssetCache();
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
  });

  it('groups by category, searches name/vendor/alias and filters by category', async () => {
    const user = userEvent.setup();
    const { container } = renderSection();
    expect(screen.getByTestId('device-group-wearables')).toBeTruthy();
    expect(screen.getByTestId('device-group-cgm_glucose')).toBeTruthy();
    expect(screen.getByLabelText('Search devices')).toBeTruthy();
    expect(screen.getByLabelText('Device category')).toBeTruthy();
    expect(screen.getByTestId('device-catalog-count').textContent).toContain('4');

    const order = [...container.querySelectorAll('[data-testid^="device-group-"]')].map((el) =>
      el.getAttribute('data-testid'),
    );
    expect(order[0]).toBe('device-group-wearables');
    expect(order[1]).toBe('device-group-cgm_glucose');

    await user.type(screen.getByLabelText('Search devices'), 'G7');
    expect(screen.getByTestId('device-card-dexcom-g7')).toBeTruthy();
    expect(screen.queryByTestId('device-card-galaxy-watch')).toBeNull();

    await user.clear(screen.getByLabelText('Search devices'));
    await user.type(screen.getByLabelText('Search devices'), 'samsung');
    expect(screen.getByTestId('device-card-galaxy-watch')).toBeTruthy();
    expect(screen.queryByTestId('device-card-dexcom-g7')).toBeNull();

    await user.clear(screen.getByLabelText('Search devices'));
    await user.type(screen.getByLabelText('Search devices'), 'ScanWatch');
    expect(screen.getByTestId('device-card-withings-scanwatch')).toBeTruthy();

    await user.clear(screen.getByLabelText('Search devices'));
    await user.selectOptions(screen.getByLabelText('Device category'), 'cgm_glucose');
    expect(screen.getByTestId('device-card-dexcom-g7')).toBeTruthy();
    expect(screen.getByTestId('device-card-freestyle-libre-2')).toBeTruthy();
    expect(screen.queryByTestId('device-card-galaxy-watch')).toBeNull();

    await user.type(screen.getByLabelText('Search devices'), 'no-such-device');
    expect(screen.getByTestId('device-catalog-no-matches')).toBeTruthy();
  });

  it('renders loading, error and empty states', () => {
    const first = renderSection({ loading: true });
    expect(screen.getByRole('status').textContent).toContain('Loading devices');
    first.unmount();

    const second = renderSection({ error: 'Could not load devices.' });
    expect(screen.getByRole('alert').textContent).toContain('Could not load devices.');
    second.unmount();

    renderSection({ devices: [] });
    expect(screen.getByTestId('device-catalog-empty')).toBeTruthy();
  });

  it('shows platform routes, typed setup steps, companion app link and cloud connect', async () => {
    const user = userEvent.setup();
    const { onConnect } = renderSection();
    await user.click(screen.getByTestId('device-card-withings-scanwatch'));

    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeTruthy();
    expect(screen.getByTestId('device-platform-android')).toBeTruthy();
    expect(screen.getByTestId('device-platform-ios')).toBeTruthy();
    expect(screen.getByTestId('device-platform-ios').textContent).toContain(
      'iOS routes are shown for information only',
    );
    expect(screen.getByTestId('device-route-android-health_connect').textContent).toContain(
      'Health Connect (relay)',
    );
    expect(screen.getByTestId('device-route-android-health_connect').textContent).toContain(
      'writes to Health Connect',
    );
    expect(screen.getByTestId('device-route-ios-healthkit').textContent).toContain(
      'HealthKit support arrives with the future iOS app',
    );

    const storeLink = screen.getByTestId('device-store-link-android') as HTMLAnchorElement;
    expect(storeLink.href).toBe(
      'https://play.google.com/store/apps/details?id=com.withings.wiscale2',
    );
    expect(storeLink.getAttribute('target')).toBe('_blank');
    expect(storeLink.getAttribute('rel')).toBe('noopener noreferrer');

    // Android cloud route is actionable; iOS routes are information only
    const iosRoute = screen.getByTestId('device-route-ios-cloud');
    expect(iosRoute.querySelector('[data-testid="device-cloud-connect-withings"]')).toBeNull();
    expect(iosRoute.textContent).toContain('cloud connector runs on the server');
    const connectButtons = screen.getAllByTestId('device-cloud-connect-withings');
    expect(connectButtons.length).toBe(1);
    await user.click(connectButtons[0]);
    expect(onConnect).toHaveBeenCalledWith(integrations[0]);
  });

  it('opens an installed entry from a device cloud route via its real management path', async () => {
    const user = userEvent.setup();
    const installedIntegration: CatalogIntegrationEntry = {
      ...integrations[0],
      installed: true,
      enabled: true,
    };
    const { onConnect, onManage } = renderSection({ integrations: [installedIntegration] });
    await user.click(screen.getByTestId('device-card-withings-scanwatch'));
    const button = screen.getByTestId('device-cloud-connect-withings');
    expect(button.textContent).toContain('Open Withings settings');
    await user.click(button);
    expect(onManage).toHaveBeenCalledWith(installedIntegration);
    expect(onConnect).not.toHaveBeenCalled();
  });

  it('shows truthful unavailable status for planned and no-public-API cloud routes', async () => {
    const user = userEvent.setup();
    const { onConnect } = renderSection();

    await user.click(screen.getByTestId('device-card-dexcom-g7'));
    expect(screen.getAllByTestId('device-cloud-unavailable')[0].textContent).toContain(
      'Dexcom is planned and not available',
    );
    expect(screen.queryByTestId('device-cloud-connect-dexcom')).toBeNull();
    const closeButtons = screen.getAllByRole('button', { name: 'Close' });
    await user.click(closeButtons[closeButtons.length - 1]);

    await user.click(screen.getByTestId('device-card-freestyle-libre-2'));
    const route = screen.getByTestId('device-route-android-cloud');
    expect(route.textContent).toContain('No public patient API');
    expect(route.textContent).toContain('nothing to connect');
    expect(screen.queryByTestId('device-cloud-connect')).toBeNull();
    expect(onConnect).not.toHaveBeenCalled();
  });

  it('never renders unsafe companion-app links or unsafe catalog links', async () => {
    const user = userEvent.setup();
    const badDevice: CatalogDevice = {
      id: 'bad-device',
      vendor: 'acme',
      model: 'Bad Store Links',
      category: 'wearables',
      availability: 'available',
      routes: [
        { platform: 'android', kind: 'health_connect', status: 'via_relay' },
        { platform: 'ios', kind: 'healthkit', status: 'planned' },
      ],
      companionApps: {
        android: { packageId: 'com.good.app', storeUrl: 'javascript:alert(1)' },
        ios: { packageId: 'com.good.app', storeUrl: 'https://evil.example/app/x' },
      },
      icon: 'https://evil.example/icon.png',
      links: [
        { kind: 'vendor-docs', url: 'javascript:alert(1)' },
        { kind: 'vendor-site', url: 'https://evil.example/site' },
        { kind: 'vendor-docs', url: 'https://www.withings.com/eu/en/health' },
      ],
    };
    renderSection({ devices: [badDevice], integrations: [integrations[0]] });
    await user.click(screen.getByTestId('device-card-bad-device'));
    expect(screen.queryByTestId('device-store-link-android')).toBeNull();
    expect(screen.queryByTestId('device-store-link-ios')).toBeNull();
    const links = screen.getAllByTestId('device-external-link');
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute('href')).toBe('https://www.withings.com/eu/en/health');
    expect(links[0].getAttribute('rel')).toBe('noopener noreferrer');
    expect(links[0].getAttribute('target')).toBe('_blank');
    // URL-shaped icon ids are ignored, not fetched
    expect(integrationService.getCatalogAsset).not.toHaveBeenCalledWith(
      'https://evil.example/icon.png',
    );
  });

  it('renders validated integration links and same-origin docs for a cloud device', async () => {
    const user = userEvent.setup();
    const linkedIntegration: CatalogIntegrationEntry = {
      ...integrations[0],
      docs: '/api/v1/integrations/withings/documentation',
      links: [
        { kind: 'vendor-docs', url: 'https://www.withings.com/eu/en/health' },
        { kind: 'vendor-site', url: 'data:text/html,<script>x</script>' },
      ],
    };
    renderSection({ devices: [devices[1]], integrations: [linkedIntegration] });
    await user.click(screen.getByTestId('device-card-withings-scanwatch'));
    expect(screen.getAllByTestId('device-external-link')).toHaveLength(1);
    expect(document.querySelector('a[href^="data:"]')).toBeNull();
    expect(document.querySelector('a[href^="javascript:"]')).toBeNull();
    await user.click(screen.getByTestId('device-docs-link'));
    expect((await screen.findByTestId('mock-docs-dialog')).textContent).toContain('withings');
  });

  it('uses the bundled fallback icon when the asset is missing and never fetches unknown ids', async () => {
    renderSection({ devices: [devices[0], { ...devices[0], id: 'no-icon', icon: undefined }] });
    await waitFor(() => {
      const icons = screen.getAllByTestId('catalog-asset-icon');
      expect(icons.every((icon) => icon.getAttribute('data-asset-state') === 'fallback')).toBe(true);
    });
    expect(integrationService.getCatalogAsset).toHaveBeenCalledWith('galaxy-watch');
    expect(integrationService.getCatalogAsset).toHaveBeenCalledTimes(1);
  });

  it('exposes labeled controls and button semantics', () => {
    renderSection();
    const card = screen.getByTestId('device-card-galaxy-watch');
    expect(card.getAttribute('aria-label')).toBe('View details for Samsung Galaxy Watch');
    expect(card.getAttribute('type')).toBe('button');
    expect(screen.getByLabelText('Search devices').getAttribute('type')).toBe('search');
  });
});
