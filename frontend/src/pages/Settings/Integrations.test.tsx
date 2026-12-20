import { useState } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation, useParams } from 'react-router-dom';
import Integrations from './Integrations';
import { clearCatalogAssetCache } from '../../components/integrations/CatalogAssetIcon';
import { integrationService } from '../../services/integrationService';
import type {
  ActiveIntegration,
  CatalogPayload,
  IntegrationManifest,
} from '../../services/integrationService';

vi.mock('../../api/axios', () => ({
  default: {
    get: vi.fn().mockImplementation((url: string) =>
      Promise.resolve({
        data:
          url === '/calendar/bindings'
            ? []
            : {
                providers: [],
                redactionProfiles: [],
                redactionDefault: 'neutral',
                directions: ['push'],
                accountStates: [],
              },
      })
    ),
    post: vi.fn(),
    delete: vi.fn(),
  },
}));

vi.mock('../../services/integrationService', () => ({
  integrationService: {
    getCatalog: vi.fn(),
    getAvailable: vi.fn(),
    getActive: vi.fn(),
    getConsent: vi.fn(),
    recordConsent: vi.fn(),
    getConfigFlow: vi.fn(),
    submitConfigFlow: vi.fn(),
    pauseIntegration: vi.fn(),
    resumeIntegration: vi.fn(),
    removeIntegration: vi.fn(),
    getDiagnostics: vi.fn(),
    getCatalogAsset: vi.fn(),
  },
}));

const patientState = vi.hoisted(() => ({ current: { id: 'pat-1' } }));

