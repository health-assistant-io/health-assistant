import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, ArrowLeft, Check, ShieldCheck } from 'lucide-react';
import { Button } from '../ui/Button';
import { integrationService, type ConsentPayload } from '../../services/integrationService';
import {
  capabilityDescription,
  capabilityLabel,
  dataClassLabel,
  errorDetailOf,
  makeTranslate,
  reasonMessage,
} from './catalogCopy';

interface Props {
  domain: string;
  missingCapabilities?: string[];
  initialPayload?: ConsentPayload | null;
  busy?: boolean;
  onBack?: () => void;
  onCompleted: (payload: ConsentPayload) => void;
}

type Decision = 'granted' | 'denied';

const EMPTY_CAPABILITIES: string[] = [];

/**
 * Permissions step of the official install flow (ADR-0089 §3/§6): the
 * capability list and echo come from the bundled manifest via GET consent;
 * host copy is keyed by bundled capability ids, never catalog display text.
 */
const ConsentPermissionsStep: React.FC<Props> = ({
  domain,
  missingCapabilities = EMPTY_CAPABILITIES,
  initialPayload = null,
  busy = false,
  onBack,
  onCompleted,
}) => {
  const { t: rawT } = useTranslation();
  const t = makeTranslate(rawT);
  const [payload, setPayload] = useState<ConsentPayload | null>(initialPayload);
  const [loading, setLoading] = useState(!initialPayload);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const applyPayload = useCallback((data: ConsentPayload) => {
    setPayload(data);
    const capabilities = Array.isArray(data.capabilities) ? data.capabilities : [];
    const current = data.decisions && typeof data.decisions === 'object' ? data.decisions : {};
    const next: Record<string, Decision> = {};
    for (const capability of capabilities) {
      next[capability] = current[capability] === 'denied' ? 'denied' : 'granted';
    }
    setDecisions(next);
  }, []);

  useEffect(() => {
    if (initialPayload && reloadKey === 0) {
      applyPayload(initialPayload);
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setLoadError(null);
    integrationService
      .getConsent(domain)
      .then((data) => {
        if (cancelled) return;
        applyPayload(data && typeof data === 'object' ? data : {});
      })
      .catch((err) => {
        if (cancelled) return;
        const info = errorDetailOf(err);
        setLoadError(
          info.code || info.reasonKey
            ? reasonMessage(info.reasonKey ?? info.code, t)
            : t('integrationCatalog.flow.permissionsError', 'Could not load permissions.'),
        );
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [domain, initialPayload, reloadKey]);

  const capabilities = useMemo(
    () =>
      (Array.isArray(payload?.capabilities) ? payload.capabilities : []).filter(
        (capability): capability is string => typeof capability === 'string' && capability.length > 0,
      ),
    [payload],
  );
  const dataClasses = useMemo(
    () =>
      (Array.isArray(payload?.dataClasses) ? payload.dataClasses : []).filter(
        (item): item is string => typeof item === 'string' && item.length > 0,
      ),
    [payload],
  );
  const missingSet = useMemo(() => new Set(missingCapabilities), [missingCapabilities]);
  const existingDecisions = payload?.decisions ?? {};
  const undecided = missingSet.size > 0;

  const toggle = (capability: string, next: boolean) => {
    const value: Decision = next ? 'granted' : 'denied';
    setDecisions((prev) => ({ ...prev, [capability]: value }));
    setStatusMessage(null);
    setSaveError(null);
  };

  const allGranted = capabilities.every((capability) => decisions[capability] !== 'denied');
  const isBusy = saving || busy;

  const save = async () => {
    if (!payload || isBusy) return;
    const echo = payload.echo;
    if (!echo) {
      setSaveError(t('integrationCatalog.flow.missingEcho', 'The permission echo is missing. Reload permissions.'));
      return;
    }
    const nextDecisions: Record<string, Decision> = {};
    for (const capability of capabilities) {
      nextDecisions[capability] = decisions[capability] === 'denied' ? 'denied' : 'granted';
    }
    setSaving(true);
    setSaveError(null);
    setStatusMessage(null);
    try {
      const response = await integrationService.recordConsent(domain, {
        decisions: nextDecisions,
        echo,
      });
      const baseResponse =
        response && typeof response === 'object' ? response : {};
      const merged: ConsentPayload = {
        ...payload,
        ...baseResponse,
        decisions: baseResponse.decisions ?? nextDecisions,
        echo: baseResponse.echo ?? echo,
      };
      applyPayload(merged);
      if (!allGranted) {
        setStatusMessage(t('integrationCatalog.flow.permissionsSaved', 'Permissions saved.'));
        setSaveError(
          t(
            'integrationCatalog.flow.permissionsDeniedWarning',
            'Some permissions are denied. Grant every required permission to enable this integration.',
          ),
        );
        return;
      }
      setStatusMessage(t('integrationCatalog.flow.permissionsSaved', 'Permissions saved.'));
      onCompleted({ ...merged, echo: merged.echo ?? echo });
    } catch (err) {
      const info = errorDetailOf(err);
      setSaveError(
        info.code || info.reasonKey
          ? reasonMessage(info.reasonKey ?? info.code, t)
          : info.message ||
              t('integrationCatalog.flow.permissionsSaveError', 'Could not save permissions.'),
      );
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div data-testid="consent-permissions-step" role="status" aria-live="polite" className="py-8 text-center text-sm text-gray-500 dark:text-gray-400">
        {t('integrationCatalog.flow.permissionsLoading', 'Loading permissions…')}
      </div>
    );
  }

  if (loadError) {
    return (
      <div data-testid="consent-permissions-step" className="space-y-4">
        <div role="alert" aria-live="assertive" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300">
          {loadError}
        </div>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onClick={() => setReloadKey((n) => n + 1)}>
            {t('integrationCatalog.catalog.retry', 'Try again')}
          </Button>
          {onBack && (
            <Button variant="ghost" size="sm" onClick={onBack}>
              <ArrowLeft className="mr-1 h-4 w-4" aria-hidden="true" />
              {t('integrationCatalog.flow.back', 'Back')}
            </Button>
          )}
        </div>
      </div>
    );
  }

  return (
    <section data-testid="consent-permissions-step" className="space-y-4" aria-labelledby="consent-permissions-heading">
      <div>
        <h3 id="consent-permissions-heading" className="text-base font-semibold text-gray-900 dark:text-white">
          {t('integrationCatalog.flow.permissionsTitle', 'Permissions')}
        </h3>
        <p className="mt-1 text-sm text-gray-500 dark:text-gray-400">
          {t(
            'integrationCatalog.flow.permissionsIntro',
            'Permissions come from the bundled integration definition, never from catalog display text.',
          )}
        </p>
        <p className="mt-1 text-xs text-gray-500 dark:text-gray-400" data-testid="consent-version-line">
          {payload?.version
            ? t('integrationCatalog.flow.versionLine', 'Version {{version}}', { version: payload.version })
            : null}
          {payload?.version && (payload?.manifestDigest || payload?.echo?.digest) ? ' · ' : null}
          {(payload?.manifestDigest || payload?.echo?.digest)
            ? t('integrationCatalog.flow.digestLine', 'Content digest {{digest}}', {
                digest: String(payload?.manifestDigest || payload?.echo?.digest || '').slice(0, 12),
              })
            : null}
        </p>
      </div>

      {undecided && (
        <div
          role="alert"
          aria-live="assertive"
          data-testid="missing-capabilities-alert"
          className="flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>
            {t(
              'integrationCatalog.flow.missingHighlight',
              'These permissions are still required: {{capabilities}}',
              {
                capabilities: missingCapabilities
                  .map((capability) => capabilityLabel(capability, t))
                  .join(', '),
              },
            )}
          </span>
        </div>
      )}

      <div className="rounded-xl border border-gray-200 dark:border-dark-border">
        <div className="flex items-center gap-2 border-b border-gray-200 px-4 py-3 dark:border-dark-border">
          <ShieldCheck className="h-4 w-4 text-blue-600 dark:text-blue-400" aria-hidden="true" />
          <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
            {t('integrationCatalog.flow.capabilitiesTitle', 'What this integration can access')}
          </h4>
        </div>
        {capabilities.length === 0 ? (
          <p className="px-4 py-4 text-sm text-gray-500 dark:text-gray-400">
            {t('integrationCatalog.flow.noCapabilities', 'This integration declares no extra access.')}
          </p>
        ) : (
          <ul className="divide-y divide-gray-100 dark:divide-dark-border" data-testid="consent-capability-list">
            {capabilities.map((capability) => {
              const label = capabilityLabel(capability, t);
              const description = capabilityDescription(capability, t);
              const granted = decisions[capability] !== 'denied';
              const highlighted = missingSet.has(capability);
              const kept = existingDecisions[capability] === 'granted';
              const deniedBefore = existingDecisions[capability] === 'denied';
              return (
                <li
                  key={capability}
                  data-testid={`permission-row-${capability}`}
                  data-highlighted={highlighted ? 'true' : 'false'}
                  className={`flex items-start justify-between gap-4 px-4 py-3 ${
                    highlighted ? 'bg-amber-50/70 dark:bg-amber-900/10' : ''
                  }`}
                >
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-gray-900 dark:text-white">{label}</p>
                    <p className="mt-0.5 text-xs text-gray-500 dark:text-gray-400">{description}</p>
                    <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px]">
                      <span
                        data-testid={`permission-decision-${capability}`}
                        className={`inline-flex items-center rounded-full px-2 py-0.5 font-medium ${
                          granted
                            ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300'
                            : 'bg-red-50 text-red-700 dark:bg-red-900/30 dark:text-red-300'
                        }`}
                      >
                        {granted
                          ? t('integrationCatalog.flow.permissionGranted', 'Allowed')
                          : t('integrationCatalog.flow.permissionDenied', 'Denied')}
                      </span>
                      {kept && (
                        <span className="text-gray-500 dark:text-gray-400">
                          {t(
                            'integrationCatalog.flow.permissionKept',
                            'Carried over from a previous grant',
                          )}
                        </span>
                      )}
                      {deniedBefore && (
                        <span className="text-red-600 dark:text-red-400">
                          {t('integrationCatalog.flow.permissionPreviouslyDenied', 'Previously denied')}
                        </span>
                      )}
                      {highlighted && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 font-semibold text-amber-900 dark:bg-amber-900/40 dark:text-amber-200">
                          <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                          {t('integrationCatalog.flow.permissionRequired', 'Required')}
                        </span>
                      )}
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={granted}
                    aria-label={t('integrationCatalog.flow.permissionSwitch', 'Allow: {{name}}', {
                      name: label,
                    })}
                    disabled={isBusy}
                    onClick={() => toggle(capability, !granted)}
                    data-testid={`permission-switch-${capability}`}
                    className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:opacity-50 ${
                      granted ? 'bg-blue-600' : 'bg-gray-300 dark:bg-gray-600'
                    }`}
                  >
                    <span
                      aria-hidden="true"
                      className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${
                        granted ? 'translate-x-5' : 'translate-x-0.5'
                      }`}
                    />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {dataClasses.length > 0 && (
        <div data-testid="consent-data-classes">
          <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
            {t('integrationCatalog.flow.dataClassesTitle', 'Health data it handles')}
          </h4>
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
        </div>
      )}

      {saveError && (
        <div
          role="alert"
          aria-live="assertive"
          data-testid="consent-save-error"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300"
        >
          {saveError}
        </div>
      )}
      <div aria-live="polite" className="min-h-0 text-sm text-emerald-700 dark:text-emerald-300" data-testid="consent-status">
        {statusMessage}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-100 pt-4 dark:border-dark-border">
        <div>
          {onBack && (
            <Button variant="ghost" size="sm" onClick={onBack} disabled={isBusy}>
              <ArrowLeft className="mr-1 h-4 w-4" aria-hidden="true" />
              {t('integrationCatalog.flow.back', 'Back')}
            </Button>
          )}
        </div>
        <Button onClick={() => void save()} disabled={isBusy || !payload} data-testid="consent-save">
          {saving
            ? t('integrationCatalog.flow.permissionsSaving', 'Saving permissions…')
            : t('integrationCatalog.flow.permissionsSave', 'Save permissions and continue')}
          {!saving && <Check className="ml-1.5 h-4 w-4" aria-hidden="true" />}
        </Button>
      </div>
    </section>
  );
};

export default ConsentPermissionsStep;
