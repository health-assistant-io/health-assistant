import React from 'react';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';

import i18n from '../../i18n';
import en from '../../locales/en.json';
import { MAIN_NAV, filterNavByRole, resolveActiveNavId, resolveSubPath } from '../../config/mainNav';
import { RequirePermission } from '../../components/auth/RequirePermission';
import NoAccessPage from '../../pages/NoAccess/NoAccessPage';
import { PatientSelect } from '../../components/patients';
import Header from '../../components/layout/Header';
import { LayerSwitcher } from '../../components/layout/LayerSwitcher';
import { useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useTenantStore } from '../../store/slices/tenantSlice';
import { useTenantSwitchStore, performTenantSwitch } from '../../store/slices/tenantSwitchSlice';
import { useSettingsStore } from '../../store/slices/settingsSlice';
import { useNotificationStore } from '../../store/notificationStore';
import { useUIStore } from '../../store/slices/uiSlice';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', '..');
const FRONTEND = join(SRC, '..');

const patientFx = vi.hoisted(() => ({
  listPatients: vi.fn(),
  getPatient: vi.fn(),
  deletePatient: vi.fn(async () => ({ message: 'ok' })),
}));
const tenantFx = vi.hoisted(() => ({
  getMyTenant: vi.fn(async () => ({
    id: 't1',
    name: 'Clinic',
    slug: 'clinic',
    is_active: true,
    settings: {},
  })),
  listTenants: vi.fn(async () => ({ items: [], total: 0 })),
  switchIntoTenant: vi.fn(),
  exitTenantSwitch: vi.fn(),
}));

vi.mock('../../services/patientService', () => ({
  listPatients: patientFx.listPatients,
  getPatient: patientFx.getPatient,
  deletePatient: patientFx.deletePatient,
}));
vi.mock('../../services/tenantService', () => ({
  getMyTenant: tenantFx.getMyTenant,
  listTenants: tenantFx.listTenants,
  switchIntoTenant: tenantFx.switchIntoTenant,
  exitTenantSwitch: tenantFx.exitTenantSwitch,
}));
vi.mock('react-toastify', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

const SYNTHETIC_PATIENT = {
  id: 'p-server-1',
  name: { given: ['Synthetic'], family: 'Demo' },
  gender: 'unknown',
  mrn: 'DEMO-0001',
  birth_date: '1990-01-01',
};

function renderWithProviders(ui: React.ReactElement, route = '/') {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
    </I18nextProvider>,
  );
}

function seedStores(role = 'ADMIN') {
  useAuthStore.setState({
    user: {
      id: 'u1',
      email: 'admin@example.test',
      role,
      tenant_id: 't1',
      settings: {},
    },
    claims: {
      valid: true,
      user_id: 'u1',
      email: 'admin@example.test',
      role,
      tenant_id: 't1',
      auth_mode: 'password',
      switched: false,
      original_tenant_id: null,
    },
    isAuthenticated: false,
    logout: vi.fn(async () => undefined),
  } as never);
  useAccessStore.setState({
    permissions: new Set(['patient:read', 'settings:read', 'tenant:read', 'user:read']),
    roles: [role],
    tenant: { id: 't1', name: 'Clinic', slug: 'clinic', is_active: true, settings: {} },
    patientGrants: [],
    pendingGrants: [],
    isHydrated: true,
    hasError: false,
  } as never);
  usePatientStore.setState({
    patients: [SYNTHETIC_PATIENT],
    currentPatient: SYNTHETIC_PATIENT,
  } as never);
  useTenantStore.setState({
    currentTenant: { id: 't1', name: 'Clinic', slug: 'clinic', is_active: true, settings: {} },
    tenants: [],
    isLoadingTenant: false,
    isLoadingList: false,
    loadCurrentTenant: vi.fn(async () => undefined),
    loadTenants: vi.fn(async () => undefined),
    setCurrentTenant: vi.fn(),
    clear: vi.fn(),
  } as never);
  useTenantSwitchStore.setState({
    switched: false,
    originalTenantId: null,
    scopedTenant: null,
    pendingRestore: false,
    enterTenant: vi.fn(),
    exitTenant: vi.fn(async () => undefined),
    clear: vi.fn(),
  } as never);
  useSettingsStore.setState({
    theme: 'light',
    language: 'en',
    notificationsEnabled: true,
    settingsLoaded: true,
    settingsSources: {},
    setTheme: vi.fn(),
    setLanguage: vi.fn(),
    setNotificationsEnabled: vi.fn(),
    applyEffectivePatch: vi.fn(),
    resetLanguage: vi.fn(async () => 'en'),
  } as never);
  useNotificationStore.setState({
    inbox: [],
    unreadCount: 0,
    loading: false,
    error: null,
    connected: true,
    fetchInbox: vi.fn(async () => undefined),
    markRead: vi.fn(async () => undefined),
    markDismissed: vi.fn(async () => undefined),
    markAllRead: vi.fn(async () => undefined),
  } as never);
  useUIStore.setState({
    sidebarOpen: false,
    sidebarCollapsed: false,
    aiDrawerOpen: false,
    pageHeaderConfig: null,
    pageSearchTerm: '',
    isSearchLauncherOpen: false,
    lastNonAiPath: '/',
    showConfirmation: vi.fn(),
  } as never);
}

