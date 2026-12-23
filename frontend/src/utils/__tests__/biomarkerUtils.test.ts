import { afterEach, describe, it, expect } from 'vitest';

import i18n from '../../i18n';
import {
  formatBiomarkerValue,
  getPrecisionForValue,
  formatUnit,
  getFinalStatus,
  getObservationStatus,
  isAbnormal,
  getStatusColorClass,
  getStatusTextColor,
  formatStatusLabel,
  type BiomarkerPrecisionProfile,
} from '../biomarkerUtils';
import type { Observation } from '../../types/observation';

const PROFILE: BiomarkerPrecisionProfile = {
  default: 0,
  below_30: 1,
  below_10: 1,
  below_3: 2,
  below_1: 3,
};

describe('formatBiomarkerValue', () => {
  it('returns "--" for null/undefined/empty', () => {
    expect(formatBiomarkerValue(null, PROFILE)).toBe('--');
    expect(formatBiomarkerValue(undefined, PROFILE)).toBe('--');
    expect(formatBiomarkerValue('', PROFILE)).toBe('--');
  });

  it('returns the string representation for non-numeric values', () => {
    expect(formatBiomarkerValue('N/A', PROFILE)).toBe('N/A');
    expect(formatBiomarkerValue('trace', PROFILE)).toBe('trace');
  });

  it('applies magnitude-aware precision from profile', () => {
    expect(formatBiomarkerValue(120, PROFILE)).toBe('120');         // |v| >= 30 → 0 decimals
    expect(formatBiomarkerValue(15.5, PROFILE)).toBe('15.5');       // 10..30  → 1 decimal
    expect(formatBiomarkerValue(7.3, PROFILE)).toBe('7.3');         // 3..10   → 1 decimal
    expect(formatBiomarkerValue(2.5, PROFILE)).toBe('2.50');        // 1..3    → 2 decimals
    expect(formatBiomarkerValue(0.42, PROFILE)).toBe('0.420');      // < 1     → 3 decimals
  });

  it('accepts a plain number as uniform precision', () => {
    expect(formatBiomarkerValue(120, 2)).toBe('120.00');
    expect(formatBiomarkerValue(0.5, 0)).toBe('1');
  });

  it('defaults to precision 0 when no profile given', () => {
    expect(formatBiomarkerValue(7.345)).toBe('7');
  });

  it('handles string-encoded numbers', () => {
    expect(formatBiomarkerValue('15.5', PROFILE)).toBe('15.5');
    expect(formatBiomarkerValue('0.42', PROFILE)).toBe('0.420');
  });

  it('handles negative values with correct magnitude bucket', () => {
    expect(formatBiomarkerValue(-0.5, PROFILE)).toBe('-0.500');
    expect(formatBiomarkerValue(-42, PROFILE)).toBe('-42');
  });

  it('clamps invalid precision values to 0..6', () => {
    const bad: any = { default: -5, below_30: 99, below_10: NaN, below_3: 2, below_1: 3 };
    expect(formatBiomarkerValue(50, bad)).toBe('50');             // default -5 → clamped to 0
    expect(formatBiomarkerValue(20, bad)).toBe('20.000000');      // below_30 99 → clamped to 6
    expect(formatBiomarkerValue(5, bad)).toBe('5');               // below_10 NaN → clamped to 0
  });
});

describe('getPrecisionForValue', () => {
  it('picks the correct tier by magnitude', () => {
    expect(getPrecisionForValue(100, PROFILE)).toBe(0);
    expect(getPrecisionForValue(30, PROFILE)).toBe(0);
    expect(getPrecisionForValue(29.9, PROFILE)).toBe(1);
    expect(getPrecisionForValue(10, PROFILE)).toBe(1);
    expect(getPrecisionForValue(9.9, PROFILE)).toBe(1);
    expect(getPrecisionForValue(3, PROFILE)).toBe(1);   // 3 is NOT < 3, falls to below_10
    expect(getPrecisionForValue(2.9, PROFILE)).toBe(2);
    expect(getPrecisionForValue(1, PROFILE)).toBe(2);   // 1 is NOT < 1, falls to below_3
    expect(getPrecisionForValue(0.9, PROFILE)).toBe(3);
  });

  it('returns a plain number as-is (clamped)', () => {
    expect(getPrecisionForValue(50, 3)).toBe(3);
    expect(getPrecisionForValue(50, -1)).toBe(0);
    expect(getPrecisionForValue(50, 10)).toBe(6);
  });
});

describe('formatUnit', () => {
  it('converts caret notation to superscripts', () => {
    expect(formatUnit('10^9/L')).toBe('10⁹/L');
    expect(formatUnit('10^3/uL')).toBe('10³/uL');
    expect(formatUnit('cm^2')).toBe('cm²');
  });

  it('returns empty string for falsy input', () => {
    expect(formatUnit('')).toBe('');
    expect(formatUnit(null as any)).toBe('');
  });

  it('passes through units without carets unchanged', () => {
    expect(formatUnit('mg/dL')).toBe('mg/dL');
    expect(formatUnit('mmol/L')).toBe('mmol/L');
  });
});

