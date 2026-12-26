/**
 * Plan 0022 W5 — @negative only guard fixtures (never @a11y/@contrast/@targets).
 * Self-contained: no demo stack/env required; isolated guard state, no shared carrier.
 */
import { test, expect } from '@playwright/test';
import { guardStateFor, installReadOnlyGuard } from './ux-helpers';
import {
  isAllowedApiRequest, isAllowedHmrClientFrame, isAllowedWsUrl, newGuardState,
  normalizePath, allowlistDigest, getAllowlist,
} from './w5-guard-policy.mjs';
import { assertAuditRowsMasked } from '../src/utils/auditCaptureGuard';

const FRONT = 'http://127.0.0.1:3011';
const API = 'http://127.0.0.1:8010/api/v1';
const docId = '11111111-1111-4111-8111-111111111111';

function decide(overrides: Record<string, unknown> = {}) {
  const state = (overrides.state as any) ?? newGuardState();
  return isAllowedApiRequest({
    method: 'GET',
    url: `${API}/patients?limit=1`,
    frontendUrl: FRONT,
    apiUrl: API,
    state,
    ...overrides,
  } as any);
}

test('@negative guard policy allowlist is canonical, justified and bounded', async () => {
  const entries = getAllowlist();
  expect(entries.length).toBeGreaterThan(10);
  expect(allowlistDigest()).toMatch(/^[0-9a-f]{64}$/);
  for (const e of entries) {
    expect(e.justification.length, `${e.pathTemplate} justification`).toBeGreaterThan(0);
    if (e.sideEffectFree === false) {
      expect(e.guardReportKey, `${e.pathTemplate} guardReportKey`).toBeTruthy();
      expect(e.bound, `${e.pathTemplate} bound`).toBeGreaterThan(0);
    }
  }
  // shared login helper pre-login GETs + app boot/locale reads must be allowed
  expect(decide({ url: `${API}/patients?limit=1` }).allowed).toBeTruthy();
  expect(decide({ url: `${API}/config/public` }).allowed).toBeTruthy();
  expect(decide({ url: `${API}/settings/effective` }).allowed).toBeTruthy();
  // unlisted non-side-effect GET denied
  expect(decide({ url: `${API}/unlisted-read` }).allowed).toBeFalsy();
  // third-origin denied
  expect(decide({ url: 'http://127.0.0.1:1/api/v1/patients' }).allowed).toBeFalsy();
  // denied side-effect/mutating routes even via GET
  expect(decide({ url: `${API}/admin/audit/verify` }).allowed).toBeTruthy();
  expect(decide({ url: `${API}/admin/audit/retention` }).allowed).toBeTruthy();
  expect(decide({ method: 'POST', url: `${API}/admin/audit/verify` }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/admin/audit/retention/run` }).allowed).toBeFalsy();
  expect(decide({ url: `${API}/admin/audit/retention/run` }).allowed).toBeFalsy();
  expect(decide({ url: `${API}/settings/user/login` }).allowed).toBeFalsy();
  // bounded audit-writing GET is allowlisted
  expect(decide({ url: `${API}/admin/audit` }).allowed).toBeTruthy();
  // named document download allowed only when named
  expect(decide({ url: `${API}/documents/${docId}/download`, documentDownloadIds: [docId] }).allowed).toBeTruthy();
  expect(decide({ url: `${API}/documents/${docId}/download`, documentDownloadIds: [] }).allowed).toBeFalsy();
});

test('@negative guard policy denies unexpected auth/refresh/settings writes', async () => {
  expect(decide({ method: 'POST', url: `${API}/auth/login`, body: '' }).allowed).toBeTruthy();
  expect(decide({ method: 'POST', url: `${API}/auth/login`, state: { ...newGuardState(), loginPosts: 1 } }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/auth/register` }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/auth/demo-login` }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/auth/mfa` }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/auth/mfa/verify` }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/auth/refresh`, body: 'x=1' }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/auth/refresh?x=1`, body: '' }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/auth/refresh`, body: '' }).allowed).toBeTruthy();
  expect(decide({ method: 'POST', url: `${API}/auth/refresh`, state: { ...newGuardState(), refreshPosts: 8 }, body: '' }).allowed).toBeFalsy();
  expect(decide({ method: 'PUT', url: `${API}/settings/user`, body: '{}' }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `${API}/settings/effective` }).allowed).toBeFalsy();
  expect(decide({ method: 'DELETE', url: `${API}/patients/${docId}` }).allowed).toBeFalsy();
  expect(decide({ method: 'POST', url: `http://127.0.0.1:1/api/v1/auth/login` }).allowed).toBeFalsy();
});

