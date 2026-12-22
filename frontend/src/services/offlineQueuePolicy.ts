export class OfflineUnsupportedError extends Error {
  code = 'OFFLINE_UNSUPPORTED';
  constructor(message = 'This action cannot be queued while offline') {
    super(message);
    this.name = 'OfflineUnsupportedError';
  }
}

export const OFFLINE_QUEUE_MAX_ENTRIES = 50;
export const OFFLINE_QUEUE_TTL_MS = 24 * 60 * 60 * 1000;

const CLINICAL_COLLECTIONS = [
  'examinations', 'biomarkers', 'allergies', 'medications',
  'vaccinations', 'clinical-events', 'events',
];
const DENIED_SEGMENTS = [
  'bulk-delete', 'catalog', 'types', 'reprocess', 'extract',
  'retry-migration', 'remap', 'upload', 'import', 'export', 'ai',
];
const ID_RE = '[A-Za-z0-9_-]+';

/** Only idempotent patient-scoped clinical create/update requests may queue. */
export function isQueueableOfflineRequest(config: { method?: string; url?: string }): boolean {
  const method = (config.method || 'get').toLowerCase();
  if (!['post', 'put', 'patch'].includes(method)) return false;
  const raw = config.url || '';
  if (!raw.startsWith('/') || raw.startsWith('//')) return false;
  const path = raw.split('?')[0].split('#')[0].toLowerCase();
  if (path.includes('//')) return false;
  if (DENIED_SEGMENTS.some((seg) => path === `/${seg}` || path.includes(`/${seg}/`) || path.endsWith(`/${seg}`))) return false;
  const collection = CLINICAL_COLLECTIONS.join('|');
  if (method === 'post') {
    return new RegExp(`^/(${collection})$`).test(path);
  }
  return new RegExp(`^/(${collection})/${ID_RE}$`).test(path);
}
