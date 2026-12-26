import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

vi.mock('react-i18next', async () => {
  const en = (await import('../../../locales/en.json')).default as Record<string, unknown>;
  const resolve = (key: string): string => {
    let current: unknown = en;
    for (const part of key.split('.')) {
      if (typeof current !== 'object' || current === null) break;
      current = (current as Record<string, unknown>)[part];
    }
    return typeof current === 'string' ? current : key;
  };
  const t = (key: string, options?: unknown, fallback?: string) => {
    let out = resolve(key);
    if (out === key && typeof fallback === 'string') out = fallback;
    if (options && typeof options === 'object') {
      for (const [name, value] of Object.entries(options as Record<string, unknown>)) {
        out = out.split(`{{${name}}}`).join(String(value));
      }
    }
    return out;
  };
  return {
    useTranslation: () => ({ t, i18n: { language: 'en' } }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

const {
  getBiomarkerByIdMock,
  getBiomarkerTrendsMock,
  getCgmAnalyticsMock,
} = vi.hoisted(() => ({
  getBiomarkerByIdMock: vi.fn(),
  getBiomarkerTrendsMock: vi.fn(),
  getCgmAnalyticsMock: vi.fn(),
}));

vi.mock('../../../services/biomarkerService', () => ({
  __esModule: true,
  default: {
    getBiomarkerById: (...args: unknown[]) => getBiomarkerByIdMock(...args),
    getUnits: vi.fn().mockResolvedValue([]),
    getAllBiomarkers: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock('../../../services/analyticsService', () => ({
  getBiomarkerTrends: (...args: unknown[]) => getBiomarkerTrendsMock(...args),
  getCgmAnalytics: (...args: unknown[]) => getCgmAnalyticsMock(...args),
}));

vi.mock('../../../components/biomarkers/tabs', () => ({
  BiomarkerInfoTab: () => <div data-testid="info-tab" />,
  BiomarkerHistoryTab: () => <div data-testid="history-tab" />,
  BiomarkerRelationsTab: () => <div data-testid="relations-tab" />,
  BiomarkerSnapshotTab: () => <div data-testid="snapshot-tab" />,
  BiomarkerTechnicalTab: () => <div data-testid="technical-tab" />,
  BiomarkerTrendTab: ({ filteredTrends }: { filteredTrends: any[] }) => (
    <div data-testid="trend-tab" data-count={filteredTrends.length} />
  ),
}));

vi.mock('../../../components/biomarkers/CgmAnalyticsTab', () => ({
  CgmAnalyticsTab: ({
    biomarker,
    patientId,
  }: {
    biomarker: { code?: string };
    patientId: string;
  }) => (
    <div
      data-testid="cgm-tab"
      data-code={biomarker.code ?? ''}
      data-patient={patientId}
    />
  ),
}));

import { usePatientStore } from '../../../store/slices/patientSlice';
import BiomarkerDetail from '../BiomarkerDetail';
import type { Biomarker } from '../../../types/biomarker';

const GLUCOSE: Biomarker = {
  id: 'bio-1',
  slug: 'glucose',
  name: 'Glucose',
  coding_system: 'loinc',
  code: '2339-0',
  aliases: [],
  available_reports: ['cgm'],
  preferred_unit_symbol: 'mg/dL',
  reference_range_min: 70,
  reference_range_max: 99,
  value_type: 'quantity',
};

const GLUCOSE_FASTING: Biomarker = {
  ...GLUCOSE,
  id: 'bio-2',
  slug: 'glucose-fasting',
  name: 'Fasting Glucose',
  code: '2345-7',
  available_reports: ['cgm'],
};

const GLUCOSE_NO_REPORTS: Biomarker = {
  ...GLUCOSE,
  available_reports: [],
};

const GLUCOSE_WITHOUT_REPORTS_FIELD: Biomarker = (() => {
  const { available_reports: _omitted, ...withoutReportsField } = GLUCOSE;
  return withoutReportsField;
})();

const GLUCOSE_HOSTILE_REPORTS: Biomarker = {
  ...GLUCOSE,
  available_reports: ['cgm', '__proto__', 'constructor', 'future-report', '<script>alert(1)</script>'],
};

const HBA1C: Biomarker = {
  ...GLUCOSE,
  id: 'bio-3',
  slug: 'hba1c',
  name: 'HbA1c',
  code: '4548-4',
  available_reports: [],
};

const HBA1C_WITH_CGM: Biomarker = {
  ...HBA1C,
  id: 'bio-4',
  available_reports: ['cgm'],
};

const HEART_RATE_TELEMETRY: Biomarker = {
  ...GLUCOSE,
  id: 'bio-hr',
  slug: 'heart-rate',
  name: 'Heart rate',
  available_reports: [],
  is_telemetry: true,
};

function setBiomarker(fixture: Biomarker) {
  getBiomarkerByIdMock.mockResolvedValue(fixture);
  getBiomarkerTrendsMock.mockResolvedValue({ biomarkers: { [fixture.slug]: [] } });
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route
          path="/biomarkers/details/:biomarkerId/:activeTab"
          element={<BiomarkerDetail />}
        />
      </Routes>
    </MemoryRouter>,
  );
}

describe('BiomarkerDetail CGM Analytics tab', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setBiomarker(GLUCOSE);
    getCgmAnalyticsMock.mockResolvedValue({});
    usePatientStore.setState({
      currentPatient: {
        id: 'p1',
        name: { family: 'Doe', given: ['Jane'] },
        gender: 'female',
      },
    });
  });

  it('defaults telemetry trends to the last 7 days so recent history renders', async () => {
    const now = Date.now();
    const history = [
      {
        date: new Date(now - 2 * 3600_000).toISOString(),
        value: 72,
        unit: 'bpm',
        name: 'Heart rate',
        source_type: 'telemetry',
      },
      {
        date: new Date(now - 3600_000).toISOString(),
        value: 80,
        unit: 'bpm',
        name: 'Heart rate',
        source_type: 'telemetry',
      },
    ];
    getBiomarkerByIdMock.mockResolvedValue(HEART_RATE_TELEMETRY);
    getBiomarkerTrendsMock.mockResolvedValue({ biomarkers: { 'heart-rate': history } });

    renderAt('/biomarkers/details/bio-hr/trend');

    await waitFor(() => {
      expect(screen.getByTestId('trend-tab')).toHaveAttribute('data-count', '2');
    });
    expect(
      getBiomarkerTrendsMock.mock.calls.some(
        ([, slug, period, patientId]) =>
          slug === 'heart-rate' && period === 'last-7-days' && patientId === 'p1',
      ),
    ).toBe(true);
    expect(getBiomarkerTrendsMock.mock.calls.some(([, , period]) => period === 'last-24-hours')).toBe(
      false,
    );
  });

  it('shows the CGM Analytics tab when the server reports ["cgm"] for glucose', async () => {
    setBiomarker(GLUCOSE);
    renderAt('/biomarkers/details/bio-1/trend');
    expect(
      await screen.findByRole('tab', { name: 'CGM Analytics' }),
    ).toBeInTheDocument();
  });

  it('shows the CGM Analytics tab for a fasting glucose definition reported by the server', async () => {
    setBiomarker(GLUCOSE_FASTING);
    renderAt('/biomarkers/details/bio-2/trend');
    expect(
      await screen.findByRole('tab', { name: 'CGM Analytics' }),
    ).toBeInTheDocument();
  });

  it('shows no report tab when an old server omits available_reports', async () => {
    setBiomarker(GLUCOSE_WITHOUT_REPORTS_FIELD);
    renderAt('/biomarkers/details/bio-1/trend');
    expect(await screen.findByRole('tab', { name: 'Trend' })).toBeInTheDocument();
    expect(
      screen.queryByRole('tab', { name: 'CGM Analytics' }),
    ).not.toBeInTheDocument();
  });

  it('hides the report tab when the server reports an empty list', async () => {
    setBiomarker(GLUCOSE_NO_REPORTS);
    renderAt('/biomarkers/details/bio-1/trend');
    expect(await screen.findByRole('tab', { name: 'Trend' })).toBeInTheDocument();
    expect(
      screen.queryByRole('tab', { name: 'CGM Analytics' }),
    ).not.toBeInTheDocument();
  });

  it('ignores unknown and hostile report ids while keeping known reports', async () => {
    setBiomarker(GLUCOSE_HOSTILE_REPORTS);
    renderAt('/biomarkers/details/bio-1/trend');
    expect(
      await screen.findByRole('tab', { name: 'CGM Analytics' }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: 'future-report' })).not.toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: '__proto__' })).not.toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: 'constructor' })).not.toBeInTheDocument();
  });

  it('hides the CGM Analytics tab for non-glucose biomarkers with []', async () => {
    setBiomarker(HBA1C);
    renderAt('/biomarkers/details/bio-3/trend');
    expect(await screen.findByRole('tab', { name: 'Trend' })).toBeInTheDocument();
    expect(
      screen.queryByRole('tab', { name: 'CGM Analytics' }),
    ).not.toBeInTheDocument();
  });

  it('follows server availability even for a non-glucose definition', async () => {
    setBiomarker(HBA1C_WITH_CGM);
    renderAt('/biomarkers/details/bio-4/trend');
    expect(
      await screen.findByRole('tab', { name: 'CGM Analytics' }),
    ).toBeInTheDocument();
  });

  it('opens the CGM tab from a URL deep link with the patient id', async () => {
    renderAt('/biomarkers/details/bio-1/cgm');
    const panel = await screen.findByTestId('cgm-tab');
    expect(panel).toHaveAttribute('data-code', '2339-0');
    expect(panel).toHaveAttribute('data-patient', 'p1');
    expect(
      screen.getByRole('tab', { name: 'CGM Analytics' }),
    ).toBeInTheDocument();
  });

  it.each([
    ['empty available_reports', GLUCOSE_NO_REPORTS],
    ['missing available_reports', GLUCOSE_WITHOUT_REPORTS_FIELD],
  ])('falls back to Trend for /cgm with %s', async (_label, fixture) => {
    setBiomarker(fixture);
    renderAt('/biomarkers/details/bio-1/cgm');
    expect(await screen.findByTestId('trend-tab')).toBeInTheDocument();
    expect(screen.queryByTestId('cgm-tab')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('tab', { name: 'CGM Analytics' }),
    ).not.toBeInTheDocument();
  });

  it('falls back to Trend when a non-glucose biomarker opens /cgm with []', async () => {
    setBiomarker(HBA1C);
    renderAt('/biomarkers/details/bio-3/cgm');

    expect(await screen.findByTestId('trend-tab')).toBeInTheDocument();
    expect(screen.queryByTestId('cgm-tab')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('tab', { name: 'CGM Analytics' }),
    ).not.toBeInTheDocument();
  });

  it('switches to the CGM tab body when the tab button is clicked', async () => {
    const user = userEvent.setup();
    renderAt('/biomarkers/details/bio-1/trend');
    expect(await screen.findByTestId('trend-tab')).toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'CGM Analytics' }));
    expect(await screen.findByTestId('cgm-tab')).toBeInTheDocument();
  });

  it('keeps the base tabs and their navigation unchanged', async () => {
    const user = userEvent.setup();
    renderAt('/biomarkers/details/bio-1/trend');

    for (const name of ['Trend', 'Clinical', 'History', 'Relations', 'Technical']) {
      expect(await screen.findByRole('tab', { name })).toBeInTheDocument();
    }
    await user.click(screen.getByRole('tab', { name: 'Clinical' }));
    expect(await screen.findByTestId('info-tab')).toBeInTheDocument();
  });
});
