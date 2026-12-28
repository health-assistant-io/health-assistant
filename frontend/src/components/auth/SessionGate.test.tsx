import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '../../i18n';
import en from '../../locales/en.json';

vi.mock('../ui/CreateMenu', () => ({ default: () => null }));
vi.mock('../layout/SidebarFooter', () => ({ SidebarFooter: () => null }));

// The gate boots through the auth store, which hits the network via
// validateSession — stub it per-test (same pattern as authSlice.test.ts).
vi.mock('../../utils/auth', () => ({
  validateSession: vi.fn(),
  clearAuthData: vi.fn(async () => undefined),
  clearSessionState: vi.fn(async () => undefined),
}));

// The login node probes /auth/setup-status and demo-login through the
// shared axios instance; the gate listens for UNAUTHENTICATED_EVENT.
vi.mock('../../api/axios', () => {
  const api = {
    get: vi.fn(),
    post: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
  };
  return {
    default: api,
    UNAUTHENTICATED_EVENT: 'nx:unauthenticated',
    csrfToken: () => null,
    refreshSession: vi.fn(async () => false),
    consumeSessionEndReason: vi.fn(() => null),
    sessionEndReasonOf: vi.fn(() => null),
    storeSessionEndReason: vi.fn(),
  };
});

import { validateSession } from '../../utils/auth';
import { default as api } from '../../api/axios';
import { useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useUIStore } from '../../store/slices/uiSlice';
import Sidebar from '../layout/Sidebar';
import { LayerSwitcher } from '../layout/LayerSwitcher';

import { BOOT_TIMEOUT_MS, SessionGate } from './SessionGate';

/** §10 claim shape the store's initialize() expects from a live session. */
const CLAIMS = {
  valid: true,
  user_id: 'u1',
  email: 'user@local',
  role: 'ADMIN',
  tenant_id: 't1',
  auth_mode: 'password',
  switched: false,
  original_tenant_id: null,
};

function renderGate() {
  return render(
    <MemoryRouter>
      <SessionGate>
        <div data-testid="app" />
      </SessionGate>
    </MemoryRouter>,
  );
}

describe('SessionGate (shared AuthGate wiring, plan 16 closeout)', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    localStorage.clear();
    await i18n.changeLanguage('en');
    useAccessStore.getState().clear();
    useAuthStore.setState({
      user: null,
      claims: null,
      isAuthenticated: false,
      isDemoMode: false,
      isLoading: true,
    });
    // Default: an initialized, non-demo instance.
    vi.mocked(api.get).mockResolvedValue({
      data: { initialized: true, demo_mode: false },
    });
  });

  it('renders children once the boot flow establishes a session', async () => {
    vi.mocked(validateSession).mockResolvedValue(CLAIMS);

    renderGate();

    await waitFor(() => expect(screen.getByTestId('app')).toBeInTheDocument());
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().claims?.user_id).toBe('u1');
  });

  it('lands on the login surface when the cookie session is dead', async () => {
    vi.mocked(validateSession).mockResolvedValue(null);

    renderGate();

    await waitFor(() =>
      expect(document.querySelector('input#email')).toBeInTheDocument(),
    );
    expect(screen.queryByTestId('app')).not.toBeInTheDocument();
  });

  it('composes the first-run setup wizard inside the login node', async () => {
    vi.mocked(validateSession).mockResolvedValue(null);
    vi.mocked(api.get).mockResolvedValue({
      data: { initialized: false, setup_token_required: false, token_mode: 'disabled' },
    });

    renderGate();

    // The setup form — not the login form — and no authenticated app.
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /create admin account/i })).toBeInTheDocument(),
    );
    // Setup-only field; the login form has no tenant-name input.
    expect(document.querySelector('input#tenant_name')).not.toBeNull();
    expect(screen.queryByTestId('app')).not.toBeInTheDocument();
  });

  it('auto-signs-in in demo mode and re-boots the gate into the app', async () => {
    // Boot 1 finds no session; every later boot/claim-sync sees the demo
    // session demo-login minted.
    vi.mocked(validateSession)
      .mockResolvedValueOnce(null)
      .mockResolvedValue({ ...CLAIMS, auth_mode: 'demo', role: 'USER' });
    vi.mocked(api.get).mockResolvedValue({ data: { demo_mode: true } });
    vi.mocked(api.post).mockResolvedValue({ status: 200 }); // demo-login OK

    renderGate();

    // The successful demo-login bumps resetKey → boot 2 sees the session.
    await waitFor(() => expect(screen.getByTestId('app')).toBeInTheDocument());
    expect(api.post).toHaveBeenCalledWith('/auth/demo-login');
    expect(vi.mocked(validateSession).mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(useAuthStore.getState().isDemoMode).toBe(true);
  });

  it('re-runs the boot flow when a mid-session 401 dispatches the unauthenticated event', async () => {
    vi.mocked(validateSession).mockResolvedValue(CLAIMS);

    renderGate();
    await waitFor(() => expect(screen.getByTestId('app')).toBeInTheDocument());

    vi.mocked(validateSession).mockResolvedValue(null);
    window.dispatchEvent(new Event('nx:unauthenticated'));

    await waitFor(() =>
      expect(document.querySelector('input#email')).toBeInTheDocument(),
    );
    expect(screen.queryByTestId('app')).not.toBeInTheDocument();
    expect(vi.mocked(validateSession).mock.calls.length).toBeGreaterThanOrEqual(2);
  });
});

