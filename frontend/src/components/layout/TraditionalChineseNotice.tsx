import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { hasSavedLanguagePreference, markLanguagePreference } from '../../lib/languagePreference';
import { useSettingsStore } from '../../store/slices/settingsSlice';

/**
 * H14 one-time notice for Traditional-Chinese browsers.
 *
 * The detector routes `zh-TW`/`zh-HK`/`zh-MO`/`zh-Hant` to the only Chinese
 * catalogue we ship (`zh-Hans`). The signed decision says: tell the visitor
 * once, in the signed copy, offer English, and remember both the dismissal and
 * an explicit language choice so the notice never nags.
 */
export const ZH_HANT_NOTICE_KEY = 'ha.notice.zh-hant-to-hans';
export const TRADITIONAL_BROWSER_TAG = /^zh[-_](?:tw|hk|mo|hant)(?:[-_]|$)/i;

export function isTraditionalBrowserTag(tag: string | undefined | null): boolean {
  return typeof tag === 'string' && TRADITIONAL_BROWSER_TAG.test(tag.trim());
}

export function traditionalBrowserTags(): string[] {
  if (typeof navigator === 'undefined') return [];
  const languages = navigator.languages?.length ? navigator.languages : [navigator.language];
  return languages.filter((tag): tag is string => typeof tag === 'string' && tag.length > 0);
}

export function traditionalNoticeDismissed(): boolean {
  try {
    return localStorage.getItem(ZH_HANT_NOTICE_KEY) === '1';
  } catch {
    return false;
  }
}

export interface TraditionalNoticeConditions {
  resolvedLanguage: string | undefined;
  browserLanguages: string[];
  dismissed: boolean;
  savedPreference: boolean;
}

export function shouldShowTraditionalNotice({
  resolvedLanguage,
  browserLanguages,
  dismissed,
  savedPreference,
}: TraditionalNoticeConditions): boolean {
  if (dismissed || savedPreference) return false;
  if (resolvedLanguage !== 'zh-Hans') return false;
  return browserLanguages.some(isTraditionalBrowserTag);
}

function currentConditions(
  resolvedLanguage: string | undefined,
  savedPreference: boolean,
): TraditionalNoticeConditions {
  return {
    resolvedLanguage,
    browserLanguages: traditionalBrowserTags(),
    dismissed: traditionalNoticeDismissed(),
    savedPreference: savedPreference || hasSavedLanguagePreference(),
  };
}

function TraditionalChineseNotice() {
  const { t, i18n } = useTranslation();
  const settingsLoaded = useSettingsStore((state) => state.settingsLoaded);
  const languageSource = useSettingsStore((state) => state.settingsSources['localization.language']);
  const serverPreference = settingsLoaded && !!languageSource && languageSource !== 'default';
  const [visible, setVisible] = useState(() =>
    shouldShowTraditionalNotice(
      currentConditions(i18n.resolvedLanguage ?? i18n.language, serverPreference),
    ),
  );

  useEffect(() => {
    const sync = () =>
      setVisible(
        shouldShowTraditionalNotice(
          currentConditions(i18n.resolvedLanguage ?? i18n.language, serverPreference),
        ),
      );
    sync();
    i18n.on('languageChanged', sync);
    return () => {
      i18n.off('languageChanged', sync);
    };
  }, [i18n, serverPreference]);

  if (!visible) return null;

  const dismiss = () => {
    try {
      localStorage.setItem(ZH_HANT_NOTICE_KEY, '1');
    } catch {
      /* storage unavailable — the notice stays dismissible for this view */
    }
    setVisible(false);
  };

  const switchToEnglish = () => {
    markLanguagePreference();
    setVisible(false);
    i18n.changeLanguage('en').catch(() => undefined);
  };

  return (
    <div
      role="status"
      className="shrink-0 border-b border-blue-200 bg-blue-50 text-blue-950 dark:border-blue-900 dark:bg-blue-950/40 dark:text-blue-100 print:hidden"
    >
      <div className="mx-auto flex max-w-7xl items-center justify-between gap-3 px-4 py-1.5">
        <p className="min-w-0 text-xs sm:text-sm">{t('notice.zh_hant.body')}</p>
        <div className="flex shrink-0 items-center gap-3">
          <button
            type="button"
            onClick={switchToEnglish}
            className="text-xs font-semibold underline underline-offset-2 hover:no-underline"
          >
            {t('notice.zh_hant.switch_to_english')}
          </button>
          <button
            type="button"
            onClick={dismiss}
            aria-label={t('notice.zh_hant.dismiss')}
            title={t('notice.zh_hant.dismiss')}
            className="flex h-6 w-6 items-center justify-center rounded-full text-base leading-none hover:bg-blue-200/70 dark:hover:bg-blue-900/60"
          >
            <span aria-hidden="true">×</span>
          </button>
        </div>
      </div>
    </div>
  );
}

export default TraditionalChineseNotice;
