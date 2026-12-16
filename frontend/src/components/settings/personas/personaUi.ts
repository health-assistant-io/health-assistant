/**
 * App shims over the assistant-ui settings/persona modules used by the
 * persona surfaces (plan 87c T5, plan 247 §3/§4). Components are the
 * library's; health owns the data, labels and routing. Do not fork them in
 * the app.
 */
export {
  SettingsPageHeader,
  type SettingsPageHeaderProps,
} from '@neuronection/assistant-ui/settings-page-header';
export {
  AdminResourceEditor,
  type AdminResourceEditorLabels,
} from '@neuronection/assistant-ui/admin-resource-editor';
export {
  ToolAccessMatrix,
  type ToolAccessItem,
  type ToolAccessMatrixLabels,
  type ToolAccessRisk,
} from '@neuronection/assistant-ui/tool-access-matrix';
export {
  TemplatePromptField,
  type TemplatePromptFieldLabels,
  type TemplateVariable,
} from '@neuronection/assistant-ui/template-prompt-field';
export {
  ConfirmationModal,
  type ConfirmationModalProps,
} from '@neuronection/assistant-ui/confirmation-modal';
export {
  EmptyState,
} from '@neuronection/assistant-ui/empty-state';
export {
  Badge,
  type BadgeProps,
} from '@neuronection/assistant-ui/badge';
export {
  Button,
  type ButtonProps,
} from '@neuronection/assistant-ui/button';
export {
  Input,
  type InputProps,
} from '@neuronection/assistant-ui/input';
export {
  Textarea,
  type TextareaProps,
} from '@neuronection/assistant-ui/textarea';
export {
  Combobox,
  type ComboboxOption,
} from '@neuronection/assistant-ui/combobox';
export {
  SearchInput,
} from '@neuronection/assistant-ui/search-input';
export {
  Skeleton,
} from '@neuronection/assistant-ui/skeleton';
export {
  PERSONA_ACCENTS,
  PERSONA_AVATAR_MAX_BYTES,
  PERSONA_DESCRIPTION_MAX,
  PERSONA_IMAGE_MAX_SOURCE_BYTES,
  PERSONA_LANGUAGE_NOTES_MAX,
  PERSONA_LOCALE_DESCRIPTION_MAX,
  PERSONA_LOCALE_LANGUAGE_NOTES_MAX,
  PERSONA_LOCALE_NAME_MAX,
  PERSONA_MAX_TAGS,
  PERSONA_NAME_MAX,
  PERSONA_PROMPT_HARD_MAX,
  PERSONA_PROMPT_SOFT_MAX,
  PERSONA_TAG_ICON_MAX,
  PERSONA_TAG_IMAGE_MAX_BYTES,
  PERSONA_TAG_LABEL_MAX,
  PersonaAccentPicker,
  PersonaAvatarPicker,
  PersonaIconPicker,
  PersonaResponseLanguageField,
  PersonaTagChip,
  PersonaTagEditor,
  encodeImageFile,
  safePersonaDataUrl,
  type PersonaAccent,
  type PersonaIconPickerOption,
  type PersonaTag,
  type PersonaTagEditorLabels,
  type PersonaAvatarPickerLabels,
  type PersonaIconPickerLabels,
  type PersonaAccentPickerLabels,
  type PersonaResponseLanguageFieldLabels,
  type PersonaMediaAsset,
  type PersonaMediaValue,
  type PersonaUploadContext,
  type PersonaUploadHandler,
  type PersonaUploadResult,
} from '@neuronection/assistant-ui/persona-fields';
export {
  PersonaLocalesEditor,
  type PersonaLocaleRow,
  type PersonaLocalesEditorLabels,
  type PersonaLocaleSource,
} from '@neuronection/assistant-ui/persona-locales';
export {
  PersonaCardGrid,
  type PersonaCardActionId,
  type PersonaCardGridLabels,
  type PersonaCardItem,
  matchesPersonaQuery,
  personaMatchesTags,
  uniquePersonaTags,
} from '@neuronection/assistant-ui/persona-list';
export {
  PersonaPublishDialog,
  PersonaVersionHistory,
  type PersonaVersion as HistoryPersonaVersion,
  type PersonaVersionHistoryLabels,
  type PersonaPublishDialogLabels,
} from '@neuronection/assistant-ui/persona-version-history';
export {
  TextDiffView,
  type TextDiffViewLabels,
} from '@neuronection/assistant-ui/text-diff-view';
