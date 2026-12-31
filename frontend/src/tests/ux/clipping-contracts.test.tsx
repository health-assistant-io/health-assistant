import React from 'react';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { DataTable } from '@neuronection/assistant-ui';

const apiFx = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  apiDetail: vi.fn(() => ''),
}));

const tenantFx = vi.hoisted(() => ({
  getTenantDetail: vi.fn(),
  updateTenant: vi.fn(),
  deactivateTenant: vi.fn(),
  reactivateTenant: vi.fn(),
  hardDeleteTenant: vi.fn(),
  listTenantUsers: vi.fn(),
  updateTenantUser: vi.fn(),
  createTenantInvite: vi.fn(),
  listTenantAudit: vi.fn(),
  listTenants: vi.fn(),
  createTenant: vi.fn(),
  switchIntoTenant: vi.fn(),
  exitTenantSwitch: vi.fn(),
  getMyTenant: vi.fn(),
}));

vi.mock('../../api/axios', () => ({
  default: { get: apiFx.get, post: apiFx.post },
  apiDetail: apiFx.apiDetail,
}));

vi.mock('../../services/tenantService', () => ({ ...tenantFx }));

vi.mock('../../store/slices/tenantSwitchSlice', () => ({
  performTenantSwitch: vi.fn(),
}));

vi.mock('../../pages/Admin/TenantSecurityPolicy', () => ({
  TenantSecurityPolicyCard: () => <div data-testid="tenant-security-policy" />,
}));

vi.mock('../../components/admin/SsoConfigCard', () => ({
  SsoConfigCard: () => <div data-testid="sso-config" />,
}));

vi.mock('../../components/admin/ScimTokensCard', () => ({
  ScimTokensCard: () => <div data-testid="scim-tokens" />,
}));

vi.mock('react-toastify', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock('react-i18next', () => {
  const t = (key: string, options?: { n?: number } | string) =>
    typeof options === 'object' && options && typeof options.n === 'number'
      ? `${key}:${options.n}`
      : key;
  return { useTranslation: () => ({ t }) };
});

import TaskManager from '../../pages/TaskManager';
import TenantDetail, { resolveTenantTab, TENANT_TAB_ALLOWLIST } from '../../pages/Admin/TenantDetail';
import TenantManagement from '../../pages/Admin/TenantManagement';
import DocumentList from '../../pages/Documents/DocumentList';
import { BiomarkerHistoryTab } from '../../components/biomarkers/tabs/BiomarkerHistoryTab';
import { resolveIntegrationTab, INTEGRATION_TAB_ALLOWLIST } from '../../pages/Settings/IntegrationDetail';
import { usePatientStore } from '../../store/slices/patientSlice';
import { toast } from 'react-toastify';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', '..');
const FRONTEND = join(SRC, '..');
const LOCALES = join(SRC, 'locales');

const MIGRATED_DATATABLE_FILES = [
  'pages/TaskManager.tsx',
  'pages/Examinations/ExaminationDetail.tsx',
  'pages/Documents/DocumentDetail.tsx',
  'pages/Medications/MedicationDetail.tsx',
  'pages/Allergies/AllergyDetail.tsx',
  'pages/Settings/IntegrationDetail.tsx',
  'components/biomarkers/tabs/BiomarkerHistoryTab.tsx',
  'components/biomarkers/BiomarkerList.tsx',
];

const REMAINING_RAW_TABLE_INVENTORY: Record<string, number> = {
  'pages/Settings/ExportImport.tsx': 2,
  'pages/Admin/TenantDetail.tsx': 2,
  'pages/Admin/SeedSources.tsx': 2,
  'components/settings/DataCostTab.tsx': 2,
  'pages/Organizations/OrganizationDetail.tsx': 1,
  'pages/Doctors/DoctorDetail.tsx': 1,
  'pages/Admin/UserManagement.tsx': 1,
  'pages/Admin/AccessManagement.tsx': 1,
  'components/integrations/displayBlocks.tsx': 1,
  'components/examinations/ExaminationPreview.tsx': 1,
  'components/dashboard/cards/BiomarkersCard.tsx': 1,
  'components/catalog/info/fields/RefRangesField.tsx': 1,
  'components/biomarkers/AgpChart.tsx': 1,
  'pages/Admin/AuditViewer.tsx': 1,
};

function readSrc(rel: string): string {
  return readFileSync(join(SRC, rel), 'utf8');
}

function rawTableCount(source: string): number {
  return (source.match(/<table\b/g) ?? []).length;
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  apiFx.get.mockResolvedValue({ data: [] });
  const tenantDetailFixture = {
    id: 't1',
    name: 'Acme Health',
    slug: 'acme',
    description: 'Clinic',
    is_active: true,
    settings: {},
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-02T00:00:00Z',
    owner: { email: 'owner@example.test', name: 'Owner' },
    stats: {
      users_count: 1,
      active_users_count: 1,
      patients_count: 2,
      organizations_count: 1,
      examinations_count: 3,
      observations_count: 4,
      documents_count: 5,
    },
  };
  const tenantListFixture = {
    id: 't1',
    name: 'Acme Health',
    slug: 'acme',
    description: 'Clinic',
    is_active: true,
    settings: {},
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-02T00:00:00Z',
  };
  tenantFx.getTenantDetail.mockResolvedValue(tenantDetailFixture);
  tenantFx.updateTenant.mockResolvedValue(tenantDetailFixture);
  tenantFx.deactivateTenant.mockResolvedValue({});
  tenantFx.reactivateTenant.mockResolvedValue({});
  tenantFx.hardDeleteTenant.mockResolvedValue({ message: 'deleted' });
  tenantFx.listTenantUsers.mockResolvedValue({
    items: [
      {
        id: 'u1',
        email: 'member@example.test',
        role: 'USER',
        is_active: true,
        created_at: '2026-01-03T00:00:00Z',
      },
    ],
    total: 1,
  });
  tenantFx.updateTenantUser.mockResolvedValue({});
  tenantFx.createTenantInvite.mockResolvedValue({
    invite_token: 'fixture-invite-token',
    expires_at: '2026-01-10T00:00:00Z',
  });
  tenantFx.listTenantAudit.mockResolvedValue({ items: [], total: 0 });
  tenantFx.listTenants.mockResolvedValue({ items: [tenantListFixture], total: 1 });
  tenantFx.createTenant.mockResolvedValue(tenantListFixture);
});

