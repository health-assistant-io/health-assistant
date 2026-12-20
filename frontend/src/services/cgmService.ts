import api from '../api/axios';

export interface CgmThresholds {
  veryLow: number;
  low: number;
  high: number;
  veryHigh: number;
  unit: string;
}

export interface CgmGmi {
  percent: number;
  reliable: boolean;
  days: number;
  formula: string;
}

export interface CgmRangeStat {
  percent: number;
  minutesPerDay: number;
}

export interface CgmThresholdRangeStat extends CgmRangeStat {
  threshold: number;
}

export interface CgmBurdenStat extends CgmRangeStat {
  episodes: number;
}

export interface CgmMetrics {
  meanGlucose: number;
  standardDeviation: number | null;
  coefficientOfVariationPercent: number | null;
  gmi: CgmGmi;
  timeInRange: CgmRangeStat;
  timeBelowRange: {
    veryLow: CgmThresholdRangeStat;
    low: CgmThresholdRangeStat;
  };
  timeAboveRange: {
    high: CgmThresholdRangeStat;
    veryHigh: CgmThresholdRangeStat;
  };
  burden: {
    hypo: {
      below54: CgmBurdenStat;
      below70: CgmBurdenStat;
    };
    hyper: {
      above180: CgmBurdenStat;
      above250: CgmBurdenStat;
    };
  };
}

export type CgmAgpReason =
  | 'no_data'
  | 'insufficient_days'
  | 'insufficient_coverage'
  | (string & {});

export interface CgmAgpBin {
  startMinute: number;
  endMinute: number;
  count: number;
  p10: number | null;
  p25: number | null;
  p50: number | null;
  p75: number | null;
  p90: number | null;
  mean: number | null;
}

export interface CgmAgp {
  available: boolean;
  reason: CgmAgpReason | null;
  minimumDays: number;
  minimumCoveragePercent: number;
  daysWithData: number;
  coveragePercent: number;
  bins: CgmAgpBin[];
}

export interface CgmQuality {
  readings: number;
  skippedReadings: number;
  daysWithData: number;
  daysInWindow: number;
  coveragePercent: number;
  firstReadingAt: string | null;
  lastReadingAt: string | null;
  timezone: string;
}

export interface CgmSource {
  biomarkerCodes: string[];
  biomarkerSlugs: string[];
  readings: number;
  skippedReadings: number;
  firstReadingAt: string | null;
  lastReadingAt: string | null;
}

export interface CgmWindow {
  start: string;
  end: string;
  days: number;
  timezone: string;
}

export interface CgmAnalyticsResponse {
  schemaVersion: number;
  patientId: string;
  window: CgmWindow;
  source: CgmSource;
  unit: string;
  thresholds: CgmThresholds;
  metrics: CgmMetrics | null;
  agp: CgmAgp;
  quality: CgmQuality;
  disclaimer: string;
}

export interface CgmThresholdOverrides {
  veryLow?: number;
  low?: number;
  high?: number;
  veryHigh?: number;
}

export interface CgmAnalyticsParams {
  patientId: string;
  days?: number;
  startDate?: string;
  endDate?: string;
  biomarkerCode?: string;
  timezone?: string;
  thresholds?: CgmThresholdOverrides;
}

export async function getCgmAnalytics(
  params: CgmAnalyticsParams,
): Promise<CgmAnalyticsResponse> {
  const query: Record<string, string | number> = {
    patient_id: params.patientId,
  };

  if (params.days !== undefined) query.days = params.days;
  if (params.startDate !== undefined) query.start_date = params.startDate;
  if (params.endDate !== undefined) query.end_date = params.endDate;
  if (params.biomarkerCode !== undefined) query.biomarker_code = params.biomarkerCode;
  if (params.timezone !== undefined) query.timezone = params.timezone;

  if (params.thresholds) {
    const { veryLow, low, high, veryHigh } = params.thresholds;
    if (veryLow !== undefined) query.very_low = veryLow;
    if (low !== undefined) query.low = low;
    if (high !== undefined) query.high = high;
    if (veryHigh !== undefined) query.very_high = veryHigh;
  }

  const response = await api.get<CgmAnalyticsResponse>('/analytics/cgm', {
    params: query,
  });
  return response.data;
}
