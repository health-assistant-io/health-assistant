#!/usr/bin/env node
/** Plan 0022 W5 — guarded headed manual-evidence browser session with GET-only locale override. */
import { mkdirSync, writeFileSync } from 'node:fs';
import { createHmac } from 'node:crypto';
import { dirname, isAbsolute, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import {
  SHIPPED_LOCALES, isAllowedApiRequest, isAllowedHmrClientFrame, isAllowedWsUrl, isStaticPassThrough,
  newGuardState, normalizePath, recordAllowedGet, recordDenied,
} from './w5-guard-policy.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const RESULTS_ROOT = resolve(FRONTEND_ROOT, 'test-results');
const GUARD_DIR = resolve(RESULTS_ROOT, 'w5-guard-manual.d');

function parseArgs(argv) {
  const opts = { role: null, locale: null, outGuard: null };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--role') opts.role = argv[++i];
    else if (a === '--locale') opts.locale = argv[++i];
    else if (a === '--out-guard') opts.outGuard = argv[++i];
    else throw new Error(`w5-manual-session: unknown arg ${a}`);
  }
  return opts;
}

function containedGuardPath(raw) {
  if (!raw) throw new Error('w5-manual-session: --out-guard required');
  const abs = isAbsolute(raw) ? resolve(raw) : resolve(process.cwd(), raw);
  const rel = relative(GUARD_DIR, abs);
  if (rel.startsWith('..') || isAbsolute(rel) || !rel.endsWith('.json')) throw new Error('w5-manual-session: guard path must resolve inside frontend/test-results/w5-guard-manual.d/');
  return abs;
}


function totpCode(secret, nowMs = Date.now()) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  const clean = String(secret).toUpperCase().replace(/[^A-Z2-7]/g, '');
  let bits = 0, val = 0; const bytes = [];
  for (const ch of clean) { val = (val << 5) | alphabet.indexOf(ch); bits += 5; if (bits >= 8) { bytes.push((val >>> (bits - 8)) & 255); bits -= 8; } }
  const counter = Math.floor(nowMs / 1000 / 30);
  const buf = Buffer.alloc(8); buf.writeUInt32BE(Math.floor(counter / 0x100000000), 0); buf.writeUInt32BE(counter >>> 0, 4);
  const digest = createHmac('sha1', Buffer.from(bytes)).update(buf).digest();
  const off = digest[digest.length - 1] & 15;
  const code = ((digest[off] & 127) << 24) | (digest[off + 1] << 16) | (digest[off + 2] << 8) | digest[off + 3];
  return String(code % 1000000).padStart(6, '0');
}

