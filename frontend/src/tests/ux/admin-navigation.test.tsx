import React from 'react';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';

import i18n from '../../i18n';
import en from '../../locales/en.json';
import el from '../../locales/el.json';
import de from '../../locales/de.json';
import { MAIN_NAV, filterNavByRole } from '../../config/mainNav';
import { userSettingsNav, tenantSettingsNav, systemSettingsNav, userSettingsHeader, tenantSettingsHeader, systemSettingsHeader } from '../../config/settingsNav';
import {
  applyLayerBoundaryUpdate,
  createLayerBoundaryTracker,
  getAppReturnTarget,
  getLayerTarget,
  recordLayerPath,
  resetLayerPaths,
} from '../../config/focusedNav';
import { normalizeSessionRole, selectSessionRole, useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useTenantStore } from '../../store/slices/tenantSlice';
import { performTenantSwitch, useTenantSwitchStore } from '../../store/slices/tenantSwitchSlice';
import { useSettingsStore } from '../../store/slices/settingsSlice';
import { useNotificationStore } from '../../store/notificationStore';
import { useUIStore } from '../../store/slices/uiSlice';
import Header from '../../components/layout/Header';
import Layout from '../../components/layout/Layout';
import Sidebar from '../../components/layout/Sidebar';
import { LayerSwitcher } from '../../components/layout/LayerSwitcher';
import { RequirePermission } from '../../components/auth/RequirePermission';
import SettingsShell from '../../components/settings/SettingsShell';
import NoAccessPage from '../../pages/NoAccess/NoAccessPage';
import NotFoundPage from '../../pages/NotFound/NotFoundPage';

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
vi.mock('../../utils/auth', () => ({
  validateSession: vi.fn(async () => null),
  clearSessionState: vi.fn(async () => undefined),
  clearAuthData: vi.fn(async () => undefined),
}));
vi.mock('../../services/offlineService', () => ({
  offlineService: { processQueue: vi.fn(async () => undefined) },
}));
vi.mock('../../services/nativeNotificationService', () => ({
  nativeNotificationService: {
    isPermissionGranted: vi.fn(() => true),
    requestPermission: vi.fn(),
  },
}));
vi.mock('../../services/conceptService', () => ({
  loadDocumentCategories: vi.fn(async () => undefined),
}));
vi.mock('react-toastify', () => ({
  ToastContainer: () => null,
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));
vi.mock('virtual:pwa-register/react', () => ({
  useRegisterSW: () => ({
    offlineReady: [false, () => undefined],
    needRefresh: [false, () => undefined],
    updateServiceWorker: () => undefined,
  }),
}));
vi.mock('../../components/auth/SessionGate', () => ({
  SessionGate: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock('../../components/auth/StepUpProvider', () => ({
  StepUpProvider: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock('../../components/layout/DemoBanner', () => ({ default: () => null }));
vi.mock('../../components/layout/TenantSwitchBanner', () => ({ default: () => null }));
vi.mock('../../components/layout/TraditionalChineseNotice', () => ({ default: () => null }));
vi.mock('../../components/layout/AIDrawer', () => ({ AIDrawer: () => null }));
vi.mock('../../components/setup/SetupWizardDrawer', () => ({ SetupWizardDrawer: () => null }));
vi.mock('../../components/ui/ConfirmationModal', () => ({ ConfirmationModal: () => null }));
vi.mock('../../components/ui/SearchLauncher', () => ({ SearchLauncher: () => null }));
vi.mock('../../components/ui/CreateMenu', () => ({ default: () => null }));
vi.mock('../../components/layout/SidebarFooter', () => ({ SidebarFooter: () => null }));

vi.mock('../../pages/Admin/AuditViewer', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-audit' }, 'audit page') };
});
vi.mock('../../pages/Admin/AtlasManager', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-atlas' }, 'atlas page') };
});
vi.mock('../../pages/Admin/TenantManagement', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-tenant-management' }, 'tenant management page') };
});
vi.mock('../../pages/Admin/UserManagement', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-user-management' }, 'user management page') };
});
vi.mock('../../pages/Admin/TenantSettings', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-tenant-settings' }, 'tenant settings page') };
});
vi.mock('../../pages/Admin/SystemSettings', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-system-settings' }, 'system settings page') };
});
vi.mock('../../pages/Admin/EnterpriseIdentity', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-identity' }, 'identity page') };
});
vi.mock('../../pages/Admin/OAuthClients', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-oauth' }, 'oauth page') };
});
vi.mock('../../pages/Admin/SeedSources', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-seed-sources' }, 'seed sources page') };
});
vi.mock('../../pages/Settings/DataCost', async () => {
  const { createElement } = await import('react');
  return { default: () => createElement('div', { 'data-testid': 'page-data-cost' }, 'data cost page') };
});
vi.mock('../../pages/NoAccess/NoAccessPage', async () => {
  const { createElement } = await import('react');
  return {
    default: () => createElement(
      'div',
      { 'data-testid': 'no-access-page' },
      createElement('h1', null, en.no_access.title),
    ),
  };
});
vi.mock('../../pages/NotFound/NotFoundPage', async () => {
  const { createElement } = await import('react');
  return {
    default: () => createElement(
      'div',
      { 'data-testid': 'not-found-page' },
      createElement('h1', null, 'Not found'),
    ),
  };
});

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', '..');
const FRONTEND = join(SRC, '..');

const SYNTHETIC_PATIENT = {
  id: 'p1',
  name: { given: ['Synthetic'], family: 'Demo' },
  gender: 'unknown',
  mrn: 'DEMO-0001',
  birth_date: '1990-01-01',
};

function claimsFor(role: string) {
  return {
    valid: true,
    user_id: 'u1',
    email: 'admin@example.test',
    role,
    tenant_id: 't1',
    auth_mode: 'password',
    switched: false,
    original_tenant_id: null,
  };
}

function seedAccess(options: {
  role?: string | null;
  permissions?: string[];
  isHydrated?: boolean;
  hasError?: boolean;
  tenant?: { id: string; name: string | null } | null;
  claimsRole?: string | null;
}) {
  const role = options.role ?? 'ADMIN';
  useAuthStore.setState({
    user: {
      id: 'u1',
      email: 'admin@example.test',
      role,
      tenant_id: 't1',
      settings: {},
    },
    claims: options.claimsRole === null ? null : claimsFor(options.claimsRole ?? role),
    isAuthenticated: false,
    logout: vi.fn(async () => undefined),
  } as never);
  useAccessStore.setState({
    permissions: new Set(options.permissions ?? []),
    roles: [role],
    tenant: options.tenant === undefined ? { id: 't1', name: 'Clinic' } : options.tenant,
    patientGrants: [],
    pendingGrants: [],
    isHydrated: options.isHydrated ?? true,
    hasError: options.hasError ?? false,
  } as never);
}

function renderWithProviders(ui: React.ReactElement, route = '/') {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
    </I18nextProvider>,
  );
}

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location-probe">{`${location.pathname}${location.search}${location.hash}`}</div>;
}

function RedirectWithSearch({ to }: { to: string }) {
  const location = useLocation();
  return <Navigate to={`${to}${location.search}${location.hash}`} replace />;
}

