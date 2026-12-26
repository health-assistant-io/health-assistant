/**
 * Plan 0022 W4 — scoped before/after capture + fail-closed audit pre-copy check.
 *
 * Theme ordering (tester defect 0022-W4/1): every navigation `goto`s a real
 * origin first and only then calls `setDark` — `localStorage` access is denied
 * on `about:blank`, so applying the theme before the first `goto` threw and
 * the run died with zero screenshots. Each viewport/theme iteration now starts
 * from a loaded app page and the theme persists via `localStorage` across
 * route navigations.
 *
 * Runs only through `playwright.w4-capture.config.ts` (`.capture.ts` so the
 * default `.*\.spec\.ts` matrix match excludes it). Every write goes through
 * `assertCapturePathContained`, which fails closed (no writes) when
 * `HA_CAPTURE_OUT` is unset, resolves outside
 * `dev/projects/health-assistant/plans/evidence/ux-2026-12-22/`, or resolves
 * inside the product repo — including symlink escapes, re-resolved after
 * `mkdir` and again immediately before each write. The pre-capture server
 * guard (`assertDemoServer`) aborts on a missing/false/error demo response and
 * records only the server-reported mode. No storage-state, cookie, HAR,
 * network or console capture; every manifest/reporter record passes
 * `assertNoCredentialLeak`. The AuditViewer capture is the collapsed masked
 * view only, asserted through the shared `auditCaptureGuard` predicates.
 */
import { test, expect, type Locator, type Page, type APIRequestContext } from '@playwright/test';
import {
  existsSync,
  lstatSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
  type Stats,
} from 'node:fs';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';

import { API_URL, loginDemo, setDark } from './ux-helpers';

// Synthetic clinical-event fixture (round 5, duplicated in
// e2e/target-size.spec.ts — the W4 allowlist has no shared helper file).
// The demo seed has 0 clinical events, so `/events/<id>` renders the
// not-found state and the ClinicalEventDetail changed controls never appear
// in evidence. The fixture intercepts ONLY the three GET endpoints the detail
// page needs (event detail, body structure, anatomy graph) with a minimal,
// clearly synthetic, PHI-free API-shaped payload. The real `/events` list
// capture stays real: the list endpoint is NOT intercepted. No backend writes
// occur — every interception is `route.fulfill` on a GET.
const SYNTHETIC_EVENT_ID = 'w4-synthetic-event';
const SYNTHETIC_STRUCTURE_ID = 'w4-synthetic-structure';
const SYNTHETIC_RELATED_ID = 'w4-synthetic-related';

/** The collapsible InfoSection header toggle in the visible catalog preview. */
const INFO_SECTION_TOGGLE = '[role="tabpanel"]:visible button[aria-expanded]';

function syntheticStructure(
  id: string = SYNTHETIC_STRUCTURE_ID,
  name = 'Synthetic Demo Structure (W4 fixture)',
): Record<string, unknown> {
  return {
    id,
    name,
    slug: id,
    category: 'ORGAN',
    class_concept_slug: 'organ',
    class_concept_name: 'Organ',
    standard_system: 'snomed',
    standard_code: 'w4-synthetic',
    description: 'Synthetic demo fixture for W4 capture geometry. Not clinical data.',
    scope: 'global',
    display: null,
  };
}

function syntheticEvent(): Record<string, unknown> {
  return {
    id: SYNTHETIC_EVENT_ID,
    patient_id: 'w4-synthetic-patient',
    title: 'Synthetic Demo Event (W4 fixture)',
    status: 'ACTIVE',
    type_details: {
      id: 'w4-synthetic-type',
      name: 'Synthetic Demo Type',
      slug: 'w4-synthetic',
      color: '#6366f1',
    },
    onset_date: '2026-01-01T00:00:00Z',
    event_metadata: { body_location: { id: SYNTHETIC_STRUCTURE_ID, type: 'anatomy_structure' } },
    occurrences: [],
    examinations: [],
    observations: [],
    coding_system: 'SNOMED',
    code: 'w4-synthetic',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  };
}

function syntheticGraph(): Record<string, unknown> {
  return {
    root_id: SYNTHETIC_STRUCTURE_ID,
    nodes: [
      { ...syntheticStructure(), depth: 0 },
      { ...syntheticStructure(SYNTHETIC_RELATED_ID, 'Synthetic Related Structure (W4 fixture)'), depth: 1 },
    ],
    edges: [
      {
        source_id: SYNTHETIC_STRUCTURE_ID,
        target_id: SYNTHETIC_RELATED_ID,
        relation_type: 'PART_OF',
      },
    ],
  };
}

async function installSyntheticClinicalEventFixture(page: Page): Promise<void> {
  const fulfillJson = (body: Record<string, unknown>) => ({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(body),
  });
  await page.route(
    (url) => url.pathname === `/api/v1/clinical-events/${SYNTHETIC_EVENT_ID}`,
    async (route) => {
      if (route.request().method() !== 'GET') {
        await route.fallback();
        return;
      }
      await route.fulfill(fulfillJson(syntheticEvent()));
    },
  );
  await page.route(
    (url) => url.pathname === `/api/v1/anatomy/${SYNTHETIC_STRUCTURE_ID}/graph`,
    async (route) => {
      if (route.request().method() !== 'GET') {
        await route.fallback();
        return;
      }
      await route.fulfill(fulfillJson(syntheticGraph()));
    },
  );
  await page.route(
    (url) => url.pathname === `/api/v1/anatomy/${SYNTHETIC_STRUCTURE_ID}`,
    async (route) => {
      if (route.request().method() !== 'GET') {
        await route.fallback();
        return;
      }
      await route.fulfill(fulfillJson(syntheticStructure()));
    },
  );
}

