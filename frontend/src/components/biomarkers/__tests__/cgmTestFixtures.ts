import type {
  CgmAgpBin,
  CgmAnalyticsResponse,
  CgmMetrics,
} from '../../../services/cgmService';

export function makeAgpBins(count = 48): CgmAgpBin[] {
  return Array.from({ length: count }, (_, index) => {
    const startMinute = index * 30;
    const offset = index % 5;
    return {
      startMinute,
      endMinute: startMinute + 30,
      count: 12,
      p10: 70 + offset,
      p25: 90 + offset,
      p50: 110 + offset,
      p75: 130 + offset,
      p90: 150 + offset,
      mean: 112 + offset,
    };
  });
}

export function makeCgmMetrics(overrides: Partial<CgmMetrics> = {}): CgmMetrics {
  return {
    meanGlucose: 118,
    standardDeviation: 33.5,
    coefficientOfVariationPercent: 28.5,
    gmi: {
      percent: 6.4,
      reliable: true,
      days: 21,
      formula: '3.31 + 0.02392 × mean mg/dL',
    },
    timeInRange: { percent: 72.5, minutesPerDay: 960 },
    timeBelowRange: {
      veryLow: { threshold: 54, percent: 1.5, minutesPerDay: 20 },
      low: { threshold: 70, percent: 8.5, minutesPerDay: 120 },
    },
    timeAboveRange: {
      high: { threshold: 180, percent: 15.0, minutesPerDay: 216 },
      veryHigh: { threshold: 250, percent: 2.5, minutesPerDay: 36 },
    },
    burden: {
      hypo: {
        below54: { percent: 1.5, minutesPerDay: 20, episodes: 2 },
        below70: { percent: 8.5, minutesPerDay: 120, episodes: 5 },
      },
      hyper: {
        above180: { percent: 15.0, minutesPerDay: 216, episodes: 14 },
        above250: { percent: 2.5, minutesPerDay: 36, episodes: 3 },
      },
    },
    ...overrides,
  };
}

export function makeCgmResponse(
  overrides: Partial<CgmAnalyticsResponse> = {},
): CgmAnalyticsResponse {
  const bins = makeAgpBins();
  return {
    schemaVersion: 1,
    patientId: 'p1',
    window: {
      start: '2026-12-06T00:00:00Z',
      end: '2026-12-20T00:00:00Z',
      days: 14,
      timezone: 'Europe/Athens',
    },
    source: {
      biomarkerCodes: ['2339-0'],
      biomarkerSlugs: ['glucose'],
      readings: 999,
      skippedReadings: 2,
      firstReadingAt: '2026-12-06T00:05:00Z',
      lastReadingAt: '2026-12-18T12:00:00Z',
    },
    unit: 'mg/dL',
    thresholds: {
      veryLow: 54,
      low: 70,
      high: 180,
      veryHigh: 250,
      unit: 'mg/dL',
    },
    metrics: makeCgmMetrics(),
    agp: {
      available: true,
      reason: null,
      minimumDays: 5,
      minimumCoveragePercent: 70,
      daysWithData: 12,
      coveragePercent: 88.5,
      bins,
    },
    quality: {
      readings: 999,
      skippedReadings: 2,
      daysWithData: 12,
      daysInWindow: 14,
      coveragePercent: 85.5,
      firstReadingAt: '2026-12-06T00:05:00Z',
      lastReadingAt: '2026-12-18T12:00:00Z',
      timezone: 'Europe/Athens',
    },
    disclaimer:
      'Informational summary statistics from stored glucose readings, not a diagnosis or treatment recommendation.',
    ...overrides,
  };
}
