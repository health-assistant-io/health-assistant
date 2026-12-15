/**
 * The user General page owns the app-wide preferences; the Appearance page
 * keeps the visualization/display preferences. This is a *page split* only:
 * the keys, storage and tier inheritance stay exactly as the server registry
 * defines them, and both pages render through `SettingsPanel`.
 *
 * Adding a key to General means adding it here; the Appearance page is the
 * complement inside `appearance` (it excludes these keys), so new display
 * preferences land there by default without touching two arrays.
 */
export const GENERAL_SETTING_KEYS: string[] = [
  'localization.language',
  'localization.unit_system',
  'appearance.theme',
  'appearance.date_format',
];
