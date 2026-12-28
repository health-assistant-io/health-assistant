/**
 * Plan 0023 W1 — Playwright geometry and fail-closed negative fixtures for the
 * responsive shell/navigation/layout scope.
 *
 * Geometry tests run against the seeded demo stack (no silent skip: the demo
 * and system-admin runbook env is required). The @negative tests are
 * self-contained DOM fixtures that inject the exact regressions W1 fixes and
 * prove the detectors fail on them.
 */
import { test, expect, type Page } from '@playwright/test';
import { loginDemo, loginSystemAdmin, measureMainOverflow } from './ux-helpers';

type Issue = string;

const ROUTE_READY_TIMEOUT = 20_000;

async function waitForRouteReady(page: Page, selectors: string[], label: string) {
  for (const selector of selectors) {
    await expect(page.locator(selector).first(), `${label}: ${selector}`).toBeVisible({
      timeout: ROUTE_READY_TIMEOUT,
    });
  }
  await page.waitForLoadState('networkidle', { timeout: ROUTE_READY_TIMEOUT }).catch(() => undefined);
  for (const selector of selectors) {
    await expect(page.locator(selector).first(), `${label}: ${selector}`).toBeVisible({
      timeout: ROUTE_READY_TIMEOUT,
    });
  }
}

async function waitForMainHeading(page: Page, label: string) {
  await waitForRouteReady(page, ['main h1'], label);
}

async function waitForWizard(page: Page, label: string) {
  await waitForRouteReady(
    page,
    ['[data-testid="setup-compact-progress"]', '[data-testid="wizard-primary-action"]'],
    label,
  );
}

async function waitForPatientDetail(page: Page, label: string) {
  await waitForRouteReady(page, ['[data-testid="patient-detail-subheader"]'], label);
}

async function waitForOverflowToSettle(page: Page, timeout = 15_000) {
  const deadline = Date.now() + timeout;
  for (;;) {
    const overflow = await measureMainOverflow(page);
    if (overflow.mainScrollWidth <= overflow.mainClientWidth + 1 || Date.now() >= deadline) {
      return overflow;
    }
    await page.waitForTimeout(100);
  }
}

async function titleVisibilityIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    const h1s = Array.from(document.querySelectorAll('h1'));
    if (h1s.length === 0) issues.push('missing h1');
    if (h1s.length > 1) issues.push(`multiple h1 (${h1s.length})`);
    const mainH1 = document.querySelector('main h1') as HTMLElement | null;
    if (!mainH1) {
      issues.push('missing main h1');
    } else {
      const rect = mainH1.getBoundingClientRect();
      const style = getComputedStyle(mainH1);
      const visible = style.display !== 'none'
        && style.visibility !== 'hidden'
        && style.opacity !== '0'
        && rect.width > 1
        && rect.height > 1;
      if (!visible) issues.push('main h1 not visibly rendered');
    }
    if (document.querySelector('header h1, #app-sidebar-nav h1')) {
      issues.push('h1 inside header/sidebar');
    }
    return issues;
  });
}

async function backControlIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    const candidates = Array.from(
      document.querySelectorAll<HTMLElement>('button[aria-label="Back"], button[title="Back"], [data-testid="phone-back-button"]'),
    ).filter((el) => {
      const rect = el.getBoundingClientRect();
      const style = getComputedStyle(el);
      return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
    });
    if (candidates.length === 0) {
      issues.push('missing visible back control');
    } else {
      const rect = candidates[0]!.getBoundingClientRect();
      if (rect.width < 24 - 0.5 || rect.height < 24 - 0.5) {
        issues.push(`back control below 24x24 (${rect.width.toFixed(1)}x${rect.height.toFixed(1)})`);
      }
    }
    return issues;
  });
}

