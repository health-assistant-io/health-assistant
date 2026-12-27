import { expect, type BrowserContext, type Cookie, type Page, type APIRequestContext, type Route, type WebSocketRoute } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createHmac } from 'node:crypto';
import { dirname, isAbsolute, join, relative, resolve } from 'node:path';
import {
  DEFAULT_API_URL as POLICY_API_URL,
  DEFAULT_FRONTEND_URL as POLICY_FRONTEND_URL,
  MAX_REFRESH_PER_CONTEXT,
  SORTED_ALLOWLIST_ENTRIES,
  allowlistDigest,
  findAllowlistEntry,
  isAllowedApiRequest,
  isAllowedAppWsFrame,
  isAllowedHmrClientFrame,
  isAllowedWsUrl,
  isStaticPassThrough,
  newGuardState,
  normalizePath,
  recordAllowedGet,
  recordDenied,
  getAllowlist,
} from './w5-guard-policy.mjs';

export { allowlistDigest, getAllowlist, MAX_REFRESH_PER_CONTEXT, SORTED_ALLOWLIST_ENTRIES };
export const FRONTEND_URL = process.env.HA_FRONTEND_URL || POLICY_FRONTEND_URL || 'http://127.0.0.1:5173';
export const API_URL = process.env.HA_API_URL || POLICY_API_URL || 'http://127.0.0.1:8000/api/v1';

type CachedAuth = { cookies: Cookie[]; patient?: Record<string, unknown> };
const authCache = new Map<string, CachedAuth>();
const guardStates = new WeakMap<BrowserContext, any>();
const guardInstalled = new WeakSet<BrowserContext>();
const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const FRONTEND_ROOT = resolve(HERE, '..');
const GUARD_REPORT_ROOT = resolve(FRONTEND_ROOT, 'test-results');

export function isClosureMode(): boolean {
  return process.env.UX_CLOSURE_MODE === '1';
}
export function isMeasureMode(): boolean {
  return process.env.UX_W5_MEASURE === '1';
}

export function guardStateFor(context: BrowserContext): any {
  let state = guardStates.get(context);
  if (!state) {
    state = newGuardState({ reported: false, contextId: Math.random().toString(36).slice(2, 10) });
    guardStates.set(context, state);
  }
  return state;
}

function containedReportPath(suite: string, label: string): string {
  const safeLabel = String(label).replace(/[^a-zA-Z0-9._-]/g, '_').slice(0, 120) || 'ctx';
  const dir = resolve(GUARD_REPORT_ROOT, `w5-guard-${suite}.d`);
  const file = resolve(dir, `${safeLabel}.json`);
  const rel = relative(GUARD_REPORT_ROOT, file);
  if (rel.startsWith('..') || isAbsolute(rel) || !file.startsWith(GUARD_REPORT_ROOT)) {
    throw new Error('guard report path containment violation');
  }
  return file;
}

export function writeGuardReportSnapshot(context: BrowserContext, suite: string, label: string, extra: Record<string, unknown> = {}): string | null {
  const state = guardStateFor(context);
  if (process.env.W5_GUARD_NO_REPORT === '1' || state.noReport) return null;
  if (state.reported) return null;
  state.reported = true;
  const file = containedReportPath(suite, label);
  mkdirSync(dirname(file), { recursive: true });
  const report = {
    suite,
    loginPosts: state.loginPosts,
    refreshPosts: state.refreshPosts,
    distinctUserIpUa: state.distinctUserIpUa,
    refreshByContext: state.refreshByContext,
    allowedGetByEndpoint: state.allowedGetByEndpoint,
    localeInterceptions: state.localeInterceptions,
    denied: state.denied,
    ...extra,
    timestamp: new Date().toISOString(),
  };
  writeFileSync(file, JSON.stringify(report, null, 2));
  return file;
}

