import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { CheckCircle2, AlertTriangle, ShieldCheck, ExternalLink } from 'lucide-react';
import { Button } from '../ui/Button';
import { Modal } from '../ui/Modal';
import IntegrationDocsDialog from './IntegrationDocsDialog';
import ConfigFlowModal from './ConfigFlowModal';
import ConsentPermissionsStep from './ConsentPermissionsStep';
import CatalogAssetIcon from './CatalogAssetIcon';
import {
  capabilityDescription,
  capabilityLabel,
  catalogDomainOf,
  catalogEntryStatus,
  dataClassLabel,
  errorDetailOf,
  isSafeSameOriginPath,
  localizedDisplay,
  makeTranslate,
  ownLookup,
  reasonMessage,
  stateLabel,
  validateCatalogLink,
  type CatalogEntryStatus,
} from './catalogCopy';
import {
  integrationService,
  type CatalogIntegrationEntry,
  type ConsentPayload,
} from '../../services/integrationService';

type Step = 'details' | 'permissions' | 'configure' | 'done';

const EMPTY_CAPABILITIES: string[] = [];

interface Props {
  entry: CatalogIntegrationEntry;
  status?: CatalogEntryStatus;
  initialStep?: Step;
  missingCapabilities?: string[];
  repair?: { instanceId: string; patientId: string } | null;
  onClose: () => void;
  onChanged?: () => void;
}

const LINK_LABEL_KEY: Record<string, { key: string; fallback: string }> = {
  'vendor-docs': {
    key: 'integrationCatalog.devices.linkKind.vendorDocs',
    fallback: 'Vendor documentation',
  },
  'vendor-site': {
    key: 'integrationCatalog.devices.linkKind.vendorSite',
    fallback: 'Vendor website',
  },
  'vendor-store': {
    key: 'integrationCatalog.devices.linkKind.vendorStore',
    fallback: 'Vendor app store',
  },
};

