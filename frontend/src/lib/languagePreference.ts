/**
 * Whether the user has made an explicit language choice on this browser.
 *
 * Language detection falls back to `navigator.languages`, so a Traditional
 * Chinese browser resolves to the `zh-Hans` bundle without the user asking.
 * The H14 notice is only honest when that happened *unprompted*; once the user
 * picks a language in the menu (or the server holds a non-default preference),
 * this marker suppresses it.
 */
export const LANGUAGE_PREFERENCE_KEY = 'ha.language.explicit';

export function markLanguagePreference(): void {
  try {
    localStorage.setItem(LANGUAGE_PREFERENCE_KEY, '1');
  } catch {
    /* storage unavailable — the notice stays dismissible for this view */
  }
}

export function hasSavedLanguagePreference(): boolean {
  try {
    return localStorage.getItem(LANGUAGE_PREFERENCE_KEY) === '1';
  } catch {
    return false;
  }
}

/** Reset-to-inherited: forget the explicit choice so detection can win again. */
export function clearLanguagePreference(): void {
  try {
    localStorage.removeItem(LANGUAGE_PREFERENCE_KEY);
  } catch {
    /* storage unavailable — nothing to clear */
  }
}