export function setGuardDocumentDownloadIds(context: BrowserContext, ids: string[]): void {
  const state = guardStateFor(context);
  state.documentDownloadIds = [...ids];
}

export function isGuardErrorDenied(context: BrowserContext): boolean {
  const state = guardStateFor(context);
  return Boolean(state.denied.gets.length || state.denied.posts.length || state.denied.ws.length || state.denied.frames.length);
}

export function guardDeniedSummary(context: BrowserContext): string {
  const state = guardStateFor(context);
  return JSON.stringify(state.denied);
}

export function installReadOnlyGuard(
  context: BrowserContext,
  page?: Page,
  opts: { frontendUrl?: string; apiUrl?: string; noReport?: boolean; allowDocumentDownloadIds?: string[] } = {},
): any {
  const state = guardStateFor(context);
  if (opts.noReport) state.noReport = true;
  if (guardInstalled.has(context)) return state;
  guardInstalled.add(context);
  const frontendUrl = opts.frontendUrl ?? FRONTEND_URL;
  const apiUrl = opts.apiUrl ?? API_URL;
  state.documentDownloadIds = opts.allowDocumentDownloadIds ?? state.documentDownloadIds ?? [];

  const onRoute = async (route: Route) => {
    const request = route.request();
    const url = request.url();
    const method = request.method();
    const parsed = (() => { try { return new URL(url); } catch { return null; } })();
    if (!parsed) {
      recordDenied(state, 'gets', { method, pathNormalized: '/invalid-url' });
      await route.abort('blockedbyclient');
      return;
    }
    if (isStaticPassThrough({ method, url, frontendUrl })) {
      await route.continue();
      return;
    }
    const body = method === 'GET' || method === 'HEAD' ? '' : (request.postData() ?? '');
    const decision = isAllowedApiRequest({
      method, url, frontendUrl, apiUrl, body, state, documentDownloadIds: state.documentDownloadIds,
    });
    if (!decision.allowed) {
      const bucket = method === 'POST' || method === 'PUT' || method === 'PATCH' || method === 'DELETE' ? 'posts' : 'gets';
      recordDenied(state, bucket, { method, pathNormalized: normalizePath(parsed.pathname) });
      await route.fulfill({ status: 451, contentType: 'text/plain', body: 'blocked by W5 read-only guard' });
      return;
    }
    if (decision.kind === 'login') {
      state.loginPosts += 1;
    } else if (decision.kind === 'refresh') {
      state.refreshPosts += 1;
      state.refreshByContext = state.refreshPosts;
    } else if (decision.kind === 'get') {
      recordAllowedGet(state, decision.entry);
    }
    await route.continue();
  };
  context.route('**/*', onRoute);
  if (page) page.route('**/*', onRoute);

  const wsHandler = async (ws: WebSocketRoute) => {
    const url = ws.url();
    const allowed = isAllowedWsUrl(url, frontendUrl, apiUrl);
    if (!allowed.allowed) {
      recordDenied(state, 'ws', { method: 'WS', pathNormalized: normalizePath(new URL(url).pathname).slice(0, 80) });
      await ws.close({ code: 1008, reason: 'blocked by W5 read-only guard' });
      return;
    }
    const server = ws.connectToServer();
    ws.onMessage((message) => {
      const payload = typeof message === 'string' ? message : message.toString();
      const ok = allowed.kind === 'hmr' ? isAllowedHmrClientFrame(payload) : isAllowedAppWsFrame(payload);
      if (!ok) {
        recordDenied(state, 'frames', { method: 'WS', pathNormalized: allowed.kind === 'hmr' ? '/__vite_hmr' : '/api/v1/ws' });
        return;
      }
      server.send(payload);
    });
    server.onMessage((message) => {
      try { ws.send(message); } catch { /* closed */ }
    });
    ws.onClose((code, reason) => { try { server.close({ code, reason }); } catch { /* closed */ } });
    server.onClose((code, reason) => { try { ws.close({ code, reason }); } catch { /* closed */ } });
  };
  const anyContext = context as any;
  if (typeof anyContext.routeWebSocket === 'function') {
    anyContext.routeWebSocket('**', wsHandler).catch(() => undefined);
  }
  if (page && typeof (page as any).routeWebSocket === 'function') {
    (page as any).routeWebSocket('**', wsHandler).catch(() => undefined);
  }
  context.on('close', () => {
    if (state.reported || state.noReport) return;
    try {
      writeGuardReportSnapshot(context, 'matrix', `auto-${state.contextId}`, { autoFlushed: true });
    } catch { /* best effort on close */ }
  });
  return state;
}


