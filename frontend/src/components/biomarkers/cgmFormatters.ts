import { uiLocale, formatTimestamp } from '../../lib/dateFormats';
import type { Biomarker } from '../../types/biomarker';

export function isGlucoseBiomarker(
  biomarker?: Pick<Biomarker, 'code' | 'slug'> | null,
): boolean {
  if (!biomarker) return false;
  const code = (biomarker.code ?? '').trim();
  const slug = (biomarker.slug ?? '').toLowerCase();
  return code === '2339-0' || slug.includes('glucose');
}

export function getBrowserTimeZone(): string {
  try {
    const zone = Intl.DateTimeFormat('en-US').resolvedOptions().timeZone;
    return zone || 'UTC';
  } catch {
    return 'UTC';
  }
}

export function formatNumber(
  value: number | null | undefined,
  fractionDigits = 0,
): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '—';
  }
  return value.toLocaleString(uiLocale(), {
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  });
}

export function formatPercent(
  value: number | null | undefined,
  fractionDigits = 1,
): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '—';
  }
  return `${formatNumber(value, fractionDigits)}%`;
}

export function formatGlucose(
  value: number | null | undefined,
  unit: string,
  fractionDigits = 0,
): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '—';
  }
  return `${formatNumber(value, fractionDigits)} ${unit}`;
}

export function formatGmi(value: number | null | undefined): string {
  return formatPercent(value, 1);
}

export function formatClock(minute: number): string {
  const clamped = Math.max(0, Math.min(1440, Math.round(minute)));
  const hours = Math.floor(clamped / 60);
  const minutes = clamped % 60;
  return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}`;
}

export function formatBinRange(startMinute: number, endMinute: number): string {
  return `${formatClock(startMinute)}–${formatClock(endMinute)}`;
}

export function formatCgmTimestamp(value: string | null | undefined): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return formatTimestamp(date);
}

export interface CgmErrorInfo {
  code: string | null;
  message: string | null;
}

export function cgmErrorInfo(error: unknown): CgmErrorInfo {
  const response = (
    error as {
      response?: { data?: { detail?: unknown } };
      message?: unknown;
    }
  )?.response;
  const detail = response?.data?.detail;

  if (detail && typeof detail === 'object') {
    const record = detail as { code?: unknown; message?: unknown };
    return {
      code: typeof record.code === 'string' ? record.code : null,
      message: typeof record.message === 'string' ? record.message : null,
    };
  }
  if (typeof detail === 'string' && detail.trim()) {
    return { code: null, message: detail.trim() };
  }
  const fallback = (error as { message?: unknown })?.message;
  return {
    code: null,
    message: typeof fallback === 'string' && fallback.trim() ? fallback : null,
  };
}
