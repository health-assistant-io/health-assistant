import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import IntegrationDetail from './IntegrationDetail';
import { integrationService } from '../../services/integrationService';

vi.mock('../../services/integrationService', () => ({
  integrationService: {
    getAvailable: vi.fn(),
    getDetails: vi.fn(),
    getDiagnostics: vi.fn(),
    resumeIntegration: vi.fn(),
    pauseIntegration: vi.fn(),
    removeIntegration: vi.fn(),
    getConfigFlow: vi.fn(),
    submitConfigFlow: vi.fn(),
    toggleDebugMode: vi.fn(),
    syncIntegration: vi.fn(),
    oauthStart: vi.fn(),
    executeAction: vi.fn(),
    getDebugLogs: vi.fn(),
  },
}));

vi.mock('../../services/notificationService', () => ({
  notificationService: {
    getPreferences: vi.fn().mockResolvedValue([]),
    setPreference: vi.fn(),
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
      const template =
        typeof fallbackOrOptions === 'string'
          ? fallbackOrOptions
          : key.split('.').pop() ?? key;
      const opts = typeof fallbackOrOptions === 'string' ? options : fallbackOrOptions;
      if (!opts) return template;
      return template.replace(/{{(\w+)}}/g, (_, name: string) => String(opts[name] ?? ''));
    },
  }),
}));

vi.mock('../../components/ui/integrations', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/ui/integrations')>();
  return {
    ...actual,
    IntegrationCard: ({
      renderActions,
      children,
    }: {
      renderActions?: () => React.ReactNode;
      children?: React.ReactNode;
    }) => (
      <div data-testid="integration-card">
        {renderActions?.()}
        {children}
      </div>
    ),
    ActionResultDialog: () => null,
  };
});

vi.mock('../../components/integrations/IntegrationDiagnostics', () => ({
  default: ({ integrationId, patientId }: { integrationId: string; patientId: string }) => (
    <div data-testid="detail-diagnostics">
      {integrationId}:{patientId}
    </div>
  ),
}));

vi.mock('../../components/integrations/UninstallIntegrationDialog', () => ({
  default: () => <div data-testid="uninstall-dialog-mock" />,
}));

vi.mock('../../components/integrations/ConfigFlowModal', () => ({
  default: () => null,
}));
vi.mock('../../components/integrations/IntegrationDocsDialog', () => ({
  default: () => null,
}));
vi.mock('../../components/integrations/ActionResultBlocks', () => ({
  default: () => null,
}));
vi.mock('../../components/integrations/BridgeConnectCard', () => ({
  BridgeConnectCard: () => null,
}));
vi.mock('../../components/integrations/PatientPickerModal', () => ({
  default: () => null,
}));
vi.mock('../../components/integrations/DebugConsole', () => ({
  DebugConsole: () => null,
}));
vi.mock('../../components/examinations/ExaminationCard', () => ({
  ExaminationCard: () => null,
}));

const pausedDetails = {
  id: 'inst-2',
  domain: 'withings',
  instance_name: 'Withings Scale',
  status: 'PAUSED',
  sync_status: { status: 'ok', consecutive_failures: 0 },
  sync_history: [],
  user_config: {},
  is_debug_enabled: false,
  sync_direction: 'pull_only',
  custom_actions: [],
};

const activeDetails = {
  ...pausedDetails,
  status: 'ACTIVE',
};

function renderDetail() {
  return render(
    <MemoryRouter initialEntries={['/settings/integrations/inst-2']}>
      <Routes>
        <Route path="/settings/integrations/:id" element={<IntegrationDetail />} />
        <Route path="/settings/integrations" element={<div data-testid="integrations-list-page" />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('IntegrationDetail — paused status, resume and diagnostics', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(integrationService.getAvailable).mockResolvedValue([]);
    vi.mocked(integrationService.getDetails).mockResolvedValue(pausedDetails);
    vi.mocked(integrationService.getDiagnostics).mockResolvedValue({
      status: 'PAUSED',
      requestCount: 0,
      circuit: { state: 'closed' },
      streams: [],
    });
  });

  it('renders a paused badge/banner, resume action and the diagnostics panel', async () => {
    renderDetail();
    expect(await screen.findByTestId('detail-paused-badge')).toBeTruthy();
    expect(screen.getByTestId('detail-paused-badge').textContent).toContain('Paused');
    expect(screen.getByTestId('detail-resume-button')).toBeTruthy();
    expect(screen.getByText('This integration is paused')).toBeTruthy();
    expect(screen.getByTestId('detail-diagnostics').textContent).toBe('inst-2:pat-1');
  });

  it('resumes the paused instance and reloads the details', async () => {
    const user = userEvent.setup();
    vi.mocked(integrationService.getDetails)
      .mockResolvedValueOnce(pausedDetails)
      .mockResolvedValueOnce(activeDetails);
    vi.mocked(integrationService.resumeIntegration).mockResolvedValue({ status: 'ACTIVE' });
    renderDetail();
    await screen.findByTestId('detail-resume-button');
    await user.click(screen.getByTestId('detail-resume-button'));
    await waitFor(() =>
      expect(integrationService.resumeIntegration).toHaveBeenCalledWith('inst-2', 'pat-1'),
    );
    await waitFor(() => expect(screen.queryByTestId('detail-paused-badge')).toBeNull());
    expect(screen.getByText('statusOk')).toBeTruthy();
  });

  it('shows a typed consent_required resume error with a review action', async () => {
    const user = userEvent.setup();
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
    renderDetail();
    await screen.findByTestId('detail-resume-button');
    await user.click(screen.getByTestId('detail-resume-button'));
    const error = await screen.findByTestId('detail-lifecycle-error');
    expect(error.textContent).toContain('Grant all required permissions');
    expect(error.textContent).not.toContain('consent_required');
    expect(screen.getByText('Review permissions')).toBeTruthy();
    expect(screen.getByTestId('detail-paused-badge')).toBeTruthy();
  });

  it('replaces the generic confirm with the retention dialog from the danger zone', async () => {
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId('detail-paused-badge');
    await user.click(screen.getByRole('button', { name: 'settings' }));
    await user.click(await screen.findByText('remove_integration'));
    expect(screen.getByTestId('uninstall-dialog-mock')).toBeTruthy();
  });
});
