import { useState, useEffect, useCallback, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ChevronLeft, ChevronRight, CheckCircle2, PanelRightClose } from 'lucide-react';
import { getSetupChecklist } from '../../services/setupService';
import type { SetupChecklist, SetupStep } from '../../types/setup';
import { useAuthStore } from '../../store/slices/authSlice';
import { useUIStore } from '../../store/slices/uiSlice';
import { LoadingState } from '../../components/ui/LoadingState';
import { SetupLayout } from '../../components/setup/SetupLayout';
import { StepRenderer } from '../../components/setup/steps/StepRenderer';
import { ManualCompleteToggle } from '../../components/setup/steps/ManualCompleteToggle';
import type { SetupStepListView } from '../../components/setup/SetupStepList';

/**
 * Role setup wizard — the per-account guided checklist.
 *
 * Route: `/setup/wizard` (distinct from the unauthenticated first-run
 * admin bootstrap at `/setup`). Backend-derived (design D2): reads
 * `GET /setup/checklist` (no entity) → the role steps for the calling user
 * (USER / ADMIN / MANAGER / SYSTEM_ADMIN). Most role steps are redirect /
 * external_config / derived (no inline forms), so this wizard is a guided
 * tour: each step explains what to do + links to the right place; on return
 * the checklist re-polls and the step flips green.
 *
 * Reopenable + deep-linkable (design D6). Mounted from the user menu + the
 * NoPatientState CTA.
 */
