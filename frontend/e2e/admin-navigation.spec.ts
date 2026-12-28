/**
 * Plan 0023 W2 — Playwright browser tests and fail-closed @negative fixtures
 * for navigation IA and admin shell consolidation.
 *
 * Geometry tests run against the seeded demo stack (no silent skip: the
 * demo and synthetic SYSTEM_ADMIN runbook env is required). The @negative
 * tests are self-contained DOM/string fixtures that inject the exact
 * regressions W2 fixes and prove the detectors fail on them.
 */
import { test, expect, type Page } from '@playwright/test';
import { loginDemo, loginSystemAdmin } from './ux-helpers';

const ROUTE_READY_TIMEOUT = 20_000;

test.describe('W2 navigation and admin shell browser tests', () => {
  test.beforeEach(async ({ page }) => {
    expect(process.env.HA_FRONTEND_URL, 'HA_FRONTEND_URL required').toBeTruthy();
    expect(process.env.HA_API_URL, 'HA_API_URL required').toBeTruthy();
    await page.setViewportSize({ width: 1366, height: 768 });
  });

  test('@admin @shell care directory sidebar single accordion and active item at desktop', async ({ page, context, request }) => {
    await loginDemo(context, request);
    for (const vp of [{ width: 1366, height: 768 }, { width: 1920, height: 1080 }]) {
      await page.setViewportSize(vp);
      await page.goto('/patients', { waitUntil: 'domcontentloaded' });
      await expect(page.locator('main h1').first()).toBeVisible({ timeout: ROUTE_READY_TIMEOUT });
      const nav = page.locator('#app-sidebar-nav');
      await expect(nav.getByRole('navigation', { name: 'Main navigation' })).toBeVisible();
      await expect(nav.getByText('Care Directory')).toBeVisible();
      const careGroup = nav.locator('[data-as-nav-group-id="/care-directory"]');
      const recordGroup = nav.locator('[data-as-nav-group-id="/patient-record"]');
      await expect.poll(async () => nav.locator('[data-as-nav-item][aria-expanded="true"]').count()).toBe(1);
      await expect(careGroup).toHaveAttribute('aria-expanded', 'true');

      await recordGroup.click();
      await expect.poll(async () => nav.locator('[data-as-nav-item][aria-expanded="true"]').count()).toBe(1);
      await expect(recordGroup).toHaveAttribute('aria-expanded', 'true');
      await expect(careGroup).toHaveAttribute('aria-expanded', 'false');
      await expect(recordGroup).toBeFocused();

      await recordGroup.click();
      await expect.poll(async () => nav.locator('[data-as-nav-item][aria-expanded="true"]').count()).toBe(0);
      await expect(recordGroup).toHaveAttribute('aria-expanded', 'false');
      await expect(careGroup).toHaveAttribute('aria-expanded', 'false');

      await page.goto('/doctors', { waitUntil: 'domcontentloaded' });
      await expect(page.locator('main h1').first()).toBeVisible({ timeout: ROUTE_READY_TIMEOUT });
      await expect.poll(async () => nav.locator('[data-as-nav-item][aria-expanded="true"]').count()).toBe(1);
      await expect(careGroup).toHaveAttribute('aria-expanded', 'true');

      const activeItem = nav.locator('[data-as-nav-item][aria-current="page"]').first();
      await expect(activeItem).toBeVisible();
      await expect.poll(async () => activeSidebarInViewport(page)).toBe(true);
    }
  });

  test('@admin drawer care directory single accordion at phone and tablet', async ({ page, context, request }) => {
    await loginDemo(context, request);
    for (const vp of [{ width: 390, height: 844 }, { width: 768, height: 1024 }]) {
      await page.setViewportSize(vp);
      await page.goto('/patients', { waitUntil: 'domcontentloaded' });
      await expect(page.locator('main h1').first()).toBeVisible({ timeout: ROUTE_READY_TIMEOUT });
      const opener = page.locator('button[aria-controls="app-sidebar-nav"]').first();
      await opener.waitFor({ state: 'visible', timeout: ROUTE_READY_TIMEOUT });
      await opener.click();
      const dialog = page.getByRole('dialog');
      await dialog.waitFor({ state: 'visible', timeout: ROUTE_READY_TIMEOUT });
      const nav = dialog.locator('#app-sidebar-nav');
      await expect(nav.getByText('Care Directory')).toBeVisible();
      const careGroup = nav.locator('[data-as-nav-group-id="/care-directory"]');
      const recordGroup = nav.locator('[data-as-nav-group-id="/patient-record"]');
      await expect.poll(async () => nav.locator('[data-as-nav-item][aria-expanded="true"]').count()).toBe(1);
      await expect(careGroup).toHaveAttribute('aria-expanded', 'true');

      await recordGroup.click();
      await expect.poll(async () => nav.locator('[data-as-nav-item][aria-expanded="true"]').count()).toBe(1);
      await expect(recordGroup).toHaveAttribute('aria-expanded', 'true');
      await expect(careGroup).toHaveAttribute('aria-expanded', 'false');
      await expect(recordGroup).toBeFocused();

      await page.keyboard.press('Escape');
      await dialog.waitFor({ state: 'detached', timeout: ROUTE_READY_TIMEOUT });
    }
  });

  test('@admin legacy audit redirect preserves query and hash; layer roundtrip and single back target', async ({ page, context, request }) => {
    await loginDemo(context, request);
    await page.goto('/admin/audit?q=x#h', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('main h1').first()).toBeVisible({ timeout: ROUTE_READY_TIMEOUT });
    await expect.poll(() => {
      const url = new URL(page.url());
      return `${url.pathname}${url.search}${url.hash}`;
    }).toBe('/admin/tenant/audit?q=x#h');
    await expect(page.getByTestId('settings-nav')).toBeVisible();
    const activeSettings = page.locator('[data-testid="settings-nav"] [aria-current="page"]').first();
    await expect(activeSettings).toContainText('Audit log');
    await expect(page.getByTestId('admin-header-context')).toBeVisible();

    // SPA navigation from an app route -> focused settings -> Back returns to the app route.
    await page.goto('/patients', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('main h1').first()).toBeVisible({ timeout: ROUTE_READY_TIMEOUT });
    const sidebarNav = page.locator('#app-sidebar-nav');
    await sidebarNav.getByRole('button', { name: /Tenant Settings/ }).first().click();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/admin/tenant/settings');
    await expect(page.getByTestId('settings-nav')).toBeVisible();
    const backControl = page.locator('[data-as="settings-shell-back"]');
    await expect(backControl).toHaveCount(1);
    await expect(backControl).toBeVisible();
    await backControl.click();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/patients');

    // Per-layer last sub-route is remembered (not reset to General).
    await expect(sidebarNav.getByRole('button', { name: /Tenant Settings/ }).first()).toBeVisible();
    await sidebarNav.getByRole('button', { name: /Tenant Settings/ }).first().click();
    await expect(page.getByTestId('settings-nav')).toBeVisible();
    await page.getByTestId('settings-nav').getByRole('button', { name: /Security policy/ }).first().click();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/admin/tenant/security');
    const layerNav = page.getByRole('navigation', { name: 'Navigation layers' });
    await layerNav.getByRole('button', { name: 'My Settings' }).click();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/settings/general');
    await expect(page.getByRole('navigation', { name: 'Navigation layers' })).toBeVisible();
    await page.getByRole('navigation', { name: 'Navigation layers' }).getByRole('button', { name: 'Tenant Settings' }).click();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/admin/tenant/security');
    await page.getByRole('navigation', { name: 'Navigation layers' }).getByRole('button', { name: 'App' }).click();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/patients');
  });

  test('@admin single back control per viewport targets the same fallback route', async ({ page, context, request }) => {
    await loginDemo(context, request);
    for (const route of ['/settings/general', '/admin/tenant/audit']) {
      for (const vp of [{ width: 390, height: 844 }, { width: 768, height: 1024 }, { width: 1366, height: 768 }]) {
        await page.setViewportSize(vp);
        await page.goto(route, { waitUntil: 'domcontentloaded' });
        await expect(page.locator('main h1').first()).toBeVisible({ timeout: ROUTE_READY_TIMEOUT });
        const issues = await singleBackIssues(page);
        expect(issues, `back control ${route} @ ${vp.width}`).toEqual([]);
        await page.locator('[data-as="settings-shell-back"]').first().click();
        await expect.poll(() => new URL(page.url()).pathname).toBe('/dashboard');
      }
    }
  });

  test('@admin @shell delayed /me keeps the admin route and header at first paint and populates the profile after resolve', async ({ page, context, request }) => {
    await loginDemo(context, request);
    let releaseMe!: () => void;
    const meGate = new Promise<void>((resolve) => { releaseMe = resolve; });
    let meRequests = 0;
    await page.route('**/api/v1/me', async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith('/me')) {
        meRequests += 1;
        await meGate;
      }
      await route.fallback();
    });

    const settingsResponse = page
      .waitForResponse((response) => response.url().includes('/settings/effective'), { timeout: ROUTE_READY_TIMEOUT })
      .catch(() => null);

    await page.goto('/admin/tenant/security', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('main h1').first()).toBeVisible({ timeout: ROUTE_READY_TIMEOUT });
    await expect(page.getByTestId('settings-nav')).toBeVisible();
    await expect(page.getByTestId('admin-header-context')).toBeVisible();
    await expect(page.getByTestId('admin-header-role')).toBeVisible();
    expect(meRequests).toBeGreaterThanOrEqual(1);
    await settingsResponse;
    await expect(page.getByTestId('settings-nav')).toBeVisible();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/admin/tenant/security');

    const accountButton = page.getByRole('button', { name: /^Account/ }).first();
    await expect(accountButton).toBeVisible();
    await expect(accountButton).toHaveAccessibleName(/^Account$/);
    releaseMe();
    await expect(page.getByRole('button', { name: /^Account\s+\S+@\S+$/ }).first()).toBeVisible({
      timeout: ROUTE_READY_TIMEOUT,
    });
    await expect(page.getByTestId('settings-nav')).toBeVisible();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/admin/tenant/security');
  });

  test('@system @admin system admin sees tenant and system layers with active system nav', async ({ page, context, request }) => {
    expect(process.env.HA_SYSTEM_EMAIL, 'HA_SYSTEM_EMAIL required').toBeTruthy();
    expect(process.env.HA_SYSTEM_PASSWORD, 'HA_SYSTEM_PASSWORD required').toBeTruthy();
    const ok = await loginSystemAdmin(context, request);
    expect(ok, 'system admin login required').toBe(true);
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto('/admin/system/tenants', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('main h1').first()).toBeVisible({ timeout: ROUTE_READY_TIMEOUT });
    await expect(page.getByTestId('admin-header-context')).toBeVisible();
    await expect(page.getByTestId('admin-header-role')).toBeVisible();
    const layerNav = page.getByRole('navigation', { name: 'Navigation layers' });
    for (const name of ['App', 'My Settings', 'Tenant Settings', 'System Settings']) {
      await expect(layerNav.getByRole('button', { name })).toBeVisible();
    }
    const activeSettings = page.locator('[data-testid="settings-nav"] [aria-current="page"]').first();
    await expect(activeSettings).toContainText('Tenants');
    await layerNav.getByRole('button', { name: 'Tenant Settings' }).click();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/admin/tenant/settings');
    await layerNav.getByRole('button', { name: 'System Settings' }).click();
    await expect.poll(() => new URL(page.url()).pathname).toBe('/admin/system/tenants');
  });
});