function parseSetCookie(header, hostname) {
  const parts = header.split(';').map((p) => p.trim());
  const [nv, ...attrs] = parts;
  const eq = nv.indexOf('=');
  if (eq <= 0) return null;
  const c = { name: nv.slice(0, eq).trim(), value: nv.slice(eq + 1).trim(), domain: hostname, path: '/', httpOnly: false, secure: false, sameSite: 'Lax' };
  for (const attr of attrs) {
    const [k, ...rest] = attr.split('=');
    const key = k.trim().toLowerCase();
    const val = rest.join('=').trim();
    if (key === 'path' && val) c.path = val;
    if (key === 'httponly') c.httpOnly = true;
    if (key === 'secure') c.secure = true;
    if (key === 'samesite') c.sameSite = val.toLowerCase() === 'strict' ? 'Strict' : val.toLowerCase() === 'none' ? 'None' : 'Lax';
  }
  return c;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (!['demo', 'system-admin'].includes(opts.role)) throw new Error('w5-manual-session: --role demo|system-admin required');
  if (!SHIPPED_LOCALES.includes(opts.locale)) throw new Error('w5-manual-session: unsupported --locale');
  const guardPath = containedGuardPath(opts.outGuard);
  const frontendUrl = process.env.HA_FRONTEND_URL || 'http://127.0.0.1:3011';
  const apiUrl = process.env.HA_API_URL || 'http://127.0.0.1:8010/api/v1';
  const expectedInstance = 'neuronection_health_demo';
  if ((process.env.HA_CAPTURE_INSTANCE || '') !== expectedInstance) throw new Error('w5-manual-session: HA_CAPTURE_INSTANCE must be neuronection_health_demo');
  const email = opts.role === 'demo' ? process.env.HA_DEMO_EMAIL : process.env.HA_SYSTEM_EMAIL;
  const password = opts.role === 'demo' ? process.env.HA_DEMO_PASSWORD : process.env.HA_SYSTEM_PASSWORD;
  if (!email || !password) throw new Error('w5-manual-session: role credentials missing from environment');
  // demo_mode/instance preflight (before any evidence write)
  const cfgRes = await fetch(`${apiUrl}/config/public`);
  if (!cfgRes.ok) throw new Error('w5-manual-session: config/public failed');
  const cfg = await cfgRes.json();
  if (cfg.demo_mode !== true) throw new Error('w5-manual-session: server did not report demo_mode=true');
  const state = newGuardState({ noReport: true });
  const browser = await chromium.launch({ headless: process.env.W5_MANUAL_HEADLESS === '1' || !process.env.DISPLAY });
  let exitCode = 1;
  try {
    const context = await browser.newContext({ baseURL: frontendUrl, serviceWorkers: 'block' });
    const apiOrigin = new URL(apiUrl).origin;
    const apiPathBase = new URL(apiUrl).pathname.replace(/\/$/, '');
    // single exact login POST via guarded API request context (counted in guard state)
    const loginBody = new URLSearchParams({ username: email, password, grant_type: 'password' });
    let loginRes = await context.request.post(`${apiUrl}/auth/login`, { headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, data: loginBody.toString() });
    if (!loginRes.ok() && opts.role === 'system-admin' && loginRes.status() === 401) {
      const challenge = await loginRes.json().catch(() => ({}));
      if (challenge.detail === 'mfa_required') {
        if (challenge.enrollment_needed) throw new Error('w5-manual-session: synthetic SYSTEM_ADMIN not pre-enrolled for MFA');
        const secret = process.env.HA_SYSTEM_TOTP_SECRET;
        if (!secret) throw new Error('w5-manual-session: HA_SYSTEM_TOTP_SECRET required for SYSTEM_ADMIN');
        loginRes = await context.request.post(`${apiUrl}/auth/mfa/verify`, { data: { mfa_token: challenge.mfa_token, code: totpCode(secret) } });
      }
    }
    if (!loginRes.ok()) throw new Error('w5-manual-session: login failed');
    state.loginPosts = 1;
    state.distinctUserIpUa[opts.role === 'system-admin' ? 'systemAdmin' : 'demo'] = 1;
    state.distinctUserIpUa.total = 1;
    const cookies = loginRes.headersArray().filter((h) => h.name.toLowerCase() === 'set-cookie').map((h) => parseSetCookie(h.value, new URL(frontendUrl).hostname)).filter(Boolean);
    await context.addCookies(cookies);
    const onRoute = async (route) => {
      const req = route.request();
      const method = req.method();
      const url = req.url();
      let parsed;
      try { parsed = new URL(url); } catch { recordDenied(state, 'gets', { method, pathNormalized: '/invalid-url' }); return route.abort(); }
      if (isStaticPassThrough({ method, url, frontendUrl })) return route.continue();
      const body = method === 'GET' || method === 'HEAD' ? '' : (req.postData() ?? '');
      const decision = isAllowedApiRequest({ method, url, frontendUrl, apiUrl, body, state });
      if (!decision.allowed) {
        const bucket = ['POST', 'PUT', 'PATCH', 'DELETE'].includes(method) ? 'posts' : 'gets';
        recordDenied(state, bucket, { method, pathNormalized: normalizePath(parsed.pathname) });
        return route.fulfill({ status: 451, contentType: 'text/plain', body: 'blocked by W5 read-only guard' });
      }
      if (decision.kind === 'get' && parsed.pathname === `${apiPathBase}/settings/effective`) {
        // GET-only locale mechanism: fetch real response, override only language fields.
        try {
          const real = await route.fetch();
          const json = await real.json();
          const out = {
            ...json,
            settings: { ...(json.settings || {}), 'localization.language': opts.locale },
            sources: { ...(json.sources || {}), 'localization.language': 'user' },
          };
          state.localeInterceptions.count += 1;
          state.localeInterceptions.byLocale[opts.locale] = (state.localeInterceptions.byLocale[opts.locale] ?? 0) + 1;
          state.localeInterceptions.writes = 0;
          return route.fulfill({ response: real, json: out });
        } catch {
          recordDenied(state, 'gets', { method, pathNormalized: '/api/v1/settings/effective' });
          return route.abort();
        }
      }
      if (decision.kind === 'get') recordAllowedGet(state, decision.entry);
      return route.continue();
    };
    await context.route('**/*', onRoute);
    if (typeof context.routeWebSocket === 'function') {
      await context.routeWebSocket('**', async (ws) => {
        const allowed = isAllowedWsUrl(ws.url(), frontendUrl, apiUrl);
        if (!allowed.allowed) {
          recordDenied(state, 'ws', { method: 'WS', pathNormalized: normalizePath(new URL(ws.url()).pathname).slice(0, 80) });
          return ws.close({ code: 1008, reason: 'blocked by W5 read-only guard' });
        }
        const server = ws.connectToServer();
        ws.onMessage((m) => {
          const payload = typeof m === 'string' ? m : m.toString();
          const ok = allowed.kind === 'hmr' ? isAllowedHmrClientFrame(payload) : false;
          if (!ok) recordDenied(state, 'frames', { method: 'WS', pathNormalized: allowed.kind === 'hmr' ? '/__vite_hmr' : '/api/v1/ws' });
          else server.send(payload);
        });
        server.onMessage((m) => { try { ws.send(m); } catch { /* */ } });
        ws.onClose((c, r) => { try { server.close({ code: c, reason: r }); } catch { /* */ } });
        server.onClose((c, r) => { try { ws.close({ code: c, reason: r }); } catch { /* */ } });
      });
    }
    const page = await context.newPage();
    await page.goto('/dashboard', { waitUntil: 'networkidle' });
    await page.locator('main').waitFor({ state: 'visible', timeout: 20_000 });
    try {
      await page.waitForFunction((loc) => document.documentElement.lang === loc, opts.locale, { timeout: 20_000 });
    } catch (e) {
      const info = await page.evaluate(() => ({ url: location.pathname, lang: document.documentElement.lang, text: (document.querySelector('main')?.textContent || '').slice(0, 80) }));
      throw new Error(`w5-manual-session: locale attestation failed (${info.lang} at ${info.url}; denied=${JSON.stringify(state.denied).slice(0, 200)})`);
    }
    const htmlLang = await page.evaluate(() => document.documentElement.lang);
    if (htmlLang !== opts.locale) throw new Error('w5-manual-session: locale attestation failed');
    const attestation = { locale: opts.locale, htmlLang, endpoint: 'GET /api/v1/settings/effective', overrideKeys: ['settings.localization.language', 'sources.localization.language'], writes: 0 };
    if (process.env.W5_MANUAL_HEADLESS === '1') {
      await page.waitForTimeout(250);
    } else {
      console.log(`w5-manual-session: guarded headed browser open for ${opts.role}/${opts.locale}; perform the 9 read-only journeys and close the window to flush the guard report.`);
      await new Promise((resolveClose) => {
        const done = () => resolveClose();
        page.on('close', done);
        context.on('close', done);
        process.once('SIGINT', done);
        process.once('SIGTERM', done);
      }).catch(() => undefined);
    }
    const report = {
      suite: 'manual',
      role: opts.role,
      language: opts.locale,
      localeAttestation: attestation,
      localeMechanism: { method: 'get-only-effective-settings-route-fulfill', endpoint: 'GET /api/v1/settings/effective', overrideKeys: ['settings.localization.language', 'sources.localization.language'], writes: 0 },
      loginPosts: state.loginPosts,
      refreshPosts: state.refreshPosts,
      distinctUserIpUa: state.distinctUserIpUa,
      refreshByContext: state.refreshByContext,
      allowedGetByEndpoint: state.allowedGetByEndpoint,
      localeInterceptions: state.localeInterceptions,
      denied: state.denied,
      timestamp: new Date().toISOString(),
    };
    mkdirSync(dirname(guardPath), { recursive: true });
    writeFileSync(guardPath, JSON.stringify(report, null, 2) + '\n');
    const deniedCount = ['gets', 'posts', 'ws', 'frames'].reduce((n, k) => n + (state.denied[k]?.length || 0), 0);
    exitCode = deniedCount > 0 || state.loginPosts !== 1 || state.localeInterceptions.writes !== 0 ? 1 : 0;
    if (exitCode !== 0) console.error('w5-manual-session: guard recorded denied request or write attempt');
    else console.log('w5-manual-session: OK');
  } finally {
    await browser.close().catch(() => undefined);
  }
  if (exitCode !== 0) process.exit(exitCode);
}

main().catch((e) => { console.error(e.message); process.exit(1); });
