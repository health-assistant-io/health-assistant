import { test, expect } from '@playwright/test';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { ROUTES, VIEWPORTS } from './routes';
import {
  assertNoMainOverflow, isClosureMode, isGuardErrorDenied, guardDeniedSummary,
  API_URL, loginDemo, loginSystemAdmin, measureMainOverflow, seriousAxeViolations, setDark,
  writeGuardReportSnapshot, isMeasureMode, setGuardDocumentDownloadIds,
} from './ux-helpers';

const MATRIX_MODE = process.env.UX_MATRIX_MODE || 'full';
const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const BASELINE_PATH = resolve(HERE, 'w5-residuals.json');

type Tuple = { ruleId: string; routeId: string; viewport: string; theme: string; nodeCount: number; ruleHelp?: string };

function loadBaseline() {
  if (!existsSync(BASELINE_PATH)) throw new Error('w5-residuals.json missing in closure mode');
  return JSON.parse(readFileSync(BASELINE_PATH, 'utf8'));
}

function keyOf(t: { ruleId: string; routeId: string; viewport: string; theme: string }) {
  return `${t.ruleId}|${t.routeId}|${t.viewport}|${t.theme}`;
}

function reportLabel(testInfo: any, routeName: string) {
  return `worker-${testInfo.workerIndex}-${routeName}-${String(testInfo.title).replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 60)}`;
}

test.describe('UX matrix', () => {
  for (const route of ROUTES) {
    test(`${route.tags.join(' ')} ${route.name}`, async ({ page, context, request }, testInfo) => {
      const closure = isClosureMode();
      const measure = isMeasureMode();
      try {
        if (route.systemOnly) {
          const ok = await loginSystemAdmin(context, request);
          if (!ok) {
            if (closure) throw new Error('HA_SYSTEM_EMAIL/HA_SYSTEM_PASSWORD missing in closure mode');
            test.skip(true, 'HA_SYSTEM_EMAIL/HA_SYSTEM_PASSWORD not configured');
          }
        } else {
          await loginDemo(context, request);
        }
        if (route.name === 'documents') {
          const patRes = await context.request.get(`${API_URL}/patients?limit=1`);
          const patBody = patRes.ok() ? await patRes.json().catch(() => ({})) : {};
          const patItems = Array.isArray(patBody) ? patBody : patBody?.items ?? patBody?.data ?? [];
          const patientId = String(patItems?.[0]?.id ?? '');
          const docRes = await context.request.get(`${API_URL}/documents?limit=100`);
          if (docRes.ok()) {
            const body: any = await docRes.json().catch(() => ({}));
            const items: any[] = Array.isArray(body) ? body : body?.items ?? body?.data ?? [];
            const matching = items.filter((d: any) => !patientId || String(d?.patient_id ?? '') === patientId);
            const ids: string[] = [...new Set<string>(matching.map((d: any) => String(d?.id ?? d?.documentId ?? '')).filter(Boolean))];
            if (ids.length) setGuardDocumentDownloadIds(context, ids);
          }
        }
        const viewports = MATRIX_MODE === 'smoke' ? VIEWPORTS.slice(0, 3) : VIEWPORTS;
        const baseline = closure ? loadBaseline() : null;
        const baselineMap = new Map<string, number>();
        if (baseline) {
          for (const e of baseline.entries ?? []) baselineMap.set(keyOf(e), Number(e.nodeCount) || 0);
        }
        const observedRows: Tuple[] = [];
        for (const vp of viewports) {
          const theme = vp.dark ? 'dark' : 'light';
          await page.setViewportSize({ width: vp.width, height: vp.height });
          await page.goto(route.path, { waitUntil: 'networkidle' });
          await setDark(page, vp.dark);
          await page.waitForTimeout(150);
          const hasHeading = await page.locator('main h1, main h2, main [role="heading"]').first().isVisible().catch(() => false);
          expect(hasHeading, `${route.name} rendered no visible heading (guard/fallback route?)`).toBeTruthy();
          const overflow = await measureMainOverflow(page);
          const overflowed = overflow.mainScrollWidth > overflow.mainClientWidth + 1;
          const violations = (await seriousAxeViolations(page)).map((v) => ({
            ruleId: v.id,
            ruleHelp: v.help,
            nodeCount: v.nodes.length,
          }));
          const rows: Tuple[] = violations.map((v) => ({
            ruleId: v.ruleId, routeId: route.name, viewport: vp.name, theme, nodeCount: v.nodeCount, ruleHelp: v.ruleHelp,
          }));
          if (overflowed) {
            rows.push({ ruleId: 'main-overflow', routeId: route.name, viewport: vp.name, theme, nodeCount: 1, ruleHelp: 'main horizontal overflow' });
          }
          observedRows.push(...rows);
          if (measure) {
            // measurement mode: collect, do not assert baseline
            continue;
          }
          if (closure) {
            const localObserved = new Map<string, number>();
            for (const row of rows) localObserved.set(keyOf(row), (localObserved.get(keyOf(row)) ?? 0) + row.nodeCount);
            const localBaseline = new Map<string, number>();
            for (const [k, v] of baselineMap) if (k.endsWith(`|${route.name}|${vp.name}|${theme}`)) localBaseline.set(k, v);
            for (const [k, n] of localObserved) {
              if (!localBaseline.has(k)) throw new Error(`new/unexpected axe residual ${k} nodeCount=${n}`);
              const base = localBaseline.get(k) ?? 0;
              if (n > base) throw new Error(`axe residual regressed ${k} observed=${n} baseline=${base}`);
            }
            for (const [k, base] of localBaseline) {
              if (!localObserved.has(k)) throw new Error(`stale baseline key (zero observed) ${k} baseline=${base}`);
            }
            expect(overflowed, `main overflow @ ${route.name} ${vp.name}`).toBeFalsy();
          } else {
            expect(violations, `${route.name} @ ${vp.name} serious/critical axe`).toEqual([]);
            await assertNoMainOverflow(page);
          }
        }
        if (measure || closure) {
          await testInfo.attach('axe-tuples', { body: JSON.stringify(observedRows), contentType: 'application/json' });
        }
        if (closure && isGuardErrorDenied(context)) {
          throw new Error(`read-only guard denied request(s): ${guardDeniedSummary(context)}`);
        }
      } finally {
        if (!process.env.W5_GUARD_NO_REPORT) {
          writeGuardReportSnapshot(context, 'matrix', reportLabel(testInfo, route.name), { route: route.name });
        }
      }
    });
  }
});

