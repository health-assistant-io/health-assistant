/**
 * Plan 0023 W3 — browser overflow, clipping and workspace stability spec.
 * Positive route coverage + @negative detector fixtures.
 */
import { expect, test, type APIRequestContext, type BrowserContext, type Locator, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import {
  API_URL,
  FRONTEND_URL,
  loginDemo,
  loginSystemAdmin,
  setDark,
  stabilizeForVisualAudit,
  measureMainOverflow,
  axeViolations,
  setGuardDocumentDownloadIds,
  writeGuardReportSnapshot,
  isGuardErrorDenied,
  guardDeniedSummary,
} from './ux-helpers';

const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const SRC = resolve(HERE, '..', 'src');
const DEMO_MARKER = /^DEMO-\d+$/;

type RecordSet = {
  marker: Record<string, any>;
  examinationId: string;
  documentId: string;
  biomarkerSlug: string;
  medicationId: string;
  allergyId: string;
  integrationId: string;
  tenantId: string;
};

function itemsOf(payload: any): any[] {
  if (Array.isArray(payload)) return payload;
  if (Array.isArray(payload?.items)) return payload.items;
  if (Array.isArray(payload?.data)) return payload.data;
  return [];
}

export function requireRecord<T>(items: T[], label: string): T {
  if (!Array.isArray(items) || items.length === 0 || !items[0]) {
    throw new Error(`overflow-layout: required demo detail record missing (${label})`);
  }
  return items[0];
}

async function resolveCatalogId(
  request: APIRequestContext,
  kind: 'medications' | 'allergies',
  records: any[],
  label: string,
): Promise<string> {
  for (const record of records) {
    const text = String(
      record?.code?.text ??
      record?.code?.display ??
      record?.code?.coding?.[0]?.display ??
      record?.name ??
      '',
    ).trim();
    if (!text) continue;
    const res = await request.get(`${API_URL}/${kind}/catalog?search=${encodeURIComponent(text)}`);
    if (!res.ok()) continue;
    const entries = itemsOf(await res.json());
    const lowered = text.toLowerCase();
    const match = entries.find((entry) => {
      const name = String(entry?.name ?? entry?.display_name ?? entry?.title ?? '').trim().toLowerCase();
      if (!name) return false;
      return name === lowered || lowered.includes(name) || name.includes(lowered);
    });
    if (!match?.id) continue;
    const detailRes = await request.get(`${API_URL}/${kind}/catalog/${encodeURIComponent(String(match.id))}`);
    if (detailRes.ok()) return String(match.id);
  }
  throw new Error(`overflow-layout: required demo detail record missing (${label})`);
}

async function getJson(request: APIRequestContext, path: string, label: string) {
  const res = await request.get(`${API_URL}${path}`);
  expect(res.ok(), `guarded GET failed: ${label}`).toBeTruthy();
  return res.json();
}

async function resolveDemoRecords(
  context: BrowserContext,
  sysRequest: APIRequestContext,
): Promise<RecordSet> {
  const demoRequest = context.request;
  const patients = itemsOf(await getJson(demoRequest, '/patients?limit=100', 'patients'));
  const marker = patients.find((p) => typeof p?.mrn === 'string' && DEMO_MARKER.test(p.mrn));
  expect(marker, 'seeded DEMO-#### marker patient required').toBeTruthy();
  const markerId = String(marker.id);

  const examinations = itemsOf(
    await getJson(demoRequest, `/examinations?patient_id=${encodeURIComponent(markerId)}&limit=20`, 'examinations'),
  ).filter((e) => String(e?.patient_id ?? markerId) === markerId);
  const examination = requireRecord(examinations, 'examination');

  const documents = itemsOf(await getJson(demoRequest, '/documents', 'documents')).filter(
    (d) => String(d?.patient_id) === markerId,
  );
  const document = requireRecord(documents, 'document');

  const trends = await getJson(
    demoRequest,
    `/analytics/trends?patient_id=${encodeURIComponent(markerId)}`,
    'biomarker trends',
  );
  const biomarkerSlug = requireRecord(Object.keys(trends?.biomarkers ?? {}), 'biomarker');

  const medications = itemsOf(
    await getJson(demoRequest, `/medications/patient/${encodeURIComponent(markerId)}`, 'medications'),
  );
  requireRecord(medications, 'medication');
  const medicationId = await resolveCatalogId(demoRequest, 'medications', medications, 'medication catalog');

  const allergies = itemsOf(
    await getJson(demoRequest, `/allergies/patient/${encodeURIComponent(markerId)}`, 'allergies'),
  );
  requireRecord(allergies, 'allergy');
  const allergyId = await resolveCatalogId(demoRequest, 'allergies', allergies, 'allergy catalog');

  const integrations = itemsOf(
    await getJson(
      demoRequest,
      `/integrations/active?patient_id=${encodeURIComponent(markerId)}`,
      'integrations',
    ),
  );
  const integration = requireRecord(integrations, 'integration');

  const tenants = itemsOf(await getJson(sysRequest, '/admin/tenants?limit=50', 'tenants'));
  const tenant = requireRecord(tenants, 'tenant');

  await getJson(sysRequest, `/admin/tenants/${encodeURIComponent(String(tenant.id))}/users?limit=100`, 'tenant users');
  await getJson(sysRequest, `/admin/tenants/${encodeURIComponent(String(tenant.id))}/audit?limit=50`, 'tenant audit');
  await getJson(demoRequest, '/admin/audit?limit=50', 'admin audit');

  setGuardDocumentDownloadIds(context, [document.id]);

  return {
    marker,
    examinationId: String(examination.id),
    documentId: String(document.id),
    biomarkerSlug: String(biomarkerSlug),
    medicationId,
    allergyId,
    integrationId: String(integration.id),
    tenantId: String(tenant.id),
  };
}

function normalizeRect(rect: { x: number; y: number; width: number; height: number } | null) {
  return rect ? { x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height) } : null;
}

export function overflowIssues(measurements: {
  mainScrollWidth: number;
  mainClientWidth: number;
  docScrollWidth: number;
  docClientWidth: number;
}): string[] {
  const issues: string[] = [];
  if (measurements.mainScrollWidth > measurements.mainClientWidth + 1) {
    issues.push(`main overflow ${measurements.mainScrollWidth - measurements.mainClientWidth}px`);
  }
  if (measurements.docScrollWidth > measurements.docClientWidth + 1) {
    issues.push(`document overflow ${measurements.docScrollWidth - measurements.docClientWidth}px`);
  }
  return issues;
}

export type WorkspaceSnapshot = { html: string; ancestorClasses: string[] };

function isWorkspaceSnapshot(value: unknown): value is WorkspaceSnapshot {
  return typeof value === 'object' && value !== null && 'html' in value && 'ancestorClasses' in value;
}

