/**
 * Plan 0023 W1 — guarded evidence capture for shell/navigation/layout fixes.
 *
 * Fail-closed gates:
 * - HA_CAPTURE_INSTANCE must equal neuronection_health_demo (refuses otherwise);
 * - GET /api/v1/config/public must report demo_mode === true;
 * - the seeded synthetic dataset marker (patient MRN matching /^DEMO-\d+$/)
 *   must be present;
 * - before every screenshot the patient name/MRN/birth_date are masked in the
 *   DOM and an assertion fails closed if any unmasked occurrence remains;
 * - the manifest records only dataset/maskedFields/viewports/themes/scenes and
 *   never network/console/localStorage/token/cookie/header dumps.
 */
import { test, expect, type Page } from '@playwright/test';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';

import {
  API_URL,
  FRONTEND_URL,
  loginDemo,
  loginSystemAdmin,
  setDark,
  stabilizeForVisualAudit,
  writeGuardReportSnapshot,
  guardStateFor,
  isGuardErrorDenied,
  guardDeniedSummary,
  setGuardDocumentDownloadIds,
} from './ux-helpers';
import {
  assertCapturePathContained,
  assertDemoMode,
  assertNoSecretsInRecord,
  loadArtifactPatterns,
} from './artifact-guard.mjs';

test.use({ screenshot: 'off', video: 'off', trace: 'off' });

const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const FRONTEND_ROOT = resolve(HERE, '..');
const DEFAULT_EVIDENCE_ROOT = resolve(
  FRONTEND_ROOT,
  '../../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w1-2026-12-28',
);
const DEMO_INSTANCE = 'neuronection_health_demo';
const SYNTHETIC_MARKER = /^DEMO-\d+$/;
const MASKED_FIELDS = ['patient.name', 'patient.mrn', 'patient.birth_date', 'patient.age'];
const MIN_MASK_TOKEN_LENGTH = 2;
const MASK_REQUIRED_SCENES = new Set([
  'wizard-patient-setup',
  'patient-compact-chrome',
  'popup-patient-select',
]);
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
  system?: boolean;
  maxWidth?: number;
  minWidth?: number;
  readySelector?: string;
  prepare?: (page: Page) => Promise<void>;
};

function assertW1CaptureEnv() {
  const instance = String(process.env.HA_CAPTURE_INSTANCE ?? '').trim();
  if (instance !== DEMO_INSTANCE) {
    throw new Error('capture-w1: HA_CAPTURE_INSTANCE must equal neuronection_health_demo');
  }
  if (!process.env.HA_FRONTEND_URL || !process.env.HA_API_URL) {
    throw new Error('capture-w1: HA_FRONTEND_URL and HA_API_URL are required');
  }
  return { instance };
}