async function activeSidebarInViewport(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const active = document.querySelector('#app-sidebar-nav [data-as-nav-item][aria-current="page"]') as HTMLElement | null;
    if (!active) return false;
    const rect = active.getBoundingClientRect();
    return rect.top >= 0 && rect.bottom <= window.innerHeight + 1 && rect.width > 0 && rect.height > 0;
  });
}

async function singleBackIssues(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    const candidates = Array.from(
      document.querySelectorAll<HTMLElement>(
        '[data-as="settings-shell-back"], button[aria-label="Back"], button[title="Back"], [data-testid="phone-back-button"]',
      ),
    ).filter((el) => {
      const rect = el.getBoundingClientRect();
      const style = getComputedStyle(el);
      return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
    });
    if (candidates.length !== 1) {
      issues.push(`expected 1 back control, found ${candidates.length}`);
      return issues;
    }
    const rect = candidates[0]!.getBoundingClientRect();
    if (rect.top < -1 || rect.bottom > window.innerHeight + 1 || rect.left < -1 || rect.right > window.innerWidth + 1) {
      issues.push(
        `back control outside viewport (top ${Math.round(rect.top)}, bottom ${Math.round(rect.bottom)}, vh ${window.innerHeight})`,
      );
    }
    if (rect.width <= 0 || rect.height <= 0) issues.push('back control has zero size');
    return issues;
  });
}