describe('W3 DataTable migration contract (UX-XC-16 partial)', () => {
  it('migrates all W3-owned tables to library DataTable compact density + mobileCard + named region and removes raw tables', () => {
    for (const rel of MIGRATED_DATATABLE_FILES) {
      const source = readSrc(rel);
      expect(rawTableCount(source), `${rel} must contain no raw <table>`).toBe(0);
      expect(source, `${rel} imports DataTable`).toMatch(/import \{[^}]*DataTable[^}]*\} from '@neuronection\/assistant-ui'/);
      expect(source, `${rel} uses compact density`).toContain('density="compact"');
      expect(source, `${rel} uses mobileCard + md breakpoint`).toContain('mobileBreakpoint="md"');
      expect(source, `${rel} provides a localized region label`).toMatch(/labels=\{\{\s*region:\s*t\(/);
      expect(source, `${rel} provides emptyNode`).toContain('emptyNode=');
      expect(source, `${rel} provides retry label`).toContain("retry: t('common.retry')");
      expect(source, `${rel} enables sticky headers`).toContain('stickyHeader');
    }
    // Action/detail columns are pinned to the right edge for horizontal-scroll tables.
    const stickyRightExpected: Record<string, number> = {
      'pages/TaskManager.tsx': 2,
      'pages/Examinations/ExaminationDetail.tsx': 1,
      'components/biomarkers/tabs/BiomarkerHistoryTab.tsx': 1,
      'components/biomarkers/BiomarkerList.tsx': 1,
    };
    for (const [rel, expected] of Object.entries(stickyRightExpected)) {
      const source = readSrc(rel);
      expect((source.match(/sticky:\s*'right'/g) ?? []).length, `${rel} right-sticky action/detail columns`).toBe(expected);
    }
    expect(readSrc('pages/Documents/DocumentDetail.tsx')).toContain("t('a11y.document_biomarkers_table')");
    // No masking overflow-hidden wrappers are needed around migrated tables.
    expect(readSrc('pages/TaskManager.tsx')).not.toContain('overflow-x-hidden');
  });

  it('tracks the remaining raw-table inventory for 0026/0027/0028/0029/0030/W4 UX-ADM-S-21', () => {
    let total = 0;
    let files = 0;
    for (const [rel, expected] of Object.entries(REMAINING_RAW_TABLE_INVENTORY)) {
      const actual = rawTableCount(readSrc(rel));
      expect(actual, `${rel} raw table count`).toBe(expected);
      total += actual;
      files += 1;
    }
    expect(total).toBe(18);
    expect(files).toBe(14);
  });

  it('negative fixture: a raw-table scanner rejects a migrated file that regresses to a raw table', () => {
    const broken = `<table className="min-w-full"><thead /></table>`;
    expect(rawTableCount(broken)).toBe(1);
    expect(rawTableCount(readSrc('pages/TaskManager.tsx'))).toBe(0);
  });

  it('DataTable prop-level loading/empty/error/retry states render localized nodes and retry handler', () => {
    const retry = vi.fn();
    const columns = [{ id: 'name', header: 'Name', cell: (row: any) => row.name }];
    const { rerender, container } = render(
      <DataTable
        columns={columns}
        rows={[]}
        rowKey={(r: any) => r.id}
        loading
        loadingNode={<span>loading-node</span>}
        labels={{ region: 'region-label', retry: 'retry-label' }}
      />,
    );
    expect(container.textContent).toContain('loading-node');
    rerender(
      <DataTable
        columns={columns}
        rows={[]}
        rowKey={(r: any) => r.id}
        emptyNode={<span>empty-node</span>}
        labels={{ region: 'region-label', retry: 'retry-label' }}
      />,
    );
    expect(container.textContent).toContain('empty-node');
    rerender(
      <DataTable
        columns={columns}
        rows={[]}
        rowKey={(r: any) => r.id}
        error="boom"
        errorNode={<span>error-node</span>}
        onRetry={retry}
        labels={{ region: 'region-label', retry: 'retry-label' }}
      />,
    );
    expect(container.textContent).toContain('error-node');
    const retryButton = within(container).getByRole('button', { name: 'retry-label' });
    fireEvent.click(retryButton);
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it('six-locale keys exist and the migrated files use no English library DataTable defaults', () => {
    const requiredKeys = [
      'task_monitor.processing_documents',
      'task_monitor.processing_examinations',
      'task_monitor.tasks_running_10_min',
      'task_monitor.stalled_over_hour',
      'task_monitor.stalled_count',
      'task_monitor.show_filters',
      'task_monitor.hide_filters',
      'task_monitor.general',
      'a11y.task_documents_table',
      'a11y.task_examinations_table',
      'a11y.tenant_tabs',
      'a11y.tenant_users_table',
      'a11y.tenant_audit_table',
      'a11y.medication_tabs',
      'a11y.allergy_tabs',
      'a11y.integration_tabs',
      'a11y.integration_data_table',
      'a11y.document_preview',
      'a11y.document_biomarkers_table',
      'workspace.resize_panes',
      'admin.tenants.audit_diff',
      'integrations.col_recorded_time',
      'integrations.col_synced_time',
      'integrations.col_metric',
      'integrations.col_value',
      'integrations.unknown',
      'integrations.debug_on',
      'integrations.debug_off',
      'medications.dosage',
      'medications.start_date',
      'medications.indication',
      'allergies.criticality_label',
      'allergies.modal.onset_date',
      'allergies.reactions_tab',
    ];
    const locales = ['en', 'el', 'es', 'de', 'fr', 'zh-Hans'];
    for (const locale of locales) {
      const dict = JSON.parse(readFileSync(join(LOCALES, `${locale}.json`), 'utf8'));
      for (const key of requiredKeys) {
        const value = key.split('.').reduce((acc: any, part) => (acc ? acc[part] : undefined), dict);
        expect(typeof value, `${locale}:${key}`).toBe('string');
        expect(String(value).trim().length, `${locale}:${key} non-empty`).toBeGreaterThan(0);
      }
    }
    for (const rel of MIGRATED_DATATABLE_FILES) {
      const source = readSrc(rel);
      // No DataTable selectable mode (which would show library "Select all rows" default).
      expect(source, `${rel} must not enable selectable DataTable defaults`).not.toMatch(/<DataTable[^>]*\bselectable\b/);
      expect(source, `${rel} must not use default emptyText loading library copy`).not.toMatch(/emptyText="No data"/);
    }
  });
});

describe('W3 clipping + workspace contract sources', () => {
  it('phone tab strips wrap and mobile detail cards label their fields', () => {
    const medication = readSrc('pages/Medications/MedicationDetail.tsx');
    expect(medication).toContain('flex w-full flex-wrap items-center gap-1');
    expect(medication).toContain('sm:w-fit');
    expect(medication).toContain('shrink-0 items-center space-x-2');
    expect(medication).toContain("{t('medications.dosage')}:</span>");
    expect(medication).toContain("{t('medications.start_date')}:</span>");
    expect(medication).toContain("{t('medications.indication')}:</span>");

    const allergy = readSrc('pages/Allergies/AllergyDetail.tsx');
    expect(allergy).toContain('flex w-full flex-wrap items-center gap-1');
    expect(allergy).toContain('sm:w-fit');
    expect(allergy).toContain('shrink-0 items-center space-x-2');
    expect(allergy).toContain("{t('allergies.criticality_label')}:");
    expect(allergy).toContain("{t('allergies.modal.onset_date')}:");
    expect(allergy).toContain("{t('allergies.reactions_tab')}:");
  });

  it('TaskManager adopts StickyActionBar as the single route toolbar and hoists the loading shell', () => {
    const source = readSrc('pages/TaskManager.tsx');
    expect(source).toContain("import { StickyActionBar } from '../components/shared/StickyActionBar'");
    expect(source).not.toContain("StickyToolbar");
    expect(source).toContain('aria-expanded={filtersOpen}');
    expect(source).toContain('aria-controls="task-monitor-filters"');
    expect(source).toContain('childrenFullWidth');
    expect(source).toContain('focus-visible:outline-2');
    expect(source).toContain("t('task_monitor.show_filters')");
    expect(source).toContain("t('task_monitor.hide_filters')");
    expect(source).not.toContain('Processing Documents (');
    expect(source).not.toContain('Stalled (>1 hour)');
    expect(source).not.toContain('Tasks running');
    expect(source).not.toContain('overflow-hidden mb-8');
    // PageHeader carries no second toolbar.
    expect(source).toMatch(/<PageHeader[\s\S]*?\/>\s*\n\s*<StickyActionBar/);
    expect(source).not.toMatch(/<PageHeader[^>]*actions=/);
  });

  it('TenantManagement adopts StickyActionBar outside loading and FormModal for create', () => {
    const source = readSrc('pages/Admin/TenantManagement.tsx');
    expect(source).toContain("import { FormModal } from '@neuronection/assistant-ui'");
    expect(source).toContain("import { StickyActionBar } from '../../components/shared/StickyActionBar'");
    expect(source).not.toContain('StickyToolbar');
    expect(source).not.toMatch(/if \(isLoading\) \{\s*return/);
    expect(source).toContain('w-full min-w-0 flex-col gap-2 sm:flex-row');
    expect(source).toContain('sm:w-auto');
    expect(source).toContain('justify-center');
    expect(source).toContain('submitLabel={t(\'admin.tenants.create\')}');
    expect(source).toContain('cancelLabel={t(\'admin.tenants.cancel\')}');
    expect(source).toContain('closeLabel={t(\'common.close\')}');
    expect(source).not.toContain('<div className="fixed inset-0 bg-black/60');
    expect(source).not.toMatch(/<PageHeader[^>]*actions=/);
  });

  it('TenantDetail uses library Tabs/FormModal/ScrollRegion, exact-case allowlist, typed delete gate and no empty Actions cell', () => {
    const source = readSrc('pages/Admin/TenantDetail.tsx');
    expect(source).toContain("import { FormModal, ScrollRegion, Tabs } from '@neuronection/assistant-ui'");
    expect(source).toContain('TENANT_TAB_ALLOWLIST');
    expect(source).toContain("'overview'");
    expect(source).toContain("'users'");
    expect(source).toContain("'audit'");
    expect(source).toContain("'identity'");
    expect(source).toContain("'settings'");
    expect(source).toContain('useSearchParams');
    expect(source).not.toMatch(/window\.location\.(?:href|assign|replace)/);
    expect(source).toContain('submitDisabled={deleting || deleteConfirm !== detail.name}');
    expect(source).toContain('deleteConfirm !== detail.name');
    expect(source).not.toContain("t('admin.tenants.col_actions')");
    expect(source).toContain("ariaLabel={t('a11y.tenant_tabs')}");
    expect(source).toContain("label={t('a11y.tenant_users_table')}");
    expect(source).toContain("label={t('a11y.tenant_audit_table')}");
    expect(source).toContain('max-sm:[&_[role=tablist]]:flex-wrap');
    expect(source).toContain('max-sm:[&_[role=tablist]]:overflow-x-visible');
    expect(source).not.toContain('colSpan={5}');
    expect(source).not.toContain('<td className="px-4 py-3" />');

    expect(resolveTenantTab(null)).toBe('overview');
    expect(resolveTenantTab('overview')).toBe('overview');
    expect(resolveTenantTab('users')).toBe('users');
    expect(resolveTenantTab('audit')).toBe('audit');
    expect(resolveTenantTab('identity')).toBe('identity');
    expect(resolveTenantTab('settings')).toBe('settings');
    for (const bad of ['USERS', 'Overview', '../../x', 'https://evil.example', 'users/../audit', 'settings%2F..', '']) {
      expect(resolveTenantTab(bad), `tenant fallback ${bad}`).toBe('overview');
    }
    expect(TENANT_TAB_ALLOWLIST).toEqual(['overview', 'users', 'audit', 'identity', 'settings']);
  });

  it('IntegrationDetail preserves max-w-6xl, wraps loading with existing back button, uses Tabs allowlist and DataTable/no nested scroll', () => {
    const source = readSrc('pages/Settings/IntegrationDetail.tsx');
    expect(source).toContain('max-w-6xl mx-auto pb-20');
    expect(source).toContain('min-w-0 max-w-full');
    expect(source).toContain('IntegrationBackButton');
    expect(source).toContain('<LoadingState variant="section" />');
    expect(source).not.toContain('PageHeader');
    expect(source).not.toContain('StickyActionBar');
    expect(source).not.toContain('max-h-[800px]');
    expect(source).not.toContain('max-h-96');
    expect(source).not.toContain('overflow-y-auto');
    expect(source).toContain("ariaLabel={t('a11y.integration_tabs')}");
    expect(source).toContain('INTEGRATION_TAB_ALLOWLIST');
    expect(source).toContain('&>button]:min-h-6');
    expect(source).toContain('max-sm:[&_[role=tablist]]:flex-wrap');
    expect(source).toContain('max-sm:[&_[role=tablist]]:overflow-x-visible');
    expect(resolveIntegrationTab('data', false)).toBe('data');
    expect(resolveIntegrationTab('settings', false)).toBe('settings');
    expect(resolveIntegrationTab('notifications', false)).toBe('overview');
    expect(resolveIntegrationTab('notifications', true)).toBe('notifications');
    for (const bad of ['DATA', 'https://evil', '../../x', 'overview%2F..', '']) {
      expect(resolveIntegrationTab(bad, true), `integration fallback ${bad}`).toBe('overview');
    }
    expect(INTEGRATION_TAB_ALLOWLIST).toEqual(['overview', 'examinations', 'biomarkers', 'data', 'settings']);

    const diagnostics = readSrc('components/integrations/IntegrationDiagnostics.tsx');
    expect(diagnostics).toContain('min-w-0');
    expect(diagnostics).toContain('break-words');
    expect(diagnostics).not.toContain('overflow-x-auto');
  });

  it('DocumentList/DocumentDetail have no fixed 700px pane and bounded viewers use ScrollRegion overscroll-contain; list pages keep single scroll', () => {
    const docList = readSrc('pages/Documents/DocumentList.tsx');
    expect(docList).toContain('storageKey="documents"');
    expect(docList).not.toContain('h-[min(70dvh,700px)]');
    expect(docList).not.toContain('if (loading) {');
    expect(docList).toContain('max-h-[70dvh] min-h-[20rem]');
    expect(docList).toContain('overscroll-contain');
    expect(docList).not.toContain('overflow-y-auto');
    expect(docList).toContain('text-[10px] font-bold text-gray-200 uppercase tracking-wider');

    const examDetail = readSrc('pages/Examinations/ExaminationDetail.tsx');
    expect(examDetail).toContain('mb-8 flex min-w-0 max-w-full flex-wrap items-center justify-between gap-3');

    const docDetail = readSrc('pages/Documents/DocumentDetail.tsx');
    expect(docDetail).not.toContain('h-[700px]');
    expect(docDetail).not.toContain('max-h-[700px]');
    expect(docDetail).toContain('max-h-[70dvh]');
    expect(docDetail).toContain('min-h-[320px]');
    expect(docDetail).toContain('overscroll-contain');
    expect(docDetail).not.toContain('overflow-y-auto');

    const examList = readSrc('pages/Examinations/ExaminationList.tsx');
    expect(docList).toContain('breakpoint: 1280');
    expect(examList).toContain('breakpoint: 1280');
    expect(examList).toContain('storageKey="examinations"');
    expect(examList).toContain('defaultListWidth={420}');

    const masterDetail = readSrc('components/ui/MasterDetailLayout.tsx');
    expect(masterDetail).toContain('if (storageKey)');
    expect(masterDetail).toContain('WorkspaceLayout');
    expect(masterDetail).toContain('StickyActionBar');
    // Legacy branch keeps lg: grid/list scroll markers.
    expect(masterDetail).toContain('data-workspace-layout="true"');
    expect(masterDetail).toContain('data-list-width={listWidth}');
    expect(masterDetail).toContain('lg:grid-cols-');
    expect(masterDetail).toContain('overflow-y-auto');
  });

  it('AuditViewer phone residual preserves scroll region + sticky time context and exact control classes', () => {
    const source = readSrc('pages/Admin/AuditViewer.tsx');
    expect(source).toContain('ScrollRegion');
    expect(source).toContain('overscroll-contain');
    expect(source).toContain('sticky left-0 z-[var(--ha-z-control)]');
    expect(source).toContain('bg-white dark:bg-dark-surface');
    expect(source).toContain('break-words');
    expect(source).toContain('className="p-1.5 text-muted-fg hover:text-blue-600"');
    expect(source).toContain('ml-2 px-2 py-1.5 min-w-6');
    expect(source).not.toContain('overflow-hidden" data-testid="audit-table"');
  });

  it('ExaminationGroupManager raw z is a token; BiomarkerTrends deferred raw-z lines stay untouched', () => {
    const groupManager = readSrc('pages/Examinations/ExaminationGroupManager.tsx');
    expect(groupManager).not.toMatch(/(?<![\w-])z-110(?![\w-])/);
    expect(groupManager).toContain('z-[var(--ha-z-dropdown)]');
    expect(groupManager).toContain('fixed inset-0 z-dropdown');
    const trends = readSrc('pages/Analytics/BiomarkerTrends.tsx');
    expect(trends).toContain('fixed inset-0 z-35');
    expect(trends).toContain('absolute top-full left-0 mt-2 z-40');
    expect(trends).toContain('fixed inset-0 z-60');
    expect(trends).toContain('z-70 animate-in');
  });

  it('source guards: no library/package/theme/index --ha-z-/Layout/Auth/backend/page-container edits', () => {
    const pkg = JSON.parse(readFileSync(join(FRONTEND, 'package.json'), 'utf8'));
    expect(pkg.dependencies['@neuronection/assistant-ui']).toBe('0.102.1');
    const indexCss = readSrc('index.css');
    expect(indexCss).not.toContain('--ha-z-');
    expect(indexCss).toMatch(/#root\s*\{\s*min-height:\s*100vh;\s*min-height:\s*100dvh;\s*\}/);
    const themeCss = readSrc('theme.css');
    expect(themeCss.replace(/\/\*[\s\S]*?\*\//g, '')).not.toContain('!important');
    const layout = readSrc('components/layout/Layout.tsx');
    expect(layout).toContain('overflow-x-hidden');
    // W3 does not add global typography/target floor classes to index.css.
    expect(indexCss).not.toMatch(/font-size:\s*\d+px/);
    // Tenant/TenantDetail Users/Audit remain raw tables with ScrollRegion wrappers only.
    const tenantDetail = readSrc('pages/Admin/TenantDetail.tsx');
    expect(tenantDetail).toContain('<ScrollRegion');
    expect(tenantDetail).not.toContain('DataTable');
  });
});

function LocationProbe() {
  const location = useLocation();
  return <span data-testid="location">{location.pathname}{location.search}</span>;
}

function renderTenantDetail(entry: string) {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <LocationProbe />
      <Routes>
        <Route path="/admin/system/tenants" element={<div data-testid="tenant-list-route">tenant-list</div>} />
        <Route path="/admin/system/tenants/:tenantId" element={<TenantDetail />} />
      </Routes>
    </MemoryRouter>,
  );
}

function renderTenantManagement() {
  return render(
    <MemoryRouter initialEntries={['/admin/system/tenants']}>
      <LocationProbe />
      <Routes>
        <Route path="/admin/system/tenants" element={<TenantManagement />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('W3 rendered TenantDetail + TenantManagement contracts', () => {
  it('TenantDetail renders library tabs, keyboard/url semantics, named focusable regions and no empty Actions column', async () => {
    renderTenantDetail('/admin/system/tenants/t1?tab=users');
    const tablist = await screen.findByRole('tablist', { name: 'a11y.tenant_tabs' });
    const usersTab = within(tablist).getByRole('tab', { name: 'admin.tenants.tab_users' });
    expect(usersTab).toHaveAttribute('aria-selected', 'true');
    expect(usersTab).toHaveAttribute('aria-controls', 'tenant-detail-tabs-panel-users');
    expect(screen.getByTestId('location').textContent).toBe('/admin/system/tenants/t1?tab=users');

    const usersRegion = await screen.findByRole('region', { name: 'a11y.tenant_users_table' });
    expect(usersRegion).toHaveAttribute('tabindex', '0');
    expect(await screen.findByText('member@example.test')).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: /action/i })).not.toBeInTheDocument();
    expect(usersRegion.querySelectorAll('thead th')).toHaveLength(4);

    fireEvent.keyDown(usersTab, { key: 'ArrowRight' });
    await waitFor(() => expect(screen.getByTestId('location').textContent).toContain('tab=audit'));
    const auditTab = within(tablist).getByRole('tab', { name: 'admin.tenants.tab_audit' });
    expect(auditTab).toHaveAttribute('aria-selected', 'true');
    const auditRegion = await screen.findByRole('region', { name: 'a11y.tenant_audit_table' });
    expect(auditRegion).toHaveAttribute('tabindex', '0');

    fireEvent.keyDown(auditTab, { key: 'Home' });
    await waitFor(() => expect(screen.getByTestId('location').textContent).toContain('tab=overview'));
    const overviewTab = within(tablist).getByRole('tab', { name: 'admin.tenants.tab_overview' });
    expect(overviewTab).toHaveAttribute('aria-selected', 'true');

    fireEvent.keyDown(overviewTab, { key: 'End' });
    await waitFor(() => expect(screen.getByTestId('location').textContent).toContain('tab=settings'));
    expect(within(tablist).getByRole('tab', { name: 'admin.tenants.tab_settings' })).toHaveAttribute('aria-selected', 'true');
  });

  it('TenantDetail invalid tab values fall back to overview without navigation', async () => {
    const hrefBefore = window.location.href;
    for (const bad of ['USERS', '..%2Fx']) {
      const view = renderTenantDetail(`/admin/system/tenants/t1?tab=${bad}`);
      const tablist = await screen.findByRole('tablist', { name: 'a11y.tenant_tabs' });
      expect(within(tablist).getByRole('tab', { name: 'admin.tenants.tab_overview' })).toHaveAttribute('aria-selected', 'true');
      expect(screen.getByTestId('location').textContent).toBe(`/admin/system/tenants/t1?tab=${bad}`);
      expect(window.location.href).toBe(hrefBefore);
      view.unmount();
    }
  });

  it('TenantDetail hard-delete modal requires exact typed name and cancels on Escape/backdrop without deleting', async () => {
    const user = userEvent.setup();
    renderTenantDetail('/admin/system/tenants/t1?tab=settings');
    await screen.findByRole('tablist', { name: 'a11y.tenant_tabs' });
    const deleteTrigger = await screen.findByRole('button', { name: 'admin.tenants.delete_permanently' });
    await user.click(deleteTrigger);
    let dialog = await screen.findByRole('dialog', { name: 'admin.tenants.delete_title' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    const confirmInput = screen.getByLabelText('admin.tenants.delete_type_to_confirm');
    const submit = within(dialog).getByRole('button', { name: 'admin.tenants.delete_confirm' });
    expect(submit).toBeDisabled();
    await user.type(confirmInput, 'Acme');
    expect(submit).toBeDisabled();
    expect(tenantFx.hardDeleteTenant).not.toHaveBeenCalled();
    await user.clear(confirmInput);
    await user.type(confirmInput, 'Acme Health');
    expect(submit).not.toBeDisabled();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'admin.tenants.delete_title' })).not.toBeInTheDocument());
    expect(tenantFx.hardDeleteTenant).not.toHaveBeenCalled();

    await user.click(deleteTrigger);
    dialog = await screen.findByRole('dialog', { name: 'admin.tenants.delete_title' });
    const overlay = document.querySelector('[data-as="modal-overlay"]') as HTMLElement;
    expect(overlay).toBeTruthy();
    fireEvent.pointerDown(overlay, { pointerId: 1, button: 0 });
    fireEvent.pointerUp(overlay, { pointerId: 1, button: 0 });
    fireEvent.click(overlay);
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'admin.tenants.delete_title' })).not.toBeInTheDocument());
    expect(tenantFx.hardDeleteTenant).not.toHaveBeenCalled();

    await user.click(deleteTrigger);
    dialog = await screen.findByRole('dialog', { name: 'admin.tenants.delete_title' });
    await user.type(screen.getByLabelText('admin.tenants.delete_type_to_confirm'), 'Acme Health');
    await user.click(within(dialog).getByRole('button', { name: 'admin.tenants.delete_confirm' }));
    await waitFor(() => expect(tenantFx.hardDeleteTenant).toHaveBeenCalledTimes(1));
    expect(tenantFx.hardDeleteTenant).toHaveBeenCalledWith('t1', 'Acme Health');
  });

  it('TenantDetail invite modal has dialog semantics and Escape/backdrop cancel without creating an invite', async () => {
    const user = userEvent.setup();
    renderTenantDetail('/admin/system/tenants/t1?tab=users');
    await screen.findByText('member@example.test');
    const inviteTrigger = screen.getByRole('button', { name: 'admin.tenants.issue_invite' });
    await user.click(inviteTrigger);
    let dialog = await screen.findByRole('dialog', { name: 'admin.tenants.issue_invite' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'admin.tenants.issue_invite' })).not.toBeInTheDocument());
    expect(tenantFx.createTenantInvite).not.toHaveBeenCalled();

    await user.click(inviteTrigger);
    dialog = await screen.findByRole('dialog', { name: 'admin.tenants.issue_invite' });
    const overlay = document.querySelector('[data-as="modal-overlay"]') as HTMLElement;
    fireEvent.pointerDown(overlay, { pointerId: 1, button: 0 });
    fireEvent.pointerUp(overlay, { pointerId: 1, button: 0 });
    fireEvent.click(overlay);
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'admin.tenants.issue_invite' })).not.toBeInTheDocument());
    expect(tenantFx.createTenantInvite).not.toHaveBeenCalled();
  });

  it('TenantManagement keeps PageHeader/StickyActionBar outside loading and renders the loaded list', async () => {
    let resolveList: (value: unknown) => void = () => {};
    tenantFx.listTenants.mockReturnValueOnce(new Promise((resolve) => { resolveList = resolve; }));
    renderTenantManagement();
    expect(screen.getByRole('heading', { name: 'admin.tenants.title' })).toBeInTheDocument();
    expect(document.querySelector('[data-sticky-action-bar="true"]')).toBeTruthy();
    expect(document.querySelector('[data-loading-state="true"]')).toBeTruthy();
    await act(async () => {
      resolveList({
        items: [{ id: 't1', name: 'Acme Health', slug: 'acme', is_active: true, settings: {} }],
        total: 1,
      });
    });
    expect(await screen.findByText('Acme Health')).toBeInTheDocument();
  });

  it('TenantManagement create modal cancels on Escape/backdrop and rejects invalid settings JSON before createTenant', async () => {
    const user = userEvent.setup();
    renderTenantManagement();
    await screen.findByText('Acme Health');
    const createTrigger = screen.getByRole('button', { name: 'admin.tenants.new' });
    await user.click(createTrigger);
    let dialog = await screen.findByRole('dialog', { name: 'admin.tenants.create_title' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(within(dialog).getByRole('button', { name: 'admin.tenants.create' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'admin.tenants.create_title' })).not.toBeInTheDocument());
    expect(tenantFx.createTenant).not.toHaveBeenCalled();

    await user.click(createTrigger);
    dialog = await screen.findByRole('dialog', { name: 'admin.tenants.create_title' });
    const overlay = document.querySelector('[data-as="modal-overlay"]') as HTMLElement;
    fireEvent.pointerDown(overlay, { pointerId: 1, button: 0 });
    fireEvent.pointerUp(overlay, { pointerId: 1, button: 0 });
    fireEvent.click(overlay);
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'admin.tenants.create_title' })).not.toBeInTheDocument());
    expect(tenantFx.createTenant).not.toHaveBeenCalled();

    await user.click(createTrigger);
    dialog = await screen.findByRole('dialog', { name: 'admin.tenants.create_title' });
    fireEvent.change(screen.getByLabelText(/admin\.tenants\.field_name/), { target: { value: 'Acme Health' } });
    fireEvent.change(screen.getByLabelText('admin.tenants.field_settings'), { target: { value: '{invalid' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'admin.tenants.create' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Invalid settings JSON'));
    expect(tenantFx.createTenant).not.toHaveBeenCalled();
  });
});

