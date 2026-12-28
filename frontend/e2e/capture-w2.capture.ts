/**
 * Plan 0023 W2 — guarded evidence capture for navigation IA and admin shell
 * consolidation.
 *
 * Fail-closed gates:
 * - HA_CAPTURE_INSTANCE must equal neuronection_health_demo;
 * - GET /api/v1/config/public must report demo_mode === true;
 * - the seeded synthetic dataset marker (patient MRN matching /^DEMO-\d+$/)
 *   must be present;
 * - before every screenshot patient identity and account/user email/name
 *   fields are masked in the DOM and an assertion fails closed on any
 *   unmasked occurrence;
 * - manifest/provenance/README/hashes and records are scanned for the
 *   secret-bearing W2 env values and email/UUID/token patterns (no network,
 *   console, localStorage, token or header dumps are written);
 * - scenes skipped by viewport bounds are recorded in manifest.skippedScenes.
 */
import { test, expect, type Page, type BrowserContext, type APIRequestContext } from '@playwright/test';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';

import {
  API_URL,
  FRONTEND_URL,
  loginDemo,
  loginSystemAdmin,
  setDark,
  stabilizeForVisualAudit,
  writeGuardReportSnapshot,
  isGuardErrorDenied,
  guardDeniedSummary,
  setGuardDocumentDownloadIds,
} from './ux-helpers';
import {
  assertCapturePathContained,
  assertDemoMode,
  assertEvidenceDirScanned,
  assertNoSecretsInRecord,
  loadArtifactPatterns,
} from './artifact-guard.mjs';

test.use({ screenshot: 'off', video: 'off', trace: 'off' });

const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const FRONTEND_ROOT = resolve(HERE, '..');
const DEFAULT_EVIDENCE_ROOT = resolve(
  FRONTEND_ROOT,
  '../../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w2-2026-12-28',
);
const DEMO_INSTANCE = 'neuronection_health_demo';
const SYNTHETIC_MARKER = /^DEMO-\d+$/;
const MASKED_FIELDS = [
  'patient.name',
  'patient.mrn',
  'patient.birth_date',
  'patient.age',
  'account.email',
  'account.name',
];
const MIN_MASK_TOKEN_LENGTH = 2;
const MASK_REQUIRED_SCENES = new Set(['nav-care-directory']);
const MONTHS_LONG = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];
const MONTHS_SHORT = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
];

type Viewport = { name: string; width: number; height: number };
const VIEWPORTS: Viewport[] = [
  { name: 'phone-390', width: 390, height: 844 },
  { name: 'tablet-768', width: 768, height: 1024 },
  { name: 'laptop-1366', width: 1366, height: 768 },
  { name: 'desktop-1920', width: 1920, height: 1080 },
  { name: 'wide-2560', width: 2560, height: 1440 },
];
const THEMES = ['light', 'dark'] as const;

type CaptureScene = {
  name: string;
  path: string;
  state: string;
  system?: boolean;
  maxWidth?: number;
  minWidth?: number;
  viewports?: string[];
  readySelector?: string;
  prepare?: (page: Page) => Promise<void>;
};

function assertW2CaptureEnv() {
  const instance = String(process.env.HA_CAPTURE_INSTANCE ?? '').trim();
  if (instance !== DEMO_INSTANCE) {
    throw new Error('capture-w2: HA_CAPTURE_INSTANCE must equal neuronection_health_demo');
  }
  if (!process.env.HA_FRONTEND_URL || !process.env.HA_API_URL) {
    throw new Error('capture-w2: HA_FRONTEND_URL and HA_API_URL are required');
  }
  return { instance };
}

function assertW2SyntheticDataset(patients: Array<Record<string, any>>) {
  const marker = patients.find(
    (patient) => typeof patient?.mrn === 'string' && SYNTHETIC_MARKER.test(patient.mrn),
  );
  if (!marker) {
    throw new Error('capture-w2: seeded synthetic dataset marker (DEMO-####) not found');
  }
  return marker;
}

function patientName(patient: Record<string, any>): string {
  const given = Array.isArray(patient?.name?.given) ? patient.name.given.join(' ') : '';
  const family = patient?.name?.family ?? '';
  return `${given} ${family}`.trim() || String(patient?.name?.text ?? '').trim();
}