function base32Decode(secret: string): Buffer {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  const clean = secret.toUpperCase().replace(/[^A-Z2-7]/g, '');
  let bits = 0;
  let value = 0;
  const out: number[] = [];
  for (const ch of clean) {
    const idx = alphabet.indexOf(ch);
    if (idx < 0) continue;
    value = (value << 5) | idx;
    bits += 5;
    if (bits >= 8) {
      out.push((value >>> (bits - 8)) & 0xff);
      bits -= 8;
    }
  }
  return Buffer.from(out);
}

export function generateTotp(secret: string, nowMs = Date.now()): string {
  const counter = Math.floor(nowMs / 1000 / 30);
  const buf = Buffer.alloc(8);
  buf.writeUInt32BE(Math.floor(counter / 0x100000000), 0);
  buf.writeUInt32BE(counter >>> 0, 4);
  const digest = createHmac('sha1', base32Decode(secret)).update(buf).digest();
  const offset = digest[digest.length - 1] & 0x0f;
  const code = ((digest[offset] & 0x7f) << 24) | ((digest[offset + 1] & 0xff) << 16) | ((digest[offset + 2] & 0xff) << 8) | (digest[offset + 3] & 0xff);
  return String(code % 1_000_000).padStart(6, '0');
}

function parseSetCookie(header: string, secureDefault: boolean): Cookie | null {
  const parts = header.split(';').map((p) => p.trim());
  const [nameValue, ...attrs] = parts;
  const eq = nameValue.indexOf('=');
  if (eq <= 0) return null;
  const cookie: Cookie = {
    name: nameValue.slice(0, eq).trim(),
    value: nameValue.slice(eq + 1).trim(),
    domain: new URL(FRONTEND_URL).hostname,
    path: '/',
    httpOnly: false,
    secure: secureDefault,
    sameSite: 'Lax',
    expires: -1,
  };
  for (const attr of attrs) {
    const [rawKey, ...rawVal] = attr.split('=');
    const key = rawKey.trim().toLowerCase();
    const val = rawVal.join('=').trim();
    if (key === 'path' && val) cookie.path = val;
    if (key === 'httponly') cookie.httpOnly = true;
    if (key === 'secure') cookie.secure = true;
    if (key === 'samesite') {
      const same = val.toLowerCase();
      cookie.sameSite = same === 'strict' ? 'Strict' : same === 'none' ? 'None' : 'Lax';
    }
  }
  return cookie;
}

