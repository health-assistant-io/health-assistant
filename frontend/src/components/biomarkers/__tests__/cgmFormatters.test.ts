import { describe, it, expect } from 'vitest';
import {
  cgmErrorInfo,
  formatBinRange,
  formatClock,
  formatGlucose,
  formatGmi,
  formatNumber,
  formatPercent,
  getBrowserTimeZone,
  isGlucoseBiomarker,
} from '../cgmFormatters';

describe('cgmFormatters', () => {
  it('recognizes glucose-family biomarkers by code or slug', () => {
    expect(isGlucoseBiomarker({ code: '2339-0', slug: 'blood-glucose' })).toBe(true);
    expect(isGlucoseBiomarker({ code: '2345-7', slug: 'glucose-fasting' })).toBe(true);
    expect(isGlucoseBiomarker({ code: '4548-4', slug: 'hba1c' })).toBe(false);
    expect(isGlucoseBiomarker(null)).toBe(false);
    expect(isGlucoseBiomarker({ slug: 'GLUCOSE' })).toBe(true);
  });

  it('formats numbers, percents, glucose and GMI safely', () => {
    expect(formatNumber(1234.6, 0)).toBe('1,235');
    expect(formatNumber(null)).toBe('—');
    expect(formatNumber(null, 1)).toBe('—');
    expect(formatNumber(Number.NaN, 1)).toBe('—');
    expect(formatPercent(72.5, 1)).toBe('72.5%');
    expect(formatPercent(undefined)).toBe('—');
    expect(formatPercent(null, 1)).toBe('—');
    expect(formatGlucose(118.4, 'mg/dL', 0)).toBe('118 mg/dL');
    expect(formatGmi(6.4)).toBe('6.4%');
  });

  it('formats 30-minute bin clocks on a 24-hour axis', () => {
    expect(formatClock(0)).toBe('00:00');
    expect(formatClock(90)).toBe('01:30');
    expect(formatClock(1440)).toBe('24:00');
    expect(formatBinRange(0, 30)).toBe('00:00–00:30');
    expect(formatBinRange(1410, 1440)).toBe('23:30–24:00');
  });

  it('extracts typed server errors without leaking HTML', () => {
    expect(
      cgmErrorInfo({
        response: { data: { detail: { code: 'cgm_invalid_timezone', message: 'bad tz' } } },
      }),
    ).toEqual({ code: 'cgm_invalid_timezone', message: 'bad tz' });
    expect(cgmErrorInfo({ response: { data: { detail: 'plain error' } } })).toEqual({
      code: null,
      message: 'plain error',
    });
    expect(cgmErrorInfo(new Error('network'))).toEqual({
      code: null,
      message: 'network',
    });
  });

  it('returns a non-empty IANA time zone or UTC', () => {
    const zone = getBrowserTimeZone();
    expect(typeof zone).toBe('string');
    expect(zone.length).toBeGreaterThan(0);
  });
});
