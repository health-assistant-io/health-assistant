import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '../../i18n';
import { formatAge } from '../dateUtils';

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(2026, 5, 15, 12, 0));
});

afterEach(async () => {
  vi.useRealTimers();
  await i18n.changeLanguage('en');
});

describe('formatAge', () => {
  it('returns a dash when there is no birth date', () => {
    expect(formatAge(null)).toBe('\u2014');
  });

  it('uses years from 2 years old and months below that, in English', async () => {
    await i18n.changeLanguage('en');
    expect(formatAge('1990-01-01')).toBe('36 years');
    expect(formatAge('2025-05-15')).toBe('13 months');
    expect(formatAge('2026-05-15')).toBe('1 month');
  });

  it('follows the active language and its plural rules', async () => {
    await i18n.changeLanguage('de');
    expect(formatAge('1990-01-01')).toBe('36 Jahre');
    expect(formatAge('2026-05-15')).toBe('1 Monat');

    await i18n.changeLanguage('fr');
    expect(formatAge('1990-01-01')).toBe('36 ans');

    await i18n.changeLanguage('zh-Hans');
    expect(formatAge('1990-01-01')).toBe('36 岁');
  });
});
