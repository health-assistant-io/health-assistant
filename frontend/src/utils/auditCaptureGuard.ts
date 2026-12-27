/**
 * Shared pure guards for dev-evidence audit capture (plan 0022 W4).
 *
 * Imported by `frontend/e2e/capture-w4.capture.ts` and the Vitest negative
 * tests so a regression in the real capture path fails the shared fixtures:
 *
 * - `isSensitiveAuditField` — which audit columns must be masked/omitted
 *   before any screenshot or manifest write (user_id, resource_id, title
 *   tooltips, entry_hash, prev_hash, chain_key, old/new audit-diff values);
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

import artifactPatterns from '../../e2e/artifact-patterns.json';

export const EXPECTED_DEMO_INSTANCE = 'neuronection_health_demo';
export const ARTIFACT_PATTERN_IDS = artifactPatterns.patterns.map((p: { id: string }) => p.id).sort();
export const ARTIFACT_PATTERN_SET_VERSION = artifactPatterns.version;

export const SENSITIVE_AUDIT_FIELDS = [
  'user_id',
  'resource_id',
  'title',
  'entry_hash',
  'prev_hash',
  'chain_key',
  'old_value', // # gate-allow: *, audit diff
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
    throw new Error('capture aborted: resolved instance is not the demo instance');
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

export interface RenderedAuditRow {
  created_at: string;
  actor: string;
  action: string;
  resource: string;
  outcome: string;
  hash: string;
}

export interface MaskedRowMeta {
  hadResourceId: boolean;
  hadEntryHash: boolean;
}

const RESIDUE_SHAPE = /[0-9a-f]{6,}|…/i;

/**
 * Fail-closed check that a rendered/serialized collapsed audit row set is
 * fully masked. Errors are value-free (field/rule/length only) so a failure
 * can never echo sensitive cell content into logs or reports.
 */
export function assertAuditRowsMasked(
  rows: RenderedAuditRow[],
  meta: MaskedRowMeta[],
  env: Record<string, string | undefined> = {},
): void {
  if (rows.length !== meta.length) {
    throw new Error(
      `audit capture leak: masked metadata covers ${meta.length} of ${rows.length} rows`,
    );
  }
  for (let index = 0; index < rows.length; index += 1) {
    const row = rows[index]!;
    const rowMeta = meta[index]!;
    if (row.actor !== MASKED_MARKER) {
      throw new Error(`audit capture leak: row ${index} actor field is not masked (length ${row.actor.length})`);
    }
    if (rowMeta.hadResourceId && !row.resource.includes(MASKED_MARKER)) {
      throw new Error(
        `audit capture leak: row ${index} resource_id field is not masked (length ${row.resource.length})`,
      );
    }
    if (rowMeta.hadEntryHash && row.hash !== MASKED_MARKER) {
      throw new Error(`audit capture leak: row ${index} entry_hash field is not masked (length ${row.hash.length})`);
    }
    if (RESIDUE_SHAPE.test(row.resource) || RESIDUE_SHAPE.test(row.hash)) {
      throw new Error(
        `audit capture leak: row ${index} carries id/hash residue (resource length ${row.resource.length}, hash length ${row.hash.length})`,
      );
    }
    assertAuditRowMasked({
      created_at: row.created_at,
      action: row.action,
      resource_type: row.resource,
      outcome: row.outcome,
    });
    assertNoCredentialLeak(row, env);
  }
}

export interface AuditDomReport {
  titleCount: number;
  diffCount: number;
  chainCount: number;
  hashLike: boolean;
  rows: RenderedAuditRow[];
}

/**
 * Mask the rendered collapsed AuditViewer table in place and return per-row
 * metadata for read-back verification. Self-contained for browser evaluation.
 */