beforeEach(async () => {
  vi.clearAllMocks();
  localStorage.clear();
  await i18n.changeLanguage('en');
  patientFx.listPatients.mockResolvedValue({ items: [SYNTHETIC_PATIENT], total: 1 });
  patientFx.getPatient.mockResolvedValue(SYNTHETIC_PATIENT);
  seedStores('ADMIN');
  window.matchMedia = vi.fn((query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    onchange: null,
    dispatchEvent: vi.fn(),
  })) as never;
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('W1 security threat model — role/permission nav and denied routes', () => {
  it('shows role-gated navigation and active state only for permitted roles', () => {
    const pathsFor = (role: string) =>
      filterNavByRole(MAIN_NAV, role).flatMap((item) =>
        item.subItems ? item.subItems.map((sub) => sub.path) : [item.path],
      );
    for (const role of ['USER', 'MANAGER']) {
      expect(pathsFor(role)).not.toContain('/admin/system/settings');
    }
    expect(pathsFor('USER')).not.toContain('/patients');
    expect(pathsFor('ADMIN')).toContain('/admin/tenant/settings');
    expect(pathsFor('ADMIN')).not.toContain('/admin/system/settings');
    expect(pathsFor('MANAGER')).toContain('/admin/tenant/settings');
    expect(pathsFor('MANAGER')).toContain('/patients');
    expect(pathsFor('SYSTEM_ADMIN')).toContain('/admin/system/settings');
    expect(resolveActiveNavId('/admin/system/settings', '', undefined, 'USER')).toBeNull();
    expect(resolveActiveNavId('/admin/tenant/settings', '', undefined, 'MANAGER')).toBe('/admin/tenant/settings');
    // Access and Setup sub-routes never leave Overview active.
    const overview = resolveSubPath('/patient-info', 42);
    expect(resolveActiveNavId('/patients/42/access', '', 42, 'ADMIN')).not.toBe(overview);
    expect(resolveActiveNavId('/patients/42/setup', '', 42, 'ADMIN')).not.toBe(overview);
  });

  it('permission-denied route renders the denied state without admin chrome', async () => {
    useAccessStore.setState({
      permissions: new Set([]),
      roles: ['USER'],
      tenant: null,
      patientGrants: [],
      pendingGrants: [],
      isHydrated: true,
      hasError: false,
    } as never);
    renderWithProviders(
      <Routes>
        <Route
          path="/admin/system/settings"
          element={
            <RequirePermission permission="settings:read">
              <div data-testid="admin-secret">admin secret payload</div>
            </RequirePermission>
          }
        />
        <Route path="/no-access" element={<NoAccessPage />} />
      </Routes>,
      '/admin/system/settings',
    );

    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent(en.no_access.title);
    expect(screen.queryByTestId('admin-secret')).not.toBeInTheDocument();
    expect(document.querySelector('[data-testid="admin-header-context"]')).toBeNull();
    expect(document.querySelector('[data-testid="settings-nav"]')).toBeNull();
  });

  it('UI hiding is display-only: RequirePermission never calls the network or changes server authz', () => {
    const source = readFileSync(join(SRC, 'components/auth/RequirePermission.tsx'), 'utf8');
    expect(source).toContain('useAccessStore');
    expect(source).toContain('<Navigate to="/no-access"');
    expect(source).not.toMatch(/fetch\(|api\.|axios|localStorage|sessionStorage/);
    const layout = readFileSync(join(SRC, 'components/layout/Layout.tsx'), 'utf8');
    expect(layout).not.toMatch(/tenant_id\s*:/);
  });
});

describe('W1 security — patient context and tenant switching', () => {
  it('mobile patient switch renders only server-returned patients and sends no client tenant_id', async () => {
    renderWithProviders(<PatientSelect />);
    const trigger = screen.getByTestId('patient-select-trigger');
    fireEvent.click(trigger);
    expect((await screen.findAllByText('Synthetic Demo')).length).toBeGreaterThan(0);
    const headerSource = readFileSync(join(SRC, 'components/layout/Header.tsx'), 'utf8');
    expect(headerSource).toContain('listPatients(undefined, 100)');
    expect(headerSource).not.toMatch(/listPatients\([^)]*tenant_id/);
  });

  it('tenant-switch clearing is centralized in tenantSwitchSlice before await and on rejection; TenantSwitcher consumes the slice', async () => {
    const slice = readFileSync(join(SRC, 'store/slices/tenantSwitchSlice.ts'), 'utf8');
    const exitStart = slice.search(/exitTenant:\s*async/);
    expect(exitStart).toBeGreaterThan(0);
    const exitEnd = slice.indexOf('clear:', exitStart);
    expect(exitEnd).toBeGreaterThan(exitStart);
    const exitBlock = slice.slice(exitStart, exitEnd);
    const performBlock = slice.slice(slice.indexOf('export async function performTenantSwitch'));
    expect(exitBlock).toContain('await apiExitSwitch()');
    expect(performBlock).toContain('await apiSwitchIntoTenant(tenantId)');
    const assertClearing = (block: string, awaitCall: string) => {
      const clearCalls = [...block.matchAll(/clearPatientContext\(\)/g)].map((m) => m.index ?? 0);
      expect(clearCalls.length).toBeGreaterThanOrEqual(2);
      expect(Math.min(...clearCalls)).toBeLessThan(block.indexOf(awaitCall));
      const sessionIdx = block.indexOf('await clearSessionState()');
      expect(sessionIdx).toBeGreaterThan(block.indexOf(awaitCall));
    };
    assertClearing(exitBlock, 'await apiExitSwitch()');
    assertClearing(performBlock, 'await apiSwitchIntoTenant(tenantId)');
    const switcher = readFileSync(join(SRC, 'components/layout/TenantSwitcher.tsx'), 'utf8');
    expect(switcher).not.toContain('usePatientStore');
    expect(switcher).not.toContain('clearPatientContext');
    expect(switcher).toContain('performTenantSwitch');
    expect(switcher).toContain('exitTenant');

    // Rejection path clears stale patient context (response-lost boundary).
    usePatientStore.setState({ currentPatient: SYNTHETIC_PATIENT, patients: [SYNTHETIC_PATIENT] });
    tenantFx.switchIntoTenant.mockRejectedValueOnce(new Error('network down'));
    await expect(performTenantSwitch('t2')).rejects.toBeDefined();
    expect(usePatientStore.getState().currentPatient).toBeNull();
    expect(usePatientStore.getState().patients).toEqual([]);
  });

  it('Header failed listPatients clears currentPatient/patients in memory without wiping queued drafts/outbox', async () => {
    patientFx.listPatients.mockRejectedValueOnce(new Error('offline'));
    const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    localStorage.setItem('ha-offline-draft-fixture', JSON.stringify({ draft: 'keep-me' }));
    renderWithProviders(<Header focused={false} />, '/dashboard');

    await waitFor(() => {
      expect(usePatientStore.getState().currentPatient).toBeNull();
      expect(usePatientStore.getState().patients).toEqual([]);
    });
    // The queued draft survives the in-memory patient-context clear.
    expect(localStorage.getItem('ha-offline-draft-fixture')).toBe(JSON.stringify({ draft: 'keep-me' }));
    const headerSource = readFileSync(join(SRC, 'components/layout/Header.tsx'), 'utf8');
    expect(headerSource).not.toContain('clearSessionState');
    expect(headerSource).not.toContain('offlineService.clear');
    consoleSpy.mockRestore();
  });

  it('admin focused header omits PatientSelect and shows tenant name, role and scope badge while keeping global tools', async () => {
    const roles: Array<[string, string]> = [
      ['ADMIN', en.common.role_admin],
      ['MANAGER', en.common.role_manager],
      ['SYSTEM_ADMIN', en.common.role_system_admin],
      ['USER', en.common.role_user],
    ];
    for (const [role, roleLabel] of roles) {
      seedStores(role);
      const { unmount } = renderWithProviders(<Header focused />, '/admin/tenant/settings');
      await waitFor(() => expect(screen.getByTestId('admin-header-context')).toBeInTheDocument());
      expect(screen.queryByTestId('patient-select-trigger')).not.toBeInTheDocument();
      expect(screen.getByTestId('admin-header-tenant')).toHaveTextContent('Clinic');
      expect(screen.getByTestId('admin-header-role')).toHaveTextContent(roleLabel);
      expect(screen.getByTestId('admin-header-scope')).toHaveTextContent(en.settings.tenant_title);
      // Global notification bell + account menu remain.
      expect(screen.getByRole('button', { name: en.common.notifications })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: new RegExp(en.common.account, 'i') })).toBeInTheDocument();
      // Focused home link keeps an accessible name at tablet (icon-only brand).
      expect(screen.getByRole('link', { name: en.common.app_name })).toHaveAttribute('href', '/');
      unmount();
      cleanup();
    }
  });

  it('negative fixture: no patient context is rendered in admin focused header (model literature check)', () => {
    const headerSource = readFileSync(join(SRC, 'components/layout/Header.tsx'), 'utf8');
    expect(headerSource).toContain('isAdminChrome');
    expect(headerSource).toContain('!isAdminChrome &&');
    expect(headerSource).not.toContain('mobile-patient-chip');
    expect(headerSource).not.toContain('patient-chip');
  });

  it('offers an explicit Switch patient label in the existing account menu (UX-SHELL-41 partial)', async () => {
    patientFx.listPatients.mockResolvedValue({ items: [SYNTHETIC_PATIENT], total: 1 });
    const user = userEvent.setup();
    renderWithProviders(<Header focused={false} />, '/dashboard');
    await user.click(screen.getByRole('button', { name: new RegExp(en.common.account, 'i') }));
    expect(await screen.findByText(en.common.switch_patient_menu)).toBeInTheDocument();
    expect(readFileSync(join(SRC, 'components/layout/Header.tsx'), 'utf8')).toContain("t('common.switch_patient_menu'");
  });

  it('hydration negative: permission-gated layer buttons are withheld behind an aria-busy placeholder until hydrated', () => {
    seedStores('ADMIN');
    useAccessStore.setState({ isHydrated: false, permissions: new Set(), tenant: null } as never);
    const { unmount } = renderWithProviders(<LayerSwitcher />, '/settings/general');
    const pending = screen.getByTestId('layer-switcher-pending');
    expect(pending).toHaveAttribute('role', 'status');
    expect(pending).toHaveAttribute('aria-busy', 'true');
    expect(pending).toHaveAttribute('aria-label', en.common.checking_access);
    expect(pending.querySelectorAll('button').length).toBe(0);
    expect(screen.queryByRole('button', { name: en.settings.tenant_title })).not.toBeInTheDocument();
    unmount();

    seedStores('MANAGER');
    useAccessStore.setState({ permissions: new Set(['settings:read']) } as never);
    renderWithProviders(<LayerSwitcher />, '/settings/general');
    expect(screen.getByRole('button', { name: en.settings.tenant_title })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: en.settings.system_title })).not.toBeInTheDocument();
  });

  it('focused admin chrome is narrowed segment-safely to /admin/tenant and /admin/system', () => {
    seedStores('ADMIN');
    const retiredAdminRoute = renderWithProviders(<Header focused />, '/admin/audit');
    expect(screen.queryByTestId('admin-header-context')).not.toBeInTheDocument();
    retiredAdminRoute.unmount();
    cleanup();

    const tenant = renderWithProviders(<Header focused />, '/admin/tenant/settings');
    expect(screen.getByTestId('admin-header-context')).toBeInTheDocument();
    tenant.unmount();
    cleanup();

    renderWithProviders(<Header focused />, '/admin/system/tenants');
    expect(screen.getByTestId('admin-header-context')).toBeInTheDocument();
  });
});

