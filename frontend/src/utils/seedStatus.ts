import type { TFunction } from 'i18next';

const VERSION_STATUS_DEFAULTS: Record<string, string> = {
  pending: 'Pending review',
  approved: 'Approved',
  rejected: 'Rejected',
  revoked: 'Revoked',
};

const RUN_STATUS_DEFAULTS: Record<string, string> = {
  ok: 'OK',
  partial: 'Partial',
  failed: 'Failed',
  conflicted: 'Conflict',
  running: 'Running',
};

const RUN_MODE_DEFAULTS: Record<string, string> = {
  plan: 'Plan',
  apply: 'Apply',
};

export function versionStatusLabel(status: string, t: TFunction): string {
  return t(`seed_sources.status_${status}`, {
    defaultValue: VERSION_STATUS_DEFAULTS[status] ?? status,
  });
}

export function runStatusLabel(status: string, t: TFunction): string {
  return t(`seed_sources.run_status_${status}`, {
    defaultValue: RUN_STATUS_DEFAULTS[status] ?? status,
  });
}

export function runModeLabel(mode: string, t: TFunction): string {
  return t(`seed_sources.run_mode_${mode}`, {
    defaultValue: RUN_MODE_DEFAULTS[mode] ?? mode,
  });
}