function assertW1SyntheticDataset(patients: Array<Record<string, any>>) {
  const marker = patients.find(
    (patient) => typeof patient?.mrn === 'string' && SYNTHETIC_MARKER.test(patient.mrn),
  );
  if (!marker) {
    throw new Error('capture-w1: seeded synthetic dataset marker (DEMO-####) not found');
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
  const unique = new Map<string, string>();
  for (const token of tokens) {
    const key = token.toLowerCase();
    if (!unique.has(key)) unique.set(key, key);
  }
  return [...unique.values()].sort((a, b) => b.length - a.length);
}

async function maskPatientIdentity(page: Page, tokens: string[]): Promise<{ marked: number }> {
  const normalized = Array.from(
    new Set(tokens.map((token) => String(token ?? '').trim().toLowerCase()).filter((token) => token.length >= MIN_MASK_TOKEN_LENGTH)),
  ).sort((a, b) => b.length - a.length);
  if (normalized.length === 0) {
    throw new Error('capture-w1: patient identity tokens unavailable; refusing to capture');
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

    document.querySelectorAll('[data-w1-mask="true"]').forEach((el) => el.removeAttribute('data-w1-mask'));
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

    for (const el of toMark) el.setAttribute('data-w1-mask', 'true');
    const marked = document.querySelectorAll('[data-w1-mask="true"]').length;

    const leaks = new Set<string>();
    const isCovered = (el: Element | null): boolean => Boolean(el && el.closest('[data-w1-mask="true"]'));
    const verifyWalker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (verifyWalker.nextNode()) {
      const node = verifyWalker.currentNode as Text;
      if (matches(node.nodeValue) && !isCovered(node.parentElement)) leaks.add('text');
    }
    for (const el of Array.from(document.body.querySelectorAll<HTMLElement>('*'))) {
      for (const attr of attrNames) {
        if (el.hasAttribute(attr) && matches(el.getAttribute(attr)) && !isCovered(el)) leaks.add(`attr:${attr}`);
      }
      if (el.hasAttribute('value') && matches(el.getAttribute('value')) && !isCovered(el)) leaks.add('attr:value');
      if (isInput(el) || isTextArea(el)) {
        if (matches(el.value) && !isCovered(el)) leaks.add('form:value');
      } else if (isSelect(el)) {
        if (matches(el.value) && !isCovered(el)) leaks.add('form:select');
        for (const option of Array.from(el.options)) {
          if ((matches(option.text) || matches(option.value)) && !isCovered(el)) {
            leaks.add('form:option');
          }
        }
      }
    }
    if (leaks.size > 0) {
      throw new Error(`capture-w1: unmasked patient identity detected (${leaks.size} surface(s))`);
    }
    return { marked };
  }, normalized);
}

function sha256File(path: string): string {
  return createHash('sha256').update(readFileSync(path)).digest('hex');
}

