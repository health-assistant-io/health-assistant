import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string, fallback?: string) => fallback ?? key }),
}));

import SettingsShell from './SettingsShell';
import { userSettingsNav } from '../../config/settingsNav';
import { useAccessStore } from '../../store/slices/accessSlice';
import { useAuthStore } from '../../store/slices/authSlice';

function setAccess(permissions: string[]) {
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

function renderShell() {
  return render(
    <MemoryRouter initialEntries={['/settings/general']}>
      <Routes>
        <Route element={<SettingsShell nav={userSettingsNav} />}>
          <Route path="/settings/general" element={<div>general</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe('SettingsShell focused scope label (UX-ADM-T-32)', () => {
  it('renders the phone/focused scope label from the header prop', () => {
    render(
      <MemoryRouter initialEntries={['/settings/general']}>
        <Routes>
          <Route
            element={<SettingsShell nav={userSettingsNav} header={{ icon: userSettingsNav[0].icon, titleKey: 'settings.user_header', titleFallback: 'My Settings' }} />}
          >
            <Route path="/settings/general" element={<div>general</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByTestId('settings-shell-scope')).toHaveTextContent('My Settings');
  });
});

describe('SettingsShell nav permission gate', () => {
  beforeEach(() => {
    useAuthStore.setState({
      user: {
        id: 'user-1',
        email: 'user@example.com',
        role: 'USER',
        tenant_id: 'tenant-1',
        settings: {},
      },
      claims: {
        valid: true,
        user_id: 'user-1',
        email: 'user@example.com',
        role: 'USER',
        tenant_id: 'tenant-1',
        auth_mode: 'password',
        switched: false,
        original_tenant_id: null,
      },
    } as never);
  });

  it('shows Export & Import to a user holding export:patient', () => {
    setAccess(['export:patient']);
    renderShell();

    expect(screen.getByText('Export & Import')).toBeInTheDocument();
  });

  it('hides Export & Import without the patient export permission', () => {
    setAccess([]);
    renderShell();

    expect(screen.queryByText('Export & Import')).not.toBeInTheDocument();
  });
});

describe('SettingsShell tenant/system nav filtering and sections', () => {
  it('shows MANAGER only the tenant settings subset they can access', async () => {
    useAuthStore.setState({
      user: {
        id: 'manager-1',
        email: 'manager@example.com',
        role: 'MANAGER',
        tenant_id: 'tenant-1',
        settings: {},
      },
      claims: {
        valid: true,
        user_id: 'manager-1',
        email: 'manager@example.com',
        role: 'MANAGER',
        tenant_id: 'tenant-1',
        auth_mode: 'password',
        switched: false,
        original_tenant_id: null,
      },
    } as never);
    useAccessStore.setState({
      permissions: new Set(['settings:read', 'persona:read']),
      roles: [],
      tenant: null,
      patientGrants: [],
      pendingGrants: [],
      isHydrated: true,
      hasError: false,
    });
    const { tenantSettingsNav } = await import('../../config/settingsNav');
    render(
      <MemoryRouter initialEntries={['/admin/tenant/settings']}>
        <Routes>
          <Route element={<SettingsShell nav={tenantSettingsNav} />}>
            <Route path="/admin/tenant/settings" element={<div>tenant general</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByText('tenant general')).toBeInTheDocument();
    expect(screen.getAllByText('General').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Tools')).toBeInTheDocument();
    expect(screen.queryByText('Users')).not.toBeInTheDocument();
    expect(screen.queryByText('Seed sources')).not.toBeInTheDocument();
    expect(screen.queryByText('API clients')).not.toBeInTheDocument();
    expect(screen.queryByText('Audit log')).not.toBeInTheDocument();
  });
});
