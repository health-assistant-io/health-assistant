import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ChevronLeft, ChevronRight, CheckCircle2, PanelRightClose } from 'lucide-react';
import { getPatient } from '../../services/patientService';
import { getSetupChecklist } from '../../services/setupService';
import type { Patient } from '../../types/patient';
import type { SetupChecklist, SetupStep } from '../../types/setup';
import { LoadingState } from '../../components/ui/LoadingState';
import { SetupLayout } from '../../components/setup/SetupLayout';
import { StepRenderer } from '../../components/setup/steps/StepRenderer';
import { ManualCompleteToggle } from '../../components/setup/steps/ManualCompleteToggle';
import type { SetupStepListView } from '../../components/setup/SetupStepList';
import { resolveSection } from '../../components/setup/sections/registry';
import { InlineSectionSaveContext, type InlineSaveHandler } from '../../components/setup/sections/_shared';
import { useUIStore } from '../../store/slices/uiSlice';

/**
 * Patient setup wizard — the advanced form, step-organised (design D4).
 *
 * Route: `/patients/:patientId/setup`. Backend-derived (design D2): reads
 * `GET /setup/checklist?entity=patient`, renders one panel per step, and
 * re-polls after each inline-form save so steps flip green in-place. The
 * `completed` bit is authoritative; no local completion state.
 *
 * Reopenable + deep-linkable (design D6) — no first-run gate.
 */
