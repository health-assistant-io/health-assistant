import { findLanguage } from '@neuronection/assistant-ui/languages';

import { SHIPPED_LOCALES } from './locales';

/**
 * The language menus, one entry per shipped locale.
 *
 * The shared reference catalogue keys languages by their base subtag, so
 * `findLanguage('zh-Hans')` returns the `zh` entry. The menu id must stay the
 * full shipped tag — `zh` has no bundle — so the shipped code wins over the
 * catalogue's.
 */
export const UI_LANGUAGES = SHIPPED_LOCALES.flatMap((code) => {
  const language = findLanguage(code);
  return language ? [{ ...language, code }] : [];
});
