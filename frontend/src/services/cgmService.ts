import api from '../api/axios';
import type {
  CGMAGP,
  CGMAGPBin,
  CGMBurdenEntry,
  CGMMetricGmi,
  CGMMetrics,
  CGMPercentMinutes,
  CGMQuality,
  CGMResponse,
  CGMSource,
  CGMThresholdPercentMinutes,
  CGMThresholds,
  CGMWindow,
} from '../generated/cgmAnalytics';

export type {
  CGMAGP,
  CGMAGPBin,
  CGMBurden,
  CGMBurdenEntry,
  CGMHyperBurden,
  CGMHypoBurden,
  CGMMetricGmi,
  CGMMetrics,
  CGMPercentMinutes,
  CGMQuality,
  CGMResponse,
  CGMSource,
  CGMThresholdPercentMinutes,
  CGMThresholds,
  CGMTimeAboveRange,
  CGMTimeBelowRange,
  CGMWindow,
} from '../generated/cgmAnalytics';

export type CgmAnalyticsResponse = CGMResponse;
export type CgmThresholds = CGMThresholds;
export type CgmGmi = CGMMetricGmi;
export type CgmRangeStat = CGMPercentMinutes;
export type CgmThresholdRangeStat = CGMThresholdPercentMinutes;
export type CgmBurdenStat = CGMBurdenEntry;
export type CgmMetrics = CGMMetrics;
export type CgmAgpReason = NonNullable<CGMAGP['reason']>;
export type CgmAgpBin = CGMAGPBin;
export type CgmAgp = CGMAGP;
export type CgmQuality = CGMQuality;
export type CgmSource = CGMSource;
export type CgmWindow = CGMWindow;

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
