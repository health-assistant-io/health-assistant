import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import Integrations from './Integrations';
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

vi.mock('../../store/slices/patientSlice', () => {
  const patient = { id: 'pat-1' };
  return { usePatientStore: () => ({ currentPatient: patient }) };
});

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

vi.mock('../../components/integrations/CatalogInstallFlow', () => ({
  default: ({
    entry,
    initialStep,
    missingCapabilities,
    onClose,
  }: {
    entry: { id: string };
    initialStep?: string;
    missingCapabilities?: string[];
    onClose: () => void;
  }) => (
    <div
      data-testid="install-flow"
      data-entry={entry.id}
      data-step={initialStep ?? 'details'}
      data-missing={(missingCapabilities ?? []).join(',')}
    >
      <button type="button" onClick={onClose}>
        close flow
      </button>
    </div>
  ),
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
    ],
  },
};

function setup() {
  vi.mocked(integrationService.getCatalog).mockResolvedValue(catalog);
  vi.mocked(integrationService.getAvailable).mockResolvedValue(available);
  vi.mocked(integrationService.getActive).mockResolvedValue(fallbackActive);
  vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
  return render(
    <MemoryRouter>
      <Integrations />
    </MemoryRouter>,
  );
}

describe('Integrations page (catalog-driven)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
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

  it('opens the install flow from a catalog entry', async () => {
    const user = userEvent.setup();
    setup();
    await screen.findByTestId('catalog-integrations-section');
    await user.click(screen.getByTestId('catalog-action-webhook'));
    const flow = screen.getByTestId('install-flow');
    expect(flow.getAttribute('data-entry')).toBe('webhook');
    expect(flow.getAttribute('data-step')).toBe('details');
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
    await user.click(screen.getByTestId('integration-instance-toggle-inst-2'));
    const alert = await screen.findByTestId('integrations-page-error');
    expect(alert.textContent).toContain('Grant all required permissions');
    await user.click(screen.getByTestId('integrations-page-error-fix'));
    const flow = screen.getByTestId('install-flow');
    expect(flow.getAttribute('data-entry')).toBe('withings');
    expect(flow.getAttribute('data-step')).toBe('permissions');
    expect(flow.getAttribute('data-missing')).toBe('sync');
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
