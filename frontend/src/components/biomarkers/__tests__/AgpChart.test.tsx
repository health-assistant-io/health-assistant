import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { axe } from 'jest-axe';

vi.mock('react-i18next', async () => {
  const en = (await import('../../../locales/en.json')).default as Record<string, unknown>;
  const resolve = (key: string): string => {
    let current: unknown = en;
    for (const part of key.split('.')) {
      if (typeof current !== 'object' || current === null) break;
      current = (current as Record<string, unknown>)[part];
    }
    return typeof current === 'string' ? current : key;
  };
  const t = (key: string, options?: unknown) => {
    let out = resolve(key);
    if (options && typeof options === 'object') {
      for (const [name, value] of Object.entries(options as Record<string, unknown>)) {
        out = out.split(`{{${name}}}`).join(String(value));
      }
    }
    return out;
  };
  return {
    useTranslation: () => ({ t, i18n: { language: 'en' } }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

import { AgpChart } from '../AgpChart';
import { makeAgpBins } from './cgmTestFixtures';

const THRESHOLDS = {
  veryLow: 54,
  low: 70,
  high: 180,
  veryHigh: 250,
  unit: 'mg/dL',
};

function renderChart() {
  return render(
    <AgpChart bins={makeAgpBins()} thresholds={THRESHOLDS} unit="mg/dL" />,
  );
}

describe('AgpChart', () => {
  it('renders an accessible 24h modal-day chart with bands, median and 48 bins', () => {
    renderChart();

    const svg = screen.getByRole('img', {
      name: 'Ambulatory Glucose Profile chart across 24 hours: p10 to p90 outer band, p25 to p75 inner band and median p50 line.',
    });
    expect(svg).toBeInTheDocument();
    expect(screen.getByTestId('agp-band-p10-p90')).toBeInTheDocument();
    expect(screen.getByTestId('agp-band-p25-p75')).toBeInTheDocument();
    expect(screen.getByTestId('agp-median-line')).toBeInTheDocument();
    expect(screen.getByTestId('agp-target-band')).toBeInTheDocument();
    expect(screen.getByTestId('agp-threshold-low')).toBeInTheDocument();
    expect(screen.getByTestId('agp-threshold-high')).toBeInTheDocument();
    expect(screen.getAllByTestId('agp-bin')).toHaveLength(48);
  });

  it('labels both axes and the 3-hour tick marks', () => {
    renderChart();
    expect(screen.getByText('Time of day')).toBeInTheDocument();
    expect(screen.getByText('Glucose (mg/dL)')).toBeInTheDocument();
    expect(screen.getByText('00:00')).toBeInTheDocument();
    expect(screen.getByText('12:00')).toBeInTheDocument();
    expect(screen.getByText('24:00')).toBeInTheDocument();
  });

  it('renders the legend labels without relying on colour alone', () => {
    renderChart();
    expect(screen.getByText('p10–p90')).toBeInTheDocument();
    expect(screen.getByText('p25–p75')).toBeInTheDocument();
    expect(screen.getByText('Median (p50)')).toBeInTheDocument();
    expect(screen.getByText('Target range 70–180')).toBeInTheDocument();
  });

  it('reflects overridden thresholds in the legend and reference lines', () => {
    render(
      <AgpChart
        bins={makeAgpBins()}
        thresholds={{
          veryLow: 50,
          low: 65,
          high: 190,
          veryHigh: 260,
          unit: 'mg/dL',
        }}
        unit="mg/dL"
      />,
    );

    expect(screen.getByText('Target range 65–190')).toBeInTheDocument();
    const lowLine = screen.getByTestId('agp-threshold-low');
    const highLine = screen.getByTestId('agp-threshold-high');
    expect(lowLine.parentElement).toHaveTextContent('Below 65');
    expect(highLine.parentElement).toHaveTextContent('Above 190');
    expect(Number(lowLine.getAttribute('y1'))).toBeGreaterThan(
      Number(highLine.getAttribute('y1')),
    );
  });

  it('renders all 48 bins with null statistics and em dashes in the table', async () => {
    const user = userEvent.setup();
    const nullBins = makeAgpBins().map(bin => ({
      ...bin,
      count: 0,
      p10: null,
      p25: null,
      p50: null,
      p75: null,
      p90: null,
      mean: null,
    }));
    render(
      <AgpChart bins={nullBins} thresholds={THRESHOLDS} unit="mg/dL" />,
    );

    expect(screen.getByRole('img')).toBeInTheDocument();
    expect(screen.getAllByTestId('agp-bin')).toHaveLength(48);
    expect(screen.queryByTestId('agp-band-p10-p90')).not.toBeInTheDocument();
    expect(screen.queryByTestId('agp-band-p25-p75')).not.toBeInTheDocument();
    expect(screen.queryByTestId('agp-median-line')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Show AGP data table' }));
    const table = screen.getByRole('table');
    expect(within(table).getAllByRole('row')).toHaveLength(49);
    expect(within(table).getAllByText('—')).toHaveLength(288);
    expect(within(table).getByText('00:00–00:30')).toBeInTheDocument();
    expect(within(table).getByText('23:30–24:00')).toBeInTheDocument();
  });

  it('toggles an accessible 48-row data table from the keyboard', async () => {
    const user = userEvent.setup();
    renderChart();

    const toggle = screen.getByRole('button', { name: 'Show AGP data table' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('agp-data-table')).not.toBeInTheDocument();

    await user.tab();
    expect(toggle).toHaveFocus();
    await user.keyboard('{Enter}');

    const table = screen.getByRole('table', {
      name: 'Ambulatory Glucose Profile 30-minute bins',
    });
    expect(table).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Hide AGP data table' }),
    ).toHaveAttribute('aria-expanded', 'true');
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(49);
    expect(within(table).getByText('00:00–00:30')).toBeInTheDocument();
    expect(within(table).getByText('23:30–24:00')).toBeInTheDocument();
  });

  it('has no axe violations in the expanded state', async () => {
    const user = userEvent.setup();
    const { container } = renderChart();
    await user.click(screen.getByRole('button', { name: 'Show AGP data table' }));
    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });
});