function addMaskToken(tokens: string[], value: unknown) {
  if (typeof value !== 'string') return;
  const trimmed = value.trim();
  if (trimmed.length >= MIN_MASK_TOKEN_LENGTH) tokens.push(trimmed);
}

function dateMaskTokens(raw: unknown): string[] {
  if (typeof raw !== 'string') return [];
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw.trim());
  if (!match) return raw.trim() ? [raw.trim()] : [];
  const [, rawYear, rawMonth, rawDay] = match;
  const year = Number(rawYear);
  const month = Number(rawMonth);
  const day = Number(rawDay);
  const monthIndex = month - 1;
  const monthLong = MONTHS_LONG[monthIndex];
  const monthShort = MONTHS_SHORT[monthIndex];
  const bareMonth = String(month);
  const bareDay = String(day);
  const date = new Date(Date.UTC(year, monthIndex, day));
  const tokens = [
    raw.trim(),
    `${year}/${rawMonth}/${rawDay}`,
    `${bareMonth}/${bareDay}/${year}`,
    `${rawMonth}/${rawDay}/${year}`,
    `${bareDay}/${bareMonth}/${year}`,
    `${rawDay}/${rawMonth}/${year}`,
  ];
  if (monthLong && monthShort) {
    tokens.push(
      `${monthLong} ${day}, ${year}`,
      `${monthLong} ${rawDay}, ${year}`,
      `${day} ${monthLong} ${year}`,
      `${rawDay} ${monthLong} ${year}`,
      `${monthShort} ${day}, ${year}`,
      `${day} ${monthShort} ${year}`,
    );
  }
  for (const locale of ['en-US', 'en-GB']) {
    try {
      tokens.push(date.toLocaleDateString(locale, { timeZone: 'UTC' }));
      tokens.push(date.toLocaleDateString(locale, { timeZone: 'UTC', month: 'long', day: 'numeric', year: 'numeric' }));
      tokens.push(date.toLocaleDateString(locale, { timeZone: 'UTC', month: 'short', day: 'numeric', year: 'numeric' }));
    } catch {
      /* ignore locale formatting failures */
    }
  }
  return tokens;
}

function ageMaskTokens(raw: unknown): string[] {
  if (typeof raw !== 'string' || !raw.trim()) return [];
  const birthDate = new Date(raw);
  if (Number.isNaN(birthDate.getTime())) return [];
  const today = new Date();
  let age = today.getFullYear() - birthDate.getFullYear();
  const monthDelta = today.getMonth() - birthDate.getMonth();
  if (monthDelta < 0 || (monthDelta === 0 && today.getDate() < birthDate.getDate())) age -= 1;
  if (age < 2) {
    const months = (today.getFullYear() - birthDate.getFullYear()) * 12 + (today.getMonth() - birthDate.getMonth());
    return [months === 1 ? '1 month' : `${months} months`];
  }
  return [`${age} years`];
}

function collectPatientMaskTokens(patients: Array<Record<string, any>>): string[] {
  const tokens: string[] = [];
  for (const patient of patients) {
    const given = Array.isArray(patient?.name?.given) ? patient.name.given : [];
    const family = patient?.name?.family;
    const nameText = patient?.name?.text;
    addMaskToken(tokens, patientName(patient));
    addMaskToken(tokens, given.join(' '));
    for (const part of given) addMaskToken(tokens, part);
    addMaskToken(tokens, family);
    addMaskToken(tokens, nameText);
    addMaskToken(tokens, patient?.mrn);
    const birthDate = patient?.birth_date;
    if (typeof birthDate === 'string') {
      addMaskToken(tokens, birthDate);
      for (const token of dateMaskTokens(birthDate)) addMaskToken(tokens, token);
      for (const token of ageMaskTokens(birthDate)) addMaskToken(tokens, token);
    }
  }
  return tokens;
}

async function collectAccountMaskTokens(
  request: APIRequestContext,
  envEmails: Array<string | undefined>,
): Promise<string[]> {
  const tokens: string[] = [];
  for (const email of envEmails) addMaskToken(tokens, email);
  try {
    const res = await request.get(`${API_URL}/me/access`);
    if (res.ok()) {
      const body = await res.json();
      addMaskToken(tokens, body?.user?.email);
      addMaskToken(tokens, body?.user?.full_name);
    }
  } catch {
    /* env emails remain as account tokens */
  }
  return tokens;
}