function legacyRedirectIssues(original: string, destination: string): string[] {
  const from = new URL(original, 'http://localhost');
  const to = new URL(destination, 'http://localhost');
  const issues: string[] = [];
  if (to.search !== from.search) issues.push('query string lost on legacy redirect');
  if (to.hash !== from.hash) issues.push('hash lost on legacy redirect');
  return issues;
}

function layerReturnIssues(targetPath: string, expectedLastPath: string): string[] {
  return targetPath === expectedLastPath ? [] : [`layer returned ${targetPath} instead of ${expectedLastPath}`];
}

function rawErrorSentinelIssues(text: string): string[] {
  const issues: string[] = [];
  if (/SENTINEL/i.test(text)) issues.push('raw error sentinel leaked');
  if (/https?:\/\//i.test(text)) issues.push('raw error URL leaked');
  if (/(?:^|[^\d])(?:401|403|500|502|503)(?!\d)/.test(text)) issues.push('raw error status leaked');
  if (/traceback|stack trace/i.test(text)) issues.push('stack trace leaked');
  return issues;
}

test.describe('W2 navigation @negative fixtures', () => {
  test('@negative pre-hydration empty nav pop-in fails the detector', async ({ page }) => {
    await page.setContent(`<!doctype html><html><body><div id="app-sidebar-nav"><nav aria-label="Main navigation"><button>Patients</button></nav></div></body></html>`);
    const issues = await page.evaluate(() => {
      const issues: string[] = [];
      const nav = document.querySelector('#app-sidebar-nav nav');
      if (!nav) return ['missing sidebar nav'];
      const skeleton = document.querySelector('[role="status"][aria-busy="true"]');
      if (!skeleton) issues.push('pre-hydration nav painted without aria-busy skeleton');
      if (nav.querySelector('button, a')) {
        if (!skeleton) issues.push('permission nav buttons painted before hydration');
      }
      return issues;
    });
    expect(issues).toEqual(expect.arrayContaining([
      'pre-hydration nav painted without aria-busy skeleton',
      'permission nav buttons painted before hydration',
    ]));

    await page.setContent(`<!doctype html><html><body><div id="app-sidebar-nav"><div role="status" aria-busy="true" aria-label="Checking access…" data-testid="sidebar-skeleton"><span>Checking access…</span></div></div></body></html>`);
    const clean = await page.evaluate(() => {
      const skeleton = document.querySelector('[role="status"][aria-busy="true"]');
      if (!skeleton) return ['missing skeleton'];
      const focusables = skeleton.querySelectorAll('a, button, input, select, textarea, [tabindex]');
      return focusables.length ? ['skeleton is focusable'] : [];
    });
    expect(clean).toEqual([]);
  });

  test('@negative multi-open accordion fixture fails the detector', async ({ page }) => {
    await page.setContent(`<!doctype html><html><body><nav>
      <button data-as-nav-item aria-expanded="true">Care Directory</button>
      <button data-as-nav-item aria-expanded="true">Patient Record</button>
    </nav></body></html>`);
    const issues = await page.evaluate(() => Array.from(document.querySelectorAll('[data-as-nav-item][aria-expanded="true"]')).length > 1
      ? ['multiple expanded groups']
      : []);
    expect(issues).toEqual(['multiple expanded groups']);

    await page.setContent(`<!doctype html><html><body><nav>
      <button data-as-nav-item aria-expanded="false">Care Directory</button>
      <button data-as-nav-item aria-expanded="true">Patient Record</button>
    </nav></body></html>`);
    const clean = await page.evaluate(() => Array.from(document.querySelectorAll('[data-as-nav-item][aria-expanded="true"]')).length > 1
      ? ['multiple expanded groups']
      : []);
    expect(clean).toEqual([]);
  });

  test('@negative wrong active item and legacy query/hash loss fail the detectors', async ({ page }) => {
    await page.setContent(`<!doctype html><html><body><nav>
      <button data-as-nav-item aria-current="page">Dashboard</button>
      <button data-as-nav-item>Patients</button>
    </nav></body></html>`);
    const activeIssues = await page.evaluate(() => {
      const active = document.querySelector('[data-as-nav-item][aria-current="page"]') as HTMLElement | null;
      return active?.textContent?.trim() === 'Patients' ? [] : [`wrong active item: ${active?.textContent?.trim() ?? 'none'}`];
    });
    expect(activeIssues).toEqual(['wrong active item: Dashboard']);

    expect(legacyRedirectIssues('/admin/audit?q=x#h', '/admin/tenant/audit')).toEqual(expect.arrayContaining([
      'query string lost on legacy redirect',
      'hash lost on legacy redirect',
    ]));
    expect(legacyRedirectIssues('/admin/audit?q=x#h', '/admin/tenant/audit?q=x#h')).toEqual([]);
  });

  test('@negative layer return to General and raw-error sentinel leak fail the detectors', () => {
    expect(layerReturnIssues('/settings/general', '/settings/security')).toEqual([
      'layer returned /settings/general instead of /settings/security',
    ]);
    expect(layerReturnIssues('/settings/security', '/settings/security')).toEqual([]);

    expect(rawErrorSentinelIssues('SENTINEL_INTERNAL_500 https://internal.invalid/secret')).toEqual(expect.arrayContaining([
      'raw error sentinel leaked',
      'raw error URL leaked',
      'raw error status leaked',
    ]));
    expect(rawErrorSentinelIssues('Something went wrong while loading your account. Try again, or sign out and sign in again.')).toEqual([]);
  });
});
