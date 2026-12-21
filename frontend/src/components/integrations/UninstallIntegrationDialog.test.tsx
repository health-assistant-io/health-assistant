import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import UninstallIntegrationDialog from './UninstallIntegrationDialog';
import { integrationService } from '../../services/integrationService';

vi.mock('../../services/integrationService', () => ({
  integrationService: {
    removeIntegration: vi.fn(),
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

describe('UninstallIntegrationDialog — data retention confirmation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('states what is deleted and what is kept before uninstalling', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <UninstallIntegrationDialog
        integrationId="inst-1"
        patientId="pat-1"
        name="Withings"
        onClose={onClose}
      />,
    );
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByText('Remove Withings?')).toBeTruthy();
    expect(screen.getByTestId('uninstall-confirm-deleted').textContent).toContain(
      'The integration instance and its configuration',
    );
    expect(screen.getByTestId('uninstall-confirm-retained').textContent).toContain(
      'Stored observations and clinical records stay in the record',
    );
    expect(screen.getByTestId('uninstall-confirm-retained').textContent).toContain(
      'Share links are revoked but kept',
    );
    expect(screen.getByTestId('uninstall-confirm-retained').textContent).toContain(
      'Mobile push targets are deactivated but kept',
    );
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onClose).toHaveBeenCalled();
    expect(integrationService.removeIntegration).not.toHaveBeenCalled();
  });

  it('calls DELETE and renders the response dataRetention (deleted vs retained)', async () => {
    const user = userEvent.setup();
    const onRemoved = vi.fn();
    const onClose = vi.fn();
    const result = {
      message: 'Integration removed successfully.',
      dataRetention: {
        deleted: ['integration_instance', 'integration_credentials', 'mystery_deleted'],
        retained: [
          'stored_observations_and_clinical_records',
          'revoked_share_links',
          'deactivated_mobile_push_targets',
          'mystery_retained',
        ],
      },
    };
    vi.mocked(integrationService.removeIntegration).mockResolvedValue(result);

    render(
      <UninstallIntegrationDialog
        integrationId="inst-1"
        patientId="pat-1"
        name="Withings"
        onClose={onClose}
        onRemoved={onRemoved}
      />,
    );
    await user.click(screen.getByTestId('uninstall-confirm'));

    await waitFor(() =>
      expect(integrationService.removeIntegration).toHaveBeenCalledWith('inst-1', 'pat-1'),
    );
    expect(await screen.findByTestId('uninstall-deleted-list')).toBeTruthy();
    expect(screen.getByTestId('uninstall-deleted-list').textContent).toContain('Stored credentials and tokens');
    expect(screen.getByTestId('uninstall-deleted-list').textContent).toContain(
      'Other integration data is deleted',
    );
    expect(screen.getByTestId('uninstall-retained-list').textContent).toContain(
      'Stored observations and clinical records stay in the record',
    );
    expect(screen.getByTestId('uninstall-retained-list').textContent).toContain(
      'Share links are revoked but kept',
    );
    expect(screen.getByTestId('uninstall-retained-list').textContent).toContain(
      'Mobile push targets are deactivated but kept',
    );
    expect(screen.getByTestId('uninstall-retained-list').textContent).toContain(
      'Other data is kept',
    );
    expect(onRemoved).toHaveBeenCalledWith(result);
    await user.click(screen.getByTestId('uninstall-close'));
    expect(onClose).toHaveBeenCalled();
  });

  it('surfaces a typed error and stays on the confirmation view', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.removeIntegration).mockRejectedValue({
      response: { status: 404, data: { detail: { code: 'integration_not_found' } } },
    });
    render(
      <UninstallIntegrationDialog
        integrationId="inst-1"
        patientId="pat-1"
        name="Withings"
        onClose={vi.fn()}
      />,
    );
    await user.click(screen.getByTestId('uninstall-confirm'));
    const alert = await screen.findByTestId('uninstall-error');
    expect(alert.getAttribute('role')).toBe('alert');
    expect(alert.textContent).toContain('This integration is unavailable');
    expect(alert.textContent).not.toContain('integration_not_found');
    expect(screen.getByTestId('uninstall-confirm')).toBeTruthy();
  });
});
