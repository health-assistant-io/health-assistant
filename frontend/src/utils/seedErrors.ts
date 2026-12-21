import type { TFunction } from 'i18next';

/** The typed `{code, message}` detail the seed-source lane returns. */
export interface SeedApiErrorLike {
  code: string;
  message: string;
}

const ERROR_KEYS: Record<string, string> = {
  PRIORITY_MISMATCH: 'seed_sources.errors.PRIORITY_MISMATCH',
  SCOPE_MISMATCH: 'seed_sources.errors.SCOPE_MISMATCH',
  PACK_NOT_FOUND: 'seed_sources.errors.PACK_NOT_FOUND',
  PACK_INVALID: 'seed_sources.errors.PACK_INVALID',
  SECRET_MISSING: 'seed_sources.errors.SECRET_MISSING',
  DIGEST_DRIFT: 'seed_sources.errors.DIGEST_DRIFT',
  VERSION_MISMATCH: 'seed_sources.errors.VERSION_MISMATCH',
  SOURCE_RETIRED: 'seed_sources.errors.SOURCE_RETIRED',
  THROTTLED: 'seed_sources.errors.THROTTLED',
  SOURCE_NOT_FOUND: 'seed_sources.errors.SOURCE_NOT_FOUND',
  URI_INVALID: 'seed_sources.errors.URI_INVALID',
  REF_INVALID: 'seed_sources.errors.REF_INVALID',
  SUBPATH_INVALID: 'seed_sources.errors.SUBPATH_INVALID',
  INVALID_PRIORITY: 'seed_sources.errors.INVALID_PRIORITY',
  INVALID_KIND: 'seed_sources.errors.INVALID_KIND',
  INVALID_SCOPE: 'seed_sources.errors.INVALID_SCOPE',
  FORBIDDEN_SCOPE: 'seed_sources.errors.FORBIDDEN_SCOPE',
  FORBIDDEN_SECRET_SLOT: 'seed_sources.errors.FORBIDDEN_SECRET_SLOT',
  TENANT_SOURCE_LIMIT: 'seed_sources.errors.TENANT_SOURCE_LIMIT',
  UPLOAD_TOO_LARGE: 'seed_sources.errors.UPLOAD_TOO_LARGE',
  BUNDLED_IMMUTABLE: 'seed_sources.errors.BUNDLED_IMMUTABLE',
  VERSION_NOT_APPROVED: 'seed_sources.errors.VERSION_NOT_APPROVED',
  VERSION_NOT_PENDING: 'seed_sources.errors.VERSION_NOT_PENDING',
  ALREADY_RUNNING: 'seed_sources.errors.ALREADY_RUNNING',
  CATALOG_REQUIRED: 'seed_sources.errors.CATALOG_REQUIRED',
};

/**
 * Turns a typed seed-source error into a localized, actionable sentence.
 * Known codes map through `seed_sources.errors.<CODE>`; local fallbacks keep
 * their already-localized message; unknown backend codes keep the raw
 * `CODE: message` form for support/debugging.
 */
export function seedErrorText(error: SeedApiErrorLike, t: TFunction): string {
  const key = ERROR_KEYS[error.code];
  const friendly = key ? t(key, { defaultValue: '', message: error.message }) : '';
  if (friendly && friendly !== key) return friendly;
  if (error.code.endsWith('_FAILED')) return error.message;
  return `${error.code}: ${error.message}`;
}