function normalizeMaskTokens(tokens: string[]): string[] {
  const unique = new Map<string, string>();
  for (const token of tokens) {
    const lowered = String(token ?? '').trim().toLowerCase();
    if (lowered.length >= MIN_MASK_TOKEN_LENGTH) unique.set(lowered, lowered);
  }
  return [...unique.values()].sort((a, b) => b.length - a.length);
}

async function maskSensitiveIdentity(page: Page, tokens: string[]): Promise<{ marked: number }> {
  const normalized = normalizeMaskTokens(tokens);
  if (normalized.length === 0) {
    throw new Error('capture-w2: identity tokens unavailable; refusing to capture');
  }
  return page.evaluate((values: string[]) => {
    const matches = (value: string | null | undefined): boolean => {
      if (typeof value !== 'string' || !value) return false;
      const lower = value.toLowerCase();
      return values.some((token) => lower.includes(token));
    };
    const visibleWrapper = (el: Element): Element => {
      if (el.tagName === 'OPTION') return el.closest('select') ?? el.parentElement ?? el;
      return el;
    };
    const attrNames = ['title', 'alt', 'aria-label', 'aria-valuetext', 'placeholder'];
    const isInput = (el: Element): el is HTMLInputElement => el instanceof HTMLInputElement;
    const isTextArea = (el: Element): el is HTMLTextAreaElement => el instanceof HTMLTextAreaElement;
    const isSelect = (el: Element): el is HTMLSelectElement => el instanceof HTMLSelectElement;

    document.querySelectorAll('[data-w2-mask="true"]').forEach((el) => el.removeAttribute('data-w2-mask'));
    const toMark = new Set<Element>();

    const textWalker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (textWalker.nextNode()) {
      const node = textWalker.currentNode as Text;
      if (matches(node.nodeValue)) {
        const el = node.parentElement;
        if (el) toMark.add(visibleWrapper(el));
      }
    }

    for (const el of Array.from(document.body.querySelectorAll<HTMLElement>('*'))) {
      let matched = false;
      for (const attr of attrNames) {
        if (el.hasAttribute(attr) && matches(el.getAttribute(attr))) {
          matched = true;
          break;
        }
      }
      if (!matched && el.hasAttribute('value') && !isInput(el) && !isTextArea(el) && !isSelect(el)) {
        if (matches(el.getAttribute('value'))) matched = true;
      }
      if (!matched && isInput(el)) {
        if (matches(el.value) || matches(el.getAttribute('value'))) matched = true;
      } else if (!matched && isTextArea(el)) {
        if (matches(el.value) || matches(el.getAttribute('value'))) matched = true;
      } else if (!matched && isSelect(el)) {
        if (matches(el.value)) matched = true;
        if (!matched) {
          for (const option of Array.from(el.options)) {
            if (matches(option.text) || matches(option.value)) {
              matched = true;
              break;
            }
          }
        }
      }
      if (matched) toMark.add(visibleWrapper(el));
    }

    for (const el of toMark) el.setAttribute('data-w2-mask', 'true');
    const marked = document.querySelectorAll('[data-w2-mask="true"]').length;

    const leaks = new Set<string>();
    const isCovered = (el: Element | null): boolean => Boolean(el && el.closest('[data-w2-mask="true"]'));
    const emailPattern = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/;
    let emailLeak = false;
    const checkEmailValue = (value: string | null | undefined, covered: boolean) => {
      if (!covered && typeof value === 'string' && emailPattern.test(value)) emailLeak = true;
    };
    const verifyWalker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (verifyWalker.nextNode()) {
      const node = verifyWalker.currentNode as Text;
      const covered = isCovered(node.parentElement);
      if (matches(node.nodeValue) && !covered) leaks.add('text');
      checkEmailValue(node.nodeValue, covered);
    }
    for (const el of Array.from(document.body.querySelectorAll<HTMLElement>('*'))) {
      const covered = isCovered(el);
      for (const attr of attrNames) {
        if (el.hasAttribute(attr)) {
          const value = el.getAttribute(attr);
          if (matches(value) && !covered) leaks.add(`attr:${attr}`);
          checkEmailValue(value, covered);
        }
      }
      if (el.hasAttribute('value')) {
        const value = el.getAttribute('value');
        if (matches(value) && !covered) leaks.add('attr:value');
        checkEmailValue(value, covered);
      }
      if (isInput(el) || isTextArea(el)) {
        if (matches(el.value) && !covered) leaks.add('form:value');
        checkEmailValue(el.value, covered);
      } else if (isSelect(el)) {
        if (matches(el.value) && !covered) leaks.add('form:select');
        checkEmailValue(el.value, covered);
        for (const option of Array.from(el.options)) {
          if ((matches(option.text) || matches(option.value)) && !covered) {
            leaks.add('form:option');
          }
          checkEmailValue(option.text, covered);
          checkEmailValue(option.value, covered);
        }
      }
    }
    if (emailLeak) {
      throw new Error('capture-w2: unmasked email-like text detected');
    }
    if (leaks.size > 0) {
      throw new Error(`capture-w2: unmasked identity detected (${leaks.size} surface(s))`);
    }
    return { marked };
  }, normalized);
}

