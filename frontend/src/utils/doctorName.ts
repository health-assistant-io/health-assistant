/**
 * Formats a doctor's display name exactly once. Seed data often already
 * carries a title ("Dr. Maria Papadopoulou"); prefixing blindly produced
 * "Dr. Dr. …" across lists and detail pages.
 */
const TITLE_RE = /^(dr|prof|mr|mrs|ms|md)\b\.?/i;

export function formatDoctorName(name: string | null | undefined, prefix = 'Dr.'): string {
  const clean = (name || '').trim();
  if (!clean) return '';
  if (TITLE_RE.test(clean)) return clean;
  return prefix ? `${prefix} ${clean}` : clean;
}
