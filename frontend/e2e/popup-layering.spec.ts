import { test, expect } from '@playwright/test';
import { VIEWPORTS } from './routes';
import { API_URL, loginDemo, setDark, writeGuardReportSnapshot } from './ux-helpers';

test.use({ serviceWorkers: 'block' });

/**
 * Calendar card popups across every supported window size/theme:
 * - rich text is never shown as raw HTML/Markdown
 * - the popup backdrop covers the whole viewport above header/sidebar/nav
 * - the dialog stays inside the window with no horizontal overflow
 * - Escape closes the dialog and restores scrolling
 */
test.afterEach(async ({ context }, testInfo) => {
  if (!process.env.W5_GUARD_NO_REPORT) {
    writeGuardReportSnapshot(context, 'popup', `${testInfo.project.name}-${testInfo.workerIndex}-${testInfo.retry}`);
  }
});

test('@baseline @calendar @popup calendar card popups layer above shell and render rich text across windows', async ({ page, context, request }) => {
  test.setTimeout(240_000);
  const auth = await loginDemo(context, request);
  const patientId = String((auth as any).patient?.id ?? '');
  expect(patientId).toBeTruthy();

  // Intercept only the calendar's GET examinations list with a deterministic
  // rich-text fixture; no database writes are needed.
  const longToken = 'examination_service.create_examination_with_a_very_long_unbroken_identifier';
  const fixtureExam = {
    id: 'e2e-popup-exam',
    patient_id: patientId,
    examination_date: '2031-01-15',
    category: 'Clinical Examination',
    notes: `<p>Annual checkup. The engine writes this through ${longToken} as the source.</p><p><strong>sdfsdfsdf</strong></p>`,
    impressions: '**Mild** finding',
    extraction_status: 'completed',
    extraction_progress: 100,
    diagnoses: [],
    documents: [],
  };
  const longFilename = 'dev_dummy_demo_report_with_a_really_long_filename_that_needs_two_lines.pdf';
  const fixtureDocument = {
    id: 'e2e-popup-doc',
    filename: longFilename,
    status: 'completed',
    entities: { document_category: 'Document' },
  };
  await page.route('**/api/v1/examinations**', async (route) => {
    const req = route.request();
    if (req.method() !== 'GET') return route.fulfill({ status: 405, contentType: 'text/plain', body: 'read-only guard fixture' });
    const path = new URL(req.url()).pathname;
    if (path.endsWith('/examinations')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([fixtureExam]) });
    }
    if (path.endsWith('/examinations/e2e-popup-exam/documents')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([fixtureDocument]) });
    }
    return route.abort();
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
      const examTrigger = page.locator('main button').filter({ hasText: 'Clinical Examination' }).first();
      await examTrigger.waitFor({ state: 'visible', timeout: 15000 });
      await examTrigger.click();
      const dialog = page.getByRole('dialog');
      await expect(dialog).toBeVisible();
      await expect(dialog).not.toContainText('Loading examination details', { timeout: 5_000 });
      const examText = await dialog.innerText();
      expect(examText, `plain exam subtitle @ ${vp.name}`).toContain('sdfsdfsdf');
      expect(examText, `no raw HTML in exam popup @ ${vp.name}`).not.toMatch(/<\/?[a-z][^>]*>/i);
      expect(examText, `rich impression rendered @ ${vp.name}`).toContain('Mild finding');
      expect(examText, `attachment filename visible @ ${vp.name}`).toContain(longFilename);
      const headerSubtitle = ((await page.getByTestId('summary-modal-subtitle').textContent()) ?? '').trim();
      expect(headerSubtitle, `short type subtitle without ellipsis @ ${vp.name}`).toBe('Examination');
      expect(headerSubtitle).not.toMatch(/(…|\.\.\.)$/);

      const layout = await page.evaluate(() => {
        const dialog = document.querySelector('[data-testid="summary-modal"]') as HTMLElement | null;
        const notesCard = document.querySelector('[data-testid="exam-notes-card"]') as HTMLElement | null;
        const attachments = document.querySelector('[data-testid="exam-attachments"]') as HTMLElement | null;
        const card = document.querySelector('[data-testid="exam-attachment-card"]') as HTMLElement | null;
        const filename = document.querySelector('[data-testid="exam-attachment-filename"]') as HTMLElement | null;
        if (!dialog || !notesCard || !attachments || !card || !filename) return null;
        const dr = dialog.getBoundingClientRect();
        const gr = attachments.getBoundingClientRect();
        const cr = card.getBoundingClientRect();
        const nr = notesCard.getBoundingClientRect();
        const fr = filename.getBoundingClientRect();
        const style = getComputedStyle(filename);
        const clamp = style.getPropertyValue('-webkit-line-clamp') || (style as any).webkitLineClamp;
        return {
          dialogWidth: dialog.offsetWidth,
          notesOverflowX: notesCard.scrollWidth > notesCard.clientWidth + 1,
          notesTextInsideCard: nr.right <= dr.right + 1 && nr.left >= dr.left - 1,
          attachmentFitsDialog: cr.right <= dr.right + 1 && cr.left >= dr.left - 1,
          filenameInsideCard: fr.right <= cr.right + 1 && fr.left >= cr.left - 1,
          filenameClamp: clamp,
          attachmentFullWidth: cr.width >= gr.width - 2,
          dialogNoOverflowX: dialog.scrollWidth <= dialog.clientWidth + 1,
        };
      });
      expect(layout, `layout metrics @ ${vp.name}`).not.toBeNull();
      expect(layout!.notesOverflowX, `notes text wraps inside card @ ${vp.name}`).toBeFalsy();
      expect(layout!.notesTextInsideCard, `notes card inside dialog @ ${vp.name}`).toBeTruthy();
      expect(layout!.attachmentFitsDialog, `attachment inside dialog @ ${vp.name}`).toBeTruthy();
      expect(layout!.filenameInsideCard, `filename inside attachment card @ ${vp.name}`).toBeTruthy();
      expect(layout!.filenameClamp, `filename allows two lines @ ${vp.name}`).toBe('2');
      const filenameEl = page.getByTestId('exam-attachment-filename').first();
      expect(await filenameEl.getAttribute('title'), `filename title exposes full name @ ${vp.name}`).toBe(longFilename);
      expect(((await filenameEl.textContent()) ?? '').trim(), `filename accessible text is full name @ ${vp.name}`).toBe(longFilename);
      expect(layout!.attachmentFullWidth, `attachment card uses full row width @ ${vp.name}`).toBeTruthy();
      expect(layout!.dialogNoOverflowX, `dialog has no horizontal overflow @ ${vp.name}`).toBeTruthy();
      if (vp.width >= 1366) {
        expect(layout!.dialogWidth, `wider popup on desktop @ ${vp.name}`).toBeGreaterThanOrEqual(650);
      }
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