async function selectCatalogFirstItem(page: Page): Promise<Locator> {
  const rows = page.locator('[data-catalog-row-button]');
  await rows.first().waitFor({ state: 'visible', timeout: 20_000 });
  await rows.first().click();
  const toggle = page.locator(INFO_SECTION_TOGGLE).first();
  await toggle.waitFor({ state: 'visible', timeout: 20_000 });
  return toggle;
}
import {
  MASKED_MARKER,
  assertAuditRowMasked,
  assertAuditRowsMasked,
  assertDemoServer,
  assertNoCredentialLeak,
  resolveDemoInstance,
  type MaskedRowMeta,
  type RenderedAuditRow,
} from '../src/utils/auditCaptureGuard';

const HERE = typeof __dirname === 'string' ? __dirname : resolve(process.cwd(), 'e2e');
const FRONTEND = resolve(HERE, '..');
const PRODUCT_REPO_ROOT = resolve(FRONTEND, '..');

test.use({ screenshot: 'off', video: 'off', trace: 'off' });
const EVIDENCE_ROOT = resolve(
  FRONTEND,
  '../../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22',
);

const BASE_SHA = 'f96b3c37fc60787ea8818f3219ee3f21b572a09f';

function captureCommand(captureSet: string): string {
  return `pnpm exec playwright test -c playwright.w4-capture.config.ts e2e/capture-w4.capture.ts --output=test-results/w4-capture-${captureSet} --reporter=line`;
}

const CAPTURE_COMMAND_PLAN_VERBATIM =
  '0022 W4 plan verbatim: pnpm exec playwright test -c playwright.w4-capture.config.ts e2e/capture-w4.capture.ts --reporter=line --trace=off --video=off --screenshot=off — Playwright 1.65.2 rejects --video=off/--screenshot=off (unknown option) and the flags are unnecessary here: the capture config and test.use force trace/video/screenshot off, so the exact runnable command omits them';

const VIEWPORTS = [
  { name: '390', width: 390, height: 844 },
  { name: '768', width: 768, height: 1024 },
  { name: '1366', width: 1366, height: 768 },
  { name: '1920', width: 1920, height: 1080 },
  { name: '2560', width: 2560, height: 1440 },
];

const THEMES = ['light', 'dark'] as const;

interface CaptureRoute {
  name: string;
  path: string;
  maskAudit?: boolean;
}

const BASE_ROUTES: CaptureRoute[] = [
  { name: 'anatomy', path: '/anatomy' },
  { name: 'audit-collapsed-masked', path: '/admin/tenant/audit', maskAudit: true },
  { name: 'biomarkers', path: '/biomarkers' },
  { name: 'events', path: '/events' },
  { name: 'examinations', path: '/examinations' },
  { name: 'medications-catalog', path: '/medications/catalog' },
  { name: 'allergies-catalog', path: '/allergies/catalog' },
  { name: 'biomarkers-catalog', path: '/biomarkers/catalog' },
];

type RealpathFn = (path: string) => string;
type LstatFn = (path: string) => Stats;

function lstatOrNull(path: string, lstat: LstatFn): Stats | null {
  try {
    return lstat(path);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null;
    throw error;
  }
}

function assertNoSymlinkComponents(target: string, lstat: LstatFn): void {
  const abs = resolve(target);
  const parts = abs.split(sep).filter(Boolean);
  let current = abs.startsWith(sep) ? sep : '';
  for (const part of parts) {
    current = current === sep ? sep + part : join(current, part);
    const stat = lstatOrNull(current, lstat);
    if (stat?.isSymbolicLink()) {
      throw new Error('capture aborted: symlinked path component');
    }
  }
}

function canonicalize(target: string, realpath: RealpathFn, lstat: LstatFn): string {
  assertNoSymlinkComponents(target, lstat);
  const abs = resolve(target);
  const missing: string[] = [];
  let existing = abs;
  while (!existsSync(existing)) {
    missing.unshift(basename(existing));
    const parent = dirname(existing);
    if (parent === existing) throw new Error(`capture aborted: cannot canonicalize '${target}'`);
    existing = parent;
  }
  const canonicalBase = realpath(existing);
  return missing.length ? resolve(canonicalBase, ...missing) : canonicalBase;
}

function isInside(candidate: string, root: string): boolean {
  const rel = relative(root, candidate);
  return rel !== '' && !rel.startsWith('..') && !isAbsolute(rel);
}

interface ContainmentOpts {
  evidenceRoot: string;
  repoRoot: string;
  realpath: RealpathFn;
  lstat: LstatFn;
}

