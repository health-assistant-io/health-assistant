import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('react-i18next', async () => {
  const en = (await import('../../locales/en.json')).default as Record<string, unknown>;
  const resolve = (key: string): string => {
    let current: unknown = en;
    for (const part of key.split('.')) {
      if (typeof current !== 'object' || current === null) break;
      current = (current as Record<string, unknown>)[part];
    }
    return typeof current === 'string' ? current : key;
  };
  return {
    useTranslation: () => ({
      t: (key: string, options?: unknown) => {
        let out = resolve(key);
        if (out === key && options && typeof options === 'object' && 'defaultValue' in options) {
          const dv = (options as { defaultValue?: unknown }).defaultValue;
          if (typeof dv === 'string') out = dv;
        }
        return out;
      },
      i18n: { language: 'en' },
    }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

import {
  computeStatus,
  formatReferenceRangeText,
  getFinalStatus,
} from '../../utils/biomarkerUtils';
import { diagnosisChipClass, classifyDiagnosis } from '../../utils/diagnosisChips';
import { anatomyCategoryLabel } from '../../utils/anatomyCategory';
import { BiomarkerStatusIndicator } from '../../components/dashboard/shared/BiomarkerStatusIndicator';
import { BiomarkerInfoTab } from '../../components/biomarkers/tabs/BiomarkerInfoTab';
import { MemoryRouter } from 'react-router-dom';
import type { Biomarker } from '../../types/biomarker';

const t = (key: string, options?: Record<string, unknown>) => {
  if (options && typeof options.defaultValue === 'string' && options.defaultValue) {
    if (options.defaultValue === '') return '';
    return options.defaultValue;
  }
  return key;
};

describe('clinical truth quick wins', () => {
  it('formats raw float reference ranges without float artifacts', () => {
    expect(formatReferenceRangeText(3.8849607618960635, 5.494444506110488)).toBe('3.88 - 5.49');
    expect(formatReferenceRangeText(3.9, 5.5)).toBe('3.9 - 5.5');
    expect(formatReferenceRangeText(null, 10)).toBe('< 10');
    expect(formatReferenceRangeText(4, null)).toBe('> 4');
    expect(formatReferenceRangeText(null, null)).toBe('--');
  });

  it('never renders HIGH for a value inside its printed range', () => {
    expect(computeStatus(5.4, 3.1, 5.49, 'High')).toBe('Normal');
    expect(computeStatus(5.5, 3.1, 5.49, 'Normal')).toBe('High');
    expect(
      getFinalStatus({
        value: { raw: 5.4, normalized: 5.4 },
        interpretation: 'HIGH',
        referenceRange: { min: 3.1, max: 5.49, displayText: '3.1 - 5.49' },
      } as never),
    ).toBe('Normal');
  });

  it('maps diagnosis chips to semantic tones and never paints healthy red', () => {
    expect(classifyDiagnosis('Healthy patient')).toBe('healthy');
    expect(classifyDiagnosis('Routine physical examination')).toBe('healthy');
    expect(classifyDiagnosis('Fatigue (resolved)')).toBe('resolved');
    expect(classifyDiagnosis('Vitamin D deficiency')).toBe('warning');
    expect(classifyDiagnosis('Severe allergic reaction')).toBe('danger');
    expect(diagnosisChipClass('Healthy patient')).toMatch(/emerald/);
    expect(diagnosisChipClass('Healthy patient')).not.toMatch(/red/);
    expect(diagnosisChipClass('Fatigue (resolved)')).toMatch(/gray/);
  });

  it('resolves a null anatomy category without leaking a raw i18n key', () => {
    const label = anatomyCategoryLabel(t, {
      category: undefined as never,
      class_concept_name: 'Organ',
      name: 'Heart',
    });
    expect(label).toBe('Organ');
    expect(label).not.toContain('anatomy.categories');
    expect(anatomyCategoryLabel(t, { category: 'unknown' as never, name: 'X' })).toBe('Other');
  });

  it('shows a neutral No data chip for an empty biomarker card', () => {
    render(<BiomarkerStatusIndicator interpretation="Empty" compact />);
    const chip = screen.getByText('No data available');
    expect(chip.className).toMatch(/gray/);
    expect(chip.className).not.toMatch(/green/);
  });

  it('uses Manage in Catalog / Add clinical description on the clinical tab', () => {
    const biomarker = {
      id: 'b1',
      slug: 'glucose',
      name: 'Glucose',
      aliases: [],
    } as unknown as Biomarker;
    render(
      <MemoryRouter>
        <BiomarkerInfoTab biomarker={biomarker} />
      </MemoryRouter>,
    );
    expect(screen.getByText('Add clinical description')).toBeInTheDocument();
    expect(screen.queryByText(/Add to Catalog Now/i)).not.toBeInTheDocument();
  });
});