function sha256File(path: string): string {
  return createHash('sha256').update(readFileSync(path)).digest('hex');
}

test('capture-w2 guarded navigation/admin evidence', async ({ browser, context, page, request }) => {
  test.setTimeout(60_000 * 60);
  const captureStartedAt = Date.now();
  const { instance } = assertW2CaptureEnv();
  const outRoot = process.env.HA_CAPTURE_OUT || DEFAULT_EVIDENCE_ROOT;
  mkdirSync(DEFAULT_EVIDENCE_ROOT, { recursive: true });
  const evidenceRoot = assertCapturePathContained(outRoot, DEFAULT_EVIDENCE_ROOT);
  mkdirSync(evidenceRoot, { recursive: true });

  const cfgRes = await request.get(`${API_URL}/config/public`);
  if (!cfgRes.ok()) throw new Error('capture-w2: config/public unavailable');
  const demo = assertDemoMode(await cfgRes.json(), { instance, env: process.env });

  await loginDemo(context, request);
  const sysContext = await browser.newContext({ baseURL: FRONTEND_URL, serviceWorkers: 'block' });
  const sysPage = await sysContext.newPage();
  const sysOk = await loginSystemAdmin(sysContext, sysContext.request);
  if (!sysOk) throw new Error('capture-w2: HA_SYSTEM_* required');

  const patientsRes = await context.request.get(`${API_URL}/patients?limit=100`);
  if (!patientsRes.ok()) throw new Error('capture-w2: patients lookup failed');
  const patientsBody = await patientsRes.json();
  const patients: Array<Record<string, any>> = Array.isArray(patientsBody)
    ? patientsBody
    : patientsBody?.items ?? patientsBody?.data ?? [];
  const datasetPatient = assertW2SyntheticDataset(patients);

  const patientTokens = collectPatientMaskTokens(patients);
  const demoAccountTokens = await collectAccountMaskTokens(context.request, [
    process.env.HA_DEMO_EMAIL,
  ]);
  const systemAccountTokens = await collectAccountMaskTokens(sysContext.request, [
    process.env.HA_SYSTEM_EMAIL,
  ]);
  const sharedTokens = [
    ...patientTokens,
    ...demoAccountTokens,
    process.env.HA_DEMO_EMAIL,
    process.env.HA_SYSTEM_EMAIL,
    ...systemAccountTokens,
  ].filter((token): token is string => typeof token === 'string');
  if (normalizeMaskTokens(sharedTokens).length === 0) {
    throw new Error('capture-w2: identity tokens unavailable; refusing to capture');
  }
  const dataset = {
    instance,
    demoMode: demo.demoMode,
    synthetic: true,
    marker: 'DEMO-####',
    patientCount: patients.length,
  };
  void datasetPatient;

  setGuardDocumentDownloadIds(context, []);

  const scenes: CaptureScene[] = [
    {
      name: 'nav-care-directory',
      path: '/patients',
      state: 'care-directory-expanded',
      minWidth: 1024,
      readySelector: '#app-sidebar-nav [data-as-nav-item][aria-current="page"]',
      prepare: async (p) => {
        await p.locator('#app-sidebar-nav [data-as-nav-item][aria-expanded="true"]').first().waitFor({
          state: 'visible',
          timeout: 10_000,
        });
      },
    },
    {
      name: 'drawer-care-directory',
      path: '/patients',
      state: 'drawer-open',
      maxWidth: 1023,
      prepare: async (p) => {
        const opener = p.getByRole('button', { name: /open sidebar/i }).first();
        await opener.waitFor({ state: 'visible', timeout: 10_000 });
        await opener.click();
        await p.getByRole('dialog').waitFor({ state: 'visible', timeout: 10_000 });
        await p.locator('#app-sidebar-nav [data-as-nav-item][aria-expanded="true"]').first().waitFor({
          state: 'visible',
          timeout: 10_000,
        }).catch(() => undefined);
        await p.waitForTimeout(120);
      },
    },
    {
      name: 'admin-tenant-audit-active',
      path: '/admin/tenant/audit',
      state: 'audit-active',
      viewports: ['phone-390', 'tablet-768', 'laptop-1366'],
      readySelector: 'main h1',
      prepare: async (p) => {
        await p.locator('[data-testid="settings-nav"] [aria-current="page"]').first().waitFor({
          state: 'visible',
          timeout: 10_000,
        }).catch(() => undefined);
      },
    },
    {
      name: 'admin-system-tenants-active',
      path: '/admin/system/tenants',
      state: 'tenants-active',
      system: true,
      viewports: ['phone-390', 'tablet-768', 'laptop-1366'],
      readySelector: 'main h1',
      prepare: async (p) => {
        await p.locator('[data-testid="settings-nav"] [aria-current="page"]').first().waitFor({
          state: 'visible',
          timeout: 10_000,
        }).catch(() => undefined);
      },
    },
  ];

  const activeViewports = process.env.W2_CAPTURE_VIEWPORT_LIMIT
    ? VIEWPORTS.slice(0, Number(process.env.W2_CAPTURE_VIEWPORT_LIMIT))
    : VIEWPORTS;
  const sceneFilter = process.env.W2_CAPTURE_SCENE_FILTER
    ? new RegExp(process.env.W2_CAPTURE_SCENE_FILTER)
    : null;

  const provenance: Array<{
    path: string;
    sha256: string;
    scene: string;
    route: string;
    state: string;
    viewport: string;
    theme: string;
    masked: true;
    maskedFields: string[];
    maskedNodes: number;
  }> = [];
  const skippedScenes: Array<{
    scene: string;
    route: string;
    state: string;
    viewport: string;
    theme: string;
    reason: string;
  }> = [];
  const scenesCaptured = new Set<string>();

  for (const vp of activeViewports) {
    for (const theme of THEMES) {
      for (const scene of scenes) {
        if (sceneFilter && !sceneFilter.test(scene.name)) continue;
        const outOfBounds =
          (scene.maxWidth !== undefined && vp.width > scene.maxWidth)
          || (scene.minWidth !== undefined && vp.width < scene.minWidth)
          || (scene.viewports !== undefined && !scene.viewports.includes(vp.name));
        if (outOfBounds) {
          skippedScenes.push({
            scene: scene.name,
            route: scene.path,
            state: scene.state,
            viewport: vp.name,
            theme,
            reason: 'bounds',
          });
          continue;
        }
        const p = scene.system ? sysPage : page;
        await p.setViewportSize({ width: vp.width, height: vp.height });
        await p.goto(scene.path, { waitUntil: 'domcontentloaded', timeout: 20_000 });
        const readySelector = scene.readySelector ?? 'main h1';
        const readyLocator = p.locator(readySelector).first();
        await readyLocator.waitFor({ state: 'visible', timeout: 20_000 });
        await p.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
        await readyLocator.waitFor({ state: 'visible', timeout: 20_000 });
        await p.waitForTimeout(200);
        await setDark(p, theme === 'dark');
        await p.waitForTimeout(120);
        if (scene.prepare) await scene.prepare(p);

        const { marked } = await maskSensitiveIdentity(p, sharedTokens);
        if (MASK_REQUIRED_SCENES.has(scene.name) && marked === 0) {
          throw new Error(`capture-w2: scene ${scene.name} expected masked identity but masked 0 nodes`);
        }
        await stabilizeForVisualAudit(p);
        const subdir = resolve(evidenceRoot, 'captures', `${vp.name}-${theme}`);
        mkdirSync(subdir, { recursive: true });
        const filename = `${scene.name}.png`;
        const abs = assertCapturePathContained(resolve(subdir, filename), evidenceRoot);
        await p.screenshot({
          path: abs,
          mask: marked > 0 ? [p.locator('[data-w2-mask="true"]')] : [],
        });
        provenance.push({
          path: `captures/${vp.name}-${theme}/${filename}`,
          sha256: sha256File(abs),
          scene: scene.name,
          route: scene.path,
          state: scene.state,
          viewport: vp.name,
          theme,
          masked: true,
          maskedFields: MASKED_FIELDS,
          maskedNodes: marked,
        });
        scenesCaptured.add(scene.name);
        if (scene.name === 'drawer-care-directory') {
          await p.keyboard.press('Escape').catch(() => undefined);
          await p.waitForTimeout(100);
        }
      }
    }
  }

  const patterns = loadArtifactPatterns();
  const provenancePath = resolve(evidenceRoot, 'capture-provenance.json');
  assertNoSecretsInRecord(provenance, { file: 'capture-provenance.json', patterns });
  writeFileSync(provenancePath, `${JSON.stringify(provenance, null, 2)}\n`);
  const manifest = {
    spec: 'capture-w2.capture.ts',
    instance,
    demoMode: demo.demoMode,
    dataset,
    maskedFields: MASKED_FIELDS,
    scenes: [...scenesCaptured].sort(),
    sceneMeta: scenes.map((scene) => ({
      name: scene.name,
      route: scene.path,
      state: scene.state,
      bounds: {
        ...(scene.minWidth !== undefined ? { minWidth: scene.minWidth } : {}),
        ...(scene.maxWidth !== undefined ? { maxWidth: scene.maxWidth } : {}),
        ...(scene.viewports !== undefined ? { viewports: scene.viewports } : {}),
      },
      system: Boolean(scene.system),
    })),
    skippedScenes,
    viewports: activeViewports,
    themes: THEMES,
    captureCount: provenance.length,
    provenancePath: 'capture-provenance.json',
    noNetworkConsoleStorageDumps: true,
    durationMs: Date.now() - captureStartedAt,
    timestamp: new Date().toISOString(),
  };
  assertNoSecretsInRecord(manifest, { file: 'manifest.json', patterns });
  writeFileSync(resolve(evidenceRoot, 'manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`);
  assertEvidenceDirScanned(evidenceRoot, { requireFiles: true });

  writeGuardReportSnapshot(context, 'capture', 'capture-w2-demo');
  writeGuardReportSnapshot(sysContext, 'capture', 'capture-w2-system');
  if (isGuardErrorDenied(context)) throw new Error(`capture guard denied: ${guardDeniedSummary(context)}`);
  if (isGuardErrorDenied(sysContext)) throw new Error(`capture system guard denied: ${guardDeniedSummary(sysContext)}`);
  await sysContext.close();
});

test('capture-w2 masking prove selftest on synthetic fixture', async ({ page }) => {
  const fixtureTokens = [
    ...collectPatientMaskTokens([
      {
        id: 'fixture-1',
        name: { given: ['Avery'], family: 'Synth' },
        mrn: 'FIX-1001',
        birth_date: '1985-04-12',
      },
    ]),
    'avery@example.test',
    'Avery Synth',
    'clinic.owner@example.test',
  ];
  await page.setContent(`<!doctype html><html><body><main>
    <p id="full-name">Avery Synth</p>
    <p id="account-email">avery@example.test</p>
    <label>DOB <input id="dob-input" type="date" value="1985-04-12" /></label>
    <label>MRN <input id="mrn-input" type="text" value="FIX-1001" /></label>
    <p id="non-matching">General settings</p>
  </main></body></html>`);

  const { marked } = await maskSensitiveIdentity(page, fixtureTokens);
  expect(marked).toBeGreaterThan(0);
  const markedIds = await page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-w2-mask="true"]')).map((el) => el.id),
  );
  expect(markedIds).toEqual(expect.arrayContaining([
    'full-name',
    'account-email',
    'dob-input',
    'mrn-input',
  ]));
  expect(markedIds).not.toContain('non-matching');
});

test('capture-w2 unmasked email-like text fails closed', async ({ page }) => {
  await page.setContent('<!doctype html><html><body><main><p id="unknown-email">unknown.person@example.test</p></main></body></html>');
  await expect(maskSensitiveIdentity(page, ['Sentry Token'])).rejects.toThrow(
    'capture-w2: unmasked email-like text detected',
  );
});