test('@baseline @negative detector catches injected a11y and overflow faults', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.setContent(`<!doctype html><html><body>
    <main style="width:900px">
      <h1 style="color:#e5e7eb;background:#fff">Low contrast title</h1>
      <button id="unnamed"><svg width="10" height="10"></svg></button>
      <div style="width:1200px;height:20px;background:#000"></div>
    </main>
  </body></html>`);
  const violations = await seriousAxeViolations(page);
  expect(violations.length, 'detector must report injected violations').toBeGreaterThan(0);
  const overflow = await page.evaluate(() => {
    const main = document.querySelector('main')!;
    return { sw: main.scrollWidth, cw: main.clientWidth };
  });
  expect(overflow.sw).toBeGreaterThan(overflow.cw + 1);
});

test('@baseline @perf synthetic route timing probe', async ({ page, context, request }, testInfo) => {
  try {
    await loginDemo(context, request);
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto('/examinations', { waitUntil: 'networkidle' });
    const timing = await page.evaluate(() => {
      const nav = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
      return {
        domContentLoaded: nav?.domContentLoadedEventEnd ?? null,
        loadEventEnd: nav?.loadEventEnd ?? null,
        resourceCount: performance.getEntriesByType('resource').length,
      };
    });
    expect(timing.domContentLoaded).not.toBeNull();
  } finally {
    if (!process.env.W5_GUARD_NO_REPORT) writeGuardReportSnapshot(context, 'matrix', `worker-${testInfo.workerIndex}-perf`, { route: 'perf' });
  }
});

test('@a11y @keyboard overlay-open probes stay read-only across safe overlay triggers', async ({ page, context, request }, testInfo) => {
  const closure = isClosureMode();
  try {
    await loginDemo(context, request);
    const routes = ['/dashboard', '/patients', '/calendar'];
    for (const routePath of routes) {
      await page.setViewportSize({ width: 1366, height: 768 });
      await page.goto(routePath, { waitUntil: 'networkidle' });
      await setDark(page, false);
      await page.waitForTimeout(150);
      const trigger = page.locator('main button[aria-haspopup]:visible, main [role="button"][aria-haspopup]:visible').first();
      if (await trigger.count()) {
        await trigger.click().catch(() => undefined);
        await page.waitForTimeout(120);
        const violations = await seriousAxeViolations(page);
        if (closure) expect(violations, `overlay-open axe @ ${routePath}`).toEqual([]);
        await page.keyboard.press('Escape').catch(() => undefined);
      }
      const overflow = await measureMainOverflow(page);
      expect(overflow.mainScrollWidth).toBeLessThanOrEqual(overflow.mainClientWidth + 2);
    }
    if (closure && isGuardErrorDenied(context)) throw new Error(`overlay probe denied request: ${guardDeniedSummary(context)}`);
  } finally {
    if (!process.env.W5_GUARD_NO_REPORT) writeGuardReportSnapshot(context, 'matrix', `worker-${testInfo.workerIndex}-overlay`, { route: 'overlay' });
  }
});