describe('W3 state matrix + display-only contracts', () => {
  it('TaskManager shows loading shell inside PageHeader/StickyActionBar and empty DataTables when resolved empty', async () => {
    const resolvers: Record<string, (value: { data: any }) => void> = {};
    apiFx.get.mockImplementation((url: string) => new Promise((resolve) => { resolvers[url] = resolve; }));
    const first = render(<MemoryRouter><TaskManager /></MemoryRouter>);
    expect(screen.getByRole('heading', { name: 'task_monitor.title' })).toBeInTheDocument();
    expect(document.querySelector('[data-sticky-action-bar="true"]')).toBeTruthy();
    expect(document.querySelector('[data-loading-state="true"]')).toBeTruthy();
    await act(async () => {
      resolvers['/task-monitor/documents/processing']?.({ data: [] });
      resolvers['/task-monitor/examinations/processing']?.({ data: [] });
      resolvers['/task-monitor/stats']?.({
        data: {
          documents: { by_status: {}, stalled: 0 },
          examinations: { by_status: {}, stalled: 0 },
        },
      });
    });
    await waitFor(() => expect(document.querySelectorAll('[data-as="data-table-empty"]').length).toBe(2));
    expect(screen.getByText('task_monitor.no_documents')).toBeInTheDocument();
    expect(screen.getByText('task_monitor.no_examinations')).toBeInTheDocument();
    expect(document.querySelectorAll('[data-as="data-table-card"]').length).toBe(0);
    first.unmount();

    apiFx.get.mockImplementation((url: string) => {
      if (url === '/task-monitor/stats') {
        return Promise.resolve({
          data: {
            documents: { by_status: {}, stalled: 0 },
            examinations: { by_status: {}, stalled: 0 },
          },
        });
      }
      return Promise.resolve({ data: [] });
    });
    render(<MemoryRouter><TaskManager /></MemoryRouter>);
    expect(await screen.findByRole('combobox', { name: 'common.status' })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'common.search' })).toBeInTheDocument();
    await waitFor(() => expect(document.querySelectorAll('[data-as="data-table-empty"]').length).toBe(2));
  });

  it('DocumentList renders its existing no-patient state when no patient is selected', async () => {
    const prev = usePatientStore.getState();
    usePatientStore.setState({ currentPatient: null, patients: [] } as never);
    try {
      apiFx.get.mockResolvedValue({ data: [] });
      render(<MemoryRouter><DocumentList /></MemoryRouter>);
      expect(await screen.findByText('common.no_patient_title')).toBeInTheDocument();
      expect(screen.queryByRole('heading', { name: 'documents_explorer.title' })).not.toBeInTheDocument();
    } finally {
      usePatientStore.setState({ currentPatient: prev.currentPatient, patients: prev.patients } as never);
    }
  });

  it('BiomarkerHistoryTab renders display-only and AuditViewer uses read-only service methods (no mutation calls)', () => {
    apiFx.get.mockClear();
    apiFx.post.mockClear();
    render(
      <MemoryRouter>
        <BiomarkerHistoryTab
          biomarker={{ value_type: 'quantity', is_telemetry: false } as any}
          filteredTrends={[]}
          precisionProfile={{} as any}
        />
      </MemoryRouter>,
    );
    expect(screen.getByText('biomarkers.no_results')).toBeInTheDocument();
    expect(apiFx.get).not.toHaveBeenCalled();
    expect(apiFx.post).not.toHaveBeenCalled();

    const audit = readSrc('pages/Admin/AuditViewer.tsx');
    expect(audit).not.toMatch(/api\.(?:post|put|patch|delete)/);
    expect(audit).not.toMatch(/\bfetch\s*\(/);
    const auditService = readSrc('services/adminAuditService.ts');
    expect(auditService).not.toMatch(/api\.(?:post|put|patch|delete)/);
    expect(auditService).toMatch(/api\.get/);
  });
});

