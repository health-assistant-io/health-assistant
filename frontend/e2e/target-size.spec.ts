/**
 * Plan 0022 W4 — supplementary browser geometry/reflow evidence (demo stack only).
 *
 * jsdom cannot measure layout, so this spec proves what the structural scanner
 * claims in pixels: >=24x24 CSS px rendered targets for the changed controls
 * (anatomy chips/figure select/Clear, AuditViewer collapsed-row copy/expand
 * with adjacent-target separation at 390/1366, the BiomarkerList Info icon on
 * /biomarkers and the ExaminationDetail full-report/organization-link targets
 * on /examinations/<id> where the demo seed renders them, plus the
 * ClinicalEventDetail not-found back button), and no main horizontal overflow
 * at 320 CSS px on the changed routes. The ClinicalEventDetail graph/anatomy
 * buttons and the ExaminationDetail draft/error/AI-toggle targets need seed or
 * state the demo stack does not provide and are covered by the rendered DOM
 * assertions in `src/tests/ux/` instead. It skips cleanly (geometry-unverified)
 * when the demo stack or `HA_DEMO_EMAIL`/`HA_DEMO_PASSWORD` are unavailable —
 * the availability pre-check is explicit and never relies on `loginDemo`
 * throwing. `HA_SYSTEM_*` is only needed for SYSTEM-only controls; the audit
 * geometry uses the demo ADMIN credentials for tenant-scoped collapsed rows
 * and never bypasses the permission gate. Run with a distinct output dir so the
 * matrix report is never overwritten:
 * `pnpm exec playwright test -c playwright.ux.config.ts e2e/target-size.spec.ts
 *  --output=test-results/w4-targets --reporter=line`
 * (exact executable command; Playwright 1.65.2 has no `--video`/`--screenshot`
 * CLI flags, and the plan's verbatim `--trace=off --video=off --screenshot=off`
 * variant errors as `unknown option` — the spec forces `screenshot/video/trace:
 * 'off'` through `test.use` and the ux config pins trace/video off, so no CLI
 * flags are needed).
 *
 * Determinism note (tester defect 0022-W4/2): `waitUntil: 'load'` returns
 * before the SPA has hydrated, so axe/geometry used to race transient boot
 * DOM. Every measurement now waits for content-ready state first: `main`
 * visible, the seven category chips rendered, and all `[data-loading-state]`
 * skeletons/spinners gone. The transient `aria-prohibited-attr` seen mid-boot
 * is the pre-existing `SessionGate` boot spinner (generic `div` with
 * `aria-label`, `components/auth/SessionGate.tsx`) — a loading-state artifact
 * outside the W4 allowlist (auth chrome, not AnatomyExplorer markup); it is
 * gone once the session resolves, and axe now only runs on the settled page.
 */
