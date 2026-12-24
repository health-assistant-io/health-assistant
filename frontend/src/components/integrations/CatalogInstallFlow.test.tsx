import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import CatalogInstallFlow from './CatalogInstallFlow';
import { clearCatalogAssetCache } from './CatalogAssetIcon';
import { integrationService, type CatalogIntegrationEntry } from '../../services/integrationService';

vi.mock('../../services/integrationService', () => ({
  integrationService: {
    getConsent: vi.fn(),
    recordConsent: vi.fn(),
    getConfigFlow: vi.fn(),
    submitConfigFlow: vi.fn(),
    getCatalogAsset: vi.fn(),
    getDocumentation: vi.fn(),
    resumeIntegration: vi.fn(),
  },
}));

vi.mock('../../store/slices/patientSlice', () => ({
  usePatientStore: () => ({ currentPatient: { id: 'pat-1' } }),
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

vi.mock('./IntegrationDocsDialog', () => ({
  default: ({ domain, onClose }: { domain: string; onClose: () => void }) => (
    <div data-testid="mock-docs-dialog">
      {domain}
      <button type="button" onClick={onClose}>close docs</button>
    </div>
  ),
}));

const entry = (overrides: Partial<CatalogIntegrationEntry> = {}): CatalogIntegrationEntry => ({
  id: 'withings',
  version: '1.1.0',
  tier: 'Official',
  availability: 'bundled',
  manifestDigest: 'a'.repeat(64),
  capabilities: ['sync', 'secrets'],
  dataClasses: ['observation'],
  compat: { apiVersion: 'extension/v1', kindVersion: 1, kind: 'connector' },
  categories: ['data'],
  display: {
    title: 'Withings',
    summary: 'Sync Withings measurements.',
    description: 'Pulls weight and blood pressure.',
  },
  icon: 'withings',
  screenshots: [],
  docs: '/api/v1/integrations/withings/documentation',
  links: [],
  updateMode: 'bundled-with-core',
  updateAvailable: false,
  requiresCoreUpgrade: false,
  catalogMismatch: false,
  installed: false,
  enabled: false,
  incompatible: false,
  revoked: false,
  reasonKey: null,
  ...overrides,
});

const consent = {
  extensionId: 'withings',
  domain: 'withings',
  version: '1.1.0',
  manifestDigest: 'a'.repeat(64),
  capabilities: ['sync', 'secrets'],
  dataClasses: ['observation'],
  decisions: {},
  echo: { digest: 'a'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
};

function setup(props: Partial<React.ComponentProps<typeof CatalogInstallFlow>> = {}) {
  const onClose = props.onClose ?? vi.fn();
  const onChanged = props.onChanged ?? vi.fn();
  const view = render(
    <CatalogInstallFlow
      entry={props.entry ?? entry()}
      status={props.status}
      initialStep={props.initialStep}
      missingCapabilities={props.missingCapabilities}
      repair={props.repair}
      onClose={onClose}
      onChanged={onChanged}
    />,
  );
  return { ...view, onClose, onChanged };
}

describe('CatalogInstallFlow — Details → Permissions → Configure → Done', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clearCatalogAssetCache();
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
    vi.mocked(integrationService.getDocumentation).mockResolvedValue({ markdown: '# Docs' });
  });

  it('renders catalog display text as plain text only and tolerates unknown fields', async () => {
    const dangerous = entry({
      display: {
        title: '<script>alert(1)</script>Withings',
        summary: '<img src=x onerror=alert(1)> summary',
        description: '<b>bold</b> description',
      },
      unknownForwardField: { nested: [1, 2, 3] },
    });
    setup({ entry: dangerous });
    const heading = await screen.findByRole('heading', {
      level: 3,
      name: '<script>alert(1)</script>Withings',
    });
    expect(heading).toBeTruthy();
    expect(screen.getAllByText('<img src=x onerror=alert(1)> summary').length).toBeGreaterThan(0);
    expect(screen.getByText('<b>bold</b> description')).toBeTruthy();
    expect(document.querySelector('script')).toBeNull();
    expect(document.querySelector('img[src="x"]')).toBeNull();
    expect(document.querySelector('b')).toBeNull();
  });

  it('renders capability and data-class host copy from bundled ids', () => {
    setup();
    expect(screen.getByText('Scheduled sync')).toBeTruthy();
    expect(screen.getByText('Store credentials')).toBeTruthy();
    expect(screen.getByText('Measurements and readings')).toBeTruthy();
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByRole('dialog').getAttribute('aria-labelledby')).toBeTruthy();
  });

  it('shows the T1 update notice with no fake upgrade action', () => {
    setup({ entry: entry({ updateAvailable: true, requiresCoreUpgrade: true }) });
    const notice = screen.getByTestId('t1-update-notice');
    expect(notice.textContent).toContain('Newer version in the catalog');
    expect(notice.textContent).toContain('core upgrade');
    const buttons = screen.getAllByRole('button').map((button) => button.textContent ?? '');
    expect(buttons.some((label) => /upgrade|apply update|update now/i.test(label))).toBe(false);
  });

  it('shows revoked reasonKey copy from the host dictionary and blocks install', () => {
    setup({ entry: entry({ revoked: true, reasonKey: 'security_revoked' }) });
    const notice = screen.getByTestId('flow-unavailable-notice');
    expect(notice.textContent).toContain('security');
    expect(notice.textContent).not.toContain('security_revoked');
    expect(screen.getByTestId('flow-details-continue').hasAttribute('disabled')).toBe(true);
    expect(screen.getByTestId('flow-state-badge').textContent).toBe('Revoked');
  });

  it('falls back to generic copy for an unknown reasonKey and never renders it verbatim', () => {
    setup({ entry: entry({ revoked: true, reasonKey: 'remote_unknown_reason_key' }) });
    const notice = screen.getByTestId('flow-unavailable-notice');
    expect(notice.textContent).toBe('This integration is unavailable');
    expect(notice.textContent).not.toContain('remote_unknown_reason_key');
  });

  it('renders incompatible, planned, paused and mismatch states truthfully', () => {
    const { unmount } = setup({ entry: entry({ incompatible: true }) });
    expect(screen.getByTestId('flow-unavailable-notice').textContent).toContain('incompatible');
    expect(screen.getByTestId('flow-details-continue').hasAttribute('disabled')).toBe(true);
    unmount();

    const second = setup({ entry: entry({ id: 'dexcom', availability: 'planned', version: null }) });
    expect(screen.getByTestId('flow-unavailable-notice').textContent).toContain('Planned');
    expect(screen.getByTestId('flow-details-continue').hasAttribute('disabled')).toBe(true);
    second.unmount();

    const third = setup({
      entry: entry({ installed: true, enabled: false, catalogMismatch: true }),
    });
    expect(screen.getByTestId('flow-state-badge').textContent).toBe('Paused');
    expect(screen.getByTestId('catalog-mismatch-notice').textContent).toContain(
      'did not match the bundled integration',
    );
    expect(screen.getByTestId('flow-installed-hint').textContent).toContain('already installed');
    expect(screen.getByTestId('flow-details-continue').hasAttribute('disabled')).toBe(true);
    third.unmount();
  });

  it('repairs consent for an existing instance by resuming it, never creating a duplicate', async () => {
    const user = userEvent.setup();
    const onChanged = vi.fn();
    vi.mocked(integrationService.getConsent).mockResolvedValue(consent);
    vi.mocked(integrationService.recordConsent).mockResolvedValue({
      ...consent,
      decisions: { sync: 'granted', secrets: 'granted' },
    });
    vi.mocked(integrationService.resumeIntegration).mockResolvedValue({ status: 'ACTIVE' });
    setup({
      entry: entry({ installed: true, enabled: false }),
      initialStep: 'permissions',
      repair: { instanceId: 'inst-2', patientId: 'pat-1' },
      onChanged,
    });
    await screen.findByTestId('permission-row-sync');
    await user.click(screen.getByTestId('consent-save'));
    await waitFor(() =>
      expect(integrationService.resumeIntegration).toHaveBeenCalledWith('inst-2', 'pat-1'),
    );
    expect(integrationService.submitConfigFlow).not.toHaveBeenCalled();
    expect(integrationService.getConfigFlow).not.toHaveBeenCalled();
    expect(onChanged).toHaveBeenCalled();
    expect(await screen.findByTestId('flow-step-done')).toBeTruthy();
    expect(screen.getByTestId('flow-step-done').textContent).toContain('Withings is enabled');
  });

  it('structurally blocks permissions/configure for an installed entry without a repair target', async () => {
    const first = setup({
      entry: entry({ installed: true, enabled: false }),
      initialStep: 'configure',
    });
    expect(await screen.findByTestId('flow-step-details')).toBeTruthy();
    expect(screen.queryByTestId('flow-step-configure')).toBeNull();
    expect(screen.queryByTestId('embedded-config-flow')).toBeNull();
    expect(screen.getByTestId('flow-details-continue').hasAttribute('disabled')).toBe(true);
    expect(screen.getByTestId('flow-step-tab-permissions')).toBeDisabled();
    expect(screen.getByTestId('flow-step-tab-configure')).toBeDisabled();
    expect(screen.getByTestId('flow-step-tab-done')).toBeDisabled();
    first.unmount();

    setup({
      entry: entry({ installed: true, enabled: false }),
      initialStep: 'permissions',
    });
    expect(await screen.findByTestId('flow-step-details')).toBeTruthy();
    expect(screen.queryByTestId('flow-step-permissions')).toBeNull();
    expect(integrationService.getConsent).not.toHaveBeenCalled();
  });

  it('does not double-submit resume while a repair is in flight', async () => {
    const user = userEvent.setup();
    let resolveResume: (value: { status: string }) => void = () => undefined;
    vi.mocked(integrationService.getConsent).mockResolvedValue(consent);
    vi.mocked(integrationService.recordConsent).mockResolvedValue({
      ...consent,
      decisions: { sync: 'granted', secrets: 'granted' },
    });
    vi.mocked(integrationService.resumeIntegration).mockReturnValue(
      new Promise((resolve) => {
        resolveResume = resolve;
      }),
    );
    setup({
      entry: entry({ installed: true, enabled: false }),
      initialStep: 'permissions',
      repair: { instanceId: 'inst-2', patientId: 'pat-1' },
    });
    await screen.findByTestId('permission-row-sync');
    await user.click(screen.getByTestId('consent-save'));
    await waitFor(() =>
      expect(integrationService.resumeIntegration).toHaveBeenCalledTimes(1),
    );
    const saveButton = screen.getByTestId('consent-save') as HTMLButtonElement;
    await waitFor(() => expect(saveButton.disabled).toBe(true));
    fireEvent.click(saveButton);
    fireEvent.click(saveButton);
    expect(integrationService.resumeIntegration).toHaveBeenCalledTimes(1);
    resolveResume({ status: 'ACTIVE' });
    expect(await screen.findByTestId('flow-step-done')).toBeTruthy();
    expect(integrationService.resumeIntegration).toHaveBeenCalledTimes(1);
  });

  it('lets users select visited setup steps and blocks unreached steps', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getConsent).mockResolvedValue(consent);

    setup();
    expect(screen.getByTestId('flow-step-tab-details')).toHaveAttribute('aria-current', 'step');
    expect(screen.getByTestId('flow-step-tab-permissions')).toBeDisabled();
    expect(screen.getByTestId('flow-step-tab-configure')).toBeDisabled();
    expect(screen.getByTestId('flow-step-tab-done')).toBeDisabled();

    await user.click(screen.getByTestId('flow-details-continue'));
    await screen.findByTestId('permission-row-sync');
    expect(screen.getByTestId('flow-step-tab-permissions')).toHaveAttribute('aria-current', 'step');
    expect(screen.getByTestId('flow-step-tab-details')).toBeEnabled();
    expect(screen.getByTestId('flow-step-tab-configure')).toBeDisabled();

    await user.click(screen.getByTestId('flow-step-tab-details'));
    expect(screen.getByTestId('catalog-install-flow')).toHaveAttribute('data-step', 'details');

    await user.click(screen.getByTestId('flow-step-tab-permissions'));
    expect(await screen.findByTestId('permission-row-sync')).toBeTruthy();
    expect(screen.getByTestId('catalog-install-flow')).toHaveAttribute('data-step', 'permissions');
  });

  it('offers a Back action on Configure that returns to Permissions', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getConsent).mockResolvedValue(consent);
    vi.mocked(integrationService.recordConsent).mockResolvedValue({
      ...consent,
      decisions: { sync: 'granted', secrets: 'granted' },
    });
    vi.mocked(integrationService.getConfigFlow).mockResolvedValue({
      step_id: 'config',
      title: 'Configure Withings',
      data_schema: { type: 'object', properties: { name: { type: 'string', title: 'Name' } } },
    });

    setup();
    await user.click(screen.getByTestId('flow-details-continue'));
    await screen.findByTestId('permission-row-sync');
    await user.click(screen.getByTestId('consent-save'));
    await screen.findByTestId('embedded-config-flow');

    expect(screen.getByTestId('flow-step-tab-configure')).toHaveAttribute('aria-current', 'step');
    expect(screen.getByTestId('flow-step-tab-permissions')).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'Back' }));
    expect(await screen.findByTestId('consent-permissions-step')).toBeTruthy();
    expect(screen.getByTestId('catalog-install-flow')).toHaveAttribute('data-step', 'permissions');
  });

  it('walks the full install flow and refreshes on success', async () => {
    const user = userEvent.setup();
    const onChanged = vi.fn();
    const onClose = vi.fn();
    vi.mocked(integrationService.getConsent).mockResolvedValue(consent);
    vi.mocked(integrationService.recordConsent).mockResolvedValue({
      ...consent,
      decisions: { sync: 'granted', secrets: 'granted' },
    });
    vi.mocked(integrationService.getConfigFlow).mockResolvedValue({
      step_id: 'config',
      title: 'Configure Withings',
      data_schema: { type: 'object', properties: { name: { type: 'string', title: 'Name' } } },
    });
    vi.mocked(integrationService.submitConfigFlow).mockResolvedValue({ message: 'ok' });

    setup({ onChanged, onClose });
    expect(screen.getByTestId('catalog-install-flow').getAttribute('data-step')).toBe('details');
    expect(screen.getByRole('list', { name: 'Setup steps' })).toBeTruthy();
    await user.click(screen.getByTestId('flow-details-continue'));

    expect(await screen.findByTestId('consent-permissions-step')).toBeTruthy();
    await screen.findByTestId('permission-row-sync');
    expect(integrationService.getConsent).toHaveBeenCalledWith('withings');
    await user.click(screen.getByTestId('consent-save'));

    await waitFor(() => expect(integrationService.recordConsent).toHaveBeenCalledTimes(1));
    expect(integrationService.recordConsent).toHaveBeenCalledWith('withings', {
      decisions: { sync: 'granted', secrets: 'granted' },
      echo: consent.echo,
    });

    const form = await screen.findByTestId('embedded-config-flow');
    expect(form).toBeTruthy();
    await user.click(await screen.findByText('Save Configuration'));
    await waitFor(() => expect(integrationService.submitConfigFlow).toHaveBeenCalledTimes(1));
    expect(integrationService.submitConfigFlow).toHaveBeenCalledWith(
      'withings',
      'pat-1',
      expect.objectContaining({ name: '' }),
      undefined,
    );
    expect(await screen.findByTestId('flow-step-done')).toBeTruthy();
    expect(onChanged).toHaveBeenCalled();
    await user.click(screen.getByTestId('flow-done-close'));
    expect(onClose).toHaveBeenCalled();
  });

  it('routes a config-flow 409 consent_required back to Permissions with missingCapabilities highlighted', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getConsent).mockResolvedValue(consent);
    vi.mocked(integrationService.recordConsent).mockResolvedValue(consent);
    vi.mocked(integrationService.getConfigFlow).mockResolvedValue({
      step_id: 'config',
      title: 'Configure Withings',
      data_schema: { type: 'object', properties: { name: { type: 'string', title: 'Name' } } },
    });
    vi.mocked(integrationService.submitConfigFlow).mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'consent_required',
            reasonKey: 'consent_required',
            missingCapabilities: ['secrets'],
          },
        },
      },
    });

    setup();
    await user.click(screen.getByTestId('flow-details-continue'));
    await screen.findByTestId('permission-row-secrets');
    await user.click(screen.getByTestId('consent-save'));
    await screen.findByTestId('embedded-config-flow');
    await user.click(await screen.findByText('Save Configuration'));

    await waitFor(() => expect(screen.getByTestId('flow-step-permissions')).toBeTruthy());
    await screen.findByTestId('missing-capabilities-alert');
    expect(screen.getByTestId('missing-capabilities-alert').textContent).toContain('Store credentials');
    expect(screen.getByTestId('permission-row-secrets').getAttribute('data-highlighted')).toBe('true');
    expect(integrationService.getConsent).toHaveBeenCalledTimes(2);
  });

  it('keeps the user on Permissions when a capability is denied', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getConsent).mockResolvedValue(consent);
    vi.mocked(integrationService.recordConsent).mockResolvedValue({
      ...consent,
      decisions: { sync: 'denied', secrets: 'granted' },
    });
    setup();
    await user.click(screen.getByTestId('flow-details-continue'));
    await screen.findByTestId('permission-row-sync');
    await user.click(screen.getByTestId('permission-switch-sync'));
    await user.click(screen.getByTestId('consent-save'));

    await waitFor(() => expect(screen.getByTestId('consent-save-error')).toBeTruthy());
    expect(screen.getByTestId('flow-step-permissions')).toBeTruthy();
    expect(screen.queryByTestId('flow-step-configure')).toBeNull();
  });

  it('closes on Escape via the dialog primitive (keyboard-complete)', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    setup({ onClose });
    expect(screen.getByRole('dialog')).toBeTruthy();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('falls back to the bundled icon when the catalog asset is missing', async () => {
    setup();
    const asset = await screen.findByTestId('catalog-asset-icon');
    await waitFor(() => expect(integrationService.getCatalogAsset).toHaveBeenCalledWith('withings'));
    expect(asset.getAttribute('data-asset-state')).toBe('fallback');
    expect(asset.querySelector('img')).toBeNull();
  });

  it('opens documentation for a safe same-origin docs path', async () => {
    const user = userEvent.setup();
    setup();
    await user.click(screen.getByRole('button', { name: 'Documentation' }));
    expect(await screen.findByTestId('mock-docs-dialog').then((el) => el.textContent)).toContain(
      'withings',
    );
    fireEvent.click(screen.getByText('close docs'));
  });
});
