import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { addDays, startOfDay, subDays } from 'date-fns';
import en from '../../locales/en.json';
import type { CalendarEvent } from '../../types/calendar';

// The "This month" view needs an upcoming event inside the current month;
// freeze the clock mid-month so the test does not fail on the last days of a
// month when today + 2 rolls into the next one.
vi.useFakeTimers({ toFake: ['Date'] });
vi.setSystemTime(new Date(2026, 5, 15, 12, 0, 0));

vi.mock('react-i18next', () => ({
  useTranslation: () => {
    const resolve = (key: string, fallback?: unknown): string => {
      let cur: unknown = en;
      for (const part of key.split('.')) {
        if (typeof cur !== 'object' || cur === null) break;
        cur = (cur as Record<string, unknown>)[part];
      }
      return typeof cur === 'string' ? cur : typeof fallback === 'string' ? fallback : key;
    };
    return {
      t: (key: string, fallbackOrOptions?: unknown, options?: Record<string, unknown>) => {
        const template = resolve(key, typeof fallbackOrOptions === 'string' ? fallbackOrOptions : undefined);
        const opts = typeof fallbackOrOptions === 'string' ? options : fallbackOrOptions;
        if (opts && typeof opts === 'object') {
          return template.replace(/{{(\w+)}}/g, (_, name: string) => String((opts as Record<string, unknown>)[name] ?? ''));
        }
        return template;
      },
      i18n: { language: 'en' },
    };
  },
}));

vi.mock('../../hooks/useCalendarData', () => ({
  useCalendarData: () => ({ events: [], loading: false, error: null, refresh: vi.fn() }),
}));

vi.mock('../../services/examinationService', () => ({
  getExaminations: vi.fn().mockResolvedValue([]),
  getExaminationCategories: vi.fn().mockResolvedValue([]),
}));

import { UniversalCalendar } from './UniversalCalendar';

const today = startOfDay(new Date());

function event(overrides: Partial<CalendarEvent> & { date: Date }): CalendarEvent {
  return {
    id: `e-${overrides.date.getTime()}-${overrides.title ?? 'x'}`,
    type: 'examination',
    title: 'Event',
    kind: 'point',
    ...overrides,
  };
}

function renderCalendar(props: Partial<React.ComponentProps<typeof UniversalCalendar>> = {}) {
  return render(
    <MemoryRouter>
      <UniversalCalendar events={[]} {...props} />
    </MemoryRouter>,
  );
}

describe('UniversalCalendar responsive card views', () => {
  it('honors timelineDays: shows 3 day columns and paginates by that span', () => {
    const events = [
      event({ date: today, title: 'Today event' }),
      event({ date: addDays(today, 2), title: 'Day two event' }),
      event({ date: addDays(today, 5), title: 'Later event' }),
    ];
    renderCalendar({ events, defaultView: 'timeline', timelineDays: 3, mode: 'card' });

    expect(screen.getAllByTestId('timeline-day')).toHaveLength(3);
    expect(screen.getByText('Today event')).toBeInTheDocument();
    expect(screen.getByText('Day two event')).toBeInTheDocument();
    expect(screen.queryByText('Later event')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(screen.getAllByTestId('timeline-day')).toHaveLength(3);
    expect(screen.getByText('Later event')).toBeInTheDocument();
  });

  it('shows one compact empty state instead of a column per empty day', () => {
    renderCalendar({ events: [], defaultView: 'timeline', timelineDays: 3, mode: 'card' });
    expect(screen.getByTestId('timeline-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('timeline-day')).not.toBeInTheDocument();
    expect(screen.getByText(en.calendar.no_events_in_range)).toBeInTheDocument();
  });

  it('renders the classic month grid responsively with day cells', () => {
    const events = [event({ date: today, title: 'Clinic visit' })];
    renderCalendar({ events, defaultView: 'classic', mode: 'card' });
    expect(screen.getAllByTestId('calendar-cell').length).toBeGreaterThanOrEqual(28);
    expect(screen.getAllByText('Clinic visit').length).toBeGreaterThanOrEqual(1);
  });

  it('renders Schedule with upcoming events across the next 30 days, excluding past and far events', () => {
    const events = [
      event({ date: subDays(today, 1), title: 'Yesterday visit' }),
      event({ date: addDays(today, 5), title: 'Next week visit' }),
      event({ date: addDays(today, 45), title: 'Far future visit' }),
    ];
    renderCalendar({ events, defaultView: 'list', mode: 'card' });
    expect(screen.getByText('Next week visit')).toBeInTheDocument();
    expect(screen.queryByText('Yesterday visit')).not.toBeInTheDocument();
    expect(screen.queryByText('Far future visit')).not.toBeInTheDocument();
  });

  it('renders This month with both past and upcoming events in the current month', () => {
    const firstOfMonth = new Date(today.getFullYear(), today.getMonth(), 1);
    const events = [
      event({ date: firstOfMonth, title: 'Month start visit' }),
      event({ date: addDays(today, 2), title: 'Upcoming this month' }),
      event({ date: subDays(firstOfMonth, 2), title: 'Last month visit' }),
    ];
    renderCalendar({ events, defaultView: 'history', mode: 'card' });
    expect(screen.getByText('Month start visit')).toBeInTheDocument();
    expect(screen.getByText('Upcoming this month')).toBeInTheDocument();
    expect(screen.queryByText('Last month visit')).not.toBeInTheDocument();
  });

  it('renders raw HTML/Markdown event text as plain text in compact cards', () => {
    const events = [
      event({
        date: today,
        title: '<b>Clinical</b> Examination',
        subtitle: '<p>sdfsdfsdf</p>',
      }),
      event({
        date: today,
        title: 'Follow-up',
        subtitle: '**Bold** details',
      }),
    ];
    renderCalendar({ events, defaultView: 'timeline', timelineDays: 3, mode: 'card' });
    expect(screen.getByText('Clinical Examination')).toBeInTheDocument();
    expect(screen.getByText('sdfsdfsdf')).toBeInTheDocument();
    expect(screen.getByText('Bold details')).toBeInTheDocument();
    expect(screen.queryByText(/<\/?[a-z]/i)).not.toBeInTheDocument();
  });

  it('keeps a view selected from the dropdown when rendered with defaultView (card mode)', () => {
    renderCalendar({ events: [], defaultView: 'timeline', timelineDays: 3, mode: 'card' });
    fireEvent.click(screen.getByRole('button', { name: /timeline/i }));
    fireEvent.click(screen.getByRole('button', { name: /^calendar$/i }));
    expect(screen.getAllByTestId('calendar-cell').length).toBeGreaterThanOrEqual(28);
    expect(screen.queryByTestId('timeline-empty')).not.toBeInTheDocument();
  });
});