async function authenticate(
  context: BrowserContext,
  request: APIRequestContext,
  email: string,
  password: string,
  allowMfa = false,
  options: { readOnlyGuard?: boolean } = {},
): Promise<CachedAuth> {
  if (options.readOnlyGuard === false && isClosureMode()) {
    throw new Error('readOnlyGuard:false is not allowed in closure mode');
  }
  const useGuard = options.readOnlyGuard !== false;
  if (useGuard) installReadOnlyGuard(context);
  const state = useGuard ? guardStateFor(context) : null;
  const key = `${email}|${API_URL}`;
  const cached = authCache.get(key);
  if (cached) {
    await context.addCookies(cached.cookies);
    if (cached.patient) await seedPatient(context, cached.patient);
    return cached;
  }
  if (state && state.loginPosts >= 1) {
    throw new Error('read-only guard: second login POST denied');
  }
  const body = new URLSearchParams({ username: email, password, grant_type: 'password' });
  let response = await request.post(`${API_URL}/auth/login`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: body.toString(),
  });
  if (!response.ok()) {
    const status = response.status();
    const payload = await response.json().catch(() => ({} as Record<string, unknown>));
    if (allowMfa && status === 401 && payload.detail === 'mfa_required') {
      if (payload.enrollment_needed === true) {
        throw new Error('read-only guard: synthetic SYSTEM_ADMIN must be pre-enrolled for TOTP MFA');
      }
      const totpSecret = process.env.HA_SYSTEM_TOTP_SECRET;
      if (!totpSecret) throw new Error('read-only guard: HA_SYSTEM_TOTP_SECRET required for SYSTEM_ADMIN MFA verify');
      const verify = await request.post(`${API_URL}/auth/mfa/verify`, {
        data: { mfa_token: payload.mfa_token, code: generateTotp(totpSecret) },
      });
      expect(verify.ok(), `SYSTEM_ADMIN MFA verify failed: ${verify.status()}`).toBeTruthy();
      response = verify;
    } else {
      throw new Error(`login failed: ${status}`);
    }
  }
  const secureDefault = FRONTEND_URL.startsWith('https://');
  const cookies = response.headersArray()
    .filter((h) => h.name.toLowerCase() === 'set-cookie')
    .map((h) => parseSetCookie(h.value, secureDefault))
    .filter((c): c is Cookie => c !== null);
  await context.addCookies(cookies);
  if (state) {
    state.loginPosts += 1;
    if (process.env.HA_SYSTEM_EMAIL && email === process.env.HA_SYSTEM_EMAIL) state.distinctUserIpUa.systemAdmin += 1;
    else state.distinctUserIpUa.demo += 1;
    state.distinctUserIpUa.total += 1;
  }
  const list = await request.get(`${API_URL}/patients?limit=1`);
  expect(list.ok(), 'demo patient lookup failed').toBeTruthy();
  const data = await list.json();
  const patient = data.items?.[0];
  expect(patient, 'demo seed returned no patient').toBeTruthy();
  if (patient) await seedPatient(context, patient);
  const entry: CachedAuth = { cookies, patient };
  authCache.set(key, entry);
  return entry;
}

async function seedPatient(context: BrowserContext, patient: Record<string, unknown>) {
  await context.addInitScript((p) => {
    try {
      localStorage.setItem('patient-storage', JSON.stringify({ state: { patients: [p], currentPatient: p }, version: 0 }));
    } catch { /* ignore */ }
  }, patient);
}

export async function loginDemo(
  context: BrowserContext,
  request: APIRequestContext,
  options: { readOnlyGuard?: boolean } = {},
) {
  const email = process.env.HA_DEMO_EMAIL;
  const password = process.env.HA_DEMO_PASSWORD;
  if (!email || !password) {
    throw new Error('HA_DEMO_EMAIL and HA_DEMO_PASSWORD must be set for UX matrix runs (CI env only).');
  }
  return authenticate(context, request, email, password, false, options);
}

export async function loginSystemAdmin(context: BrowserContext, request: APIRequestContext) {
  const email = process.env.HA_SYSTEM_EMAIL;
  const password = process.env.HA_SYSTEM_PASSWORD;
  if (!email || !password) {
    if (isClosureMode()) throw new Error('HA_SYSTEM_EMAIL/HA_SYSTEM_PASSWORD required in closure mode');
    return false;
  }
  await authenticate(context, request, email, password, true);
  return true;
}

export async function setDark(page: Page, dark: boolean) {
  await page.evaluate((isDark) => {
    document.documentElement.classList.toggle('dark', isDark);
    document.documentElement.dataset.theme = isDark ? 'dark' : 'light';
    localStorage.setItem('theme', isDark ? 'dark' : 'light');
  }, dark);
}