function AdminRouteMatrixHarness() {
  const sessionRole = useAuthStore(selectSessionRole);
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/dashboard" element={<h1>Dashboard</h1>} />
        <Route path="/patients/42" element={<h1>Patient 42</h1>} />
        {sessionRole === 'SYSTEM_ADMIN' && (
          <>
            <Route path="/admin/catalogs" element={<Navigate to="/catalogs" replace />} />
            <Route path="/admin/anatomy-atlas" element={<RedirectWithSearch to="/admin/system/anatomy-atlas" />} />
            <Route element={<SettingsShell nav={systemSettingsNav} header={systemSettingsHeader} />}>
              <Route
                path="/admin/system/settings"
                element={(
                  <RequirePermission permission="settings:read">
                    <div data-testid="page-system-settings"><h1>System settings</h1></div>
                  </RequirePermission>
                )}
              />
              <Route
                path="/admin/system/tenants"
                element={(
                  <RequirePermission permission="tenant:read">
                    <div data-testid="page-tenant-management"><h1>Tenants</h1></div>
                  </RequirePermission>
                )}
              />
              <Route
                path="/admin/system/anatomy-atlas"
                element={(
                  <RequirePermission permission="catalog:read">
                    <div data-testid="page-atlas"><h1>Anatomy atlas</h1></div>
                  </RequirePermission>
                )}
              />
            </Route>
          </>
        )}
        {(sessionRole === 'ADMIN' || sessionRole === 'MANAGER' || sessionRole === 'SYSTEM_ADMIN') && (
          <>
            <Route path="/admin/audit" element={<RedirectWithSearch to="/admin/tenant/audit" />} />
            <Route element={<SettingsShell nav={tenantSettingsNav} header={tenantSettingsHeader} />}>
              <Route
                path="/admin/tenant/settings"
                element={(
                  <RequirePermission permission="settings:read">
                    <div data-testid="page-tenant-settings"><h1>Tenant settings</h1></div>
                  </RequirePermission>
                )}
              />
              <Route
                path="/admin/tenant/identity"
                element={(
                  <RequirePermission permission={['settings:read', 'tenant:manage']}>
                    <div data-testid="page-identity"><h1>Identity</h1></div>
                  </RequirePermission>
                )}
              />
              <Route
                path="/admin/tenant/data-cost"
                element={(
                  <RequirePermission permission="ai:config_read">
                    <div data-testid="page-data-cost"><h1>Data and cost</h1></div>
                  </RequirePermission>
                )}
              />
              <Route
                path="/admin/tenant/users"
                element={(
                  <RequirePermission permission="user:read">
                    <div data-testid="page-user-management"><h1>Users</h1></div>
                  </RequirePermission>
                )}
              />
              <Route
                path="/admin/tenant/seed-sources"
                element={(
                  <RequirePermission permission="seed_source:read">
                    <div data-testid="page-seed-sources"><h1>Seed sources</h1></div>
                  </RequirePermission>
                )}
              />
              <Route
                path="/admin/tenant/oauth-clients"
                element={(
                  <RequirePermission permission="integration:manage">
                    <div data-testid="page-oauth"><h1>OAuth clients</h1></div>
                  </RequirePermission>
                )}
              />
              <Route
                path="/admin/tenant/audit"
                element={(
                  <RequirePermission permission="audit:read">
                    <div data-testid="page-audit"><h1>Audit</h1></div>
                  </RequirePermission>
                )}
              />
            </Route>
          </>
        )}
        <Route path="/no-access" element={<NoAccessPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}

function renderAppAt(route: string) {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter initialEntries={[route]}>
        <AdminRouteMatrixHarness />
        <LocationProbe />
      </MemoryRouter>
    </I18nextProvider>,
  );
}