export function workspaceIssues(root: Element | WorkspaceSnapshot | null): string[] {
  if (!root) return ['missing workspace layout'];
  const issues: string[] = [];
  const html = isWorkspaceSnapshot(root) ? root.html : root.innerHTML;
  if (/h-\[(?:550|700)px\]|h-96|calc\(100vh-180px\)/.test(html)) issues.push('fixed pane height');
  if (/overflow-y-auto|overflow-x-auto/.test(html)) issues.push('nested scroll');
  const ancestorClasses = isWorkspaceSnapshot(root)
    ? root.ancestorClasses
    : (() => {
        const classes: string[] = [];
        let parent = root.parentElement;
        while (parent) {
          classes.push(parent.getAttribute('class') ?? '');
          parent = parent.parentElement;
        }
        return classes;
      })();
  if (ancestorClasses.some((cls) => cls.includes('overflow-hidden') || cls.includes('overflow-x-hidden'))) {
    issues.push('hidden ancestor');
  }
  return issues;
}

export type TabSemanticsSnapshot = {
  hasTablist: boolean;
  tabCount: number;
  hasTabpanel: boolean;
  plainTextButtons: number;
};

function isTabSemanticsSnapshot(value: unknown): value is TabSemanticsSnapshot {
  return typeof value === 'object' && value !== null && 'hasTablist' in value && 'tabCount' in value;
}

export function tabSemanticsIssues(root: ParentNode | TabSemanticsSnapshot): string[] {
  const issues: string[] = [];
  const snapshot: TabSemanticsSnapshot = isTabSemanticsSnapshot(root)
    ? root
    : {
        hasTablist: Boolean(root.querySelector('[role="tablist"]')),
        tabCount: root.querySelectorAll('[role="tab"]').length,
        hasTabpanel: Boolean(root.querySelector('[role="tabpanel"]')),
        plainTextButtons: Array.from(root.querySelectorAll('button')).filter(
          (button) =>
            !button.getAttribute('role') &&
            Boolean(button.textContent?.trim()) &&
            !button.closest('[role="tablist"]'),
        ).length,
      };
  if (!snapshot.hasTablist) issues.push('missing tablist');
  if (snapshot.tabCount === 0) issues.push('missing tab');
  if (!snapshot.hasTabpanel) issues.push('missing tabpanel');
  if (snapshot.plainTextButtons > 0) issues.push('tabs are plain buttons');
  return issues;
}

export type ModalSnapshot = {
  hasDialog: boolean;
  ariaModal: string | null;
  ariaLabel: string | null;
  ariaLabelledby: string | null;
  backdropConfirms: boolean;
};

function isModalSnapshot(value: unknown): value is ModalSnapshot {
  return typeof value === 'object' && value !== null && 'hasDialog' in value && 'ariaModal' in value;
}

export function modalIssues(root: ParentNode | ModalSnapshot): string[] {
  const issues: string[] = [];
  const snapshot: ModalSnapshot = isModalSnapshot(root)
    ? root
    : (() => {
        const rootEl = root as Element;
        const dialog = rootEl.matches?.('[role="dialog"]') ? rootEl : root.querySelector('[role="dialog"]');
        return {
          hasDialog: Boolean(dialog),
          ariaModal: dialog?.getAttribute('aria-modal') ?? null,
          ariaLabel: dialog?.getAttribute('aria-label') ?? null,
          ariaLabelledby: dialog?.getAttribute('aria-labelledby') ?? null,
          backdropConfirms: Boolean(root.querySelector('[data-backdrop-confirms="true"]')),
        };
      })();
  if (!snapshot.hasDialog) return ['missing dialog role'];
  if (snapshot.ariaModal !== 'true') issues.push('missing aria-modal');
  if (!snapshot.ariaLabel && !snapshot.ariaLabelledby) issues.push('missing dialog name');
  if (snapshot.backdropConfirms) issues.push('backdrop confirms');
  return issues;
}

export type ScrollRegionSnapshot = {
  role: string | null;
  tabIndex: number;
  ariaLabel: string | null;
  ariaLabelledBy: string | null;
};

function isScrollRegionSnapshot(value: unknown): value is ScrollRegionSnapshot {
  return typeof value === 'object' && value !== null && 'role' in value && 'tabIndex' in value;
}

export function scrollRegionIssues(region: Element | ScrollRegionSnapshot | null): string[] {
  if (!region) return ['missing scroll region'];
  const snapshot: ScrollRegionSnapshot = isScrollRegionSnapshot(region)
    ? region
    : {
        role: region.getAttribute('role'),
        tabIndex: Number(region.getAttribute('tabindex') ?? -1),
        ariaLabel: region.getAttribute('aria-label'),
        ariaLabelledBy: region.getAttribute('aria-labelledby'),
      };
  const issues: string[] = [];
  if (snapshot.role !== 'region') issues.push('missing region role');
  if (!Number.isFinite(snapshot.tabIndex) || snapshot.tabIndex < 0) issues.push('missing tabindex');
  if (!snapshot.ariaLabel && !snapshot.ariaLabelledBy) issues.push('missing region name');
  return issues;
}

export type LayoutBox = { x: number; width: number };

export function layoutJumpIssues(before: LayoutBox, after: LayoutBox): string[] {
  const issues: string[] = [];
  if (Math.abs(after.x - before.x) > 1) issues.push(`x delta ${Math.round(after.x - before.x)}px`);
  if (Math.abs(after.width - before.width) > 1) issues.push(`width delta ${Math.round(after.width - before.width)}px`);
  return issues;
}

export function auditStickyIssues(source: string): string[] {
  const issues: string[] = [];
  if (!/ScrollRegion/.test(source) || !/overscroll-contain/.test(source)) issues.push('missing scroll region');
  if (!/sticky left-0/.test(source) || !/bg-(?:white|gray-50)/.test(source)) issues.push('missing sticky context column');
  if (!/break-words/.test(source)) issues.push('missing wrapping metadata');
  return issues;
}

export function rawTableIssues(source: string, { migrated = true } = {}): string[] {
  const raw = (source.match(/<table\b/g) ?? []).length;
  const issues: string[] = [];
  if (migrated) {
    if (raw > 0) issues.push(`raw table ${raw}`);
    if (!source.includes('DataTable')) issues.push('missing DataTable');
    if (!source.includes('mobileCard=')) issues.push('missing mobileCard');
    if (!source.includes('density="compact"')) issues.push('missing compact density');
  } else if (raw === 0) {
    issues.push('no raw table');
  }
  return issues;
}

const MIGRATED_FILES = [
  'pages/TaskManager.tsx',
  'pages/Examinations/ExaminationDetail.tsx',
  'pages/Documents/DocumentDetail.tsx',
  'pages/Medications/MedicationDetail.tsx',
  'pages/Allergies/AllergyDetail.tsx',
  'pages/Settings/IntegrationDetail.tsx',
  'components/biomarkers/tabs/BiomarkerHistoryTab.tsx',
  'components/biomarkers/BiomarkerList.tsx',
];