vi.mock('../../store/slices/patientSlice', () => ({
  usePatientStore: () => ({ currentPatient: patientState.current }),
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

const available: IntegrationManifest[] = [
  {
    domain: 'webhook',
    name: 'Webhook Receiver',
    version: '1.2.0',
    integration_type: ['pull', 'push'],
    description: 'Receives webhook events.',
    author: 'Core',
    access_type: 'cloud',
    categories: ['data', 'productivity'],
    kind: 'connector',
    capabilities: ['net'],
  },
  {
    domain: 'fhir_server',
    name: 'FHIR Server',
    version: '2.0.0',
    integration_type: ['pull'],
    description: 'Hospital FHIR.',
    author: 'Core',
    access_type: 'local',
    categories: ['data'],
    kind: 'connector',
    capabilities: ['net', 'fs-read'],
  },
];

const fallbackActive: ActiveIntegration[] = [
  {
    id: 'inst-1',
    domain: 'webhook',
    instance_name: 'Garage door',
    status: 'ACTIVE',
    last_synced_at: '2026-10-01T10:00:00Z',
    sync_status: { status: 'ok', last_success_at: '2026-10-10T10:00:00Z', consecutive_failures: 0 },
  },
  {
    id: 'inst-2',
    domain: 'webhook',
    instance_name: 'Kitchen scale',
    status: 'ERROR',
    last_synced_at: null,
  },
];

const catalog: CatalogPayload = {
  schemaVersion: 1,
  catalog: {
    catalogVersion: '2026-12-19.1',
    catalogSchemaVersion: 1,
    catalogDigest: 'sha256:abc',
    source: 'bundled',
    verifiedKeyId: 'catalog-2026-12-19-a',
    generatedAt: '2026-12-19T00:00:00Z',
    integrations: [
      {
        id: 'webhook',
        version: '2.0.0',
        availability: 'bundled',
        display: { title: 'Universal Webhook', summary: 'Receive data via signed webhook.' },
        capabilities: ['inbound-webhook', 'secrets'],
        dataClasses: ['observation'],
        icon: 'webhook',
        categories: ['data'],
        installed: true,
        enabled: true,
        updateAvailable: false,
        incompatible: false,
        revoked: false,
        reasonKey: null,
      },
      {
        id: 'withings',
        version: '1.1.0',
        availability: 'bundled',
        display: { title: 'Withings', summary: 'Sync Withings measurements.' },
        capabilities: ['sync', 'secrets'],
        dataClasses: ['observation'],
        icon: 'withings',
        categories: ['data'],
        installed: true,
        enabled: false,
        updateAvailable: false,
        incompatible: false,
        revoked: false,
        reasonKey: null,
      },
      {
        id: 'fhir-client',
        version: '1.0.0',
        availability: 'bundled',
        display: { title: 'FHIR Client', summary: 'Pull FHIR R4.' },
        capabilities: ['sync', 'secrets'],
        dataClasses: [],
        icon: 'fhir-client',
        categories: ['data'],
        installed: true,
        enabled: true,
        updateAvailable: true,
        requiresCoreUpgrade: true,
        incompatible: false,
        revoked: false,
        reasonKey: null,
      },
      {
        id: 'old-one',
        version: '0.1.0',
        availability: 'bundled',
        display: { title: 'Old One', summary: 'Incompatible entry.' },
        installed: false,
        enabled: false,
        incompatible: true,
        revoked: false,
        reasonKey: 'incompatible',
      },
      {
        id: 'bad-one',
        version: '0.2.0',
        availability: 'bundled',
        display: { title: 'Bad One', summary: 'Revoked entry.' },
        installed: false,
        enabled: false,
        incompatible: false,
        revoked: true,
        reasonKey: 'security_revoked',
      },
      {
        id: 'mcp-client',
        version: '2.0.0',
        availability: 'bundled',
        display: { title: 'MCP Client', summary: 'Connect MCP servers.' },
        capabilities: ['chat-tools'],
        dataClasses: [],
        icon: 'mcp-client',
        categories: ['developer'],
        installed: false,
        enabled: false,
        incompatible: false,
        revoked: false,
        reasonKey: null,
      },
      {
        id: 'fhir-server',
        version: '1.0.0',
        availability: 'bundled',
        display: { title: 'FHIR Server', summary: 'Hospital FHIR sync.' },
        installed: true,
        enabled: false,
        incompatible: false,
        revoked: false,
        reasonKey: null,
      },
    ],
    devices: {
      schemaVersion: 1,
      devices: [
        {
          id: 'galaxy-watch',
          vendor: 'samsung',
          model: 'Samsung Galaxy Watch',
          category: 'wearables',
          availability: 'available',
          routes: [{ platform: 'android', kind: 'health_connect', status: 'via_relay' }],
        },
        {
          id: 'dexcom-g7',
          vendor: 'dexcom',
          model: 'Dexcom G7',
          category: 'cgm_glucose',
          availability: 'available',
          routes: [
            { platform: 'android', kind: 'cloud', status: 'planned', integrationId: 'bad-one' },
          ],
        },
      ],
    },
  },
  overlay: {
    patientId: 'pat-1',
    installed: [
      {
        id: 'inst-1',
        domain: 'webhook',
        instance_name: 'Garage door',
        status: 'ACTIVE',
        last_synced_at: '2026-10-01T10:00:00Z',
        sync_status: {
          status: 'ok',
          last_success_at: '2026-10-10T10:00:00Z',
          consecutive_failures: 0,
        },
      },
      {
        id: 'inst-2',
        domain: 'withings',
        instance_name: 'Kitchen scale',
        status: 'PAUSED',
        last_synced_at: null,
        sync_status: { status: 'ok', consecutive_failures: 0 },
      },
      {
        id: 'inst-3',
        domain: 'fhir_server',
        instance_name: 'Hospital Sync',
        status: 'ERROR',
        last_synced_at: null,
        sync_status: { status: 'failing', consecutive_failures: 4 },
      },
    ],
  },
};

function DetailProbe() {
  const { id } = useParams<{ id: string }>();
  return <div data-testid="detail-page" data-id={id} />;
}

function ListProbe() {
  const location = useLocation();
  return (
    <div data-testid="integrations-list-page" data-state={JSON.stringify(location.state ?? null)} />
  );
}

function LocationStateProbe() {
  const location = useLocation();
  return (
    <div data-testid="location-state">{JSON.stringify(location.state ?? null)}</div>
  );
}

function RemountableIntegrations() {
  const [mountKey, setMountKey] = useState(0);
  return (
    <div>
      <button type="button" onClick={() => setMountKey((key) => key + 1)}>
        remount integrations
      </button>
      <LocationStateProbe />
      <Integrations key={mountKey} />
    </div>
  );
}

function appElement(
  initialEntry: string | { pathname: string; state?: unknown } = '/settings/integrations',
) {
  return (
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route
          path="/settings/integrations"
          element={
            <>
              <Integrations />
              <LocationStateProbe />
            </>
          }
        />
        <Route path="/settings/integrations/:id" element={<DetailProbe />} />
        <Route path="/settings/integrations/probe-list" element={<ListProbe />} />
      </Routes>
    </MemoryRouter>
  );
}

function setup() {
  vi.mocked(integrationService.getCatalog).mockResolvedValue(catalog);
  vi.mocked(integrationService.getAvailable).mockResolvedValue(available);
  vi.mocked(integrationService.getActive).mockResolvedValue(fallbackActive);
  vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
  return render(appElement());
}

describe('Integrations page (catalog-driven)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    patientState.current = { id: 'pat-1' };
    clearCatalogAssetCache();
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
  });

  it('shows a stable loading state while the catalog loads', async () => {
    let resolveCatalog: (value: CatalogPayload) => void = () => undefined;
    vi.mocked(integrationService.getCatalog).mockReturnValue(
      new Promise<CatalogPayload>((resolve) => {
        resolveCatalog = resolve;
      }),
    );
    render(
      <MemoryRouter>
        <Integrations />
      </MemoryRouter>,
    );
    expect(screen.getByRole('status').textContent).toContain('Loading official integrations');
    resolveCatalog(catalog);
    expect(await screen.findByTestId('catalog-integrations-section')).toBeTruthy();
  });

  it('renders catalog states, paused instances, T1 notice and the device section', async () => {
    setup();
    await screen.findByTestId('catalog-integrations-section');
    expect(await screen.findByTestId('integration-group-webhook')).toBeTruthy();
    expect(screen.getByTestId('integration-instance-inst-1').textContent).toContain('Garage door');

    // paused instance: switch unchecked, paused chip instead of Connected
    const pausedRow = screen.getByTestId('integration-instance-inst-2');
    expect(pausedRow.textContent).toContain('Kitchen scale');
    expect(pausedRow.textContent).toContain('Paused');
    const pausedSwitch = screen.getByTestId('integration-instance-toggle-inst-2');
    expect(pausedSwitch.getAttribute('role')).toBe('switch');
    expect(pausedSwitch.getAttribute('aria-checked')).toBe('false');
    expect(screen.getAllByText('Connected')).toHaveLength(1);

    // catalog states
    expect(screen.getByTestId('catalog-state-webhook').textContent).toContain('Installed');
    expect(screen.getByTestId('catalog-state-withings').textContent).toContain('Paused');
    expect(screen.getByTestId('catalog-state-old-one').textContent).toContain('Incompatible');
    expect(screen.getByTestId('catalog-state-bad-one').textContent).toContain('Revoked');
    expect(screen.getByTestId('catalog-unavailable-old-one').textContent).toContain('incompatible');
    const revokedText = screen.getByTestId('catalog-unavailable-bad-one').textContent ?? '';
    expect(revokedText).toContain('security');
    expect(revokedText).not.toContain('security_revoked');

    // T1 update notice is a notice only — no upgrade/apply button
    expect(screen.getByTestId('t1-update-notice-fhir-client').textContent).toContain(
      'requires a core upgrade',
    );
    const actionLabels = screen
      .getAllByTestId(/^catalog-action-/)
      .map((button) => button.textContent ?? '');
    expect(actionLabels.some((label) => /upgrade|apply update/i.test(label))).toBe(false);

    // device catalog section
    expect(screen.getByTestId('device-catalog-section')).toBeTruthy();
    expect(screen.getByTestId('device-group-wearables')).toBeTruthy();
    expect(screen.getByTestId('device-group-cgm_glucose')).toBeTruthy();
  });

  it('opens the install flow for an uninstalled catalog entry', async () => {
    const user = userEvent.setup();
    setup();
    await screen.findByTestId('catalog-integrations-section');
    await user.click(screen.getByTestId('catalog-action-mcp-client'));
    const flow = await screen.findByTestId('catalog-install-flow');
    expect(flow.getAttribute('data-step')).toBe('details');
    expect(screen.getAllByText('MCP Client').length).toBeGreaterThan(0);
    expect(integrationService.submitConfigFlow).not.toHaveBeenCalled();
  });

  it('routes installed, paused and failed entries to their existing instance detail', async () => {
    const user = userEvent.setup();
    const first = setup();
    await screen.findByTestId('catalog-integrations-section');

    await user.click(screen.getByTestId('catalog-action-webhook'));
    expect((await screen.findByTestId('detail-page')).getAttribute('data-id')).toBe('inst-1');
    first.unmount();

    const second = setup();
    await screen.findByTestId('catalog-integrations-section');
    await user.click(screen.getByTestId('catalog-action-withings'));
    expect((await screen.findByTestId('detail-page')).getAttribute('data-id')).toBe('inst-2');
    second.unmount();

    setup();
    await screen.findByTestId('catalog-integrations-section');
    expect(screen.getByTestId('catalog-state-fhir-server').textContent).toContain('Failed');
    await user.click(screen.getByTestId('catalog-action-fhir-server'));
    expect((await screen.findByTestId('detail-page')).getAttribute('data-id')).toBe('inst-3');

    expect(integrationService.submitConfigFlow).not.toHaveBeenCalled();
    expect(integrationService.getConfigFlow).not.toHaveBeenCalled();
    expect(screen.queryByTestId('catalog-install-flow')).toBeNull();
  });

  it('renders empty states when the catalog has no integrations or devices', async () => {
    vi.mocked(integrationService.getCatalog).mockResolvedValue({
      schemaVersion: 1,
      catalog: { integrations: [], devices: { schemaVersion: 1, devices: [] } },
      overlay: { patientId: 'pat-1', installed: [] },
    });
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
    render(
      <MemoryRouter>
        <Integrations />
      </MemoryRouter>,
    );
    await screen.findByTestId('catalog-integrations-section');
    expect(screen.getByTestId('catalog-empty')).toBeTruthy();
    expect(screen.getByTestId('device-catalog-empty')).toBeTruthy();
    expect(screen.getByTestId('integration-instances-empty')).toBeTruthy();
  });

  it('treats 503 catalog_unavailable as a typed outage and falls back to /available + /active', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getCatalog).mockRejectedValue({
      response: { status: 503, data: { detail: { code: 'catalog_unavailable' } } },
    });
    vi.mocked(integrationService.getAvailable).mockResolvedValue(available);
    vi.mocked(integrationService.getActive).mockResolvedValue(fallbackActive);
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
    vi.mocked(integrationService.getConfigFlow).mockResolvedValue({
      step_id: 'config',
      title: 'Configure Webhook Receiver',
      data_schema: { type: 'object', properties: { name: { type: 'string', title: 'Name' } } },
    });

    render(
      <MemoryRouter>
        <Integrations />
      </MemoryRouter>,
    );
    const banner = await screen.findByTestId('catalog-unavailable-banner');
    expect(banner.textContent).toContain('official integration catalog is unavailable');
    expect(screen.getByTestId('catalog-banner-retry')).toBeTruthy();
    expect(await screen.findByTestId('integration-group-webhook')).toBeTruthy();
    expect(screen.getByText('Error — requires attention')).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Browse & Connect' }));
    expect((await screen.findAllByTestId('integration-catalog-entry-webhook')).length).toBe(2);
    await user.click(screen.getAllByText('Add')[0]);
    expect(await screen.findByTestId('integration-config-form')).toBeTruthy();
    expect(screen.getByText('Configure Webhook Receiver')).toBeTruthy();
  });

  it('shows a generic catalog error with working retry', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getCatalog)
      .mockRejectedValueOnce(new Error('Network Error'))
      .mockResolvedValueOnce(catalog);
    vi.mocked(integrationService.getAvailable).mockResolvedValue([]);
    vi.mocked(integrationService.getActive).mockResolvedValue([]);
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
    render(
      <MemoryRouter>
        <Integrations />
      </MemoryRouter>,
    );
    const banner = await screen.findByTestId('catalog-unavailable-banner');
    expect(banner.textContent).toContain('Could not load the official integration catalog');
    await user.click(screen.getByTestId('catalog-banner-retry'));
    expect(await screen.findByTestId('catalog-integrations-section')).toBeTruthy();
    expect(integrationService.getCatalog).toHaveBeenCalledTimes(2);
  });

  it('pauses and resumes through the one switch', async () => {
    const user = userEvent.setup();
    setup();
    await screen.findByTestId('integration-instance-inst-1');
    vi.mocked(integrationService.pauseIntegration).mockResolvedValue({ status: 'PAUSED' });
    await user.click(screen.getByTestId('integration-instance-toggle-inst-1'));
    await waitFor(() =>
      expect(integrationService.pauseIntegration).toHaveBeenCalledWith('inst-1', 'pat-1'),
    );
    expect(screen.getByTestId('integrations-page-status').textContent).toContain('paused');

    vi.mocked(integrationService.resumeIntegration).mockResolvedValue({ status: 'ACTIVE' });
    await user.click(screen.getByTestId('integration-instance-toggle-inst-2'));
    await waitFor(() =>
      expect(integrationService.resumeIntegration).toHaveBeenCalledWith('inst-2', 'pat-1'),
    );
  });

  it('surfaces consent_required from resume with an action that opens Permissions', async () => {
    const user = userEvent.setup();
    setup();
    await screen.findByTestId('integration-instance-inst-2');
    vi.mocked(integrationService.resumeIntegration).mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'consent_required',
            reasonKey: 'consent_required',
            missingCapabilities: ['sync'],
          },
        },
      },
    });
    vi.mocked(integrationService.getConsent).mockResolvedValue({
      extensionId: 'withings',
      domain: 'withings',
      version: '1.1.0',
      manifestDigest: 'a'.repeat(64),
      capabilities: ['sync', 'secrets'],
      dataClasses: ['observation'],
      decisions: {},
      echo: { digest: 'a'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
    });
    vi.mocked(integrationService.recordConsent).mockResolvedValue({
      extensionId: 'withings',
      domain: 'withings',
      version: '1.1.0',
      manifestDigest: 'a'.repeat(64),
      capabilities: ['sync', 'secrets'],
      dataClasses: ['observation'],
      decisions: { sync: 'granted', secrets: 'granted' },
      echo: { digest: 'a'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
    });
    await user.click(screen.getByTestId('integration-instance-toggle-inst-2'));
    const alert = await screen.findByTestId('integrations-page-error');
    expect(alert.textContent).toContain('Grant all required permissions');
    await user.click(screen.getByTestId('integrations-page-error-fix'));
    const flow = await screen.findByTestId('catalog-install-flow');
    expect(flow.getAttribute('data-step')).toBe('permissions');
    expect(screen.queryByTestId('integrations-page-error')).toBeNull();
    expect(await screen.findByTestId('missing-capabilities-alert')).toBeTruthy();
    expect(screen.getByTestId('permission-row-sync').getAttribute('data-highlighted')).toBe('true');
    vi.mocked(integrationService.resumeIntegration).mockResolvedValue({ status: 'ACTIVE' });
    await user.click(screen.getByTestId('consent-save'));
    expect(await screen.findByTestId('flow-step-done')).toBeTruthy();
    expect(screen.queryByTestId('integrations-page-error')).toBeNull();
  });

  it('surfaces a revoked resume error with retry instead of the raw reason key', async () => {
    const user = userEvent.setup();
    setup();
    await screen.findByTestId('integration-instance-inst-2');
    vi.mocked(integrationService.resumeIntegration).mockRejectedValue({
      response: {
        status: 409,
        data: { detail: { code: 'integration_revoked', reasonKey: 'security_revoked' } },
      },
    });
    await user.click(screen.getByTestId('integration-instance-toggle-inst-2'));
    const alert = await screen.findByTestId('integrations-page-error');
    expect(alert.textContent).toContain('security');
    expect(alert.textContent).not.toContain('security_revoked');
    expect(screen.getByTestId('integrations-page-error-fix').textContent).toBe('Try again');
  });

  it('opens the Permissions repair flow from instance-detail route state and resumes the existing instance', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getCatalog).mockResolvedValue(catalog);
    vi.mocked(integrationService.getAvailable).mockResolvedValue(available);
    vi.mocked(integrationService.getActive).mockResolvedValue(fallbackActive);
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
    vi.mocked(integrationService.getConsent).mockResolvedValue({
      extensionId: 'withings',
      domain: 'withings',
      version: '1.1.0',
      manifestDigest: 'a'.repeat(64),
      capabilities: ['sync', 'secrets'],
      dataClasses: ['observation'],
      decisions: {},
      echo: { digest: 'a'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
    });
    vi.mocked(integrationService.recordConsent).mockResolvedValue({
      extensionId: 'withings',
      domain: 'withings',
      version: '1.1.0',
      manifestDigest: 'a'.repeat(64),
      capabilities: ['sync', 'secrets'],
      dataClasses: ['observation'],
      decisions: { sync: 'granted', secrets: 'granted' },
      echo: { digest: 'a'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
    });
    vi.mocked(integrationService.resumeIntegration).mockResolvedValue({ status: 'ACTIVE' });

    render(
      appElement({
        pathname: '/settings/integrations',
        state: {
          openPermissions: {
            domain: 'withings',
            instanceId: 'inst-2',
            missingCapabilities: ['sync'],
          },
        },
      }),
    );

    const flow = await screen.findByTestId('catalog-install-flow');
    expect(flow.getAttribute('data-step')).toBe('permissions');
    expect(await screen.findByTestId('missing-capabilities-alert')).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByTestId('location-state').textContent).toBe('null'),
    );
    await user.click(screen.getByTestId('consent-save'));
    await waitFor(() =>
      expect(integrationService.resumeIntegration).toHaveBeenCalledWith('inst-2', 'pat-1'),
    );
    expect(integrationService.submitConfigFlow).not.toHaveBeenCalled();
    expect(integrationService.getConfigFlow).not.toHaveBeenCalled();
    expect(await screen.findByTestId('flow-step-done')).toBeTruthy();
  });

  it('clears repair route state so remounting does not reopen the Permissions modal', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getCatalog).mockResolvedValue(catalog);
    vi.mocked(integrationService.getAvailable).mockResolvedValue(available);
    vi.mocked(integrationService.getActive).mockResolvedValue(fallbackActive);
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
    vi.mocked(integrationService.getConsent).mockResolvedValue({
      extensionId: 'withings',
      domain: 'withings',
      version: '1.1.0',
      manifestDigest: 'a'.repeat(64),
      capabilities: ['sync', 'secrets'],
      dataClasses: ['observation'],
      decisions: {},
      echo: { digest: 'a'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
    });

    render(
      <MemoryRouter
        initialEntries={[
          {
            pathname: '/settings/integrations',
            state: {
              openPermissions: {
                domain: 'withings',
                instanceId: 'inst-2',
                missingCapabilities: ['sync'],
              },
            },
          },
        ]}
      >
        <Routes>
          <Route path="/settings/integrations" element={<RemountableIntegrations />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByTestId('catalog-install-flow')).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByTestId('location-state').textContent).toBe('null'),
    );
    await user.click(screen.getByRole('button', { name: 'Back' }));
    expect(screen.queryByTestId('catalog-install-flow')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'remount integrations' }));
    await screen.findByTestId('catalog-integrations-section');
    expect(screen.queryByTestId('catalog-install-flow')).toBeNull();
  });

  it('shows a message and does not navigate or open a flow when several instances match', async () => {
    const user = userEvent.setup();
    const multiCatalog: CatalogPayload = {
      ...catalog,
      overlay: {
        patientId: 'pat-1',
        installed: [
          {
            id: 'inst-a',
            domain: 'webhook',
            instance_name: 'Webhook A',
            status: 'ACTIVE',
            last_synced_at: null,
            sync_status: { status: 'ok', consecutive_failures: 0 },
          },
          {
            id: 'inst-b',
            domain: 'webhook',
            instance_name: 'Webhook B',
            status: 'ACTIVE',
            last_synced_at: null,
            sync_status: { status: 'ok', consecutive_failures: 0 },
          },
        ],
      },
    };
    vi.mocked(integrationService.getCatalog).mockResolvedValue(multiCatalog);
    vi.mocked(integrationService.getAvailable).mockResolvedValue(available);
    vi.mocked(integrationService.getActive).mockResolvedValue(fallbackActive);
    render(appElement());
    await screen.findByTestId('catalog-integrations-section');
    expect(document.getElementById('your-integrations')).toBeTruthy();
    await user.click(screen.getByTestId('catalog-action-webhook'));
    expect(screen.getByTestId('integrations-page-status').textContent).toContain(
      'several instances',
    );
    expect(screen.queryByTestId('detail-page')).toBeNull();
    expect(screen.queryByTestId('catalog-install-flow')).toBeNull();
    expect(integrationService.submitConfigFlow).not.toHaveBeenCalled();
  });

  it('keeps the 503 fallback list and banner when a toggle silently refreshes in fallback mode', async () => {
    const user = userEvent.setup();
    const refreshed = fallbackActive.map((instance) =>
      instance.id === 'inst-2'
        ? { ...instance, instance_name: 'Kitchen scale refreshed', status: 'ACTIVE' }
        : instance,
    );
    vi.mocked(integrationService.getCatalog).mockRejectedValue({
      response: { status: 503, data: { detail: { code: 'catalog_unavailable' } } },
    });
    vi.mocked(integrationService.getAvailable).mockResolvedValue(available);
    vi.mocked(integrationService.getActive)
      .mockResolvedValueOnce(fallbackActive)
      .mockResolvedValueOnce(refreshed);
    vi.mocked(integrationService.resumeIntegration).mockResolvedValue({ status: 'ACTIVE' });

    render(appElement());
    expect(await screen.findByTestId('catalog-unavailable-banner')).toBeTruthy();
    expect(await screen.findByTestId('integration-instance-inst-2')).toBeTruthy();

    await user.click(screen.getByTestId('integration-instance-toggle-inst-2'));
    await waitFor(() =>
      expect(integrationService.resumeIntegration).toHaveBeenCalledWith('inst-2', 'pat-1'),
    );
    expect(await screen.findByText('Kitchen scale refreshed')).toBeTruthy();
    expect(screen.getByTestId('catalog-unavailable-banner')).toBeTruthy();
    expect(screen.getByTestId('integration-group-webhook')).toBeTruthy();
    expect(integrationService.getCatalog).toHaveBeenCalledTimes(2);
    expect(integrationService.getActive).toHaveBeenCalledTimes(2);
  });

  it('keeps the 503 fallback list and banner when uninstall silently refreshes in fallback mode', async () => {
    const user = userEvent.setup();
    const afterDelete = fallbackActive.filter((instance) => instance.id !== 'inst-2');
    vi.mocked(integrationService.getCatalog).mockRejectedValue({
      response: { status: 503, data: { detail: { code: 'catalog_unavailable' } } },
    });
    vi.mocked(integrationService.getAvailable).mockResolvedValue(available);
    vi.mocked(integrationService.getActive)
      .mockResolvedValueOnce(fallbackActive)
      .mockResolvedValueOnce(afterDelete);
    vi.mocked(integrationService.removeIntegration).mockResolvedValue({
      message: 'Integration removed successfully.',
      dataRetention: {
        deleted: ['integration_instance'],
        retained: ['stored_observations_and_clinical_records', 'revoked_share_links'],
      },
    });

    render(appElement());
    expect(await screen.findByTestId('catalog-unavailable-banner')).toBeTruthy();
    await screen.findByTestId('integration-instance-inst-2');
    await user.click(screen.getByLabelText('Remove: Kitchen scale'));
    await user.click(await screen.findByTestId('uninstall-confirm'));
    await waitFor(() =>
      expect(integrationService.removeIntegration).toHaveBeenCalledWith('inst-2', 'pat-1'),
    );
    await waitFor(() => expect(integrationService.getActive).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId('catalog-unavailable-banner')).toBeTruthy();
    expect(screen.getByTestId('integration-group-webhook')).toBeTruthy();
    expect(screen.getByTestId('uninstall-retained-list')).toBeTruthy();
    expect(screen.queryByTestId('integration-instance-inst-2')).toBeNull();
  });

  it('ignores an out-of-order old-patient catalog response after a patient switch', async () => {
    let resolveOld: (value: CatalogPayload) => void = () => undefined;
    let resolveNew: (value: CatalogPayload) => void = () => undefined;
    vi.mocked(integrationService.getCatalog).mockImplementation(
      (patientId: string) =>
        new Promise<CatalogPayload>((resolve) => {
          if (patientId === 'pat-1') resolveOld = resolve;
          else resolveNew = resolve;
        }),
    );
    const view = render(appElement());
    await waitFor(() => expect(integrationService.getCatalog).toHaveBeenCalledWith('pat-1'));

    patientState.current = { id: 'pat-2' };
    view.rerender(appElement());
    await waitFor(() => expect(integrationService.getCatalog).toHaveBeenCalledWith('pat-2'));

    const catalogNew: CatalogPayload = {
      ...catalog,
      overlay: {
        patientId: 'pat-2',
        installed: [
          {
            id: 'inst-new',
            domain: 'webhook',
            instance_name: 'New Patient',
            status: 'ACTIVE',
            last_synced_at: null,
            sync_status: { status: 'ok', consecutive_failures: 0 },
          },
        ],
      },
    };
    const catalogOld: CatalogPayload = {
      ...catalog,
      overlay: {
        patientId: 'pat-1',
        installed: [
          {
            id: 'inst-old',
            domain: 'webhook',
            instance_name: 'Old Patient',
            status: 'ACTIVE',
            last_synced_at: null,
            sync_status: { status: 'ok', consecutive_failures: 0 },
          },
        ],
      },
    };

    await act(async () => {
      resolveNew(catalogNew);
      await Promise.resolve();
    });
    expect(await screen.findByText('New Patient')).toBeTruthy();

    await act(async () => {
      resolveOld(catalogOld);
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.queryByText('Old Patient')).toBeNull());
    expect(screen.getByText('New Patient')).toBeTruthy();
  });

  it('keeps the loaded catalog when a silent refresh after a toggle fails', async () => {
    const user = userEvent.setup();
    setup();
    await screen.findByTestId('integration-instance-inst-1');
    vi.mocked(integrationService.pauseIntegration).mockResolvedValue({ status: 'PAUSED' });
    vi.mocked(integrationService.getCatalog).mockRejectedValueOnce(new Error('Network Error'));

    await user.click(screen.getByTestId('integration-instance-toggle-inst-1'));
    await waitFor(() =>
      expect(integrationService.pauseIntegration).toHaveBeenCalledWith('inst-1', 'pat-1'),
    );
    await waitFor(() => expect(integrationService.getCatalog).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId('catalog-integrations-section')).toBeTruthy();
    expect(screen.getByTestId('catalog-entry-webhook')).toBeTruthy();
    expect(screen.queryByTestId('catalog-unavailable-banner')).toBeNull();
  });

  it('uninstalls through the retention confirmation dialog', async () => {
    const user = userEvent.setup();
    setup();
    await screen.findByTestId('integration-instance-inst-2');
    vi.mocked(integrationService.removeIntegration).mockResolvedValue({
      message: 'Integration removed successfully.',
      dataRetention: {
        deleted: ['integration_instance', 'integration_credentials'],
        retained: [
          'stored_observations_and_clinical_records',
          'revoked_share_links',
          'deactivated_mobile_push_targets',
        ],
      },
    });
    await user.click(screen.getByLabelText('Remove: Kitchen scale'));
    expect(await screen.findByTestId('uninstall-dialog')).toBeTruthy();
    expect(screen.getByTestId('uninstall-confirm-deleted').textContent).toContain(
      'integration instance',
    );
    expect(screen.getByTestId('uninstall-confirm-retained').textContent).toContain(
      'Share links are revoked but kept',
    );
    await user.click(screen.getByTestId('uninstall-confirm'));
    await waitFor(() =>
      expect(integrationService.removeIntegration).toHaveBeenCalledWith('inst-2', 'pat-1'),
    );
    expect(await screen.findByTestId('uninstall-retained-list')).toBeTruthy();
    expect(screen.getByTestId('uninstall-retained-list').textContent).toContain(
      'Stored observations and clinical records stay in the record',
    );
    expect(screen.getByTestId('uninstall-deleted-list').textContent).toContain(
      'Stored credentials and tokens',
    );
    await user.click(screen.getByTestId('uninstall-close'));
    expect(screen.getByTestId('integrations-page-status').textContent).toContain('removed');
  });
});