function assertCapturePathContained(target: string, opts: ContainmentOpts): string {
  const canonical = canonicalize(target, opts.realpath, opts.lstat);
  const root = canonicalize(opts.evidenceRoot, opts.realpath, opts.lstat);
  if (!isInside(canonical, root)) {
    throw new Error(`capture aborted: '${target}' resolves outside the dev evidence root`);
  }
  const repo = canonicalize(opts.repoRoot, opts.realpath, opts.lstat);
  if (isInside(canonical, repo)) {
    throw new Error(`capture aborted: '${target}' resolves inside the product repo`);
  }
  return canonical;
}

function containmentOpts(): ContainmentOpts {
  return {
    evidenceRoot: EVIDENCE_ROOT,
    repoRoot: PRODUCT_REPO_ROOT,
    realpath: realpathSync as RealpathFn,
    lstat: lstatSync as LstatFn,
  };
}

function resolveCaptureOut(raw: string | undefined): string {
  if (!raw || !raw.trim()) throw new Error('capture aborted: HA_CAPTURE_OUT is unset');
  return assertCapturePathContained(resolve(raw.trim()), containmentOpts());
}

function writeCaptureFile(target: string, contents: string): string {
  const safe = assertCapturePathContained(target, containmentOpts());
  writeFileSync(safe, contents);
  return safe;
}

function screenshotPath(root: string, name: string): string {
  return assertCapturePathContained(join(root, `${name}.png`), containmentOpts());
}

function seedDbName(env: Record<string, string | undefined>): string {
  return resolveDemoInstance(env);
}

async function maskAuditRows(page: Page): Promise<MaskedRowMeta[]> {
  return page.evaluate((marker) => {
    const table = document.querySelector('[data-testid="audit-table"]');
    if (!table) return [];
    table.querySelectorAll('[title]').forEach((el) => el.removeAttribute('title'));
    return Array.from(table.querySelectorAll('[data-testid="audit-row"]')).map((row) => {
      const cells = row.querySelectorAll('td');
      const idSpan = cells[3]?.querySelector('span') ?? null;
      const hadResourceId = Boolean(
        idSpan?.textContent?.trim() && idSpan.textContent.trim() !== '—',
      );
      const hashWrap = row.querySelector('[data-testid="audit-entry_hash"]');
      const hadEntryHash = Boolean(hashWrap);
      if (cells[1]) cells[1]!.textContent = marker;
      if (idSpan) idSpan.textContent = marker;
      if (hashWrap) {
        const code = hashWrap.querySelector('code');
        if (code) code.textContent = marker;
        else hashWrap.textContent = marker;
      }
      return { hadResourceId, hadEntryHash };
    });
  }, MASKED_MARKER);
}

async function assertAuditCollapsedMasked(page: Page, meta: MaskedRowMeta[]): Promise<void> {
  const report = await page.evaluate(() => {
    const table = document.querySelector('[data-testid="audit-table"]');
    if (!table) return null;
    const rows = Array.from(table.querySelectorAll('[data-testid="audit-row"]')).map((row) => {
      const cells = row.querySelectorAll('td');
      return {
        created_at: cells[0]?.textContent?.trim() ?? '',
        actor: cells[1]?.textContent?.trim() ?? '',
        action: cells[2]?.textContent?.trim() ?? '',
        resource: cells[3]?.textContent?.trim() ?? '',
        outcome: cells[4]?.textContent?.trim() ?? '',
        hash: row.querySelector('[data-testid="audit-entry_hash"]')?.textContent?.trim() ?? '',
      };
    });
    return {
      titleCount: table.querySelectorAll('[title]').length,
      diffCount: table.querySelectorAll('[data-testid^="audit-diff-"]').length,
      chainCount: table.querySelectorAll('[data-testid="audit-chain-key"]').length,
      hashLike: /[0-9a-f]{16,}/i.test(table.textContent ?? ''),
      rows: rows as RenderedAuditRow[],
    };
  });
  expect(report, 'audit table missing').not.toBeNull();
  expect(report!.titleCount, 'audit title tooltips must be stripped').toBe(0);
  expect(report!.diffCount, 'collapsed view must expose no diff payloads').toBe(0);
  expect(report!.chainCount, 'collapsed view must expose no chain_key').toBe(0);
  expect(report!.hashLike, 'collapsed view must expose no hash material').toBe(false);
  assertAuditRowsMasked(report!.rows, meta, process.env);
}

async function discoverDetailRoutes(
  request: APIRequestContext,
  notes: string[],
): Promise<CaptureRoute[]> {
  const extra: CaptureRoute[] = [];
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
  const eventId =
    (await firstId('/clinical-events?limit=1')) ??
    (await (async () => {
      const patientId = await firstId('/patients?limit=1');
      return patientId ? firstId(`/clinical-events?patient_id=${patientId}`) : null;
    })());
  if (eventId) {
    extra.push({ name: 'events-detail', path: `/events/${eventId}` });
  } else {
    pushNote(
      notes,
      'events-detail: not available — the demo seed has no clinical events (GET /clinical-events returns 0 items); the /events list is captured',
      process.env,
    );
  }
  const examinationId = (await firstId('/examinations?limit=1')) ?? (await firstId('/examinations'));
  if (examinationId) {
    extra.push({ name: 'examinations-detail', path: `/examinations/${examinationId}` });
  } else {
    pushNote(notes, 'examinations-detail: not available — no seeded examination found', process.env);
  }
  return extra;
}

