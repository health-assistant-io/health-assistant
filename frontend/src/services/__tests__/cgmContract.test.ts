import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import type {
  CGMAGP,
  CGMAGPBin,
  CGMMetrics,
  CGMQuality,
  CGMResponse,
  CGMSource,
  CGMThresholds,
  CGMWindow,
} from '../../generated/cgmAnalytics';
import type { CgmAnalyticsResponse } from '../cgmService';

const FIXTURE_PATH = resolve(
  dirname(fileURLToPath(import.meta.url)),
  '../../../../integrations/health-assistant-bridge/conformance/fixtures/cgm-analytics.json',
);
const fixture: unknown = JSON.parse(readFileSync(FIXTURE_PATH, 'utf8'));

const RESPONSE_KEYS: Record<keyof CGMResponse, true> = {
  agp: true,
  disclaimer: true,
  metrics: true,
  patientId: true,
  quality: true,
  schemaVersion: true,
  source: true,
  thresholds: true,
  unit: true,
  window: true,
};
const METRICS_KEYS: Record<keyof CGMMetrics, true> = {
  burden: true,
  coefficientOfVariationPercent: true,
  gmi: true,
  meanGlucose: true,
  standardDeviation: true,
  timeAboveRange: true,
  timeBelowRange: true,
  timeInRange: true,
};
const AGP_KEYS: Record<keyof CGMAGP, true> = {
  available: true,
  bins: true,
  coveragePercent: true,
  daysWithData: true,
  minimumCoveragePercent: true,
  minimumDays: true,
  reason: true,
};
const BIN_KEYS: Record<keyof CGMAGPBin, true> = {
  count: true,
  endMinute: true,
  mean: true,
  p10: true,
  p25: true,
  p50: true,
  p75: true,
  p90: true,
  startMinute: true,
};
const WINDOW_KEYS: Record<keyof CGMWindow, true> = {
  days: true,
  end: true,
  start: true,
  timezone: true,
};
const SOURCE_KEYS: Record<keyof CGMSource, true> = {
  biomarkerCodes: true,
  biomarkerSlugs: true,
  firstReadingAt: true,
  lastReadingAt: true,
  readings: true,
  skippedReadings: true,
};
const THRESHOLD_KEYS: Record<keyof CGMThresholds, true> = {
  high: true,
  low: true,
  unit: true,
  veryHigh: true,
  veryLow: true,
};
const QUALITY_KEYS: Record<keyof CGMQuality, true> = {
  coveragePercent: true,
  daysInWindow: true,
  daysWithData: true,
  firstReadingAt: true,
  lastReadingAt: true,
  readings: true,
  skippedReadings: true,
  timezone: true,
};

function expectExactKeys(value: unknown, keys: Record<string, true>): void {
  expect(value).toBeTypeOf('object');
  expect(value).not.toBeNull();
  expect(Array.isArray(value)).toBe(false);
  expect(Object.keys(value as Record<string, unknown>).sort()).toEqual(
    Object.keys(keys).sort(),
  );
}

function isNullableNumber(value: unknown): value is number | null {
  return value === null || typeof value === 'number';
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function assertResponse(value: unknown): asserts value is CGMResponse {
  expectExactKeys(value, RESPONSE_KEYS);
  const response = value as Record<string, unknown>;
  expect(typeof response.schemaVersion).toBe('number');
  expect(typeof response.patientId).toBe('string');
  expect(typeof response.unit).toBe('string');
  expect(typeof response.disclaimer).toBe('string');
  expectExactKeys(response.window, WINDOW_KEYS);
  expectExactKeys(response.source, SOURCE_KEYS);
  expectExactKeys(response.thresholds, THRESHOLD_KEYS);
  expectExactKeys(response.agp, AGP_KEYS);
  expectExactKeys(response.quality, QUALITY_KEYS);
  expect(response.metrics === null || typeof response.metrics === 'object').toBe(true);
}

describe('CGM generated types and canonical fixture parity', () => {
  it('validates the canonical fixture against the generated CGMResponse shape', () => {
    const candidate = fixture;
    assertResponse(candidate);

    expect(candidate.schemaVersion).toBe(1);
    expect(candidate.window).toHaveProperty('days', 14);
    expect(candidate.source.biomarkerCodes).toContain('2339-0');
    expect(candidate.thresholds.unit).toBe('mg/dL');
    expect(isNullableString(candidate.quality.firstReadingAt)).toBe(true);
    expect(isNullableString(candidate.quality.lastReadingAt)).toBe(true);

    expect(candidate.metrics).not.toBeNull();
    if (!candidate.metrics) throw new Error('fixture metrics must be present');
    const metrics: CGMMetrics = candidate.metrics;
    expectExactKeys(metrics, METRICS_KEYS);
    expect(isNullableNumber(metrics.standardDeviation)).toBe(true);
    expect(isNullableNumber(metrics.coefficientOfVariationPercent)).toBe(true);
    expect(metrics.standardDeviation).toBeTypeOf('number');
    expect(metrics.coefficientOfVariationPercent).toBeTypeOf('number');
    expect(metrics.gmi.reliable).toBeTypeOf('boolean');
    expect(metrics.timeInRange.percent).toBeTypeOf('number');
  });

  it('validates the 48-bin AGP payload and nullable per-bin statistics', () => {
    const candidate = fixture;
    assertResponse(candidate);

    expect(candidate.agp.bins).toHaveLength(48);
    expect(candidate.agp.reason).toBeNull();
    expect(candidate.agp.available).toBeTypeOf('boolean');

    for (const bin of candidate.agp.bins) {
      expectExactKeys(bin, BIN_KEYS);
      expect(bin.startMinute).toBeTypeOf('number');
      expect(bin.endMinute).toBeTypeOf('number');
      expect(bin.count).toBeTypeOf('number');
      expect(isNullableNumber(bin.p10)).toBe(true);
      expect(isNullableNumber(bin.p25)).toBe(true);
      expect(isNullableNumber(bin.p50)).toBe(true);
      expect(isNullableNumber(bin.p75)).toBe(true);
      expect(isNullableNumber(bin.p90)).toBe(true);
      expect(isNullableNumber(bin.mean)).toBe(true);
    }

    const emptyBin = candidate.agp.bins.find(bin => bin.count === 0);
    expect(emptyBin).toBeDefined();
    expect(emptyBin?.p10).toBeNull();
    expect(emptyBin?.mean).toBeNull();

    const populatedBin = candidate.agp.bins.find(bin => bin.count > 0);
    expect(populatedBin?.p10).toBeTypeOf('number');
  });

  it('keeps the service response alias and canonical fixture type-compatible', () => {
    const candidate = fixture;
    assertResponse(candidate);
    const serviceResponse: CgmAnalyticsResponse = candidate;
    expect(serviceResponse.patientId).toBeTypeOf('string');
    expect(serviceResponse.metrics?.meanGlucose).toBeTypeOf('number');
    const stats: Array<number | null> = [
      serviceResponse.metrics?.standardDeviation ?? null,
      serviceResponse.metrics?.coefficientOfVariationPercent ?? null,
    ];
    expect(stats).toHaveLength(2);
  });
});