function RoleSetupWizard() {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const { user } = useAuthStore();
  const setSetupDrawerOpen = useUIStore((s) => s.setSetupDrawerOpen);
  const setSetupDrawerCollapsed = useUIStore((s) => s.setSetupDrawerCollapsed);
  const setSetupWizardActive = useUIStore((s) => s.setSetupWizardActive);
  const setSetupDrawerEntity = useUIStore((s) => s.setSetupDrawerEntity);

  const [checklist, setChecklist] = useState<SetupChecklist | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeStepId, setActiveStepId] = useState<string>('');

  const loadChecklist = useCallback(async () => {
    try {
      const c = await getSetupChecklist();
      setChecklist(c);
      setError(null);
    } catch (err) {
      console.error('Failed to load role setup checklist', err);
      setError(t('common.error', 'Failed to load.'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  const retryLoad = () => {
    setLoading(true);
    setError(null);
    void loadChecklist();
  };

  // Mark the wizard as active so the floating badge is available after
  // minimize. Clear entity context so the drawer shows role steps.
  useEffect(() => {
    setSetupWizardActive(true);
    setSetupDrawerEntity(null, null);
  }, [setSetupWizardActive, setSetupDrawerEntity]);

  // Minimize: navigate to dashboard + open the drawer in collapsed (badge) mode.
  const minimizeToBadge = () => {
    setSetupDrawerOpen(true);
    setSetupDrawerCollapsed(true);
    navigate('/dashboard');
  };

  useEffect(() => {
    loadChecklist();
  }, [loadChecklist]);

  // Only role steps (entity === null) belong here.
  const roleSteps = useMemo<SetupStep[]>(
    () => (checklist?.steps ?? []).filter((s) => !s.entity),
    [checklist],
  );

  useEffect(() => {
    if (!roleSteps.length) return;
    if (!activeStepId || !roleSteps.some((s) => s.id === activeStepId)) {
      // Default to the first incomplete step — INCLUDING optional. The user
      // works through ALL steps in order; skipping optionals would land them
      // on the last mandatory step (confusing when early optionals are undone).
      const firstIncomplete = roleSteps.find((s) => !s.completed);
      setActiveStepId((firstIncomplete ?? roleSteps[0]).id);
    }
  }, [roleSteps, activeStepId]);

  const activeStep = roleSteps.find((s) => s.id === activeStepId) ?? roleSteps[0];

  const stepperSteps = useMemo<SetupStepListView[]>(
    () => roleSteps.map((s) => ({ ...s, title: t(s.title_i18n_key, s.id) })),
    [roleSteps, t],
  );

  const currentIndex = roleSteps.findIndex((s) => s.id === activeStepId);
  const goNext = () => {
    if (currentIndex < roleSteps.length - 1) setActiveStepId(roleSteps[currentIndex + 1].id);
  };
  const goPrevious = () => {
    if (currentIndex > 0) setActiveStepId(roleSteps[currentIndex - 1].id);
  };

  if (loading) {
    return <LoadingState variant="section" message={t('common.loading', 'Loading…')} />;
  }
  if (error || !checklist || !activeStep) {
    return (
      <div className="max-w-md mx-auto py-20 text-center space-y-4">
        <p className="text-muted-fg dark:text-dark-muted">{error ?? t('common.not_found', 'Not found.')}</p>
        <div className="flex flex-wrap items-center justify-center gap-2">
          <button
            type="button"
            onClick={retryLoad}
            className="px-4 py-2 bg-blue-600 text-white rounded-xl text-sm font-semibold hover:bg-blue-700"
          >
            {t('common.retry', 'Retry')}
          </button>
          <button
            type="button"
            onClick={() => navigate('/dashboard')}
            className="px-4 py-2 rounded-xl text-sm font-semibold border border-gray-200 dark:border-dark-border bg-white dark:bg-dark-surface text-gray-700 dark:text-dark-text hover:bg-gray-50 dark:hover:bg-dark-border/50"
          >
            {t('common.back', 'Back')}
          </button>
        </div>
      </div>
    );
  }

  const allComplete = checklist.completion >= 1.0;
  const roleLabel = user?.role
    ? t(`common.role_${user.role.toLowerCase()}`, user.role)
    : '';

  return (
    <SetupLayout
      title={t('setup.role.title')}
      breadcrumbs={[{ label: t('common.dashboard'), href: '/dashboard' }]}
      steps={stepperSteps}
      activeStepId={activeStepId}
      onSelectStep={setActiveStepId}
      groupLabel={roleLabel || t('setup.role.group_label')}
      completion={checklist.completion}
      footer={
        <div className="flex w-full min-w-0 flex-col gap-2" data-testid="wizard-footer">
          <div
            role="status"
            aria-live="polite"
            data-testid="wizard-status"
            className="min-w-0 text-xs font-semibold leading-snug text-green-700 dark:text-green-400"
          >
            {allComplete && (
              <span className="inline-flex min-w-0 items-center gap-1.5">
                <CheckCircle2 className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span className="min-w-0 break-words">{t('setup.all_complete')}</span>
              </span>
            )}
          </div>
          <div className="flex w-full min-w-0 flex-wrap items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-1 sm:gap-2">
              <button
                type="button"
                onClick={goPrevious}
                disabled={currentIndex <= 0}
                aria-label={t('setup.previous')}
                className="inline-flex min-h-9 min-w-6 items-center gap-1 rounded-xl px-2 py-2 text-sm font-semibold text-gray-600 hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-40 dark:text-dark-muted dark:hover:bg-dark-border/50 sm:px-3"
              >
                <ChevronLeft className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span className="hidden sm:inline">{t('setup.previous')}</span>
              </button>
              {/* Minimize to floating badge */}
              <button
                type="button"
                onClick={minimizeToBadge}
                aria-label={t('setup.minimize', 'Minimize')}
                title={t('setup.minimize', 'Minimize')}
                className="inline-flex size-9 min-h-6 min-w-6 items-center justify-center rounded-xl text-muted-fg hover:bg-gray-50 hover:text-gray-600 dark:hover:bg-dark-border/50 dark:hover:text-dark-text"
              >
                <PanelRightClose className="w-4 h-4" aria-hidden="true" />
              </button>
            </div>
            <div className="flex min-w-0 items-center gap-2">
              {currentIndex < roleSteps.length - 1 ? (
                <button
                  type="button"
                  onClick={goNext}
                  data-testid="wizard-primary-action"
                  data-primary-action="true"
                  className="inline-flex min-h-9 items-center gap-1 rounded-xl bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700"
                >
                  {t('setup.next')} <ChevronRight className="w-4 h-4" aria-hidden="true" />
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => navigate('/dashboard')}
                  data-testid="wizard-primary-action"
                  data-primary-action="true"
                  className="inline-flex min-h-9 items-center gap-1 rounded-xl bg-green-700 px-4 py-2 text-sm font-semibold text-white hover:bg-green-700"
                >
                  <CheckCircle2 className="w-4 h-4" aria-hidden="true" /> {t('setup.finish')}
                </button>
              )}
            </div>
          </div>
        </div>
      }
    >
      <StepRenderer
        step={activeStep}
        title={t(activeStep.title_i18n_key, activeStep.id)}
        onNavigate={(route) => {
          navigate(route);
          setSetupDrawerOpen(true);
        }}
      />

      <div className="pt-2 border-t border-gray-100 dark:border-dark-border mt-2">
        <ManualCompleteToggle step={activeStep} onChanged={loadChecklist} />
      </div>
    </SetupLayout>
  );
}

export default RoleSetupWizard;