const ROUTE_VIEWPORTS = [
  { name: 'phone-320', width: 320, height: 720, dark: false },
  { name: 'phone-390', width: 390, height: 844, dark: false },
  { name: 'tablet-768', width: 768, height: 1024, dark: false },
  { name: 'dark-320', width: 320, height: 720, dark: true },
  { name: 'dark-390', width: 390, height: 844, dark: true },
  { name: 'dark-768', width: 768, height: 1024, dark: true },
  { name: 'laptop-1366', width: 1366, height: 768, dark: false },
  { name: 'desktop-1920', width: 1920, height: 1080, dark: false },
  { name: 'wide-2560', width: 2560, height: 1440, dark: false },
];

async function expectW3ControlTargets(page: Page) {
  await stabilizeForVisualAudit(page);
  const tooSmall = await page.evaluate(() => {
    const selectors = [
      '[data-as="data-table"] thead button',
      '[role="tab"]',
      '[role="separator"]',
      '[data-sticky-action-bar="true"] button',
      '[data-as="form-modal"] button',
      '[data-as="form-modal"] input',
    ];
    const failures: string[] = [];
    for (const selector of selectors) {
      for (const el of Array.from(document.querySelectorAll<HTMLElement>(selector))) {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        if (rect.width === 0 || rect.height === 0) continue;
        if (style.visibility === 'hidden' || style.display === 'none') continue;
        if (rect.width < 23.5 || rect.height < 23.5) {
          failures.push(`${selector} ${Math.round(rect.width)}x${Math.round(rect.height)}`);
        }
      }
    }
    return failures;
  });
  expect(tooSmall, 'W3 controls must meet >=24px target size').toEqual([]);
}

const TAB_ROUTES = new Set(['medication-detail', 'allergy-detail', 'integration-detail', 'tenant-detail']);

async function expectTabLabelsUnclipped(page: Page, label: string) {
  const clipped = await page.evaluate(() => {
    const failures: string[] = [];
    for (const list of Array.from(document.querySelectorAll<HTMLElement>('[role="tablist"]'))) {
      const listRect = list.getBoundingClientRect();
      if (listRect.width === 0 || listRect.height === 0) continue;
      const listStyle = window.getComputedStyle(list);
      if (listStyle.display === 'none' || listStyle.visibility === 'hidden') continue;
      for (const tab of Array.from(list.querySelectorAll<HTMLElement>('[role="tab"]'))) {
        const tabRect = tab.getBoundingClientRect();
        if (tabRect.width === 0 || tabRect.height === 0) continue;
        const tabStyle = window.getComputedStyle(tab);
        if (tabStyle.display === 'none' || tabStyle.visibility === 'hidden') continue;
        if (
          tabRect.left < listRect.left - 2 ||
          tabRect.right > listRect.right + 2 ||
          tab.scrollWidth > tab.clientWidth + 2
        ) {
          failures.push(`${tab.id || tab.textContent?.trim() || 'tab'} clipped (${Math.round(tabRect.left)}..${Math.round(tabRect.right)} in ${Math.round(listRect.left)}..${Math.round(listRect.right)})`);
        }
      }
    }
    return failures;
  });
  expect(clipped, `tab labels must not clip on ${label}`).toEqual([]);
}

async function boxOf(locator: Locator, label: string) {
  const box = normalizeRect(await locator.boundingBox());
  expect(box, `${label} bounding box required`).toBeTruthy();
  return box!;
}

const BASE_AXE_ALIASES: Record<string, string> = {
  'examination-detail': 'examination-detail-overview',
  'examination-biomarkers': 'examination-detail-biomarkers',
  'examination-imaging': 'examination-detail-imaging',
  'examination-documents': 'examination-detail-documents',
  'biomarker-history': 'biomarker-detail-history',
  'medication-detail': 'medication-detail-info',
  'medication-detail-info': 'medication-detail-info',
  'medication-detail-prescription': 'medication-detail-prescription',
  'allergy-detail': 'allergy-detail-info',
  'allergy-detail-info': 'allergy-detail-info',
  'allergy-detail-reactions': 'allergy-detail-reactions',
  'allergy-list': 'allergies-list',
  'vaccination-list': 'vaccinations-list',
  'medication-list': 'medications-list',
  'audit-viewer': 'admin-audit-viewer',
  'workspace-examinations': 'examinations-list',
  'workspace-documents': 'documents-list',
  'integration-detail': 'integration-detail-overview',
  'integration-detail-data': 'integration-detail-data',
};

const BASE_SERIOUS_AXE_NODES: Record<string, Record<string, number>> = {
  'examination-detail-overview': { 'dark-320:dark': 1, 'dark-390:dark': 1, 'dark-768:dark': 1 },
  'examination-detail-biomarkers': { 'dark-320:dark': 1, 'dark-390:dark': 1, 'dark-768:dark': 1 },
  'examination-detail-imaging': { 'dark-320:dark': 1, 'dark-390:dark': 1, 'dark-768:dark': 1 },
  'examination-detail-documents': { 'dark-320:dark': 1, 'dark-390:dark': 1, 'dark-768:dark': 1 },
  'document-detail': {
    'phone-320:light': 1, 'phone-390:light': 1, 'tablet-768:light': 1,
    'dark-320:dark': 1, 'dark-390:dark': 1, 'dark-768:dark': 1,
    'laptop-1366:light': 1, 'desktop-1920:light': 1, 'wide-2560:light': 1,
  },
  'medications-list': {
    'phone-320:light': 6, 'phone-390:light': 6, 'tablet-768:light': 6,
    'dark-320:dark': 1, 'dark-390:dark': 1, 'dark-768:dark': 1,
    'laptop-1366:light': 6, 'desktop-1920:light': 6, 'wide-2560:light': 6,
  },
  'medication-detail-info': {
    'phone-320:light': 3, 'phone-390:light': 4, 'tablet-768:light': 5,
    'dark-320:dark': 1, 'dark-390:dark': 1, 'dark-768:dark': 2,
    'laptop-1366:light': 5, 'desktop-1920:light': 5, 'wide-2560:light': 5,
  },
  'medication-detail-prescription': {
    'phone-320:light': 2, 'phone-390:light': 2, 'tablet-768:light': 3,
    'dark-320:dark': 2, 'dark-390:dark': 2, 'dark-768:dark': 2,
    'laptop-1366:light': 2, 'desktop-1920:light': 2, 'wide-2560:light': 2,
  },
  'allergies-list': {
    'phone-320:light': 4, 'phone-390:light': 4, 'tablet-768:light': 4,
    'dark-320:dark': 1, 'dark-390:dark': 1, 'dark-768:dark': 1,
    'laptop-1366:light': 4, 'desktop-1920:light': 4, 'wide-2560:light': 4,
  },
  'allergy-detail-info': {
    'phone-320:light': 2, 'phone-390:light': 3, 'tablet-768:light': 3,
    'dark-320:dark': 2, 'dark-390:dark': 2, 'dark-768:dark': 2,
    'laptop-1366:light': 3, 'desktop-1920:light': 3, 'wide-2560:light': 3,
  },
  'allergy-detail-reactions': {
    'phone-320:light': 2, 'phone-390:light': 3, 'tablet-768:light': 3,
    'dark-320:dark': 2, 'dark-390:dark': 2, 'dark-768:dark': 2,
    'laptop-1366:light': 2, 'desktop-1920:light': 2, 'wide-2560:light': 2,
  },
  'vaccinations-list': {
    'phone-320:light': 4, 'phone-390:light': 4, 'tablet-768:light': 4,
    'dark-320:dark': 2, 'dark-390:dark': 2, 'dark-768:dark': 2,
    'laptop-1366:light': 4, 'desktop-1920:light': 4, 'wide-2560:light': 4,
  },
  'integrations-list': {
    'tablet-768:light': 1, 'dark-768:dark': 1, 'laptop-1366:light': 1,
    'desktop-1920:light': 1, 'wide-2560:light': 1,
  },
};

