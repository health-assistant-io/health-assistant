import React from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowRight, CheckCircle2, Info } from 'lucide-react';
import type { SetupStep } from '../../../types/setup';

interface TenantCatalogStepProps {
  step: SetupStep;
  title: string;
  description?: string;
  onNavigate?: (route: string) => void;
}

/**
 * Tenant-admin variant of the catalog step: the shared system catalog is
 * installed by a SYSTEM_ADMIN, so this is a read-only status with a link to
 * the tenant's own seed sources for overlay additions.
 */
export const TenantCatalogStep: React.FC<TenantCatalogStepProps> = ({
  step,
  title,
  description,
  onNavigate,
}) => {
  const { t } = useTranslation();
  const route = step.payload_hint?.route;
  return (
    <div className="space-y-4">
      <div className="flex items-start gap-3">
        {step.completed ? (
          <CheckCircle2 className="w-6 h-6 text-green-700 dark:text-green-400 shrink-0 mt-0.5" />
        ) : (
          <Info className="w-6 h-6 text-blue-600 shrink-0 mt-0.5" />
        )}
        <div>
          <h3 className="text-lg font-bold text-brand-navy dark:text-dark-text">{title}</h3>
          {step.optional && (
            <span className="inline-block mt-1 text-[11px] font-medium uppercase tracking-wide text-muted-fg dark:text-dark-muted">
              {t('setup.optional', 'optional')}
            </span>
          )}
        </div>
      </div>
      {description && (
        <p className="text-sm text-gray-600 dark:text-dark-muted leading-relaxed">{description}</p>
      )}
      <div
        className={`rounded-xl p-4 text-sm ${
          step.completed
            ? 'bg-green-50 text-green-700 dark:bg-green-900/20 dark:text-green-300'
            : 'bg-amber-50 text-amber-800 dark:bg-amber-900/20 dark:text-amber-300'
        }`}
      >
        {step.completed
          ? t(
              'setup.tenant_catalog.installed',
              'The shared clinical catalog is installed.',
            )
          : t(
              'setup.tenant_catalog.missing',
              'The shared clinical catalog has not been installed yet. Ask a system administrator to install it before adding clinical records.',
            )}
      </div>
      {route && onNavigate && (
        <button
          type="button"
          onClick={() => onNavigate(route)}
          className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl font-semibold text-sm bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border text-gray-700 dark:text-dark-text hover:bg-gray-50 dark:hover:bg-dark-border/50 transition-colors shadow-xs dark:shadow-none"
        >
          {t('setup.tenant_catalog.action', 'Manage tenant seed sources')}
          <ArrowRight className="w-4 h-4" />
        </button>
      )}
    </div>
  );
};

export default TenantCatalogStep;