async function headerActionIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    const header = document.querySelector('header') as HTMLElement | null;
    if (!header) return ['missing header'];
    if (header.scrollWidth > header.clientWidth + 1) issues.push('header horizontal overflow');
    const vw = window.innerWidth;
    for (const el of Array.from(header.querySelectorAll<HTMLElement>('button, a, [role="button"]'))) {
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) continue;
      const style = getComputedStyle(el);
      if (style.visibility === 'hidden' || style.display === 'none') continue;
      if (rect.left < -1 || rect.right > vw + 1) {
        issues.push(`header control clipped (${el.getAttribute('aria-label') ?? el.textContent?.trim().slice(0, 24)})`);
      }
    }
    return issues;
  });
}

async function setupIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    const compact = document.querySelector('[data-testid="setup-compact-progress"]') as HTMLElement | null;
    if (!compact || compact.getBoundingClientRect().height <= 0) {
      issues.push('missing visible compact progress');
    }
    const sidebar = document.querySelector('[data-testid="setup-sidebar"]') as HTMLElement | null;
    if (sidebar) {
      const rect = sidebar.getBoundingClientRect();
      const style = getComputedStyle(sidebar);
      if (rect.height > 0 && style.display !== 'none' && rect.width > 0) {
        issues.push('full vertical step list visible before action');
      }
    }
    const footer = document.querySelector('[data-testid="setup-footer"]') as HTMLElement | null;
    if (footer && footer.scrollWidth > footer.clientWidth + 1) {
      issues.push('wizard footer horizontal overflow');
    }
    const primaries = Array.from(document.querySelectorAll('[data-primary-action]'));
    if (primaries.length !== 1) issues.push(`expected 1 primary action, found ${primaries.length}`);
    const saveActions = Array.from(document.querySelectorAll<HTMLElement>('[data-testid="section-save-action"]'));
    if (saveActions.length > 1) issues.push(`expected at most 1 inline save action, found ${saveActions.length}`);
    for (const save of saveActions) {
      if (/\b(?:bg-blue-600|bg-green-700)\b/.test(save.className)) {
        issues.push('inline save action uses primary fill');
      }
    }
    const status = document.querySelector('[data-testid="wizard-status"]');
    if (!status || status.getAttribute('role') !== 'status' || status.getAttribute('aria-live') !== 'polite') {
      issues.push('wizard status missing role=status/aria-live');
    }
    return issues;
  });
}

async function focusedHeaderOverlapIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    const header = document.querySelector('header') as HTMLElement | null;
    if (!header) return ['missing header'];
    const headerRect = header.getBoundingClientRect();
    const titleContainer = header.querySelector('[data-testid="focused-header-title"]') as HTMLElement | null;
    const title = titleContainer?.querySelector('p') as HTMLElement | null;
    if (!titleContainer || !title) {
      issues.push('missing focused header title');
      return issues;
    }
    const titleStyle = getComputedStyle(title);
    const titleRect = title.getBoundingClientRect();
    if (
      titleStyle.display === 'none'
      || titleStyle.visibility === 'hidden'
      || titleStyle.opacity === '0'
      || titleRect.width <= 1
      || titleRect.height <= 1
    ) {
      issues.push('focused header title not visible');
    } else {
      if (title.scrollWidth > title.clientWidth + 1) issues.push('focused header title clipped');
      if (titleRect.left < headerRect.left - 1 || titleRect.right > headerRect.right + 1) {
        issues.push('focused header title outside header');
      }
    }
    const elements = [
      ...Array.from(header.querySelectorAll<HTMLElement>(
        'button, a, [role="button"], [data-testid="admin-header-tenant"], [data-testid="admin-header-role"], [data-testid="admin-header-scope"]',
      )),
      title,
    ];
    const labelFor = (el: HTMLElement) => el.getAttribute('data-testid')
      || el.getAttribute('aria-label')
      || el.tagName.toLowerCase();
    const visible = elements
      .map((el) => ({ el, label: labelFor(el), rect: el.getBoundingClientRect() }))
      .filter(({ el, rect }) => {
        if (rect.width <= 0 || rect.height <= 0) return false;
        const style = getComputedStyle(el);
        return style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0';
      });
    for (const item of visible) {
      if (item.rect.left < headerRect.left - 1 || item.rect.right > headerRect.right + 1) {
        issues.push(`focused header item clipped: ${item.label}`);
      }
    }
    for (let i = 0; i < visible.length; i += 1) {
      for (let j = i + 1; j < visible.length; j += 1) {
        const a = visible[i]!;
        const b = visible[j]!;
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        const overlapX = Math.min(a.rect.right, b.rect.right) - Math.max(a.rect.left, b.rect.left);
        const overlapY = Math.min(a.rect.bottom, b.rect.bottom) - Math.max(a.rect.top, b.rect.top);
        if (overlapX > 1.5 && overlapY > 1.5) {
          issues.push(`focused header overlap: ${a.label} / ${b.label}`);
        }
      }
    }
    return issues;
  });
}

