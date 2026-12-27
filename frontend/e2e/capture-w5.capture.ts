/**
 * Plan 0022 W5 — final guarded closure capture spec.
 * Writes captures/<viewport>-<theme>/<scene>.png + capture-provenance.json + manifest.json.
 */
import { test, expect } from '@playwright/test';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { ROUTES } from './routes';
import {
  FRONTEND_URL, API_URL, loginDemo, loginSystemAdmin, setDark, writeGuardReportSnapshot,
  guardStateFor, isGuardErrorDenied, guardDeniedSummary, setGuardDocumentDownloadIds,
  stabilizeForVisualAudit,
} from './ux-helpers';
import { assertAuditRowsMasked, maskAuditTableDom, readAuditTableDom, MASKED_MARKER } from '../src/utils/auditCaptureGuard';
import {
  assertCapturePathContained, assertDemoMode, assertNoSecretsInRecord, loadArtifactPatterns,
} from './artifact-guard.mjs';

const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const FRONTEND_ROOT = resolve(HERE, '..');
const VIEWPORTS = [
  { name: 'phone-390', width: 390, height: 844 },
  { name: 'tablet-768', width: 768, height: 1024 },
  { name: 'laptop-1366', width: 1366, height: 768 },
  { name: 'desktop-1920', width: 1920, height: 1080 },
  { name: 'wide-2560', width: 2560, height: 1440 },
];
const THEMES = ['light', 'dark'] as const;

const STATIC_NAMES = [
  'dashboard', 'patients', 'documents', 'biomarkers', 'anatomy', 'examinations', 'events',
  'medications', 'allergies', 'vaccinations', 'catalogs', 'examinations-upload',
  'medications-catalog', 'allergies-catalog', 'biomarker-catalog', 'notifications-triggers',
  'analytics-correlative', 'ai-assistant', 'calendar', 'notifications', 'task-monitor',
  'settings-general', 'settings-personas', 'settings-appearance', 'settings-notifications',
  'settings-export-import', 'settings-security', 'settings-ai', 'settings-integrations',
  'profile', 'about', 'not-found', 'no-access', 'doctors', 'organizations',
  'admin-tenant-audit', 'admin-tenant-security', 'admin-tenant-settings', 'admin-tenant-users',
  'admin-tenant-data-cost', 'admin-system-settings', 'admin-system-users', 'admin-system-tenants',
  'admin-system-data-cost',
];
const SYSTEM_SCENES = new Set([
  'admin-tenant-audit', 'admin-tenant-security', 'admin-tenant-settings', 'admin-tenant-users',
  'admin-tenant-data-cost', 'admin-system-settings', 'admin-system-users', 'admin-system-tenants',
  'admin-system-data-cost', 'admin-tenant-audit',
]);

function sha256File(path: string) {
  return createHash('sha256').update(readFileSync(path)).digest('hex');
}

async function discoverIds(request: any) {
  const first = async (path: string) => {
    try {
      const r = await request.get(`${API_URL}${path}`);
      if (!r.ok()) return '';
      const b = await r.json();
      const items = Array.isArray(b) ? b : b?.items ?? b?.data ?? [];
      const id = items?.[0]?.id ?? items?.[0]?.documentId ?? items?.[0]?.biomarkerId ?? '';
      return typeof id === 'string' ? id : String(id || '');
    } catch { return ''; }
  };
  const patient = await first('/patients?limit=1');
  const exam = await first('/examinations?limit=1');
  const docList = async () => {
    try {
      const r = await request.get(`${API_URL}/documents?limit=100`);
      if (!r.ok()) return [] as any[];
      const b = await r.json();
      return (Array.isArray(b) ? b : b?.items ?? b?.data ?? []) as any[];
    } catch { return [] as any[]; }
  };
  const allDocs = await docList();
  const patientDocs = allDocs.filter((d) => !patient || String(d?.patient_id ?? '') === patient);
  const docIds = [...new Set(patientDocs.map((d) => String(d?.id ?? d?.documentId ?? '')).filter(Boolean))];
  const doc = docIds[0] || (await first('/documents?limit=1'));
  const med = patient ? await first(`/medications/patient/${patient}?limit=1`) : '';
  const allergy = patient ? await first(`/allergies/patient/${patient}?limit=1`) : '';
  const doctor = (await first('/doctors?limit=1')) || 'w5-synthetic-doctor';
  const org = (await first('/organizations?limit=1')) || 'w5-synthetic-org';
  const integration = 'w5-synthetic-integration';
  const biomarker = await first('/biomarkers/?limit=1');
  const syntheticAnchors: Array<[string, string]> = [];
  return { patient, exam, doc, docIds, med, allergy, doctor, org, integration, biomarker, syntheticAnchors };
}

