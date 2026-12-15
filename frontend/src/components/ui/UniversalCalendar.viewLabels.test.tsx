import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import en from '../../locales/en.json';

/**
 * BUG-029 — the "History" tab was bounded to the current month, so the label
 * over-promised. The view now says "This month"; this test fails if the old
 * label returns or the honest label stops rendering.
 */
const STRINGS: Record<string, string> = {
  'calendar.views.timeline': 'Timeline',
  'calendar.views.classic': 'Calendar',
  'calendar.views.list': 'Schedule',
  'calendar.views.history': 'This month',
  'common.calendar': 'Clinical Calendar',
  'common.events': 'events',
  'common.search': 'Search',
  'common.filters': 'Filters',
  'common.today': 'Today',
};

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: unknown) =>
      STRINGS[key] ?? (typeof fallback === 'string' ? fallback : key),
    i18n: { language: 'en' },
  }),
}));

vi.mock('../../hooks/useCalendarData', () => ({
  useCalendarData: () => ({ events: [], loading: false, error: null, refresh: vi.fn() }),
}));

vi.mock('../../services/examinationService', () => ({
  getExaminations: vi.fn().mockResolvedValue([]),
  getExaminationCategories: vi.fn().mockResolvedValue([]),
}));

import { UniversalCalendar } from './UniversalCalendar';

function renderCalendar() {
  return render(
    <MemoryRouter>
      <UniversalCalendar events={[]} />
    </MemoryRouter>,
  );
}

describe('UniversalCalendar view labels (BUG-029)', () => {
  it('does not render the old misleading "History" label', () => {
    renderCalendar();
    fireEvent.click(screen.getByRole('button', { name: 'Calendar' }));

    expect(screen.queryByText('History')).not.toBeInTheDocument();
    expect(screen.queryByText(/history View/i)).not.toBeInTheDocument();
  });

  it('renders the honest "This month" label for the bounded view', () => {
    renderCalendar();
    fireEvent.click(screen.getByRole('button', { name: 'Calendar' }));

    expect(screen.getByText('This month')).toBeInTheDocument();
  });

  it('labels the current view instead of echoing the raw view type', () => {
    renderCalendar();

    expect(screen.getByRole('button', { name: 'Calendar' })).toBeInTheDocument();
    expect(screen.queryByText(/classic View/i)).not.toBeInTheDocument();
  });
});

describe('claim text (BUG-028/029)', () => {
  it('does not promise an all-records global search', () => {
    expect(en.common.global_search).toBe('Search records');
    expect(en.common.search_everything).not.toMatch(/all records/i);
    expect(en.common.search_everything).toMatch(/patients/i);
  });

  it('keeps the bounded calendar view labelled honestly', () => {
    expect(en.calendar.views.history).toBe('This month');
    expect(en.common.no_past_events).toMatch(/this month/i);
  });
});