const CatalogInstallFlow: React.FC<Props> = ({
  entry,
  status,
  initialStep = 'details',
  missingCapabilities = EMPTY_CAPABILITIES,
  repair = null,
  onClose,
  onChanged,
}) => {
  const { t: rawT, i18n } = useTranslation();
  const t = makeTranslate(rawT);
  const [step, setStep] = useState<Step>(initialStep);
  const [visitedSteps, setVisitedSteps] = useState<Set<Step>>(() => new Set([initialStep]));
  const [missing, setMissing] = useState<string[]>(missingCapabilities);
  const [consentPayload, setConsentPayload] = useState<ConsentPayload | null>(null);
  const [docsOpen, setDocsOpen] = useState(false);
  const [repairing, setRepairing] = useState(false);
  const [repairError, setRepairError] = useState<string | null>(null);
  const stepRef = useRef<HTMLDivElement>(null);
  const mounted = useRef(false);
  const repairInFlightRef = useRef(false);

  useEffect(() => {
    setStep(initialStep);
    setVisitedSteps(new Set([initialStep]));
  }, [initialStep]);

  const moveToStep = (next: Step) => {
    setVisitedSteps((prev) => {
      if (prev.has(next)) return prev;
      const expanded = new Set(prev);
      expanded.add(next);
      return expanded;
    });
    setStep(next);
  };

  useEffect(() => {
    setMissing(missingCapabilities);
  }, [missingCapabilities]);

  useEffect(() => {
    if (!mounted.current) {
      mounted.current = true;
      return;
    }
    stepRef.current?.focus();
  }, [step]);

  const domain = catalogDomainOf(entry.id);
  const display = useMemo(
    () => localizedDisplay(entry.display, i18n?.language ?? 'en'),
    [entry.display, i18n?.language],
  );
  const title =
    display.title ||
    t('integrationCatalog.catalog.untitled', 'Integration');
  const summary = display.summary;
  const description = display.description;
  const changelog = display.changelog;
  const entryStatus = status ?? catalogEntryStatus(entry);
  const canInstall = entryStatus.canInstall;
  const capabilities = Array.isArray(entry.capabilities) ? entry.capabilities : [];
  const dataClasses = Array.isArray(entry.dataClasses) ? entry.dataClasses : [];
  const links = (Array.isArray(entry.links) ? entry.links : [])
    .map((link) => ({ link, href: validateCatalogLink(link) }))
    .filter((item): item is { link: (typeof item)['link']; href: string } => Boolean(item.href));
  const hasDocs = isSafeSameOriginPath(entry.docs);
  const reasonKey = entryStatus.reasonKey ?? (entryStatus.revoked ? 'revoked' : entryStatus.incompatible ? 'incompatible' : null);

  useEffect(() => {
    if (
      entryStatus.installed &&
      !repair &&
      (step === 'permissions' || step === 'configure')
    ) {
      setStep('details');
      setVisitedSteps(new Set<Step>(['details']));
    }
  }, [entryStatus.installed, repair, step]);

  const steps: { id: Step; label: string }[] = [
    { id: 'details', label: t('integrationCatalog.flow.steps.details', 'Details') },
    { id: 'permissions', label: t('integrationCatalog.flow.steps.permissions', 'Permissions') },
    { id: 'configure', label: t('integrationCatalog.flow.steps.configure', 'Configure') },
    { id: 'done', label: t('integrationCatalog.flow.steps.done', 'Done') },
  ];
  const stepIndex = steps.findIndex((item) => item.id === step);
  const canSelectStep = (target: Step): boolean => {
    if (target === step) return true;
    if (repairing) return false;
    if (!visitedSteps.has(target)) return false;
    if ((target === 'permissions' || target === 'configure') && entryStatus.installed && !repair) {
      return false;
    }
    return true;
  };

  return (
    <>
      <Modal
        open
        onOpenChange={(open) => {
          if (!open) onClose();
        }}
        title={t('integrationCatalog.flow.title', '{{name}} setup', { name: title })}
        description={summary || undefined}
        size="lg"
        closeLabel={t('integrationCatalog.flow.close', 'Close')}
      >
        <div
          ref={stepRef}
          tabIndex={-1}
          className="space-y-5 focus:outline-hidden"
          data-testid="catalog-install-flow"
          data-step={step}
        >
          <ol
            aria-label={t('integrationCatalog.flow.stepsLabel', 'Setup steps')}
            className="flex flex-wrap items-center gap-2 text-xs"
          >
            {steps.map((item, index) => {
              const active = item.id === step;
              const complete = index < stepIndex;
              const selectable = canSelectStep(item.id);
              return (
                <li key={item.id}>
                  <button
                    type="button"
                    aria-current={active ? 'step' : undefined}
                    disabled={!selectable}
                    onClick={() => {
                      if (selectable && item.id !== step) moveToStep(item.id);
                    }}
                    data-testid={`flow-step-tab-${item.id}`}
                    className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-60 ${
                      active
                        ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300'
                        : complete
                          ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900/40 dark:bg-emerald-900/20 dark:text-emerald-300'
                          : 'border-gray-200 text-muted-fg dark:border-dark-border'
                    } ${
                      selectable && !active
                        ? 'cursor-pointer hover:border-blue-300 hover:bg-blue-50/60 dark:hover:border-blue-700 dark:hover:bg-blue-900/20'
                        : ''
                    }`}
                  >
                    {complete && <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />}
                    {item.label}
                  </button>
                </li>
              );
            })}
          </ol>

          {repairError && (
            <div
              role="alert"
              aria-live="assertive"
              data-testid="flow-repair-error"
              className="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300"
            >
              {repairError}
            </div>
          )}

          {step === 'details' && (
            <section className="space-y-4" data-testid="flow-step-details">
              <div className="flex items-start gap-4">
                <CatalogAssetIcon assetId={entry.icon} className="h-14 w-14" iconClassName="h-6 w-6" />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-lg font-bold text-gray-900 dark:text-white">
                      {title}
                    </h3>
                    <span
                      data-testid="flow-state-badge"
                      className="inline-flex items-center rounded-full border border-gray-200 px-2 py-0.5 text-xs font-medium text-gray-700 dark:border-dark-border dark:text-gray-200"
                    >
                      {stateLabel(entryStatus.state, t)}
                    </span>
                    {entry.version && (
                      <span className="text-xs text-muted-fg">
                        {t('integrationCatalog.flow.versionLine', 'Version {{version}}', {
                          version: entry.version,
                        })}
                      </span>
                    )}
                  </div>
                  {summary && (
                    <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">{summary}</p>
                  )}
                </div>
              </div>

              {description && (
                <p className="whitespace-pre-line text-sm text-gray-600 dark:text-gray-300">
                  {description}
                </p>
              )}
              {changelog && (
                <div className="rounded-xl border border-gray-100 p-3 text-xs text-gray-600 dark:border-dark-border dark:text-gray-300">
                  <p className="font-semibold text-gray-700 dark:text-gray-200">
                    {t('integrationCatalog.flow.changelogTitle', 'What changed')}
                  </p>
                  <p className="mt-1 whitespace-pre-line">{changelog}</p>
                </div>
              )}

              {entry.catalogMismatch && (
                <div
                  role="status"
                  data-testid="catalog-mismatch-notice"
                  className="flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200"
                >
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                  <span>
                    {t(
                      'integrationCatalog.catalog.mismatchNotice',
                      'Catalog details did not match the bundled integration; using the bundled version.',
                    )}
                  </span>
                </div>
              )}

              {entryStatus.updateAvailable && (
                <div
                  role="status"
                  data-testid="t1-update-notice"
                  className="rounded-xl border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-800 dark:border-blue-900/40 dark:bg-blue-900/20 dark:text-blue-200"
                >
                  <p className="font-medium">
                    {t(
                      'integrationCatalog.status.updateAvailable',
                      'Newer version in the catalog — requires a core upgrade.',
                    )}
                  </p>
                  <p className="mt-0.5 text-xs">
                    {t(
                      'integrationCatalog.catalog.updateNoticeHint',
                      'Bundled integrations update with a core upgrade. There is no in-place update.',
                    )}
                  </p>
                </div>
              )}

              {(entryStatus.revoked || entryStatus.incompatible || entryStatus.planned) && (
                <div
                  role="alert"
                  data-testid="flow-unavailable-notice"
                  className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-200"
                >
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                  <span>
                    {entryStatus.revoked || entryStatus.incompatible
                      ? reasonMessage(reasonKey, t)
                      : t(
                          'integrationCatalog.status.planned',
                          'Planned',
                        )}
                  </span>
                </div>
              )}

              <div className="grid gap-4 sm:grid-cols-2">
                <div>
                  <h4 className="flex items-center gap-1.5 text-sm font-semibold text-gray-900 dark:text-white">
                    <ShieldCheck className="h-4 w-4 text-blue-600 dark:text-blue-400" aria-hidden="true" />
                    {t('integrationCatalog.flow.capabilitiesTitle', 'What this integration can access')}
                  </h4>
                  {capabilities.length === 0 ? (
                    <p className="mt-1 text-xs text-muted-fg">
                      {t('integrationCatalog.flow.noCapabilities', 'This integration declares no extra access.')}
                    </p>
                  ) : (
                    <ul className="mt-2 space-y-1.5">
                      {capabilities.map((capability) => (
                        <li key={capability} className="text-xs text-gray-600 dark:text-gray-300">
                          <span className="font-medium text-gray-800 dark:text-gray-100">
                            {capabilityLabel(capability, t)}
                          </span>
                          {' — '}
                          {capabilityDescription(capability, t)}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <div>
                  <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
                    {t('integrationCatalog.flow.dataClassesTitle', 'Health data it handles')}
                  </h4>
                  {dataClasses.length === 0 ? (
                    <p className="mt-1 text-xs text-muted-fg">
                      {t('integrationCatalog.flow.noDataClasses', 'No health record types are declared.')}
                    </p>
                  ) : (
                    <ul className="mt-2 flex flex-wrap gap-1.5">
                      {dataClasses.map((dataClass) => (
                        <li
                          key={dataClass}
                          className="rounded-full border border-gray-200 px-2 py-0.5 text-xs text-gray-600 dark:border-dark-border dark:text-gray-300"
                        >
                          {dataClassLabel(dataClass, t)}
                        </li>
                      ))}
                    </ul>
                  )}
                  {links.length > 0 && (
                    <ul className="mt-3 space-y-1">
                      {links.map(({ link, href }) => {
                        const label = ownLookup(LINK_LABEL_KEY, link.kind);
                        return (
                          <li key={href}>
                            <a
                              href={href}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 text-xs font-medium text-blue-600 hover:underline dark:text-blue-400"
                            >
                              <ExternalLink className="h-3 w-3" aria-hidden="true" />
                              {label ? t(label.key, label.fallback) : link.kind}
                            </a>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                  {hasDocs && (
                    <div className="mt-3">
                      <Button variant="outline" size="sm" onClick={() => setDocsOpen(true)}>
                        {t('integrationCatalog.flow.documentation', 'Documentation')}
                      </Button>
                    </div>
                  )}
                </div>
              </div>

              {entryStatus.installed && !repair && (
                <p
                  role="status"
                  data-testid="flow-installed-hint"
                  className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200"
                >
                  {t(
                    'integrationCatalog.flow.alreadyInstalledHint',
                    'This integration is already installed. Manage the existing instance from Your Integrations.',
                  )}
                </p>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-100 pt-4 dark:border-dark-border">
                <Button variant="ghost" size="sm" onClick={onClose}>
                  {t('integrationCatalog.flow.cancel', 'Cancel')}
                </Button>
                <Button
                  onClick={() => moveToStep('permissions')}
                  disabled={!canInstall || (entryStatus.installed && !repair) || repairing}
                  data-testid="flow-details-continue"
                >
                  {t('integrationCatalog.flow.detailsContinue', 'Continue to permissions')}
                </Button>
              </div>
            </section>
          )}

          {step === 'permissions' && (repair || !entryStatus.installed) && (
            <div data-testid="flow-step-permissions">
              {repairing && (
                <p
                  role="status"
                  className="mb-2 text-sm text-muted-fg"
                  data-testid="flow-repairing"
                >
                  {t('integrationCatalog.list.resuming', 'Resuming…')}
                </p>
              )}
              <ConsentPermissionsStep
                domain={domain}
                missingCapabilities={missing}
                initialPayload={missing.length > 0 ? null : consentPayload}
                busy={repairing}
                onBack={repair ? onClose : () => moveToStep('details')}
                onCompleted={(payload) => {
                  setConsentPayload(payload);
                  setMissing([]);
                  if (entryStatus.installed && !repair) {
                    moveToStep('details');
                    return;
                  }
                  if (repair) {
                    if (repairInFlightRef.current) return;
                    repairInFlightRef.current = true;
                    setRepairing(true);
                    setRepairError(null);
                    void (async () => {
                      try {
                        await integrationService.resumeIntegration(
                          repair.instanceId,
                          repair.patientId,
                        );
                        onChanged?.();
                        moveToStep('done');
                      } catch (err) {
                        const info = errorDetailOf(err);
                        setRepairError(
                          info.code || info.reasonKey
                            ? reasonMessage(info.reasonKey ?? info.code, t)
                            : info.message ||
                                t(
                                  'integrationCatalog.flow.repairError',
                                  'Could not enable the integration.',
                                ),
                        );
                      } finally {
                        repairInFlightRef.current = false;
                        setRepairing(false);
                      }
                    })();
                    return;
                  }
                  moveToStep('configure');
                }}
              />
            </div>
          )}

          {step === 'configure' && (repair || !entryStatus.installed) && (
            <section className="space-y-4" data-testid="flow-step-configure">
              <h3 className="text-base font-semibold text-gray-900 dark:text-white">
                {t('integrationCatalog.flow.configureTitle', 'Configure {{name}}', { name: title })}
              </h3>
              <ConfigFlowModal
                domain={domain}
                embedded
                cancelLabel={t('integrationCatalog.flow.back', 'Back')}
                onClose={() => moveToStep('details')}
                onBack={() => moveToStep('permissions')}
                onSuccess={() => {
                  onChanged?.();
                  moveToStep('done');
                }}
                onConsentRequired={(missingCaps) => {
                  setMissing(missingCaps);
                  setConsentPayload(null);
                  moveToStep('permissions');
                }}
              />
            </section>
          )}

          {step === 'done' && (
            <section
              data-testid="flow-step-done"
              role="status"
              aria-live="polite"
              className="space-y-4 py-4 text-center"
            >
              <CheckCircle2 className="mx-auto h-10 w-10 text-emerald-700 dark:text-emerald-400" aria-hidden="true" />
              <h3 className="text-lg font-bold text-gray-900 dark:text-white">
                {repair
                  ? t('integrationCatalog.flow.repairDoneTitle', '{{name}} is enabled', { name: title })
                  : t('integrationCatalog.flow.doneTitle', '{{name}} is configured', { name: title })}
              </h3>
              <p className="text-sm text-muted-fg">
                {repair
                  ? t(
                      'integrationCatalog.flow.repairDoneHint',
                      'The existing instance was resumed. You can pause or remove it from Your Integrations.',
                    )
                  : t(
                      'integrationCatalog.flow.doneHint',
                      'You can pause, reconfigure or remove it from the integrations list.',
                    )}
              </p>
              <Button
                onClick={() => {
                  onChanged?.();
                  onClose();
                }}
                data-testid="flow-done-close"
              >
                {t('integrationCatalog.flow.doneClose', 'Done')}
              </Button>
            </section>
          )}
        </div>
      </Modal>
      {docsOpen && <IntegrationDocsDialog domain={domain} onClose={() => setDocsOpen(false)} />}
    </>
  );
};

export default CatalogInstallFlow;
