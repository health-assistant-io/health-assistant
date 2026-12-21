import { describe, expect, it } from 'vitest';
import type { TFunction } from 'i18next';
import { seedErrorText } from './seedErrors';
import { runModeLabel, runStatusLabel, versionStatusLabel } from './seedStatus';

function fakeT(table: Record<string, string>): TFunction {
  return ((key: string, opts?: Record<string, unknown>) => {
    const raw =
      table[key] ?? (typeof opts?.defaultValue === 'string' ? opts.defaultValue : key);
    return raw.replace(/\{\{(\w+)\}\}/g, (_m, name: string) =>
      opts && name in opts ? String(opts[name]) : `{{${name}}}`,
    );
  }) as unknown as TFunction;
}

describe('seedErrorText', () => {
  it('resolves a known code through its localized template + message', () => {
    const t = fakeT({ 'seed_sources.errors.PACK_INVALID': 'Invalid pack: {{message}}' });
    const text = seedErrorText({ code: 'PACK_INVALID', message: 'bad digest' }, t);
    expect(text).toBe('Invalid pack: bad digest');
  });

  it('keeps the localized message for local *_FAILED fallbacks', () => {
    const text = seedErrorText(
      { code: 'LOAD_FAILED', message: 'Impossible de charger les sources.' },
      fakeT({}),
    );
    expect(text).toBe('Impossible de charger les sources.');
  });

  it('falls back to CODE: message for unknown backend codes', () => {
    const text = seedErrorText({ code: 'NEW_CODE', message: 'detail' }, fakeT({}));
    expect(text).toBe('NEW_CODE: detail');
  });
});

describe('seedStatus labels', () => {
  it('uses localized keys with readable defaults', () => {
    const t = fakeT({ 'seed_sources.status_pending': 'En attente' });
    expect(versionStatusLabel('pending', t)).toBe('En attente');
    expect(versionStatusLabel('approved', t)).toBe('Approved');
    expect(runStatusLabel('partial', t)).toBe('Partial');
    expect(runModeLabel('apply', t)).toBe('Apply');
  });
});