test('capture-w1 guarded shell/navigation/layout evidence', async ({ browser, context, page, request }) => {
  test.setTimeout(60_000 * 60);
  const captureStartedAt = Date.now();
  const { instance } = assertW1CaptureEnv();
  const outRoot = process.env.HA_CAPTURE_OUT || DEFAULT_EVIDENCE_ROOT;
  mkdirSync(DEFAULT_EVIDENCE_ROOT, { recursive: true });
  const evidenceRoot = assertCapturePathContained(outRoot, DEFAULT_EVIDENCE_ROOT);
  mkdirSync(evidenceRoot, { recursive: true });

  // Demo server guard (unauthenticated public config).
  const cfgRes = await request.get(`${API_URL}/config/public`);
  if (!cfgRes.ok()) throw new Error('capture-w1: config/public unavailable');
  const demo = assertDemoMode(await cfgRes.json(), { instance, env: process.env });

  await loginDemo(context, request);
  const sysContext = await browser.newContext({ baseURL: FRONTEND_URL, serviceWorkers: 'block' });
  const sysPage = await sysContext.newPage();
  const sysOk = await loginSystemAdmin(sysContext, sysContext.request);
  if (!sysOk) throw new Error('capture-w1: HA_SYSTEM_* required');

  const patientsRes = await context.request.get(`${API_URL}/patients?limit=100`);
  if (!patientsRes.ok()) throw new Error('capture-w1: patients lookup failed');
  const patientsBody = await patientsRes.json();
  const patients: Array<Record<string, any>> = Array.isArray(patientsBody)
    ? patientsBody
    : patientsBody?.items ?? patientsBody?.data ?? [];
  const datasetPatient = assertW1SyntheticDataset(patients);
  const patientId = String(datasetPatient.id);
  const maskTokens = collectPatientMaskTokens(patients);
  if (maskTokens.length === 0) {
    throw new Error('capture-w1: patient identity tokens unavailable; refusing to capture');
  }
  const dataset = {
    instance,
    demoMode: demo.demoMode,
    synthetic: true,
    marker: 'DEMO-####',
    patientCount: patients.length,
  };

  // Document downloads are part of the read-only guard allowlist only when
  // detected; no other writes are allowed.
  setGuardDocumentDownloadIds(context, []);

  const scenes: CaptureScene[] = [
    { name: 'header-unfocused', path: '/dashboard' },
    { name: 'header-focused-settings', path: '/settings/general' },
    { name: 'header-focused-admin-tenant', path: '/admin/tenant/settings' },
    { name: 'header-focused-admin-system', path: '/admin/system/settings', system: true },
    { name: 'drawer-closed', path: '/dashboard', maxWidth: 1023 },
    {
      name: 'drawer-open',
      path: '/dashboard',
      maxWidth: 1023,
      prepare: async (p) => {
        const opener = p.getByRole('button', { name: /open sidebar/i }).first();
        await opener.waitFor({ state: 'visible', timeout: 10_000 });
        await opener.click();
        await p.getByRole('dialog').waitFor({ state: 'visible', timeout: 10_000 });
        await p.waitForTimeout(120);
      },
    },
    {
      name: 'wizard-patient-setup',
      path: `/patients/${patientId}/setup`,
      readySelector: '[data-testid="setup-step-panel"]',
    },
    {
      name: 'wizard-role-setup',
      path: '/setup/wizard',
      readySelector: '[data-testid="setup-step-panel"]',
    },
    {
      name: 'patient-compact-chrome',
      path: `/patients/${patientId}`,
      readySelector: '[data-testid="patient-detail-subheader"]',
    },
    {
      name: 'popup-patient-select',
      path: '/dashboard',
      minWidth: 640,
      prepare: async (p) => {
        const trigger = p.locator('[data-testid="patient-select-trigger"]:visible').first();
        await trigger.waitFor({ state: 'visible', timeout: 15_000 });
        await trigger.click();
        await p.waitForTimeout(150);
      },
    },
  ];

  const activeViewports = process.env.W1_CAPTURE_VIEWPORT_LIMIT
    ? VIEWPORTS.slice(0, Number(process.env.W1_CAPTURE_VIEWPORT_LIMIT))
    : VIEWPORTS;
  const sceneFilter = process.env.W1_CAPTURE_SCENE_FILTER
    ? new RegExp(process.env.W1_CAPTURE_SCENE_FILTER)
    : null;

  const provenance: Array<{
    path: string;
    sha256: string;
    scene: string;
    viewport: string;
    theme: string;
    masked: true;
    maskedFields: string[];
    maskedNodes: number;
  }> = [];
  const scenesCaptured = new Set<string>();
  const loadedPages = new Set<Page>();

  for (const vp of activeViewports) {
    for (const theme of THEMES) {
      for (const scene of scenes) {
        if (sceneFilter && !sceneFilter.test(scene.name)) continue;
        if (scene.maxWidth !== undefined && vp.width > scene.maxWidth) continue;
        if (scene.minWidth !== undefined && vp.width < scene.minWidth) continue;
        const p = scene.system ? sysPage : page;
        await p.setViewportSize({ width: vp.width, height: vp.height });
        if (!loadedPages.has(p)) {
          await p.goto(scene.path, { waitUntil: 'domcontentloaded', timeout: 20_000 });
          loadedPages.add(p);
        } else {
          await p.goto(scene.path, { waitUntil: 'domcontentloaded', timeout: 20_000 });
        }
        const readySelector = scene.readySelector ?? 'main h1';
        const readyLocator = p.locator(readySelector).first();
        await readyLocator.waitFor({ state: 'visible', timeout: 20_000 });
        await p.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
        await readyLocator.waitFor({ state: 'visible', timeout: 20_000 });
        await p.waitForTimeout(200);
        await setDark(p, theme === 'dark');
        await p.waitForTimeout(120);
        if (scene.prepare) await scene.prepare(p);

        const { marked } = await maskPatientIdentity(p, maskTokens);
        if (MASK_REQUIRED_SCENES.has(scene.name) && marked === 0) {
          throw new Error(`capture-w1: scene ${scene.name} expected masked patient identity but masked 0 nodes`);
        }
        await stabilizeForVisualAudit(p);
        const subdir = resolve(evidenceRoot, 'captures', `${vp.name}-${theme}`);
        mkdirSync(subdir, { recursive: true });
        const filename = `${scene.name}.png`;
        const abs = assertCapturePathContained(resolve(subdir, filename), evidenceRoot);
        await p.screenshot({
          path: abs,
          mask: marked > 0 ? [p.locator('[data-w1-mask="true"]')] : [],
        });
        provenance.push({
          path: `captures/${vp.name}-${theme}/${filename}`,
          sha256: sha256File(abs),
          scene: scene.name,
          viewport: vp.name,
          theme,
          masked: true,
          maskedFields: MASKED_FIELDS,
          maskedNodes: marked,
        });
        scenesCaptured.add(scene.name);
        if (scene.name === 'drawer-open') {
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
    spec: 'capture-w1.capture.ts',
    instance,
    demoMode: demo.demoMode,
    dataset,
    maskedFields: MASKED_FIELDS,
    scenes: [...scenesCaptured].sort(),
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

  writeGuardReportSnapshot(context, 'capture', 'capture-w1-demo');
  writeGuardReportSnapshot(sysContext, 'capture', 'capture-w1-system');
  if (isGuardErrorDenied(context)) throw new Error(`capture guard denied: ${guardDeniedSummary(context)}`);
  if (isGuardErrorDenied(sysContext)) throw new Error(`capture system guard denied: ${guardDeniedSummary(sysContext)}`);
  await sysContext.close();
});

test('capture-w1 masking prove selftest on synthetic fixture', async ({ page }) => {
  const fixtureTokens = collectPatientMaskTokens([
    {
      id: 'fixture-1',
      name: { given: ['Avery'], family: 'Synth' },
      mrn: 'FIX-1001',
      birth_date: '1985-04-12',
    },
    {
      id: 'fixture-2',
      name: { given: ['Blair'], family: 'Fixture' },
      mrn: 'FIX-2002',
      birth_date: '1979-11-03',
    },
  ]);
  const dobTokens = dateMaskTokens('1985-04-12');
  expect(dobTokens.length).toBeGreaterThan(0);
  await page.setContent(`<!doctype html><html><body><main>
    <p id="full-name">Avery Synth</p>
    <nav aria-label="Breadcrumb"><span id="surname-breadcrumb">Synth</span></nav>
    <label>DOB <input id="dob-input" type="date" value="1985-04-12" /></label>
    <label>MRN <input id="mrn-input" type="text" value="FIX-1001" /></label>
    <button id="aria-label-match" aria-label="Open Avery Synth record">Open</button>
    <img id="alt-match" alt="Avery Synth portrait" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==" />
    <div id="title-match" title="FIX-2002">record</div>
    <input id="placeholder-match" placeholder="Search Avery Synth" />
    <select id="select-match">
      <option value="">Choose</option>
      <option value="FIX-2002" selected>Blair Fixture</option>
    </select>
    <ul>
      <li id="patient-row-1">Avery Synth · FIX-1001</li>
      <li id="patient-row-2">Blair Fixture · FIX-2002</li>
    </ul>
    <p id="non-matching">General settings</p>
  </main></body></html>`);

  const { marked } = await maskPatientIdentity(page, fixtureTokens);
  expect(marked).toBeGreaterThan(0);
  const markedIds = await page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-w1-mask="true"]')).map((el) => el.id),
  );
  expect(markedIds).toEqual(expect.arrayContaining([
    'full-name',
    'surname-breadcrumb',
    'dob-input',
    'mrn-input',
    'aria-label-match',
    'alt-match',
    'title-match',
    'placeholder-match',
    'select-match',
    'patient-row-1',
    'patient-row-2',
  ]));
  expect(markedIds).not.toContain('non-matching');
});