async function settleApp(page: Page): Promise<void> {
  await page.locator('main').waitFor({ state: 'visible', timeout: 20_000 });
  await page.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
  for (const button of await page.locator('.Toastify__close-button:visible').all()) {
    await button.click().catch(() => undefined);
  }
}

async function captureAnatomyStates(
  page: Page,
  finalRoot: string,
  suffix: string,
  notes: string[],
): Promise<string[]> {
  const captured: string[] = [];
  const shot = async (name: string, fullPage: boolean): Promise<void> => {
    assertCleanCaptureMeta({ route: '/anatomy', target: name, notes }, process.env);
    await page.screenshot({ path: screenshotPath(finalRoot, name), fullPage });
    captured.push(name);
  };
  try {
    await page.goto('/anatomy', { waitUntil: 'load' });
    await setDark(page, suffix.endsWith('dark'));
    await settleApp(page);
    const chips = page.locator('button[aria-pressed]');
    await chips.nth(6).waitFor({ state: 'visible', timeout: 20_000 });
    await shot(`anatomy-chips-inactive-${suffix}`, true);

    await chips.first().click();
    await expect(chips.first()).toHaveAttribute('aria-pressed', 'true');
    await page.waitForTimeout(400);
    await shot(`anatomy-chips-active-${suffix}`, true);
    await chips.first().click();
    await expect(chips.first()).toHaveAttribute('aria-pressed', 'false');
    await page.waitForTimeout(400);

    const systemButton = page.locator('div.grid button').first();
    await systemButton.waitFor({ state: 'visible', timeout: 15_000 });
    await systemButton.click();
    const viewGraph = page.getByRole('button', { name: /view graph/i }).first();
    await viewGraph.waitFor({ state: 'visible', timeout: 20_000 });
    await page.waitForTimeout(400);
    await shot(`anatomy-detail-${suffix}`, true);

    await viewGraph.hover();
    await page.waitForTimeout(400);
    await shot(`anatomy-detail-hover-${suffix}`, false);

    await viewGraph.click();
    await page.getByRole('dialog').waitFor({ state: 'visible', timeout: 20_000 });
    await page.waitForTimeout(800);
    await shot(`anatomy-graph-modal-${suffix}`, true);
    await page.keyboard.press('Escape');
  } catch (error) {
    pushNote(notes, `anatomy states ${suffix}: ${String(error).slice(0, 240)}`, process.env);
  }
  return captured;
}

/**
 * Round-5 scenario (d) evidence: the keyboard focus ring of the resized
 * anatomy figure select, the catalog InfoSection toggle on a seed-selected
 * item, and the synthetic clinical-event detail fixture. Runs at 390/1366 x
 * light/dark with names identical on the base and impl stacks; failures are
 * hard (no notes-based skipping) so the two sets can never diverge silently.
 */
