import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';

import '../../../i18n';
import {
  createLayerBoundaryTracker,
  getAppReturnTarget,
  getLastNonFocusedPath,
  getLayerTarget,
  isAdminDashboardPath,
  isFocusedChromePath,
  isFocusedSettingsPath,
  isKnownAppPath,
  layerForPath,
  recordLayerPath,
  recordNonFocusedPath,
  resetLastNonFocusedPath,
  resetLayerPaths,
} from '../../../config/focusedNav';
import {
  systemSettingsHeader,
  systemSettingsNav,
  userSettingsHeader,
  userSettingsNav,
} from '../../../config/settingsNav';
import SettingsShell from '../../settings/SettingsShell';
import { useAccessStore } from '../../../store/slices/accessSlice';
import { useAuthStore } from '../../../store/slices/authSlice';

vi.mock('../Header', async () => {
  const { LayerSwitcher } = await import('../LayerSwitcher');
  return {
    default: ({ focused }: { focused?: boolean }) => (
      <header data-testid="app-header" data-focused={String(Boolean(focused))}>
        <LayerSwitcher />
      </header>
    ),
  };
});
vi.mock('../Sidebar', () => ({
  default: () => <nav aria-label="Main navigation">main navigation</nav>,
}));
vi.mock('../TenantSwitchBanner', () => ({ default: () => null }));
vi.mock('../DemoBanner', () => ({ default: () => null }));
vi.mock('../TraditionalChineseNotice', () => ({ default: () => null }));
vi.mock('../AIDrawer', () => ({ AIDrawer: () => null }));
vi.mock('../../setup/SetupWizardDrawer', () => ({ SetupWizardDrawer: () => null }));
vi.mock('../../ui/ConfirmationModal', () => ({ ConfirmationModal: () => null }));
vi.mock('../../ui/SearchLauncher', () => ({ SearchLauncher: () => null }));

import Layout from '../Layout';

function setSession(permissions: string[]) {
  useAuthStore.setState({
    user: {
      id: 'u1',
      email: 'admin@example.com',
      role: 'SYSTEM_ADMIN',
      tenant_id: 't1',
      settings: {},
    },
    claims: {
      valid: true,
      user_id: 'u1',
      email: 'admin@example.com',
      role: 'SYSTEM_ADMIN',
      tenant_id: 't1',
      auth_mode: 'password',
      switched: false,
      original_tenant_id: null,
    },
  } as never);
  useAccessStore.setState({
    permissions: new Set(permissions),
    roles: [],
    tenant: { id: 't1', name: 'Clinic' },
    patientGrants: [],
    pendingGrants: [],
    isHydrated: true,
    hasError: false,
  });
}