describe('W1 evidence capture guard and preserved negative blocks', () => {
  it('capture-w1 selftest proves missing/non-demo HA_CAPTURE_INSTANCE fails closed', () => {
    const selftest = join(FRONTEND, 'e2e', 'capture-w1.selftest.mjs');
    const out = execFileSync(process.execPath, [selftest], {
      cwd: FRONTEND,
      encoding: 'utf8',
      env: { ...process.env, HA_CAPTURE_INSTANCE: '' },
      timeout: 30_000,
    });
    expect(out).toContain('capture-w1.selftest OK');
    const capture = readFileSync(join(FRONTEND, 'e2e', 'capture-w1.capture.ts'), 'utf8');
    const config = readFileSync(join(FRONTEND, 'playwright.w1-capture.config.ts'), 'utf8');
    for (const source of [capture, config]) {
      expect(source).toContain('HA_CAPTURE_INSTANCE');
      expect(source).toContain('neuronection_health_demo');
    }
    expect(capture).toContain('maskedFields');
    expect(capture).toContain('dataset');
    expect(capture).toContain('DEMO-');
  });

  it('preserves the existing permission-negative blocks in semantics/a11y-contract', () => {
    const semantics = readFileSync(join(SRC, 'tests/ux/semantics.test.tsx'), 'utf8');
    expect(semantics).toContain("SeedSources hides manage actions without seed_source:manage while keeping read history");
    expect(semantics).toContain("AuditViewer non-SYSTEM_ADMIN hides tenant/all/verify/retention and uses tenant-scoped filters");
    expect(semantics).toContain("permissions: new Set(['seed_source:read'])");
    expect(semantics).toContain("expect(screen.queryByTestId('audit-verify')).not.toBeInTheDocument()");
    const a11y = readFileSync(join(SRC, 'tests/ux/a11y-contract.test.tsx'), 'utf8');
    expect(a11y).toContain('ExportImport: tabs, selects, checkboxes and dropzone are labelled; permission gating is unchanged');
    expect(a11y).toContain("permissions: new Set(['export:patient'])");
  });

  it('negative guard: no Auth/login/cookie/token/persistence changes in W1-owned shell files', () => {
    const files = [
      'components/layout/Header.tsx',
      'components/layout/Layout.tsx',
      'components/layout/Sidebar.tsx',
      'components/layout/TenantSwitcher.tsx',
      'components/ui/PageHeader.tsx',
      'store/slices/tenantSwitchSlice.ts',
    ];
    for (const rel of files) {
      const source = readFileSync(join(SRC, rel), 'utf8');
      expect(source, rel).not.toMatch(/localStorage\.(?:setItem|getItem)\(\s*['"](?:accessToken|refreshToken|originalAccessToken|originalRefreshToken)/);
      expect(source, rel).not.toContain("pages/Auth");
      expect(source, rel).not.toContain('document.cookie');
    }
    const authPageFiles = ['pages/Auth/Login.tsx', 'pages/Auth/Setup.tsx'];
    for (const rel of authPageFiles) {
      expect(() => readFileSync(join(SRC, rel), 'utf8')).not.toThrow();
    }
  });
});
