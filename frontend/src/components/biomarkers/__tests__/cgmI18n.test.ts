import { describe, it, expect } from 'vitest';
import en from '../../../locales/en.json';
import el from '../../../locales/el.json';
import es from '../../../locales/es.json';
import de from '../../../locales/de.json';
import fr from '../../../locales/fr.json';
import hu from '../../../locales/hu.json';
import ro from '../../../locales/ro.json';
import zhHans from '../../../locales/zh-Hans.json';

type Node = Record<string, unknown>;

const flatten = (value: unknown, prefix = '', out: Map<string, string> = new Map()): Map<string, string> => {
  if (typeof value === 'string') {
    out.set(prefix, value);
  } else if (value && typeof value === 'object') {
    for (const [key, child] of Object.entries(value as Node)) {
      flatten(child, prefix ? `${prefix}.${key}` : key, out);
    }
  }
  return out;
};

const CGM_KEYS = [
  ...flatten((en as Node).biomarkers).keys(),
].filter(key => key.startsWith('cgm.') || key === 'tab_cgm' || key === 'tab_cgm_desc');

describe('CGM analytics i18n catalogue', () => {
  it('declares the complete CGM key set in English', () => {
    expect(CGM_KEYS.length).toBeGreaterThan(70);
    expect(CGM_KEYS).toContain('cgm.disclaimer');
    expect(CGM_KEYS).toContain('tab_cgm');
  });

  it.each([
    ['el', el],
    ['es', es],
    ['de', de],
    ['fr', fr],
    ['hu', hu],
    ['ro', ro],
    ['zh-Hans', zhHans],
  ] as const)('%s mirrors every CGM key with a non-empty string', (_locale, catalogue) => {
    const flat = flatten((catalogue as Node).biomarkers);
    for (const key of CGM_KEYS) {
      const value = flat.get(key);
      expect(value, key).toBeTypeOf('string');
      expect((value ?? '').trim().length, key).toBeGreaterThan(0);
    }
  });

  it('keeps the disclaimer and GMI estimate caveat localized', () => {
    expect(((en as Node).biomarkers as Node).cgm).toBeTruthy();
    const zhCgm = (((zhHans as Node).biomarkers as Node).cgm) as Node;
    expect(zhCgm.disclaimer).not.toBe(
      (((en as Node).biomarkers as Node).cgm as Node).disclaimer,
    );
    expect(String(zhCgm.gmi_note)).toContain('HbA1c');
  });
});
