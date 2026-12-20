import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ConsentPermissionsStep from './ConsentPermissionsStep';
import { integrationService, type ConsentPayload } from '../../services/integrationService';

vi.mock('../../services/integrationService', () => ({
  integrationService: {
    getConsent: vi.fn(),
    recordConsent: vi.fn(),
  },
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, fallbackOrOptions?: string | Record<string, unknown>, options?: Record<string, unknown>) => {
      const template = typeof fallbackOrOptions === 'string' ? fallbackOrOptions : key;
      const opts = typeof fallbackOrOptions === 'string' ? options : fallbackOrOptions;
      if (!opts) return template;
      return template.replace(/{{(\w+)}}/g, (_, name: string) => String(opts[name] ?? ''));
    },
  }),
}));

const basePayload: ConsentPayload = {
  extensionId: 'withings',
  domain: 'withings',
  version: '1.1.0',
  manifestDigest: 'a'.repeat(64),
  capabilities: ['sync', 'secrets'],
  dataClasses: ['observation', 'examination'],
  decisions: {},
  echo: { digest: 'a'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
};

describe('ConsentPermissionsStep (bundled-manifest permission truth)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('loads bundled-manifest consent, renders host copy and labels the switches', async () => {
    vi.mocked(integrationService.getConsent).mockResolvedValue(basePayload);
    render(<ConsentPermissionsStep domain="withings" onCompleted={vi.fn()} />);

    expect(screen.getByRole('status').textContent).toContain('Loading permissions');
    expect(await screen.findByTestId('permission-row-sync')).toBeTruthy();
    expect(screen.getByText('Scheduled sync')).toBeTruthy();
    expect(screen.getByText('Pulls data on a schedule.')).toBeTruthy();
    expect(screen.getByText('Measurements and readings')).toBeTruthy();
    expect(screen.getByText('Examinations and lab reports')).toBeTruthy();
    expect(screen.getByTestId('consent-version-line').textContent).toContain('Version 1.1.0');
    expect(screen.getByTestId('consent-version-line').textContent).toContain('a'.repeat(12));

    const syncSwitch = screen.getByTestId('permission-switch-sync');
    expect(syncSwitch.getAttribute('role')).toBe('switch');
    expect(syncSwitch.getAttribute('aria-checked')).toBe('true');
    expect(syncSwitch.getAttribute('aria-label')).toBe('Allow: Scheduled sync');
  });

  it('respects existing denied decisions and marks carried-over grants', async () => {
    vi.mocked(integrationService.getConsent).mockResolvedValue({
      ...basePayload,
      decisions: { sync: 'granted', secrets: 'denied' },
    });
    render(<ConsentPermissionsStep domain="withings" onCompleted={vi.fn()} />);
    await screen.findByTestId('permission-row-sync');

    expect(screen.getByTestId('permission-switch-secrets').getAttribute('aria-checked')).toBe('false');
    expect(screen.getByTestId('permission-decision-secrets').textContent).toBe('Denied');
    expect(screen.getByTestId('permission-decision-sync').textContent).toBe('Allowed');
    expect(screen.getByTestId('permission-row-sync').textContent).toContain(
      'Carried over from a previous grant',
    );
    expect(screen.getByTestId('permission-row-secrets').textContent).toContain('Previously denied');
  });

  it('highlights missingCapabilities returned by a 409 consent_required refusal', async () => {
    vi.mocked(integrationService.getConsent).mockResolvedValue(basePayload);
    render(
      <ConsentPermissionsStep
        domain="withings"
        missingCapabilities={['secrets']}
        onCompleted={vi.fn()}
      />,
    );
    await screen.findByTestId('permission-row-secrets');
    expect(screen.getByTestId('missing-capabilities-alert').textContent).toContain(
      'Store credentials',
    );
    expect(screen.getByTestId('permission-row-secrets').getAttribute('data-highlighted')).toBe('true');
    expect(screen.getByTestId('permission-row-sync').getAttribute('data-highlighted')).toBe('false');
    expect(screen.getByTestId('permission-row-secrets').textContent).toContain('Required');
  });

  it('POSTs decisions with the host echo and proceeds only when all are granted', async () => {
    const user = userEvent.setup();
    const onCompleted = vi.fn();
    vi.mocked(integrationService.getConsent).mockResolvedValue(basePayload);
    vi.mocked(integrationService.recordConsent).mockImplementation(async (_domain, body) => ({
      ...basePayload,
      decisions: body.decisions,
    }));
    render(<ConsentPermissionsStep domain="withings" onCompleted={onCompleted} />);
    await screen.findByTestId('permission-row-sync');

    await user.click(screen.getByTestId('consent-save'));
    await waitFor(() => expect(integrationService.recordConsent).toHaveBeenCalledTimes(1));
    expect(integrationService.recordConsent).toHaveBeenCalledWith('withings', {
      decisions: { sync: 'granted', secrets: 'granted' },
      echo: basePayload.echo,
    });
    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(onCompleted.mock.calls[0][0].decisions).toEqual({ sync: 'granted', secrets: 'granted' });
  });

  it('blocks continuation when a permission is denied and announces the warning', async () => {
    const user = userEvent.setup();
    const onCompleted = vi.fn();
    vi.mocked(integrationService.getConsent).mockResolvedValue(basePayload);
    vi.mocked(integrationService.recordConsent).mockImplementation(async (_domain, body) => ({
      ...basePayload,
      decisions: body.decisions,
    }));
    render(<ConsentPermissionsStep domain="withings" onCompleted={onCompleted} />);
    await screen.findByTestId('permission-row-secrets');

    await user.click(screen.getByTestId('permission-switch-sync'));
    expect(screen.getByTestId('permission-switch-sync').getAttribute('aria-checked')).toBe('false');
    await user.click(screen.getByTestId('consent-save'));

    await waitFor(() => expect(integrationService.recordConsent).toHaveBeenCalledTimes(1));
    expect(integrationService.recordConsent).toHaveBeenCalledWith('withings', {
      decisions: { sync: 'denied', secrets: 'granted' },
      echo: basePayload.echo,
    });
    expect(onCompleted).not.toHaveBeenCalled();
    expect(screen.getByTestId('consent-save-error').textContent).toContain('Some permissions are denied');
    expect(screen.getByTestId('consent-status').textContent).toContain('Permissions saved');
  });

  it('shows a typed, translated load error with retry instead of the raw code', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getConsent)
      .mockRejectedValueOnce({
        response: {
          status: 409,
          data: { detail: { code: 'integration_revoked', reasonKey: 'security_revoked' } },
        },
      })
      .mockResolvedValueOnce(basePayload);
    render(<ConsentPermissionsStep domain="withings" onCompleted={vi.fn()} />);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('security');
    expect(alert.textContent).not.toContain('integration_revoked');
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByTestId('permission-row-sync')).toBeTruthy();
    expect(integrationService.getConsent).toHaveBeenCalledTimes(2);
  });

  it('surfaces save errors and requires the echo before saving', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getConsent).mockResolvedValue({ ...basePayload, echo: undefined });
    render(<ConsentPermissionsStep domain="withings" onCompleted={vi.fn()} />);
    await screen.findByTestId('permission-row-sync');
    await user.click(screen.getByTestId('consent-save'));
    expect(screen.getByTestId('consent-save-error').textContent).toContain('permission echo is missing');
    expect(integrationService.recordConsent).not.toHaveBeenCalled();
  });

  it('falls back to a safe label for an unknown capability id and never blanks', async () => {
    vi.mocked(integrationService.getConsent).mockResolvedValue({
      ...basePayload,
      capabilities: ['sync', 'mystery-capability'],
    });
    render(<ConsentPermissionsStep domain="withings" onCompleted={vi.fn()} />);
    await screen.findByTestId('permission-row-mystery-capability');
    expect(screen.getByTestId('permission-row-mystery-capability').textContent).toContain(
      'Additional access',
    );
    expect(screen.getByTestId('permission-row-mystery-capability').textContent).toContain(
      'does not describe',
    );
  });
});