export async function measureMainOverflow(page: Page) {
  return page.evaluate(() => {
    const main = document.querySelector('main') || document.body;
    return {
      mainScrollWidth: main.scrollWidth,
      mainClientWidth: main.clientWidth,
      docScrollWidth: document.documentElement.scrollWidth,
      docClientWidth: document.documentElement.clientWidth,
    };
  });
}

export async function assertNoMainOverflow(page: Page) {
  const m = await measureMainOverflow(page);
  expect(m.mainScrollWidth, 'main content overflows horizontally').toBeLessThanOrEqual(m.mainClientWidth + 1);
  return m;
}

export async function stabilizeForVisualAudit(page: Page) {
  await page.addStyleTag({
    content: '*, *::before, *::after { animation: none !important; transition: none !important; scroll-behavior: auto !important; }',
  }).catch(() => undefined);
  await page.evaluate(() => {
    for (const animation of document.getAnimations()) {
      try { animation.cancel(); } catch { /* ignore */ }
    }
  }).catch(() => undefined);
  await page.waitForTimeout(40);
}

export async function axeViolations(page: Page) {
  await stabilizeForVisualAudit(page);
  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  return results.violations;
}

export async function seriousAxeViolations(page: Page) {
  if (process.env.UX_MUTATE_DISABLE_DETECTOR === '1') return [];
  const all = await axeViolations(page);
  return all.filter((v) => v.impact === 'serious' || v.impact === 'critical');
}

export async function assertAllowedGet(request: APIRequestContext, path: string) {
  const url = `${API_URL}${path.startsWith('/') ? path : `/${path}`}`;
  const decision = isAllowedApiRequest({ method: 'GET', url, frontendUrl: FRONTEND_URL, apiUrl: API_URL, state: newGuardState() });
  expect(decision.allowed, `GET ${path} must be allowlisted`).toBeTruthy();
  return request.get(url);
}

export function guardPolicyEntry(template: string) {
  return findAllowlistEntry('GET', template);
}

export type PerfApiGroup = {
  path: string;
  count: number;
  totalDurationMs: number;
  maxDurationMs: number;
};

export type PerfRouteRun = {
  wallToNetworkIdleMs: number;
  ttfbMs: number;
  domContentLoadedMs: number;
  loadEventEndMs: number;
  lcpMs: number | null;
  longTaskCount: number;
  longTaskTotalMs: number;
  longTaskMaxMs: number;
  apiRequestCount: number;
  apiTotalDurationMs: number;
  apiMaxDurationMs: number;
  resourceCount: number;
  apiGroups: PerfApiGroup[];
};

export const PERF_SETTLE_MS = 300;

const roundPerf = (value: number) => Math.round(value * 10) / 10;

export function normalizeApiPath(pathname: string): string {
  return pathname
    .replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, ':id')
    .replace(/[0-9A-HJKMNP-TV-Z]{26}/gi, ':id')
    .replace(/\/\d+(?=\/|$)/g, '/:id');
}

export async function installPerfCapture(context: BrowserContext): Promise<void> {
  await context.addInitScript(() => {
    try {
      performance.setResourceTimingBufferSize(3000);
    } catch {
      /* ignore */
    }
    const capture = {
      lcp: [] as Array<{ startTime: number; size: number }>,
      longTasks: [] as Array<{ startTime: number; duration: number }>,
    };
    (window as unknown as { __uxPerfCapture?: typeof capture }).__uxPerfCapture = capture;
    try {
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          capture.lcp.push({ startTime: entry.startTime, size: Number((entry as PerformanceEntry & { size?: number }).size || 0) });
        }
      }).observe({ type: 'largest-contentful-paint', buffered: true });
    } catch {
      /* unsupported */
    }
    try {
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          capture.longTasks.push({ startTime: entry.startTime, duration: entry.duration });
        }
      }).observe({ type: 'longtask', buffered: true });
    } catch {
      /* unsupported */
    }
  });
}

