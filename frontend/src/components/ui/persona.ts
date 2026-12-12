/**
 * App shim over the family `persona-switcher` module (assistant-ui ^0.97.0).
 *
 * Components come from the library; health owns the data, the switch
 * semantics and the i18n labels. Do not fork the picker in the app.
 */
export {
  PersonaSwitcher,
  PersonaTrigger,
  PersonaAvatar,
  PersonaScopeBadge,
  PersonaPickerScreen,
} from '@neuronection/assistant-ui/persona-switcher';
export type {
  PersonaAccent,
  PersonaItem,
  PersonaPickerScreenProps,
  PersonaScope,
  PersonaSwitcherIcons,
  PersonaSwitcherLabels,
  PersonaSwitcherProps,
  PersonaTriggerProps,
} from '@neuronection/assistant-ui/persona-switcher';
export {
  findLanguage,
  findLocaleOption,
  localeLabel,
} from '@neuronection/assistant-ui/languages';