async function patientChromeIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    const subheaders = Array.from(document.querySelectorAll('[data-testid="patient-detail-subheader"]'));
    if (subheaders.length !== 1) issues.push(`expected 1 patient subheader, found ${subheaders.length}`);
    const toolbars = Array.from(document.querySelectorAll('main [data-sticky-toolbar]')).filter((el) => {
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    });
    if (toolbars.length > 1) issues.push('duplicate toolbar row');
    const sub = subheaders[0] as HTMLElement | undefined;
    if (sub) {
      const rect = sub.getBoundingClientRect();
      if (rect.height > 140) issues.push(`compact subheader too tall (${Math.round(rect.height)}px)`);
    }
    return issues;
  });
}

async function activeSidebarIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    const active = document.querySelector('#app-sidebar-nav [data-as-nav-item][aria-current="page"]') as HTMLElement | null;
    if (!active) return ['missing active sidebar item'];
    const rect = active.getBoundingClientRect();
    if (rect.top < 0 || rect.bottom > window.innerHeight + 1) {
      issues.push(`active sidebar item outside viewport (top ${Math.round(rect.top)}, bottom ${Math.round(rect.bottom)}, vh ${window.innerHeight})`);
    }
    return issues;
  });
}

async function duplicateToolbarIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const visible = Array.from(document.querySelectorAll('[data-sticky-toolbar], [data-testid="patient-detail-subheader"]')).filter((el) => {
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    });
    const issues: string[] = [];
    if (visible.length > 2) issues.push('duplicate sticky toolbar/subheader rows');
    const heights = visible.reduce((sum, el) => sum + el.getBoundingClientRect().height, 0);
    if (heights > 260) issues.push(`pre-content chrome too tall (${Math.round(heights)}px)`);
    return issues;
  });
}

async function drawerContractIssues(page: Page, expectEscapeCloses: boolean): Promise<Issue[]> {
  const issues = await page.evaluate(() => {
    const issues: string[] = [];
    const dialog = document.querySelector('[role="dialog"]') as HTMLElement | null;
    if (!dialog) return ['missing role=dialog'];
    if (dialog.getAttribute('aria-modal') !== 'true') issues.push('missing aria-modal');
    const name = dialog.getAttribute('aria-label') || dialog.getAttribute('aria-labelledby');
    if (!name) issues.push('missing accessible name');
    if (dialog.tabIndex < 0 && !dialog.querySelector('button, a, input, select, textarea')) {
      issues.push('no focusable target in dialog');
    }
    return issues;
  });
  if (expectEscapeCloses) {
    await page.keyboard.press('Escape');
    await page.waitForTimeout(120);
    const stillOpen = await page.locator('[role="dialog"]').count();
    if (stillOpen > 0) issues.push('Escape did not close the dialog');
  }
  return issues;
}