async function applyAuditMask(page: any) {
  const maskSrc = maskAuditTableDom.toString();
  const meta = await page.evaluate(`(${maskSrc})(document, ${JSON.stringify(MASKED_MARKER)})`);
  const readSrc = readAuditTableDom.toString();
  const report = await page.evaluate(`(${readSrc})(document)`);
  expect(report, 'audit table missing').not.toBeNull();
  expect(report.titleCount, 'audit title tooltips must be stripped').toBe(0);
  expect(report.diffCount, 'collapsed view must expose no diff payloads').toBe(0);
  expect(report.chainCount, 'collapsed view must expose no chain_key').toBe(0);
  expect(report.hashLike, 'collapsed view must expose no hash material').toBe(false);
  assertAuditRowsMasked(report.rows, meta, process.env);
  return report.rows.length;
}

test('capture-w5 guarded closure captures', async ({ browser, context, page, request }) => {
  test.setTimeout(60_000 * 60);
  const captureStartedAt = Date.now();
  const EXPECTED_REDIRECTS: Record<string, string> = {
    'route:medications-catalog': '/catalogs?type=medication',
    'route:allergies-catalog': '/catalogs?type=allergy',
    'route:biomarker-catalog': '/catalogs?type=biomarker',
  };
  const redirectedRoutes: Array<{ scene: string; from: string; resolvedUrl: string }> = [];
  const outRoot = process.env.HA_CAPTURE_OUT || '';
  if (!outRoot) throw new Error('HA_CAPTURE_OUT required');
  const evidenceRoot = assertCapturePathContained(outRoot, resolve(FRONTEND_ROOT, '../../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/w5-axe-2026-12-26'));
  if ((process.env.HA_CAPTURE_INSTANCE || '') !== 'neuronection_health_demo') throw new Error('HA_CAPTURE_INSTANCE must equal neuronection_health_demo');
  const cfgRes = await request.get(`${API_URL}/config/public`);
  if (!cfgRes.ok()) throw new Error('capture: config/public unavailable');
  const demo = assertDemoMode(await cfgRes.json(), { instance: process.env.HA_CAPTURE_INSTANCE, env: process.env });
  await loginDemo(context, request);
  const sysContext = await browser.newContext({ baseURL: FRONTEND_URL, serviceWorkers: 'block' });
  const sysPage = await sysContext.newPage();
  const sysOk = await loginSystemAdmin(sysContext, sysContext.request);
  if (!sysOk) throw new Error('capture: HA_SYSTEM_* required');
  const ids = await discoverIds(context.request);
  const allowedDocIds = ids.docIds.length ? ids.docIds : (ids.doc ? [ids.doc] : []);
  setGuardDocumentDownloadIds(context, allowedDocIds);
  setGuardDocumentDownloadIds(sysContext, allowedDocIds);
  const sceneList: Array<{ scene: string; path: string; system?: boolean }> = [];
  for (const name of STATIC_NAMES) {
    const r = ROUTES.find((x) => x.name === name);
    if (!r) throw new Error(`capture: route ${name} missing from routes.ts`);
    sceneList.push({ scene: `route:${name}`, path: r.path, system: SYSTEM_SCENES.has(name) });
  }
  const dynamicScenes: Array<[string, string]> = [
    ['scene:examination-detail', ids.exam ? `/examinations/${ids.exam}` : ''],
    ['scene:patient-detail', ids.patient ? `/patients/${ids.patient}` : ''],
    ['scene:biomarker-detail', ids.biomarker ? `/biomarkers/details/${ids.biomarker}` : ''],
    ['scene:doctor-detail', ids.doctor ? `/doctors/${ids.doctor}` : ''],
    ['scene:organization-detail', ids.org ? `/organizations/${ids.org}` : ''],
    ['scene:document-detail', ids.doc ? `/documents/${ids.doc}` : ''],
    ['scene:medication-detail', ids.med ? `/medications/details/${ids.med}` : ''],
    ['scene:allergy-detail', ids.allergy ? `/allergies/details/${ids.allergy}` : ''],
    ['scene:integration-detail', ids.integration ? `/settings/integrations/${ids.integration}` : ''],
    ['scene:patient-setup', ids.patient ? `/patients/${ids.patient}/setup` : ''],
  ];
  for (const [scene, path] of dynamicScenes) sceneList.push({ scene, path: path || '/dashboard' });
  // synthetic event / catalog / anatomy states via GET-only fixtures/interactions
  const syntheticEventId = 'w5-synthetic-event';
  const syntheticStructureId = 'w5-synthetic-structure';
  const syntheticEvent = {
    id: syntheticEventId, patient_id: ids.patient || 'w5-synthetic-patient', title: 'Synthetic Demo Event (W5 fixture)', status: 'ACTIVE',
    type_details: { id: 'w5-type', name: 'Synthetic Demo Type', slug: 'w5-synthetic', color: '#6366f1' },
    onset_date: '2026-01-01T00:00:00Z', event_metadata: { body_location: { id: syntheticStructureId, type: 'anatomy_structure' } },
    occurrences: [], examinations: [], observations: [], coding_system: 'SNOMED', code: 'w5-synthetic', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
  };
  const syntheticStructure = { id: syntheticStructureId, name: 'Synthetic Demo Structure (W5 fixture)', slug: syntheticStructureId, category: 'ORGAN', class_concept_slug: 'organ', class_concept_name: 'Organ', standard_system: 'snomed', standard_code: 'w5-synthetic', description: 'Synthetic demo fixture. Not clinical data.', scope: 'global', display: null };
  const syntheticGraph = { root_id: syntheticStructureId, nodes: [{ ...syntheticStructure, depth: 0 }], edges: [] };
  const installSynthetic = async (p: any) => {
    const json = (body: any) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    await p.route((url: URL) => url.pathname === `/api/v1/clinical-events/${syntheticEventId}`, async (route: any) => route.request().method() === 'GET' ? route.fulfill(json(syntheticEvent)) : route.fulfill({ status: 405 }));
    await p.route((url: URL) => url.pathname === `/api/v1/anatomy/${syntheticStructureId}/graph`, async (route: any) => route.request().method() === 'GET' ? route.fulfill(json(syntheticGraph)) : route.fulfill({ status: 405 }));
    await p.route((url: URL) => url.pathname === `/api/v1/anatomy/${syntheticStructureId}`, async (route: any) => route.request().method() === 'GET' ? route.fulfill(json(syntheticStructure)) : route.fulfill({ status: 405 }));
  };
  await installSynthetic(page);
  sceneList.push({ scene: 'scene:events-detail', path: `/events/${syntheticEventId}` });
  sceneList.push({ scene: 'scene:events-detail-graph', path: `/events/${syntheticEventId}?tab=graph` });
  sceneList.push({ scene: 'scene:events-detail-missing', path: '/events/w5-synthetic-missing' });
  sceneList.push({ scene: 'scene:catalog-item-info', path: '/catalogs?type=medication' });
  sceneList.push({ scene: 'scene:anatomy-detail', path: `/anatomy/${syntheticStructureId}` });
  sceneList.push({ scene: 'scene:anatomy-graph-modal', path: `/anatomy/${syntheticStructureId}?graph=1` });
  sceneList.push({ scene: 'scene:anatomy-chips-active', path: '/anatomy' });
  sceneList.push({ scene: 'scene:anatomy-focus', path: '/anatomy' });

  const activeViewports = process.env.W5_CAPTURE_VIEWPORT_LIMIT ? VIEWPORTS.slice(0, Number(process.env.W5_CAPTURE_VIEWPORT_LIMIT)) : VIEWPORTS;
  const sceneFilter = process.env.W5_CAPTURE_SCENE_FILTER ? new RegExp(process.env.W5_CAPTURE_SCENE_FILTER) : null;
  const selectedScenes = sceneFilter ? sceneList.filter((s) => sceneFilter.test(s.scene)) : sceneList;
  const provenance: Array<{ path: string; sha256: string; scene: string; masked: true }> = [];
  const scenesCaptured = new Set<string>();
  const maskLocators = (p: any) => {
    const arr: any[] = [];
    const header = p.locator('header').first();
    if (header) arr.push(header);
    for (const sel of ['[data-testid="patient-banner"]', '[data-testid="patient-context-banner"]', '.patient-banner']) {
      const loc = p.locator(sel).first();
      if (loc) arr.push(loc);
    }
    return arr;
  };
  const loadedPages = new Set<any>();
  for (const vp of activeViewports) {
    for (const theme of THEMES) {
      for (const sc of selectedScenes) {
        const p = sc.system ? sysPage : page;
        await p.setViewportSize({ width: vp.width, height: vp.height });
        if (!loadedPages.has(p)) {
          await p.goto(sc.path, { waitUntil: 'domcontentloaded', timeout: 15_000 }).catch(() => undefined);
          loadedPages.add(p);
        } else {
          await p.evaluate((path: string) => {
            window.history.pushState({}, '', path);
            window.dispatchEvent(new PopStateEvent('popstate'));
          }, sc.path).catch(() => undefined);
          await p.waitForTimeout(320);
        }
        await setDark(p, theme === 'dark');
        await p.waitForTimeout(180);
        const expectedRedirect = EXPECTED_REDIRECTS[sc.scene];
        if (expectedRedirect) {
          await p.waitForFunction(
            (expected: string) => `${window.location.pathname}${window.location.search}` === expected,
            expectedRedirect,
            { timeout: 8_000 },
          ).catch(() => undefined);
          const resolved = await p.evaluate(() => `${window.location.pathname}${window.location.search}`);
          if (resolved !== expectedRedirect) {
            throw new Error(`capture redirect mismatch ${sc.scene}: resolved ${resolved}, expected ${expectedRedirect}`);
          }
          if (!redirectedRoutes.some((r) => r.scene === sc.scene)) {
            redirectedRoutes.push({ scene: sc.scene, from: sc.path, resolvedUrl: resolved });
          }
        }
        if (sc.scene === 'scene:catalog-item-info') {
          const row = p.locator('[data-catalog-row-button]').first();
          if (await row.count()) { await row.click().catch(() => undefined); await p.waitForTimeout(100); }
        }
        if (sc.scene === 'scene:anatomy-chips-active') {
          const chip = p.locator('main button[aria-pressed]').first();
          if (await chip.count()) await chip.click().catch(() => undefined);
        }
        if (sc.scene === 'scene:anatomy-focus') {
          await p.keyboard.press('Tab').catch(() => undefined);
        }
        if (sc.scene === 'scene:events-detail-graph') {
          const graphBtn = p.getByRole('button', { name: /view relations graph/i }).first();
          await graphBtn.waitFor({ state: 'visible', timeout: 10_000 });
          await graphBtn.click();
          await p.locator('[role="dialog"]').last().waitFor({ state: 'visible', timeout: 10_000 });
          await p.waitForTimeout(300);
        }
        if (sc.scene === 'scene:anatomy-graph-modal') {
          const graphBtn = p.getByRole('button', { name: /^view graph$/i }).first();
          await graphBtn.waitFor({ state: 'visible', timeout: 10_000 });
          await graphBtn.click();
          await p.locator('[role="dialog"]').last().waitFor({ state: 'visible', timeout: 10_000 });
          await p.waitForTimeout(300);
        }
        const subdir = resolve(evidenceRoot, 'captures', `${vp.name}-${theme}`);
        mkdirSync(subdir, { recursive: true });
        const filename = `${sc.scene.replace(/[^a-zA-Z0-9_-]/g, '_')}.png`;
        await stabilizeForVisualAudit(p);
        if (sc.scene === 'route:admin-tenant-audit') await applyAuditMask(p);
        const abs = assertCapturePathContained(resolve(subdir, filename), evidenceRoot);
        const masks = maskLocators(p).filter((l) => l);
        await p.screenshot({ path: abs, mask: masks });
        const sha = sha256File(abs);
        provenance.push({ path: `captures/${vp.name}-${theme}/${filename}`, sha256: sha, scene: sc.scene, masked: true });
        scenesCaptured.add(sc.scene);
        if (sc.scene === 'scene:events-detail-graph' || sc.scene === 'scene:anatomy-graph-modal') {
          await p.keyboard.press('Escape').catch(() => undefined);
          await p.waitForTimeout(80);
        }
      }
    }
  }
  const ALLOWED_IDENTICAL_SCENE_PAIRS = new Set([
    'route:biomarker-catalog|route:catalogs',
    'route:settings-integrations|scene:integration-detail',
  ]);
  const perViewportTheme = new Map<string, Map<string, string>>();
  for (const entry of provenance) {
    const parts = entry.path.split('/');
    const vt = parts[1] || '';
    if (!perViewportTheme.has(vt)) perViewportTheme.set(vt, new Map());
    const byHash = perViewportTheme.get(vt)!;
    const duplicate = byHash.get(entry.sha256);
    if (duplicate) {
      const pair = [duplicate, entry.scene].sort().join('|');
      if (!ALLOWED_IDENTICAL_SCENE_PAIRS.has(pair)) {
        throw new Error(`capture duplicate scene hash at ${vt}: ${pair}`);
      }
    }
    byHash.set(entry.sha256, entry.scene);
  }
  // capture-provenance.json + manifest.json
  const provPath = resolve(evidenceRoot, 'capture-provenance.json');
  assertNoSecretsInRecord(provenance, { file: 'capture-provenance.json', patterns: loadArtifactPatterns() });
  writeFileSync(provPath, JSON.stringify(provenance, null, 2) + '\n');
  const manifest = {
    spec: 'capture-w5.capture.ts',
    instance: 'neuronection_health_demo',
    demoMode: true,
    demoModeSource: 'server /api/v1/config/public',
    base: process.env.W5_BASE_SHA || null,
    commitSha: process.env.W5_COMMIT_SHA || null,
    runNonce: process.env.W5_RUN_NONCE || null,
    command: 'playwright test -c playwright.w5-capture.config.ts e2e/capture-w5.capture.ts',
    scenes: [...scenesCaptured].sort(),
    viewports: activeViewports,
    themes: THEMES,
    captureCount: provenance.length,
    maskedRegions: ['header (account chip/nav)', 'patient banner if present'],
    provenancePath: 'capture-provenance.json',
    redirectedRoutes,
    durationMs: Date.now() - captureStartedAt,
    timestamp: new Date().toISOString(),
  };
  assertNoSecretsInRecord(manifest, { file: 'manifest.json', patterns: loadArtifactPatterns() });
  mkdirSync(resolve(evidenceRoot, 'captures'), { recursive: true });
  writeFileSync(resolve(evidenceRoot, 'captures', 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
  writeGuardReportSnapshot(context, 'capture', 'capture-demo');
  writeGuardReportSnapshot(sysContext, 'capture', 'capture-system');
  if (isGuardErrorDenied(context)) throw new Error(`capture guard denied: ${guardDeniedSummary(context)}`);
  if (isGuardErrorDenied(sysContext)) throw new Error(`capture system guard denied: ${guardDeniedSummary(sysContext)}`);
  await sysContext.close();
});