async function captureScenarioEvidence(
  page: Page,
  finalRoot: string,
  notes: string[],
): Promise<string[]> {
  const captured: string[] = [];
  const shot = async (
    name: string,
    opts: { fullPage?: boolean; clip?: { x: number; y: number; width: number; height: number } } = {},
  ): Promise<void> => {
    assertCleanCaptureMeta({ route: '/w4-scenario', target: name, notes }, process.env);
    await page.screenshot({
      path: screenshotPath(finalRoot, name),
      fullPage: opts.clip ? false : (opts.fullPage ?? true),
      clip: opts.clip,
    });
    captured.push(name);
  };
  pushNote(
    notes,
    'anatomy-focus: keyboard-focused figure select (focus, Tab, Shift+Tab) for focus-ring evidence',
    process.env,
  );
  pushNote(
    notes,
    'catalog-item-info: first seeded medication catalog item selected (real demo seed; deterministic first-row selection)',
    process.env,
  );
  pushNote(
    notes,
    'events-detail synthetic fixture: synthetic clinical-event API fixture via Playwright route interception (no seed change); demo-only synthetic data; the /events list capture stays real (list endpoint not intercepted); the changed Back button renders only in the not-found state, captured as events-detail-missing',
    process.env,
  );
  pushNote(
    notes,
    'audit-collapsed-masked phone framing: the audit table still scrolls horizontally at 390/768 (table responsiveness/container strategy held under HITL-UX-03 C); a sticky first-column/identifier treatment is a W5/0023 residual (W4 is target-only)',
    process.env,
  );

  for (const width of [390, 1366]) {
    for (const theme of ['light', 'dark'] as const) {
      const suffix = `${width}-${theme}`;
      const height = width === 390 ? 844 : 768;
      await page.setViewportSize({ width, height });

      await page.goto('/anatomy', { waitUntil: 'load' });
      await setDark(page, theme === 'dark');
      await settleApp(page);
      const chips = page.locator('button[aria-pressed]');
      await chips.nth(6).waitFor({ state: 'visible', timeout: 20_000 });
      const select = page.locator('select[aria-label]').first();
      await select.waitFor({ state: 'visible', timeout: 20_000 });
      await select.focus();
      await page.keyboard.press('Tab');
      await page.keyboard.press('Shift+Tab');
      await expect(select).toBeFocused();
      await page.waitForTimeout(200);
      const selectBox = await select.boundingBox();
      expect(selectBox, `figure select geometry for ${suffix}`).not.toBeNull();
      const margin = 48;
      const clip = {
        x: Math.max(0, selectBox!.x - margin),
        y: Math.max(0, selectBox!.y - margin),
        width: 0,
        height: 0,
      };
      clip.width = Math.min(width - clip.x, selectBox!.width + margin * 2);
      clip.height = Math.min(height - clip.y, selectBox!.height + margin * 2);
      await shot(`anatomy-focus-${suffix}`, { clip });

      await page.goto('/medications/catalog', { waitUntil: 'load' });
      await setDark(page, theme === 'dark');
      await settleApp(page);
      const toggle = await selectCatalogFirstItem(page);
      await expect(toggle).toHaveAttribute('aria-expanded', 'false');
      await page.waitForTimeout(300);
      await shot(`catalog-item-info-${suffix}`, { fullPage: width !== 390 });
      await toggle.click();
      await expect(toggle).toHaveAttribute('aria-expanded', 'true');
      await page.waitForTimeout(300);
      await shot(`catalog-item-info-open-${suffix}`, { fullPage: width !== 390 });

      await installSyntheticClinicalEventFixture(page);
      await page.goto(`/events/${SYNTHETIC_EVENT_ID}`, { waitUntil: 'load' });
      await setDark(page, theme === 'dark');
      await settleApp(page);
      const graphButton = page.getByRole('button', { name: /view relations graph/i }).first();
      const anatomyButton = page.getByRole('button', { name: /open anatomy explorer/i }).first();
      await graphButton.waitFor({ state: 'visible', timeout: 20_000 });
      await anatomyButton.waitFor({ state: 'visible', timeout: 20_000 });
      await page.waitForTimeout(300);
      await shot(`events-detail-${suffix}`);
      await graphButton.click();
      await page.getByRole('dialog').waitFor({ state: 'visible', timeout: 20_000 });
      await page.waitForTimeout(800);
      await shot(`events-detail-graph-${suffix}`);
      await page.keyboard.press('Escape');

      await page.goto('/events/w4-missing-probe', { waitUntil: 'load' });
      await setDark(page, theme === 'dark');
      await settleApp(page);
      const missingBack = page.getByRole('button', { name: /^back$/i }).first();
      await missingBack.waitFor({ state: 'visible', timeout: 20_000 });
      await page.waitForTimeout(300);
      await shot(`events-detail-missing-${suffix}`);
    }
  }
  return captured;
}

function credsMissing(): string[] {
  const missing: string[] = [];
  if (!process.env.HA_DEMO_EMAIL || !process.env.HA_DEMO_PASSWORD) missing.push('HA_DEMO_EMAIL/HA_DEMO_PASSWORD');
  return missing;
}

function pushNote(notes: string[], text: string, env: Record<string, string | undefined>): void {
  assertNoCredentialLeak({ note: text }, env);
  notes.push(text);
}

function assertCleanCaptureMeta(meta: Record<string, unknown>, env: Record<string, string | undefined>): void {
  assertNoCredentialLeak(meta, env);
}

const assembled = (...parts: string[]): string => parts.join('');

const SECRET_SAMPLE = assembled('demo-secret', '-value-', '1');
const JWT_SAMPLE = assembled('ey', 'JhbGciOiJIUzI1NiJ9.', 'ey', 'JzdWIiOiIxIn0.', 'sig');
const BEARER_SAMPLE = assembled('Bearer ', 'abcdef', 'ghijklmn');
const COOKIE_SAMPLE = assembled('sessionid=', 'abc123def456', 'ghi789');
const COOKIE_HEADER_SAMPLE = assembled('session=', 'abc123def', '456');
const COOKIE_PAIR_SAMPLE = assembled('session=', 'abc123', '; token=', 'def456');
const PLANTED_SAMPLE = assembled('planted-residue-', '9f8e7d', '6c');
const HEX_SAMPLE = assembled('deadbeef', 'deadbeef');
const URL_PASSWORD_SAMPLE = assembled('url-pass', 'word-1234');
const DB_URL_SAMPLE = assembled(
  'postgresql+asyncpg://capture-user:',
  URL_PASSWORD_SAMPLE,
  '@db:5432/neuronection_health_demo',
);

