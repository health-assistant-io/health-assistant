import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import LanguageDetector from 'i18next-browser-languagedetector';

import commonEn from './locales/en.json';
import commonEl from './locales/el.json';
import commonEs from './locales/es.json';
import commonDe from './locales/de.json';
import commonFr from './locales/fr.json';
import commonZhHans from './locales/zh-Hans.json';
import commonRu from './locales/ru.json';

import { SHIPPED_LOCALES } from './lib/locales';

/** The detector's localStorage slot; reset-to-inherited clears it. */
export const LANGUAGE_DETECTION_STORAGE_KEY = 'i18nextLng';

const syncDocumentLanguage = (language: string | undefined) => {
  if (typeof document === 'undefined') return;
  // `resolvedLanguage` is already the normalized shipped tag (`zh-Hans`), so
  // write it verbatim: splitting on `-` would announce `zh`, which is not the
  // language the page is actually rendered in.
  document.documentElement.lang = language ?? 'en';
};

i18n
  .use(LanguageDetector)
  .use(initReactI18next)
  .init({
    resources: {
      en: { translation: commonEn },
      el: { translation: commonEl },
      es: { translation: commonEs },
      de: { translation: commonDe },
      fr: { translation: commonFr },
      'zh-Hans': { translation: commonZhHans },
      ru: { translation: commonRu },
    },
    supportedLngs: [...SHIPPED_LOCALES],
    fallbackLng: 'en',
    interpolation: {
      escapeValue: false, // React already protects from XSS
    },
    detection: {
      order: ['localStorage', 'navigator'],
      caches: ['localStorage'],
      lookupLocalStorage: LANGUAGE_DETECTION_STORAGE_KEY,
    },
    react: {
      useSuspense: false, // Prevents white screen during loading
    },
  });

syncDocumentLanguage(i18n.resolvedLanguage ?? i18n.language);
i18n.on('languageChanged', syncDocumentLanguage);

export default i18n;
