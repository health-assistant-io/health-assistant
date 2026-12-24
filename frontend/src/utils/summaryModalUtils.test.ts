import { describe, expect, it } from 'vitest';
import { getEventSummaryProps } from './summaryModalUtils';
import type { CalendarEvent } from '../types/calendar';

const t = ((key: string, fallback?: string) => fallback ?? key) as any;

describe('getEventSummaryProps', () => {
  it('uses a short type subtitle for examinations instead of a truncated notes snippet', () => {
    const event = {
      id: 'exam-1',
      type: 'examination',
      title: 'General Examination',
      subtitle: 'Annual checkup (dev_dummy_demo). The engine writes this through examination_serv…',
      date: new Date('2026-12-24'),
      originalData: { notes: '<p>Annual checkup (dev_dummy_demo).</p>' },
    } as CalendarEvent;

    const props = getEventSummaryProps(event, t);
    expect(props.subtitle).toBe('calendar.event_types.examination');
    expect(props.subtitle).not.toMatch(/…|\.\.\.$/);
    // Full rich notes stay in the description for FormattedText.
    expect(props.description).toBe('<p>Annual checkup (dev_dummy_demo).</p>');
  });

  it('uses the event type name for clinical-event header subtitles', () => {
    const event = {
      id: 'evt-1',
      type: 'clinical-event',
      title: 'Migraine',
      subtitle: 'Started after lunch…',
      date: new Date('2026-12-24'),
      originalData: {
        description: '<p>Started after lunch</p>',
        type_details: { name: 'Episode' },
      },
    } as CalendarEvent;

    const props = getEventSummaryProps(event, t);
    expect(props.subtitle).toBe('Episode');
    expect(props.subtitle).not.toMatch(/…|\.\.\.$/);
    expect(props.description).toBe('<p>Started after lunch</p>');
  });

  it('keeps short medication dosage subtitles', () => {
    const event = {
      id: 'med-1',
      type: 'medication',
      title: 'Metformin 500mg',
      subtitle: '1 tablet twice daily',
      date: new Date('2026-12-24'),
      originalData: { dosage: '1 tablet twice daily', status: 'active' },
    } as CalendarEvent;

    const props = getEventSummaryProps(event, t);
    expect(props.subtitle).toBe('1 tablet twice daily');
    expect(props.description).toBeUndefined();
  });
});