test.describe('0022 W4 capture (dev evidence only)', () => {
  test.afterAll(() => {
    const resultsDir = resolve(FRONTEND, 'test-results');
    if (!existsSync(resultsDir)) return;
    for (const entry of readdirSync(resultsDir, { withFileTypes: true })) {
      if (/^w4-(capture|targets)/.test(entry.name)) {
        rmSync(join(resultsDir, entry.name), { recursive: true, force: true });
      }
    }
  });

  test('guard self-tests fail closed (path containment, non-demo, unmasked fields, credential leaks)', () => {
    expect(test.info().title).toBe(
      'guard self-tests fail closed (path containment, non-demo, unmasked fields, credential leaks)',
    );
    expect(() => resolveCaptureOut(undefined)).toThrow(/HA_CAPTURE_OUT is unset/);
    expect(() => resolveCaptureOut('   ')).toThrow(/HA_CAPTURE_OUT is unset/);
    expect(() =>
      assertCapturePathContained(join(PRODUCT_REPO_ROOT, 'frontend', 'evil.png'), containmentOpts()),
    ).toThrow(/inside the product repo|outside the dev evidence root/);
    expect(() => assertCapturePathContained('/tmp/opencode/outside.png', containmentOpts())).toThrow(
      /outside the dev evidence root/,
    );

    const scratch = '/tmp/opencode/w4-capture-guard-selftest';
    rmSync(scratch, { recursive: true, force: true });
    try {
      mkdirSync(join(scratch, 'evidence', 'x'), { recursive: true });
      mkdirSync(join(scratch, 'outside'), { recursive: true });
      mkdirSync(join(scratch, 'repo'), { recursive: true });
      writeFileSync(join(scratch, 'outside', 'sample.txt'), 'x');
      const symlinkTarget = join(scratch, 'evidence', 'escape');
      const danglingTarget = join(scratch, 'evidence', 'dangling');
      try {
        symlinkSync(join(scratch, 'outside'), symlinkTarget, 'dir');
        symlinkSync(join(scratch, 'missing-target'), danglingTarget, 'dir');
      } catch {
        /* symlink support unavailable — the injected-realpath case below still covers the logic */
      }
      const scratchOpts: ContainmentOpts = {
        evidenceRoot: join(scratch, 'evidence'),
        repoRoot: join(scratch, 'repo'),
        realpath: realpathSync as RealpathFn,
        lstat: lstatSync as LstatFn,
      };
      expect(() => assertCapturePathContained(join(scratch, 'evidence', 'ok.png'), scratchOpts)).not.toThrow();
      if (existsSync(symlinkTarget)) {
        expect(() =>
          assertCapturePathContained(join(symlinkTarget, 'leak.png'), scratchOpts),
        ).toThrow(/symlinked path component/);
      }
      if (lstatOrNull(danglingTarget, lstatSync as LstatFn)) {
        expect(() =>
          assertCapturePathContained(join(danglingTarget, 'leak.png'), scratchOpts),
        ).toThrow(/symlinked path component/);
      }
      expect(() =>
        assertCapturePathContained(join(scratch, 'evidence', 'x', 'y', 'ok.png'), {
          ...scratchOpts,
          realpath: ((p: string) =>
            p === join(scratch, 'evidence', 'x') ? '/definitely/elsewhere' : p) as RealpathFn,
        }),
      ).toThrow(/outside the dev evidence root/);
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }

    expect(() => assertDemoServer({ demo_mode: false }, { instance: 'neuronection_health_demo' })).toThrow(
      /demo_mode=true/,
    );
    expect(() => assertDemoServer({}, { instance: 'neuronection_health_demo' })).toThrow(/demo_mode=true/);
    expect(() => assertDemoServer(null, { instance: 'neuronection_health_demo' })).toThrow(/no server response/);
    expect(() => assertDemoServer({ demo_mode: true }, { instance: 'neuronection_health_prod' })).toThrow(
      /not the demo instance/,
    );
    expect(() => assertAuditRowMasked({ user_id: 'leaky' })).toThrow(/not masked/);
    expect(() => assertAuditRowMasked({ foreign_column: 'x' })).toThrow(/unexpected field/);
    expect(() => assertNoCredentialLeak({ note: BEARER_SAMPLE })).toThrow(/Bearer/);
    expect(() => assertNoCredentialLeak({ Cookie: COOKIE_HEADER_SAMPLE })).toThrow(/header key/);
    expect(() => assertNoCredentialLeak({ note: COOKIE_SAMPLE })).toThrow(/cookie/);
    expect(() => assertNoCredentialLeak({ note: assembled('prefix ', COOKIE_SAMPLE, ' suffix') })).toThrow(/cookie/);
    expect(() => assertNoCredentialLeak({ note: COOKIE_PAIR_SAMPLE })).toThrow(/cookie/);
    expect(() =>
      assertNoCredentialLeak({ note: assembled('saw ', SECRET_SAMPLE, ' in a log line') }, {
        HA_DEMO_PASSWORD: SECRET_SAMPLE,
      }),
    ).toThrow(/env value/);
    expect(() => assertNoCredentialLeak({ note: JWT_SAMPLE })).toThrow(/JWT/);

    const catchMessage = (fn: () => unknown): string => {
      try {
        fn();
      } catch (error) {
        return String(error);
      }
      return '';
    };
    const unmaskedRowMessage = catchMessage(() =>
      assertAuditRowsMasked(
        [
          {
            created_at: 't',
            actor: PLANTED_SAMPLE,
            action: 'a',
            resource: PLANTED_SAMPLE,
            outcome: 'ok',
            hash: PLANTED_SAMPLE,
          },
        ],
        [{ hadResourceId: true, hadEntryHash: true }],
      ),
    );
    expect(unmaskedRowMessage).toContain('actor field is not masked');
    expect(unmaskedRowMessage).not.toContain(PLANTED_SAMPLE);

    const residueMessage = catchMessage(() =>
      assertAuditRowsMasked(
        [
          {
            created_at: 't',
            actor: MASKED_MARKER,
            action: 'a',
            resource: `${MASKED_MARKER} ${HEX_SAMPLE}`,
            outcome: 'ok',
            hash: MASKED_MARKER,
          },
        ],
        [{ hadResourceId: true, hadEntryHash: true }],
      ),
    );
    expect(residueMessage).toContain('residue');
    expect(residueMessage).not.toContain(HEX_SAMPLE);

    const recordLeakMessage = catchMessage(() => assertAuditRowMasked({ user_id: PLANTED_SAMPLE }));
    expect(recordLeakMessage).toContain('not masked');
    expect(recordLeakMessage).not.toContain(PLANTED_SAMPLE);

    const instanceMismatchMessage = catchMessage(() =>
      assertDemoServer({ demo_mode: true }, { instance: 'neuronection_health_prod' }),
    );
    expect(instanceMismatchMessage).toContain('not the demo instance');
    expect(instanceMismatchMessage).not.toContain('neuronection_health_prod');

    const urlEnv = { HA_DATABASE_URL: DB_URL_SAMPLE };
    expect(() => assertNoCredentialLeak({ note: URL_PASSWORD_SAMPLE }, urlEnv)).toThrow(/env value/);
    expect(() =>
      assertNoCredentialLeak({ note: assembled('capture-user:', URL_PASSWORD_SAMPLE) }, urlEnv),
    ).toThrow(/env value/);
    const leakMessage = catchMessage(() => assertNoCredentialLeak({ note: URL_PASSWORD_SAMPLE }, urlEnv));
    expect(leakMessage).not.toContain(URL_PASSWORD_SAMPLE);

    const SHORT_URL_PASSWORD = assembled('q', 'z');
    const shortUrlEnv = {
      HA_DATABASE_URL: assembled('postgresql+asyncpg://user:', SHORT_URL_PASSWORD, '@db:5432/demo'),
    };
    expect(() =>
      assertNoCredentialLeak({ note: assembled('leaked ', SHORT_URL_PASSWORD) }, shortUrlEnv),
    ).toThrow(/env value/);
    const shortUrlMessage = catchMessage(() =>
      assertNoCredentialLeak({ note: assembled('leaked ', SHORT_URL_PASSWORD) }, shortUrlEnv),
    );
    expect(shortUrlMessage).not.toContain(SHORT_URL_PASSWORD);

    const SHORT_SECRET = assembled('s', 'x');
    const shortSecretEnv = { HA_DEMO_TOKEN: SHORT_SECRET };
    expect(() => assertNoCredentialLeak({ note: assembled('leaked ', SHORT_SECRET) }, shortSecretEnv)).toThrow(
      /env value/,
    );
    const shortSecretMessage = catchMessage(() =>
      assertNoCredentialLeak({ note: assembled('leaked ', SHORT_SECRET) }, shortSecretEnv),
    );
    expect(shortSecretMessage).not.toContain(SHORT_SECRET);

    expect(() => pushNote([], assembled('note with ', COOKIE_SAMPLE, ' inside'), {})).toThrow(/cookie/);
    const cleanNotes: string[] = [];
    pushNote(cleanNotes, 'plain capture note', {});
    expect(cleanNotes).toEqual(['plain capture note']);
    expect(() =>
      assertCleanCaptureMeta(
        { route: '/x', target: 'y', notes: [assembled('saw ', SECRET_SAMPLE, ' here')] },
        { HA_DEMO_PASSWORD: SECRET_SAMPLE },
      ),
    ).toThrow(/env value/);
    expect(() =>
      assertCleanCaptureMeta({ route: '/x', target: 'y', notes: [] }, {}),
    ).not.toThrow();

    const noWriteTarget = join(scratch, 'outside', 'must-not-exist.png');
    expect(() =>
      writeCaptureFile(noWriteTarget, 'x'),
    ).toThrow(/outside the dev evidence root|inside the product repo|symlinked path component/);
    expect(existsSync(noWriteTarget)).toBe(false);

    expect(() => seedDbName({})).toThrow(/cannot resolve the demo instance/);
    expect(seedDbName({ HA_DATABASE_URL: assembled('postgresql+asyncpg://u:', 'p', '@db:5432/neuronection_health_demo') })).toBe(
      'neuronection_health_demo',
    );
  });

  test('before/after captures at 390/768/1366/1920/2560 light+dark (demo stack only)', async ({
    page,
    context,
    request,
  }) => {
    expect(test.info().title).toBe(
      'before/after captures at 390/768/1366/1920/2560 light+dark (demo stack only)',
    );
    const missing = credsMissing();
    test.skip(missing.length > 0, `geometry-unverified: missing ${missing.join(', ')}`);

    let config: unknown;
    try {
      const response = await request.get(`${API_URL}/config/public`, { timeout: 8000 });
      if (!response.ok()) {
        test.skip(true, 'geometry-unverified: demo API unavailable');
        return;
      }
      config = await response.json();
    } catch {
      test.skip(true, 'geometry-unverified: demo API unavailable');
      return;
    }

    const instance = seedDbName(process.env);
    const guard = assertDemoServer(config, { instance, env: process.env });

    const captureSet =
      (process.env.HA_CAPTURE_SET ?? '').trim().replace(/[^A-Za-z0-9_-]/g, '') || 'after';
    const requestedOut = resolveCaptureOut(process.env.HA_CAPTURE_OUT);
    const outRoot =
      basename(requestedOut) === captureSet
        ? requestedOut
        : assertCapturePathContained(join(requestedOut, captureSet), containmentOpts());
    mkdirSync(outRoot, { recursive: true });
    const finalRoot = assertCapturePathContained(outRoot, containmentOpts());

    await loginDemo(context, request);

    const captured: string[] = [];
    const notes: string[] = [];
    const routes: CaptureRoute[] = [...BASE_ROUTES, ...(await discoverDetailRoutes(request, notes))];
    pushNote(
      notes,
      'demo_instance is env-asserted (HA_CAPTURE_INSTANCE or HA_DATABASE_URL); only demo_mode is server-verified',
      process.env,
    );

    for (const viewport of VIEWPORTS) {
      for (const theme of THEMES) {
        await page.setViewportSize({ width: viewport.width, height: viewport.height });
        for (const route of routes) {
          await page.goto(route.path, { waitUntil: 'load' });
          await setDark(page, theme === 'dark');
          await settleApp(page);
          if (route.maskAudit) {
            await page
              .locator('[data-testid="audit-row"]')
              .first()
              .waitFor({ state: 'visible', timeout: 20_000 });
            const maskedMeta = await maskAuditRows(page);
            await assertAuditCollapsedMasked(page, maskedMeta);
          }
          const name = `${route.name}-${viewport.name}-${theme}`;
          assertCleanCaptureMeta({ route: route.path, target: name, notes }, process.env);
          if (route.maskAudit) {
            // Settle wait + frame-pin scroll/anchor run BEFORE the final mask +
            // assert: the initial mask above already turned the text into
            // `[masked]`, so the anchor measures the masked layout, and the
            // final mask/assert pass is idempotent (no reflow → the frame
            // stays pinned). The final mask/assert is the LAST DOM action
            // immediately before the screenshot (security ordering).
            if (viewport.width <= 768) {
              await page.waitForTimeout(200);
              await page.locator('[data-testid="audit-row"]').first().evaluate((row) => {
                row.scrollIntoView({ block: 'start', behavior: 'instant' });
                const wrapper = row.closest('div');
                const outcomeCell = row.querySelectorAll('td')[4];
                if (wrapper && outcomeCell) {
                  const overflow = wrapper.scrollWidth > wrapper.clientWidth;
                  if (overflow) {
                    const cellLeft =
                      outcomeCell.getBoundingClientRect().left -
                      wrapper.getBoundingClientRect().left +
                      wrapper.scrollLeft;
                    wrapper.scrollLeft = cellLeft;
                  } else {
                    wrapper.scrollLeft = 0;
                  }
                }
              });
            }
            const freshMeta = await maskAuditRows(page);
            await assertAuditCollapsedMasked(page, freshMeta);
          }
          await page.screenshot({ path: screenshotPath(finalRoot, name), fullPage: true });
          captured.push(name);
        }
        captured.push(
          ...(await captureAnatomyStates(page, finalRoot, `${viewport.name}-${theme}`, notes)),
        );
      }
    }

    captured.push(...(await captureScenarioEvidence(page, finalRoot, notes)));

    const manifest = {
      wave: '0022-W4',
      capture_set: captureSet,
      out_dir: basename(finalRoot),
      base_sha: BASE_SHA,
      implementation_sha: process.env.HA_CAPTURE_SHA ?? 'uncommitted working tree',
      command: captureCommand(captureSet),
      command_plan_verbatim: CAPTURE_COMMAND_PLAN_VERBATIM,
      demo_instance: guard.instance,
      demo_mode: 'true (server-reported)',
      demo_instance_source:
        'env-asserted (HA_CAPTURE_INSTANCE or HA_DATABASE_URL); only demo_mode is server-verified',
      routes: routes.map((route) => route.path),
      viewports: VIEWPORTS.map((viewport) => viewport.name),
      themes: [...THEMES],
      captured,
      anatomy_states: [
        'anatomy-chips-inactive',
        'anatomy-chips-active',
        'anatomy-detail',
        'anatomy-detail-hover',
        'anatomy-graph-modal (selected node + Open + node labels)',
      ],
      set_dark_after_goto: true,
      audit_mask_check: 'passed (collapsed masked view only; diff payloads absent)',
      reduced_motion: 'n/a (no motion introduced; graph edge animation pre-existing and unchanged)',
      geometry_status:
        process.env.HA_GEOMETRY_STATUS ??
        'geometry-unverified (target-size.spec.ts not run in this capture; W5 re-verifies)',
      notes,
    };
    assertNoCredentialLeak(manifest, process.env);
    writeCaptureFile(join(finalRoot, 'manifest.json'), JSON.stringify(manifest, null, 2));

    expect(readFileSync(join(finalRoot, 'manifest.json'), 'utf8')).toContain('geometry_status');
    expect(captured.length).toBeGreaterThan(0);
  });
});
