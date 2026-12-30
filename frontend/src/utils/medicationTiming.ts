import { differenceInCalendarDays } from 'date-fns';
import type { TFunction } from 'i18next';
import type { MedicationTiming } from '../services/medicationService';

const DAY_CODES = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];

/**
 * Whether a dose falls on `day`, using the reminder scheduler's rules
 * (`schedule_of` in the backend): an explicit day list is the schedule;
 * otherwise `period` spaces the doses. `frequency` is the number of doses per
 * period, never a number of days.
 */
export const isDoseDay = (timing: MedicationTiming, day: Date, start: Date | null): boolean => {
  if (timing.days_of_week?.length) {
    return timing.days_of_week.includes(DAY_CODES[day.getDay()]);
  }

  const period = timing.period || 1;
  let everyDays: number;
  switch (timing.period_unit) {
    case 'hour':
      everyDays = Math.max(1, Math.floor(period / 24));
      break;
    case 'week':
      // Several doses a week on unknown days: showing a guess would be wrong.
      if ((timing.frequency || 1) > 1) return false;
      everyDays = period * 7;
      break;
    case 'month':
      everyDays = period * 30; // Approximation
      break;
    default:
      everyDays = period;
  }

  if (everyDays === 1) return true;
  return start !== null && differenceInCalendarDays(day, start) % everyDays === 0;
};

/** Short schedule label, e.g. "2x Daily" or "Repeat Every 8 Hour(s)". */
export const formatMedicationTiming = (t: TFunction, timing?: MedicationTiming): string => {
  if (!timing) return '';
  if (timing.display) return timing.display;
  if (timing.as_needed) return t('medications.as_needed');

  const parts: string[] = [];
  if (timing.type === 'daily') {
    if (timing.frequency) parts.push(`${timing.frequency}x ${t('medications.daily')}`);
  } else if (timing.type === 'specific_days') {
    parts.push(t('medications.modal.specific_days'));
  } else if (timing.type === 'weekly') {
    const count = timing.frequency && timing.frequency > 1 ? `${timing.frequency}x ` : '';
    parts.push(`${count}${t('medications.modal.presets.weekly')}`);
  } else if (timing.period && timing.period_unit) {
    const count = timing.frequency && timing.frequency > 1 ? `${timing.frequency}x, ` : '';
    parts.push(
      `${count}${t('medications.modal.repeat_every')} ${timing.period} ${t(`medications.modal.${timing.period_unit}s`)}`
    );
  }
  if (timing.time_of_day?.length) parts.push(timing.time_of_day.join(', '));
  return parts.join(' • ');
};
