import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { I18nextProvider } from 'react-i18next';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '../../i18n';
import { LANGUAGE_PREFERENCE_KEY } from '../../lib/languagePreference';
import {
  settingsService,
  type SettingCategory,
  type SettingDefinition,
} from '../../services/settingsService';
import { useSettingsStore } from '../../store/slices/settingsSlice';
import TraditionalChineseNotice from '../layout/TraditionalChineseNotice';
import { SettingsPanel } from './SettingsPanel';

const LANGUAGE_DEFINITION: SettingDefinition = {
  key: 'localization.language',
  category: 'localization',
  type: 'enum',
  default: 'en',
  storage: 'tiered',
  allowed_levels: ['system', 'tenant', 'user'],
  label_key: 'settings.language',
  description_key: 'settings.language_desc',
  options: ['en', 'el', 'es', 'de', 'fr', 'zh-Hans'].map((value) => ({ value })),
  order: 10,
};

const LOCALIZATION_CATEGORY: SettingCategory = {
  key: 'localization',
  label_key: 'settings.category_general',
  description_key: null,
  order: 1,
};

function mockPanel(settings: Record<string, any>, sources: Record<string, string>) {
  vi.spyOn(settingsService, 'getDefinitions').mockResolvedValue({
    definitions: [LANGUAGE_DEFINITION],
    categories: [LOCALIZATION_CATEGORY],
  });
  vi.spyOn(settingsService, 'getOverrides').mockResolvedValue({ level: 'user', settings: {} });
  vi.spyOn(settingsService, 'getEffective').mockResolvedValue({ settings, sources });
}

function setBrowserLanguages(languages: string[]) {
  Object.defineProperty(window.navigator, 'languages', { configurable: true, value: languages });
  Object.defineProperty(window.navigator, 'language', {
    configurable: true,
    value: languages[0] ?? 'en-US',
  });
}

function renderPanel() {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter>
        <SettingsPanel level="user" title="Appearance" />
      </MemoryRouter>
    </I18nextProvider>,
  );
}

beforeEach(async () => {
  localStorage.clear();
  await i18n.changeLanguage('zh-Hans');
});

afterEach(async () => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
  useSettingsStore.setState({
    settingsLoaded: false,
    settingsSources: {},
    language: 'en',
  });
  await i18n.changeLanguage('en');
  Reflect.deleteProperty(window.navigator, 'languages');
  Reflect.deleteProperty(window.navigator, 'language');
});

describe('SettingsPanel — language row reflects the running UI language', () => {
  it('shows zh-Hans when the server only has its en default', async () => {
    setBrowserLanguages(['zh-TW']);
    mockPanel({ 'localization.language': 'en' }, { 'localization.language': 'default' });

    renderPanel();

    const select = await screen.findByRole('combobox');
    expect((select as HTMLSelectElement).value).toBe('zh-Hans');
    expect(within(select).getByRole('option', { name: '简体中文' })).toBeInTheDocument();
  });

  it('shows an explicit saved English preference', async () => {
    setBrowserLanguages(['zh-TW']);
    await i18n.changeLanguage('en');
    mockPanel({ 'localization.language': 'en' }, { 'localization.language': 'user' });

    renderPanel();

    const select = await screen.findByRole('combobox');
    expect((select as HTMLSelectElement).value).toBe('en');
  });

  it('reset returns to the detected language and re-arms the notice', async () => {
    setBrowserLanguages(['zh-TW']);
    let overrides: Record<string, any> = {};
    vi.spyOn(settingsService, 'getDefinitions').mockResolvedValue({
      definitions: [LANGUAGE_DEFINITION],
      categories: [LOCALIZATION_CATEGORY],
    });
    vi.spyOn(settingsService, 'getOverrides').mockImplementation(async () => ({
      level: 'user',
      settings: { ...overrides },
    }));
    vi.spyOn(settingsService, 'getEffective').mockResolvedValue({
      settings: { 'localization.language': 'en' },
      sources: { 'localization.language': 'default' },
    });
    vi.spyOn(settingsService, 'updateOverride').mockImplementation(
      async (_level, key, value) => {
        overrides = { ...overrides, [key]: value };
      },
    );
    vi.spyOn(settingsService, 'resetOverride').mockImplementation(async (_level, key) => {
      overrides = { ...overrides };
      delete overrides[key];
    });

    renderPanel();
    const select = await screen.findByRole('combobox');
    expect((select as HTMLSelectElement).value).toBe('zh-Hans');

    fireEvent.change(select, { target: { value: 'en' } });
    await waitFor(() =>
      expect((screen.getByRole('combobox') as HTMLSelectElement).value).toBe('en'),
    );
    const resetButton = await screen.findByTitle('Reset to inherited');
    expect(localStorage.getItem(LANGUAGE_PREFERENCE_KEY)).toBe('1');
    // Simulate the store after an explicit save + reload: the server source is
    // `user` (and the notice would still treat the preference as saved).
    useSettingsStore.setState({
      settingsLoaded: true,
      settingsSources: { 'localization.language': 'user' },
    });

    fireEvent.click(resetButton);

    await waitFor(() =>
      expect((screen.getByRole('combobox') as HTMLSelectElement).value).toBe('zh-Hans'),
    );
    expect(i18n.resolvedLanguage).toBe('zh-Hans');
    expect(localStorage.getItem(LANGUAGE_PREFERENCE_KEY)).toBeNull();
    expect(useSettingsStore.getState().settingsSources['localization.language']).toBe('default');

    render(
      <I18nextProvider i18n={i18n}>
        <TraditionalChineseNotice />
      </I18nextProvider>,
    );
    expect(await screen.findByRole('status')).toHaveTextContent(
      '您正在浏览简体中文；繁体中文将随后推出',
    );
  });
});