describe('SessionGate bounded boot and error/retry state (W2 UX-SHELL-22)', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockResolvedValue({
      data: {
        initialized: true,
        demo_mode: false,
        permissions: ['settings:read'],
        roles: ['ADMIN'],
        tenant: { id: 't1', name: 'Clinic' },
        patient_grants: [],
        pending_grants: [],
      },
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('exports the 15s whole-boot timeout seam', () => {
    expect(BOOT_TIMEOUT_MS).toBe(15_000);
  });

  it('renders the generic localized error with focused heading, Retry and Sign out when validate hangs (not login, not app)', async () => {
    vi.useFakeTimers();
    vi.mocked(validateSession).mockImplementation(() => new Promise(() => {}));
    renderGate();

    expect(screen.queryByTestId('app')).not.toBeInTheDocument();
    expect(document.querySelector('input#email')).toBeNull();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(BOOT_TIMEOUT_MS);
    });

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(en.auth.boot_error_title);
    expect(alert).toHaveTextContent(en.auth.boot_error_body);
    expect(screen.getByRole('heading', { level: 1 })).toHaveFocus();
    expect(screen.getByRole('button', { name: en.common.retry })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: en.common.logout })).toBeInTheDocument();
    expect(screen.queryByTestId('app')).not.toBeInTheDocument();
    expect(document.querySelector('input#email')).toBeNull();
  });

  it('renders the error state when /me/access hangs past the timeout instead of entering the app', async () => {
    vi.useFakeTimers();
    vi.mocked(validateSession).mockResolvedValue(CLAIMS);
    vi.mocked(api.get).mockImplementation((url: string) =>
      url === '/me/access' ? new Promise(() => {}) : Promise.resolve({ data: {} }),
    );
    renderGate();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(BOOT_TIMEOUT_MS);
    });

    expect(screen.getByRole('alert')).toHaveTextContent(en.auth.boot_error_title);
    expect(screen.queryByTestId('app')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1 })).not.toBeNull();
  });

  it('shows generic copy on hydrate rejection (sentinel error never rendered) and Retry recovers', async () => {
    vi.mocked(validateSession).mockResolvedValue(CLAIMS);
    vi.mocked(api.get).mockImplementation((url: string) =>
      url === '/me/access'
        ? Promise.reject(new Error('SENTINEL_INTERNAL_500 https://internal.invalid/secret'))
        : Promise.resolve({ data: {} }),
    );
    renderGate();

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(en.auth.boot_error_title);
    expect(alert.textContent).not.toContain('SENTINEL');
    expect(alert.textContent).not.toContain('500');
    expect(alert.textContent).not.toContain('internal.invalid');
    expect(screen.queryByTestId('app')).not.toBeInTheDocument();

    vi.mocked(api.get).mockResolvedValue({
      data: {
        permissions: ['settings:read'],
        roles: ['ADMIN'],
        tenant: { id: 't1', name: 'Clinic' },
        patient_grants: [],
        pending_grants: [],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: en.common.retry }));

    await waitFor(() => expect(screen.getByTestId('app')).toBeInTheDocument());
    expect(vi.mocked(validateSession).mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('Retry after a hung validate bumps generation and recovers; the late old resolution cannot authenticate or override', async () => {
    vi.useFakeTimers();
    let resolveHung: ((value: typeof CLAIMS | null) => void) | null = null;
    vi.mocked(validateSession).mockImplementationOnce(
      () => new Promise((resolve) => { resolveHung = resolve; }),
    );
    renderGate();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(BOOT_TIMEOUT_MS);
    });
    expect(screen.getByRole('alert')).toBeInTheDocument();

    vi.mocked(validateSession).mockResolvedValueOnce(CLAIMS);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: en.common.retry }));
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId('app')).toBeInTheDocument();

    await act(async () => {
      resolveHung?.(null);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId('app')).toBeInTheDocument();
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().claims?.user_id).toBe('u1');
  });

  it('the error screen Sign out action uses the existing logout()', async () => {
    const logoutSpy = vi.fn(async () => undefined);
    useAuthStore.setState({ logout: logoutSpy } as never);
    vi.useFakeTimers();
    vi.mocked(validateSession).mockImplementation(() => new Promise(() => {}));
    renderGate();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(BOOT_TIMEOUT_MS);
    });
    expect(screen.getByRole('alert')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: en.common.logout }));
    expect(logoutSpy).toHaveBeenCalledTimes(1);
  });

  it('withholds the shell until the deterministic role + permission hydrate resolves, then never changes nav on late profile load', async () => {
    vi.mocked(validateSession).mockResolvedValue(CLAIMS);
    let resolveAccess: ((value: { data: unknown }) => void) | null = null;
    vi.mocked(api.get).mockImplementation((url: string) => {
      if (url === '/me/access') {
        return new Promise((resolve) => { resolveAccess = resolve; }) as never;
      }
      return Promise.resolve({ data: {} }) as never;
    });
    useUIStore.setState({ sidebarOpen: false, sidebarCollapsed: false, pageHeaderConfig: null } as never);
    usePatientStore.setState({ patients: [], currentPatient: null } as never);

    render(
      <MemoryRouter initialEntries={['/patients']}>
        <SessionGate>
          <div data-testid="shell">
            <LayerSwitcher />
            <Sidebar />
          </div>
        </SessionGate>
      </MemoryRouter>,
    );

    await waitFor(() => expect(vi.mocked(api.get)).toHaveBeenCalled());
    expect(screen.queryByTestId('shell')).not.toBeInTheDocument();
    expect(screen.queryByTestId('sidebar-skeleton')).not.toBeInTheDocument();
    expect(screen.queryByTestId('layer-switcher-pending')).not.toBeInTheDocument();

    await act(async () => {
      resolveAccess?.({
        data: {
          permissions: ['patient:read', 'clinical:read', 'settings:read'],
          roles: ['ADMIN'],
          tenant: { id: 't1', name: 'Clinic' },
          patient_grants: [],
          pending_grants: [],
        },
      });
    });

    await waitFor(() => expect(screen.getByTestId('shell')).toBeInTheDocument());
    const nav = screen.getByRole('navigation', { name: en.nav.primary });
    expect(within(nav).getByText(en.common.care_directory)).toBeInTheDocument();
    const layerNav = screen.getByRole('navigation', { name: en.nav.layer_switcher });
    expect(within(layerNav).getByRole('button', { name: en.settings.tenant_title })).toBeInTheDocument();
    expect(within(layerNav).queryByRole('button', { name: en.settings.system_title })).not.toBeInTheDocument();
    const navBefore = nav.textContent;
    const layerButtonsBefore = within(layerNav).getAllByRole('button').length;

    await act(async () => {
      useAuthStore.setState({
        user: {
          id: 'u1',
          email: 'user@example.test',
          role: 'USER',
          tenant_id: 't1',
          settings: {},
        },
      } as never);
    });
    expect(screen.getByRole('navigation', { name: en.nav.primary }).textContent).toBe(navBefore);
    expect(within(screen.getByRole('navigation', { name: en.nav.layer_switcher })).getAllByRole('button').length).toBe(layerButtonsBefore);
  });
});