export async function measurePerfNavigation(
  page: Page,
  path: string,
  options: { reload?: boolean; settleMs?: number } = {},
): Promise<{ run: PerfRouteRun; slowestApiPath: string | null }> {
  const settleMs = options.settleMs ?? PERF_SETTLE_MS;
  const startedAt = Date.now();
  if (options.reload) {
    await page.reload({ waitUntil: 'networkidle', timeout: 30_000 });
  } else {
    await page.goto(path, { waitUntil: 'networkidle', timeout: 30_000 });
  }
  const wallToNetworkIdleMs = Date.now() - startedAt;
  await page.waitForTimeout(settleMs);
  const raw = await page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
    const capture = ((window as unknown as { __uxPerfCapture?: { lcp: Array<{ startTime: number }>; longTasks: Array<{ startTime: number; duration: number }> } }).__uxPerfCapture)
      || { lcp: [], longTasks: [] };
    const api: Array<{ path: string; duration: number }> = [];
    const resources = performance.getEntriesByType('resource') as PerformanceResourceTiming[];
    for (const resource of resources) {
      try {
        const url = new URL(resource.name);
        if (url.pathname.startsWith('/api/v1/')) api.push({ path: url.pathname, duration: resource.duration });
      } catch {
        /* ignore malformed resource URL */
      }
    }
    return {
      nav: nav ? {
        requestStart: nav.requestStart,
        responseStart: nav.responseStart,
        domContentLoadedEventEnd: nav.domContentLoadedEventEnd,
        loadEventEnd: nav.loadEventEnd,
      } : null,
      lcpStartTimes: capture.lcp.map((entry) => entry.startTime),
      longTasks: capture.longTasks.map((entry) => ({ duration: entry.duration })),
      api,
      resourceCount: resources.length,
    };
  });

  const groups = new Map<string, { count: number; totalDurationMs: number; maxDurationMs: number }>();
  let slowestApiPath: string | null = null;
  let slowestDuration = -1;
  for (const item of raw.api) {
    const normalized = normalizeApiPath(item.path);
    const group = groups.get(normalized) ?? { count: 0, totalDurationMs: 0, maxDurationMs: 0 };
    group.count += 1;
    group.totalDurationMs += item.duration;
    group.maxDurationMs = Math.max(group.maxDurationMs, item.duration);
    groups.set(normalized, group);
    if (item.duration > slowestDuration) {
      slowestDuration = item.duration;
      slowestApiPath = item.path;
    }
  }
  const apiGroups: PerfApiGroup[] = [...groups.entries()]
    .map(([path, group]) => ({
      path,
      count: group.count,
      totalDurationMs: roundPerf(group.totalDurationMs),
      maxDurationMs: roundPerf(group.maxDurationMs),
    }))
    .sort((a, b) => b.totalDurationMs - a.totalDurationMs);
  const nav = raw.nav;
  const lastLcp = raw.lcpStartTimes.length ? raw.lcpStartTimes[raw.lcpStartTimes.length - 1] : null;
  const longTaskTotalMs = raw.longTasks.reduce((sum, task) => sum + task.duration, 0);
  const longTaskMaxMs = raw.longTasks.reduce((max, task) => Math.max(max, task.duration), 0);
  const apiTotalDurationMs = raw.api.reduce((sum, item) => sum + item.duration, 0);
  const apiMaxDurationMs = raw.api.reduce((max, item) => Math.max(max, item.duration), 0);

  return {
    run: {
      wallToNetworkIdleMs,
      ttfbMs: nav ? roundPerf(Math.max(0, nav.responseStart - nav.requestStart)) : 0,
      domContentLoadedMs: nav ? roundPerf(nav.domContentLoadedEventEnd) : 0,
      loadEventEndMs: nav ? roundPerf(nav.loadEventEnd) : 0,
      lcpMs: lastLcp == null ? null : roundPerf(lastLcp),
      longTaskCount: raw.longTasks.length,
      longTaskTotalMs: roundPerf(longTaskTotalMs),
      longTaskMaxMs: roundPerf(longTaskMaxMs),
      apiRequestCount: raw.api.length,
      apiTotalDurationMs: roundPerf(apiTotalDurationMs),
      apiMaxDurationMs: roundPerf(apiMaxDurationMs),
      resourceCount: raw.resourceCount,
      apiGroups,
    },
    slowestApiPath,
  };
}

