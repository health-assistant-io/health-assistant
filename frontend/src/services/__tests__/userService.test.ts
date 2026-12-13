import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

import api from '../../api/axios';
import {
  adminUsersBase,
  adminUsersScope,
  createUser,
  deleteUser,
  getCurrentUser,
  getUser,
  listUsers,
  updateUser,
} from '../userService';

vi.mock('../../api/axios', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
}));

const USER = {
  id: 'u1',
  email: 'u1@example.com',
  role: 'USER',
  tenant_id: 't1',
  settings: {},
} as const;

function setPath(path: string) {
  window.history.pushState({}, '', path);
}

describe('userService canonical family paths (plan 89-4b)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setPath('/admin/tenant/users');
    (api.get as any).mockResolvedValue({ data: USER });
    (api.post as any).mockResolvedValue({ data: USER });
    (api.put as any).mockResolvedValue({ data: USER });
    (api.delete as any).mockResolvedValue({ data: { message: 'ok' } });
  });

  afterEach(() => {
    setPath('/');
  });

  it('reads the current user from /me, not the deprecated /users/me alias', async () => {
    await getCurrentUser();
    expect(api.get).toHaveBeenCalledWith('/me');
  });

  it('derives the tenant admin base on a tenant page', async () => {
    setPath('/admin/tenant/users');
    expect(adminUsersScope()).toBe('tenant');
    expect(adminUsersBase()).toBe('/admin/users');

    await listUsers();
    await createUser({ email: 'new@example.com' });
    await getUser('u1');
    await updateUser('u1', { role: 'ADMIN' });
    await deleteUser('u1');

    expect(api.get).toHaveBeenNthCalledWith(1, '/admin/users');
    expect(api.post).toHaveBeenCalledWith('/admin/users', { email: 'new@example.com' });
    expect(api.get).toHaveBeenNthCalledWith(2, '/admin/users/u1');
    expect(api.put).toHaveBeenCalledWith('/admin/users/u1', { role: 'ADMIN' });
    expect(api.delete).toHaveBeenCalledWith('/admin/users/u1');
  });

  it('derives the system admin base on a system page (switched admin included)', async () => {
    setPath('/admin/system/users');
    expect(adminUsersScope()).toBe('system');
    expect(adminUsersBase()).toBe('/admin/system/users');

    await listUsers();
    await createUser({ email: 'new@example.com' });
    await getUser('u1');
    await updateUser('u1', { role: 'ADMIN' });
    await deleteUser('u1');

    expect(api.get).toHaveBeenNthCalledWith(1, '/admin/system/users');
    expect(api.post).toHaveBeenCalledWith('/admin/system/users', {
      email: 'new@example.com',
    });
    expect(api.get).toHaveBeenNthCalledWith(2, '/admin/system/users/u1');
    expect(api.put).toHaveBeenCalledWith('/admin/system/users/u1', { role: 'ADMIN' });
    expect(api.delete).toHaveBeenCalledWith('/admin/system/users/u1');
  });

  it('accepts an explicit scope for callers outside the router', async () => {
    setPath('/admin/tenant/users');
    await listUsers('system');
    expect(api.get).toHaveBeenCalledWith('/admin/system/users');
  });
});