beforeEach(async () => {
  vi.clearAllMocks();
  localStorage.clear();
  await i18n.changeLanguage('en');
  resetLayerPaths();
  patientFx.listPatients.mockResolvedValue({ items: [SYNTHETIC_PATIENT], total: 1 });
  patientFx.getPatient.mockResolvedValue(SYNTHETIC_PATIENT);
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
  seedAccess({
    role: 'ADMIN',
    permissions: [
      'patient:read',
      'clinical:read',
      'settings:read',
      'tenant:read',
      'user:read',
      'audit:read',
      'seed_source:read',
      'integration:manage',
      'ai:config_read',
      'persona:read',
    ],
  });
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
  } as never);
  useSettingsStore.setState({
    theme: 'light',
    language: 'en',
    notificationsEnabled: true,
    settingsLoaded: true,
    settingsSources: {},
    loadSettings: vi.fn(async () => undefined),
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
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('UX-SHELL-22 session role source, header first paint and admin chrome narrowing', () => {
  it('derives sessionRole from verified claims (known roles else null), not the profile user', () => {
    expect(normalizeSessionRole('ADMIN')).toBe('ADMIN');
    expect(normalizeSessionRole('MANAGER')).toBe('MANAGER');
    expect(normalizeSessionRole('SYSTEM_ADMIN')).toBe('SYSTEM_ADMIN');
    expect(normalizeSessionRole('USER')).toBe('USER');
    expect(normalizeSessionRole('PLATFORM')).toBeNull();
    expect(normalizeSessionRole(null)).toBeNull();
    expect(selectSessionRole({ claims: { ...claimsFor('MANAGER'), role: 'MANAGER' } })).toBe('MANAGER');
    expect(selectSessionRole({ claims: { ...claimsFor('MANAGER'), role: 'PLATFORM' } })).toBeNull();
    expect(selectSessionRole({ claims: null })).toBeNull();
  });

  it('Header focused title carries a title tooltip', () => {
    seedAccess({ role: 'ADMIN', permissions: ['settings:read'] });
    useUIStore.setState({
      pageHeaderConfig: { title: 'Tenant Settings' },
    } as never);
    renderWithProviders(<Header focused />, '/admin/tenant/settings');
    const title = document.querySelector('[data-testid="focused-header-title"] p');
    expect(title).not.toBeNull();
    expect(title).toHaveTextContent('Tenant Settings');
    expect(title).toHaveAttribute('title', 'Tenant Settings');
  });

  it('Header focused role badge and tenant come from claims + hydrated access tenant even before /me profile loads', async () => {
    useAuthStore.setState({
      user: null,
      claims: claimsFor('ADMIN'),
    } as never);
    useAccessStore.setState({
      permissions: new Set(['settings:read']),
      roles: ['ADMIN'],
      tenant: { id: 't1', name: 'Clinic' },
      patientGrants: [],
      pendingGrants: [],
      isHydrated: true,
      hasError: false,
    } as never);
    const { unmount } = renderWithProviders(<Header focused />, '/admin/tenant/settings');
    expect(screen.getByTestId('admin-header-tenant')).toHaveTextContent('Clinic');
    expect(screen.getByTestId('admin-header-role')).toHaveTextContent(en.common.role_admin);
    expect(screen.getByTestId('admin-header-scope')).toHaveTextContent(en.settings.tenant_title);
    unmount();

    await act(async () => {
      useAuthStore.setState({
        user: {
          id: 'u1',
          email: 'admin@example.test',
          role: 'USER',
          tenant_id: 't1',
          settings: {},
        },
      } as never);
    });
    renderWithProviders(<Header focused />, '/admin/tenant/settings');
    expect(screen.getByTestId('admin-header-role')).toHaveTextContent(en.common.role_admin);
    expect(screen.getByTestId('admin-header-tenant')).toHaveTextContent('Clinic');
  });

  it('Header tenant fallback shows the System Admin label for SYSTEM_ADMIN and an em dash otherwise', () => {
    seedAccess({ role: 'SYSTEM_ADMIN', permissions: ['settings:read'], tenant: null });
    const sys = renderWithProviders(<Header focused />, '/admin/system/settings');
    expect(screen.getByTestId('admin-header-tenant')).toHaveTextContent(en.common.system_admin);
    sys.unmount();

    seedAccess({ role: 'ADMIN', permissions: ['settings:read'], tenant: null });
    renderWithProviders(<Header focused />, '/admin/tenant/settings');
    expect(screen.getByTestId('admin-header-tenant')).toHaveTextContent('—');
  });

  it('narrows admin chrome segment-safely to /admin/tenant and /admin/system (retired/unknown admin routes stay non-admin)', () => {
    for (const [route, expected] of [
      ['/admin/tenant/settings', true],
      ['/admin/system/tenants', true],
      ['/admin/audit', false],
      ['/admin/anatomy-atlas', false],
      ['/admin/unknown', false],
      ['/settings/general', false],
    ] as Array<[string, boolean]>) {
      const { unmount } = renderWithProviders(<Header focused />, route);
      expect(Boolean(screen.queryByTestId('admin-header-context')), route).toBe(expected);
      unmount();
      cleanup();
    }
    const source = readFileSync(join(SRC, 'components/layout/Header.tsx'), 'utf8');
    expect(source).toContain('isAdminChrome');
    expect(source).toContain('!isAdminChrome &&');
    expect(source).toContain("matchesPrefix(location.pathname, '/admin/tenant')");
    expect(source).toContain("matchesPrefix(location.pathname, '/admin/system')");
    expect(source).not.toContain('location.pathname.startsWith(\'/admin/\')');
  });
});

describe('UX-SHELL-22 hydration skeletons and reactive navigation', () => {
  it('Sidebar renders a non-focusable aria-busy role=status skeleton while access is unhydrated', () => {
    seedAccess({ role: 'ADMIN', permissions: [], isHydrated: false });
    renderWithProviders(<Sidebar />, '/patients');
    const skeleton = screen.getByTestId('sidebar-skeleton');
    expect(skeleton).toHaveAttribute('role', 'status');
    expect(skeleton).toHaveAttribute('aria-busy', 'true');
    expect(skeleton).toHaveAttribute('aria-label', en.common.checking_access);
    expect(skeleton.textContent).toContain(en.common.checking_access);
    expect(skeleton.querySelectorAll('a, button, input, select, textarea, [tabindex]').length).toBe(0);
    expect(screen.queryByRole('navigation', { name: en.nav.primary })).not.toBeInTheDocument();
  });

  it('SettingsShell renders an aria-busy skeleton while unhydrated and keeps the page title rendered', () => {
    seedAccess({ role: 'ADMIN', permissions: [], isHydrated: false });
    renderWithProviders(
      <Routes>
        <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
          <Route path="/settings/general" element={<h1>General title</h1>} />
        </Route>
      </Routes>,
      '/settings/general',
    );
    const skeleton = screen.getByTestId('settings-shell-skeleton');
    expect(skeleton).toHaveAttribute('role', 'status');
    expect(skeleton).toHaveAttribute('aria-busy', 'true');
    expect(skeleton).toHaveAttribute('aria-label', en.common.checking_access);
    expect(skeleton.querySelectorAll('a, button, input, select, textarea, [tabindex]').length).toBe(0);
    expect(screen.getByRole('heading', { level: 1, name: 'General title' })).toBeInTheDocument();
  });

  it('Sidebar reacts to claims role and hydrated permission changes after first paint', async () => {
    seedAccess({ role: 'USER', permissions: ['patient:read', 'clinical:read', 'settings:read'] });
    renderWithProviders(<Sidebar />, '/dashboard');
    const nav = await screen.findByRole('navigation', { name: en.nav.primary });
    expect(within(nav).queryByText(en.common.care_directory)).not.toBeInTheDocument();

    await act(async () => {
      useAuthStore.setState({ claims: claimsFor('MANAGER') } as never);
    });
    expect(within(screen.getByRole('navigation', { name: en.nav.primary })).getByText(en.common.care_directory)).toBeInTheDocument();
    expect(within(screen.getByRole('navigation', { name: en.nav.primary })).getByText(en.settings.tenant_title)).toBeInTheDocument();

    await act(async () => {
      useAccessStore.setState({
        permissions: new Set([]),
        roles: ['MANAGER'],
        tenant: { id: 't1', name: 'Clinic' },
        patientGrants: [],
        pendingGrants: [],
        isHydrated: true,
        hasError: false,
      } as never);
    });
    const navAfter = screen.getByRole('navigation', { name: en.nav.primary });
    expect(within(navAfter).queryByText(en.common.care_directory)).not.toBeInTheDocument();
  });
});

describe('UX-SHELL-30 single-expanded-group Sidebar accordion (partial)', () => {
  const expandedGroups = (nav: HTMLElement) =>
    Array.from(nav.querySelectorAll<HTMLElement>('[data-as-nav-item][aria-expanded="true"]'));

  const groupButton = (nav: HTMLElement, label: string) =>
    within(nav).getByText(label).closest('button') as HTMLButtonElement;

  it('opens one group at a time on click, closes to none, and re-expands the active owner on route change', async () => {
    const user = userEvent.setup();
    seedAccess({ role: 'ADMIN', permissions: ['patient:read', 'clinical:read', 'settings:read'] });
    renderWithProviders(
      <>
        <Sidebar />
        <Link to="/doctors">go doctors</Link>
      </>,
      '/patients',
    );
    const nav = await screen.findByRole('navigation', { name: en.nav.primary });
    expect(expandedGroups(nav)).toHaveLength(1);
    expect(expandedGroups(nav)[0]).toHaveTextContent(en.common.care_directory);

    const record = groupButton(nav, en.common.patient_record);
    await user.click(record);
    expect(expandedGroups(nav)).toHaveLength(1);
    expect(expandedGroups(nav)[0]).toHaveTextContent(en.common.patient_record);
    expect(groupButton(nav, en.common.care_directory)).toHaveAttribute('aria-expanded', 'false');
    expect(record).toHaveFocus();

    await user.click(record);
    expect(expandedGroups(nav)).toHaveLength(0);

    await user.click(screen.getByRole('link', { name: 'go doctors' }));
    await waitFor(() => expect(expandedGroups(nav)).toHaveLength(1));
    expect(expandedGroups(nav)[0]).toHaveTextContent(en.common.care_directory);
    expect(within(nav).getByRole('button', { name: en.common.doctors })).toHaveAttribute('aria-current', 'page');
  });

  it('supports keyboard Enter/ArrowRight/ArrowLeft accordion semantics while retaining focus', async () => {
    const user = userEvent.setup();
    seedAccess({ role: 'ADMIN', permissions: ['patient:read', 'clinical:read', 'settings:read'] });
    renderWithProviders(<Sidebar />, '/dashboard');
    const nav = await screen.findByRole('navigation', { name: en.nav.primary });
    const care = groupButton(nav, en.common.care_directory);
    const record = groupButton(nav, en.common.patient_record);
    expect(expandedGroups(nav)).toHaveLength(0);

    care.focus();
    await user.keyboard('{Enter}');
    expect(care).toHaveAttribute('aria-expanded', 'true');
    expect(expandedGroups(nav)).toHaveLength(1);
    expect(care).toHaveFocus();

    record.focus();
    await user.keyboard('{ArrowRight}');
    expect(record).toHaveAttribute('aria-expanded', 'true');
    expect(care).toHaveAttribute('aria-expanded', 'false');
    expect(expandedGroups(nav)).toHaveLength(1);
    expect(record).toHaveFocus();

    await user.keyboard('{ArrowLeft}');
    expect(record).toHaveAttribute('aria-expanded', 'false');
    expect(expandedGroups(nav)).toHaveLength(0);
    expect(record).toHaveFocus();
  });

  it('uses the same single-expanded accordion behaviour in the embedded drawer and flags multi-open fixtures', async () => {
    const user = userEvent.setup();
    seedAccess({ role: 'ADMIN', permissions: ['patient:read', 'clinical:read', 'settings:read'] });
    renderWithProviders(<Sidebar embedded />, '/patients');
    const nav = await screen.findByRole('navigation', { name: en.nav.primary });
    expect(expandedGroups(nav)).toHaveLength(1);
    await user.click(groupButton(nav, en.common.patient_record));
    expect(expandedGroups(nav)).toHaveLength(1);
    expect(expandedGroups(nav)[0]).toHaveTextContent(en.common.patient_record);

    function accordionIssues(root: ParentNode): string[] {
      const open = root.querySelectorAll('[data-as-nav-item][aria-expanded="true"]');
      return open.length > 1 ? [`multiple expanded groups (${open.length})`] : [];
    }
    const broken = document.createElement('div');
    broken.innerHTML = `
      <button data-as-nav-item aria-expanded="true">A</button>
      <button data-as-nav-item aria-expanded="true">B</button>`;
    expect(accordionIssues(broken)).toEqual(['multiple expanded groups (2)']);
    const good = document.createElement('div');
    good.innerHTML = '<button data-as-nav-item aria-expanded="true">A</button><button data-as-nav-item aria-expanded="false">B</button>';
    expect(accordionIssues(good)).toEqual([]);
  });
});

describe('UX-SHELL-29 Care Directory MANAGER role and permission matrix', () => {
  const navPaths = (role: string, can?: (p: string) => boolean) =>
    filterNavByRole(MAIN_NAV, role, can).flatMap((item) =>
      item.subItems ? item.subItems.map((sub) => sub.path) : [item.path],
    );

  it('grants MANAGER the Care Directory leaves while USER stays excluded even with every permission', () => {
    const allCan = () => true;
    expect(navPaths('USER', allCan)).not.toContain('/patients');
    expect(navPaths('USER', allCan)).not.toContain('/doctors');
    expect(navPaths('USER', allCan)).not.toContain('/organizations');
    expect(
      filterNavByRole(MAIN_NAV, 'USER', allCan).some((item) => item.path === '/care-directory'),
    ).toBe(false);

    for (const role of ['MANAGER', 'ADMIN', 'SYSTEM_ADMIN']) {
      const directory = filterNavByRole(MAIN_NAV, role, (p) =>
        ['patient:read', 'clinical:read'].includes(p),
      ).find((item) => item.path === '/care-directory');
      expect(directory?.subItems?.map((sub) => sub.path), role).toEqual([
        '/patients',
        '/doctors',
        '/organizations',
      ]);
    }
  });

  it('renders the hydrated Sidebar matrix: USER no directory, MANAGER directory + tenant only, ADMIN tenant only, SYSTEM_ADMIN both', async () => {
    const roles: Array<[string, string[], boolean, boolean, boolean]> = [
      ['USER', ['patient:read', 'clinical:read', 'settings:read'], false, false, false],
      ['MANAGER', ['patient:read', 'clinical:read', 'settings:read'], true, true, false],
      ['ADMIN', ['patient:read', 'clinical:read', 'settings:read'], true, true, false],
      ['SYSTEM_ADMIN', ['patient:read', 'clinical:read', 'settings:read'], true, true, true],
    ];
    for (const [role, permissions, hasDirectory, hasTenant, hasSystem] of roles) {
      seedAccess({ role, permissions });
      const { unmount } = renderWithProviders(<Sidebar />, '/dashboard');
      const nav = await screen.findByRole('navigation', { name: en.nav.primary });
      expect(Boolean(within(nav).queryByText(en.common.care_directory)), `${role} directory`).toBe(hasDirectory);
      expect(Boolean(within(nav).queryByText(en.settings.tenant_title)), `${role} tenant`).toBe(hasTenant);
      expect(Boolean(within(nav).queryByText(en.settings.system_title)), `${role} system`).toBe(hasSystem);
      unmount();
      cleanup();
    }
  });

  it('MANAGER tenant SettingsShell nav hides users/audit/seed-sources/data-cost/oauth-clients/identity with hydrated manager permissions', async () => {
    seedAccess({
      role: 'MANAGER',
      permissions: ['patient:read', 'clinical:read', 'settings:read', 'persona:read', 'ai:config_read'],
    });
    renderWithProviders(
      <Routes>
        <Route element={<SettingsShell nav={tenantSettingsNav} header={tenantSettingsHeader} />}>
          <Route path="/admin/tenant/settings" element={<h1>Tenant general</h1>} />
        </Route>
      </Routes>,
      '/admin/tenant/settings',
    );
    expect((await screen.findAllByText('General')).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Security policy')).toBeInTheDocument();
    expect(screen.getByText('Access')).toBeInTheDocument();
    expect(screen.getByText('AI Configuration')).toBeInTheDocument();
    expect(screen.getByText('Tools')).toBeInTheDocument();
    expect(screen.getByText('Personas')).toBeInTheDocument();
    for (const hidden of ['Enterprise identity', 'Users', 'Data & Cost', 'Seed sources', 'API clients', 'Audit log']) {
      expect(screen.queryByText(hidden), hidden).not.toBeInTheDocument();
    }
    const nav = screen.getByTestId('settings-nav');
    expect(nav).toHaveAttribute('aria-label', 'Settings sections');
  });

  it('SettingsShell is fail-closed for role-null/unknown and shows an explicit empty nav state keeping the page title', () => {
    seedAccess({ role: 'ADMIN', permissions: ['settings:read'], claimsRole: null });
    renderWithProviders(
      <Routes>
        <Route element={<SettingsShell nav={tenantSettingsNav} header={tenantSettingsHeader} />}>
          <Route path="/admin/tenant/settings" element={<h1>Tenant general</h1>} />
        </Route>
      </Routes>,
      '/admin/tenant/settings',
    );
    expect(screen.getByRole('heading', { level: 1, name: 'Tenant general' })).toBeInTheDocument();
    expect(screen.getByTestId('settings-nav-empty')).toHaveTextContent(en.settings.nav_empty);
    expect(screen.getByRole('button', { name: en.common.back })).toBeInTheDocument();
    expect(screen.queryByText('General')).not.toBeInTheDocument();
    cleanup();

    useAuthStore.setState({ claims: { ...claimsFor('ADMIN'), role: 'ROOT' } } as never);
    renderWithProviders(
      <Routes>
        <Route element={<SettingsShell nav={tenantSettingsNav} header={tenantSettingsHeader} />}>
          <Route path="/admin/tenant/settings" element={<h1>Tenant general</h1>} />
        </Route>
      </Routes>,
      '/admin/tenant/settings',
    );
    expect(screen.getByTestId('settings-nav-empty')).toBeInTheDocument();
    expect(screen.queryByText('General')).not.toBeInTheDocument();
    cleanup();

    seedAccess({ role: 'MANAGER', permissions: ['settings:read'] });
    renderWithProviders(
      <Routes>
        <Route element={<SettingsShell nav={systemSettingsNav} header={systemSettingsHeader} />}>
          <Route path="/admin/system/settings" element={<h1>System general</h1>} />
        </Route>
      </Routes>,
      '/admin/system/settings',
    );
    expect(screen.getByRole('heading', { level: 1, name: 'System general' })).toBeInTheDocument();
    expect(screen.getByTestId('settings-nav-empty')).toHaveTextContent(en.settings.nav_empty);
    expect(screen.queryByText('Tenants')).not.toBeInTheDocument();
  });
});

describe('UX-ADM-T-09 back rule, segment-safe active and SettingsShell active state', () => {
  it('renders exactly one back control on focused SettingsShell routes and removes the focused Header back', async () => {
    seedAccess({ role: 'ADMIN', permissions: ['settings:read'] });
    resetLayerPaths();
    renderWithProviders(
      <>
        <Header focused />
        <Routes>
          <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
            <Route path="/settings/general" element={<h1>General</h1>} />
          </Route>
        </Routes>
      </>,
      '/settings/general',
    );
    const backButtons = screen.getAllByRole('button', { name: en.common.back });
    expect(backButtons).toHaveLength(1);
    expect(document.querySelectorAll('[data-as="settings-shell-back"]').length).toBe(1);
    expect(document.querySelector('header [data-testid="focused-back"]')).toBeNull();
    expect(readFileSync(join(SRC, 'components/layout/Header.tsx'), 'utf8')).not.toContain('focused-back');
  });

  it('matches active SettingsShell items segment-safely and longest-prefix first', async () => {
    seedAccess({ role: 'ADMIN', permissions: ['settings:read', 'persona:read'] });
    const { unmount } = renderWithProviders(
      <Routes>
        <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
          <Route path="/settings/generalx" element={<h1>Unknown</h1>} />
        </Route>
      </Routes>,
      '/settings/generalx',
    );
    await waitFor(() => expect(screen.getByTestId('settings-nav')).toBeInTheDocument());
    expect(screen.getByTestId('settings-nav').querySelector('[aria-current="page"]')).toBeNull();
    unmount();
    cleanup();

    renderWithProviders(
      <Routes>
        <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
          <Route path="/settings/personas/new" element={<h1>New persona</h1>} />
        </Route>
      </Routes>,
      '/settings/personas/new',
    );
    await waitFor(() => expect(screen.getByTestId('settings-nav')).toBeInTheDocument());
    const active = screen.getByTestId('settings-nav').querySelector('[aria-current="page"]') as HTMLElement;
    expect(active).toHaveTextContent('Personas');
  });

  it('SettingsShell back targets the last valid app-layer route else /dashboard', async () => {
    const user = userEvent.setup();
    seedAccess({ role: 'ADMIN', permissions: ['settings:read'] });
    resetLayerPaths();
    recordLayerPath('/patients/42?tab=labs');
    renderWithProviders(
      <Routes>
        <Route path="/patients/42" element={<h1>Patient 42</h1>} />
        <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
          <Route path="/settings/general" element={<h1>General</h1>} />
        </Route>
        <Route path="/dashboard" element={<h1>Dashboard</h1>} />
      </Routes>,
      '/settings/general',
    );
    await user.click(screen.getByRole('button', { name: en.common.back }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Patient 42' })).toBeInTheDocument();

    resetLayerPaths();
    renderWithProviders(
      <Routes>
        <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
          <Route path="/settings/general" element={<h1>General</h1>} />
        </Route>
        <Route path="/dashboard" element={<h1>Dashboard</h1>} />
      </Routes>,
      '/settings/general',
    );
    const backButtons = screen.getAllByRole('button', { name: en.common.back });
    await user.click(backButtons[backButtons.length - 1]!);
    expect(await screen.findByRole('heading', { level: 1, name: 'Dashboard' })).toBeInTheDocument();
  });
});

describe('UX-ADM-T-09 LayerSwitcher exact permission map', () => {
  function renderSwitcher() {
    return renderWithProviders(<LayerSwitcher />, '/settings/general');
  }
  function buttonNames() {
    return screen.getAllByRole('button').map((button) => button.getAttribute('aria-label'));
  }

  it('renders a non-focusable aria-busy placeholder while hydration is pending', () => {
    seedAccess({ role: 'ADMIN', permissions: [], isHydrated: false });
    renderSwitcher();
    const pending = screen.getByTestId('layer-switcher-pending');
    expect(pending).toHaveAttribute('role', 'status');
    expect(pending).toHaveAttribute('aria-busy', 'true');
    expect(pending).toHaveAttribute('aria-label', en.common.checking_access);
    expect(pending.querySelectorAll('button, a, input, [tabindex]').length).toBe(0);
    expect(pending.className).toContain('min-w-');
  });

  it('maps roles and hydrated settings:read to layers exactly', () => {
    const cases: Array<[string, string[], boolean, string[]]> = [
      ['USER', ['settings:read', 'patient:read', 'user:read', 'audit:read'], true, ['App', 'My Settings']],
      ['USER', [], true, ['App', 'My Settings']],
      ['MANAGER', ['settings:read'], true, ['App', 'My Settings', 'Tenant Settings']],
      ['MANAGER', [], true, ['App', 'My Settings']],
      ['ADMIN', ['settings:read'], true, ['App', 'My Settings', 'Tenant Settings']],
      ['SYSTEM_ADMIN', ['settings:read'], true, ['App', 'My Settings', 'Tenant Settings', 'System Settings']],
    ];
    for (const [role, permissions, hydrated, expected] of cases) {
      seedAccess({ role, permissions, isHydrated: hydrated });
      const { unmount } = renderSwitcher();
      expect(buttonNames(), `${role} ${permissions.join(',')}`).toEqual(expected);
      unmount();
      cleanup();
    }
  });

  it('failed hydration (hasError) keeps only App and My Settings ungated layers', () => {
    seedAccess({
      role: 'SYSTEM_ADMIN',
      permissions: ['settings:read'],
      isHydrated: true,
      hasError: true,
    });
    renderSwitcher();
    expect(buttonNames()).toEqual(['App', 'My Settings']);
  });

  it('does not insert or remove layer buttons when unrelated access fields update after first paint', async () => {
    seedAccess({ role: 'ADMIN', permissions: ['settings:read'] });
    renderSwitcher();
    const before = buttonNames();
    await act(async () => {
      useAccessStore.setState({
        permissions: new Set(['settings:read']),
        roles: ['ADMIN', 'extra-role'],
        tenant: { id: 't1', name: 'Clinic renamed' },
        patientGrants: [],
        pendingGrants: [],
        isHydrated: true,
        hasError: false,
      } as never);
    });
    expect(buttonNames()).toEqual(before);
  });
});

describe('UX-SHELL-22 retired admin role x path matrix and delayed /me deep link', () => {
  async function renderAs(role: string, permissions: string[], route: string) {
    seedAccess({ role, permissions });
    renderAppAt(route);
    await waitFor(() => expect(document.querySelector('main')).not.toBeNull());
  }

  it('ADMIN retired /admin/audit redirects preserving query + hash into an active tenant Audit settings nav', async () => {
    await renderAs('ADMIN', ['settings:read', 'audit:read'], '/admin/audit?q=x#h');
    await waitFor(() => expect(screen.getByTestId('location-probe')).toHaveTextContent('/admin/tenant/audit?q=x#h'));
    await waitFor(() => expect(screen.getByTestId('page-audit')).toBeInTheDocument());
    expect(screen.getByTestId('settings-nav')).toBeInTheDocument();
    const active = screen.getByTestId('settings-nav').querySelector('[aria-current="page"]') as HTMLElement;
    expect(active).toHaveTextContent('Audit log');
    expect(screen.getByTestId('admin-header-context')).toBeInTheDocument();
  });

  it('SYSTEM_ADMIN retired /admin/audit redirects identically and shows tenant Admin context', async () => {
    await renderAs('SYSTEM_ADMIN', ['settings:read', 'audit:read'], '/admin/audit?q=x#h');
    await waitFor(() => expect(screen.getByTestId('location-probe')).toHaveTextContent('/admin/tenant/audit?q=x#h'));
    await waitFor(() => expect(screen.getByTestId('page-audit')).toBeInTheDocument());
    expect(screen.getByTestId('admin-header-context')).toBeInTheDocument();
  });

  it('MANAGER retired /admin/audit lands on /no-access inside the app layout with no SettingsShell/admin chrome', async () => {
    await renderAs('MANAGER', ['settings:read'], '/admin/audit?q=x#h');
    await waitFor(() => expect(screen.getByTestId('location-probe')).toHaveTextContent('/no-access'));
    await waitFor(() => expect(screen.getByTestId('no-access-page')).toBeInTheDocument());
    expect(screen.queryByTestId('settings-nav')).not.toBeInTheDocument();
    expect(screen.queryByTestId('admin-header-context')).not.toBeInTheDocument();
  });

  it('USER retired /admin/audit is not mounted and renders NotFound inside the app layout', async () => {
    await renderAs('USER', ['settings:read'], '/admin/audit?q=x#h');
    await waitFor(() => expect(screen.getByTestId('not-found-page')).toBeInTheDocument());
    expect(screen.queryByTestId('settings-nav')).not.toBeInTheDocument();
    expect(screen.queryByTestId('admin-header-context')).not.toBeInTheDocument();
  });

  it('retired /admin/anatomy-atlas redirects only for SYSTEM_ADMIN; ADMIN/MANAGER/USER get NotFound', async () => {
    await renderAs('SYSTEM_ADMIN', ['settings:read', 'catalog:read'], '/admin/anatomy-atlas?q=x#h');
    await waitFor(() => expect(screen.getByTestId('location-probe')).toHaveTextContent('/admin/system/anatomy-atlas?q=x#h'));
    await waitFor(() => expect(screen.getByTestId('page-atlas')).toBeInTheDocument());
    const systemActive = screen.getByTestId('settings-nav').querySelector('[aria-current="page"]') as HTMLElement;
    expect(systemActive).toHaveTextContent('Anatomy Atlas');
    cleanup();

    for (const role of ['ADMIN', 'MANAGER', 'USER']) {
      await renderAs(role, ['settings:read', 'catalog:read'], '/admin/anatomy-atlas?q=x#h');
      await waitFor(() => expect(screen.getByTestId('not-found-page')).toBeInTheDocument());
      expect(screen.queryByTestId('settings-nav')).not.toBeInTheDocument();
      expect(screen.queryByTestId('admin-header-context')).not.toBeInTheDocument();
      cleanup();
    }
  });

  it('direct /admin/system/* is SYSTEM_ADMIN-only; other roles get NotFound without a SettingsShell nav', async () => {
    await renderAs('SYSTEM_ADMIN', ['settings:read', 'tenant:read'], '/admin/system/tenants');
    await waitFor(() => expect(screen.getByTestId('page-tenant-management')).toBeInTheDocument());
    expect(screen.getByTestId('settings-nav')).toBeInTheDocument();
    cleanup();

    for (const role of ['ADMIN', 'MANAGER', 'USER']) {
      await renderAs(role, ['settings:read', 'tenant:read'], '/admin/system/tenants');
      await waitFor(() => expect(screen.getByTestId('not-found-page')).toBeInTheDocument());
      expect(screen.queryByTestId('settings-nav')).not.toBeInTheDocument();
      cleanup();
    }
  });

  it('direct /admin/tenant/{audit,users,seed-sources,oauth-clients}: ADMIN/SYSTEM_ADMIN allowed, MANAGER /no-access, USER NotFound', async () => {
    const cases: Array<[string, string, string]> = [
      ['/admin/tenant/audit', 'page-audit', 'audit:read'],
      ['/admin/tenant/users', 'page-user-management', 'user:read'],
      ['/admin/tenant/seed-sources', 'page-seed-sources', 'seed_source:read'],
      ['/admin/tenant/oauth-clients', 'page-oauth', 'integration:manage'],
    ];
    for (const [path, pageTestId, permission] of cases) {
      for (const role of ['ADMIN', 'SYSTEM_ADMIN']) {
        await renderAs(role, ['settings:read', permission], path);
        await waitFor(() => expect(screen.getByTestId(pageTestId)).toBeInTheDocument());
        expect(screen.getByTestId('settings-nav')).toBeInTheDocument();
        cleanup();
      }
      await renderAs('MANAGER', ['settings:read'], path);
      await waitFor(() => expect(screen.getByTestId('location-probe')).toHaveTextContent('/no-access'));
      await waitFor(() => expect(screen.getByTestId('no-access-page')).toBeInTheDocument());
      expect(screen.queryByTestId('settings-nav')).not.toBeInTheDocument();
      expect(screen.queryByTestId('admin-header-context')).not.toBeInTheDocument();
      cleanup();

      await renderAs('USER', ['settings:read'], path);
      await waitFor(() => expect(screen.getByTestId('not-found-page')).toBeInTheDocument());
      expect(screen.queryByTestId('settings-nav')).not.toBeInTheDocument();
      cleanup();
    }
  });

  it('direct /admin/tenant/{identity,data-cost}: MANAGER route mounted per existing guards with admin nav entries hidden; USER NotFound', async () => {
    for (const [path, pageTestId, permission, hiddenLabel] of [
      ['/admin/tenant/identity', 'page-identity', 'settings:read', 'Enterprise identity'],
      ['/admin/tenant/data-cost', 'page-data-cost', 'ai:config_read', 'Data & Cost'],
    ] as Array<[string, string, string, string]>) {
      await renderAs('MANAGER', ['settings:read', permission], path);
      await waitFor(() => expect(screen.getByTestId(pageTestId)).toBeInTheDocument());
      expect(screen.getByTestId('settings-nav')).toBeInTheDocument();
      expect(within(screen.getByTestId('settings-nav')).queryByText(hiddenLabel)).not.toBeInTheDocument();
      cleanup();

      await renderAs('ADMIN', ['settings:read', permission], path);
      await waitFor(() => expect(screen.getByTestId(pageTestId)).toBeInTheDocument());
      expect(within(screen.getByTestId('settings-nav')).getByText(hiddenLabel)).toBeInTheDocument();
      cleanup();

      await renderAs('USER', ['settings:read', permission], path);
      await waitFor(() => expect(screen.getByTestId('not-found-page')).toBeInTheDocument());
      expect(screen.queryByTestId('settings-nav')).not.toBeInTheDocument();
      cleanup();
    }
  });

  it('deep-linked admin route renders from claims at first paint (no NotFound/no-access flash) with correct admin header before /me profile resolves', async () => {
    seedAccess({ role: 'SYSTEM_ADMIN', permissions: ['settings:read', 'tenant:read'], tenant: null, claimsRole: null });
    useAuthStore.setState({
      user: null,
      claims: claimsFor('SYSTEM_ADMIN'),
    } as never);
    renderAppAt('/admin/system/tenants');
    await waitFor(() => expect(screen.getByTestId('page-tenant-management')).toBeInTheDocument());
    expect(screen.queryByTestId('not-found-page')).not.toBeInTheDocument();
    expect(screen.queryByTestId('no-access-page')).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('admin-header-role')).toHaveTextContent(en.common.role_system_admin));
    expect(screen.getByTestId('admin-header-tenant')).toHaveTextContent(en.common.system_admin);
    expect(screen.getByTestId('page-tenant-management')).toBeInTheDocument();
  });

  it('App.tsx keeps the same fixed-constant retired redirects and sessionRole route gates', () => {
    const app = readFileSync(join(SRC, 'App.tsx'), 'utf8');
    expect(app).toContain('<Route path="/admin/audit" element={<RedirectWithSearch to="/admin/tenant/audit" />} />');
    expect(app).toContain('<Route path="/admin/anatomy-atlas" element={<RedirectWithSearch to="/admin/system/anatomy-atlas" />} />');
    expect(app).toContain("{sessionRole === 'SYSTEM_ADMIN' && (");
    expect(app).toContain("(sessionRole === 'ADMIN' || sessionRole === 'MANAGER' || sessionRole === 'SYSTEM_ADMIN') && (");
    expect(app).not.toContain("user?.role === 'SYSTEM_ADMIN'");
    expect(app).not.toMatch(/Navigate\s+to=\{\s*location\./);
    expect(app).not.toMatch(/window\.location/);
    expect(app).toContain('createLayerBoundaryTracker');
    expect(app).toContain('sessionClaims?.tenant_id');
    expect(app).toContain('sessionClaims?.role');
    expect(app).toContain('accessTenantId');
    expect(app).toContain('tenantSwitchSwitched');
    expect(app).toContain('scopedTenantId');
  });

  it('layer memory resets through real performTenantSwitch/exitTenant boundary wiring', async () => {
    const boundary = () => {
      const auth = useAuthStore.getState();
      const access = useAccessStore.getState();
      const tenantSwitch = useTenantSwitchStore.getState();
      return {
        tenantId: auth.claims?.tenant_id ?? null,
        role: auth.claims?.role ?? null,
        claimsSwitched: auth.claims?.switched ?? null,
        accessTenantId: access.tenant?.id ?? null,
        storeSwitched: auth.claims?.switched === true ? true : tenantSwitch.switched,
        scopedTenantId: tenantSwitch.scopedTenant?.id ?? null,
      };
    };
    const originalHydrate = useAccessStore.getState().hydrate;
    const hydrateSpy = vi.fn(async () => undefined);
    useAccessStore.setState({ hydrate: hydrateSpy } as never);
    try {
      resetLayerPaths();
      const tracker = createLayerBoundaryTracker();
      expect(applyLayerBoundaryUpdate(tracker, boundary())).toBe(false);
      recordLayerPath('/patients/42');
      expect(getAppReturnTarget()).toBe('/patients/42');

      tenantFx.switchIntoTenant.mockResolvedValueOnce({
        tenant: { id: 't2', name: 'Second', slug: 'second', is_active: true, settings: {} },
        original_tenant_id: 't1',
      } as never);
      await performTenantSwitch('t2');
      expect(useTenantSwitchStore.getState().switched).toBe(true);
      expect(applyLayerBoundaryUpdate(tracker, boundary())).toBe(true);
      expect(getAppReturnTarget()).toBe('/dashboard');
      expect(getLayerTarget('app')).toBe('/dashboard');

      recordLayerPath('/patients/42');
      expect(getAppReturnTarget()).toBe('/patients/42');
      tenantFx.exitTenantSwitch.mockResolvedValueOnce(undefined as never);
      await useTenantSwitchStore.getState().exitTenant();
      expect(useTenantSwitchStore.getState().switched).toBe(false);
      expect(applyLayerBoundaryUpdate(tracker, boundary())).toBe(true);
      expect(getAppReturnTarget()).toBe('/dashboard');
      expect(hydrateSpy).toHaveBeenCalled();
    } finally {
      useAccessStore.setState({ hydrate: originalHydrate } as never);
    }
  });

  it('layer memory resets after mocked performTenantSwitch/exitTenant and role changes', async () => {
    const tracker = createLayerBoundaryTracker();
    const snapshot = (overrides: Partial<Parameters<typeof tracker>[0]> = {}) => ({
      tenantId: 't1',
      role: 'SYSTEM_ADMIN',
      claimsSwitched: false,
      accessTenantId: 't1',
      storeSwitched: false,
      scopedTenantId: null as string | null,
      ...overrides,
    });
    recordLayerPath('/patients/42');
    expect(getLayerTarget('app')).toBe('/patients/42');
    expect(tracker(snapshot())).toBe(false);
    expect(tracker(snapshot({ storeSwitched: true, scopedTenantId: 't2' }))).toBe(true);
    resetLayerPaths();
    expect(getLayerTarget('app')).toBe('/dashboard');
    expect(getLayerTarget('tenant-settings')).toBe('/admin/tenant/settings');
    expect(tracker(snapshot({ storeSwitched: true, scopedTenantId: 't2' }))).toBe(false);
    expect(tracker(snapshot({ role: 'ADMIN', storeSwitched: true, scopedTenantId: 't2' }))).toBe(true);
    expect(tracker(snapshot({ accessTenantId: 't9', role: 'ADMIN', storeSwitched: true, scopedTenantId: 't2' }))).toBe(true);
    expect(tracker(snapshot({ role: 'ADMIN', accessTenantId: 't9', storeSwitched: true, scopedTenantId: 't2' }))).toBe(false);
    expect(getAppReturnTarget()).toBe('/dashboard');
  });
});

describe('W2 source and diff guards plus negative fixtures', () => {
  const rawZPattern = /(?<![\w-])z-(?:\d+|\[(?:-?\d+|.*?)\])(?![\w-])/g;
  const allowedZ = new Set([
    'z-[var(--ha-z-control)]',
    'z-[var(--ha-z-sticky)]',
    'z-[var(--ha-z-header)]',
    'z-[var(--ha-z-dropdown)]',
    'z-[var(--ha-z-overlay)]',
    'z-[var(--ha-z-sidebar)]',
    'z-[var(--ha-z-modal)]',
    'z-[var(--ha-z-popover)]',
    'z-[var(--ha-z-toast)]',
  ]);
  function rawZClasses(source: string): string[] {
    return Array.from(source.matchAll(rawZPattern))
      .map((match) => match[0])
      .filter((cls) => !allowedZ.has(cls));
  }

  it('keeps W2-touched shell files free of raw z literals, theme/index untouched, and no adminHomeFor', () => {
    const files = [
      'components/layout/Header.tsx',
      'components/layout/Sidebar.tsx',
      'components/layout/LayerSwitcher.tsx',
      'components/settings/SettingsShell.tsx',
      'components/auth/SessionGate.tsx',
      'App.tsx',
      'config/focusedNav.ts',
      'config/mainNav.ts',
    ];
    for (const rel of files) {
      const source = readFileSync(join(SRC, rel), 'utf8');
      expect(rawZClasses(source), `${rel} raw z literals`).toEqual([]);
      expect(source, `${rel} inline zIndex`).not.toMatch(/zIndex\s*:/);
    }
    expect(readFileSync(join(SRC, 'index.css'), 'utf8')).not.toContain('--ha-z-');
    const focusedNav = readFileSync(join(SRC, 'config/focusedNav.ts'), 'utf8');
    expect(focusedNav).not.toContain('adminHomeFor');
    expect(focusedNav).toContain('export function matchesPrefix');
    expect(focusedNav).toContain('export function getAppReturnTarget');
    expect(focusedNav).toContain('export function isKnownAppPath');
    expect(rawZClasses('<div className="z-900" />')).toEqual(['z-900']);
    expect(rawZClasses('<div className="z-[var(--ha-z-sidebar)]" />')).toEqual([]);
  });

  it('keeps the CHANGELOG Unreleased slice free of internal plan references', () => {
    const lines = readFileSync(join(FRONTEND, '..', 'CHANGELOG.md'), 'utf8').split('\n');
    const start = lines.findIndex((line) => line.trim() === '## [Unreleased]');
    expect(start).toBeGreaterThanOrEqual(0);
    const next = lines.findIndex((line, index) => index > start && /^## \[/.test(line));
    const unreleased = lines.slice(start + 1, next >= 0 ? next : undefined).join('\n');
    expect(unreleased).not.toMatch(/\(plan \d+/i);
    expect(unreleased).not.toMatch(/plan \d{1,2} [A-Z]\d/);
    expect(unreleased.toLowerCase()).toContain('navigation');
  });

  it('keeps RequirePermission fail-closed and preserves the dead-session residual path in utils/auth', () => {
    const guard = readFileSync(join(SRC, 'components/auth/RequirePermission.tsx'), 'utf8');
    expect(guard).toContain('GuardChecking');
    expect(guard).toContain("if (!isHydrated)");
    expect(guard).toContain('<Navigate to="/no-access" replace');
    const auth = readFileSync(join(SRC, 'utils/auth.ts'), 'utf8');
    expect(auth).toContain('} catch {');
    expect(auth).toMatch(/catch\s*\{\s*return null;\s*\}/);
    const sessionGate = readFileSync(join(SRC, 'components/auth/SessionGate.tsx'), 'utf8');
    expect(sessionGate).not.toContain('<AuthGate');
  });

  it('capture-w2 selftest proves missing/non-demo instance and secret/email leaks fail closed', () => {
    const selftest = join(FRONTEND, 'e2e', 'capture-w2.selftest.mjs');
    const out = execFileSync(process.execPath, [selftest], {
      cwd: FRONTEND,
      encoding: 'utf8',
      env: { ...process.env, HA_CAPTURE_INSTANCE: '' },
      timeout: 30_000,
    });
    expect(out).toContain('capture-w2.selftest OK');
    const capture = readFileSync(join(FRONTEND, 'e2e', 'capture-w2.capture.ts'), 'utf8');
    const config = readFileSync(join(FRONTEND, 'playwright.w2-capture.config.ts'), 'utf8');
    for (const source of [capture, config]) {
      expect(source).toContain('HA_CAPTURE_INSTANCE');
      expect(source).toContain('neuronection_health_demo');
    }
    expect(capture).toContain('maskedFields');
    expect(capture).toContain('account.email');
    expect(capture).toContain('account.name');
    expect(capture).toContain('skippedScenes');
    expect(capture).toContain('sceneMeta');
    expect(capture).toContain('unmasked email-like text detected');
    expect(capture).toContain('DEMO-');
  });

  it('renders localized back, checking-access and empty-nav labels in el and de without raw keys', async () => {
    for (const [lang, locale] of [['el', el], ['de', de]] as const) {
      await i18n.changeLanguage(lang);

      seedAccess({ role: 'MANAGER', permissions: ['settings:read'], isHydrated: false });
      const sidebar = renderWithProviders(<Sidebar />, '/dashboard');
      const sidebarSkeleton = screen.getByTestId('sidebar-skeleton');
      expect(sidebarSkeleton).toHaveAttribute('aria-label', locale.common.checking_access);
      expect(sidebarSkeleton.textContent).toContain(locale.common.checking_access);
      expect(sidebarSkeleton.className).toContain('min-w-0');
      sidebar.unmount();
      cleanup();

      seedAccess({ role: 'MANAGER', permissions: ['settings:read'], isHydrated: false });
      renderWithProviders(
        <Routes>
          <Route element={<SettingsShell nav={tenantSettingsNav} header={tenantSettingsHeader} />}>
            <Route path="/admin/tenant/settings" element={<h1>General</h1>} />
          </Route>
        </Routes>,
        '/admin/tenant/settings',
      );
      const shellSkeleton = screen.getByTestId('settings-shell-skeleton');
      expect(shellSkeleton).toHaveAttribute('aria-label', locale.common.checking_access);
      expect(shellSkeleton.textContent).toContain(locale.common.checking_access);
      expect(shellSkeleton.className).toContain('min-w-0');
      cleanup();

      seedAccess({ role: 'MANAGER', permissions: ['settings:read'] });
      renderWithProviders(
        <Routes>
          <Route element={<SettingsShell nav={systemSettingsNav} header={systemSettingsHeader} />}>
            <Route path="/admin/system/settings" element={<h1>System general</h1>} />
          </Route>
        </Routes>,
        '/admin/system/settings',
      );
      const empty = screen.getByTestId('settings-nav-empty');
      expect(empty).toHaveTextContent(locale.settings.nav_empty);
      const back = screen.getByRole('button', { name: locale.common.back });
      expect(back).toHaveTextContent(locale.common.back);
      expect(back.querySelector('span')?.className).toContain('min-w-0');
      expect(back.querySelector('span')?.className).toContain('truncate');
      expect(document.body.textContent).not.toContain('settings.nav_empty');
      cleanup();

      seedAccess({ role: 'ADMIN', permissions: ['settings:read'] });
      renderWithProviders(<LayerSwitcher />, '/settings/general');
      expect(screen.getByRole('button', { name: locale.settings.tenant_title })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: locale.settings.system_title })).not.toBeInTheDocument();
      cleanup();
    }
    await i18n.changeLanguage('en');
  });

  it('negative fixtures: role exposure, wrong active item, layer return and raw-error leak are detected', () => {
    function roleExposureIssues(role: string, paths: string[]): string[] {
      const issues: string[] = [];
      if (role === 'USER' && paths.some((path) => ['/patients', '/doctors', '/organizations'].includes(path))) {
        issues.push('USER care directory leaked');
      }
      if (role === 'USER' && paths.some((path) => path.startsWith('/admin/'))) {
        issues.push('USER admin nav leaked');
      }
      return issues;
    }
    const userPaths = filterNavByRole(MAIN_NAV, 'USER', () => true).flatMap((item) =>
      item.subItems ? item.subItems.map((sub) => sub.path) : [item.path],
    );
    expect(roleExposureIssues('USER', userPaths)).toEqual([]);
    expect(roleExposureIssues('USER', ['/patients'])).toContain('USER care directory leaked');
    expect(roleExposureIssues('USER', ['/admin/tenant/settings'])).toContain('USER admin nav leaked');

    function activeItemIssues(activeId: string | null, expectedId: string): string[] {
      return activeId === expectedId ? [] : [`wrong active item: ${activeId ?? 'none'} != ${expectedId}`];
    }
    expect(activeItemIssues('/dashboard', '/patients')).toEqual(['wrong active item: /dashboard != /patients']);
    expect(activeItemIssues('/patients', '/patients')).toEqual([]);

    function layerReturnIssues(target: string): string[] {
      const issues: string[] = [];
      if (target === '/settings/general' && getLayerTarget('user-settings') !== '/settings/general') {
        issues.push('layer returned default General instead of last sub-route');
      }
      return issues;
    }
    resetLayerPaths();
    recordLayerPath('/settings/security');
    expect(layerReturnIssues('/settings/general')).toEqual(['layer returned default General instead of last sub-route']);
    expect(layerReturnIssues('/settings/security')).toEqual([]);

    function rawErrorIssues(text: string): string[] {
      return /SENTINEL|https?:\/\/|\b5\d\d\b|Traceback/i.test(text) ? ['raw error detail leaked'] : [];
    }
    expect(rawErrorIssues('SENTINEL_INTERNAL_500 https://internal.invalid')).toEqual(['raw error detail leaked']);
    expect(rawErrorIssues(en.auth.boot_error_body)).toEqual([]);
    expect(JSON.stringify(en.auth.boot_error_title)).not.toMatch(/SENTINEL|https?:\/\//);
  });
});
