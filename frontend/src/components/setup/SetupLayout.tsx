import React, { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { PageHeader, type BreadcrumbItem } from '../ui/PageHeader';
import { SetupProgressRing } from './SetupProgressRing';
import { SetupStepList, type SetupStepListView } from './SetupStepList';
import { StepStatusBadge } from './StepStatusBadge';

interface SetupLayoutProps {
  /** Localised wizard title (e.g. "Patient setup"). */
  title: string;
  breadcrumbs?: BreadcrumbItem[];
  /** Steps for the left pane (titles already localised). */
  steps: SetupStepListView[];
  activeStepId: string;
  onSelectStep: (stepId: string) => void;
  /** Optional group label over the stepper (e.g. "Patient profile"). */
  groupLabel?: string;
  /** Mandatory-completion ratio (0–1) for the header ring. */
  completion: number;
  /** The active step's panel (right pane). */
  children: React.ReactNode;
  /** Footer actions (e.g. Previous / Next / Finish). */
  footer?: React.ReactNode;
}

/**
 * Two-pane wizard shell shared by the patient setup wizard and the role
 * wizard. Left: a `Stepper` + completion ring. Right: the active step
 * panel (passed as children). Responsive: below lg the full step list moves
 * out of the content flow and a compact one-line progress replaces it, with
 * the active step panel first.
 *
 * The shell owns no data; the parent wizard page fetches the checklist +
 * patient, manages active-step state, and renders the step panel via
 * `StepRenderer`. This keeps the shell reusable across entities (patient /
 * doctor / organization / role).
 */
export const SetupLayout: React.FC<SetupLayoutProps> = ({
  title,
  breadcrumbs,
  steps,
  activeStepId,
  onSelectStep,
  groupLabel,
  completion,
  children,
  footer,
}) => {
  const { t } = useTranslation();
  const stepPanelRef = useRef<HTMLElement>(null);
  const activeIndex = Math.max(0, steps.findIndex((step) => step.id === activeStepId));
  const activeStep = steps[activeIndex];
  const totalSteps = Math.max(1, steps.length);
  const percent = Math.round(completion * 100);

  useEffect(() => {
    const panel = stepPanelRef.current;
    if (!panel) return;
    const target = Array.from(
      panel.querySelectorAll<HTMLElement>('input, select, textarea, button, a[href]'),
    ).find((el) => {
      if (el.hasAttribute('disabled') || el.getAttribute('aria-disabled') === 'true') return false;
      if (el.tabIndex < 0) return false;
      if (el.closest('[hidden], [aria-hidden="true"], [data-testid="setup-footer"]')) return false;
      const style = window.getComputedStyle(el);
      if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
      return true;
    });
    (target ?? panel).focus({ preventScroll: true });
  }, []);

  return (
    <>
      <PageHeader title={title} breadcrumbs={breadcrumbs} />

      <div className="mx-auto w-full min-w-0 max-w-6xl px-2 pb-16 sm:px-4">
        <div className="grid min-w-0 grid-cols-1 gap-6 lg:grid-cols-[320px_1fr]">
          {/* Left pane: progress + full step list (desktop two-pane only;
              hidden below lg so the active step panel stays first on phones). */}
          <aside className="hidden min-w-0 space-y-4 lg:sticky lg:top-24 lg:block lg:self-start" data-testid="setup-sidebar">
            <div className="rounded-2xl border border-gray-100 bg-white p-4 shadow-xs dark:border-dark-border dark:bg-dark-surface">
              <div className="flex min-w-0 items-center gap-3">
                <SetupProgressRing value={completion} size={56} />
                <div className="min-w-0">
                  <p className="text-sm font-semibold text-brand-navy dark:text-dark-text">
                    {t('setup.progress_complete', { percent })}
                  </p>
                  <p className="text-xs text-muted-fg dark:text-dark-muted">{t('setup.required_steps')}</p>
                </div>
              </div>
            </div>
            <div className="min-w-0 rounded-2xl border border-gray-100 bg-white p-3 shadow-xs dark:border-dark-border dark:bg-dark-surface">
              <SetupStepList
                steps={steps}
                activeStepId={activeStepId}
                onSelect={onSelectStep}
                groupLabel={groupLabel}
              />
            </div>
          </aside>

          {/* Right pane: active step panel */}
          <section
            ref={stepPanelRef}
            tabIndex={-1}
            aria-label={title}
            data-testid="setup-step-panel"
            style={{ outline: 'none' }}
            className="min-h-[400px] min-w-0 rounded-2xl border border-gray-100 bg-white p-4 shadow-xs focus:outline-none dark:border-dark-border dark:bg-dark-surface sm:p-6"
          >
            {/* Phone/tablet compact one-line progress (desktop keeps the aside) */}
            <div
              data-testid="setup-compact-progress"
              role="status"
              aria-live="polite"
              className="mb-4 flex min-w-0 items-center gap-2.5 rounded-xl border border-gray-100 bg-gray-50 px-3 py-2 dark:border-dark-border dark:bg-dark-bg/40 lg:hidden"
            >
              <SetupProgressRing value={completion} size={28} stroke={4} />
              <StepStatusBadge
                completed={Boolean(activeStep?.completed)}
                optional={Boolean(activeStep?.optional)}
                compact
              />
              <p className="min-w-0 flex-1 truncate text-xs font-semibold text-brand-navy dark:text-dark-text">
                {t('setup.step_progress', {
                  current: activeIndex + 1,
                  total: totalSteps,
                  step: activeStep?.title ?? '',
                })}
              </p>
              <span className="shrink-0 text-[11px] font-bold tabular-nums text-muted-fg dark:text-dark-muted">
                {percent}%
              </span>
            </div>

            {children}
            {footer && (
              <div
                data-testid="setup-footer"
                className="mt-6 flex min-w-0 flex-col gap-3 border-t border-gray-100 pt-4 dark:border-dark-border sm:mt-8 sm:pt-6"
              >
                {footer}
              </div>
            )}
          </section>
        </div>
      </div>
    </>
  );
};

export default SetupLayout;
