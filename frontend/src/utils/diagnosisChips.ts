/**
 * Semantic classification for free-text diagnoses rendered as chips.
 * Healthy/routine findings stay neutral/green; resolved items are visibly
 * muted; only high-acuity wording uses the danger palette. Unknown strings
 * default to neutral so clinical text is never painted as an alarm by accident.
 */

export type DiagnosisSeverity = 'resolved' | 'healthy' | 'danger' | 'warning' | 'neutral';

const RESOLVED_RE = /\(\s*(resolved|inactive|past|history of)\s*\)|\bresolved\b|\binactive\b/i;
const HEALTHY_RE = /\b(healthy|normal|routine|benign|preventive|wellness|checkup|check-up|screening|no acute)\b/i;
const DANGER_RE = /\b(severe|critical|anaphyla|emergency|acute|malignan|cancer|infarct|stroke|sepsis|fracture|hemorrhage)\b/i;
const WARNING_RE = /\b(deficienc|allerg|infection|anemia|anaemia|hypertens|diabet|asthma|elevated|abnormal|positive|chronic|disorder|syndrome|disease|reaction|injury|pain)/i;

export function classifyDiagnosis(diagnosis: string): DiagnosisSeverity {
  const text = (diagnosis || '').trim();
  if (!text) return 'neutral';
  if (RESOLVED_RE.test(text)) return 'resolved';
  if (HEALTHY_RE.test(text)) return 'healthy';
  if (DANGER_RE.test(text)) return 'danger';
  if (WARNING_RE.test(text)) return 'warning';
  return 'neutral';
}

const CHIP_CLASSES: Record<DiagnosisSeverity, string> = {
  resolved:
    'border-gray-200 bg-gray-100 text-gray-600 dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted',
  healthy:
    'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-900/20 dark:text-emerald-300',
  danger:
    'border-red-200 bg-red-50 text-red-700 dark:border-red-800 dark:bg-red-900/20 dark:text-red-300',
  warning:
    'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-300',
  neutral:
    'border-gray-200 bg-gray-50 text-gray-700 dark:border-dark-border dark:bg-dark-bg dark:text-dark-text',
};

export function diagnosisChipClass(diagnosis: string): string {
  return CHIP_CLASSES[classifyDiagnosis(diagnosis)];
}

export function isResolvedDiagnosis(diagnosis: string): boolean {
  return classifyDiagnosis(diagnosis) === 'resolved';
}
