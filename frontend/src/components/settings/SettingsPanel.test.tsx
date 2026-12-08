import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ComponentProps } from 'react';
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

const UNIT_SYSTEM_DEFINITION: SettingDefinition = {
  key: 'localization.unit_system',
  category: 'localization',
  type: 'enum',
  default: 'metric',
  storage: 'tiered',
  allowed_levels: ['system', 'tenant', 'user'],
  label_key: 'settings.unit_system',
  description_key: 'settings.unit_system_desc',
  options: [
    { value: 'metric', label_key: 'settings.unit_system_metric' },
    { value: 'imperial', label_key: 'settings.unit_system_imperial' },
  ],
  order: 20,
};

const THEME_DEFINITION: SettingDefinition = {
  key: 'appearance.theme',
  category: 'appearance',
  type: 'enum',
  default: 'light',
  storage: 'device',
  allowed_levels: ['user'],
  label_key: 'settings.theme',
  description_key: 'settings.theme_desc',
  options: [
    { value: 'light', label_key: 'settings.theme_light' },
    { value: 'dark', label_key: 'settings.theme_dark' },
  ],
  order: 5,
};

const DATE_FORMAT_DEFINITION: SettingDefinition = {
  key: 'appearance.date_format',
  category: 'appearance',
  type: 'enum',
  default: 'YYYY-MM-DD',
  storage: 'tiered',
  allowed_levels: ['system', 'tenant', 'user'],
  label_key: 'settings.date_format',
  description_key: 'settings.date_format_desc',
  options: [
    { value: 'YYYY-MM-DD', label_key: 'settings.date_format_iso' },
    { value: 'DD/MM/YYYY', label_key: 'settings.date_format_eu' },
    { value: 'MM/DD/YYYY', label_key: 'settings.date_format_us' },
  ],
  order: 50,
};

const PRECISION_DEFINITION: SettingDefinition = {
  key: 'appearance.biomarker_precision',
  category: 'appearance',
  type: 'integer',
  default: 0,
  storage: 'tiered',
  allowed_levels: ['system', 'tenant', 'user'],
  label_key: 'settings.biomarker_precision',
  description_key: 'settings.biomarker_precision_desc',
  min: 0,
  max: 6,
  order: 10,
};

const REFERENCE_RANGES_DEFINITION: SettingDefinition = {
  key: 'appearance.show_reference_ranges',
  category: 'appearance',
  type: 'boolean',
  default: true,
  storage: 'tiered',
  allowed_levels: ['system', 'tenant', 'user'],
  label_key: 'settings.show_reference_ranges',
  description_key: 'settings.show_reference_ranges_desc',
  order: 20,
};

// System-only: the mobile connect URL must never reach a user surface, even
// when a page filter names it explicitly.
const MOBILE_DEFINITION: SettingDefinition = {
  key: 'mobile.client_base_url',
  category: 'mobile',
  type: 'string',
  default: '',
  storage: 'tiered',
  allowed_levels: ['system'],
  label_key: 'settings.mobile_client_base_url',
  description_key: 'settings.mobile_client_base_url_desc',
  order: 10,
};

const APPEARANCE_CATEGORY: SettingCategory = {
  key: 'appearance',
  label_key: 'settings.category.appearance',
  description_key: 'settings.category.appearance_desc',
  order: 10,
};

const MOBILE_CATEGORY: SettingCategory = {
  key: 'mobile',
  label_key: 'settings.category.mobile',
  description_key: 'settings.category.mobile_desc',
  order: 40,
};

function mockPanel(settings: Record<string, any>, sources: Record<string, string>) {
  vi.spyOn(settingsService, 'getDefinitions').mockResolvedValue({
    definitions: [LANGUAGE_DEFINITION],
    categories: [LOCALIZATION_CATEGORY],
  });
  vi.spyOn(settingsService, 'getOverrides').mockResolvedValue({ level: 'user', settings: {} });
  vi.spyOn(settingsService, 'getEffective').mockResolvedValue({ settings, sources });
}

function mockAllDefinitions() {
  vi.spyOn(settingsService, 'getDefinitions').mockResolvedValue({
    definitions: [
      LANGUAGE_DEFINITION,
      UNIT_SYSTEM_DEFINITION,
      THEME_DEFINITION,
      DATE_FORMAT_DEFINITION,
      PRECISION_DEFINITION,
      REFERENCE_RANGES_DEFINITION,
      MOBILE_DEFINITION,
    ],
    categories: [APPEARANCE_CATEGORY, LOCALIZATION_CATEGORY, MOBILE_CATEGORY],
  });
  vi.spyOn(settingsService, 'getOverrides').mockResolvedValue({ level: 'user', settings: {} });
  vi.spyOn(settingsService, 'getEffective').mockResolvedValue({ settings: {}, sources: {} });
}

function setBrowserLanguages(languages: string[]) {
  Object.defineProperty(window.navigator, 'languages', { configurable: true, value: languages });
  Object.defineProperty(window.navigator, 'language', {
    configurable: true,
    value: languages[0] ?? 'en-US',
  });
}

function renderPanel(props: Partial<ComponentProps<typeof SettingsPanel>> = {}) {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter>
        <SettingsPanel level="user" title="Appearance" {...props} />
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

describe('SettingsPanel — page key filters', () => {
  it('onlyKeys renders exactly the requested definitions', async () => {
    await i18n.changeLanguage('en');
    mockAllDefinitions();

    renderPanel({
      onlyKeys: [
        'localization.language',
        'localization.unit_system',
        'appearance.theme',
        'appearance.date_format',
      ],
    });

    expect(await screen.findByText('Language')).toBeInTheDocument();
    expect(screen.getByText('Unit system')).toBeInTheDocument();
    expect(screen.getByText('Theme')).toBeInTheDocument();
    expect(screen.getByText('Date format')).toBeInTheDocument();
    expect(screen.queryByText('Default precision (values ≥ 10)')).not.toBeInTheDocument();
    expect(screen.queryByText('Show reference ranges')).not.toBeInTheDocument();
    expect(screen.queryByText('Client connect URL')).not.toBeInTheDocument();
  });

  it('excludeKeys keeps the remaining definitions and drops the moved keys', async () => {
    await i18n.changeLanguage('en');
    mockAllDefinitions();

    renderPanel({ excludeKeys: ['appearance.theme', 'appearance.date_format'] });

    expect(await screen.findByText('Language')).toBeInTheDocument();
    expect(screen.getByText('Unit system')).toBeInTheDocument();
    expect(screen.getByText('Default precision (values ≥ 10)')).toBeInTheDocument();
    expect(screen.getByText('Show reference ranges')).toBeInTheDocument();
    expect(screen.queryByText('Theme')).not.toBeInTheDocument();
    expect(screen.queryByText('Date format')).not.toBeInTheDocument();
  });

  it('never reveals a system-only definition even when onlyKeys names it', async () => {
    await i18n.changeLanguage('en');
    mockAllDefinitions();

    renderPanel({
      onlyKeys: ['localization.language', 'mobile.client_base_url'],
    });

    expect(await screen.findByText('Language')).toBeInTheDocument();
    // `isRelevant()`/`allowed_levels` win: the filter runs after visibility.
    expect(screen.queryByText('Client connect URL')).not.toBeInTheDocument();
  });
});
