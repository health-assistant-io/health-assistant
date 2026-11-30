import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { I18nextProvider } from 'react-i18next';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '../../../i18n';
import { LANGUAGE_PREFERENCE_KEY } from '../../../lib/languagePreference';
import { settingsService } from '../../../services/settingsService';
import { useSettingsStore } from '../../../store/slices/settingsSlice';
import TraditionalChineseNotice, {
  ZH_HANT_NOTICE_KEY,
  shouldShowTraditionalNotice,
} from '../TraditionalChineseNotice';

function setBrowserLanguages(languages: string[]) {
  Object.defineProperty(window.navigator, 'languages', { configurable: true, value: languages });
  Object.defineProperty(window.navigator, 'language', {
    configurable: true,
    value: languages[0] ?? 'en-US',
  });
}

function renderNotice() {
  return render(
    <I18nextProvider i18n={i18n}>
      <TraditionalChineseNotice />
    </I18nextProvider>,
  );
}

function resetSettingsStore() {
  useSettingsStore.setState({
    settingsLoaded: false,
    settingsLoading: false,
    settingsSources: {},
    effectiveSettings: {},
    language: 'en',
    definitions: [],
    categories: [],
  });
}

beforeEach(async () => {
  localStorage.clear();
  resetSettingsStore();
  // The notice's English switch goes through `setLanguage`, which persists the
  // choice; keep that off the network in tests.
  vi.spyOn(settingsService, 'updateOverride').mockResolvedValue(undefined);
  await i18n.changeLanguage('zh-Hans');
});

afterEach(async () => {
  cleanup();
  localStorage.clear();
  resetSettingsStore();
  vi.restoreAllMocks();
  await i18n.changeLanguage('en');
  Reflect.deleteProperty(window.navigator, 'languages');
  Reflect.deleteProperty(window.navigator, 'language');
});

describe('TraditionalChineseNotice (H14)', () => {
  it('shows the signed notice for a Traditional browser routed to zh-Hans', () => {
    setBrowserLanguages(['zh-TW', 'en-US']);
    renderNotice();

    expect(screen.getByRole('status')).toHaveTextContent(
      '您正在浏览简体中文；繁体中文将随后推出',
    );
    expect(screen.getByRole('button', { name: '切换到英文' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '关闭' })).toBeInTheDocument();
  });

  it('does not show for a Simplified Chinese browser', () => {
    setBrowserLanguages(['zh-CN']);
    renderNotice();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('does not show when the user has an explicit language preference', () => {
    setBrowserLanguages(['zh-HK']);
    localStorage.setItem(LANGUAGE_PREFERENCE_KEY, '1');
    renderNotice();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('does not show when the server holds a saved language preference', () => {
    setBrowserLanguages(['zh-TW']);
    useSettingsStore.setState({
      settingsLoaded: true,
      settingsSources: { 'localization.language': 'user' },
    });
    renderNotice();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('dismisses once and remembers it across mounts', () => {
    setBrowserLanguages(['zh-Hant']);
    const first = renderNotice();

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(screen.queryByRole('status')).toBeNull();
    expect(localStorage.getItem(ZH_HANT_NOTICE_KEY)).toBe('1');

    first.unmount();
    renderNotice();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('switches to English through the real setter and records the preference', async () => {
    setBrowserLanguages(['zh-MO']);
    renderNotice();

    fireEvent.click(screen.getByRole('button', { name: '切换到英文' }));

    await waitFor(() => expect(i18n.resolvedLanguage).toBe('en'));
    expect(useSettingsStore.getState().language).toBe('en');
    expect(localStorage.getItem(LANGUAGE_PREFERENCE_KEY)).toBe('1');
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('only shows when every condition holds', () => {
    expect(
      shouldShowTraditionalNotice({
        resolvedLanguage: 'zh-Hans',
        browserLanguages: ['zh-TW'],
        dismissed: false,
        savedPreference: false,
      }),
    ).toBe(true);
    expect(
      shouldShowTraditionalNotice({
        resolvedLanguage: 'zh-Hans',
        browserLanguages: ['zh-TW'],
        dismissed: true,
        savedPreference: false,
      }),
    ).toBe(false);
    expect(
      shouldShowTraditionalNotice({
        resolvedLanguage: 'en',
        browserLanguages: ['zh-TW'],
        dismissed: false,
        savedPreference: false,
      }),
    ).toBe(false);
  });
});

describe('TraditionalChineseNotice — authenticated settings load (H14)', () => {
  it('keeps the detector language and shows the notice when getEffective returns the default', async () => {
    setBrowserLanguages(['zh-TW']);
    vi.spyOn(settingsService, 'getDefinitions').mockResolvedValue({
      definitions: [],
      categories: [],
    });
    vi.spyOn(settingsService, 'getEffective').mockResolvedValue({
      settings: { 'localization.language': 'en' },
      sources: { 'localization.language': 'default' },
    });

    await i18n.changeLanguage('zh-Hans'); // what the browser detector resolved
    await useSettingsStore.getState().loadSettings();

    expect(i18n.resolvedLanguage).toBe('zh-Hans');
    expect(useSettingsStore.getState().language).toBe('zh-Hans');
    expect(useSettingsStore.getState().getSetting('localization.language')).toBe('zh-Hans');
    expect(localStorage.getItem(LANGUAGE_PREFERENCE_KEY)).toBeNull();

    renderNotice();
    expect(screen.getByRole('status')).toHaveTextContent(
      '您正在浏览简体中文；繁体中文将随后推出',
    );
  });

  it('lets an explicit saved English preference win and hides the notice', async () => {
    setBrowserLanguages(['zh-TW']);
    vi.spyOn(settingsService, 'getDefinitions').mockResolvedValue({
      definitions: [],
      categories: [],
    });
    vi.spyOn(settingsService, 'getEffective').mockResolvedValue({
      settings: { 'localization.language': 'en' },
      sources: { 'localization.language': 'user' },
    });

    await i18n.changeLanguage('zh-Hans');
    await useSettingsStore.getState().loadSettings();

    await waitFor(() => expect(i18n.resolvedLanguage).toBe('en'));
    expect(useSettingsStore.getState().language).toBe('en');
    expect(localStorage.getItem(LANGUAGE_PREFERENCE_KEY)).toBe('1');

    renderNotice();
    expect(screen.queryByRole('status')).toBeNull();
  });
});
