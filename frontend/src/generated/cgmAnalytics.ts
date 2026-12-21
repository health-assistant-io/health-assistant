// GENERATED FILE — DO NOT EDIT.
// Source: backend/app/extensions/builtin/health_assistant_bridge/schema/bridge-api.schema.json (components reachable from CGMResponse)
// Generator: frontend/scripts/generate-report-types.mjs
// Regenerate: cd frontend && node scripts/generate-report-types.mjs
// Check: cd frontend && node scripts/generate-report-types.mjs --check

export interface CGMAGP {
  available: boolean;
  bins: CGMAGPBin[];
  coveragePercent: number;
  daysWithData: number;
  minimumCoveragePercent: number;
  minimumDays: number;
  reason: "insufficient_days" | "insufficient_coverage" | "no_data" | null;
}

export interface CGMAGPBin {
  count: number;
  endMinute: number;
  mean: number | null;
  p10: number | null;
  p25: number | null;
  p50: number | null;
  p75: number | null;
  p90: number | null;
  startMinute: number;
}

export interface CGMBurden {
  hyper: CGMHyperBurden;
  hypo: CGMHypoBurden;
}

export interface CGMBurdenEntry {
  episodes: number;
  minutesPerDay: number;
  percent: number;
}

export interface CGMHyperBurden {
  above180: CGMBurdenEntry;
  above250: CGMBurdenEntry;
}

export interface CGMHypoBurden {
  below54: CGMBurdenEntry;
  below70: CGMBurdenEntry;
}

export interface CGMMetricGmi {
  days: number;
  formula: string;
  percent: number;
  reliable: boolean;
}

export interface CGMMetrics {
  burden: CGMBurden;
  coefficientOfVariationPercent: number | null;
  gmi: CGMMetricGmi;
  meanGlucose: number;
  standardDeviation: number | null;
  timeAboveRange: CGMTimeAboveRange;
  timeBelowRange: CGMTimeBelowRange;
  timeInRange: CGMPercentMinutes;
}

export interface CGMPercentMinutes {
  minutesPerDay: number;
  percent: number;
}

export interface CGMQuality {
  coveragePercent: number;
  daysInWindow: number;
  daysWithData: number;
  firstReadingAt: string | null;
  lastReadingAt: string | null;
  readings: number;
  skippedReadings: number;
  timezone: string;
}

export interface CGMResponse {
  agp: CGMAGP;
  disclaimer: string;
  metrics: CGMMetrics | null;
  patientId: string;
  quality: CGMQuality;
  schemaVersion: number;
  source: CGMSource;
  thresholds: CGMThresholds;
  unit: string;
  window: CGMWindow;
}

export interface CGMSource {
  biomarkerCodes: string[];
  biomarkerSlugs: string[];
  firstReadingAt: string | null;
  lastReadingAt: string | null;
  readings: number;
  skippedReadings: number;
}

export interface CGMThresholdPercentMinutes {
  minutesPerDay: number;
  percent: number;
  threshold: number;
}

export interface CGMThresholds {
  high: number;
  low: number;
  unit: string;
  veryHigh: number;
  veryLow: number;
}

export interface CGMTimeAboveRange {
  high: CGMThresholdPercentMinutes;
  veryHigh: CGMThresholdPercentMinutes;
}

export interface CGMTimeBelowRange {
  low: CGMThresholdPercentMinutes;
  veryLow: CGMThresholdPercentMinutes;
}

export interface CGMWindow {
  days: number;
  end: string;
  start: string;
  timezone: string;
}
