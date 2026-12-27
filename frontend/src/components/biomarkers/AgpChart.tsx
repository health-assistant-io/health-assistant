import React, { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';

import type { CgmAgpBin, CgmThresholds } from '../../services/cgmService';
import { formatBinRange, formatClock, formatNumber } from './cgmFormatters';
import { useSettingsStore } from '../../store/slices/settingsSlice';

interface AgpChartProps {
  bins: CgmAgpBin[];
  thresholds: CgmThresholds;
  unit: string;
}

type StatKey = 'p10' | 'p25' | 'p50' | 'p75' | 'p90' | 'mean';

const CHART_WIDTH = 800;
const CHART_HEIGHT = 320;
const MARGIN = { top: 16, right: 16, bottom: 40, left: 56 };
const PLOT_WIDTH = CHART_WIDTH - MARGIN.left - MARGIN.right;
const PLOT_HEIGHT = CHART_HEIGHT - MARGIN.top - MARGIN.bottom;
const X_TICKS = [0, 3, 6, 9, 12, 15, 18, 21, 24];

function statValue(bin: CgmAgpBin, key: StatKey): number | null {
  const value = bin[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export const AgpChart: React.FC<AgpChartProps> = ({ bins, thresholds, unit }) => {
  const { t } = useTranslation();
  const theme = useSettingsStore(state => state.theme);
  const isDark = theme === 'dark';
  const [showTable, setShowTable] = useState(false);

  const sortedBins = useMemo(
    () => [...bins].sort((a, b) => a.startMinute - b.startMinute),
    [bins],
  );

  const yBounds = useMemo(() => {
    const values: number[] = [
      thresholds.veryLow,
      thresholds.low,
      thresholds.high,
      thresholds.veryHigh,
    ];
    for (const bin of sortedBins) {
      for (const key of ['p10', 'p25', 'p50', 'p75', 'p90', 'mean'] as StatKey[]) {
        const value = statValue(bin, key);
        if (value !== null) values.push(value);
      }
    }
    const minVal = Math.min(...values);
    const maxVal = Math.max(...values);
    const yMin = Math.max(0, Math.floor((minVal - 10) / 10) * 10);
    let yMax = Math.ceil((maxVal + 10) / 10) * 10;
    if (yMax <= yMin) yMax = yMin + 10;
    return { yMin, yMax };
  }, [sortedBins, thresholds]);

  const yScale = (value: number): number => {
    const span = Math.max(1, yBounds.yMax - yBounds.yMin);
    const ratio = (value - yBounds.yMin) / span;
    return MARGIN.top + PLOT_HEIGHT - Math.max(0, Math.min(1, ratio)) * PLOT_HEIGHT;
  };

  const xAtMinute = (minute: number): number =>
    MARGIN.left + (Math.max(0, Math.min(1440, minute)) / 1440) * PLOT_WIDTH;

  const xAtBinCenter = (bin: CgmAgpBin): number =>
    xAtMinute((bin.startMinute + bin.endMinute) / 2);

  const bandPath = (upperKey: StatKey, lowerKey: StatKey): string => {
    const runs: CgmAgpBin[][] = [];
    let current: CgmAgpBin[] = [];
    for (const bin of sortedBins) {
      const upper = statValue(bin, upperKey);
      const lower = statValue(bin, lowerKey);
      if (upper !== null && lower !== null) {
        current.push(bin);
      } else if (current.length > 0) {
        runs.push(current);
        current = [];
      }
    }
    if (current.length > 0) runs.push(current);

    return runs
      .map(run => {
        const upperPoints = run.map(
          bin => `${xAtBinCenter(bin)},${yScale(statValue(bin, upperKey) as number)}`,
        );
        const lowerPoints = [...run]
          .reverse()
          .map(bin => `${xAtBinCenter(bin)},${yScale(statValue(bin, lowerKey) as number)}`);
        return `M ${upperPoints.join(' L ')} L ${lowerPoints.join(' L ')} Z`;
      })
      .join(' ');
  };

  const medianPath = (): string => {
    const runs: CgmAgpBin[][] = [];
    let current: CgmAgpBin[] = [];
    for (const bin of sortedBins) {
      if (statValue(bin, 'p50') !== null) {
        current.push(bin);
      } else if (current.length > 0) {
        runs.push(current);
        current = [];
      }
    }
    if (current.length > 0) runs.push(current);

    return runs
      .map(run => {
        const points = run.map(
          bin => `${xAtBinCenter(bin)},${yScale(statValue(bin, 'p50') as number)}`,
        );
        return `M ${points.join(' L ')}`;
      })
      .filter(Boolean)
      .join(' ');
  };

  const outerPath = bandPath('p90', 'p10');
  const innerPath = bandPath('p75', 'p25');
  const median = medianPath();

  const gridColor = isDark ? '#334155' : '#e5e7eb';
  const axisColor = isDark ? '#94a3b8' : '#6b7280';
  const outerFill = isDark ? 'rgba(56, 189, 248, 0.22)' : 'rgba(14, 165, 233, 0.16)';
  const innerFill = isDark ? 'rgba(56, 189, 248, 0.4)' : 'rgba(14, 165, 233, 0.3)';
  const medianStroke = isDark ? '#38bdf8' : '#0369a1';
  const targetFill = isDark ? 'rgba(34, 197, 94, 0.12)' : 'rgba(34, 197, 94, 0.08)';
  const thresholdStroke = isDark ? 'rgba(248, 113, 113, 0.55)' : 'rgba(220, 38, 38, 0.4)';

  const yTicks = useMemo(() => {
    const count = 5;
    const step = (yBounds.yMax - yBounds.yMin) / count;
    return Array.from({ length: count + 1 }, (_, index) => yBounds.yMin + step * index);
  }, [yBounds]);

  return (
    <div className="w-full">
      <svg
        viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
        className="w-full h-auto max-h-[360px]"
        role="img"
        aria-label={t('biomarkers.cgm.agp_chart_aria')}
        data-testid="agp-chart"
      >
        <title>{t('biomarkers.cgm.agp_chart_aria')}</title>

        <rect
          x={MARGIN.left}
          y={yScale(thresholds.high)}
          width={PLOT_WIDTH}
          height={Math.max(0, yScale(thresholds.low) - yScale(thresholds.high))}
          fill={targetFill}
          data-testid="agp-target-band"
        />

        {yTicks.map(tick => (
          <g key={`y-${tick}`}>
            <line
              x1={MARGIN.left}
              x2={MARGIN.left + PLOT_WIDTH}
              y1={yScale(tick)}
              y2={yScale(tick)}
              stroke={gridColor}
              strokeWidth={1}
            />
            <text
              x={MARGIN.left - 8}
              y={yScale(tick)}
              textAnchor="end"
              dominantBaseline="middle"
              fontSize={10}
              fill={axisColor}
            >
              {formatNumber(tick, 0)}
            </text>
          </g>
        ))}

        {X_TICKS.map(hour => {
          const x = xAtMinute(hour * 60);
          return (
            <g key={`x-${hour}`}>
              <line
                x1={x}
                x2={x}
                y1={MARGIN.top}
                y2={MARGIN.top + PLOT_HEIGHT}
                stroke={gridColor}
                strokeWidth={1}
              />
              <text
                x={x}
                y={MARGIN.top + PLOT_HEIGHT + 16}
                textAnchor={hour === 0 ? 'start' : hour === 24 ? 'end' : 'middle'}
                fontSize={10}
                fill={axisColor}
              >
                {formatClock(hour * 60)}
              </text>
            </g>
          );
        })}

        {(['low', 'high'] as const).map(key => (
          <g key={key}>
            <line
              x1={MARGIN.left}
              x2={MARGIN.left + PLOT_WIDTH}
              y1={yScale(thresholds[key])}
              y2={yScale(thresholds[key])}
              stroke={thresholdStroke}
              strokeWidth={1}
              strokeDasharray="4 4"
              data-testid={`agp-threshold-${key}`}
            />
            <title>
              {key === 'low'
                ? t('biomarkers.cgm.below_threshold', { threshold: thresholds.low })
                : t('biomarkers.cgm.above_threshold', { threshold: thresholds.high })}
            </title>
          </g>
        ))}

        {outerPath && (
          <path
            d={outerPath}
            fill={outerFill}
            stroke="none"
            data-testid="agp-band-p10-p90"
          />
        )}
        {innerPath && (
          <path
            d={innerPath}
            fill={innerFill}
            stroke="none"
            data-testid="agp-band-p25-p75"
          />
        )}
        {median && (
          <path
            d={median}
            fill="none"
            stroke={medianStroke}
            strokeWidth={2.5}
            strokeLinecap="round"
            data-testid="agp-median-line"
          />
        )}

        <g>
          {sortedBins.map(bin => {
            const medianValue = statValue(bin, 'p50');
            const tooltip = t('biomarkers.cgm.agp_bin_tooltip', {
              range: formatBinRange(bin.startMinute, bin.endMinute),
              readings: bin.count,
              median: medianValue !== null ? formatNumber(medianValue, 0) : '—',
              unit,
            });
            const width = Math.max(
              1,
              xAtMinute(bin.endMinute) - xAtMinute(bin.startMinute),
            );
            return (
              <rect
                key={bin.startMinute}
                x={xAtMinute(bin.startMinute)}
                y={MARGIN.top}
                width={width}
                height={PLOT_HEIGHT}
                fill="transparent"
                data-testid="agp-bin"
                data-start-minute={bin.startMinute}
                data-count={bin.count}
              >
                <title>{tooltip}</title>
              </rect>
            );
          })}
        </g>

        <text
          x={MARGIN.left + PLOT_WIDTH / 2}
          y={CHART_HEIGHT - 6}
          textAnchor="middle"
          fontSize={10}
          fill={axisColor}
        >
          {t('biomarkers.cgm.agp_axis_time')}
        </text>
        <text
          transform={`translate(14 ${MARGIN.top + PLOT_HEIGHT / 2}) rotate(-90)`}
          textAnchor="middle"
          fontSize={10}
          fill={axisColor}
        >
          {t('biomarkers.cgm.agp_axis_glucose', { unit })}
        </text>
      </svg>

      <ul className="flex flex-wrap items-center gap-x-4 gap-y-2 mt-3 text-[10px] font-bold text-muted-fg dark:text-dark-muted">
        <li className="flex items-center gap-1.5">
          <span
            className="inline-block w-4 h-2.5 rounded-xs"
            style={{ backgroundColor: outerFill }}
            aria-hidden="true"
          />
          {t('biomarkers.cgm.agp_legend_p10_p90')}
        </li>
        <li className="flex items-center gap-1.5">
          <span
            className="inline-block w-4 h-2.5 rounded-xs"
            style={{ backgroundColor: innerFill }}
            aria-hidden="true"
          />
          {t('biomarkers.cgm.agp_legend_p25_p75')}
        </li>
        <li className="flex items-center gap-1.5">
          <span
            className="inline-block w-4 h-0.5 rounded-xs"
            style={{ backgroundColor: medianStroke }}
            aria-hidden="true"
          />
          {t('biomarkers.cgm.agp_legend_median')}
        </li>
        <li className="flex items-center gap-1.5">
          <span
            className="inline-block w-4 h-2.5 rounded-xs border border-emerald-500/40"
            style={{ backgroundColor: targetFill }}
            aria-hidden="true"
          />
          {t('biomarkers.cgm.agp_legend_target', {
            low: formatNumber(thresholds.low, 0),
            high: formatNumber(thresholds.high, 0),
          })}
        </li>
      </ul>

      <div className="mt-3">
        <button
          type="button"
          onClick={() => setShowTable(open => !open)}
          aria-expanded={showTable}
          aria-controls="agp-data-table"
          className="px-3 py-1.5 rounded-xl text-[10px] font-black uppercase tracking-widest bg-gray-100 dark:bg-dark-bg border border-gray-200 dark:border-dark-border text-gray-600 dark:text-dark-text hover:bg-gray-200 dark:hover:bg-dark-surface focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
        >
          {showTable
            ? t('biomarkers.cgm.agp_hide_table')
            : t('biomarkers.cgm.agp_show_table')}
        </button>
        <div id="agp-data-table" className={showTable ? 'mt-3 overflow-x-auto' : ''}>
          {showTable && (
            <table
              className="w-full text-left text-[11px] border-collapse"
              data-testid="agp-data-table"
            >
              <caption className="sr-only">
                {t('biomarkers.cgm.agp_table_caption')}
              </caption>
              <thead>
                <tr className="text-muted-fg dark:text-dark-muted border-b border-gray-100 dark:border-dark-border">
                  <th scope="col" className="py-1.5 pr-3">
                    {t('biomarkers.cgm.agp_table_time')}
                  </th>
                  <th scope="col" className="py-1.5 pr-3">
                    {t('biomarkers.cgm.agp_table_readings')}
                  </th>
                  <th scope="col" className="py-1.5 pr-3">
                    {t('biomarkers.cgm.agp_table_p10')}
                  </th>
                  <th scope="col" className="py-1.5 pr-3">
                    {t('biomarkers.cgm.agp_table_p25')}
                  </th>
                  <th scope="col" className="py-1.5 pr-3">
                    {t('biomarkers.cgm.agp_table_p50')}
                  </th>
                  <th scope="col" className="py-1.5 pr-3">
                    {t('biomarkers.cgm.agp_table_p75')}
                  </th>
                  <th scope="col" className="py-1.5 pr-3">
                    {t('biomarkers.cgm.agp_table_p90')}
                  </th>
                  <th scope="col" className="py-1.5">
                    {t('biomarkers.cgm.agp_table_mean')}
                  </th>
                </tr>
              </thead>
              <tbody>
                {sortedBins.map(bin => (
                  <tr
                    key={bin.startMinute}
                    className="border-b border-gray-50 dark:border-dark-border/50 text-gray-700 dark:text-dark-text"
                  >
                    <th scope="row" className="py-1.5 pr-3 font-semibold">
                      {formatBinRange(bin.startMinute, bin.endMinute)}
                    </th>
                    <td className="py-1.5 pr-3">{formatNumber(bin.count, 0)}</td>
                    <td className="py-1.5 pr-3">
                      {formatNumber(statValue(bin, 'p10'), 0)}
                    </td>
                    <td className="py-1.5 pr-3">
                      {formatNumber(statValue(bin, 'p25'), 0)}
                    </td>
                    <td className="py-1.5 pr-3">
                      {formatNumber(statValue(bin, 'p50'), 0)}
                    </td>
                    <td className="py-1.5 pr-3">
                      {formatNumber(statValue(bin, 'p75'), 0)}
                    </td>
                    <td className="py-1.5 pr-3">
                      {formatNumber(statValue(bin, 'p90'), 0)}
                    </td>
                    <td className="py-1.5">
                      {formatNumber(statValue(bin, 'mean'), 0)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
};

export default AgpChart;
