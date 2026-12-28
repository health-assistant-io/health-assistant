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
const MASKED_FIELDS = ['patient.name', 'patient.mrn', 'patient.birth_date'];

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

async function maskPatientIdentity(page: Page, identities: string[]): Promise<{ marked: number }> {
  if (identities.length === 0 || identities.some((value) => !value)) {
    throw new Error('capture-w1: patient identity values unavailable; refusing to capture');
  }
  return page.evaluate((values: string[]) => {
    document.querySelectorAll('[data-w1-mask="true"]').forEach((el) => el.removeAttribute('data-w1-mask'));
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const nodes: Text[] = [];
    while (walker.nextNode()) {
      const node = walker.currentNode as Text;
      const text = node.nodeValue ?? '';
      if (values.some((value) => text.includes(value))) nodes.push(node);
    }
    let marked = 0;
    for (const node of nodes) {
      const el = node.parentElement;
      if (!el) continue;
      el.setAttribute('data-w1-mask', 'true');
      marked += 1;
    }
    const checkWalker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const leaks: number[] = [];
    while (checkWalker.nextNode()) {
      const node = checkWalker.currentNode as Text;
      const text = node.nodeValue ?? '';
      if (!values.some((value) => text.includes(value))) continue;
      const el = node.parentElement;
      if (!el || el.closest('[data-w1-mask="true"]') === null) leaks.push(text.length);
    }
    if (leaks.length > 0) {
      throw new Error(`capture-w1: unmasked patient identity text detected (${leaks.length} node(s))`);
    }
    return { marked };
  }, identities);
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
  const identityValues = [
    patientName(datasetPatient),
    String(datasetPatient.mrn ?? ''),
    String(datasetPatient.birth_date ?? ''),
  ];
  if (identityValues.some((value) => !value)) {
    throw new Error('capture-w1: synthetic patient identity incomplete; refusing to capture');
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

        const { marked } = await maskPatientIdentity(p, identityValues);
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
