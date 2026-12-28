import React from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2, CheckCircle2 } from 'lucide-react';
import type { Patient } from '../../../types/patient';

/** Common props every inline-form section receives. */
export interface SectionProps {
  patient: Patient;
  /** Called after a successful save — the parent re-polls the checklist. */
  onSaved?: () => void;
  /** When navigated to from a specific step, the field id to highlight. */
  activeField?: string;
}

export type InlineSaveHandler = () => void | Promise<void>;

export interface InlineSectionSaveRegistry {
  registerSave: (handler: InlineSaveHandler | null) => void;
}

/** Lets the active inline section expose its save handler to the wizard footer. */
export const InlineSectionSaveContext = React.createContext<InlineSectionSaveRegistry | null>(null);

/** Shared header for an inline-form section. */
export const SectionHeader: React.FC<{ title: string; description?: string; optional?: boolean }> = ({
  title,
  description,
  optional,
}) => {
  const { t } = useTranslation();
  return (
    <div className="mb-5">
      <div className="flex items-center gap-2">
        <h3 className="text-lg font-bold text-brand-navy dark:text-dark-text">{title}</h3>
        {optional && (
          <span className="text-[10px] font-semibold uppercase tracking-wide px-2 py-0.5 rounded-full bg-gray-100 text-muted-fg dark:bg-dark-border dark:text-dark-muted">
            {t('setup.optional')}
          </span>
        )}
      </div>
      {description && (
        <p className="mt-1 text-sm text-muted-fg dark:text-dark-muted">{description}</p>
      )}
    </div>
  );
};

/** A labeled field wrapper with consistent wizard styling. */
export const SetupField: React.FC<{
  label: string;
  hint?: string;
  htmlFor?: string;
  children: React.ReactNode;
}> = ({ label, hint, htmlFor, children }) => (
  <div>
    <label htmlFor={htmlFor} className="block text-xs font-semibold text-gray-600 dark:text-muted-fg mb-1.5">
      {label}
    </label>
    {children}
    {hint && <p className="mt-1 text-[11px] text-muted-fg dark:text-dark-muted/70">{hint}</p>}
  </div>
);

const inputCls =
  'w-full rounded-xl border border-gray-200 dark:border-dark-border bg-gray-50 dark:bg-dark-bg px-3 py-2.5 text-sm text-gray-800 dark:text-dark-text focus:ring-2 focus:ring-blue-500 focus:border-transparent outline-hidden transition-all';

export const SetupInput = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  (props, ref) => <input ref={ref} {...props} className={`${inputCls} ${props.className ?? ''}`} />,
);
SetupInput.displayName = 'SetupInput';

export const SetupSelect: React.FC<React.SelectHTMLAttributes<HTMLSelectElement>> = (props) => (
  <select {...props} className={`${inputCls} ${props.className ?? ''}`} />
);

/** Save button + status row, shared by all sections. */
export const SaveBar: React.FC<{
  onSave: InlineSaveHandler;
  saving?: boolean;
  saved?: boolean;
  disabled?: boolean;
  label?: string;
}> = ({ onSave, saving, saved, disabled, label }) => {
  const { t } = useTranslation();
  const saveRegistry = React.useContext(InlineSectionSaveContext);
  const actionLabel = label ?? t('common.save');

  React.useEffect(() => {
    if (!saveRegistry) return;
    saveRegistry.registerSave(onSave);
    return () => saveRegistry.registerSave(null);
  }, [saveRegistry, onSave]);

  return (
    <div className="flex items-center gap-3 mt-6">
      <button
        type="button"
        onClick={onSave}
        disabled={saving || disabled}
        data-testid="section-save-action"
        className="inline-flex items-center gap-2 px-4 py-2 rounded-xl font-semibold text-sm border border-gray-200 dark:border-dark-border bg-white dark:bg-dark-surface text-gray-700 dark:text-dark-text hover:bg-gray-50 dark:hover:bg-dark-border/50 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
      >
        {saving && <Loader2 className="w-4 h-4 animate-spin" />}
        {actionLabel}
      </button>
      {saved && !saving && (
        <span className="inline-flex items-center gap-1 text-sm text-green-700 dark:text-green-400">
          <CheckCircle2 className="w-4 h-4" /> {t('common.saved')}
        </span>
      )}
    </div>
  );
};
