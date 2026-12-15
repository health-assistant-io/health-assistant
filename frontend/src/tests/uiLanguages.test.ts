import { describe, expect, it } from 'vitest';

import { languageOptionLabel } from '../lib/languageOptionLabel';
import { findLocaleOption, localeLabel, uiLocaleOptions } from '../lib/uiLanguages';

describe('uiLanguages — family label contract (plan 78)', () => {
  it('renders zh-Hans as the exact variant, not the base 中文', () => {
    expect(findLocaleOption('zh-Hans')).toMatchObject({
      code: 'zh-Hans',
      nativeName: '简体中文',
      flag: '🇨🇳',
    });
    expect(localeLabel('zh-Hans')).toMatchObject({
      label: '🇨🇳 简体中文',
      description: 'Chinese (Simplified)',
      ariaLabel: 'Chinese (Simplified) — 简体中文',
    });
    expect(localeLabel('zh-Hans')?.nativeName).not.toBe('中文');
  });

  it('labels every shipped UI locale through the shared helper', () => {
    for (const option of uiLocaleOptions) {
      expect(option.label).toBe(localeLabel(option.value)?.label);
    }
  });

  it('languageOptionLabel keeps the exact variant for zh-Hans', () => {
    expect(languageOptionLabel('zh-Hans', 'en')).toBe('简体中文');
  });
});
