import { describe, it, expect, vi, beforeEach } from 'vitest';

// validateSession hits the network — stub it per-test.
vi.mock('../../utils/auth', () => ({
  validateSession: vi.fn(),
  clearAuthData: vi.fn(async () => undefined),
  clearSessionState: vi.fn(async () => undefined),
}));

// The access mirror (ADR 0054) — observe hydrate/clear wiring, not HTTP.
// One stable mock instance: authSlice calls `useAccessStore.getState()`,
// so the assertions must see the very same vi.fn objects.
const { accessMocks } = vi.hoisted(() => ({
  accessMocks: {
    hydrate: vi.fn(async () => undefined),
    clear: vi.fn(),
  },
}));
vi.mock('./accessSlice', () => ({
  useAccessStore: { getState: () => accessMocks },
}));

// The cookie-mode axios instance (logout POST + CSRF interceptor).
vi.mock('../../api/axios', () => ({
  default: {
    get: vi.fn(async () => ({ data: {} })),
    post: vi.fn(async () => ({ status: 200 })),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
  },
}));

import { validateSession, clearSessionState } from '../../utils/auth';
import { normalizeSessionRole, selectSessionRole, useAuthStore } from './authSlice';
import { getLayerTarget, recordLayerPath, resetLayerPaths } from '../../config/focusedNav';
import api from '../../api/axios';

describe('authSlice (§10 cookie mode, plan 16 H3)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetLayerPaths();
    useAuthStore.setState({
      user: null,
      claims: null,
      isAuthenticated: false,
      isDemoMode: false,
      isLoading: true,
    });
  });

  it('login() authenticates WITHOUT writing tokens to localStorage', async () => {
    vi.mocked(validateSession).mockResolvedValue({
      valid: true,
      user_id: 'u1',
      email: 'demo@local',
      role: 'ADMIN',
      tenant_id: 't1',
      auth_mode: 'password',
      switched: false,
      original_tenant_id: null,
    });

    useAuthStore.getState().login();
    expect(useAuthStore.getState().isAuthenticated).toBe(true);

    // The claims re-sync triggered by login() is async — flush it.
    await vi.waitFor(() => {
      expect(useAuthStore.getState().claims?.user_id).toBe('u1');
    });

    // §10: identity-auth forbids token storage in Web Storage for browser
    // clients — nothing may appear under any token key.
    expect(localStorage.getItem('accessToken')).toBeNull();
    expect(localStorage.getItem('refreshToken')).toBeNull();
    expect(Object.keys(localStorage).length).toBe(0);
  });

  it('initialize() marks the session from server-verified claims (demo mode)', async () => {
    vi.mocked(validateSession).mockResolvedValue({
      valid: true,
      user_id: 'demo-user',
      auth_mode: 'demo',
      role: 'USER',
      tenant_id: 't-demo',
      switched: false,
      original_tenant_id: null,
    });

    await useAuthStore.getState().initialize();

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(true);
    expect(state.isDemoMode).toBe(true);
    expect(state.isLoading).toBe(false);
    expect(state.claims?.auth_mode).toBe('demo');
    expect(Object.keys(localStorage).length).toBe(0);
  });

  it('initialize() clears auth state when the cookie session is dead', async () => {
    vi.mocked(validateSession).mockResolvedValue(null);

    await useAuthStore.getState().initialize();

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(false);
    expect(state.isDemoMode).toBe(false);
    expect(state.isLoading).toBe(false);
    expect(state.claims).toBeNull();
    // The permission mirror dies with the session (ADR 0054).
    expect(accessMocks.clear).toHaveBeenCalled();
  });

  it('initialize() hydrates the access mirror for a live session', async () => {
    vi.mocked(validateSession).mockResolvedValue({
      valid: true,
      user_id: 'u1',
      role: 'ADMIN',
      tenant_id: 't1',
      auth_mode: 'password',
      switched: false,
      original_tenant_id: null,
    });

    await useAuthStore.getState().initialize();

    expect(accessMocks.hydrate).toHaveBeenCalled();
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
  });

  it('login() hydrates the fresh session permission set', async () => {
    vi.mocked(validateSession).mockResolvedValue({
      valid: true,
      user_id: 'u2',
      role: 'USER',
      tenant_id: 't1',
      auth_mode: 'password',
      switched: false,
      original_tenant_id: null,
    });

    useAuthStore.getState().login();

    // The re-sync (and the hydrate with it) is async — flush it.
    await vi.waitFor(() => {
      expect(accessMocks.hydrate).toHaveBeenCalled();
    });
  });

  it('resetSession() clears the access mirror without a server call', () => {
    useAuthStore.getState().resetSession();
    expect(accessMocks.clear).toHaveBeenCalled();
  });

  it('logout() clears the access mirror', async () => {
    vi.mocked(api.post).mockResolvedValue({ status: 200 });
    // jsdom cannot navigate — replace location so the post-logout redirect
    // (a store contract since plan 16) stays silent in the test run. Only
    // this test in the file touches it; vitest re-creates jsdom per file.
    Object.defineProperty(window, 'location', {
      configurable: true,
      writable: true,
      value: { href: '/dashboard' },
    });
    await useAuthStore.getState().logout();
    expect(api.post).toHaveBeenCalledWith('/auth/logout');
    expect(accessMocks.clear).toHaveBeenCalled();
  });
});