describe('getFinalStatus', () => {
  const make = (raw: any, min?: number, max?: number, interpretation?: string) => ({
    value: { raw },
    interpretation,
    referenceRange: { min, max },
  });

  it('returns High when value exceeds max', () => {
    expect(getFinalStatus(make(200, 50, 150) as any)).toBe('High');
  });

  it('returns Low when value below min', () => {
    expect(getFinalStatus(make(20, 50, 150) as any)).toBe('Low');
  });

  it('returns Normal when within range', () => {
    expect(getFinalStatus(make(100, 50, 150) as any)).toBe('Normal');
  });

  it('flags High for a max-only range when the value exceeds it ("< 10" convention)', () => {
    expect(getFinalStatus(make(15, undefined, 10) as any)).toBe('High');
  });

  it('flags Low for a min-only range when the value is below it ("> 5" convention)', () => {
    expect(getFinalStatus(make(3, 5, undefined) as any)).toBe('Low');
  });

  it('returns Normal for one-sided ranges when the value satisfies the bound', () => {
    expect(getFinalStatus(make(7, undefined, 10) as any)).toBe('Normal');
    expect(getFinalStatus(make(7, 5, undefined) as any)).toBe('Normal');
  });

  it('falls back to interpretation when no range', () => {
    expect(getFinalStatus(make(100, undefined, undefined, 'High') as any)).toBe('High');
    expect(getFinalStatus(make(100, undefined, undefined, 'low') as any)).toBe('Low');
  });

  it('returns Normal as default', () => {
    expect(getFinalStatus(make(100) as any)).toBe('Normal');
  });
});

describe('getObservationStatus — API-resolved range (BUG-015)', () => {
  it('renders the resolved range from the API, not a second client range', () => {
    // The printed lab range would say High, but the resolved (stratified)
    // range says the value is inside. The API range must win.
    const obs = {
      normalized_value: 9,
      lab_reference_range: { min: 3, max: 7 },
      resolved_reference_range: { min: 1, max: 12, source: 'stratified' },
    } as Observation;
    expect(getObservationStatus(obs)).toBe('Normal');
  });

  it('agrees with the backend High status for the same value/range', () => {
    const obs = {
      normalized_value: 180,
      resolved_reference_range: { min: 135, max: 175, source: 'stratified' },
    } as Observation;
    expect(getObservationStatus(obs)).toBe('High');
  });

  it('falls back to the older fields only when the resolved field is absent', () => {
    const fallback = {
      normalized_value: 9,
      lab_reference_range: { min: 3, max: 7 },
    } as Observation;
    expect(getObservationStatus(fallback)).toBe('High');
  });
});

describe('isAbnormal', () => {
  it('identifies abnormal statuses', () => {
    expect(isAbnormal('High')).toBe(true);
    expect(isAbnormal('LOW')).toBe(true);
    expect(isAbnormal('abnormal')).toBe(true);
  });

  it('considers normal/stable as not abnormal', () => {
    expect(isAbnormal('Normal')).toBe(false);
    expect(isAbnormal('N')).toBe(false);
    expect(isAbnormal('within range')).toBe(false);
  });
});

describe('getStatusColorClass', () => {
  it('returns red for high/abnormal', () => {
    expect(getStatusColorClass('High')).toContain('red');
    expect(getStatusColorClass('abnormal')).toContain('red');
  });

  it('returns blue for low', () => {
    expect(getStatusColorClass('Low')).toContain('blue');
  });

  it('returns green for normal', () => {
    expect(getStatusColorClass('Normal')).toContain('green');
  });

  it('returns yellow for warning', () => {
    expect(getStatusColorClass('warning')).toContain('yellow');
  });
});

describe('getStatusTextColor', () => {
  it('returns red text for high/abnormal (and no badge chrome)', () => {
    const cls = getStatusTextColor('High');
    expect(cls).toContain('red');
    expect(cls).not.toContain('bg-');
    expect(cls).not.toContain('border-');
  });

  it('returns blue text for low', () => {
    expect(getStatusTextColor('Low')).toContain('blue');
  });

  it('returns yellow text for warning', () => {
    expect(getStatusTextColor('warning')).toContain('yellow');
  });

  it('falls back to default text color for normal (no green tint)', () => {
    // Normal keeps the default neutral heading color so a healthy reading
    // doesn't visually shout louder than the rest of the page.
    const cls = getStatusTextColor('Normal');
    expect(cls).not.toContain('green');
    expect(cls).toContain('text-gray-900');
  });
});

describe('formatStatusLabel', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('maps backend statuses and FHIR codes to translated labels', async () => {
    await i18n.changeLanguage('de');
    const t = i18n.t.bind(i18n);
    expect(formatStatusLabel(t, 'High')).toBe('Hoch');
    expect(formatStatusLabel(t, 'h')).toBe('Hoch');
    expect(formatStatusLabel(t, 'Low')).toBe('Niedrig');
    expect(formatStatusLabel(t, 'Normal')).toBe('Normal');
    expect(formatStatusLabel(t, 'HH')).toBe('Kritisch hoch');
    expect(formatStatusLabel(t, 'Abnormal')).toBe('Auffällig');
  });

  it('keeps free-text interpretations verbatim', () => {
    const t = i18n.t.bind(i18n);
    expect(formatStatusLabel(t, 'slightly elevated')).toBe('slightly elevated');
    expect(formatStatusLabel(t, '')).toBe('');
    expect(formatStatusLabel(t, undefined)).toBe('');
  });
});