describe('TaskManager populated responsive shell (UX-SHELL-03)', () => {
  it('keeps filters rendered/accessible on initial render, toggles a labelled collapsible row and renders DataTable dual DOM', async () => {
    apiFx.get.mockImplementation((url: string) => {
      if (url === '/task-monitor/documents/processing') {
        return Promise.resolve({
          data: [
            {
              id: 'doc-1',
              filename: 'a-very-long-document-filename-that-should-wrap-without-clipping-the-viewport.pdf',
              status: 'processing',
              progress: 40,
              created_at: '2026-01-01T00:00:00Z',
              age_minutes: 90,
              error_message: 'a very long error message that should wrap and remain readable on phone widths',
            },
            {
              id: 'doc-2',
              filename: 'stalled-without-error-message.pdf',
              status: 'processing',
              progress: 10,
              created_at: '2026-01-01T00:00:00Z',
              age_minutes: 75,
            },
          ],
        });
      }
      if (url === '/task-monitor/examinations/processing') {
        return Promise.resolve({
          data: [
            {
              id: 'exam-1',
              category: 'Blood Panel',
              status: 'aggregating',
              progress: 20,
              created_at: '2026-01-01T00:00:00Z',
              age_minutes: 15,
            },
          ],
        });
      }
      if (url === '/task-monitor/stats') {
        return Promise.resolve({
          data: {
            documents: { by_status: { processing: 1 }, stalled: 1 },
            examinations: { by_status: { processing: 1 }, stalled: 0 },
          },
        });
      }
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter>
        <TaskManager />
      </MemoryRouter>,
    );

    expect(screen.getByRole('combobox', { name: 'common.status' })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'common.search' })).toBeInTheDocument();
    const toggle = screen.getByRole('button', { name: 'task_monitor.hide_filters' });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveAttribute('aria-controls', 'task-monitor-filters');
    expect(toggle.className).toContain('focus-visible:outline-2');
    const filtersRow = document.getElementById('task-monitor-filters')!;
    expect(filtersRow.className).toContain('flex');
    expect(filtersRow.className).toContain('flex-wrap');

    await waitFor(() => expect(document.querySelectorAll('[data-as="data-table"]').length).toBe(2));
    expect(document.querySelectorAll('[data-as="data-table-cards"]').length).toBe(2);
    expect(document.querySelectorAll('[data-as="data-table-table"]').length).toBe(2);
    expect(screen.getAllByRole('region', { name: 'a11y.task_documents_table' }).length).toBe(1);
    expect(screen.getAllByRole('region', { name: 'a11y.task_examinations_table' }).length).toBe(1);
    expect(screen.getAllByText('task_monitor.stalled_over_hour').length).toBeGreaterThan(0);
    const toolbar = document.querySelector('[data-sticky-action-bar="true"]') as HTMLElement;
    expect(toolbar).toBeTruthy();
    expect(toolbar.className).toContain('min-h-14');
    expect(toolbar.className).toContain('z-[var(--ha-z-sticky)]');

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(filtersRow.className).toContain('hidden');
  });
});
