import {
  findLocaleOption,
  localeLabel,
  localeOptions,
} from '@neuronection/assistant-ui/languages';

import { SHIPPED_LOCALES } from './locales';

/**
 * UI locale registry (plan 78).
 *
 * The shipped list stays in `lib/locales.ts`; display labels come from the
 * shared `@neuronection/assistant-ui` catalogue. `findLocaleOption` resolves
 * an exact variant first (`zh-Hans`), and `localeLabel` returns the family
 * label contract (`🇨🇳 简体中文`, `Chinese (Simplified)`).
 */
export { findLocaleOption, localeLabel };

/** `ComboboxOption`-shaped rows for the shipped UI locales. */
export const uiLocaleOptions = localeOptions([...SHIPPED_LOCALES]);