function renderApp(initialPath: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Routes>
        <Route element={<Layout />}>
          <Route
            path="/patients"
            element={
              <div>
                <span>patients page</span>
                <Link to="/settings/personas">Open personas settings</Link>
                <Link to="/admin/system/tenants">Open tenants admin</Link>
              </div>
            }
          />
          <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
            <Route path="/settings/personas" element={<div>persona list</div>} />
            <Route path="/settings/general" element={<div>general settings</div>} />
          </Route>
          <Route
            element={<SettingsShell nav={systemSettingsNav} header={systemSettingsHeader} />}
          >
            <Route path="/admin/system/tenants" element={<div>admin dashboard</div>} />
            <Route path="/admin/system/settings" element={<div>system settings</div>} />
          </Route>
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe('focused settings navigation (plan 251 §2D)', () => {
  beforeEach(() => {
    resetLastNonFocusedPath();
    setSession([
      'persona:read',
      'persona:write',
      'settings:read',
      'tenant:read',
      'user:read',
    ]);
  });

  it('classifies every tenant/system admin route as a focused settings shell', () => {
    expect(isFocusedSettingsPath('/settings')).toBe(true);
    expect(isFocusedSettingsPath('/settings/personas/p1')).toBe(true);
    expect(isFocusedSettingsPath('/profile')).toBe(true);
    expect(isFocusedSettingsPath('/admin/system/personas')).toBe(true);
    expect(isFocusedSettingsPath('/admin/system/tenants')).toBe(true);
    expect(isFocusedSettingsPath('/admin/tenant/settings')).toBe(true);
    expect(isFocusedSettingsPath('/admin/tenant/users')).toBe(true);
    expect(isAdminDashboardPath('/admin/system/tenants')).toBe(false);
    expect(isFocusedChromePath('/admin/system/tenants')).toBe(true);
    expect(isFocusedChromePath('/patients')).toBe(false);
  });

  it('unmounts the app sidebar on settings routes, keeps exactly one nav, and Back returns to the previous app route', async () => {
    const user = userEvent.setup();
    renderApp('/patients');

    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument();
    await user.click(screen.getByRole('link', { name: 'Open personas settings' }));

    expect(await screen.findByText('persona list')).toBeInTheDocument();
    expect(
      screen.queryByRole('navigation', { name: 'Main navigation' }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Navigation layers' })).toBeInTheDocument();
    expect(screen.getByTestId('settings-nav')).toBeInTheDocument();
    expect(screen.getByTestId('settings-shell-scope')).toHaveTextContent('My Settings');
    expect(screen.getByTestId('app-header')).toHaveAttribute('data-focused', 'true');

    await waitFor(() =>
      expect(
        document.activeElement?.getAttribute('aria-current'),
      ).toBe('page'),
    );

    await user.click(screen.getByRole('button', { name: 'App' }));
    expect(await screen.findByText('patients page')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument();
  });

  it('renders admin pages inside the persistent SettingsShell nav with Back to app', async () => {
    const user = userEvent.setup();
    renderApp('/patients');

    await user.click(screen.getByRole('link', { name: 'Open tenants admin' }));

    expect(await screen.findByText('admin dashboard')).toBeInTheDocument();
    expect(
      screen.queryByRole('navigation', { name: 'Main navigation' }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Navigation layers' })).toBeInTheDocument();
    expect(screen.getByTestId('settings-nav')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Tenant Settings' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'System Settings' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'App' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'App' }));
    expect(await screen.findByText('patients page')).toBeInTheDocument();
  });

  it('remembers a separate last route per navigation layer and ignores retired admin paths', () => {
    resetLayerPaths();
    expect(layerForPath('/patients/42')).toBe('app');
    expect(layerForPath('/settings/security')).toBe('user-settings');
    expect(layerForPath('/admin/tenant/users')).toBe('tenant-settings');
    expect(layerForPath('/admin/system/tenants')).toBe('system-settings');

    expect(getLayerTarget('app')).toBe('/dashboard');
    expect(getLayerTarget('tenant-settings')).toBe('/admin/tenant/settings');
    expect(getAppReturnTarget()).toBe('/dashboard');

    recordLayerPath('/patients/42?tab=labs#fragment');
    recordLayerPath('/admin/tenant/users?q=ada');
    recordLayerPath('/admin/system/tenants');
    recordLayerPath('/admin/audit?action=x');
    recordLayerPath('/settings/security');

    expect(getLayerTarget('app')).toBe('/patients/42?tab=labs');
    expect(getAppReturnTarget()).toBe('/patients/42?tab=labs');
    expect(getLayerTarget('tenant-settings')).toBe('/admin/tenant/users?q=ada');
    expect(getLayerTarget('system-settings')).toBe('/admin/system/tenants');
    expect(getLayerTarget('user-settings')).toBe('/settings/security');
  });

  it('returns to the last valid app-layer route from the SettingsShell back slot, else /dashboard', async () => {
    const user = userEvent.setup();
    resetLayerPaths();
    renderApp('/patients');

    await user.click(screen.getByRole('link', { name: 'Open personas settings' }));
    expect(await screen.findByText('persona list')).toBeInTheDocument();
    const backButtons = screen.getAllByRole('button', { name: 'Back' });
    expect(backButtons).toHaveLength(1);
    await user.click(backButtons[0]!);
    expect(await screen.findByText('patients page')).toBeInTheDocument();
    expect(getAppReturnTarget()).toBe('/patients');

    resetLayerPaths();
    recordLayerPath('/typo-does-not-exist');
    expect(getAppReturnTarget()).toBe('/dashboard');
  });

  it('validates recorded layer paths and rejects unknown, retired, encoded and unsafe targets', () => {
    resetLayerPaths();
    expect(isKnownAppPath('/patients/42')).toBe(true);
    expect(isKnownAppPath('/settings/general')).toBe(false);
    expect(isKnownAppPath('/typo-does-not-exist')).toBe(false);

    const rejected = [
      '//evil.example/x',
      'https://evil.example/x',
      'javascript:alert(1)',
      '/patients/42\\evil',
      '/patients/42\n',
      '/patients/../settings/general',
      '/patients/%2e%2e/settings',
      '/patients%2f42',
      '/patients%5c42',
      '/patients%00',
      '/patients%252f42',
      '/admin/audit',
      '/admin/anatomy-atlas',
      '/no-access',
      '/not-found',
      '/login',
      '/ux-matrix-route-not-found',
      '/typo-does-not-exist',
      '/settings/does-not-exist',
      `/${'a'.repeat(2050)}`,
    ];
    for (const bad of rejected) {
      recordLayerPath(bad);
      expect(getAppReturnTarget(), bad).toBe('/dashboard');
      expect(getLastNonFocusedPath(), bad).toBeNull();
    }

    recordLayerPath('/patients/42?tab=labs');
    recordNonFocusedPath('/no-access');
    expect(getLastNonFocusedPath()).toBe('/patients/42?tab=labs');
    recordNonFocusedPath('/patients/42/../evil');
    expect(getLastNonFocusedPath()).toBeNull();
    recordNonFocusedPath('/patients/99');
    expect(getLastNonFocusedPath()).toBe('/patients/99');
  });

  it('ignores cross-layer redirect stubs and clears the app target on unknown app 404 routes', () => {
    resetLayerPaths();
    recordLayerPath('/patients/42');
    recordLayerPath('/notifications/settings');
    expect(getAppReturnTarget()).toBe('/patients/42');
    expect(getLastNonFocusedPath()).toBe('/patients/42');

    resetLayerPaths();
    recordLayerPath('/notifications/settings');
    expect(getAppReturnTarget()).toBe('/dashboard');
    expect(getLastNonFocusedPath()).toBeNull();

    resetLayerPaths();
    recordLayerPath('/admin/system/tenants');
    recordLayerPath('/admin/system/taxonomy');
    expect(getLayerTarget('system-settings')).toBe('/admin/system/tenants');

    resetLayerPaths();
    recordLayerPath('/patients/42');
    recordLayerPath('/typo-does-not-exist');
    expect(getAppReturnTarget()).toBe('/dashboard');
    expect(getLastNonFocusedPath()).toBeNull();

    resetLayerPaths();
    recordLayerPath('/patients/42');
    recordLayerPath('/admin/audit?q=x');
    expect(getAppReturnTarget()).toBe('/patients/42');
    recordLayerPath('/no-access');
    expect(getAppReturnTarget()).toBe('/patients/42');
    recordLayerPath('/not-found');
    expect(getAppReturnTarget()).toBe('/patients/42');
  });

  it('tracks session/tenant/role boundaries, skipping initial mount and unknown-to-known hydration', () => {
    const tracker = createLayerBoundaryTracker();
    const base = {
      tenantId: null as string | null,
      role: null as string | null,
      claimsSwitched: null as boolean | null,
      accessTenantId: null as string | null,
      storeSwitched: false as boolean | null,
      scopedTenantId: null as string | null,
    };
    expect(tracker(base)).toBe(false);
    expect(tracker({ ...base, tenantId: 't1', role: 'ADMIN', accessTenantId: 't1' })).toBe(false);
    expect(tracker({ ...base, tenantId: 't1', role: 'MANAGER', accessTenantId: 't1' })).toBe(true);
    expect(tracker({ ...base, tenantId: 't1', role: 'MANAGER', accessTenantId: 't1', storeSwitched: true, scopedTenantId: 't2' })).toBe(true);
    expect(tracker({ ...base, tenantId: 't1', role: 'MANAGER', accessTenantId: 't1', storeSwitched: true, scopedTenantId: 't2' })).toBe(false);
    expect(tracker({ ...base, tenantId: 't1', role: 'MANAGER', accessTenantId: 't1', storeSwitched: false, scopedTenantId: null })).toBe(true);
    expect(tracker({ ...base, tenantId: null, role: 'MANAGER', accessTenantId: 't1', storeSwitched: false, scopedTenantId: null })).toBe(true);
  });
});
