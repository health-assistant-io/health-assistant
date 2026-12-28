import { cleanup, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { I18nextProvider } from 'react-i18next';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '../../i18n';
import {
  settingsService,
  type SettingCategory,
  type SettingDefinition,
} from '../../services/settingsService';
import { useSettingsStore } from '../../store/slices/settingsSlice';
import AppearanceSettings from './AppearanceSettings';
import GeneralSettings from './GeneralSettings';

const def = (
  key: string,
  category: string,
  order: number,
  overrides: Partial<SettingDefinition> = {},
): SettingDefinition => ({
  key,
  category,
  type: 'boolean',
  default: false,
  storage: 'tiered',
  allowed_levels: ['system', 'tenant', 'user'],
  label_key: `settings.${key.split('.').pop()}`,
  description_key: `settings.${key.split('.').pop()}_desc`,
  order,
  ...overrides,
});

const DEFINITIONS: SettingDefinition[] = [
  def('localization.language', 'localization', 10, {
    type: 'enum',
    default: 'en',
    label_key: 'settings.language',
    description_key: 'settings.language_desc',
    options: [{ value: 'en' }, { value: 'el' }],
  }),
  def('localization.unit_system', 'localization', 20, {
    type: 'enum',
    default: 'metric',
    label_key: 'settings.unit_system',
    description_key: 'settings.unit_system_desc',
    options: [
      { value: 'metric', label_key: 'settings.unit_system_metric' },
      { value: 'imperial', label_key: 'settings.unit_system_imperial' },
    ],
  }),
  def('appearance.theme', 'appearance', 5, {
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
  }),
  def('appearance.date_format', 'appearance', 50, {
    type: 'enum',
    default: 'YYYY-MM-DD',
    label_key: 'settings.date_format',
    description_key: 'settings.date_format_desc',
    options: [
      { value: 'YYYY-MM-DD', label_key: 'settings.date_format_iso' },
      { value: 'DD/MM/YYYY', label_key: 'settings.date_format_eu' },
      { value: 'MM/DD/YYYY', label_key: 'settings.date_format_us' },
    ],
  }),
  def('appearance.biomarker_precision', 'appearance', 10, {
    type: 'integer',
    default: 0,
    label_key: 'settings.biomarker_precision',
    description_key: 'settings.biomarker_precision_desc',
  }),
  def('appearance.show_reference_ranges', 'appearance', 20, {
    default: true,
    label_key: 'settings.show_reference_ranges',
    description_key: 'settings.show_reference_ranges_desc',
  }),
  def('appearance.show_relative_scores', 'appearance', 30, {
    default: true,
    label_key: 'settings.show_relative_scores',
    description_key: 'settings.show_relative_scores_desc',
  }),
  def('appearance.compact_dashboard', 'appearance', 40, {
    label_key: 'settings.compact_dashboard',
    description_key: 'settings.compact_dashboard_desc',
  }),
  // System-only: must never render on a user page.
  def('mobile.client_base_url', 'mobile', 10, {
    type: 'string',
    default: '',
    allowed_levels: ['system'],
    label_key: 'settings.mobile_client_base_url',
    description_key: 'settings.mobile_client_base_url_desc',
  }),
];

const CATEGORIES: SettingCategory[] = [
  { key: 'appearance', label_key: 'settings.category.appearance', description_key: 'settings.category.appearance_desc', order: 10 },
  { key: 'localization', label_key: 'settings.category.localization', description_key: 'settings.category.localization_desc', order: 20 },
  { key: 'mobile', label_key: 'settings.category.mobile', description_key: 'settings.category.mobile_desc', order: 40 },
];

function renderPage(ui: ReactNode) {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter>{ui}</MemoryRouter>
    </I18nextProvider>,
  );
}

function mockDefinitions() {
  vi.spyOn(settingsService, 'getDefinitions').mockResolvedValue({
    definitions: DEFINITIONS,
    categories: CATEGORIES,
  });
  vi.spyOn(settingsService, 'getOverrides').mockResolvedValue({ level: 'user', settings: {} });
  vi.spyOn(settingsService, 'getEffective').mockResolvedValue({ settings: {}, sources: {} });
}

beforeEach(async () => {
  localStorage.clear();
  await i18n.changeLanguage('en');
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
  useSettingsStore.setState({ language: 'en' });
});

describe('General settings page — user page subset', () => {
  it('renders language, units, theme and date format with the focused scope banner', async () => {
    mockDefinitions();
    renderPage(<GeneralSettings />);

    expect(await screen.findByText('Language')).toBeInTheDocument();
    expect(screen.getByText('Unit system')).toBeInTheDocument();
    expect(screen.getByText('Theme')).toBeInTheDocument();
    expect(screen.getByText('Date format')).toBeInTheDocument();
    expect(screen.getByTestId('settings-scope-banner')).toHaveTextContent(
      'My Settings — your personal preferences',
    );
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('does not render the visualization keys', async () => {
    mockDefinitions();
    renderPage(<GeneralSettings />);

    await screen.findByText('Language');
    expect(screen.queryByText('Default precision (values ≥ 10)')).not.toBeInTheDocument();
    expect(screen.queryByText('Show reference ranges')).not.toBeInTheDocument();
    expect(screen.queryByText('Show relative scores')).not.toBeInTheDocument();
    expect(screen.queryByText('Compact dashboard')).not.toBeInTheDocument();
  });

  it('does not render a system-only definition to a user', async () => {
    mockDefinitions();
    renderPage(<GeneralSettings />);

    await screen.findByText('Language');
    expect(screen.queryByText('Client connect URL')).not.toBeInTheDocument();
  });
});

describe('Appearance settings page — visualization complement', () => {
  it('keeps the visualization keys and drops the General keys', async () => {
    mockDefinitions();
    renderPage(<AppearanceSettings />);

    expect(await screen.findByText('Default precision (values ≥ 10)')).toBeInTheDocument();
    expect(screen.getByText('Show reference ranges')).toBeInTheDocument();
    expect(screen.getByText('Show relative scores')).toBeInTheDocument();
    expect(screen.getByText('Compact dashboard')).toBeInTheDocument();
    expect(screen.queryByText('Language')).not.toBeInTheDocument();
    expect(screen.queryByText('Unit system')).not.toBeInTheDocument();
    expect(screen.queryByText('Theme')).not.toBeInTheDocument();
    expect(screen.queryByText('Date format')).not.toBeInTheDocument();
  });
});
