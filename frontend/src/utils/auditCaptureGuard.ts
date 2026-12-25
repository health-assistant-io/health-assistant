/**
 * Shared pure guards for dev-evidence audit capture (plan 0022 W4).
 *
 * Imported by `frontend/e2e/capture-w4.capture.ts` and the Vitest negative
 * tests so a regression in the real capture path fails the shared fixtures:
 *
 * - `isSensitiveAuditField` — which audit columns must be masked/omitted
 *   before any screenshot or manifest write (user_id, resource_id, title
 *   tooltips, entry_hash, prev_hash, chain_key, old_value, new_value);
 * - `assertAuditRowMasked` — fail-closed check that a rendered/serialized
 *   audit row carries no unmasked sensitive field and no foreign field;
 * - `assertDemoServer` / `resolveDemoInstance` — fail-closed server demo-mode
 *   guard (`demo_mode === true` plus the expected instance
 *   `neuronection_health_demo`); only the server-reported mode is recorded;
 * - `assertNoCredentialLeak` — rejects exact `HA_DEMO_*`/`HA_SYSTEM_*` env
 *   values, `Cookie`/`Authorization`/`Set-Cookie` header keys and
 *   token-shaped strings (Bearer, JWT `eyJ` prefix, serialized cookie
 *   `key=value`) anywhere in a manifest/reporter record.
 */

export const EXPECTED_DEMO_INSTANCE = 'neuronection_health_demo';

export const SENSITIVE_AUDIT_FIELDS = [
  'user_id',
  'resource_id',
  'title',
  'entry_hash',
  'prev_hash',
  'chain_key',
  'old_value',
  'new_value',
] as const;

export const SAFE_AUDIT_FIELDS = [
  'created_at',
  'seq',
  'action',
  'resource_type',
  'outcome',
  'system_row',
] as const;

export const MASKED_MARKER = '[masked]';

export function isSensitiveAuditField(field: string): boolean {
  return (SENSITIVE_AUDIT_FIELDS as readonly string[]).includes(field);
}

export function isSafeAuditField(field: string): boolean {
  return (SAFE_AUDIT_FIELDS as readonly string[]).includes(field);
}

export function maskAuditRow(row: Record<string, unknown>): Record<string, unknown> {
  const masked: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(row)) {
    if (isSafeAuditField(key)) masked[key] = value;
  }
  return masked;
}

export function assertAuditRowMasked(row: Record<string, unknown>): void {
  for (const [key, value] of Object.entries(row)) {
    if (isSensitiveAuditField(key)) {
      const blank = value === undefined || value === null || value === '' || value === MASKED_MARKER;
      if (!blank) {
        throw new Error(`audit capture leak: sensitive field '${key}' is not masked`);
      }
    } else if (!isSafeAuditField(key)) {
      throw new Error(`audit capture leak: unexpected field '${key}'`);
    }
  }
}

export function resolveDemoInstance(env: Record<string, string | undefined>): string {
  const explicit = (env.HA_CAPTURE_INSTANCE ?? '').trim();
  if (explicit) return explicit;
  const url = (env.HA_DATABASE_URL ?? '').trim();
  if (url) {
    const withoutQuery = url.split('?')[0] ?? '';
    const segment = withoutQuery.split('/').pop() ?? '';
    const name = segment.split('@').pop() ?? '';
    if (name) return name;
  }
  throw new Error('capture aborted: cannot resolve the demo instance (set HA_CAPTURE_INSTANCE or HA_DATABASE_URL)');
}

export interface DemoServerGuardResult {
  demoMode: true;
  instance: string;
}

export function assertDemoServer(
  payload: unknown,
  opts: { instance?: string; expectedInstance?: string; env?: Record<string, string | undefined> } = {},
): DemoServerGuardResult {
  const expected = opts.expectedInstance ?? EXPECTED_DEMO_INSTANCE;
  const instance = opts.instance ?? resolveDemoInstance(opts.env ?? {});
  if (instance !== expected) {
    throw new Error(`capture aborted: instance '${instance}' is not the demo instance '${expected}'`);
  }
  if (!payload || typeof payload !== 'object') {
    throw new Error('capture aborted: demo guard received no server response');
  }
  const mode = (payload as Record<string, unknown>).demo_mode;
  if (mode !== true) {
    throw new Error('capture aborted: server did not report demo_mode=true');
  }
  return { demoMode: true, instance: expected };
}

const FORBIDDEN_HEADER_KEY = /^(set-cookie|cookie|authorization)$/i;
const BEARER_SHAPE = /\bBearer\s+[A-Za-z0-9._~+/=-]{8,}/;
const JWT_SHAPE = /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}/;
const COOKIE_PAIR_SHAPE = /\b[\w.-]{2,}=[^;\s]{6,}\s*;\s*[\w.-]{2,}=/;
const SINGLE_COOKIE_SHAPE = /^[\w.-]+=[A-Za-z0-9_=-]{16,}$/;

function sensitiveEnvValues(env: Record<string, string | undefined>): string[] {
  const values: string[] = [];
  for (const [key, value] of Object.entries(env)) {
    if (/^HA_(DEMO|SYSTEM)_/.test(key) && typeof value === 'string' && value.length >= 4) {
      values.push(value);
    }
  }
  return values;
}

function walkRecord(value: unknown, visit: (key: string | null, text: string) => void, key: string | null = null): void {
  if (typeof value === 'string') {
    visit(key, value);
    return;
  }
  if (Array.isArray(value)) {
    for (const item of value) walkRecord(item, visit, key);
    return;
  }
  if (value && typeof value === 'object') {
    for (const [childKey, childValue] of Object.entries(value as Record<string, unknown>)) {
      walkRecord(childValue, visit, childKey);
    }
  }
}

function looksLikeSerializedCookie(text: string): boolean {
  const trimmed = text.trim();
  return COOKIE_PAIR_SHAPE.test(trimmed) || SINGLE_COOKIE_SHAPE.test(trimmed);
}

export function assertNoCredentialLeak(
  record: unknown,
  env: Record<string, string | undefined> = {},
): void {
  const secrets = sensitiveEnvValues(env);
  walkRecord(record, (key, text) => {
    if (key && FORBIDDEN_HEADER_KEY.test(key)) {
      throw new Error(`credential leak: forbidden header key '${key}'`);
    }
    for (const secret of secrets) {
      if (text.includes(secret)) {
        throw new Error(`credential leak: record contains an HA_DEMO_*/HA_SYSTEM_* env value`);
      }
    }
    if (BEARER_SHAPE.test(text)) {
      throw new Error('credential leak: record contains a Bearer token');
    }
    if (JWT_SHAPE.test(text)) {
      throw new Error('credential leak: record contains a JWT-shaped string');
    }
    if (looksLikeSerializedCookie(text)) {
      throw new Error('credential leak: record contains a serialized cookie');
    }
  });
}
