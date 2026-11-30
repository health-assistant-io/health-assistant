import { enUS, el, es, de, fr, zhCN } from 'date-fns/locale';
import type { Locale } from 'date-fns';

import { type ShippedLocale } from './locales';

/**
 * Locales date formatting knows. `zh-Hans` is prepared ahead of the UI locale
 * being registered: the translation-manager catalogue for it is still pending,
 * but the date/number layer must not fall back to English once it lands.
 */
export type DateLocaleKey = ShippedLocale | 'zh-Hans';

const DATE_LOCALES: Record<DateLocaleKey, Locale> = {
  en: enUS,
  el,
  es,
  de,
  fr,
  'zh-Hans': zhCN,
};

/**
 * The date locale key for a resolved (or raw browser) language tag.
 *
 * Exact matches win (`zh-Hans`); otherwise the base subtag (`el-GR` → `el`),
 * then the first known locale sharing that base (`zh-CN`, `zh-TW` → the
 * Simplified catalogue, the family's only Chinese locale). Falls back to `en`.
 */
export function dateLocaleKey(language: string | undefined): DateLocaleKey {
  const tag = language ?? 'en';
  if (tag in DATE_LOCALES) return tag as DateLocaleKey;
  const base = tag.split('-')[0];
  if (base in DATE_LOCALES) return base as DateLocaleKey;
  const scriptMatch = (Object.keys(DATE_LOCALES) as DateLocaleKey[]).find(
    (code) => code.split('-')[0] === base,
  );
  return scriptMatch ?? 'en';
}

/**
 * date-fns locale for a resolved i18n language.
 *
 * Callers may pass a raw detector/browser tag; the key is normalized first so
 * a script-tagged locale gets its own month/weekday names instead of English.
 */
export function dateLocaleFor(language: string | undefined): Locale {
  return DATE_LOCALES[dateLocaleKey(language)];
}
