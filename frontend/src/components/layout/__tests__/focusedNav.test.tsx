import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';

import '../../../i18n';
import {
  isAdminDashboardPath,
  isFocusedChromePath,
  isFocusedSettingsPath,
  resetLastNonFocusedPath,
} from '../../../config/focusedNav';
import { systemSettingsHeader, systemSettingsNav, userSettingsHeader, userSettingsNav } from '../../../config/settingsNav';
import SettingsShell from '../../settings/SettingsShell';
import { useAccessStore } from '../../../store/slices/accessSlice';
import { useAuthStore } from '../../../store/slices/authSlice';

vi.mock('../Header', () => ({
  default: ({
    focused,
    back,
  }: {
    focused?: boolean;
    back?: { label: string; onClick: () => void };
  }) => (
    <header data-testid="app-header" data-focused={String(Boolean(focused))}>
      {back ? (
        <nav aria-label={back.label}>
          <button type="button" onClick={back.onClick}>
            {back.label}
          </button>
        </nav>
      ) : null}
    </header>
  ),
}));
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
  });
  useAccessStore.setState({
    permissions: new Set(permissions),
    roles: [],
    tenant: null,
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
              </div>
            }
          />
          <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
            <Route path="/settings/personas" element={<div>persona list</div>} />
            <Route path="/settings/general" element={<div>general settings</div>} />
          </Route>
          <Route path="/admin/system/tenants" element={<div>admin dashboard</div>} />
          <Route
            element={<SettingsShell nav={systemSettingsNav} header={systemSettingsHeader} />}
          >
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
    setSession(['persona:read', 'persona:write', 'settings:read', 'tenant:read']);
  });

  it('classifies settings and out-of-shell admin dashboard routes', () => {
    expect(isFocusedSettingsPath('/settings')).toBe(true);
    expect(isFocusedSettingsPath('/settings/personas/p1')).toBe(true);
    expect(isFocusedSettingsPath('/profile')).toBe(true);
    expect(isFocusedSettingsPath('/admin/system/personas')).toBe(true);
    expect(isFocusedSettingsPath('/admin/tenant/settings')).toBe(true);
    expect(isAdminDashboardPath('/admin/system/tenants')).toBe(true);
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
    const navs = screen.getAllByRole('navigation');
    expect(navs).toHaveLength(1);
    expect(screen.getByTestId('app-header')).toHaveAttribute('data-focused', 'true');

    await waitFor(() =>
      expect(
        document.activeElement?.getAttribute('aria-current'),
      ).toBe('page'),
    );

    await user.click(screen.getByRole('button', { name: 'Back to app' }));
    expect(await screen.findByText('patients page')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument();
  });

  it('gives out-of-shell admin dashboards one focused admin nav and Back to admin home', async () => {
    const user = userEvent.setup();
    renderApp('/admin/system/tenants');

    expect(await screen.findByText('admin dashboard')).toBeInTheDocument();
    expect(
      screen.queryByRole('navigation', { name: 'Main navigation' }),
    ).not.toBeInTheDocument();
    const adminNav = screen.getByRole('navigation', { name: 'Back to admin home' });
    await user.click(within(adminNav).getByRole('button', { name: 'Back to admin home' }));

    expect(await screen.findByText('system settings')).toBeInTheDocument();
    expect(screen.getAllByRole('navigation')).toHaveLength(1);
    expect(screen.getByTestId('settings-nav')).toBeInTheDocument();
  });
});
