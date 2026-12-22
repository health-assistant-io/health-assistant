import { test, expect } from '@playwright/test';
import { ROUTES, VIEWPORTS } from './routes';
import { assertNoMainOverflow, loginDemo, loginSystemAdmin, seriousAxeViolations, setDark } from './ux-helpers';

const MATRIX_MODE = process.env.UX_MATRIX_MODE || 'full';

test.describe('UX matrix', () => {
  for (const route of ROUTES) {
    test(`${route.tags.join(' ')} ${route.name}`, async ({ page, context, request }) => {
      if (route.systemOnly) {
        const ok = await loginSystemAdmin(context, request);
        test.skip(!ok, 'HA_SYSTEM_EMAIL/HA_SYSTEM_PASSWORD not configured');
      } else {
        await loginDemo(context, request);
      }
      const viewports = MATRIX_MODE === 'smoke' ? VIEWPORTS.slice(0, 3) : VIEWPORTS;
      for (const vp of viewports) {
        await page.setViewportSize({ width: vp.width, height: vp.height });
        await page.goto(route.path, { waitUntil: 'networkidle' });
        await setDark(page, vp.dark);
        await page.waitForTimeout(150);
        await assertNoMainOverflow(page);
        const hasHeading = await page.locator('main h1, main h2, main [role="heading"]').first().isVisible().catch(() => false);
        expect(hasHeading, `${route.name} rendered no visible heading (guard/fallback route?)`).toBeTruthy();
        const violations = await seriousAxeViolations(page);
        expect(
          violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length })),
          `${route.name} @ ${vp.name} serious/critical axe`,
        ).toEqual([]);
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

test('@baseline @perf synthetic route timing probe', async ({ page, context, request }) => {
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
});
