import { describe, it, expect } from 'vitest';
import type { TFunction } from 'i18next';
import { addDays, parseISO } from 'date-fns';
import type { MedicationRecord, MedicationTiming } from '../services/medicationService';
import { adaptMedicationToEvents } from './calendarUtils';
import { getMedicationOccurrences } from './medicationScheduler';
import { formatMedicationTiming, isDoseDay } from './medicationTiming';

const start = parseISO('2026-03-02'); // Monday
const doseDays = (timing: MedicationTiming, count = 15) =>
  Array.from({ length: count }, (_, i) => i).filter(i => isDoseDay(timing, addDays(start, i), start));

describe('isDoseDay', () => {
  it('takes a twice-daily medication every day, not every second day', () => {
    expect(doseDays({ type: 'daily', frequency: 2, period: 1, period_unit: 'day' }, 5)).toEqual([0, 1, 2, 3, 4]);
  });

  it('spaces doses by the period', () => {
    expect(doseDays({ type: 'interval', frequency: 1, period: 2, period_unit: 'day' }, 6)).toEqual([0, 2, 4]);
    expect(doseDays({ type: 'weekly', frequency: 1, period: 1, period_unit: 'week' })).toEqual([0, 7, 14]);
  });

  it('takes an every-8-hours medication every day, not every eighth day', () => {
    expect(doseDays({ type: 'interval', frequency: 1, period: 8, period_unit: 'hour' }, 3)).toEqual([0, 1, 2]);
  });

  it('follows an explicit day list, and guesses no days without one', () => {
    expect(
      doseDays({ type: 'specific_days', period: 1, period_unit: 'week', days_of_week: ['mon', 'thu'] }, 7)
    ).toEqual([0, 3]);
    expect(doseDays({ type: 'weekly', frequency: 2, period: 1, period_unit: 'week' })).toEqual([]);
  });
});

describe('twice-daily medication in the calendars', () => {
  const med: MedicationRecord = {
    id: 'med-1',
    patient_id: 'p-1',
    tenant_id: 't-1',
    status: 'active',
    code: { text: 'Example' },
    start_date: '2026-03-02',
    frequency: { type: 'daily', frequency: 2, period: 1, period_unit: 'day', time_of_day: ['08:00', '20:00'] },
    created_at: '2026-01-01',
  };

  it('shows both doses on each day', () => {
    expect(getMedicationOccurrences([med], start, addDays(start, 2))).toHaveLength(6);
    expect(adaptMedicationToEvents(med, start, addDays(start, 2))).toHaveLength(6);
  });
});

describe('formatMedicationTiming', () => {
  const t = ((key: string) => key.split('.').pop()) as unknown as TFunction;

  it('labels each schedule kind', () => {
    expect(formatMedicationTiming(t, { type: 'daily', frequency: 2 })).toBe('2x daily');
    expect(formatMedicationTiming(t, { type: 'weekly', frequency: 1 })).toBe('weekly');
    expect(formatMedicationTiming(t, { type: 'interval', frequency: 1, period: 8, period_unit: 'hour' })).toBe(
      'repeat_every 8 hours'
    );
    expect(formatMedicationTiming(t, { type: 'specific_days', time_of_day: ['08:00'] })).toBe('specific_days • 08:00');
  });
});
