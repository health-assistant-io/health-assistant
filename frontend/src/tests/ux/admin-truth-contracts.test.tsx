import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import userEvent from '@testing-library/user-event';

const apiGet = vi.fn();
vi.mock('../../api/axios', () => ({
  __esModule: true,
  default: { get: (...args: unknown[]) => apiGet(...args) },
  apiDetail: () => 'detail error',
}));

vi.mock('react-i18next', async () => {
  const en = (await import('../../locales/en.json')).default as Record<string, unknown>;
  const resolve = (key: string): string => {
    let cur: unknown = en;
    for (const part of key.split('.')) {
      if (typeof cur !== 'object' || cur === null) break;
      cur = (cur as Record<string, unknown>)[part];
    }
    return typeof cur === 'string' ? cur : key;
  };
  return {
    useTranslation: () => ({
      t: (key: string, options?: unknown) => {
        let out = resolve(key);
        if (options && typeof options === 'object') {
          for (const [name, value] of Object.entries(options as Record<string, unknown>)) {
            out = out.split(`{{${name}}}`).join(String(value));
          }
        }
        return out;
      },
      i18n: { language: 'en' },
    }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

const { getUserMock, updateUserMock, listPatientsMock, listDoctorsMock } = vi.hoisted(() => ({
  getUserMock: vi.fn(),
  updateUserMock: vi.fn(),
  listPatientsMock: vi.fn(),
  listDoctorsMock: vi.fn(),
}));

vi.mock('../../services/userService', () => ({
  getUser: (...args: unknown[]) => getUserMock(...args),
  updateUser: (...args: unknown[]) => updateUserMock(...args),
}));
vi.mock('../../services/patientService', () => ({
  listPatients: (...args: unknown[]) => listPatientsMock(...args),
  updatePatient: vi.fn(),
}));
vi.mock('../../services/doctorService', () => ({
  listDoctors: (...args: unknown[]) => listDoctorsMock(...args),
  updateDoctor: vi.fn(),
}));
vi.mock('../../services/tenantService', () => ({
  getTenant: vi.fn().mockResolvedValue({ id: 't1', name: 'Tenant One' }),
}));
vi.mock('react-toastify', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { getAICosts, getAIPrices } from '../../api/aiConfig';
import { useAccessStore } from '../../store/slices/accessSlice';
import UserDetail from '../../pages/Admin/UserDetail';

function setRoles(roles: string[]) {
  useAccessStore.setState({
    permissions: new Set(['persona:read', 'persona:write', 'user:role_assign']),
    roles,
    tenant: null,
    patientGrants: [],
    pendingGrants: [],
    isHydrated: true,
    hasError: false,
  });
}

describe('admin truth contracts', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiGet.mockResolvedValue({ data: {} });
    listPatientsMock.mockResolvedValue({ items: [] });
    listDoctorsMock.mockResolvedValue([]);
    getUserMock.mockResolvedValue({
      id: 'u1',
      email: 'target@example.com',
      role: 'USER',
      tenant_id: 't1',
      is_active: false,
      settings: {},
    });
    updateUserMock.mockResolvedValue({
      id: 'u1',
      email: 'target@example.com',
      role: 'ADMIN',
      tenant_id: 't1',
      is_active: false,
      settings: {},
    });
  });

  it('requests global cost data with scope=global and no tenant_id', async () => {
    await getAIPrices(undefined, 'global');
    expect(apiGet).toHaveBeenCalledWith('/ai/prices', { params: { scope: 'global' } });
    await getAICosts(30, 't1', 'global');
    expect(apiGet).toHaveBeenCalledWith('/ai/usage/costs', {
      params: { window_days: 30, scope: 'global' },
    });
  });

  it('hides SYSTEM_ADMIN from a tenant admin role picker and shows real account status', async () => {
    setRoles(['ADMIN']);
    const user = userEvent.setup();
    render(
      <MemoryRouter initialEntries={['/admin/tenant/users/u1']}>
        <Routes>
          <Route path="/admin/tenant/users/:userId" element={<UserDetail />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(
      await screen.findByRole('heading', { level: 2, name: 'target@example.com' }),
    ).toBeInTheDocument();
    expect(screen.getByText('Inactive')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Edit' }));
    expect(screen.queryByText('System Owner')).not.toBeInTheDocument();
    expect(screen.getByText('Administrator')).toBeInTheDocument();
  });

  it('requires typed email confirmation before granting SYSTEM_ADMIN', async () => {
    setRoles(['SYSTEM_ADMIN']);
    const user = userEvent.setup();
    render(
      <MemoryRouter initialEntries={['/admin/system/users/u1']}>
        <Routes>
          <Route path="/admin/system/users/:userId" element={<UserDetail />} />
        </Routes>
      </MemoryRouter>,
    );
    await screen.findByRole('heading', { level: 2, name: 'target@example.com' });
    await user.click(screen.getByRole('button', { name: 'Edit' }));
    await user.click(screen.getByRole('button', { name: /System Owner/ }));
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    const confirm = screen.getByLabelText(/Type target@example.com to confirm/);
    await user.type(confirm, 'target@example.com');
    expect(save).not.toBeDisabled();
  });

  it('shows an inline error instead of swallowing a failed save', async () => {
    setRoles(['ADMIN']);
    updateUserMock.mockRejectedValueOnce(new Error('nope'));
    const user = userEvent.setup();
    render(
      <MemoryRouter initialEntries={['/admin/tenant/users/u1']}>
        <Routes>
          <Route path="/admin/tenant/users/:userId" element={<UserDetail />} />
        </Routes>
      </MemoryRouter>,
    );
    await screen.findByRole('heading', { level: 2, name: 'target@example.com' });
    await user.click(screen.getByRole('button', { name: 'Edit' }));
    await user.click(screen.getByRole('button', { name: /Administrator/ }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('detail error'));
  });
});