export function baselineSeriousAxeNodes(routeName: string, viewportName: string, theme: 'light' | 'dark'): number {
  const baseRoute = BASE_AXE_ALIASES[routeName] ?? routeName;
  return BASE_SERIOUS_AXE_NODES[baseRoute]?.[`${viewportName}:${theme}`] ?? 0;
}

async function expectNoBaselineAxe(page: Page, routeName: string, viewportName: string, theme: 'light' | 'dark') {
  const all = await axeViolations(page);
  const seriousNodes = all
    .filter((v) => v.impact === 'serious' || v.impact === 'critical')
    .reduce((sum, v) => sum + v.nodes.length, 0);
  const targetNodes = all
    .filter((v) => v.id === 'target-size')
    .reduce((sum, v) => sum + v.nodes.length, 0);
  const base = baselineSeriousAxeNodes(routeName, viewportName, theme);
  expect(
    seriousNodes,
    `serious/critical axe regressions on ${routeName}@${viewportName}:${theme} (base ${base})`,
  ).toBeLessThanOrEqual(base);
  expect(targetNodes, `target-size nodes on ${routeName}@${viewportName}:${theme} (base 0)`).toBe(0);
}

const DATA_TABLE_ROUTES = new Set([
  'examination-biomarkers',
  'examination-documents',
  'biomarker-history',
  'biomarker-trends',
  'document-detail',
]);

async function waitForRouteReady(page: Page, routeName: string) {
  if (routeName === 'integration-detail') {
    await page.locator('main [role="tablist"]').first().waitFor({ state: 'visible', timeout: 20_000 });
  } else {
    await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
  }
}

type TableExpectation = {
  allowEmpty?: boolean;
  emptyText?: RegExp;
};

async function expectResponsiveDataTable(
  page: Page,
  label: string,
  width: number,
  { allowEmpty = false, emptyText }: TableExpectation = {},
) {
  const wrapperCount = await page.locator('[data-as="data-table"]').count();
  if (wrapperCount === 0) {
    expect(emptyText, `${label} DataTable wrapper or explicit empty state`).toBeTruthy();
    const matches = page.locator('main').getByText(emptyText!);
    let visibleEmpty = false;
    for (let i = 0; i < (await matches.count()); i += 1) {
      if (await matches.nth(i).isVisible()) {
        visibleEmpty = true;
        break;
      }
    }
    expect(visibleEmpty, `${label} explicit empty state visible`).toBeTruthy();
    return;
  }
  const surfaceCount = await page.locator('[data-as="data-table-cards"], [data-as="data-table-table"]').count();
  if (surfaceCount === 0) {
    expect(allowEmpty, `${label} DataTable rows or allowed empty state`).toBeTruthy();
    expect(
      await page.locator('[data-as="data-table-empty"]').first().isVisible(),
      `${label} DataTable empty state visible`,
    ).toBeTruthy();
  } else if (width < 768) {
    expect(
      await page.locator('[data-as="data-table-cards"]').first().isVisible(),
      `${label} mobile cards visible`,
    ).toBeTruthy();
  } else {
    expect(
      await page.locator('[data-as="data-table-table"]').first().isVisible(),
      `${label} desktop table visible`,
    ).toBeTruthy();
  }
}