const LIVE_CLAIMS = {
  valid: true,
  user_id: 'u1',
  email: 'user@local',
  role: 'ADMIN',
  tenant_id: 't1',
  auth_mode: 'password',
  switched: false,
  original_tenant_id: null,
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => { resolve = res; });
  return { promise, resolve };
}

describe('authSlice session role and boot generation (W2 UX-SHELL-22)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetLayerPaths();
    useAuthStore.setState({
      user: null,
      claims: null,
      isAuthenticated: false,
      isDemoMode: false,
      isLoading: true,
    });
  });

  it('normalizes the verified claims role to known roles else null', () => {
    expect(normalizeSessionRole('SYSTEM_ADMIN')).toBe('SYSTEM_ADMIN');
    expect(normalizeSessionRole('ADMIN')).toBe('ADMIN');
    expect(normalizeSessionRole('MANAGER')).toBe('MANAGER');
    expect(normalizeSessionRole('USER')).toBe('USER');
    expect(normalizeSessionRole('SUPERUSER')).toBeNull();
    expect(normalizeSessionRole(undefined)).toBeNull();
    expect(normalizeSessionRole(null)).toBeNull();
    expect(selectSessionRole({ claims: { ...LIVE_CLAIMS, role: 'MANAGER' } })).toBe('MANAGER');
    expect(selectSessionRole({ claims: { ...LIVE_CLAIMS, role: 'ROOT' } })).toBeNull();
    expect(selectSessionRole({ claims: null })).toBeNull();
  });

  it('awaits the bounded access hydrate before initialize() resolves', async () => {
    vi.mocked(validateSession).mockResolvedValue(LIVE_CLAIMS);
    const hydrated = deferred<undefined>();
    accessMocks.hydrate.mockImplementationOnce(() => hydrated.promise);

    let resolved = false;
    const init = useAuthStore.getState().initialize().then(() => { resolved = true; });
    await vi.waitFor(() => expect(accessMocks.hydrate).toHaveBeenCalled());
    expect(useAuthStore.getState().claims?.user_id).toBe('u1');
    expect(resolved).toBe(false);
    hydrated.resolve(undefined);
    await init;
    expect(resolved).toBe(true);
  });

  it('a stale late null validate after a retried session success cannot clear claims/permissions or queued offline data', async () => {
    const stale = deferred<typeof LIVE_CLAIMS | null>();
    vi.mocked(validateSession)
      .mockImplementationOnce(() => stale.promise)
      .mockResolvedValueOnce(LIVE_CLAIMS);
    localStorage.setItem('ha-offline-draft-fixture', JSON.stringify({ draft: 'keep-me' }));

    const staleInit = useAuthStore.getState().initialize();
    expect(validateSession).toHaveBeenCalledTimes(1);
    const retryInit = useAuthStore.getState().initialize();
    await retryInit;
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().claims?.user_id).toBe('u1');
    accessMocks.clear.mockClear();
    vi.mocked(clearSessionState).mockClear();

    stale.resolve(null);
    await staleInit;

    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().claims?.user_id).toBe('u1');
    expect(accessMocks.clear).not.toHaveBeenCalled();
    expect(clearSessionState).not.toHaveBeenCalled();
    expect(localStorage.getItem('ha-offline-draft-fixture')).toBe(JSON.stringify({ draft: 'keep-me' }));
  });

  it('a stale late success after resetSession cannot authenticate or overwrite the cleared session', async () => {
    const stale = deferred<typeof LIVE_CLAIMS>();
    vi.mocked(validateSession).mockImplementationOnce(() => stale.promise);
    const staleInit = useAuthStore.getState().initialize();
    expect(validateSession).toHaveBeenCalledTimes(1);

    await useAuthStore.getState().resetSession();
    expect(useAuthStore.getState().isAuthenticated).toBe(false);

    stale.resolve(LIVE_CLAIMS);
    await staleInit;
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(useAuthStore.getState().claims).toBeNull();
    expect(useAuthStore.getState().isDemoMode).toBe(false);
    expect(accessMocks.hydrate).not.toHaveBeenCalled();
  });

  it('login() bumps the boot generation so a stale initialize cannot overwrite fresh claims', async () => {
    const stale = deferred<typeof LIVE_CLAIMS>();
    vi.mocked(validateSession)
      .mockImplementationOnce(() => stale.promise)
      .mockResolvedValueOnce({ ...LIVE_CLAIMS, user_id: 'fresh' });
    const staleInit = useAuthStore.getState().initialize();
    expect(validateSession).toHaveBeenCalledTimes(1);

    useAuthStore.getState().login();
    await vi.waitFor(() => expect(useAuthStore.getState().claims?.user_id).toBe('fresh'));

    stale.resolve({ ...LIVE_CLAIMS, user_id: 'stale' });
    await staleInit;
    expect(useAuthStore.getState().claims?.user_id).toBe('fresh');
  });

  it('serializes dead-session cleanup so a retry waits and keeps its new session and permissions', async () => {
    const cleanup = deferred<void>();
    vi.mocked(clearSessionState).mockImplementationOnce(async () => {
      await cleanup.promise;
      accessMocks.clear();
      localStorage.removeItem('ha-offline-draft-fixture');
    });
    localStorage.setItem('ha-offline-draft-fixture', 'old-session');
    vi.mocked(validateSession)
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce({ ...LIVE_CLAIMS, user_id: 'retry-user', role: 'MANAGER' });

    const staleInit = useAuthStore.getState().initialize();
    await vi.waitFor(() => expect(clearSessionState).toHaveBeenCalledTimes(1));
    const retryInit = useAuthStore.getState().initialize();
    await Promise.resolve();
    expect(validateSession).toHaveBeenCalledTimes(1);

    cleanup.resolve();
    await staleInit;
    await retryInit;

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(true);
    expect(state.claims?.user_id).toBe('retry-user');
    expect(state.claims?.role).toBe('MANAGER');
    expect(accessMocks.hydrate).toHaveBeenCalled();
    expect(validateSession).toHaveBeenCalledTimes(2);
    expect(clearSessionState).toHaveBeenCalledTimes(1);
    const clearOrder = vi.mocked(accessMocks.clear).mock.invocationCallOrder[0];
    const hydrateOrder = vi.mocked(accessMocks.hydrate).mock.invocationCallOrder[0];
    expect(clearOrder).toBeLessThan(hydrateOrder);
  });

  it('resets layer memory on initialize (valid/dead), resetSession, logout and login boundaries', async () => {
    vi.mocked(api.post).mockResolvedValue({ status: 200 });
    Object.defineProperty(window, 'location', {
      configurable: true,
      writable: true,
      value: { href: '/dashboard' },
    });

    recordLayerPath('/patients/42');
    vi.mocked(validateSession).mockResolvedValueOnce(LIVE_CLAIMS);
    await useAuthStore.getState().initialize();
    expect(getLayerTarget('app')).toBe('/dashboard');

    recordLayerPath('/patients/42');
    vi.mocked(validateSession).mockResolvedValueOnce(null);
    await useAuthStore.getState().initialize();
    expect(getLayerTarget('app')).toBe('/dashboard');

    recordLayerPath('/patients/42');
    await useAuthStore.getState().resetSession();
    expect(getLayerTarget('app')).toBe('/dashboard');

    recordLayerPath('/patients/42');
    await useAuthStore.getState().logout();
    expect(getLayerTarget('app')).toBe('/dashboard');

    recordLayerPath('/patients/42');
    vi.mocked(validateSession).mockResolvedValueOnce(LIVE_CLAIMS);
    useAuthStore.getState().login();
    expect(getLayerTarget('app')).toBe('/dashboard');
    await vi.waitFor(() => expect(useAuthStore.getState().claims?.user_id).toBe('u1'));
  });
});
