import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { axe } from 'jest-axe';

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
  const t = (key: string, options?: unknown) => {
    let out = resolve(key);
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

const getCgmAnalyticsMock = vi.hoisted(() => vi.fn());
vi.mock('../../../services/analyticsService', () => ({
  getCgmAnalytics: (...args: unknown[]) => getCgmAnalyticsMock(...args),
}));

import { CgmAnalyticsTab } from '../CgmAnalyticsTab';
import type { Biomarker } from '../../../types/biomarker';
import type { CGMAGP } from '../../../generated/cgmAnalytics';
import { makeCgmMetrics, makeCgmResponse } from './cgmTestFixtures';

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

function renderTab(overrides: { patientId?: string; biomarker?: Biomarker } = {}) {
  return render(
    <CgmAnalyticsTab
      biomarker={overrides.biomarker ?? GLUCOSE}
      patientId={overrides.patientId ?? 'p1'}
    />,
  );
}

describe('CgmAnalyticsTab', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getCgmAnalyticsMock.mockResolvedValue(makeCgmResponse());
  });

  it('requests 14 days by default with browser timezone and biomarker code, showing a loading status', async () => {
    let resolveRequest: (value: unknown) => void = () => {};
    getCgmAnalyticsMock.mockReturnValueOnce(
      new Promise(resolve => {
        resolveRequest = resolve;
      }),
    );

    renderTab();

    expect(
      screen.getByRole('status', { name: 'Loading glucose analytics' }),
    ).toBeInTheDocument();
    expect(getCgmAnalyticsMock).toHaveBeenCalledWith({
      patientId: 'p1',
      days: 14,
      biomarkerCode: '2339-0',
      timezone: expect.any(String),
    });
    const calledWith = getCgmAnalyticsMock.mock.calls[0][0] as { timezone: string };
    expect(calledWith.timezone.length).toBeGreaterThan(0);

    await act(async () => {
      resolveRequest(makeCgmResponse());
    });
    expect(await screen.findByText('Time in range')).toBeInTheDocument();
  });

  it('renders summary cards, burden, quality and thresholds from the server response', async () => {
    renderTab();

    expect(await screen.findByText('Time in range')).toBeInTheDocument();
    expect(screen.getByText('72.5%')).toBeInTheDocument();
    expect(screen.getByText('960 min/day')).toBeInTheDocument();
    expect(screen.getByText('Target range 70–180 mg/dL')).toBeInTheDocument();
    expect(screen.getAllByText('Below 70').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Below 54').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Above 180').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Above 250').length).toBeGreaterThanOrEqual(2);

    expect(screen.getByText('Mean glucose')).toBeInTheDocument();
    expect(screen.getByText('118 mg/dL')).toBeInTheDocument();
    expect(screen.getByText('6.4%')).toBeInTheDocument();
    expect(screen.getByText('Reliable estimate — days with data: 21')).toBeInTheDocument();
    expect(
      screen.getByText('GMI is an estimate derived from mean glucose, not a lab HbA1c.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Formula: 3.31 + 0.02392 × mean mg/dL')).toBeInTheDocument();
    expect(screen.getByText('28.5%')).toBeInTheDocument();
    expect(screen.getByText('SD 33.5 mg/dL')).toBeInTheDocument();

    expect(screen.getByText('Hypo/hyper burden')).toBeInTheDocument();
    expect(screen.getByText('Episodes: 2')).toBeInTheDocument();
    expect(screen.getByText('Episodes: 5')).toBeInTheDocument();
    expect(screen.getByText('Episodes: 14')).toBeInTheDocument();
    expect(screen.getByText('Episodes: 3')).toBeInTheDocument();
    expect(
      screen.getByText(
        'An episode is a continuous run of at least 15 minutes beyond the threshold.',
      ),
    ).toBeInTheDocument();

    expect(screen.getByText('Data quality')).toBeInTheDocument();
    expect(screen.getByText('999')).toBeInTheDocument();
    expect(screen.getByText('12 of 14')).toBeInTheDocument();
    expect(screen.getByText('85.5%')).toBeInTheDocument();
    expect(screen.getByText('Time zone')).toBeInTheDocument();
    expect(screen.getByText('Europe/Athens')).toBeInTheDocument();
    expect(screen.getByText('Readings')).toBeInTheDocument();
    expect(screen.getByText('Skipped')).toBeInTheDocument();
    expect(screen.getByText('Coverage')).toBeInTheDocument();
    expect(screen.getByText('First reading')).toBeInTheDocument();
    expect(screen.getByText('Last reading')).toBeInTheDocument();

    expect(screen.getByText('Thresholds (mg/dL)')).toBeInTheDocument();
    expect(screen.getByText('Very low: below 54 mg/dL')).toBeInTheDocument();
    expect(screen.getByText('Low: below 70 mg/dL')).toBeInTheDocument();
    expect(screen.getByText('High: above 180 mg/dL')).toBeInTheDocument();
    expect(screen.getByText('Very high: above 250 mg/dL')).toBeInTheDocument();

    expect(screen.getByRole('note')).toHaveTextContent(
      'Informational summary statistics from stored glucose readings, not a diagnosis or treatment recommendation.',
    );
  });

  it('reflects configurable thresholds from the response', async () => {
    getCgmAnalyticsMock.mockResolvedValueOnce(
      makeCgmResponse({
        thresholds: {
          veryLow: 50,
          low: 65,
          high: 190,
          veryHigh: 260,
          unit: 'mg/dL',
        },
      }),
    );
    renderTab();

    expect(await screen.findByText('Target range 65–190 mg/dL')).toBeInTheDocument();
    expect(screen.getByText('Target range 65–190')).toBeInTheDocument();
    expect(screen.getAllByText('Below 65').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Below 50').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Above 190').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Above 260').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('Very low: below 50 mg/dL')).toBeInTheDocument();
    expect(screen.getByText('Low: below 65 mg/dL')).toBeInTheDocument();
    expect(screen.getByText('High: above 190 mg/dL')).toBeInTheDocument();
    expect(screen.getByText('Very high: above 260 mg/dL')).toBeInTheDocument();
  });

  it('shows low confidence copy when GMI is unreliable', async () => {
    getCgmAnalyticsMock.mockResolvedValueOnce(
      makeCgmResponse({
        metrics: makeCgmMetrics({
          gmi: { percent: 6.1, reliable: false, days: 6, formula: 'formula' },
        }),
      }),
    );
    renderTab();

    expect(
      await screen.findByText('Low confidence — days with data: 6 (14+ recommended)'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('Reliable estimate — days with data: 6'),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText('GMI is an estimate derived from mean glucose, not a lab HbA1c.'),
    ).toBeInTheDocument();
  });

  it('renders an em dash for null single-reading SD and CV', async () => {
    getCgmAnalyticsMock.mockResolvedValueOnce(
      makeCgmResponse({
        metrics: makeCgmMetrics({
          standardDeviation: null,
          coefficientOfVariationPercent: null,
        }),
      }),
    );
    renderTab();

    expect(await screen.findByText('Time in range')).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument();
    expect(screen.getByText('SD — mg/dL')).toBeInTheDocument();
    const cvLabel = screen.getByText('CV');
    expect(cvLabel.parentElement).toHaveTextContent('—');
  });

  it('renders the AGP chart when available and expands its data table', async () => {
    const user = userEvent.setup();
    renderTab();

    expect(await screen.findByTestId('agp-chart')).toBeInTheDocument();
    expect(screen.getByTestId('agp-band-p10-p90')).toBeInTheDocument();
    expect(screen.getByTestId('agp-band-p25-p75')).toBeInTheDocument();
    expect(screen.getByTestId('agp-median-line')).toBeInTheDocument();
    expect(screen.queryByTestId('agp-unavailable')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Show AGP data table' }));
    expect(screen.getByRole('table')).toBeInTheDocument();
  });

  it.each([
    [
      'insufficient_days',
      'There are not enough days with glucose readings.',
    ],
    [
      'insufficient_coverage',
      'There is not enough reading coverage in this window.',
    ],
    ['no_data', 'No glucose readings were found in this window.'],
    ['unexpected_reason', 'The ambulatory glucose profile could not be built from this data.'],
  ])('shows the AGP insufficient-data state for %s', async (reason, copy) => {
    const base = makeCgmResponse();
    getCgmAnalyticsMock.mockResolvedValueOnce(
      makeCgmResponse({
        agp: {
          ...base.agp,
          available: false,
          reason: reason as CGMAGP['reason'],
          daysWithData: 2,
          coveragePercent: 41.5,
          bins: [],
        },
      }),
    );
    renderTab();

    const panel = await screen.findByTestId('agp-unavailable');
    expect(panel).toHaveTextContent(copy);
    expect(panel).toHaveTextContent(
      'AGP requires at least 5 days with data and 70% coverage of expected 5-minute readings. This window has 2 days with data and 41.5% coverage.',
    );
    expect(screen.queryByTestId('agp-chart')).not.toBeInTheDocument();
  });

  it('shows the empty state when the server returns no metrics', async () => {
    getCgmAnalyticsMock.mockResolvedValueOnce(
      makeCgmResponse({
        metrics: null,
        agp: {
          available: false,
          reason: 'no_data',
          minimumDays: 5,
          minimumCoveragePercent: 70,
          daysWithData: 0,
          coveragePercent: 0,
          bins: [],
        },
        source: {
          biomarkerCodes: ['2339-0'],
          biomarkerSlugs: ['glucose'],
          readings: 0,
          skippedReadings: 7,
          firstReadingAt: null,
          lastReadingAt: null,
        },
        quality: {
          readings: 0,
          skippedReadings: 7,
          daysWithData: 0,
          daysInWindow: 14,
          coveragePercent: 0,
          firstReadingAt: null,
          lastReadingAt: null,
          timezone: 'Europe/Athens',
        },
      }),
    );
    renderTab();

    expect(await screen.findByTestId('cgm-empty')).toBeInTheDocument();
    expect(screen.getByText('No glucose readings in this period')).toBeInTheDocument();
    expect(
      screen.getByText(
        'There are no stored glucose readings in the selected window. Record or sync readings, then retry.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('Skipped readings: 7')).toBeInTheDocument();
    expect(screen.queryByText('Time in range')).not.toBeInTheDocument();
    expect(screen.getByRole('note')).toBeInTheDocument();
  });

  it('shows a typed 400 error message and retries on demand', async () => {
    const user = userEvent.setup();
    getCgmAnalyticsMock
      .mockRejectedValueOnce({
        response: {
          status: 400,
          data: {
            detail: { code: 'cgm_invalid_window', message: 'window too large' },
          },
        },
      })
      .mockResolvedValueOnce(makeCgmResponse());
    renderTab();

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Could not load glucose analytics');
    expect(alert).toHaveTextContent(
      'The selected window is invalid. Choose between 1 and 90 days.',
    );

    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('Time in range')).toBeInTheDocument();
    expect(getCgmAnalyticsMock).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['cgm_invalid_timezone', 'The time zone is invalid. Check your browser time zone and try again.'],
    ['cgm_invalid_thresholds', 'The glucose thresholds are invalid.'],
    [
      'cgm_reading_limit_exceeded',
      'This glucose analytics request exceeds the supported reading limit. Choose a shorter period.',
    ],
  ])('maps typed 400 code %s to localized copy', async (code, copy) => {
    getCgmAnalyticsMock.mockRejectedValueOnce({
      response: { status: 400, data: { detail: { code, message: 'server detail' } } },
    });
    renderTab();
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(copy);
  });

  it('uses localized generic copy for unknown error codes instead of raw server text', async () => {
    getCgmAnalyticsMock.mockRejectedValueOnce({
      response: {
        status: 400,
        data: {
          detail: { code: 'cgm_other', message: '<img src=x onerror=alert(1)>' },
        },
      },
    });
    const { container } = renderTab();
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Unable to load glucose analytics. Try again.');
    expect(alert).not.toHaveTextContent('<img src=x onerror=alert(1)>');
    expect(container.querySelector('img')).toBeNull();
  });

  it('falls back to generic copy when the error has no server message', async () => {
    getCgmAnalyticsMock.mockRejectedValueOnce({ response: { status: 500, data: {} } });
    renderTab();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Unable to load glucose analytics. Try again.',
    );
  });

  it('refetches when the period selector changes', async () => {
    const user = userEvent.setup();
    renderTab();
    expect(await screen.findByText('Time in range')).toBeInTheDocument();

    const group = screen.getByRole('group', { name: 'Analytics period' });
    expect(group).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '14 days' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );

    await user.click(screen.getByRole('button', { name: '30 days' }));

    await waitFor(() =>
      expect(getCgmAnalyticsMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ patientId: 'p1', days: 30, biomarkerCode: '2339-0' }),
      ),
    );
    expect(screen.getByRole('button', { name: '30 days' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByRole('button', { name: '14 days' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
  });

  it('ignores a stale response after the patient changes', async () => {
    let resolveFirst: (value: unknown) => void = () => {};
    let resolveSecond: (value: unknown) => void = () => {};
    getCgmAnalyticsMock
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            resolveFirst = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            resolveSecond = resolve;
          }),
      );

    const { rerender } = renderTab({ patientId: 'p1' });
    rerender(<CgmAnalyticsTab biomarker={GLUCOSE} patientId="p2" />);
    expect(getCgmAnalyticsMock).toHaveBeenCalledTimes(2);

    await act(async () => {
      resolveSecond(
        makeCgmResponse({
          patientId: 'p2',
          metrics: makeCgmMetrics({ meanGlucose: 111 }),
        }),
      );
    });
    expect(await screen.findByText('111 mg/dL')).toBeInTheDocument();

    await act(async () => {
      resolveFirst(
        makeCgmResponse({
          patientId: 'p1',
          metrics: makeCgmMetrics({ meanGlucose: 222 }),
        }),
      );
    });
    expect(screen.queryByText('222 mg/dL')).not.toBeInTheDocument();
    expect(screen.getByText('111 mg/dL')).toBeInTheDocument();
  });

  it('is keyboard operable, labelled and free of axe violations', async () => {
    const user = userEvent.setup();
    const { container } = renderTab();
    expect(await screen.findByText('Time in range')).toBeInTheDocument();

    expect(
      screen.getByRole('heading', { level: 2, name: 'CGM Analytics' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Analytics period' })).toBeInTheDocument();
    expect(
      screen.getByRole('img', {
        name: /Ambulatory Glucose Profile chart across 24 hours/,
      }),
    ).toBeInTheDocument();
    expect(screen.getByRole('note')).toBeInTheDocument();

    const firstPeriod = screen.getByRole('button', { name: '7 days' });
    await user.tab();
    expect(firstPeriod).toHaveFocus();
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect(getCgmAnalyticsMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ days: 7 }),
      ),
    );

    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });
});