async function drawerFocusTrapAndRestoreIssues(
  page: Page,
  openerId: string,
  dialogId: string,
): Promise<Issue[]> {
  const issues: Issue[] = [];
  const focusableCount = await page.evaluate((id) => {
    const dialog = document.getElementById(id);
    if (!dialog) return 0;
    const focusables = Array.from(dialog.querySelectorAll<HTMLElement>(
      'button, a[href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
    )).filter((el) => {
      if (el.hasAttribute('disabled') || el.getAttribute('aria-disabled') === 'true') return false;
      const rect = el.getBoundingClientRect();
      const style = getComputedStyle(el);
      return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
    });
    (window as unknown as { __w1DrawerFocusables?: HTMLElement[] }).__w1DrawerFocusables = focusables;
    return focusables.length;
  }, dialogId);
  if (focusableCount === 0) return ['no focusable target in dialog'];
  await page.evaluate(() => {
    const focusables = (window as unknown as { __w1DrawerFocusables?: HTMLElement[] }).__w1DrawerFocusables ?? [];
    focusables[focusables.length - 1]?.focus();
  });
  await page.keyboard.press('Tab');
  const trapped = await page.evaluate((id) => {
    const dialog = document.getElementById(id);
    return Boolean(dialog && document.activeElement && dialog.contains(document.activeElement));
  }, dialogId);
  if (!trapped) issues.push('focus escaped dialog (no trap)');

  const opener = page.locator(`#${openerId}`);
  await opener.focus();
  await opener.click();
  await page.waitForTimeout(50);
  await page.keyboard.press('Escape');
  await page.waitForTimeout(50);
  const restored = await page.evaluate(
    (id) => document.activeElement === document.getElementById(id),
    openerId,
  );
  if (!restored) issues.push('focus not restored to opener');
  return issues;
}

async function mobileCreateIapIssues(page: Page): Promise<Issue[]> {
  return page.evaluate(() => {
    const issues: string[] = [];
    if (document.querySelector('[data-testid="mobile-create-fab"], [data-testid="mobile-create-button"], [data-testid="mobile-patient-chip"]')) {
      issues.push('mobile Create FAB/patient chip present under HITL-UX-01 C hold');
    }
    return issues;
  });
}

