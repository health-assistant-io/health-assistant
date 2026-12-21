import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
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
  BiomarkerTrendTab: () => <div data-testid="trend-tab" />,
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
};

const HBA1C: Biomarker = {
  ...GLUCOSE,
  id: 'bio-3',
  slug: 'hba1c',
  name: 'HbA1c',
  code: '4548-4',
};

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
    getBiomarkerByIdMock.mockResolvedValue(GLUCOSE);
    getBiomarkerTrendsMock.mockResolvedValue({ biomarkers: { glucose: [] } });
    getCgmAnalyticsMock.mockResolvedValue({});
    usePatientStore.setState({
      currentPatient: {
        id: 'p1',
        name: { family: 'Doe', given: ['Jane'] },
        gender: 'female',
      },
    });
  });

  it('shows the CGM Analytics tab for the glucose code 2339-0', async () => {
    renderAt('/biomarkers/details/bio-1/trend');
    expect(
      await screen.findByRole('button', { name: 'CGM Analytics' }),
    ).toBeInTheDocument();
  });

  it('shows the CGM Analytics tab for the glucose-fasting slug', async () => {
    getBiomarkerByIdMock.mockResolvedValue(GLUCOSE_FASTING);
    getBiomarkerTrendsMock.mockResolvedValue({ biomarkers: { 'glucose-fasting': [] } });
    renderAt('/biomarkers/details/bio-2/trend');
    expect(
      await screen.findByRole('button', { name: 'CGM Analytics' }),
    ).toBeInTheDocument();
  });

  it('hides the CGM Analytics tab for non-glucose biomarkers', async () => {
    getBiomarkerByIdMock.mockResolvedValue(HBA1C);
    getBiomarkerTrendsMock.mockResolvedValue({ biomarkers: { hba1c: [] } });
    renderAt('/biomarkers/details/bio-3/trend');
    expect(await screen.findByRole('button', { name: 'Trend' })).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'CGM Analytics' }),
    ).not.toBeInTheDocument();
  });

  it('opens the CGM tab from a URL deep link with the patient id', async () => {
    renderAt('/biomarkers/details/bio-1/cgm');
    const panel = await screen.findByTestId('cgm-tab');
    expect(panel).toHaveAttribute('data-code', '2339-0');
    expect(panel).toHaveAttribute('data-patient', 'p1');
    expect(
      screen.getByRole('button', { name: 'CGM Analytics' }),
    ).toBeInTheDocument();
  });

  it('switches to the CGM tab body when the tab button is clicked', async () => {
    const user = userEvent.setup();
    renderAt('/biomarkers/details/bio-1/trend');
    expect(await screen.findByTestId('trend-tab')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'CGM Analytics' }));
    expect(await screen.findByTestId('cgm-tab')).toBeInTheDocument();
  });

  it('falls back to Trend when a non-glucose biomarker opens /cgm', async () => {
    getBiomarkerByIdMock.mockResolvedValue(HBA1C);
    getBiomarkerTrendsMock.mockResolvedValue({ biomarkers: { hba1c: [] } });
    renderAt('/biomarkers/details/bio-3/cgm');

    expect(await screen.findByTestId('trend-tab')).toBeInTheDocument();
    expect(screen.queryByTestId('cgm-tab')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'CGM Analytics' }),
    ).not.toBeInTheDocument();
  });
});
