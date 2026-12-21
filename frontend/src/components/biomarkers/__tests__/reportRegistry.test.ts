import { describe, expect, it, vi } from 'vitest';

vi.mock('../CgmAnalyticsTab', () => ({
  CgmAnalyticsTab: () => null,
}));

import {
  REPORT_IDS,
  getReportDefinition,
  reportIdsFromBiomarker,
} from '../reportRegistry';

describe('biomarker report registry', () => {
  it('registers CGM with the existing label key, icon and component', () => {
    expect(REPORT_IDS).toEqual(['cgm']);
    const definition = getReportDefinition('cgm');
    expect(definition).not.toBeNull();
    expect(definition?.labelKey).toBe('biomarkers.tab_cgm');
    expect(definition?.icon).toBeTruthy();
    expect(definition?.component).toBeTruthy();
    expect(Object.prototype.hasOwnProperty.call(definition, 'availability')).toBe(false);
  });

  it.each([
    '__proto__',
    'constructor',
    'toString',
    'valueOf',
    'hasOwnProperty',
    'future-report',
    '<img src=x onerror=alert(1)>',
    '',
  ])('returns null for unknown or hostile id %s', id => {
    expect(getReportDefinition(id)).toBeNull();
  });

  it('filters available_reports to known ids only and ignores hostile entries', () => {
    expect(reportIdsFromBiomarker(['cgm'])).toEqual(['cgm']);
    expect(
      reportIdsFromBiomarker([
        'future-report',
        'cgm',
        '__proto__',
        'constructor',
        'toString',
        '<svg onload=alert(1)>',
      ]),
    ).toEqual(['cgm']);
    expect(reportIdsFromBiomarker(['__proto__', 'constructor', 'toString'])).toEqual([]);
    expect(reportIdsFromBiomarker(['future-report'])).toEqual([]);
  });

  it('deduplicates report ids while preserving the server order', () => {
    expect(reportIdsFromBiomarker(['cgm', 'cgm', 'future-report', 'cgm'])).toEqual(['cgm']);
  });

  it('treats missing, null, non-array and non-string availability values as no reports', () => {
    expect(reportIdsFromBiomarker(undefined)).toEqual([]);
    expect(reportIdsFromBiomarker(null)).toEqual([]);
    expect(reportIdsFromBiomarker('cgm' as unknown as string[])).toEqual([]);
    expect(
      reportIdsFromBiomarker([null, 42, 'cgm', {}] as unknown as string[]),
    ).toEqual(['cgm']);
  });
});