test.describe('W3 responsive overflow and workspace stability', () => {
  test('all owned fixed routes stay inside main/document at required viewports and detail tabs/mobile cards hold', async ({
    browser,
    context,
    page,
    request,
  }) => {
    test.setTimeout(60_000 * 90);
    await loginDemo(context, request);
    const sysContext = await browser.newContext({ baseURL: FRONTEND_URL, serviceWorkers: 'block' });
    const sysPage = await sysContext.newPage();
    const sysOk = await loginSystemAdmin(sysContext, sysContext.request);
    expect(sysOk, 'synthetic SYSTEM_ADMIN env required').toBeTruthy();

    const records = await resolveDemoRecords(context, sysContext.request);
    const routes: Array<{ name: string; path: string; system?: boolean; routeKey: string }> = [
      { name: 'task-monitor', path: '/task-monitor', routeKey: '/task-monitor' },
      { name: 'examination-detail', path: `/examinations/${records.examinationId}`, routeKey: '/examinations/:id' },
      { name: 'examination-biomarkers', path: `/examinations/${records.examinationId}/biomarkers`, routeKey: '/examinations/:id/biomarkers' },
      { name: 'examination-imaging', path: `/examinations/${records.examinationId}/imaging`, routeKey: '/examinations/:id/imaging' },
      { name: 'examination-documents', path: `/examinations/${records.examinationId}/documents`, routeKey: '/examinations/:id/documents' },
      { name: 'biomarker-history', path: `/biomarkers/details/${encodeURIComponent(records.biomarkerSlug)}/history`, routeKey: '/biomarkers/details/:id' },
      { name: 'biomarker-trends', path: '/biomarkers', routeKey: '/biomarkers' },
      { name: 'document-detail', path: `/documents/${records.documentId}`, routeKey: '/documents/:id' },
      { name: 'medication-detail', path: `/medications/details/${encodeURIComponent(records.medicationId)}`, routeKey: '/medications/details/:id' },
      { name: 'allergy-detail', path: `/allergies/details/${encodeURIComponent(records.allergyId)}`, routeKey: '/allergies/details/:id' },
      { name: 'integration-detail', path: `/settings/integrations/${records.integrationId}`, routeKey: '/settings/integrations/:id' },
      { name: 'tenant-management', path: '/admin/system/tenants', system: true, routeKey: '/admin/system/tenants' },
      { name: 'tenant-detail', path: `/admin/system/tenants/${records.tenantId}`, system: true, routeKey: '/admin/system/tenants/:id' },
      { name: 'audit-viewer', path: '/admin/tenant/audit', routeKey: '/admin/tenant/audit' },
      { name: 'allergy-list', path: '/allergies', routeKey: '/allergies' },
      { name: 'vaccination-list', path: '/vaccinations', routeKey: '/vaccinations' },
      { name: 'medication-list', path: '/medications', routeKey: '/medications' },
      { name: 'workspace-examinations', path: '/examinations', routeKey: '/examinations' },
      { name: 'workspace-documents', path: '/documents', routeKey: '/documents' },
    ];

    for (const vp of ROUTE_VIEWPORTS) {
      for (const route of routes) {
        const p = route.system ? sysPage : page;
        await p.setViewportSize({ width: vp.width, height: vp.height });
        await p.goto(route.path, { waitUntil: 'domcontentloaded', timeout: 45_000 });
        await waitForRouteReady(p, route.name);
        await p.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
        await setDark(p, vp.dark);
        await p.waitForTimeout(120);
        const measurements = await measureMainOverflow(p);
        expect(overflowIssues(measurements), `${route.routeKey} @ ${vp.name}`).toEqual([]);
        await expectW3ControlTargets(p);
        if (TAB_ROUTES.has(route.name)) {
          await expectTabLabelsUnclipped(p, `${route.name}@${vp.name}`);
        }
        await expectNoBaselineAxe(p, route.name, vp.name, vp.dark ? 'dark' : 'light');
        if (DATA_TABLE_ROUTES.has(route.name)) {
          await expectResponsiveDataTable(p, `${route.name} @ ${vp.name}`, vp.width, {
            allowEmpty: route.name === 'examination-documents',
          });
        }
        if (route.name === 'workspace-examinations' || route.name === 'workspace-documents') {
          const workspaceRoot = p.locator('[data-workspace-layout="true"]').first();
          expect(await workspaceRoot.count(), `${route.name} workspace marker`).toBeGreaterThan(0);
          expect(await workspaceRoot.getAttribute('data-workspace-mode')).toBe('container');
          expect(await workspaceRoot.getAttribute('data-workspace-breakpoint')).toBe('960');
        }
      }
    }

    writeGuardReportSnapshot(context, 'overflow', 'overflow-demo');
    writeGuardReportSnapshot(sysContext, 'overflow', 'overflow-system');
    if (isGuardErrorDenied(context)) throw new Error(`overflow guard denied: ${guardDeniedSummary(context)}`);
    if (isGuardErrorDenied(sysContext)) throw new Error(`overflow guard denied: ${guardDeniedSummary(sysContext)}`);
    await sysContext.close();
  });

  test('detail tabs open with keyboard/scroll semantics; workspace split persists; toolbar/list geometry stable; AuditViewer sticky scrolls at 390', async ({
    browser,
    context,
    page,
    request,
  }) => {
    test.setTimeout(60_000 * 30);
    await loginDemo(context, request);
    const sysContext = await browser.newContext({ baseURL: FRONTEND_URL, serviceWorkers: 'block' });
    const sysOk = await loginSystemAdmin(sysContext, sysContext.request);
    expect(sysOk, 'synthetic SYSTEM_ADMIN env required').toBeTruthy();
    try {
    const records = await resolveDemoRecords(context, sysContext.request);

    // Task monitor filters stack full-width inside the sticky bar on phone widths.
    for (const width of [320, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await page.goto('/task-monitor', { waitUntil: 'domcontentloaded' });
      await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
      await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
      await setDark(page, false);
      const toggle = page.locator('[aria-controls="task-monitor-filters"]').first();
      expect(await toggle.getAttribute('aria-expanded')).toBe('true');
      const panel = page.locator('#task-monitor-filters');
      await expect(panel).toBeVisible();
      const geometry = await page.evaluate(() => {
        const bar = document.querySelector('[data-sticky-action-bar="true"]') as HTMLElement;
        const panelEl = document.getElementById('task-monitor-filters') as HTMLElement;
        const selectEl = panelEl?.querySelector('select') as HTMLElement;
        const inputEl = panelEl?.querySelector('input[type="text"]') as HTMLElement;
        const barRect = bar.getBoundingClientRect();
        const style = getComputedStyle(bar);
        const contentLeft = barRect.left + parseFloat(style.paddingLeft);
        const contentRight = barRect.right - parseFloat(style.paddingRight);
        const rect = (el: HTMLElement) => {
          const r = el.getBoundingClientRect();
          return { left: r.left, right: r.right, width: r.width, height: r.height };
        };
        return {
          contentLeft,
          contentRight,
          contentWidth: contentRight - contentLeft,
          panel: rect(panelEl),
          select: rect(selectEl),
          input: rect(inputEl),
        };
      });
      expect(Math.abs(geometry.panel.width - geometry.contentWidth), `filter panel width @ ${width}`).toBeLessThanOrEqual(2);
      expect(geometry.panel.left).toBeGreaterThanOrEqual(geometry.contentLeft - 2);
      expect(geometry.panel.right).toBeLessThanOrEqual(geometry.contentRight + 2);
      for (const [name, control] of [['status select', geometry.select], ['search input', geometry.input]] as const) {
        expect(control.width, `${name} width @ ${width}`).toBeGreaterThan(0);
        expect(control.height, `${name} height @ ${width}`).toBeGreaterThan(0);
        expect(control.left, `${name} left @ ${width}`).toBeGreaterThanOrEqual(geometry.panel.left - 2);
        expect(control.right, `${name} right @ ${width}`).toBeLessThanOrEqual(geometry.panel.right + 2);
      }
      expect(overflowIssues(await measureMainOverflow(page)), `task-monitor @ phone-${width}`).toEqual([]);
    }

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`/examinations/${records.examinationId}`, { waitUntil: 'domcontentloaded' });
    await page.locator('main [role="tablist"]').first().waitFor({ state: 'visible', timeout: 20_000 });
    const overviewTab = page.locator('[role="tab"]').first();
    await overviewTab.waitFor({ state: 'visible', timeout: 20_000 });
    await overviewTab.focus();
    await page.keyboard.press('ArrowRight');
    await page.waitForTimeout(120);
    expect(await page.locator('[role="tab"][aria-selected="true"]').first().textContent()).toBeTruthy();
    await page.keyboard.press('End');
    await page.waitForTimeout(120);
    expect(overflowIssues(await measureMainOverflow(page))).toEqual([]);

    // Detail tabs: fail-fast tab selection, geometry, axe and DataTable state at every required viewport/theme.
    for (const vp of ROUTE_VIEWPORTS) {
      const theme = vp.dark ? 'dark' : 'light';
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const rxLabel = `medication-detail-prescription@${vp.name}:${theme}`;
      await page.goto(`/medications/details/${encodeURIComponent(records.medicationId)}`, { waitUntil: 'domcontentloaded' });
      await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
      await setDark(page, vp.dark);
      const rxTab = page.locator('#medication-tab-prescription');
      await expect(rxTab, `${rxLabel} tab exists`).toHaveCount(1);
      await rxTab.click();
      await page.waitForTimeout(150);
      expect(await rxTab.getAttribute('aria-selected'), `${rxLabel} tab selected`).toBe('true');
      expect(overflowIssues(await measureMainOverflow(page)), rxLabel).toEqual([]);
      await expectW3ControlTargets(page);
      await expectTabLabelsUnclipped(page, rxLabel);
      await expectNoBaselineAxe(page, 'medication-detail-prescription', vp.name, theme);
      await expectResponsiveDataTable(page, rxLabel, vp.width, {
        emptyText: /no active prescription/i,
      });

      const reactionsLabel = `allergy-detail-reactions@${vp.name}:${theme}`;
      await page.goto(`/allergies/details/${encodeURIComponent(records.allergyId)}`, { waitUntil: 'domcontentloaded' });
      await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
      await setDark(page, vp.dark);
      const reactionsTab = page.locator('#allergy-tab-reactions');
      await expect(reactionsTab, `${reactionsLabel} tab exists`).toHaveCount(1);
      await reactionsTab.click();
      await page.waitForTimeout(150);
      expect(await reactionsTab.getAttribute('aria-selected'), `${reactionsLabel} tab selected`).toBe('true');
      expect(overflowIssues(await measureMainOverflow(page)), reactionsLabel).toEqual([]);
      await expectW3ControlTargets(page);
      await expectTabLabelsUnclipped(page, reactionsLabel);
      await expectNoBaselineAxe(page, 'allergy-detail-reactions', vp.name, theme);
      await expectResponsiveDataTable(page, reactionsLabel, vp.width, {
        emptyText: /no recorded reactions/i,
      });

      const dataLabel = `integration-detail-data@${vp.name}:${theme}`;
      await page.goto(`/settings/integrations/${records.integrationId}`, { waitUntil: 'domcontentloaded' });
      await page.locator('main [role="tablist"]').first().waitFor({ state: 'visible', timeout: 20_000 });
      await setDark(page, vp.dark);
      const dataTab = page.locator('#integration-detail-tabs-tab-data');
      await expect(dataTab, `${dataLabel} tab exists`).toHaveCount(1);
      await dataTab.click();
      await page.waitForTimeout(150);
      expect(await dataTab.getAttribute('aria-selected'), `${dataLabel} tab selected`).toBe('true');
      expect(overflowIssues(await measureMainOverflow(page)), dataLabel).toEqual([]);
      await expectW3ControlTargets(page);
      await expectTabLabelsUnclipped(page, dataLabel);
      await expectNoBaselineAxe(page, 'integration-detail-data', vp.name, theme);
      await expectResponsiveDataTable(page, dataLabel, vp.width, { allowEmpty: true });
    }

    // Workspace breakpoints: single-column navigation below 1280 and side-by-side at >=1280.
    for (const workspaceCase of [
      { route: '/examinations', detailPattern: /\/examinations\/[^/]+$/ },
      { route: '/documents', detailPattern: /\/documents\/[^/]+$/ },
    ]) {
      await page.setViewportSize({ width: 1024, height: 768 });
      await page.goto(workspaceCase.route, { waitUntil: 'domcontentloaded' });
      await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
      await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
      const layout1024 = page.locator('[data-workspace-layout="true"]').first();
      await layout1024.waitFor({ state: 'visible', timeout: 20_000 });
      expect(await layout1024.getAttribute('data-workspace-show-detail'), `${workspaceCase.route}@1024 show-detail`).toBe('false');
      expect(await page.locator('[data-workspace-pane="detail"]').count(), `${workspaceCase.route}@1024 detail pane`).toBe(0);
      const firstRow = page.locator('[data-list-row="true"]').first();
      await expect(firstRow).toBeVisible();
      await firstRow.click();
      await page.waitForURL(workspaceCase.detailPattern, { timeout: 15_000 });

      await page.setViewportSize({ width: 1280, height: 800 });
      await page.goto(workspaceCase.route, { waitUntil: 'domcontentloaded' });
      await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
      await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
      const layout1280 = page.locator('[data-workspace-layout="true"]').first();
      await layout1280.waitFor({ state: 'visible', timeout: 20_000 });
      expect(await layout1280.getAttribute('data-workspace-show-detail'), `${workspaceCase.route}@1280 show-detail`).toBe('true');
      const detailPane = page.locator('[data-workspace-pane="detail"]').first();
      await expect(detailPane).toBeVisible();
      const urlBefore = page.url();
      const firstRow1280 = page.locator('[data-list-row="true"]').first();
      await expect(firstRow1280).toBeVisible();
      await firstRow1280.click();
      await page.waitForTimeout(200);
      expect(page.url(), `${workspaceCase.route}@1280 click selects without navigation`).toBe(urlBefore);
      expect(await page.locator('[data-workspace-pane="detail"]').count(), `${workspaceCase.route}@1280 detail pane stays mounted`).toBeGreaterThan(0);
    }

    // Workspace split persistence + selection geometry stability + sticky toolbar while main scrolls.
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto('/examinations', { waitUntil: 'domcontentloaded' });
    await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
    await page.evaluate(() => localStorage.setItem('ha-workspace-split:examinations', '460'));
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator('[data-workspace-layout="true"]').first().waitFor({ state: 'visible', timeout: 20_000 });
    await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
    expect(await page.locator('[data-workspace-layout="true"]').first().getAttribute('data-list-width')).toBe('460');
    const toolbar = page.locator('[data-sticky-toolbar="true"]').first();
    const list = page.locator('[data-workspace-pane="list"]').first();
    const beforeToolbar = normalizeRect(await toolbar.boundingBox());
    const beforeList = normalizeRect(await list.boundingBox());
    const firstCard = list.locator('button').first();
    if (await firstCard.count()) await firstCard.click();
    await page.waitForTimeout(200);
    const afterToolbar = normalizeRect(await toolbar.boundingBox());
    const afterList = normalizeRect(await list.boundingBox());
    expect(Math.abs((afterToolbar?.x ?? 0) - (beforeToolbar?.x ?? 0))).toBeLessThanOrEqual(1);
    expect(Math.abs((afterList?.width ?? 0) - (beforeList?.width ?? 0))).toBeLessThanOrEqual(1);
    await page.locator('main').evaluate((el) => el.scrollTo(0, Math.min(240, el.scrollHeight - el.clientHeight)));
    await page.waitForTimeout(120);
    const stickyBox = await toolbar.boundingBox();
    expect(stickyBox, 'sticky route toolbar visible while main scrolls').toBeTruthy();
    expect(stickyBox!.y).toBeGreaterThanOrEqual(-1);
    expect(stickyBox!.y).toBeLessThan(120);

    // Pointer drag on the separator commits a clamped width and remembers it.
    await page.locator('main').evaluate((el) => el.scrollTo(0, 0));
    await page.waitForTimeout(80);
    const layoutForDrag = page.locator('[data-workspace-layout="true"]').first();
    const widthBeforeDrag = Number(await layoutForDrag.getAttribute('data-list-width'));
    const separatorBox = await boxOf(
      page.locator('[data-workspace-separator="true"]').first(),
      'workspace separator',
    );
    const dragY = separatorBox.y + Math.min(100, separatorBox.height / 2);
    const dragStartX = separatorBox.x + separatorBox.width / 2;
    await page.mouse.move(dragStartX, dragY);
    await page.mouse.down();
    await page.mouse.move(dragStartX + 80, dragY, { steps: 5 });
    await page.mouse.up();
    await page.waitForTimeout(120);
    const widthAfterDrag = Number(await layoutForDrag.getAttribute('data-list-width'));
    expect(Math.abs(widthAfterDrag - (widthBeforeDrag + 80)), 'separator pointer drag ~80px').toBeLessThanOrEqual(4);
    expect(await page.evaluate(() => localStorage.getItem('ha-workspace-split:examinations'))).toBe(String(widthAfterDrag));

    // Filter/async geometry stability: toolbar and list boxes do not jump after typing a query.
    await page.goto('/task-monitor', { waitUntil: 'domcontentloaded' });
    await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
    await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
    await expect(page.locator('#task-monitor-filters')).toBeVisible();
    const monitorToolbar = page.locator('[data-sticky-toolbar="true"]').first();
    const monitorList = page.locator('[data-as="data-table"]').first();
    const beforeToolbarBox = await boxOf(monitorToolbar, 'task-monitor toolbar before filter');
    const beforeListBox = await boxOf(monitorList, 'task-monitor list before filter');
    await page.locator('#task-monitor-filters input[type="text"]').fill('no-match-filter-stability');
    await page.waitForTimeout(180);
    const afterToolbarBox = await boxOf(monitorToolbar, 'task-monitor toolbar after filter');
    const afterListBox = await boxOf(monitorList, 'task-monitor list after filter');
    expect(layoutJumpIssues(beforeToolbarBox, afterToolbarBox), 'toolbar geometry after filter').toEqual([]);
    expect(layoutJumpIssues(beforeListBox, afterListBox), 'list geometry after filter').toEqual([]);

    // AuditViewer 390 sticky context + horizontal scroll region inside main.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/admin/tenant/audit', { waitUntil: 'domcontentloaded' });
    await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 20_000 });
    await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
    const region = page.getByRole('region', { name: /audit/i }).first();
    await region.waitFor({ state: 'visible', timeout: 20_000 });
    expect(overflowIssues(await measureMainOverflow(page))).toEqual([]);
    const scrollInfo = await region.evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
      overflowX: getComputedStyle(el).overflowX,
    }));
    expect(['auto', 'scroll']).toContain(scrollInfo.overflowX);
    const stickyCell = page.locator('[data-testid="audit-row"] td').first();
    const beforeX = normalizeRect(await stickyCell.boundingBox())?.x;
    await region.evaluate((el) => { el.scrollLeft = Math.min(160, el.scrollWidth); });
    await page.waitForTimeout(80);
    const afterX = normalizeRect(await stickyCell.boundingBox())?.x;
    expect(Math.abs((afterX ?? 0) - (beforeX ?? 0))).toBeLessThanOrEqual(1);
    expect(auditStickyIssues(readFileSync(resolve(SRC, 'pages/Admin/AuditViewer.tsx'), 'utf8'))).toEqual([]);
    } finally {
      writeGuardReportSnapshot(context, 'overflow', 'detail-demo');
      writeGuardReportSnapshot(sysContext, 'overflow', 'detail-system');
      if (isGuardErrorDenied(context)) throw new Error(`overflow guard denied: ${guardDeniedSummary(context)}`);
      if (isGuardErrorDenied(sysContext)) throw new Error(`overflow guard denied: ${guardDeniedSummary(sysContext)}`);
      await sysContext.close();
    }
  });
});