function medianNumber(values: Array<number | null>): number | null {
  const sorted = values.filter((value): value is number => typeof value === 'number' && Number.isFinite(value)).sort((a, b) => a - b);
  if (!sorted.length) return null;
  return sorted[Math.floor(sorted.length / 2)];
}

export function medianPerfRuns(runs: PerfRouteRun[]): PerfRouteRun {
  if (!runs.length) throw new Error('medianPerfRuns requires at least one run');
  const medianOf = (key: keyof PerfRouteRun) => medianNumber(runs.map((run) => run[key] as number | null)) ?? 0;
  const groupPaths = [...new Set(runs.flatMap((run) => run.apiGroups.map((group) => group.path)))];
  const apiGroups: PerfApiGroup[] = groupPaths.map((path) => {
    const groups = runs
      .map((run) => run.apiGroups.find((group) => group.path === path))
      .filter((group): group is PerfApiGroup => Boolean(group));
    return {
      path,
      count: Math.round(medianNumber(groups.map((group) => group.count)) ?? 0),
      totalDurationMs: roundPerf(medianNumber(groups.map((group) => group.totalDurationMs)) ?? 0),
      maxDurationMs: roundPerf(medianNumber(groups.map((group) => group.maxDurationMs)) ?? 0),
    };
  }).sort((a, b) => b.totalDurationMs - a.totalDurationMs);
  const lcpMedian = medianNumber(runs.map((run) => run.lcpMs));
  return {
    wallToNetworkIdleMs: roundPerf(medianOf('wallToNetworkIdleMs')),
    ttfbMs: roundPerf(medianOf('ttfbMs')),
    domContentLoadedMs: roundPerf(medianOf('domContentLoadedMs')),
    loadEventEndMs: roundPerf(medianOf('loadEventEndMs')),
    lcpMs: lcpMedian == null ? null : roundPerf(lcpMedian),
    longTaskCount: Math.round(medianOf('longTaskCount')),
    longTaskTotalMs: roundPerf(medianOf('longTaskTotalMs')),
    longTaskMaxMs: roundPerf(medianOf('longTaskMaxMs')),
    apiRequestCount: Math.round(medianOf('apiRequestCount')),
    apiTotalDurationMs: roundPerf(medianOf('apiTotalDurationMs')),
    apiMaxDurationMs: roundPerf(medianOf('apiMaxDurationMs')),
    resourceCount: Math.round(medianOf('resourceCount')),
    apiGroups,
  };
}

export async function measureDirectApi(
  context: BrowserContext,
  apiPath: string,
  label: string,
  runs = 3,
): Promise<{ path: string; status: number; runsMs: number[]; medianMs: number }> {
  const runsMs: number[] = [];
  let status = 0;
  for (let i = 0; i < runs; i += 1) {
    const startedAt = Date.now();
    const response = await context.request.get(`${API_URL}${apiPath}`);
    await response.body();
    status = response.status();
    expect(response.ok(), `direct API ${label} failed: ${status}`).toBeTruthy();
    runsMs.push(Date.now() - startedAt);
  }
  const sorted = [...runsMs].sort((a, b) => a - b);
  return { path: label, status, runsMs, medianMs: sorted[Math.floor(sorted.length / 2)] };
}
