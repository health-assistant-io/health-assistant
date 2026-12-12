/**
 * App shims over the assistant-ui settings modules used by the persona
 * surfaces (plan 87c T5). Components are the library's; health owns the data,
 * labels and routing. Do not fork them in the app.
 */
export {
  SettingsPageHeader,
  type SettingsPageHeaderProps,
} from '@neuronection/assistant-ui/settings-page-header';
export {
  AdminResourceTable,
  type AdminResourceBadge,
  type AdminResourceColumn,
  type AdminResourceFilter,
  type AdminResourceRow,
  type AdminResourceSort,
  type AdminResourceTableLabels,
} from '@neuronection/assistant-ui/admin-resource-table';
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
