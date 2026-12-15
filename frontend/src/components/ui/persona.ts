/**
 * App shim over the family `persona-switcher` / `persona-switch-strip`
 * modules (assistant-ui ^0.99.0).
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
  PersonaTag,
  PersonaTriggerProps,
} from '@neuronection/assistant-ui/persona-switcher';
export {
  PersonaSwitchStrip,
  type PersonaSwitchStripLabels,
  type PersonaSwitchStripProps,
  type PersonaSwitchStripState,
} from '@neuronection/assistant-ui/persona-switch-strip';
export {
  findLanguage,
  findLocaleOption,
  localeLabel,
  localeOptions,
} from '@neuronection/assistant-ui/languages';
export {
  personaAvatarFromContract,
  personaAvatarToContract,
  personaMediaPath,
  personaMediaSrc,
  personaTagImageFromContract,
  personaTagImageToContract,
  resolvePersonaAvatarSrc,
  safePersonaImageUrl,
  safePersonaMediaUrl,
} from '@neuronection/assistant-ui/persona-switcher';