test.describe('W1 shell navigation geometry', () => {
  test.beforeEach(async ({ page }) => {
    expect(process.env.HA_FRONTEND_URL, 'HA_FRONTEND_URL required').toBeTruthy();
    expect(process.env.HA_API_URL, 'HA_API_URL required').toBeTruthy();
    await page.setViewportSize({ width: 390, height: 844 });
  });

  test('@shell @mobile phone/focused visible title, back control and no overflow', async ({ page, context, request }) => {
    const auth = await loginDemo(context, request);
    const patientId = String(auth.patient?.id ?? '');
    expect(patientId, 'demo seed patient required').toBeTruthy();

    for (const vp of [{ width: 320, height: 720 }, { width: 390, height: 844 }]) {
      await page.setViewportSize(vp);
      for (const route of ['/patients', '/catalogs', '/dashboard']) {
        await page.goto(route, { waitUntil: 'domcontentloaded' });
        await waitForMainHeading(page, `${route} @ ${vp.width}`);
        const overflow = await waitForOverflowToSettle(page);
        expect(await titleVisibilityIssues(page), `${route} title @ ${vp.width}`).toEqual([]);
        expect(await headerActionIssues(page), `${route} header @ ${vp.width}`).toEqual([]);
        expect(overflow.mainScrollWidth, `${route} main overflow @ ${vp.width}`).toBeLessThanOrEqual(overflow.mainClientWidth + 1);
      }
      // Back affordance on a sub-page with showBackButton (patient detail).
      await page.goto(`/patients/${patientId}`, { waitUntil: 'domcontentloaded' });
      await waitForPatientDetail(page, `/patients/${patientId} @ ${vp.width}`);
      await waitForMainHeading(page, `/patients/${patientId} @ ${vp.width}`);
      expect(await backControlIssues(page), `phone back @ ${vp.width}`).toEqual([]);
      expect(await titleVisibilityIssues(page), `patient detail title @ ${vp.width}`).toEqual([]);
    }

    // Focused settings/admin shells visibly render the page title.
    for (const route of ['/settings/general', '/admin/tenant/settings']) {
      for (const vp of [
        { width: 390, height: 844 },
        { width: 640, height: 800 },
        { width: 768, height: 1024 },
        { width: 1024, height: 768 },
        { width: 1366, height: 768 },
      ]) {
        await page.setViewportSize(vp);
        await page.goto(route, { waitUntil: 'domcontentloaded' });
        await waitForMainHeading(page, `${route} @ ${vp.width}`);
        expect(await titleVisibilityIssues(page), `${route} focused title @ ${vp.width}`).toEqual([]);
        expect(await focusedHeaderOverlapIssues(page), `${route} focused header overlap @ ${vp.width}`).toEqual([]);
      }
    }
  });

  test('@shell @mobile drawer dialog, Escape/focus restore, scroll lock and sidebar active item at 768h', async ({ page, context, request }) => {
    const auth = await loginDemo(context, request);
    const patientId = String(auth.patient?.id ?? '');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await waitForMainHeading(page, '/dashboard drawer');

    const opener = page.locator('button[aria-controls="app-sidebar-nav"]').first();
    await opener.waitFor({ state: 'visible' });
    await opener.focus();
    await opener.click();
    const dialog = page.getByRole('dialog');
    await dialog.waitFor({ state: 'visible' });
    expect(await dialog.getAttribute('aria-modal')).toBe('true');
    expect(await dialog.getAttribute('aria-label')).toBeTruthy();
    await expect.poll(() => page.evaluate(() => Boolean(document.querySelector('[role="dialog"]')?.contains(document.activeElement)))).toBe(true);
    const locked = await page.evaluate(() =>
      document.body.style.overflow === 'hidden'
      || document.body.hasAttribute('data-scroll-locked')
      || document.documentElement.hasAttribute('data-scroll-locked'),
    );
    expect(locked, 'body scroll locked while drawer open').toBe(true);

    // Focus trap: Tab cycles stay inside the dialog.
    for (let i = 0; i < 6; i += 1) {
      await page.keyboard.press('Tab');
      const inside = await page.evaluate(() => Boolean(document.querySelector('[role="dialog"]')?.contains(document.activeElement)));
      expect(inside, 'focus trapped inside drawer').toBe(true);
    }

    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
    const unlocked = await page.evaluate(() =>
      document.body.style.overflow !== 'hidden'
      && !document.body.hasAttribute('data-scroll-locked')
      && !document.documentElement.hasAttribute('data-scroll-locked'),
    );
    expect(unlocked, 'body scroll restored after drawer close').toBe(true);
    await expect.poll(() => page.evaluate(() => document.activeElement === document.querySelector('button[aria-controls="app-sidebar-nav"]'))).toBe(true);

    // Safe overlay click closes the drawer.
    await opener.click();
    await page.getByRole('dialog').waitFor({ state: 'visible' });
    await page.mouse.click(360, 420);
    await page.getByRole('dialog').waitFor({ state: 'detached' });

    // 768px-tall laptop: the active sidebar item stays inside the viewport.
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto(`/patients/${patientId}`, { waitUntil: 'domcontentloaded' });
    await waitForPatientDetail(page, `/patients/${patientId} laptop`);
    await waitForMainHeading(page, `/patients/${patientId} laptop`);
    await page
      .locator('#app-sidebar-nav [data-as-nav-item][aria-current="page"]')
      .first()
      .waitFor({ state: 'visible', timeout: ROUTE_READY_TIMEOUT });
    await expect.poll(async () => activeSidebarIssues(page), { timeout: 5_000 }).toEqual([]);
    const compact = await page.locator('#app-sidebar-nav nav[data-as="sidebar-nav"]').getAttribute('data-as-compact');
    expect(compact).not.toBeNull();
  });

  test('@shell @mobile wizard responsive layout and patient compact chrome', async ({ page, context, request }) => {
    const auth = await loginDemo(context, request);
    const patientId = String(auth.patient?.id ?? '');
    for (const vp of [{ width: 360, height: 800 }, { width: 390, height: 844 }]) {
      await page.setViewportSize(vp);
      for (const route of [`/patients/${patientId}/setup`, '/setup/wizard']) {
        await page.goto(route, { waitUntil: 'domcontentloaded' });
        await waitForWizard(page, `${route} @ ${vp.width}`);
        const overflow = await waitForOverflowToSettle(page);
        expect(await setupIssues(page), `${route} wizard issues @ ${vp.width}`).toEqual([]);
        expect(overflow.mainScrollWidth, `${route} overflow @ ${vp.width}`).toBeLessThanOrEqual(overflow.mainClientWidth + 1);
      }
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`/patients/${patientId}`, { waitUntil: 'domcontentloaded' });
    await waitForPatientDetail(page, `/patients/${patientId} compact`);
    expect(await patientChromeIssues(page)).toEqual([]);
    expect(await duplicateToolbarIssues(page)).toEqual([]);
  });

  test('@system @shell focused admin header context and actions at phone/tablet', async ({ page, context, request }) => {
    expect(process.env.HA_SYSTEM_EMAIL, 'HA_SYSTEM_EMAIL required').toBeTruthy();
    expect(process.env.HA_SYSTEM_PASSWORD, 'HA_SYSTEM_PASSWORD required').toBeTruthy();
    const ok = await loginSystemAdmin(context, request);
    expect(ok, 'system admin login required').toBe(true);
    for (const vp of [
      { width: 390, height: 844 },
      { width: 768, height: 1024 },
      { width: 1024, height: 768 },
      { width: 1366, height: 768 },
    ]) {
      await page.setViewportSize(vp);
      for (const route of ['/admin/system/settings', '/admin/tenant/settings']) {
        await page.goto(route, { waitUntil: 'domcontentloaded' });
        await waitForMainHeading(page, `${route} @ ${vp.width}`);
        expect(await titleVisibilityIssues(page), `${route} system title @ ${vp.width}`).toEqual([]);
        expect(await headerActionIssues(page), `${route} system header @ ${vp.width}`).toEqual([]);
        expect(await focusedHeaderOverlapIssues(page), `${route} focused header overlap @ ${vp.width}`).toEqual([]);
        if (vp.width >= 768) {
          await expect(page.getByTestId('admin-header-tenant'), `${route} tenant badge @ ${vp.width}`).toBeVisible();
          await expect(page.getByTestId('admin-header-role'), `${route} role badge @ ${vp.width}`).toBeVisible();
          await expect(page.getByTestId('admin-header-scope'), `${route} scope badge @ ${vp.width}`).toBeVisible();
        }
        expect(await page.locator('[data-testid="patient-select-trigger"]').count(), `${route} no patient select`).toBe(0);
        expect(await mobileCreateIapIssues(page)).toEqual([]);
      }
    }
  });

  test('@shell layer-converted popups render above content', async ({ page, context, request }) => {
    await loginDemo(context, request);
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await waitForMainHeading(page, '/dashboard popup');
    const trigger = page.locator('[data-testid="patient-select-trigger"]').first();
    await trigger.waitFor({ state: 'visible', timeout: ROUTE_READY_TIMEOUT });
    await trigger.click();
    const dropdown = page.locator('.z-\\[var\\(--ha-z-dropdown\\)\\]').first();
    await dropdown.waitFor({ state: 'visible' });
    const z = await dropdown.evaluate((el) => {
      const style = getComputedStyle(el);
      const header = document.querySelector('header');
      const headerZ = header ? Number(getComputedStyle(header).zIndex) || 0 : 0;
      const rect = el.getBoundingClientRect();
      return {
        z: Number(style.zIndex) || 0,
        headerZ,
        fits: rect.left >= -1 && rect.right <= window.innerWidth + 1,
      };
    });
    expect(z.z).toBeGreaterThan(z.headerZ);
    expect(z.z).toBeGreaterThanOrEqual(600);
    expect(z.fits).toBe(true);
  });
});