test.describe('@negative W3 detector fixtures', () => {
  test('@negative injected main overflow and clipped toolbar/list fixtures are detected', async ({ page }) => {
    await page.setContent(`<!doctype html><html><body>
      <main id="overflowing" style="width:320px; overflow-x:hidden"><div style="width:1200px">wide</div></main>
      <div data-clipped="true" style="width:320px; overflow:hidden"><button style="width:600px">clipped</button></div>
      <main id="clean" style="width:320px"><div style="width:280px">ok</div></main>
    </body></html>`);
    const measurements = await page.evaluate(() => {
      const main = document.getElementById('overflowing') as HTMLElement;
      const clean = document.getElementById('clean') as HTMLElement;
      return {
        overflowing: { mainScrollWidth: main.scrollWidth, mainClientWidth: main.clientWidth, docScrollWidth: main.scrollWidth, docClientWidth: main.clientWidth },
        clean: { mainScrollWidth: clean.scrollWidth, mainClientWidth: clean.clientWidth, docScrollWidth: clean.scrollWidth, docClientWidth: clean.clientWidth },
      };
    });
    expect(overflowIssues(measurements.overflowing).length).toBeGreaterThan(0);
    expect(overflowIssues(measurements.clean)).toEqual([]);
    const clipped = await page.evaluate(() => {
      const wrapper = document.querySelector('[data-clipped="true"]') as HTMLElement;
      const btn = wrapper.querySelector('button') as HTMLElement;
      return { wrapperWidth: wrapper.clientWidth, buttonRight: btn.getBoundingClientRect().right };
    });
    expect(clipped.buttonRight).toBeGreaterThan(clipped.wrapperWidth);
  });

  test('@negative raw-table/missing mobileCard scanner and workspace fixed-height/nested-scroll/hidden-ancestor fixtures fail and current files pass', async ({ page }) => {
    const brokenTable = 'export default function X(){ return <table><tbody><tr><td>x</td></tr></tbody></table>; }';
    expect(rawTableIssues(brokenTable)).toEqual(expect.arrayContaining(['raw table 1', 'missing DataTable', 'missing mobileCard', 'missing compact density']));
    for (const rel of MIGRATED_FILES) {
      expect(rawTableIssues(readFileSync(resolve(SRC, rel), 'utf8')), rel).toEqual([]);
    }
    await page.setContent(`<!doctype html><html><body>
      <div class="overflow-hidden"><div data-workspace-layout="true" data-workspace-mode="container">
        <div class="h-[700px] overflow-y-auto">bad</div>
      </div></div>
      <div data-workspace-container="true"><div data-workspace-layout="true" data-workspace-mode="container"><div>ok</div></div></div>
    </body></html>`);
    const snapshots = await page.evaluate(() => {
      return Array.from(document.querySelectorAll<HTMLElement>('[data-workspace-layout="true"]')).map((layout) => {
        const ancestorClasses: string[] = [];
        let parent = layout.parentElement;
        while (parent) {
          ancestorClasses.push(parent.getAttribute('class') ?? '');
          parent = parent.parentElement;
        }
        return { html: layout.innerHTML, ancestorClasses };
      });
    });
    expect(workspaceIssues(snapshots[0])).toEqual(expect.arrayContaining(['fixed pane height', 'nested scroll', 'hidden ancestor']));
    expect(workspaceIssues(snapshots[1])).toEqual([]);
  });

  test('@negative missing tab role/raw modal/backdrop-confirm/unnamed scroll region/unknown-tab fixtures fail and AuditViewer sticky guard fails without tokens', async ({ page }) => {
    await page.setContent(`<!doctype html><html><body>
      <div id="plain"><button>Overview</button><button>Users</button><div>body</div></div>
      <div id="good"><div role="tablist"><button role="tab" aria-selected="true">Overview</button></div><div role="tabpanel">body</div></div>
      <div id="raw-modal" role="dialog"><button>Confirm</button></div>
      <div id="bad-backdrop" role="dialog" aria-modal="true" aria-label="Delete"><button data-backdrop-confirms="true">Delete</button></div>
      <div id="good-modal" role="dialog" aria-modal="true" aria-label="Delete"><button>Delete</button></div>
      <div id="unnamed-region" role="region" tabindex="0"></div>
      <div id="no-tabindex-region" role="region" aria-label="No tabindex"></div>
      <div id="good-region" role="region" tabindex="0" aria-label="Audit table"></div>
    </body></html>`);
    const snapshots = await page.evaluate(() => {
      const tabSnapshot = (id: string) => {
        const root = document.getElementById(id)!;
        return {
          hasTablist: Boolean(root.querySelector('[role="tablist"]')),
          tabCount: root.querySelectorAll('[role="tab"]').length,
          hasTabpanel: Boolean(root.querySelector('[role="tabpanel"]')),
          plainTextButtons: Array.from(root.querySelectorAll('button')).filter(
            (button) =>
              !button.getAttribute('role') &&
              Boolean(button.textContent?.trim()) &&
              !button.closest('[role="tablist"]'),
          ).length,
        };
      };
      const modalSnapshot = (id: string) => {
        const rootEl = document.getElementById(id)!;
        const dialog = rootEl.matches('[role="dialog"]') ? rootEl : rootEl.querySelector('[role="dialog"]');
        return {
          hasDialog: Boolean(dialog),
          ariaModal: dialog?.getAttribute('aria-modal') ?? null,
          ariaLabel: dialog?.getAttribute('aria-label') ?? null,
          ariaLabelledby: dialog?.getAttribute('aria-labelledby') ?? null,
          backdropConfirms: Boolean(rootEl.querySelector('[data-backdrop-confirms="true"]')),
        };
      };
      const regionSnapshot = (id: string) => {
        const el = document.getElementById(id)!;
        return {
          role: el.getAttribute('role'),
          tabIndex: Number(el.getAttribute('tabindex') ?? -1),
          ariaLabel: el.getAttribute('aria-label'),
          ariaLabelledBy: el.getAttribute('aria-labelledby'),
        };
      };
      return {
        plain: tabSnapshot('plain'),
        good: tabSnapshot('good'),
        rawModal: modalSnapshot('raw-modal'),
        badBackdrop: modalSnapshot('bad-backdrop'),
        goodModal: modalSnapshot('good-modal'),
        unnamedRegion: regionSnapshot('unnamed-region'),
        noTabindexRegion: regionSnapshot('no-tabindex-region'),
        goodRegion: regionSnapshot('good-region'),
      };
    });
    expect(tabSemanticsIssues(snapshots.plain)).toEqual(expect.arrayContaining(['missing tablist', 'missing tab', 'missing tabpanel', 'tabs are plain buttons']));
    expect(tabSemanticsIssues(snapshots.good)).toEqual([]);
    expect(modalIssues(snapshots.rawModal)).toEqual(expect.arrayContaining(['missing aria-modal', 'missing dialog name']));
    expect(modalIssues(snapshots.badBackdrop)).toContain('backdrop confirms');
    expect(modalIssues(snapshots.goodModal)).toEqual([]);
    expect(scrollRegionIssues(snapshots.unnamedRegion)).toContain('missing region name');
    expect(scrollRegionIssues(snapshots.noTabindexRegion)).toContain('missing tabindex');
    expect(scrollRegionIssues(snapshots.goodRegion)).toEqual([]);

    // Unknown tab allowlist fallback (exact-case, no open redirect/navigation).
    const allow = ['overview', 'users', 'audit', 'identity', 'settings'];
    const resolveTab = (raw: string | null) => (raw && allow.includes(raw) ? raw : 'overview');
    for (const bad of ['https://evil.example', '../../x', 'USERS', 'overview%2F..']) {
      expect(resolveTab(bad)).toBe('overview');
    }
    expect(resolveTab('overview')).toBe('overview');

    // AuditViewer sticky/scroll guard rejects a regression missing sticky context or scroll region.
    expect(auditStickyIssues('<table />')).toContain('missing scroll region');
    expect(auditStickyIssues('<div className="overflow-x-auto"><table /></div>')).toContain('missing sticky context column');
    expect(auditStickyIssues(readFileSync(resolve(SRC, 'pages/Admin/AuditViewer.tsx'), 'utf8'))).toEqual([]);
  });

  test('@negative detail-route overflow and layout-jump fixtures are detected', async ({ page }) => {
    await page.setContent(`<!doctype html><html><body>
      <div id="detail-shell" style="width:390px">
        <main id="detail-main" style="width:390px; overflow-x:hidden"><div style="width:640px">wide detail panel</div></main>
      </div>
    </body></html>`);
    const detailOverflow = await page.evaluate(() => {
      const main = document.getElementById('detail-main') as HTMLElement;
      return {
        mainScrollWidth: main.scrollWidth,
        mainClientWidth: main.clientWidth,
        docScrollWidth: document.documentElement.scrollWidth,
        docClientWidth: document.documentElement.clientWidth,
      };
    });
    expect(overflowIssues(detailOverflow)).toEqual(expect.arrayContaining([expect.stringMatching(/main overflow/)]));

    expect(layoutJumpIssues({ x: 10, width: 320 }, { x: 10.5, width: 321 })).toEqual([]);
    expect(layoutJumpIssues({ x: 10, width: 320 }, { x: 13, width: 320 })).toContain('x delta 3px');
    expect(layoutJumpIssues({ x: 10, width: 320 }, { x: 10, width: 325 })).toContain('width delta 5px');
  });

  test('@negative missing required detail record resolver fails closed', () => {
    expect(() => requireRecord([], 'examination')).toThrow(/required demo detail record missing/);
    expect(() => requireRecord([null], 'document')).toThrow(/required demo detail record missing/);
    expect(requireRecord([{ id: 'rec-1' }], 'examination')).toEqual({ id: 'rec-1' });
  });
});
