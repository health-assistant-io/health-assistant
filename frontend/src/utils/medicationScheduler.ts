import { 
  parseISO, 
  startOfDay, 
  endOfDay, 
  eachDayOfInterval,
  format
} from 'date-fns';
import { MedicationRecord } from '../services/medicationService';
import { isActiveMedication } from './medicationStatus';
import { isDoseDay } from './medicationTiming';

export interface ScheduledMedication {
  id: string;
  name: string;
  dosage?: string;
  time?: string;
  date: Date;
  record: MedicationRecord;
}

export function getMedicationOccurrences(
  medications: MedicationRecord[],
  startDate: Date,
  endDate: Date
): ScheduledMedication[] {
  const occurrences: ScheduledMedication[] = [];
  const interval = { start: startOfDay(startDate), end: endOfDay(endDate) };
  const days = eachDayOfInterval(interval);

  medications.forEach(med => {
    if (!isActiveMedication(med.status)) return;

    const medStart = med.start_date ? startOfDay(parseISO(med.start_date)) : null;
    const medEnd = med.end_date ? endOfDay(parseISO(med.end_date)) : null;
    const timing = med.frequency;

    if (!timing) return;

    days.forEach(day => {
      // Check if day is within medication start/end range
      if (medStart && day < medStart) return;
      if (medEnd && day > medEnd) return;

      if (isDoseDay(timing, day, medStart)) {
        const times = timing.time_of_day && timing.time_of_day.length > 0 
          ? timing.time_of_day 
          : ['Unspecified'];

        times.forEach(time => {
          occurrences.push({
            id: `${med.id}-${format(day, 'yyyy-MM-dd')}-${time}`,
            name: med.code.text,
            dosage: med.dosage,
            time: time,
            date: day,
            record: med
          });
        });
      }
    });
  });

  return occurrences.sort((a, b) => a.date.getTime() - b.date.getTime());
}
