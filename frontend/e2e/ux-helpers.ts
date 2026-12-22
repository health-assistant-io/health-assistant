import { expect, type BrowserContext, type Cookie, type Page, type APIRequestContext } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';

export const FRONTEND_URL = process.env.HA_FRONTEND_URL || 'http://127.0.0.1:5173';
export const API_URL = process.env.HA_API_URL || 'http://127.0.0.1:8000/api/v1';

type CachedAuth = { cookies: Cookie[]; patient?: Record<string, unknown> };
const authCache = new Map<string, CachedAuth>();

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
): Promise<CachedAuth> {
  const key = `${email}|${API_URL}`;
  const cached = authCache.get(key);
  if (cached) {
    await context.addCookies(cached.cookies);
    if (cached.patient) await seedPatient(context, cached.patient);
    return cached;
  }
  const body = new URLSearchParams({ username: email, password, grant_type: 'password' });
  const response = await request.post(`${API_URL}/auth/login`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: body.toString(),
  });
  expect(response.ok(), `demo login failed: ${response.status()}`).toBeTruthy();
  const secureDefault = FRONTEND_URL.startsWith('https://');
  const cookies = response.headersArray()
    .filter((h) => h.name.toLowerCase() === 'set-cookie')
    .map((h) => parseSetCookie(h.value, secureDefault))
    .filter((c): c is Cookie => c !== null);
  await context.addCookies(cookies);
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

export async function loginDemo(context: BrowserContext, request: APIRequestContext) {
  const email = process.env.HA_DEMO_EMAIL;
  const password = process.env.HA_DEMO_PASSWORD;
  if (!email || !password) {
    throw new Error('HA_DEMO_EMAIL and HA_DEMO_PASSWORD must be set for UX matrix runs (CI env only).');
  }
  return authenticate(context, request, email, password);
}

export async function loginSystemAdmin(context: BrowserContext, request: APIRequestContext) {
  const email = process.env.HA_SYSTEM_EMAIL;
  const password = process.env.HA_SYSTEM_PASSWORD;
  if (!email || !password) return false;
  await authenticate(context, request, email, password);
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

export async function axeViolations(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  return results.violations;
}

export async function seriousAxeViolations(page: Page) {
  // Deliberate detector-disabled path for the mutation harness (test:ux:mutate).
  if (process.env.UX_MUTATE_DISABLE_DETECTOR === '1') return [];
  const all = await axeViolations(page);
  return all.filter((v) => v.impact === 'serious' || v.impact === 'critical');
}
