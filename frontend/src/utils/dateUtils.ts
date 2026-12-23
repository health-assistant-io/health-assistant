import i18n from 'i18next';

/**
 * Calculate age from a birth date string (ISO format YYYY-MM-DD)
 */
export const calculateAge = (birthDateString: string | null | undefined): number | null => {
  if (!birthDateString) return null;
  
  const birthDate = new Date(birthDateString);
  if (isNaN(birthDate.getTime())) return null;
  
  const today = new Date();
  let age = today.getFullYear() - birthDate.getFullYear();
  const m = today.getMonth() - birthDate.getMonth();
  
  if (m < 0 || (m === 0 && today.getDate() < birthDate.getDate())) {
    age--;
  }
  
  return age;
};

/**
 * Format age as a localised "N years" string, or "N months" under 2 years old.
 * Uses the `common.age_years` / `common.age_months` plural keys.
 */
export const formatAge = (birthDateString: string | null | undefined): string => {
  const age = calculateAge(birthDateString);
  if (age === null) return '—';
  
  if (age < 2) {
    const birthDate = new Date(birthDateString!);
    const today = new Date();
    const months = (today.getFullYear() - birthDate.getFullYear()) * 12 + (today.getMonth() - birthDate.getMonth());
    return i18n.t('common.age_months', { count: months, defaultValue: '{{count}} months' });
  }
  
  return i18n.t('common.age_years', { count: age, defaultValue: '{{count}} years' });
};
