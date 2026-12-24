import React, { useState } from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';
import i18n from '../../../i18n';
import en from '../../../locales/en.json';

vi.mock('../../ui/UniversalCalendar', () => ({
  UniversalCalendar: (props: any) => (
    <div
      data-testid="mock-calendar"
      data-view={props.view ?? props.defaultView}
      data-days={props.timelineDays}
      data-mode={props.mode}
      data-compact={String(props.compact)}
      data-hide-header={String(props.hideHeader)}
      data-events={JSON.stringify((props.events ?? []).map((e: any) => ({ title: e.title, subtitle: e.subtitle })))}
    >
      <button type="button" data-testid="mock-calendar-set-classic" onClick={() => props.onViewChange?.('classic')}>
        set classic
      </button>
    </div>
  ),
}));

import { UnifiedHealthCalendarCard } from './UnifiedHealthCalendarCard';

function Harness({ onUpdate }: { onUpdate?: (id: string, cfg: any) => void }) {
  const [config, setConfig] = useState<any>({
    viewType: 'timeline',
    timelineDays: 3,
    categories: ['medications', 'allergies', 'examinations'],
  });
  return (
    <I18nextProvider i18n={i18n}>
      <MemoryRouter>
        <UnifiedHealthCalendarCard
          id="calendar"
          config={config}
          isEditMode
          onUpdateConfig={(id: string, cfg: any) => {
            onUpdate?.(id, cfg);
            setConfig(cfg);
          }}
          onRemove={vi.fn()}
          medications={[]}
          allergies={[]}
          examinations={[]}
          clinicalEvents={[]}
        />
      </MemoryRouter>
    </I18nextProvider>
  );
}

describe('UnifiedHealthCalendarCard', () => {
  it('passes sanitized default values to the calendar (timeline, 3 days, card mode)', () => {
    render(
      <I18nextProvider i18n={i18n}>
        <MemoryRouter>
          <UnifiedHealthCalendarCard
            id="calendar"
            config={{}}
            isEditMode={false}
            onUpdateConfig={vi.fn()}
            medications={[]}
            allergies={[]}
            examinations={[]}
            clinicalEvents={[]}
          />
        </MemoryRouter>
      </I18nextProvider>,
    );
    const cal = screen.getByTestId('mock-calendar');
    expect(cal).toHaveAttribute('data-view', 'timeline');
    expect(cal).toHaveAttribute('data-days', '3');
    expect(cal).toHaveAttribute('data-mode', 'card');
  });

  it('settings overlay is translated, switches view style and toggles display/category options', () => {
    const onUpdate = vi.fn();
    render(<Harness onUpdate={onUpdate} />);
    fireEvent.click(screen.getByRole('button', { name: en.dashboard.calendar_settings.title }));
    expect(screen.getByText(en.dashboard.calendar_settings.title)).toBeInTheDocument();
    expect(screen.getByTestId('calendar-view-timeline')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('calendar-view-history')).toHaveTextContent(en.calendar.views.history);

    fireEvent.click(screen.getByTestId('calendar-view-classic'));
    expect(onUpdate).toHaveBeenLastCalledWith(
      'calendar',
      expect.objectContaining({ viewType: 'classic' }),
    );
    expect(screen.getByTestId('mock-calendar')).toHaveAttribute('data-view', 'classic');

    fireEvent.click(screen.getByTestId('calendar-setting-compact'));
    expect(screen.getByTestId('calendar-setting-compact')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('mock-calendar')).toHaveAttribute('data-compact', 'true');

    fireEvent.click(screen.getByTestId('calendar-setting-hide-header'));
    expect(screen.getByTestId('mock-calendar')).toHaveAttribute('data-hide-header', 'true');

    const meds = screen.getByTestId('calendar-category-medications');
    expect(meds).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(meds);
    expect(meds).toHaveAttribute('aria-checked', 'false');
    expect(onUpdate).toHaveBeenLastCalledWith(
      'calendar',
      expect.objectContaining({ categories: ['allergies', 'examinations'] }),
    );

    fireEvent.click(screen.getByRole('button', { name: en.dashboard.calendar_settings.apply }));
    expect(screen.queryByTestId('calendar-view-timeline')).not.toBeInTheDocument();
  });

  it('passes plain-text subtitles for rich examination notes to the calendar', () => {
    render(
      <I18nextProvider i18n={i18n}>
        <MemoryRouter>
          <UnifiedHealthCalendarCard
            id="calendar"
            config={{ viewType: 'timeline', categories: ['examinations'] }}
            isEditMode={false}
            onUpdateConfig={vi.fn()}
            medications={[]}
            allergies={[]}
            examinations={[{
              id: 'exam-1',
              examination_date: new Date().toISOString(),
              category: 'Clinical Examination',
              notes: '<p>sdfsdfsdf</p>',
            }]}
            clinicalEvents={[]}
          />
        </MemoryRouter>
      </I18nextProvider>,
    );
    const events = JSON.parse(screen.getByTestId('mock-calendar').getAttribute('data-events') || '[]');
    expect(events[0].subtitle).toBe('sdfsdfsdf');
    expect(JSON.stringify(events)).not.toContain('<p>');
  });

  it('wires the calendar view dropdown to layout config updates', () => {
    const onUpdate = vi.fn();
    render(<Harness onUpdate={onUpdate} />);
    fireEvent.click(screen.getByTestId('mock-calendar-set-classic'));
    expect(onUpdate).toHaveBeenLastCalledWith(
      'calendar',
      expect.objectContaining({ viewType: 'classic' }),
    );
    expect(screen.getByTestId('mock-calendar')).toHaveAttribute('data-view', 'classic');
  });

  it('allows changing view in view mode (not only edit settings)', () => {
    const onUpdate = vi.fn();
    render(
      <I18nextProvider i18n={i18n}>
        <MemoryRouter>
          <UnifiedHealthCalendarCard
            id="calendar"
            config={{ viewType: 'timeline', timelineDays: 3, categories: ['examinations'] }}
            isEditMode={false}
            onUpdateConfig={onUpdate}
            medications={[]}
            allergies={[]}
            examinations={[]}
            clinicalEvents={[]}
          />
        </MemoryRouter>
      </I18nextProvider>,
    );
    fireEvent.click(screen.getByTestId('mock-calendar-set-classic'));
    expect(onUpdate).toHaveBeenCalledWith(
      'calendar',
      expect.objectContaining({ viewType: 'classic' }),
    );
  });
});