function PatientSetupWizard() {
  const { patientId = '' } = useParams();
  const navigate = useNavigate();
  const { t } = useTranslation();
  const setSetupDrawerOpen = useUIStore((s) => s.setSetupDrawerOpen);
  const setSetupDrawerCollapsed = useUIStore((s) => s.setSetupDrawerCollapsed);
  const setSetupDrawerEntity = useUIStore((s) => s.setSetupDrawerEntity);
  const setSetupWizardActive = useUIStore((s) => s.setSetupWizardActive);

  const [patient, setPatient] = useState<Patient | null>(null);
  const [checklist, setChecklist] = useState<SetupChecklist | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeStepId, setActiveStepId] = useState<string>('');
  const [pendingAdvance, setPendingAdvance] = useState(false);
  const inlineSaveRef = useRef<InlineSaveHandler | null>(null);
  const pendingAdvanceRef = useRef(false);
  const saveAttemptRef = useRef(0);

  const registerSave = useCallback((handler: InlineSaveHandler | null) => {
    inlineSaveRef.current = handler;
  }, []);
  const inlineSaveContext = useMemo(() => ({ registerSave }), [registerSave]);

  const resetPendingAdvance = useCallback(() => {
    pendingAdvanceRef.current = false;
    saveAttemptRef.current += 1;
    setPendingAdvance(false);
  }, []);

  useEffect(() => {
    if (!activeStepId) return;
    resetPendingAdvance();
  }, [activeStepId, resetPendingAdvance]);

  // Load patient + checklist in parallel.
  const loadAll = useCallback(async () => {
    try {
      const [p, c] = await Promise.all([
        getPatient(patientId),
        getSetupChecklist({ entity: 'patient', entity_id: patientId }),
      ]);
      setPatient(p);
      setChecklist(c);
      setError(null);
    } catch (err) {
      console.error('Failed to load patient setup wizard', err);
      setError(t('common.error', 'Failed to load.'));
    } finally {
      setLoading(false);
    }
  }, [patientId, t]);

  const retryLoad = () => {
    setLoading(true);
    setError(null);
    void loadAll();
  };

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  // Mark wizard active + set entity context so the drawer shows patient steps.
  useEffect(() => {
    setSetupWizardActive(true);
    setSetupDrawerEntity('patient', patientId);
  }, [patientId, setSetupWizardActive, setSetupDrawerEntity]);

  // Minimize to popup: navigate back to patient detail + open drawer collapsed.
  const minimizeToPopup = () => {
    setSetupDrawerOpen(true);
    setSetupDrawerCollapsed(true);
    navigate(`/patients/${patientId}`);
  };

  // Only show entity (patient) steps in the patient wizard; role steps
  // belong to the role wizard at /setup/wizard.
  const patientSteps = useMemo<SetupStep[]>(
    () => (checklist?.steps ?? []).filter((s) => s.entity === 'patient'),
    [checklist],
  );

  // Default the active step to the first incomplete mandatory step.
  useEffect(() => {
    if (!patientSteps.length) return;
    if (!activeStepId || !patientSteps.some((s) => s.id === activeStepId)) {
      const firstIncomplete = patientSteps.find((s) => !s.completed && !s.optional);
      setActiveStepId((firstIncomplete ?? patientSteps[0]).id);
    }
  }, [patientSteps, activeStepId]);

  const activeStep = patientSteps.find((s) => s.id === activeStepId) ?? patientSteps[0];

  // Stepper view: steps with localised titles.
  const stepperSteps = useMemo<SetupStepListView[]>(
    () =>
      patientSteps.map((s) => ({
        ...s,
        title: t(s.title_i18n_key, s.id),
      })),
    [patientSteps, t],
  );

  const currentIndex = patientSteps.findIndex((s) => s.id === activeStepId);
  const goNext = () => {
    resetPendingAdvance();
    if (currentIndex < patientSteps.length - 1) {
      setActiveStepId(patientSteps[currentIndex + 1].id);
    }
  };
  const goPrevious = () => {
    resetPendingAdvance();
    if (currentIndex > 0) {
      setActiveStepId(patientSteps[currentIndex - 1].id);
    }
  };
  const selectStep = (stepId: string) => {
    resetPendingAdvance();
    setActiveStepId(stepId);
  };

  const activeSection = activeStep ? resolveSection(activeStep) : null;
  const isInlineSaveStep = activeStep?.kind === 'inline_form' && activeSection !== null;

  const handleInlineSaved = () => {
    void loadAll();
    if (pendingAdvanceRef.current) {
      goNext();
    }
  };

  const triggerInlineSaveAndContinue = () => {
    if (pendingAdvanceRef.current) return;
    const saveHandler = inlineSaveRef.current;
    if (!saveHandler) {
      goNext();
      return;
    }
    pendingAdvanceRef.current = true;
    setPendingAdvance(true);
    const attemptId = saveAttemptRef.current + 1;
    saveAttemptRef.current = attemptId;
    const clearPendingIfSameAttempt = () => {
      if (saveAttemptRef.current === attemptId && pendingAdvanceRef.current) {
        pendingAdvanceRef.current = false;
        setPendingAdvance(false);
      }
    };
    try {
      Promise.resolve(saveHandler())
        .catch((err) => {
          console.error('Failed to save inline step', err);
        })
        .finally(clearPendingIfSameAttempt);
    } catch (err) {
      console.error('Failed to save inline step', err);
      clearPendingIfSameAttempt();
    }
  };

  if (loading) {
    return <LoadingState variant="section" message={t('common.loading', 'Loading…')} />;
  }
  if (error || !patient || !checklist || !activeStep) {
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
            onClick={() => navigate(`/patients/${patientId}`)}
            className="px-4 py-2 rounded-xl text-sm font-semibold border border-gray-200 dark:border-dark-border bg-white dark:bg-dark-surface text-gray-700 dark:text-dark-text hover:bg-gray-50 dark:hover:bg-dark-border/50"
          >
            {t('common.back', 'Back')}
          </button>
        </div>
      </div>
    );
  }

  const allComplete = checklist.completion >= 1.0;
  const stepTitle = t(activeStep.title_i18n_key, activeStep.id);

  return (
    <SetupLayout
      title={t('setup.patient.title')}
      breadcrumbs={[
        { label: t('common.patients'), href: '/patients' },
        { label: patient.name?.family ?? patient.name?.text ?? patientId, href: `/patients/${patientId}` },
      ]}
      steps={stepperSteps}
      activeStepId={activeStepId}
      onSelectStep={selectStep}
      groupLabel={t('setup.patient.group_label')}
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
              {/* Minimize to popup badge */}
              <button
                type="button"
                onClick={minimizeToPopup}
                aria-label={t('setup.minimize', 'Minimize')}
                title={t('setup.minimize', 'Minimize')}
                className="inline-flex size-9 min-h-6 min-w-6 items-center justify-center rounded-xl text-muted-fg hover:bg-gray-50 hover:text-gray-600 dark:hover:bg-dark-border/50 dark:hover:text-dark-text"
              >
                <PanelRightClose className="w-4 h-4" aria-hidden="true" />
              </button>
            </div>
            <div className="flex min-w-0 items-center gap-2">
              {currentIndex < patientSteps.length - 1 ? (
                isInlineSaveStep ? (
                  <button
                    type="button"
                    onClick={triggerInlineSaveAndContinue}
                    disabled={pendingAdvance}
                    data-testid="wizard-primary-action"
                    data-primary-action="true"
                    className="inline-flex min-h-9 items-center gap-1 rounded-xl bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    {t('setup.save_and_continue')} <ChevronRight className="w-4 h-4" aria-hidden="true" />
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={goNext}
                    data-testid="wizard-primary-action"
                    data-primary-action="true"
                    className="inline-flex min-h-9 items-center gap-1 rounded-xl bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700"
                  >
                    {t('setup.next')} <ChevronRight className="w-4 h-4" aria-hidden="true" />
                  </button>
                )
              ) : (
                <button
                  type="button"
                  onClick={() => navigate(`/patients/${patientId}`)}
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
      <InlineSectionSaveContext.Provider value={inlineSaveContext}>
        <StepRenderer
          step={activeStep}
          title={stepTitle}
          onNavigate={(route) => {
            navigate(route);
            setSetupDrawerEntity('patient', patientId);
            setSetupDrawerOpen(true);
          }}
          renderInlineForm={(step) => {
            const entry = resolveSection(step);
            if (!entry) return null;
            const { Component, field } = entry;
            return <Component patient={patient} activeField={field} onSaved={handleInlineSaved} />;
          }}
        />
      </InlineSectionSaveContext.Provider>

      <div className="pt-2 border-t border-gray-100 dark:border-dark-border mt-2">
        <ManualCompleteToggle
          step={activeStep}
          entity="patient"
          entityId={patientId}
          onChanged={loadAll}
        />
      </div>
    </SetupLayout>
  );
}

export default PatientSetupWizard;
