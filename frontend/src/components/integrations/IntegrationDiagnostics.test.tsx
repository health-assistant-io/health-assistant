import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import IntegrationDiagnostics from './IntegrationDiagnostics';
import { integrationService } from '../../services/integrationService';

vi.mock('../../services/integrationService', () => ({
  integrationService: {
    getDiagnostics: vi.fn(),
  },
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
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

describe('IntegrationDiagnostics', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows loading, then typed diagnostics with human labels', async () => {
    vi.mocked(integrationService.getDiagnostics).mockResolvedValue({
      integrationId: 'inst-1',
      domain: 'withings',
      status: 'ERROR',
      generatedAt: '2026-12-20T00:00:00Z',
      lastRun: {
        status: 'failed',
        startedAt: '2026-12-20T00:00:00Z',
        completedAt: '2026-12-20T00:01:00Z',
        recordsSynced: 0,
        errorClass: 'auth',
      },
      lastAttemptAt: '2026-12-20T00:00:00Z',
      errorClass: 'auth',
      requestCount: 7,
      backoff: {
        active: true,
        nextRetryAt: '2026-12-20T01:00:00Z',
        consecutiveFailures: 5,
      },
      rateLimit: {
        limited: true,
        nextRetryAt: '2026-12-20T01:00:00Z',
        retryAfterSeconds: 120,
        lastErrorClass: 'rate-limited',
      },
      circuit: {
        state: 'open',
        consecutive_failures: 5,
        threshold: 5,
        cooldown_seconds: 900,
        manual_probe_interval_seconds: 60,
        open_until: '2026-12-20T00:15:00Z',
        retry_after_seconds: 900,
        last_error_class: 'rate-limited',
        last_error_at: '2026-12-20T00:00:00Z',
        last_success_at: '2026-12-19T23:00:00Z',
      },
      streams: [
        {
          stream: 'measures',
          cursor_key: 'lastupdate',
          last_success_at: '2026-12-19T23:00:00Z',
          last_error_class: 'auth',
          consecutive_failures: 5,
          next_retry_at: '2026-12-20T01:00:00Z',
          circuit_state: 'half_open',
        },
      ],
    });

    render(<IntegrationDiagnostics integrationId="inst-1" patientId="pat-1" />);
    expect(screen.getByRole('status').textContent).toContain('Loading diagnostics');
    expect(await screen.findByTestId('diagnostics-summary')).toBeTruthy();
    expect(integrationService.getDiagnostics).toHaveBeenCalledWith('inst-1', 'pat-1');
    expect(screen.getByTestId('diagnostics-status').textContent).toBe('Error');
    expect(screen.getByTestId('diagnostics-run-status').textContent).toBe('Failed');
    expect(screen.getByTestId('diagnostics-request-count').textContent).toBe('7');
    expect(screen.getByTestId('diagnostics-error-class').textContent).toBe('Authentication failed');
    expect(screen.getByTestId('diagnostics-last-run').textContent).toContain('Authentication failed');
    expect(screen.getByTestId('diagnostics-backoff').textContent).toContain('Retry scheduled');
    expect(screen.getByTestId('diagnostics-backoff').textContent).toContain('5');
    expect(screen.getByTestId('diagnostics-rate-limit').textContent).toContain('Rate-limited');
    expect(screen.getByTestId('diagnostics-rate-limit').textContent).toContain('120');
    expect(screen.getByTestId('diagnostics-circuit-state').textContent).toBe('Open');
    expect(screen.getByTestId('diagnostics-circuit').textContent).toContain('900');
    expect(screen.getByTestId('diagnostics-circuit').textContent).toContain('60');
    expect(screen.getByTestId('diagnostics-streams').textContent).toContain('measures');
    expect(screen.getByTestId('diagnostics-stream-0').textContent).toContain('Half-open');
    expect(screen.getByTestId('diagnostics-stream-0').textContent).toContain(
      'Authentication failed',
    );
  });

  it('uses an unknown-error label for an unrecognised error class instead of raw text', async () => {
    vi.mocked(integrationService.getDiagnostics).mockResolvedValue({
      integrationId: 'inst-1',
      status: 'ACTIVE',
      requestCount: 0,
      lastRun: null,
      errorClass: 'some-raw-remote-text',
      backoff: { active: false, nextRetryAt: null, consecutiveFailures: 0 },
      rateLimit: { limited: false, retryAfterSeconds: 0 },
      circuit: { state: 'closed', consecutive_failures: 0, threshold: 5 },
      streams: [],
    });
    render(<IntegrationDiagnostics integrationId="inst-1" patientId="pat-1" />);
    await screen.findByTestId('diagnostics-summary');
    expect(screen.getByTestId('diagnostics-status').textContent).toBe('Active');
    expect(screen.getByTestId('diagnostics-error-class').textContent).toBe('Unknown error');
    expect(screen.getByTestId('diagnostics-error-class').textContent).not.toContain(
      'some-raw-remote-text',
    );
    expect(screen.getByTestId('diagnostics-last-run').textContent).toContain(
      'No sync runs recorded yet',
    );
    expect(screen.getByTestId('diagnostics-streams').textContent).toContain(
      'No stream state recorded yet',
    );
    expect(screen.getByTestId('diagnostics-circuit-state').textContent).toBe('Closed');
  });

  it('does not fabricate optional blocks or raw status enums when fields are absent', async () => {
    vi.mocked(integrationService.getDiagnostics).mockResolvedValue({
      integrationId: 'inst-1',
      status: 'mystery-raw-status',
      requestCount: 0,
      lastRun: null,
      streams: [],
    });
    render(<IntegrationDiagnostics integrationId="inst-1" patientId="pat-1" />);
    await screen.findByTestId('diagnostics-summary');
    expect(screen.getByTestId('diagnostics-status').textContent).toBe('Unknown status');
    expect(screen.getByTestId('diagnostics-status').textContent).not.toContain('mystery-raw-status');
    expect(screen.getByTestId('diagnostics-backoff-missing').textContent).toBe('Not reported');
    expect(screen.getByTestId('diagnostics-rate-limit-missing').textContent).toBe('Not reported');
    expect(screen.getByTestId('diagnostics-circuit-missing').textContent).toBe('Not reported');
    expect(screen.queryByTestId('diagnostics-circuit-state')).toBeNull();
    const blocks = `${screen.getByTestId('diagnostics-backoff').textContent} ${screen
      .getByTestId('diagnostics-rate-limit')
      .textContent} ${screen.getByTestId('diagnostics-circuit').textContent}`;
    expect(blocks).not.toContain('Closed');
    expect(blocks).not.toContain('Not rate-limited');
    expect(blocks).not.toContain('Retry scheduled');
  });

  it('renders dashes/unknown labels for absent stream, run and circuit fields', async () => {
    vi.mocked(integrationService.getDiagnostics).mockResolvedValue({
      integrationId: 'inst-1',
      status: 'ACTIVE',
      requestCount: 0,
      lastRun: { status: 'success' },
      circuit: { consecutive_failures: 2 },
      streams: [{ stream: 'measures' }],
    });
    render(<IntegrationDiagnostics integrationId="inst-1" patientId="pat-1" />);
    await screen.findByTestId('diagnostics-summary');
    expect(screen.getByTestId('diagnostics-records-synced').textContent).toBe('—');
    expect(screen.getByTestId('diagnostics-stream-circuit-state').textContent).toBe('—');
    expect(screen.getByTestId('diagnostics-stream-failures').textContent).toBe('—');
    expect(screen.getByTestId('diagnostics-circuit-state').textContent).toBe('Unknown state');
    expect(screen.getByTestId('diagnostics-circuit-state').textContent).not.toBe('Closed');
  });

  it('shows a typed error with retry and recovers', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getDiagnostics)
      .mockRejectedValueOnce({
        response: { status: 503, data: { detail: { code: 'catalog_unavailable' } } },
      })
      .mockResolvedValueOnce({ status: 'ACTIVE', requestCount: 1, circuit: { state: 'closed' } });
    render(<IntegrationDiagnostics integrationId="inst-1" patientId="pat-1" />);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('catalog is unavailable');
    expect(alert.textContent).not.toContain('catalog_unavailable');
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByTestId('diagnostics-summary')).toBeTruthy();
    expect(integrationService.getDiagnostics).toHaveBeenCalledTimes(2);
  });

  it('has an accessible section heading and refresh control', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getDiagnostics).mockResolvedValue({
      status: 'ACTIVE',
      requestCount: 0,
      circuit: { state: 'closed' },
      streams: [],
    });
    render(<IntegrationDiagnostics integrationId="inst-1" patientId="pat-1" />);
    await screen.findByTestId('diagnostics-summary');
    expect(screen.getByRole('region', { name: 'Diagnostics' })).toBeTruthy();
    await user.click(screen.getByTestId('diagnostics-refresh'));
    await waitFor(() => expect(integrationService.getDiagnostics).toHaveBeenCalledTimes(2));
  });
});