export function maskAuditTableDom(doc: Document, marker?: string): MaskedRowMeta[] {
  const masked = marker || '[masked]';
  const table = doc.querySelector('[data-testid="audit-table"]');
  if (!table) return [];
  table.querySelectorAll('[title]').forEach((el) => el.removeAttribute('title'));
  return Array.from(table.querySelectorAll('[data-testid="audit-row"]')).map((row) => {
    const cells = row.querySelectorAll('td');
    const idSpan = cells[3]?.querySelector('span') ?? null;
    const hadResourceId = Boolean(
      idSpan?.textContent?.trim() && idSpan.textContent.trim() !== '—',
    );
    const hashWrap = row.querySelector('[data-testid="audit-entry_hash"]');
    const hadEntryHash = Boolean(hashWrap);
    if (cells[1]) cells[1]!.textContent = masked;
    if (idSpan) idSpan.textContent = masked;
    if (hashWrap) {
      const code = hashWrap.querySelector('code');
      if (code) code.textContent = masked;
      else hashWrap.textContent = masked;
    }
    return { hadResourceId, hadEntryHash };
  });
}

/**
 * Read the rendered collapsed AuditViewer table for fail-closed assertions.
 * Self-contained for browser evaluation.
 */
export function readAuditTableDom(doc: Document): AuditDomReport | null {
  const table = doc.querySelector('[data-testid="audit-table"]');
  if (!table) return null;
  const rows: RenderedAuditRow[] = Array.from(table.querySelectorAll('[data-testid="audit-row"]')).map((row) => {
    const cells = row.querySelectorAll('td');
    return {
      created_at: cells[0]?.textContent?.trim() ?? '',
      actor: cells[1]?.textContent?.trim() ?? '',
      action: cells[2]?.textContent?.trim() ?? '',
      resource: cells[3]?.textContent?.trim() ?? '',
      outcome: cells[4]?.textContent?.trim() ?? '',
      hash: row.querySelector('[data-testid="audit-entry_hash"]')?.textContent?.trim() ?? '',
    };
  });
  return {
    titleCount: table.querySelectorAll('[title]').length,
    diffCount: table.querySelectorAll('[data-testid^="audit-diff-"]').length,
    chainCount: table.querySelectorAll('[data-testid="audit-chain-key"]').length,
    hashLike: /[0-9a-f]{16,}/i.test(table.textContent ?? ''),
    rows,
  };
}

const FORBIDDEN_HEADER_KEY = /^(set-cookie|cookie|authorization)$/i;
const BEARER_SHAPE = /\bBearer\s+[A-Za-z0-9._~+/=-]{8,}/;
const JWT_SHAPE = /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}/;
const COOKIE_PAIR_SHAPE = /\b[\w.-]{2,}=[^;\s]{6,}\s*;\s*[\w.-]{2,}=/;
const SINGLE_COOKIE_SHAPE = /(?:^|[^A-Za-z0-9_=-])[\w.-]{2,}=[A-Za-z0-9_=-]{16,}(?![A-Za-z0-9_=-])/;

const SECRET_KEY_SHAPE = /_(PASSWORD|TOKEN|SECRET|KEY)$/;

function sensitiveEnvValues(env: Record<string, string | undefined>): string[] {
  const values: string[] = [];
  for (const [key, value] of Object.entries(env)) {
    if (typeof value !== 'string' || value.length === 0) continue;
    if (/^HA_(DEMO|SYSTEM)_/.test(key)) {
      const isSecretKey = SECRET_KEY_SHAPE.test(key);
      if (isSecretKey || value.length >= 4) values.push(value);
    }
    if (/^HA_[A-Z0-9_]*URL$/.test(key)) {
      const userinfo = /[a-zA-Z][a-zA-Z0-9+.-]*:\/\/([^/@]+)@/.exec(value);
      if (userinfo?.[1]) {
        values.push(userinfo[1]);
        const password = userinfo[1].split(':').slice(1).join(':');
        if (password.length > 0) values.push(password);
      }
    }
  }
  return [...new Set(values)];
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
