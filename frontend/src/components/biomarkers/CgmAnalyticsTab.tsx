import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Activity, AlertCircle, Calendar, RefreshCw } from 'lucide-react';

import type { Biomarker } from '../../types/biomarker';
import type {
  CgmAnalyticsResponse,
  CgmBurdenStat,
  CgmMetrics,
  CgmThresholds,
} from '../../services/cgmService';
import { getCgmAnalytics } from '../../services/analyticsService';
import { AgpChart } from './AgpChart';
import {
  cgmErrorInfo,
  formatCgmTimestamp,
  formatGlucose,
  formatNumber,
  formatPercent,
  getBrowserTimeZone,
  type CgmErrorInfo,
} from './cgmFormatters';

interface CgmAnalyticsTabProps {
  biomarker: Biomarker;
  patientId: string;
}

const PERIOD_OPTIONS = [7, 14, 30, 90] as const;
const DEFAULT_PERIOD_DAYS = 14;

interface SummaryCard {
  id: string;
  label: string;
  value: string;
  sub?: string;
  extra?: string;
}

export const CgmAnalyticsTab: React.FC<CgmAnalyticsTabProps> = ({
  biomarker,
  patientId,
}) => {
  const { t } = useTranslation();
  const [days, setDays] = useState<number>(DEFAULT_PERIOD_DAYS);
  const [data, setData] = useState<CgmAnalyticsResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<CgmErrorInfo | null>(null);
  const [retryNonce, setRetryNonce] = useState<number>(0);
  const requestIdRef = useRef(0);
  const timeZone = useMemo(() => getBrowserTimeZone(), []);
  const biomarkerCode = biomarker.code || biomarker.slug || undefined;

  useEffect(() => {
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    let cancelled = false;

    if (!patientId) {
      setLoading(false);
      setData(null);
      setError(null);
      return () => {
        cancelled = true;
      };
    }

    setLoading(true);
    setError(null);
    setData(null);

    getCgmAnalytics({
      patientId,
      days,
      biomarkerCode,
      timezone: timeZone,
    })
      .then(response => {
        if (cancelled || requestId !== requestIdRef.current) return;
        setData(response);
      })
      .catch(err => {
        if (cancelled || requestId !== requestIdRef.current) return;
        setError(cgmErrorInfo(err));
      })
      .finally(() => {
        if (cancelled || requestId !== requestIdRef.current) return;
        setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [patientId, days, biomarkerCode, timeZone, retryNonce]);

  const errorText = useMemo(() => {
    if (!error) return '';
    switch (error.code) {
      case 'cgm_invalid_window':
        return t('biomarkers.cgm.error_invalid_window');
      case 'cgm_invalid_timezone':
        return t('biomarkers.cgm.error_invalid_timezone');
      case 'cgm_invalid_thresholds':
        return t('biomarkers.cgm.error_invalid_thresholds');
      case 'cgm_reading_limit_exceeded':
        return t('biomarkers.cgm.error_reading_limit_exceeded');
      default:
        return t('biomarkers.cgm.error_generic');
    }
  }, [error, t]);

  const renderSummary = (response: CgmAnalyticsResponse, metrics: CgmMetrics) => {
    const thresholds = response.thresholds;
    const cards: SummaryCard[] = [
      {
        id: 'time-in-range',
        label: t('biomarkers.cgm.time_in_range'),
        value: formatPercent(metrics.timeInRange.percent),
        sub: t('biomarkers.cgm.minutes_per_day', {
          minutes: formatNumber(metrics.timeInRange.minutesPerDay, 0),
        }),
        extra: t('biomarkers.cgm.target_range', {
          low: formatNumber(thresholds.low, 0),
          high: formatNumber(thresholds.high, 0),
          unit: response.unit,
        }),
      },
      {
        id: 'below-low',
        label: t('biomarkers.cgm.below_threshold', {
          threshold: formatNumber(thresholds.low, 0),
        }),
        value: formatPercent(metrics.timeBelowRange.low.percent),
        sub: t('biomarkers.cgm.minutes_per_day', {
          minutes: formatNumber(metrics.timeBelowRange.low.minutesPerDay, 0),
        }),
      },
      {
        id: 'below-very-low',
        label: t('biomarkers.cgm.below_threshold', {
          threshold: formatNumber(thresholds.veryLow, 0),
        }),
        value: formatPercent(metrics.timeBelowRange.veryLow.percent),
        sub: t('biomarkers.cgm.minutes_per_day', {
          minutes: formatNumber(metrics.timeBelowRange.veryLow.minutesPerDay, 0),
        }),
      },
      {
        id: 'above-high',
        label: t('biomarkers.cgm.above_threshold', {
          threshold: formatNumber(thresholds.high, 0),
        }),
        value: formatPercent(metrics.timeAboveRange.high.percent),
        sub: t('biomarkers.cgm.minutes_per_day', {
          minutes: formatNumber(metrics.timeAboveRange.high.minutesPerDay, 0),
        }),
      },
      {
        id: 'above-very-high',
        label: t('biomarkers.cgm.above_threshold', {
          threshold: formatNumber(thresholds.veryHigh, 0),
        }),
        value: formatPercent(metrics.timeAboveRange.veryHigh.percent),
        sub: t('biomarkers.cgm.minutes_per_day', {
          minutes: formatNumber(metrics.timeAboveRange.veryHigh.minutesPerDay, 0),
        }),
      },
      {
        id: 'mean-glucose',
        label: t('biomarkers.cgm.mean_glucose'),
        value: formatGlucose(metrics.meanGlucose, response.unit, 0),
      },
      {
        id: 'gmi',
        label: t('biomarkers.cgm.gmi'),
        value: formatPercent(metrics.gmi.percent, 1),
        sub: metrics.gmi.reliable
          ? t('biomarkers.cgm.gmi_reliable', { days: metrics.gmi.days })
          : t('biomarkers.cgm.gmi_unreliable', { days: metrics.gmi.days }),
        extra: t('biomarkers.cgm.gmi_note'),
      },
      {
        id: 'cv',
        label: t('biomarkers.cgm.cv'),
        value: formatPercent(metrics.coefficientOfVariationPercent, 1),
        sub: t('biomarkers.cgm.sd_value', {
          value: formatNumber(metrics.standardDeviation, 1),
          unit: response.unit,
        }),
      },
    ];

    return (
      <section aria-labelledby="cgm-summary-heading">
        <h3
          id="cgm-summary-heading"
          className="text-xs font-black uppercase tracking-widest text-muted-fg dark:text-dark-muted mb-3"
        >
          {t('biomarkers.cgm.summary_heading')}
        </h3>
        <ul className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-4 gap-3">
          {cards.map(card => (
            <li
              key={card.id}
              className="rounded-2xl p-4 bg-gray-50 dark:bg-dark-bg/40 border border-gray-100 dark:border-dark-border"
            >
              <p className="text-[10px] font-black uppercase tracking-widest text-muted-fg dark:text-dark-muted">
                {card.label}
              </p>
              <p className="mt-1 text-lg font-black text-gray-900 dark:text-dark-text">
                {card.value}
              </p>
              {card.sub && (
                <p className="text-[10px] font-semibold text-muted-fg dark:text-dark-muted">
                  {card.sub}
                </p>
              )}
              {card.extra && (
                <p className="mt-1 text-[10px] text-muted-fg dark:text-dark-muted">
                  {card.extra}
                </p>
              )}
            </li>
          ))}
        </ul>
        {metrics.gmi.formula && (
          <p className="mt-2 text-[10px] text-muted-fg dark:text-dark-muted">
            {t('biomarkers.cgm.gmi_formula', { formula: metrics.gmi.formula })}
          </p>
        )}
      </section>
    );
  };

  const renderAgp = (response: CgmAnalyticsResponse) => {
    const agp = response.agp;
    let reasonText = t('biomarkers.cgm.agp_reason_unknown');
    if (agp.reason === 'no_data') reasonText = t('biomarkers.cgm.agp_reason_no_data');
    else if (agp.reason === 'insufficient_days')
      reasonText = t('biomarkers.cgm.agp_reason_insufficient_days');
    else if (agp.reason === 'insufficient_coverage')
      reasonText = t('biomarkers.cgm.agp_reason_insufficient_coverage');

    return (
      <section aria-labelledby="cgm-agp-heading">
        <h3
          id="cgm-agp-heading"
          className="text-xs font-black uppercase tracking-widest text-muted-fg dark:text-dark-muted mb-1"
        >
          {t('biomarkers.cgm.agp_heading')}
        </h3>
        <p className="text-[11px] text-muted-fg dark:text-dark-muted mb-3">
          {t('biomarkers.cgm.agp_desc')}
        </p>
        {agp.available ? (
          <AgpChart
            bins={agp.bins}
            thresholds={response.thresholds}
            unit={response.unit}
          />
        ) : (
          <div
            data-testid="agp-unavailable"
            className="rounded-2xl p-5 bg-gray-50 dark:bg-dark-bg/40 border border-gray-100 dark:border-dark-border"
          >
            <p className="text-sm font-black text-gray-700 dark:text-dark-text">
              {t('biomarkers.cgm.agp_unavailable_title')}
            </p>
            <p className="mt-1 text-xs text-muted-fg dark:text-dark-muted">{reasonText}</p>
            <p className="mt-2 text-[11px] text-muted-fg dark:text-dark-muted">
              {t('biomarkers.cgm.agp_requirement', {
                minDays: agp.minimumDays,
                minCoverage: formatNumber(agp.minimumCoveragePercent, 0),
                days: agp.daysWithData,
                coverage: formatNumber(agp.coveragePercent, 1),
              })}
            </p>
          </div>
        )}
      </section>
    );
  };

  const renderBurden = (response: CgmAnalyticsResponse, metrics: CgmMetrics) => {
    const thresholds: CgmThresholds = response.thresholds;
    const rows: Array<{ id: string; label: string; stat: CgmBurdenStat }> = [
      {
        id: 'below-very-low',
        label: t('biomarkers.cgm.below_threshold', {
          threshold: formatNumber(thresholds.veryLow, 0),
        }),
        stat: metrics.burden.hypo.below54,
      },
      {
        id: 'below-low',
        label: t('biomarkers.cgm.below_threshold', {
          threshold: formatNumber(thresholds.low, 0),
        }),
        stat: metrics.burden.hypo.below70,
      },
      {
        id: 'above-high',
        label: t('biomarkers.cgm.above_threshold', {
          threshold: formatNumber(thresholds.high, 0),
        }),
        stat: metrics.burden.hyper.above180,
      },
      {
        id: 'above-very-high',
        label: t('biomarkers.cgm.above_threshold', {
          threshold: formatNumber(thresholds.veryHigh, 0),
        }),
        stat: metrics.burden.hyper.above250,
      },
    ];

    return (
      <section aria-labelledby="cgm-burden-heading">
        <h3
          id="cgm-burden-heading"
          className="text-xs font-black uppercase tracking-widest text-muted-fg dark:text-dark-muted mb-3"
        >
          {t('biomarkers.cgm.burden_heading')}
        </h3>
        <ul className="space-y-2">
          {rows.map(row => (
            <li
              key={row.id}
              className="rounded-xl p-3 bg-gray-50 dark:bg-dark-bg/40 border border-gray-100 dark:border-dark-border"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] font-black text-gray-700 dark:text-dark-text">
                  {row.label}
                </span>
                <span className="flex flex-wrap items-center gap-2 text-[10px] font-semibold text-muted-fg dark:text-dark-muted">
                  <span>{formatPercent(row.stat.percent, 1)}</span>
                  <span>
                    {t('biomarkers.cgm.minutes_per_day', {
                      minutes: formatNumber(row.stat.minutesPerDay, 0),
                    })}
                  </span>
                  <span>
                    {t('biomarkers.cgm.burden_episodes', {
                      episodes: row.stat.episodes,
                    })}
                  </span>
                </span>
              </div>
            </li>
          ))}
        </ul>
        <p className="mt-2 text-[10px] text-muted-fg dark:text-dark-muted">
          {t('biomarkers.cgm.burden_episode_hint')}
        </p>
      </section>
    );
  };

  const renderQuality = (response: CgmAnalyticsResponse) => {
    const quality = response.quality;
    const none = t('biomarkers.cgm.quality_none');
    const rows = [
      {
        id: 'readings',
        label: t('biomarkers.cgm.quality_readings'),
        value: formatNumber(quality.readings, 0),
      },
      {
        id: 'skipped',
        label: t('biomarkers.cgm.quality_skipped'),
        value: formatNumber(quality.skippedReadings, 0),
      },
      {
        id: 'days',
        label: t('biomarkers.cgm.quality_days'),
        value: t('biomarkers.cgm.quality_days_value', {
          withData: quality.daysWithData,
          total: quality.daysInWindow,
        }),
      },
      {
        id: 'coverage',
        label: t('biomarkers.cgm.quality_coverage'),
        value: formatPercent(quality.coveragePercent, 1),
      },
      {
        id: 'first',
        label: t('biomarkers.cgm.quality_first'),
        value: formatCgmTimestamp(quality.firstReadingAt) ?? none,
      },
      {
        id: 'last',
        label: t('biomarkers.cgm.quality_last'),
        value: formatCgmTimestamp(quality.lastReadingAt) ?? none,
      },
      {
        id: 'timezone',
        label: t('biomarkers.cgm.quality_timezone'),
        value: quality.timezone || response.window.timezone || 'UTC',
      },
      {
        id: 'window',
        label: t('biomarkers.cgm.quality_window'),
        value: t('biomarkers.cgm.quality_window_value', {
          start: formatCgmTimestamp(response.window.start) ?? none,
          end: formatCgmTimestamp(response.window.end) ?? none,
        }),
      },
    ];

    return (
      <section aria-labelledby="cgm-quality-heading">
        <h3
          id="cgm-quality-heading"
          className="text-xs font-black uppercase tracking-widest text-muted-fg dark:text-dark-muted mb-3"
        >
          {t('biomarkers.cgm.quality_heading')}
        </h3>
        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-3">
          {rows.map(row => (
            <div key={row.id}>
              <dt className="text-[10px] font-black uppercase tracking-widest text-muted-fg dark:text-dark-muted">
                {row.label}
              </dt>
              <dd className="text-xs font-semibold text-gray-700 dark:text-dark-text break-words">
                {row.value}
              </dd>
            </div>
          ))}
        </dl>
      </section>
    );
  };

  const renderThresholds = (response: CgmAnalyticsResponse) => {
    const thresholds = response.thresholds;
    const rows = [
      {
        id: 'very-low',
        label: t('biomarkers.cgm.threshold_very_low', {
          value: `${formatNumber(thresholds.veryLow, 0)} ${response.unit}`,
        }),
      },
      {
        id: 'low',
        label: t('biomarkers.cgm.threshold_low', {
          value: `${formatNumber(thresholds.low, 0)} ${response.unit}`,
        }),
      },
      {
        id: 'high',
        label: t('biomarkers.cgm.threshold_high', {
          value: `${formatNumber(thresholds.high, 0)} ${response.unit}`,
        }),
      },
      {
        id: 'very-high',
        label: t('biomarkers.cgm.threshold_very_high', {
          value: `${formatNumber(thresholds.veryHigh, 0)} ${response.unit}`,
        }),
      },
    ];

    return (
      <section aria-labelledby="cgm-thresholds-heading">
        <h3
          id="cgm-thresholds-heading"
          className="text-xs font-black uppercase tracking-widest text-muted-fg dark:text-dark-muted mb-3"
        >
          {t('biomarkers.cgm.thresholds_heading', { unit: response.unit })}
        </h3>
        <ul className="space-y-1.5 text-xs font-semibold text-gray-700 dark:text-dark-text">
          {rows.map(row => (
            <li key={row.id}>{row.label}</li>
          ))}
        </ul>
      </section>
    );
  };

  const renderContent = () => {
    if (loading) {
      return (
        <div
          role="status"
          aria-live="polite"
          aria-label={t('biomarkers.cgm.loading')}
          aria-busy="true"
          className="space-y-4"
          data-testid="cgm-loading"
        >
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-4 gap-3">
            {Array.from({ length: 8 }).map((_, index) => (
              <div
                key={index}
                className="h-24 rounded-2xl bg-gray-100 dark:bg-dark-bg/60 animate-pulse"
              />
            ))}
          </div>
          <div className="h-64 rounded-2xl bg-gray-100 dark:bg-dark-bg/60 animate-pulse" />
        </div>
      );
    }

    if (error) {
      return (
        <div
          role="alert"
          data-testid="cgm-error"
          className="rounded-2xl p-6 bg-rose-50 dark:bg-rose-900/10 border border-rose-100 dark:border-rose-900/30 text-center"
        >
          <AlertCircle className="w-8 h-8 mx-auto text-rose-700 dark:text-rose-400" />
          <h3 className="mt-2 text-sm font-black text-gray-900 dark:text-dark-text">
            {t('biomarkers.cgm.error_title')}
          </h3>
          <p className="mt-1 text-xs text-gray-600 dark:text-dark-muted">{errorText}</p>
          <button
            type="button"
            onClick={() => setRetryNonce(nonce => nonce + 1)}
            className="mt-4 inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-black uppercase tracking-widest bg-blue-600 hover:bg-blue-700 text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-blue-500"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            <span>{t('biomarkers.cgm.error_retry')}</span>
          </button>
        </div>
      );
    }

    if (!data) {
      return null;
    }

    if (!data.metrics) {
      const skipped = data.source?.skippedReadings ?? data.quality?.skippedReadings ?? 0;
      return (
        <div
          data-testid="cgm-empty"
          className="rounded-2xl p-8 bg-gray-50 dark:bg-dark-bg/40 border border-gray-100 dark:border-dark-border text-center"
        >
          <Calendar className="w-10 h-10 mx-auto text-muted-fg dark:text-dark-muted" />
          <h3 className="mt-3 text-sm font-black text-gray-800 dark:text-dark-text">
            {t('biomarkers.cgm.empty_title')}
          </h3>
          <p className="mt-1 text-xs text-muted-fg dark:text-dark-muted">
            {t('biomarkers.cgm.empty_body')}
          </p>
          {skipped > 0 && (
            <p className="mt-2 text-[11px] text-muted-fg dark:text-dark-muted">
              {t('biomarkers.cgm.empty_skipped', { skipped })}
            </p>
          )}
        </div>
      );
    }

    const metrics = data.metrics;
    return (
      <div className="space-y-6">
        {renderSummary(data, metrics)}
        {renderAgp(data)}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <div className="space-y-6">
            {renderBurden(data, metrics)}
            {renderThresholds(data)}
          </div>
          {renderQuality(data)}
        </div>
      </div>
    );
  };

  return (
    <section
      className="p-6 sm:p-8 animate-in fade-in duration-300 min-h-[520px]"
      data-capture="biomarker-cgm"
      aria-labelledby="cgm-analytics-heading"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 mb-5">
        <div className="flex items-start gap-2">
          <Activity className="w-4 h-4 mt-0.5 text-blue-600 dark:text-blue-400" aria-hidden="true" />
          <div>
            <h2
              id="cgm-analytics-heading"
              className="text-sm font-black text-gray-900 dark:text-dark-text"
            >
              {t('biomarkers.cgm.title')}
            </h2>
            <p className="text-[11px] text-muted-fg dark:text-dark-muted">
              {t('biomarkers.cgm.subtitle')}
            </p>
          </div>
        </div>

        <div
          role="group"
          aria-label={t('biomarkers.cgm.period_group_label')}
          className="flex bg-gray-100 dark:bg-dark-bg p-1 rounded-xl border border-gray-200 dark:border-dark-border"
        >
          {PERIOD_OPTIONS.map(option => (
            <button
              key={option}
              type="button"
              onClick={() => setDays(option)}
              aria-pressed={days === option}
              className={`px-3 py-1.5 text-[10px] font-black rounded-lg transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${
                days === option
                  ? 'bg-white dark:bg-dark-surface text-blue-600 dark:text-blue-400 shadow-xs'
                  : 'text-muted-fg hover:text-gray-700 dark:text-dark-muted'
              }`}
            >
              {t('biomarkers.cgm.period_days', { days: option })}
            </button>
          ))}
        </div>
      </div>

      {renderContent()}

      <p
        role="note"
        className="mt-6 pt-4 border-t border-gray-100 dark:border-dark-border text-[10px] text-muted-fg dark:text-dark-muted"
      >
        {t('biomarkers.cgm.disclaimer')}
      </p>
    </section>
  );
};

export default CgmAnalyticsTab;