test('@negative guard policy WS/HMR frames and path normalization', async () => {
  expect(isAllowedWsUrl('ws://127.0.0.1:3011/?token=x', FRONT, API)).toEqual({ allowed: true, kind: 'hmr' });
  expect(isAllowedWsUrl('ws://127.0.0.1:8010/api/v1/ws/notifications', FRONT, API)).toEqual({ allowed: true, kind: 'app' });
  expect(isAllowedWsUrl('ws://127.0.0.1:8010/api/v1/ws/tasks', FRONT, API)).toEqual({ allowed: true, kind: 'app' });
  expect(isAllowedWsUrl('ws://127.0.0.1:1/api/v1/ws/x', FRONT, API).allowed).toBeFalsy();
  expect(isAllowedWsUrl('ws://127.0.0.1:3011/api/v1/ws/notifications', FRONT, API)).toEqual({ allowed: true, kind: 'app' });
  expect(isAllowedWsUrl('ws://127.0.0.1:3011/api/v1/ws/evil', FRONT, API).allowed).toBeFalsy();
  expect(isAllowedWsUrl('ws://127.0.0.1:3011/__vite_hmr', FRONT, API)).toEqual({ allowed: true, kind: 'hmr' });
  expect(isAllowedHmrClientFrame('{"type":"ping"}')).toBe(true);
  expect(isAllowedHmrClientFrame('{"type":"custom-mutate"}')).toBe(false);
  expect(isAllowedHmrClientFrame('not-json')).toBe(false);
  expect(normalizePath(`/api/v1/patients/${docId}/setup`)).toBe('/api/v1/patients/:id/setup');
  expect(normalizePath('/api/v1/documents/12345')).toBe('/api/v1/documents/:id');
});

test('@negative browser guard aborts denied POST/DELETE/GET before network and records them', async ({ page, context }) => {
  installReadOnlyGuard(context, page, { frontendUrl: FRONT, apiUrl: API, noReport: true });
  await page.setContent('<!doctype html><html><body><main><h1>fixture</h1></main></body></html>');
  const state = guardStateFor(context);
  expect(state.noReport).toBe(true);
  // denied browser POST to third-party/stub origin; guard fulfills/aborts before network
  await page.evaluate(async () => {
    await fetch('http://127.0.0.1:1/api/v1/auth/register', { method: 'POST', body: 'x=1' }).catch(() => undefined);
  });
  await page.evaluate(async () => {
    await fetch('http://127.0.0.1:1/api/v1/patients', { method: 'DELETE' }).catch(() => undefined);
  });
  await page.evaluate(async () => {
    await fetch('http://127.0.0.1:1/api/v1/patients?limit=1').catch(() => undefined);
  });
  await page.waitForTimeout(100);
  expect(state.denied.posts.length, 'denied POST/DELETE recorded').toBeGreaterThanOrEqual(2);
  expect(state.denied.gets.length, 'denied third-origin GET recorded').toBeGreaterThanOrEqual(1);
  // no shared carrier written: no files for this context (noReport true) — checked via absence of reporter flag
  expect(state.reported).toBeFalsy();
});

test('@negative browser guard allows read-only allowlisted GET when same-origin static passes', async ({ page, context }) => {
  installReadOnlyGuard(context, page, { frontendUrl: FRONT, apiUrl: API, noReport: true });
  await page.setContent('<!doctype html><html><body><main><h1>fixture</h1></main></body></html>');
  const state = guardStateFor(context);
  // allowlisted GET is attempted (aborted by unreachable stub after allowance); guard must record allowed GET not denied
  await page.evaluate(async () => {
    await fetch('http://127.0.0.1:8010/api/v1/config/public').catch(() => undefined);
  });
  await page.waitForTimeout(100);
  expect(state.denied.gets.length).toBe(0);
  expect(state.allowedGetByEndpoint['/api/v1/config/public'] ?? 0).toBeGreaterThanOrEqual(1);
});


test('@negative audit DOM mask parity predicate rejects unmasked sensitive rows', async () => {
  const meta = [{ hadResourceId: true, hadEntryHash: true }];
  // masked row passes
  expect(() => assertAuditRowsMasked([
    { created_at: '[masked]', actor: '[masked]', action: '[masked]', resource: '[masked]', outcome: '[masked]', hash: '[masked]' },
  ], meta, {})).not.toThrow();
  // unmasked resource_id / entry_hash fails closed with value-free error
  expect(() => assertAuditRowsMasked([
    { created_at: '[masked]', actor: '[masked]', action: '[masked]', resource: 'patient-name-leak', outcome: '[masked]', hash: '[masked]' },
  ], meta, {})).toThrow();
  expect(() => assertAuditRowsMasked([
    { created_at: '[masked]', actor: '[masked]', action: '[masked]', resource: '[masked]', outcome: '[masked]', hash: 'abcdef0123456789' },
  ], meta, {})).toThrow();
});
