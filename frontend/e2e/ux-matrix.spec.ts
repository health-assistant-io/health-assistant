import { test, expect, type BrowserContext } from '@playwright/test';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { ROUTES, VIEWPORTS } from './routes';
import {
  assertNoMainOverflow, isClosureMode, isGuardErrorDenied, guardDeniedSummary,
  API_URL, FRONTEND_URL, loginDemo, loginSystemAdmin, measureMainOverflow, seriousAxeViolations, setDark,
  writeGuardReportSnapshot, isMeasureMode, setGuardDocumentDownloadIds,
  PERF_SETTLE_MS, installPerfCapture, measurePerfNavigation, medianPerfRuns, measureDirectApi, normalizeApiPath,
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

type PerfRouteSpec = { name: string; path: string; template: string };

const PERF_ROUTES: PerfRouteSpec[] = [
  { name: 'dashboard', path: '/dashboard', template: '/dashboard' },
  { name: 'examinations', path: '/examinations', template: '/examinations' },
  { name: 'examination-detail', path: '/examinations/__EXAM_ID__', template: '/examinations/:id' },
  { name: 'notifications', path: '/notifications', template: '/notifications' },
  { name: 'notifications-triggers', path: '/notifications/triggers', template: '/notifications/triggers' },
  { name: 'settings-personas', path: '/settings/personas', template: '/settings/personas' },
];

test('@perf route performance probe (TTFB, LCP, long tasks, API timing, cold/warm/delay)', async ({ browser, request }, testInfo) => {
  test.setTimeout(60_000 * 15);
  const closureMode = isClosureMode();
  const RUNS = closureMode ? 1 : 3;
  const DELAY_MS = 500;

  const withFreshContext = async <T>(fn: (ctx: BrowserContext) => Promise<T>): Promise<T> => {
    const ctx = await browser.newContext({
      baseURL: FRONTEND_URL,
      serviceWorkers: 'block',
      viewport: { width: 1366, height: 768 },
    });
    const unexpectedApiMethods: string[] = [];
    ctx.on('request', (req) => {
      try {
        const pathname = new URL(req.url()).pathname;
        if (pathname.startsWith('/api/v1/') && req.method() !== 'GET' && req.method() !== 'HEAD') {
          unexpectedApiMethods.push(`${req.method()} ${normalizeApiPath(pathname)}`);
        }
      } catch {
        /* ignore malformed request URL */
      }
    });
    try {
      await loginDemo(ctx, request, closureMode ? {} : { readOnlyGuard: false });
      await installPerfCapture(ctx);
      const result = await fn(ctx);
      expect(unexpectedApiMethods, 'perf probe must only read /api/v1 via GET/HEAD').toEqual([]);
      return result;
    } finally {
      await ctx.close().catch(() => undefined);
    }
  };

  const { examId, directApi } = await withFreshContext(async (probeCtx) => {
    const examsRes = await probeCtx.request.get(`${API_URL}/examinations?limit=1`);
    expect(examsRes.ok(), 'examinations lookup for @perf probe').toBeTruthy();
    const examsBody: any = await examsRes.json();
    const examsList: any[] = Array.isArray(examsBody) ? examsBody : (examsBody.items ?? examsBody.data ?? []);
    const id = String(examsList?.[0]?.id ?? '');
    expect(id, 'demo seed returned no examination for @perf detail route').toBeTruthy();
    const timings = [];
    for (const endpoint of [
      { label: '/api/v1/patients', path: '/patients?limit=1' },
      { label: '/api/v1/examinations', path: '/examinations?limit=20' },
      { label: '/api/v1/examinations/:id', path: `/examinations/${id}` },
      { label: '/api/v1/notifications/inbox', path: '/notifications/inbox?limit=20' },
      { label: '/api/v1/personas', path: '/personas' },
      { label: '/api/v1/personas/bootstrap', path: '/personas/bootstrap' },
    ]) {
      timings.push(await measureDirectApi(probeCtx, endpoint.path, endpoint.label, RUNS));
    }
    return { examId: id, directApi: timings };
  });

  const routes = [];
  for (const spec of PERF_ROUTES) {
    const path = spec.path.replace('__EXAM_ID__', examId);
    const controlRuns = [];
    let delayTargetPath: string | null = null;
    for (let i = 0; i < RUNS; i += 1) {
      const measured = await withFreshContext(async (ctx) => measurePerfNavigation(await ctx.newPage(), path));
      controlRuns.push(measured.run);
      if (!delayTargetPath && measured.slowestApiPath) delayTargetPath = measured.slowestApiPath;
    }
    const controlMedian = medianPerfRuns(controlRuns);

    const warmRuns = await withFreshContext(async (warmCtx) => {
      const warmPage = await warmCtx.newPage();
      await warmPage.goto(path, { waitUntil: 'networkidle', timeout: 30_000 });
      const runs = [];
      for (let i = 0; i < RUNS; i += 1) {
        runs.push((await measurePerfNavigation(warmPage, path, { reload: true })).run);
      }
      return runs;
    });
    const warmMedian = medianPerfRuns(warmRuns);

    let delayed: Record<string, unknown> | null = null;
    if (delayTargetPath) {
      const delayedRuns = [];
      for (let i = 0; i < RUNS; i += 1) {
        const measured = await withFreshContext(async (ctx) => {
          let delayedOnce = false;
          await ctx.route('**/api/v1/**', async (route) => {
            const req = route.request();
            if (req.method() !== 'GET' && req.method() !== 'HEAD') {
              await route.abort('blockedbyclient');
              return;
            }
            const pathname = new URL(req.url()).pathname;
            if (!delayedOnce && pathname === delayTargetPath) {
              delayedOnce = true;
              await new Promise((resolveDelay) => setTimeout(resolveDelay, DELAY_MS));
            }
            await route.fallback();
          });
          const page = await ctx.newPage();
          return await measurePerfNavigation(page, path);
        });
        delayedRuns.push(measured.run);
      }
      const delayedMedian = medianPerfRuns(delayedRuns);
      delayed = {
        addedDelayMs: DELAY_MS,
        api: normalizeApiPath(delayTargetPath),
        runs: delayedRuns,
        median: delayedMedian,
        deltaWallMs: Math.round((delayedMedian.wallToNetworkIdleMs - controlMedian.wallToNetworkIdleMs) * 10) / 10,
        deltaLcpMs: delayedMedian.lcpMs != null && controlMedian.lcpMs != null
          ? Math.round((delayedMedian.lcpMs - controlMedian.lcpMs) * 10) / 10
          : null,
      };
    }
    routes.push({
      name: spec.name,
      path: spec.template,
      control: { runs: controlRuns, median: controlMedian },
      warm: { runs: warmRuns, median: warmMedian },
      delayed,
    });
  }

  const summary = {
    schema: 'ux-perf-v1',
    capturedAt: new Date().toISOString(),
    viewport: { width: 1366, height: 768 },
    modes: { runs: RUNS, delayMs: DELAY_MS, settleMs: PERF_SETTLE_MS },
    directApi,
    routes,
  };
  const serialized = `${JSON.stringify(summary, null, 2)}\n`;
  expect(serialized, 'perf summary must not contain IDs, queries, emails or tokens').not.toMatch(
    /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9A-HJKMNP-TV-Z]{26}|[?@]|\b(?:set-cookie|authorization|bearer)\b/i,
  );
  const apiPaths: string[] = [];
  for (const route of routes) {
    apiPaths.push(...route.control.median.apiGroups.map((group) => group.path));
    apiPaths.push(...route.warm.median.apiGroups.map((group) => group.path));
    const delayedMedian = route.delayed ? (route.delayed.median as typeof route.control.median) : null;
    if (delayedMedian) apiPaths.push(...delayedMedian.apiGroups.map((group) => group.path));
  }
  expect(
    apiPaths.every((path) => path.startsWith('/api/v1/') && !path.includes('?') && !path.includes('@')),
    'perf summary API paths must be normalized /api/v1 templates',
  ).toBeTruthy();
  expect(
    apiPaths.some((path) => /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i.test(path)),
    'perf summary API paths must not contain UUIDs',
  ).toBeFalsy();
  const outDir = resolve(HERE, '..', 'test-results');
  mkdirSync(outDir, { recursive: true });
  writeFileSync(resolve(outDir, 'ux-perf-summary.json'), serialized);
  await testInfo.attach('ux-perf-summary', { body: serialized, contentType: 'application/json' });

  expect(routes.map((route) => route.name)).toEqual(PERF_ROUTES.map((spec) => spec.name));
  for (const route of routes) {
    expect(route.control.runs, `${route.name} control runs`).toHaveLength(RUNS);
    expect(route.control.median.wallToNetworkIdleMs, `${route.name} wall time`).toBeGreaterThan(0);
    expect(route.control.median.apiRequestCount, `${route.name} API requests`).toBeGreaterThan(0);
    expect(route.control.median.lcpMs, `${route.name} control LCP`).not.toBeNull();
    expect(route.warm.runs, `${route.name} warm runs`).toHaveLength(RUNS);
    expect(route.warm.median.lcpMs, `${route.name} warm LCP`).not.toBeNull();
    expect(route.delayed, `${route.name} delay experiment`).not.toBeNull();
    const delayed = route.delayed as { runs: unknown[]; median: typeof route.control.median };
    expect(delayed.runs, `${route.name} delayed runs`).toHaveLength(RUNS);
    expect(delayed.median.lcpMs, `${route.name} delayed LCP`).not.toBeNull();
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
