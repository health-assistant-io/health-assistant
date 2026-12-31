import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Activity, AlertTriangle, RefreshCw } from 'lucide-react';
import { Button } from '../ui/Button';
import { integrationService, type IntegrationDiagnostics as DiagnosticsPayload } from '../../services/integrationService';
import { formatTimestamp } from '../../lib/dateFormats';
import {
  circuitStateLabel,
  errorClassLabel,
  errorDetailOf,
  instanceStatusLabel,
  makeTranslate,
  reasonMessage,
  runStatusLabel,
} from './catalogCopy';

interface Props {
  integrationId: string;
  patientId: string;
  onSyncNow?: () => void;
  syncing?: boolean;
}

function formatDateValue(value: string | null | undefined): string {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return '—';
  return formatTimestamp(parsed);
}

const IntegrationDiagnostics: React.FC<Props> = ({
  integrationId,
  patientId,
  onSyncNow,
  syncing = false,
}) => {
  const { t: rawT } = useTranslation();
  const t = makeTranslate(rawT);
  const [data, setData] = useState<DiagnosticsPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    integrationService
      .getDiagnostics(integrationId, patientId)
      .then((payload) => {
        if (cancelled) return;
        setData(payload && typeof payload === 'object' ? payload : {});
      })
      .catch((err) => {
        if (cancelled) return;
        const info = errorDetailOf(err);
        setError(
          info.code || info.reasonKey
            ? reasonMessage(info.reasonKey ?? info.code, t)
            : info.message ||
                t('integrationCatalog.diagnostics.error', 'Could not load diagnostics.'),
        );
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [integrationId, patientId, reloadKey]);

  const lastRun = data?.lastRun ?? null;
  const backoff = data?.backoff;
  const rateLimit = data?.rateLimit;
  const circuit = data?.circuit;
  const streams = Array.isArray(data?.streams) ? data.streams : [];
  const errorClassText = errorClassLabel(data?.errorClass, t);
  const circuitStateText = circuit ? circuitStateLabel(circuit.state, t) : null;
  const numOrDash = (value: unknown) => (typeof value === 'number' ? String(value) : '—');

  return (
    <section
      aria-labelledby="integration-diagnostics-heading"
      data-testid="integration-diagnostics"
      className="min-w-0 max-w-full rounded-4xl border border-gray-100 bg-white p-4 shadow-xs dark:border-dark-border dark:bg-dark-surface sm:p-6 lg:p-8"
    >
      <div className="mb-4 flex min-w-0 flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3
            id="integration-diagnostics-heading"
            className="flex min-w-0 items-center break-words text-lg font-bold text-gray-900 dark:text-dark-text"
          >
            <Activity className="mr-2 h-5 w-5 shrink-0 text-blue-600" aria-hidden="true" />
            {t('integrationCatalog.diagnostics.title', 'Diagnostics')}
          </h3>
          <p className="mt-1 text-xs text-muted-fg break-words">
            {t(
              'integrationCatalog.diagnostics.subtitle',
              'Derived from existing sync logs and sync state.',
            )}
          </p>
        </div>
        <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
          {onSyncNow && (
            <Button
              variant="outline"
              size="sm"
              onClick={onSyncNow}
              disabled={syncing}
            >
              <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${syncing ? 'animate-spin' : ''}`} aria-hidden="true" />
              {t('integrationCatalog.diagnostics.syncNow', 'Sync now')}
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={() => setReloadKey((n) => n + 1)}
            disabled={loading}
            data-testid="diagnostics-refresh"
          >
            <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            {t('integrationCatalog.diagnostics.refresh', 'Refresh')}
          </Button>
        </div>
      </div>

      {loading ? (
        <div
          role="status"
          aria-live="polite"
          className="py-6 text-center text-sm text-muted-fg"
        >
          {t('integrationCatalog.diagnostics.loading', 'Loading diagnostics…')}
        </div>
      ) : error ? (
        <div
          role="alert"
          aria-live="assertive"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300"
        >
          <span className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            {error}
          </span>
          <Button variant="outline" size="sm" onClick={() => setReloadKey((n) => n + 1)}>
            {t('integrationCatalog.diagnostics.retry', 'Try again')}
          </Button>
        </div>
      ) : !data ? (
        <p className="text-sm text-muted-fg">
          {t('integrationCatalog.diagnostics.empty', 'No diagnostics recorded yet.')}
        </p>
      ) : (
        <div className="space-y-5">
          <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4 min-w-0" data-testid="diagnostics-summary">
            <div className="min-w-0 rounded-xl border border-gray-100 bg-gray-50 p-3 dark:border-dark-border dark:bg-dark-bg">
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted-fg">
                {t('integrationCatalog.diagnostics.status', 'Status')}
              </dt>
              <dd className="mt-1 break-words text-sm font-semibold text-gray-900 dark:text-dark-text" data-testid="diagnostics-status">
                {data.status ? instanceStatusLabel(data.status, t) : '—'}
              </dd>
            </div>
            <div className="min-w-0 rounded-xl border border-gray-100 bg-gray-50 p-3 dark:border-dark-border dark:bg-dark-bg">
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted-fg">
                {t('integrationCatalog.diagnostics.requestCount', 'Recorded sync runs')}
              </dt>
              <dd className="mt-1 break-words text-sm font-semibold text-gray-900 dark:text-dark-text" data-testid="diagnostics-request-count">
                {typeof data.requestCount === 'number' ? data.requestCount : 0}
              </dd>
            </div>
            <div className="min-w-0 rounded-xl border border-gray-100 bg-gray-50 p-3 dark:border-dark-border dark:bg-dark-bg">
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted-fg">
                {t('integrationCatalog.diagnostics.lastAttempt', 'Last attempt')}
              </dt>
              <dd className="mt-1 break-words text-sm font-semibold text-gray-900 dark:text-dark-text" data-testid="diagnostics-last-attempt">
                {formatDateValue(data.lastAttemptAt)}
              </dd>
            </div>
            <div className="min-w-0 rounded-xl border border-gray-100 bg-gray-50 p-3 dark:border-dark-border dark:bg-dark-bg">
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted-fg">
                {t('integrationCatalog.diagnostics.errorClass', 'Error class')}
              </dt>
              <dd className="mt-1 break-words text-sm font-semibold text-gray-900 dark:text-dark-text" data-testid="diagnostics-error-class">
                {errorClassText || '—'}
              </dd>
            </div>
          </dl>

          <div
            className="min-w-0 rounded-xl border border-gray-100 p-4 dark:border-dark-border"
            data-testid="diagnostics-last-run"
          >
            <h4 className="text-sm font-semibold text-gray-900 dark:text-dark-text">
              {t('integrationCatalog.diagnostics.lastRun', 'Last run')}
            </h4>
            {lastRun ? (
              <dl className="mt-2 grid grid-cols-1 gap-x-4 gap-y-2 text-xs sm:grid-cols-2 lg:grid-cols-4 min-w-0">
                <div>
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.runStatus', 'Run status')}
                  </dt>
                  <dd className="font-medium text-gray-900 dark:text-dark-text" data-testid="diagnostics-run-status">
                    {lastRun.status ? runStatusLabel(lastRun.status, t) : '—'}
                  </dd>
                </div>
                <div>
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.runStarted', 'Started')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {formatDateValue(lastRun.startedAt)}
                  </dd>
                </div>
                <div>
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.runCompleted', 'Completed')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {formatDateValue(lastRun.completedAt)}
                  </dd>
                </div>
                <div>
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.recordsSynced', 'Records synced')}
                  </dt>
                  <dd className="font-medium text-gray-900 dark:text-dark-text" data-testid="diagnostics-records-synced">
                    {numOrDash(lastRun.recordsSynced)}
                  </dd>
                </div>
                <div>
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.errorClass', 'Error class')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {errorClassLabel(lastRun.errorClass, t) || '—'}
                  </dd>
                </div>
              </dl>
            ) : (
              <p className="mt-1 text-xs text-muted-fg">
                {t('integrationCatalog.diagnostics.neverRun', 'No sync runs recorded yet.')}
              </p>
            )}
          </div>

          <div className="grid gap-4 md:grid-cols-3 min-w-0">
            <div
              className="min-w-0 rounded-xl border border-gray-100 p-4 dark:border-dark-border"
              data-testid="diagnostics-backoff"
            >
              <h4 className="text-sm font-semibold text-gray-900 dark:text-dark-text">
                {t('integrationCatalog.diagnostics.backoffTitle', 'Backoff')}
              </h4>
              {!backoff ? (
                <p className="mt-2 text-xs text-muted-fg" data-testid="diagnostics-backoff-missing">
                  {t('integrationCatalog.diagnostics.notReported', 'Not reported')}
                </p>
              ) : (
              <dl className="mt-2 space-y-1 text-xs">
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.backoffState', 'Retry state')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {typeof backoff.active === 'boolean'
                      ? backoff.active
                        ? t('integrationCatalog.diagnostics.backoffActive', 'Retry scheduled')
                        : t('integrationCatalog.diagnostics.backoffInactive', 'No retry scheduled')
                      : '—'}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.nextRetryAt', 'Next retry')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {formatDateValue(backoff.nextRetryAt)}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.consecutiveFailures', 'Consecutive failures')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {numOrDash(backoff.consecutiveFailures)}
                  </dd>
                </div>
              </dl>
              )}
            </div>

            <div
              className="min-w-0 rounded-xl border border-gray-100 p-4 dark:border-dark-border"
              data-testid="diagnostics-rate-limit"
            >
              <h4 className="text-sm font-semibold text-gray-900 dark:text-dark-text">
                {t('integrationCatalog.diagnostics.rateLimitTitle', 'Rate limit')}
              </h4>
              {!rateLimit ? (
                <p className="mt-2 text-xs text-muted-fg" data-testid="diagnostics-rate-limit-missing">
                  {t('integrationCatalog.diagnostics.notReported', 'Not reported')}
                </p>
              ) : (
              <dl className="mt-2 space-y-1 text-xs">
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.rateLimitState', 'Limit state')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {typeof rateLimit.limited === 'boolean'
                      ? rateLimit.limited
                        ? t('integrationCatalog.diagnostics.rateLimitLimited', 'Rate-limited')
                        : t('integrationCatalog.diagnostics.rateLimitClear', 'Not rate-limited')
                      : '—'}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.nextRetryAt', 'Next retry')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {formatDateValue(rateLimit.nextRetryAt)}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.retryAfterSeconds', 'Retry after (seconds)')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {numOrDash(rateLimit.retryAfterSeconds)}
                  </dd>
                </div>
              </dl>
              )}
            </div>

            <div
              className="min-w-0 rounded-xl border border-gray-100 p-4 dark:border-dark-border"
              data-testid="diagnostics-circuit"
            >
              <h4 className="text-sm font-semibold text-gray-900 dark:text-dark-text">
                {t('integrationCatalog.diagnostics.circuitTitle', 'Circuit breaker')}
              </h4>
              {!circuit ? (
                <p className="mt-2 text-xs text-muted-fg" data-testid="diagnostics-circuit-missing">
                  {t('integrationCatalog.diagnostics.notReported', 'Not reported')}
                </p>
              ) : (
              <dl className="mt-2 space-y-1 text-xs">
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.circuitState', 'State')}
                  </dt>
                  <dd className="font-medium text-gray-900 dark:text-dark-text" data-testid="diagnostics-circuit-state">
                    {circuitStateText || '—'}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.consecutiveFailures', 'Consecutive failures')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {numOrDash(circuit.consecutive_failures)}
                    {' / '}
                    {numOrDash(circuit.threshold)}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.circuitCooldown', 'Open cooldown (seconds)')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {numOrDash(circuit.cooldown_seconds)}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.circuitOpenUntil', 'Open until')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {formatDateValue(circuit.open_until)}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.circuitRetryAfter', 'Retry after (seconds)')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {numOrDash(circuit.retry_after_seconds)}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.circuitProbeInterval', 'Manual probe interval (seconds)')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {numOrDash(circuit.manual_probe_interval_seconds)}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.circuitLastError', 'Last error class')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {errorClassLabel(circuit.last_error_class, t) || '—'}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="min-w-0 break-words text-muted-fg">
                    {t('integrationCatalog.diagnostics.circuitLastSuccessAt', 'Last success at')}
                  </dt>
                  <dd className="min-w-0 break-words text-right font-medium text-gray-900 dark:text-dark-text">
                    {formatDateValue(circuit.last_success_at)}
                  </dd>
                </div>
              </dl>
              )}
            </div>
          </div>

          <div
            className="min-w-0 rounded-xl border border-gray-100 p-4 dark:border-dark-border"
            data-testid="diagnostics-streams"
          >
            <h4 className="text-sm font-semibold text-gray-900 dark:text-dark-text">
              {t('integrationCatalog.diagnostics.streamsTitle', 'Streams')}
            </h4>
            {streams.length === 0 ? (
              <p className="mt-1 text-xs text-muted-fg">
                {t('integrationCatalog.diagnostics.streamsEmpty', 'No stream state recorded yet.')}
              </p>
            ) : (
              <ul className="mt-2 space-y-2">
                {streams.map((stream, index) => (
                  <li
                    key={`${stream.stream ?? 'stream'}-${stream.cursor_key ?? index}`}
                    className="rounded-lg border border-gray-100 p-3 text-xs dark:border-dark-border"
                    data-testid={`diagnostics-stream-${index}`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-gray-900 dark:text-dark-text">
                        {stream.stream || t('integrationCatalog.diagnostics.streamUnknown', 'Stream')}
                      </span>
                      <span className="inline-flex rounded-full border border-gray-200 px-2 py-0.5 dark:border-dark-border" data-testid="diagnostics-stream-circuit-state">
                        {stream.circuit_state ? circuitStateLabel(stream.circuit_state, t) : '—'}
                      </span>
                    </div>
                    <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-4">
                      <div>
                        <dt className="min-w-0 break-words text-muted-fg">
                          {t('integrationCatalog.diagnostics.streamLastSuccess', 'Last success')}
                        </dt>
                        <dd>{formatDateValue(stream.last_success_at)}</dd>
                      </div>
                      <div>
                        <dt className="min-w-0 break-words text-muted-fg">
                          {t('integrationCatalog.diagnostics.streamLastError', 'Last error')}
                        </dt>
                        <dd>{errorClassLabel(stream.last_error_class, t) || '—'}</dd>
                      </div>
                      <div>
                        <dt className="min-w-0 break-words text-muted-fg">
                          {t('integrationCatalog.diagnostics.streamFailures', 'Failures')}
                        </dt>
                        <dd data-testid="diagnostics-stream-failures">{numOrDash(stream.consecutive_failures)}</dd>
                      </div>
                      <div>
                        <dt className="min-w-0 break-words text-muted-fg">
                          {t('integrationCatalog.diagnostics.streamNextRetry', 'Next retry')}
                        </dt>
                        <dd>{formatDateValue(stream.next_retry_at)}</dd>
                      </div>
                    </dl>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </section>
  );
};

export default IntegrationDiagnostics;