import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { existsSync, readdirSync, rmSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';

import {
  API_URL,
  FRONTEND_URL,
  assertNoMainOverflow,
  loginDemo,
  seriousAxeViolations,
} from './ux-helpers';

const HERE = typeof __dirname === 'string' ? __dirname : resolve(process.cwd(), 'e2e');
const FRONTEND = resolve(HERE, '..');

test.use({ screenshot: 'off', video: 'off', trace: 'off' });

const CHANGED_ROUTES = [
  '/anatomy',
  '/biomarkers',
  '/events',
  '/examinations',
  '/admin/tenant/audit',
  '/medications/catalog',
  '/allergies/catalog',
  '/biomarkers/catalog',
];

async function discoverExaminationDetailRoute(request: APIRequestContext): Promise<string[]> {
  const firstId = async (path: string): Promise<string | null> => {
    try {
      const response = await request.get(`${API_URL}${path}`, { timeout: 8000 });
      if (!response.ok()) return null;
      const body = await response.json();
      const items: Array<{ id?: string }> = Array.isArray(body) ? body : body?.items ?? [];
      const id = items[0]?.id;
      return typeof id === 'string' && id ? id : null;
    } catch {
      return null;
    }
  };
  const id = (await firstId('/examinations?limit=1')) ?? (await firstId('/examinations'));
  return id ? [`/examinations/${id}`] : [];
}

function credsMissing(): string[] {
  const missing: string[] = [];
  if (!process.env.HA_DEMO_EMAIL || !process.env.HA_DEMO_PASSWORD) missing.push('HA_DEMO_EMAIL/HA_DEMO_PASSWORD');
  return missing;
}

async function apiAvailable(request: APIRequestContext): Promise<boolean> {
  try {
    const response = await request.get(`${API_URL}/config/public`, { timeout: 8000 });
    return response.ok();
  } catch {
    return false;
  }
}

async function settleApp(page: Page): Promise<void> {
  await page.locator('main').waitFor({ state: 'visible', timeout: 20_000 });
  await page.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
  for (const button of await page.locator('.Toastify__close-button:visible').all()) {
    await button.click().catch(() => undefined);
  }
}

async function expectContentReady(page: Page, ready: () => Promise<boolean>): Promise<void> {
  await expect
    .poll(ready, { timeout: 20_000, message: 'app content did not become ready' })
    .toBe(true);
}

async function measuredBox(page: Page, selector: string): Promise<{ width: number; height: number; x: number; y: number }> {
  const locator = page.locator(selector).first();
  await locator.waitFor({ state: 'visible', timeout: 15_000 });
  const box = await locator.boundingBox();
  expect(box, `no geometry for ${selector}`).not.toBeNull();
  return box!;
}

function overlaps(
  a: { x: number; y: number; width: number; height: number },
  b: { x: number; y: number; width: number; height: number },
): boolean {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

test.describe('0022 W4 target-size geometry (supplementary)', () => {
  test.afterAll(() => {
    const resultsDir = resolve(FRONTEND, 'test-results');
    if (!existsSync(resultsDir)) return;
    for (const entry of readdirSync(resultsDir, { withFileTypes: true })) {
      if (/^w4-(capture|targets)/.test(entry.name)) {
        rmSync(join(resultsDir, entry.name), { recursive: true, force: true });
      }
    }
  });

  test.beforeEach(async ({ request }) => {
    const missing = credsMissing();
    test.skip(missing.length > 0, `geometry-unverified: missing ${missing.join(', ')}`);
    test.skip(!(await apiAvailable(request)), 'geometry-unverified: demo API unavailable');
  });

  test('@targets @w4 anatomy chips/figure select are >=24px and /anatomy has zero serious axe findings at 390', async ({
    page,
    context,
    request,
  }) => {
    test.setTimeout(150_000);
    await loginDemo(context, request);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/anatomy', { waitUntil: 'load' });
    await settleApp(page);

    const chips = page.locator('button[aria-pressed]');
    await chips.nth(6).waitFor({ state: 'visible', timeout: 20_000 });
    await expectContentReady(page, async () => (await chips.count()) >= 7);
    await expectContentReady(
      page,
      async () => (await page.locator('[data-loading-state="true"]').count()) === 0,
    );

    const serious = await seriousAxeViolations(page);
    expect(serious.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(' ')).join(' | ')}`)).toEqual([]);

    const chipCount = await chips.count();
    expect(chipCount).toBeGreaterThanOrEqual(7);
    const chipBoxes: Array<{ x: number; y: number; width: number; height: number }> = [];
    for (let index = 0; index < chipCount; index += 1) {
      const box = await chips.nth(index).boundingBox();
      expect(box, `chip ${index} geometry`).not.toBeNull();
      expect(box!.height, `chip ${index} height`).toBeGreaterThanOrEqual(24);
      expect(box!.width, `chip ${index} width`).toBeGreaterThanOrEqual(24);
      chipBoxes.push(box!);
    }
    for (let i = 0; i < chipBoxes.length; i += 1) {
      for (let j = i + 1; j < chipBoxes.length; j += 1) {
        expect(
          overlaps(chipBoxes[i]!, chipBoxes[j]!),
          `anatomy chips ${i} and ${j} must not overlap`,
        ).toBe(false);
      }
    }

    const selectBox = await measuredBox(page, 'select[aria-label]');
    expect(selectBox.height).toBeGreaterThanOrEqual(24);
    expect(selectBox.width).toBeGreaterThanOrEqual(24);

    const firstChip = chips.first();
    const clear = page.locator('button', { hasText: /clear/i }).first();
    await firstChip.click();
    expect(await clear.count(), 'Clear button must render while a filter is active').toBeGreaterThan(0);
    const clearBox = await clear.boundingBox();
    expect(clearBox, 'Clear button geometry').not.toBeNull();
    expect(clearBox!.height).toBeGreaterThanOrEqual(24);
    expect(clearBox!.width).toBeGreaterThanOrEqual(24);
  });

  test('@targets @w4 AuditViewer collapsed copy/expand are >=24px and non-overlapping at 390 and 1366', async ({
    page,
    context,
    request,
  }) => {
    test.setTimeout(150_000);
    await loginDemo(context, request);
    for (const width of [390, 1366]) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 768 });
      await page.goto('/admin/tenant/audit', { waitUntil: 'load' });
      await settleApp(page);
      await page.locator('[data-testid="audit-row"]').first().waitFor({ state: 'visible', timeout: 20_000 });
      const copy = page.locator('[data-testid="audit-row"] [aria-label]').first();
      const toggle = page.locator('[data-testid="audit-row-toggle"]').first();
      const copyBox = await measuredBox(page, '[data-testid="audit-row"] [aria-label]');
      const toggleBox = await measuredBox(page, '[data-testid="audit-row-toggle"]');
      expect(copyBox.height, `copy height @${width}`).toBeGreaterThanOrEqual(24);
      expect(copyBox.width, `copy width @${width}`).toBeGreaterThanOrEqual(24);
      expect(toggleBox.height, `expand height @${width}`).toBeGreaterThanOrEqual(24);
      expect(toggleBox.width, `expand width @${width}`).toBeGreaterThanOrEqual(24);
      expect(overlaps(copyBox, toggleBox), `copy/expand adjacency @${width}`).toBe(false);
      expect(await copy.count()).toBeGreaterThan(0);
      expect(await toggle.count()).toBeGreaterThan(0);
    }
  });

  test('@targets @w4 changed routes have no main horizontal overflow at 320 CSS px', async ({
    page,
    context,
    request,
  }) => {
    test.setTimeout(150_000);
    await loginDemo(context, request);
    const routes = [...CHANGED_ROUTES, ...(await discoverExaminationDetailRoute(request))];
    await page.setViewportSize({ width: 320, height: 720 });
    for (const route of routes) {
      await page.goto(route, { waitUntil: 'load' });
      await settleApp(page);
      await assertNoMainOverflow(page);
    }
  });

  test('@targets @w4 anatomy and changed routes have no main overflow at 390/1366', async ({
    page,
    context,
    request,
  }) => {
    test.setTimeout(150_000);
    await loginDemo(context, request);
    const routes = [...CHANGED_ROUTES, ...(await discoverExaminationDetailRoute(request))];
    for (const width of [390, 1366]) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 768 });
      for (const route of routes) {
        await page.goto(route, { waitUntil: 'load' });
        await settleApp(page);
        await assertNoMainOverflow(page);
        if (route === '/biomarkers') {
          await expectContentReady(
            page,
            async () => (await page.locator('[data-loading-state="true"]').count()) === 0,
          );
          const icons = page.locator('svg.min-h-6.min-w-6');
          const iconCount = await icons.count();
          for (let index = 0; index < Math.min(iconCount, 2); index += 1) {
            const box = await icons.nth(index).boundingBox();
            expect(box, `biomarker info icon ${index} geometry @${width}`).not.toBeNull();
            expect(box!.height, `biomarker info icon ${index} height @${width}`).toBeGreaterThanOrEqual(24);
            expect(box!.width, `biomarker info icon ${index} width @${width}`).toBeGreaterThanOrEqual(24);
          }
          if (iconCount >= 2) {
            const first = (await icons.nth(0).boundingBox())!;
            const second = (await icons.nth(1).boundingBox())!;
            expect(overlaps(first, second), `biomarker info icons must not overlap @${width}`).toBe(false);
          }
        }
        if (route.startsWith('/examinations/')) {
          await expectContentReady(
            page,
            async () => (await page.locator('[data-loading-state="true"]').count()) === 0,
          );
          const fullReport = page.getByRole('button', { name: /full report/i });
          const orgLink = page.locator('a[href^="/organizations/"]');
          const boxes: Array<{ x: number; y: number; width: number; height: number }> = [];
          if ((await fullReport.count()) > 0) {
            const box = await fullReport.first().boundingBox();
            expect(box, `full-report geometry @${width}`).not.toBeNull();
            expect(box!.height, `full-report height @${width}`).toBeGreaterThanOrEqual(24);
            expect(box!.width, `full-report width @${width}`).toBeGreaterThanOrEqual(24);
            boxes.push(box!);
          }
          if ((await orgLink.count()) > 0) {
            const box = await orgLink.first().boundingBox();
            expect(box, `org link geometry @${width}`).not.toBeNull();
            expect(box!.height, `org link height @${width}`).toBeGreaterThanOrEqual(24);
            expect(box!.width, `org link width @${width}`).toBeGreaterThanOrEqual(24);
            boxes.push(box!);
          }
          if (boxes.length === 2) {
            expect(overlaps(boxes[0]!, boxes[1]!), `full-report/org-link must not overlap @${width}`).toBe(false);
          }
        }
      }
      await page.goto('/events/w4-geometry-probe', { waitUntil: 'load' });
      await settleApp(page);
      await assertNoMainOverflow(page);
      const back = page.getByRole('button', { name: /^back$/i });
      await back.waitFor({ state: 'visible', timeout: 20_000 });
      const backBox = await back.first().boundingBox();
      expect(backBox, `event not-found back geometry @${width}`).not.toBeNull();
      expect(backBox!.height, `event not-found back height @${width}`).toBeGreaterThanOrEqual(24);
      expect(backBox!.width, `event not-found back width @${width}`).toBeGreaterThanOrEqual(24);
    }
    expect(FRONTEND_URL).toBeTruthy();
  });
});
