import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

vi.mock('react-i18next', () => {
  const t = (key: string, fallback?: string) =>
    fallback ?? String(key).split('.').pop();
  return {
    useTranslation: () => ({ t, i18n: { language: 'en' } }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

const { getBiomarkerByIdMock, getBiomarkerTrendsMock } = vi.hoisted(() => ({
  getBiomarkerByIdMock: vi.fn(),
  getBiomarkerTrendsMock: vi.fn(),
}));

vi.mock('../../../services/biomarkerService', () => ({
  __esModule: true,
  default: {
    getBiomarkerById: (...args: any[]) => getBiomarkerByIdMock(...args),
    getUnits: vi.fn().mockResolvedValue([]),
    getAllBiomarkers: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock('../../../services/analyticsService', () => ({
  getBiomarkerTrends: (...args: any[]) => getBiomarkerTrendsMock(...args),
  getCgmAnalytics: vi.fn(),
}));

// The tab bodies are not under test — only the tab strip and URL routing are.
vi.mock('../../../components/biomarkers/tabs', () => ({
  BiomarkerInfoTab: () => <div data-testid="info-tab" />,
  BiomarkerHistoryTab: () => <div data-testid="history-tab" />,
  BiomarkerRelationsTab: () => <div data-testid="relations-tab" />,
  BiomarkerSnapshotTab: () => <div data-testid="snapshot-tab" />,
  BiomarkerTechnicalTab: () => <div data-testid="technical-tab" />,
  BiomarkerTrendTab: () => <div data-testid="trend-tab" />,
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

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/biomarkers/details/:biomarkerId/:activeTab" element={<BiomarkerDetail />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('BiomarkerDetail tab strip (BUG-002)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getBiomarkerByIdMock.mockResolvedValue(GLUCOSE);
    getBiomarkerTrendsMock.mockResolvedValue({ biomarkers: { glucose: [] } });
    usePatientStore.setState({
      currentPatient: { id: 'p1', name: { family: 'Doe', given: ['Jane'] }, gender: 'female' },
    });
  });

  it('does not offer an AI Insights tab', async () => {
    renderAt('/biomarkers/details/bio-1/trend');

    expect(await screen.findByRole('button', { name: 'Trend' })).toBeInTheDocument();
    // The tab strip renders (Trend is the default), but no insights entry exists.
    expect(screen.queryByRole('button', { name: 'Insights' })).not.toBeInTheDocument();
  });

  it('falls back to Trend when an /insights URL is opened', async () => {
    renderAt('/biomarkers/details/bio-1/insights');

    expect(await screen.findByRole('button', { name: 'Trend' })).toBeInTheDocument();
    expect(screen.getByTestId('trend-tab')).toBeInTheDocument();
    expect(screen.queryByText(/AI Insights/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/trend appears to be stable/i)).not.toBeInTheDocument();
  });

  it('keeps unknown or hostile tabs out while server-reported report tabs remain available', async () => {
    getBiomarkerByIdMock.mockResolvedValue({
      ...GLUCOSE,
      available_reports: ['cgm', '__proto__', 'constructor', 'future-report'],
    });
    renderAt('/biomarkers/details/bio-1/__proto__');

    expect(await screen.findByRole('button', { name: 'Trend' })).toBeInTheDocument();
    expect(screen.getByTestId('trend-tab')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Insights' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '__proto__' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'future-report' })).not.toBeInTheDocument();
  });
});
