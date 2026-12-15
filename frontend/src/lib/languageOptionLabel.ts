import { isLanguageCode, languageDisplayName } from '@neuronection/assistant-ui/languages';

import { findLocaleOption, uiLocaleOptions } from './uiLanguages';

const SHIPPED_UI_LOCALES = new Set(uiLocaleOptions.map((option) => option.value));

/**
 * Display label for a language option value (ADR-0024).
 *
 * Language names are catalog data, not translation keys: a shipped locale uses
 * its endonym from the shared family label helper (`zh-Hans` → `简体中文`, not
 * the base `中文`), and any other ISO code resolves through Intl.DisplayNames
 * in the current UI language. Returns `undefined` when the value is not a
 * language code, so callers fall back to the raw option value.
 */
export function languageOptionLabel(code: string, uiLocale: string): string | undefined {
  if (!isLanguageCode(code)) return undefined;
  const entry = findLocaleOption(code);
  const usesCatalogName = SHIPPED_UI_LOCALES.has(code) || entry?.base !== undefined;
  if (usesCatalogName) {
    return entry?.nativeName ?? languageDisplayName(code, uiLocale);
  }
  return languageDisplayName(code, uiLocale);
}