test.describe('W1 shell navigation @negative fixtures', () => {
  test('@negative missing/non-visible phone title and duplicate h1 fail the detector', async ({ page }) => {
    await page.setContent(`<!doctype html><html><head><style>
      .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0,0,0,0); }
    </style></head><body>
      <header><h1>Brand h1 should not be in header</h1></header>
      <main><h1 class="sr-only">Hidden title</h1><h1>Duplicate</h1></main>
    </body></html>`);
    const issues = await titleVisibilityIssues(page);
    expect(issues).toEqual(expect.arrayContaining(['multiple h1 (3)', 'main h1 not visibly rendered', 'h1 inside header/sidebar']));

    await page.setContent(`<!doctype html><html><body><main><h1>Visible title</h1></main></body></html>`);
    expect(await titleVisibilityIssues(page)).toEqual([]);
  });

  test('@negative missing or <24px back control fails the detector', async ({ page }) => {
    await page.setContent(`<!doctype html><html><body><header><button aria-label="Home">x</button></header><main></main></body></html>`);
    expect(await backControlIssues(page)).toContain('missing visible back control');
    await page.setContent(`<!doctype html><html><body><header><button aria-label="Back" style="width:20px;height:20px">x</button></header></body></html>`);
    expect((await backControlIssues(page)).some((i) => i.includes('below 24x24'))).toBe(true);
    await page.setContent(`<!doctype html><html><body><header><button aria-label="Back" style="width:24px;height:24px">x</button></header></body></html>`);
    expect(await backControlIssues(page)).toEqual([]);
  });

  test('@negative clipped header action cluster and duplicate toolbar/chrome regression fail the detector', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 720 });
    await page.setContent(`<!doctype html><html><body>
      <header style="display:flex;width:320px;overflow:visible">
        <button aria-label="Clipped action" style="position:absolute;left:300px;width:70px;height:32px">x</button>
      </header>
    </body></html>`);
    expect((await headerActionIssues(page)).some((i) => i.includes('clipped'))).toBe(true);
    await page.setContent(`<!doctype html><html><body><header><button aria-label="Fit" style="width:24px;height:24px">x</button></header></body></html>`);
    expect(await headerActionIssues(page)).toEqual([]);

    await page.setContent(`<!doctype html><html><body><main>
      <div data-sticky-toolbar style="height:80px">one</div>
      <div data-testid="patient-detail-subheader" style="height:120px">two</div>
      <div data-sticky-toolbar style="height:100px">three</div>
    </main></body></html>`);
    expect(await duplicateToolbarIssues(page)).not.toEqual([]);
    expect(await patientChromeIssues(page)).not.toEqual([]);
    await page.setContent(`<!doctype html><html><body><main><div data-testid="patient-detail-subheader" style="height:56px">ok</div></main></body></html>`);
    expect(await duplicateToolbarIssues(page)).toEqual([]);
    expect(await patientChromeIssues(page)).toEqual([]);
  });

  test('@negative wizard footer overflow and full vertical step list above action fail the detector', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.setContent(`<!doctype html><html><body><main>
      <div data-testid="setup-sidebar" style="display:block;height:200px">full list</div>
      <div data-testid="setup-step-list">steps</div>
      <div data-testid="setup-compact-progress" style="height:30px">progress</div>
      <div data-testid="setup-footer" style="width:200px"><div style="width:600px;height:40px">overflow</div></div>
      <button data-testid="wizard-primary-action" data-primary-action="true">Next</button>
      <button data-testid="wizard-primary-action" data-primary-action="true">Finish</button>
      <button data-testid="section-save-action" class="bg-blue-600">Save</button>
      <div data-testid="wizard-status">status</div>
    </main></body></html>`);
    const issues = await setupIssues(page);
    expect(issues).toEqual(expect.arrayContaining([
      'full vertical step list visible before action',
      'wizard footer horizontal overflow',
      'expected 1 primary action, found 2',
      'inline save action uses primary fill',
      'wizard status missing role=status/aria-live',
    ]));
    await page.setContent(`<!doctype html><html><body><main>
      <div data-testid="setup-sidebar" style="display:none">full list</div>
      <div data-testid="setup-compact-progress" style="height:30px">progress</div>
      <div data-testid="setup-footer" style="width:300px"><div style="width:200px;height:40px">fits</div></div>
      <button data-testid="section-save-action" class="border bg-white">Save</button>
      <button data-testid="wizard-primary-action" data-primary-action="true">Save &amp; continue</button>
      <div data-testid="wizard-status" role="status" aria-live="polite">status</div>
    </main></body></html>`);
    expect(await setupIssues(page)).toEqual([]);
  });

  test('@negative focused header overlap and clipped title fail the detector', async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.setContent(`<!doctype html><html><body>
      <header style="display:flex;align-items:center;position:relative;width:100%;height:48px">
        <div data-testid="focused-header-title" style="width:120px;overflow:hidden"><p style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">Very long focused settings title</p></div>
        <button aria-label="Overlapping action" style="position:absolute;left:40px;top:8px;width:80px;height:32px">x</button>
      </header>
    </body></html>`);
    const issues = await focusedHeaderOverlapIssues(page);
    expect(issues.some((issue) => issue.includes('overlap'))).toBe(true);
    expect(issues.some((issue) => issue.includes('clipped'))).toBe(true);
    await page.setContent(`<!doctype html><html><body>
      <header style="display:flex;align-items:center;justify-content:space-between;width:100%;height:48px">
        <div data-testid="focused-header-title" style="min-width:0;flex:1"><p style="margin:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">General</p></div>
        <button aria-label="Account" style="width:32px;height:32px;flex:none">x</button>
      </header>
    </body></html>`);
    expect(await focusedHeaderOverlapIssues(page)).toEqual([]);
  });

  test('@negative drawer lacking aria-modal/name/Escape and active item below 768px fold fail the detector', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.setContent(`<!doctype html><html><body><div role="dialog" id="drawer"><button>Only</button></div></body></html>`);
    const drawerIssues = await drawerContractIssues(page, true);
    expect(drawerIssues).toEqual(expect.arrayContaining(['missing aria-modal', 'missing accessible name', 'Escape did not close the dialog']));

    await page.setContent(`<!doctype html><html><body><div role="dialog" aria-modal="true" aria-label="Main navigation"><button>Close</button></div></body></html>`);
    await page.evaluate(() => {
      document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') document.querySelector('[role="dialog"]')?.remove();
      });
    });
    expect(await drawerContractIssues(page, true)).toEqual([]);

    await page.setContent(`<!doctype html><html><body>
      <button id="drawer-opener">Open navigation</button>
      <div id="drawer-dialog" role="dialog" aria-modal="true" aria-label="Main navigation" style="display:block">
        <button id="drawer-first">Close</button>
        <button id="drawer-last">Last</button>
      </div>
      <button id="outside">Outside</button>
    </body></html>`);
    await page.evaluate(() => {
      const opener = document.getElementById('drawer-opener')!;
      const drawer = document.getElementById('drawer-dialog')!;
      opener.addEventListener('click', () => {
        drawer.style.setProperty('display', 'block');
        document.getElementById('drawer-first')?.focus();
      });
      document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') drawer.style.setProperty('display', 'none');
      });
    });
    const focusIssues = await drawerFocusTrapAndRestoreIssues(page, 'drawer-opener', 'drawer-dialog');
    expect(focusIssues).toEqual(expect.arrayContaining([
      'focus escaped dialog (no trap)',
      'focus not restored to opener',
    ]));

    await page.setViewportSize({ width: 1366, height: 768 });
    await page.setContent(`<!doctype html><html><body>
      <div id="app-sidebar-nav"><nav><button data-as-nav-item aria-current="page" style="position:absolute;top:900px;height:36px">Active</button></nav></div>
    </body></html>`);
    expect((await activeSidebarIssues(page)).some((i) => i.includes('outside viewport'))).toBe(true);
    await page.setContent(`<!doctype html><html><body>
      <div id="app-sidebar-nav"><nav><button data-as-nav-item aria-current="page" style="position:absolute;top:100px;height:36px">Active</button></nav></div>
    </body></html>`);
    expect(await activeSidebarIssues(page)).toEqual([]);
  });

  test('@negative mobile Create FAB/patient chip fixture under HITL-UX-01 C hold fails the detector', async ({ page }) => {
    await page.setContent(`<!doctype html><html><body><button data-testid="mobile-create-fab">+</button></body></html>`);
    expect(await mobileCreateIapIssues(page)).toContain('mobile Create FAB/patient chip present under HITL-UX-01 C hold');
    await page.setContent(`<!doctype html><html><body><header><button aria-label="Open sidebar">menu</button></header></body></html>`);
    expect(await mobileCreateIapIssues(page)).toEqual([]);
  });
});
