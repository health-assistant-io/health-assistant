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
    });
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
