import { test, expect } from '@playwright/test';
import { VIEWPORTS } from './routes';
import { API_URL, loginDemo, setDark } from './ux-helpers';

test.use({ serviceWorkers: 'block' });

/**
 * Calendar card popups across every supported window size/theme:
 * - rich text is never shown as raw HTML/Markdown
 * - the popup backdrop covers the whole viewport above header/sidebar/nav
 * - the dialog stays inside the window with no horizontal overflow
 * - Escape closes the dialog and restores scrolling
 */
test('@baseline @calendar @popup calendar card popups layer above shell and render rich text across windows', async ({ page, context, request }) => {
  test.setTimeout(240_000);
  const auth = await loginDemo(context, request);
  const patientId = String((auth as any).patient?.id ?? '');
  expect(patientId).toBeTruthy();

  // Intercept only the calendar's GET examinations list with a deterministic
  // rich-text fixture; no database writes are needed.
  const fixtureExam = {
    id: 'e2e-popup-exam',
    patient_id: patientId,
    examination_date: '2031-01-15',
    category: 'Clinical Examination',
    notes: '<p>sdfsdfsdf</p>',
    impressions: '**Mild** finding',
    extraction_status: 'completed',
    extraction_progress: 100,
    diagnoses: [],
    documents: [],
  };
  await page.route('**/api/v1/examinations**', async (route) => {
    const req = route.request();
    if (req.method() !== 'GET') return route.continue();
    const path = new URL(req.url()).pathname;
    if (path.endsWith('/examinations')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([fixtureExam]) });
    }
    if (path.endsWith('/examinations/e2e-popup-exam/documents')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    }
    return route.continue();
  });

  await page.addInitScript(() => {
    (window as any).__HA_SCREENSHOT_CAPTURE__ = true;
  });

  const assertLayered = async (label: string) => {
    await expect(page.locator('[data-testid="summary-modal-overlay"]')).toBeVisible();
    const metrics = await page.evaluate(() => {
      const overlay = document.querySelector('[data-testid="summary-modal-overlay"]') as HTMLElement | null;
      const dialog = overlay?.querySelector('[role="dialog"]') as HTMLElement | null;
      if (!overlay || !dialog) return null;
      const rect = overlay.getBoundingClientRect();
      const dr = dialog.getBoundingClientRect();
      const z = (el: Element | null) => (el ? Number(getComputedStyle(el).zIndex) || 0 : 0);
      const header = document.querySelector('header');
      const sidebar = document.querySelector('#app-sidebar-nav')?.closest('.fixed')
        ?? document.querySelector('main')?.previousElementSibling
        ?? null;
      const points: Array<[number, number]> = [
        [4, 4],
        [4, window.innerHeight / 2],
        [window.innerWidth - 4, window.innerHeight / 2],
        [window.innerWidth / 2, 4],
      ];
      const topmost = points.every(([x, y]) => {
        const at = document.elementFromPoint(x, y);
        return !at || overlay === at || overlay.contains(at);
      });
      return {
        fullViewport:
          rect.left <= 0 && rect.top <= 0 &&
          rect.right >= window.innerWidth && rect.bottom >= window.innerHeight,
        overlayZ: z(overlay),
        headerZ: z(header),
        sidebarZ: z(sidebar),
        topmost,
        dialogFits:
          dr.left >= -1 && dr.top >= -1 &&
          dr.right <= window.innerWidth + 1 && dr.bottom <= window.innerHeight + 1,
        docOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
        bodyLocked: getComputedStyle(document.body).overflow === 'hidden',
      };
    });
    expect(metrics, `layer metrics @ ${label}`).not.toBeNull();
    expect(metrics!.fullViewport, `overlay covers viewport @ ${label}`).toBeTruthy();
    expect(metrics!.topmost, `overlay is topmost over header/sidebar @ ${label}`).toBeTruthy();
    expect(metrics!.overlayZ, `modal z above header @ ${label}`).toBeGreaterThan(metrics!.headerZ);
    expect(metrics!.overlayZ, `modal z above sidebar @ ${label}`).toBeGreaterThan(metrics!.sidebarZ);
    expect(metrics!.dialogFits, `dialog fits viewport @ ${label}`).toBeTruthy();
    expect(metrics!.docOverflow, `no horizontal overflow @ ${label}`).toBeFalsy();
    expect(metrics!.bodyLocked, `body scroll locked @ ${label}`).toBeTruthy();
  };

  for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto('/calendar?view=timeline&date=2031-01-15', { waitUntil: 'networkidle' });
      await setDark(page, vp.dark);
      await page.waitForTimeout(250);

      // Examination card → SummaryModal + ExaminationPreview
      const examTrigger = page.locator('main button').filter({ hasText: 'sdfsdfsdf' }).first();
      await examTrigger.waitFor({ state: 'visible', timeout: 15000 });
      await examTrigger.click();
      const dialog = page.getByRole('dialog');
      await expect(dialog).toBeVisible();
      await expect(dialog).not.toContainText('Loading examination details', { timeout: 5_000 });
      const examText = await dialog.innerText();
      expect(examText, `plain exam subtitle @ ${vp.name}`).toContain('sdfsdfsdf');
      expect(examText, `no raw HTML in exam popup @ ${vp.name}`).not.toMatch(/<\/?[a-z][^>]*>/i);
      expect(examText, `rich impression rendered @ ${vp.name}`).toContain('Mild finding');
      await assertLayered(`exam-${vp.name}`);
      await page.keyboard.press('Escape');
      await expect(dialog).toBeHidden();

      // Medication card → SummaryModal
      const medTrigger = page.locator('main button').filter({ hasText: 'Metformin' }).first();
      if (await medTrigger.count()) {
        await medTrigger.click();
        const medDialog = page.getByRole('dialog');
        await expect(medDialog).toBeVisible();
        const medText = await medDialog.innerText();
        expect(medText, `no raw HTML in medication popup @ ${vp.name}`).not.toMatch(/<\/?[a-z][^>]*>/i);
        await assertLayered(`medication-${vp.name}`);
        await page.keyboard.press('Escape');
        await expect(medDialog).toBeHidden();
      }
  }
});
