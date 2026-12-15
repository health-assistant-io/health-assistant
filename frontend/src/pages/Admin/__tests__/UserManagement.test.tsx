import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

import api from '../../../api/axios';
import UserManagement from '../UserManagement';

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown) => (typeof opts === 'string' ? opts : key);
  return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

vi.mock('react-toastify', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

vi.mock('../../../api/axios', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}));

vi.mock('../../../store/slices/authSlice', () => ({
  useAuthStore: (
    selector: (state: { user: { id: string; role: string; tenant_id: string } }) => unknown,
  ) =>
    selector({
      user: { id: 'admin-1', role: 'SYSTEM_ADMIN', tenant_id: 'tenant-1' },
    }),
}));

vi.mock('../../../store/slices/uiSlice', () => {
  const state = {
    pageHeaderConfig: null,
    showConfirmation: vi.fn(),
    setPageHeaderConfig: vi.fn(),
  };
  const useUIStore = (selector: (value: typeof state) => unknown) => selector(state);
  useUIStore.getState = () => state;
  return { useUIStore };
});

vi.mock('../../../services/mfaService', () => ({
  setUserMfaEnforced: vi.fn(),
}));

function setPath(path: string) {
  window.history.pushState({}, '', path);
}

function renderPage(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path={path} element={<UserManagement />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('UserManagement canonical admin scope (plan 89-4b)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    (api.get as any).mockResolvedValue({ data: [] });
  });

  afterEach(() => {
    setPath('/');
  });

  it('lists users through the system admin path on the system page', async () => {
    setPath('/admin/system/users');
    renderPage('/admin/system/users');

    await waitFor(() =>
      expect(api.get).toHaveBeenCalledWith('/admin/system/users'),
    );
  });

  it('lists users through the tenant admin path on the tenant page', async () => {
    setPath('/admin/tenant/users');
    renderPage('/admin/tenant/users');

    await waitFor(() => expect(api.get).toHaveBeenCalledWith('/admin/users'));
  });
});
