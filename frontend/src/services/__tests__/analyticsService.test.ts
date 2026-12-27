import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../api/axios', () => ({ default: { get: vi.fn() } }));
vi.mock('../db', () => ({
  db: {
    biomarkerTrends: {
      put: vi.fn(),
      where: vi.fn(() => ({ first: vi.fn().mockResolvedValue(undefined) })),
    },
    dashboardData: {
      put: vi.fn(),
      where: vi.fn(() => ({ first: vi.fn().mockResolvedValue(undefined) })),
    },
  },
}));

import api from '../../api/axios';
import { getDashboardBiomarkerTrends } from '../analyticsService';

const get = vi.mocked(api.get);

const point = (overrides: Record<string, unknown> = {}) => ({
  date: '2026-12-24T00:00:00Z',
  value: 72,
  unit: 'bpm',
  name: 'Heart rate',
  source_type: 'telemetry',
  ...overrides,
});

describe('getDashboardBiomarkerTrends', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('keeps all-time clinical series and replaces telemetry cards with recent hourly history', async () => {
    const allTime = {
      biomarkers: {
        'heart-rate': [point({ value: 84 })],
        glucose: [point({ name: 'Glucose', unit: 'mg/dL', value: 5.1, source_type: 'examination' })],
      },
    };
    const recent = {
      biomarkers: {
        'heart-rate': [point({ value: 70 }), point({ value: 74 })],
      },
    };
    get.mockResolvedValueOnce({ data: allTime }).mockResolvedValueOnce({ data: recent });

    const result = await getDashboardBiomarkerTrends('', 'heart-rate,glucose', 'p1');

    expect(get.mock.calls.map(([, config]) => config?.params)).toEqual([
      {
        biomarker_codes: 'heart-rate,glucose',
        period: 'all-time',
        patient_id: 'p1',
        aggregation: '1 month',
      },
      {
        biomarker_codes: 'heart-rate',
        period: 'last-7-days',
        patient_id: 'p1',
        aggregation: '1 hour',
      },
    ]);
    expect(result.biomarkers['heart-rate']).toEqual(recent.biomarkers['heart-rate']);
    expect(result.biomarkers.glucose).toEqual(allTime.biomarkers.glucose);
  });

  it('falls back to 30-day daily buckets when the last 7 days has no telemetry', async () => {
    const allTime = { biomarkers: { 'heart-rate': [point({ value: 84 })] } };
    const daily = {
      biomarkers: {
        'heart-rate': [point({ value: 70 }), point({ value: 74 })],
      },
    };
    get
      .mockResolvedValueOnce({ data: allTime })
      .mockResolvedValueOnce({ data: { biomarkers: { 'heart-rate': [] } } })
      .mockResolvedValueOnce({ data: daily });

    const result = await getDashboardBiomarkerTrends('', '', 'p1');

    const callParams = (call: unknown[]) =>
      (call[1] as { params?: Record<string, unknown> } | undefined)?.params;
    expect(get.mock.calls.map(callParams).map((params) => params?.period)).toEqual([
      'all-time',
      'last-7-days',
      'last-30-days',
    ]);
    expect(callParams(get.mock.calls[2])).toMatchObject({
      biomarker_codes: 'heart-rate',
      aggregation: '1 day',
    });
    expect(result.biomarkers['heart-rate']).toEqual(daily.biomarkers['heart-rate']);
  });

  it('keeps the all-time series when the recent telemetry request fails', async () => {
    const allTime = { biomarkers: { 'heart-rate': [point({ value: 84 })] } };
    get.mockResolvedValueOnce({ data: allTime }).mockRejectedValueOnce(new Error('offline'));

    const result = await getDashboardBiomarkerTrends('', 'heart-rate', 'p1');

    expect(result.biomarkers['heart-rate']).toEqual(allTime.biomarkers['heart-rate']);
  });
});
