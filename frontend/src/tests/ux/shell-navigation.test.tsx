import React from 'react';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';

import i18n from '../../i18n';
import en from '../../locales/en.json';
import { PageHeader } from '../../components/ui/PageHeader';
import { SetupLayout } from '../../components/setup/SetupLayout';
import { useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useUIStore } from '../../store/slices/uiSlice';

const setupFx = vi.hoisted(() => ({
  getSetupChecklist: vi.fn(),
  setStepManualComplete: vi.fn(async () => undefined),
}));
const patientFx = vi.hoisted(() => ({
  getPatient: vi.fn(),
  updatePatient: vi.fn(async () => ({})),
  deletePatient: vi.fn(async () => ({ message: 'ok' })),
  listPatients: vi.fn(async () => ({ items: [], total: 0 })),
}));

vi.mock('../../services/setupService', () => ({
  getSetupChecklist: setupFx.getSetupChecklist,
  setStepManualComplete: setupFx.setStepManualComplete,
}));
vi.mock('../../services/patientService', () => ({
  getPatient: patientFx.getPatient,
  updatePatient: patientFx.updatePatient,
  deletePatient: patientFx.deletePatient,
  listPatients: patientFx.listPatients,
}));

vi.mock('../../components/layout/TenantSwitchBanner', () => ({ default: () => null }));
vi.mock('../../components/layout/DemoBanner', () => ({ default: () => null }));
vi.mock('../../components/layout/TraditionalChineseNotice', () => ({ default: () => null }));
vi.mock('../../components/layout/AIDrawer', () => ({ AIDrawer: () => null }));
vi.mock('../../components/setup/SetupWizardDrawer', () => ({ SetupWizardDrawer: () => null }));
vi.mock('../../components/ui/ConfirmationModal', () => ({ ConfirmationModal: () => null }));
vi.mock('../../components/ui/SearchLauncher', () => ({ SearchLauncher: () => null }));
vi.mock('../../components/ui/CreateMenu', () => ({ default: () => null }));
vi.mock('../../components/layout/SidebarFooter', () => ({ SidebarFooter: () => null }));
vi.mock('../../components/layout/Header', () => ({
  default: () => (
    <header>
      <button type="button" data-testid="drawer-opener">
        Open menu
      </button>
    </header>
  ),
}));

import Layout from '../../components/layout/Layout';
import Sidebar from '../../components/layout/Sidebar';
import RoleSetupWizard from '../../pages/Setup/RoleSetupWizard';
import PatientSetupWizard from '../../pages/Patients/PatientSetupWizard';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', '..');

function setViewport(width: number, height: number, opts: { reducedMotion?: boolean } = {}) {
  window.matchMedia = vi.fn((query: string) => {
    const q = query.replace(/\s+/g, '');
    let matches = false;
    if (q.includes('max-width:639px')) matches = width <= 639;
    else if (q.includes('max-width:1023px')) matches = width <= 1023;
    else if (q.includes('min-width:1024px')) matches = width >= 1024;
    else if (q.includes('max-height:720px')) matches = height <= 720;
    else if (q.includes('max-height:800px')) matches = height <= 800;
    else if (q.includes('max-width:360px')) matches = width <= 360;
    else if (q.includes('prefers-reduced-motion:reduce')) matches = Boolean(opts.reducedMotion);
    return {
      matches,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      onchange: null,
      dispatchEvent: vi.fn(),
    };
  }) as never;
}

function renderWithProviders(ui: React.ReactElement, route = '/') {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
    </I18nextProvider>,
  );
}

function seedSession(role = 'ADMIN', permissions: string[] = ['patient:read', 'settings:read', 'tenant:read', 'user:read']) {
  useAuthStore.setState({
    user: {
      id: 'u1',
      email: 'admin@example.test',
      role,
      tenant_id: 't1',
      settings: {},
    },
    claims: {
      valid: true,
      user_id: 'u1',
      email: 'admin@example.test',
      role,
      tenant_id: 't1',
      auth_mode: 'password',
      switched: false,
      original_tenant_id: null,
    },
  } as never);
  useAccessStore.setState({
    permissions: new Set(permissions),
    roles: [role],
    tenant: { id: 't1', name: 'Clinic', slug: 'clinic', is_active: true, settings: {} },
    patientGrants: [],
    pendingGrants: [],
    isHydrated: true,
    hasError: false,
  } as never);
  usePatientStore.setState({
    patients: [
      {
        id: 'p1',
        name: { given: ['Synthetic'], family: 'Demo' },
        gender: 'unknown',
        mrn: 'DEMO-0001',
        birth_date: '1990-01-01',
      },
    ],
    currentPatient: {
      id: 'p1',
      name: { given: ['Synthetic'], family: 'Demo' },
      gender: 'unknown',
      mrn: 'DEMO-0001',
      birth_date: '1990-01-01',
    },
  } as never);
}

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage('en');
  setViewport(1366, 768);
  seedSession();
  useUIStore.setState({
    sidebarOpen: false,
    sidebarCollapsed: false,
    aiDrawerOpen: false,
    pageHeaderConfig: null,
    pageSearchTerm: '',
    isSearchLauncherOpen: false,
    lastNonAiPath: '/',
    showConfirmation: vi.fn(),
    setupDrawerOpen: false,
    setupDrawerCollapsed: false,
    setupWizardActive: false,
    setupDrawerEntityType: null,
    setupDrawerEntityId: null,
  } as never);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('PageHeader responsive/focused title visibility (UX-SHELL-02 / UX-XC-11)', () => {
  it('renders a visible h1 on focused shells and responsive h1 on app routes without a second h1', () => {
    const { container, unmount } = renderWithProviders(<PageHeader title="Dashboard" />, '/dashboard');
    const h1 = container.querySelector('h1') as HTMLElement;
    expect(h1).not.toBeNull();
    expect(h1.textContent).toBe('Dashboard');
    expect(h1.classList.contains('sm:sr-only')).toBe(true);
    expect(h1.classList.contains('sr-only')).toBe(false);
    expect(h1.closest('[data-page-header-visibility]')?.getAttribute('data-page-header-visibility')).toBe('responsive');
    unmount();

    const focused = renderWithProviders(<PageHeader title="General" subtitle="Scope subtitle" />, '/settings/general');
    const focusedH1 = focused.container.querySelector('h1') as HTMLElement;
    expect(focusedH1).not.toBeNull();
    expect(focusedH1.textContent).toBe('General');
    expect(focusedH1.className).not.toContain('sr-only');
    expect(focused.container.querySelectorAll('h1')).toHaveLength(1);
    expect(focused.container.textContent).toContain('Scope subtitle');
    expect(focusedH1.closest('[data-page-header-visibility]')?.getAttribute('data-page-header-visibility')).toBe('focused');
  });

  it('negative fixture: a detector flags a display:none/sr-only-only phone title and duplicate h1', () => {
    function titleVisibilityViolations(root: ParentNode): string[] {
      const h1s = Array.from(root.querySelectorAll('h1'));
      const issues: string[] = [];
      if (h1s.length === 0) issues.push('missing h1');
      if (h1s.length > 1) issues.push(`multiple h1 (${h1s.length})`);
      const h1 = h1s[0];
      if (h1) {
        const cls = h1.getAttribute('class') ?? '';
        if (cls.split(/\s+/).includes('hidden') || cls.split(/\s+/).includes('sr-only')) {
          issues.push('title not visible on phone/focused');
        }
      }
      return issues;
    }
    const broken = document.createElement('div');
    broken.innerHTML = '<h1 class="sr-only">Hidden title</h1><h1>Two</h1>';
    expect(titleVisibilityViolations(broken)).toEqual(
      expect.arrayContaining(['multiple h1 (2)', 'title not visible on phone/focused']),
    );
    const good = document.createElement('div');
    good.innerHTML = '<h1 class="text-lg">Visible title</h1>';
    expect(titleVisibilityViolations(good)).toEqual([]);
  });
});

describe('Labeled mobile drawer via library PanelModal (UX-SHELL-13 partial)', () => {
  it('moves focus into the dialog, traps/restores focus, closes on Escape, locks scroll and inerts background', async () => {
    setViewport(390, 844);
    const user = userEvent.setup();
    renderWithProviders(
      <Routes>
        <Route element={<Layout />}>
          <Route path="/dashboard" element={<div>dashboard content</div>} />
        </Route>
      </Routes>,
      '/dashboard',
    );

    const opener = screen.getByTestId('drawer-opener');
    opener.focus();
    expect(opener).toHaveFocus();

    await act(async () => {
      useUIStore.setState({ sidebarOpen: true });
    });

    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog.getAttribute('aria-label')).toBe(en.nav.primary);
    expect(within(dialog).getByRole('navigation', { name: en.nav.primary })).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: en.common.close })).toBeInTheDocument();

    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    const bodyLockedWhileOpen =
      document.body.style.overflow === 'hidden' ||
      document.body.hasAttribute('data-scroll-locked') ||
      document.documentElement.hasAttribute('data-scroll-locked');
    expect(bodyLockedWhileOpen).toBe(true);
    // Background content outside the dialog is inert/aria-hidden while open.
    const dashboardContent = screen.getByText('dashboard content');
    expect(
      dashboardContent.closest('[aria-hidden="true"]') !== null ||
        dashboardContent.closest('[data-aria-hidden="true"]') !== null ||
        dashboardContent.closest('[inert]') !== null,
    ).toBe(true);

    // Escape closes the top layer only and restores focus to the opener.
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(useUIStore.getState().sidebarOpen).toBe(false);
    await waitFor(() => expect(opener).toHaveFocus());
    const bodyLockedAfterClose =
      document.body.style.overflow === 'hidden' ||
      document.body.hasAttribute('data-scroll-locked') ||
      document.documentElement.hasAttribute('data-scroll-locked');
    expect(bodyLockedAfterClose).toBe(false);
  });

  it('negative guard: no mobile Create FAB/button/sticky footer or mobile patient chip is added', () => {
    const header = readFileSync(join(SRC, 'components/layout/Header.tsx'), 'utf8');
    const layout = readFileSync(join(SRC, 'components/layout/Layout.tsx'), 'utf8');
    const sidebar = readFileSync(join(SRC, 'components/layout/Sidebar.tsx'), 'utf8');
    expect(header).not.toContain('CreateMenu');
    expect(layout).not.toContain('CreateMenu');
    expect(layout).not.toContain('useModalA11y');
    expect(header).not.toContain('patient-chip');
    expect(layout).not.toContain('mobile-create');
    // No sticky Create footer was added to the drawer.
    expect(sidebar).not.toContain('sticky bottom-0');
    // Drawer composes the library modal directly (no fork/wrapper/new dependency).
    expect(layout).toContain("import { PanelModal } from '@neuronection/assistant-ui'");
  });
});

describe('Sidebar 768px-height reachability and active item (UX-SHELL-14)', () => {
  it('uses compact rows and auto-scrolls the active item into view at 768px height', async () => {
    setViewport(1366, 768);
    const scrollSpy = vi.spyOn(Element.prototype, 'scrollIntoView');
    renderWithProviders(<Sidebar />, '/patients/p1');

    const nav = await screen.findByRole('navigation', { name: en.nav.primary });
    expect(nav).toHaveAttribute('data-as-compact', '');
    const active = nav.querySelector('[data-as-nav-item][aria-current="page"]') as HTMLElement;
    expect(active).not.toBeNull();
    expect(active.textContent).toContain(en.common.patient_overview);
    // Active group expanded, other groups collapsed.
    const expanded = nav.querySelectorAll('[data-as-nav-item][aria-expanded="true"]');
    expect(expanded.length).toBe(1);
    await waitFor(() => expect(scrollSpy).toHaveBeenCalled());
    expect(scrollSpy.mock.calls.some((call) => {
      const arg = call[0] as ScrollIntoViewOptions | undefined;
      return arg?.block === 'nearest';
    })).toBe(true);
  });

  it('negative fixture: active item outside the viewport is detected as below fold', () => {
    function activeBelowFold(activeTop: number, activeBottom: number, viewportHeight: number): boolean {
      return activeBottom > viewportHeight || activeTop < 0;
    }
    expect(activeBelowFold(700, 736, 768)).toBe(false);
    expect(activeBelowFold(820, 856, 768)).toBe(true);
  });
});

describe('Setup wizard responsive layout and single primary action (UX-SHELL-11/42/43)', () => {
  const steps = [
    {
      id: 's1',
      title_i18n_key: 'setup.steps.patient.birth_date',
      title: 'Date of birth',
      kind: 'derived' as const,
      completed: true,
      optional: false,
    },
    {
      id: 's2',
      title_i18n_key: 'setup.steps.patient.address',
      title: 'Address',
      kind: 'derived' as const,
      completed: false,
      optional: false,
    },
  ];

  it('SetupLayout shows compact one-line progress and hides the full vertical list below lg', () => {
    setViewport(390, 844);
    const { container } = renderWithProviders(
      <SetupLayout
        title="Patient setup"
        completion={0.5}
        steps={steps as never}
        activeStepId="s2"
        onSelectStep={vi.fn()}
        footer={<button type="button">Next</button>}
      >
        <p>Step body</p>
      </SetupLayout>,
      '/patients/p1/setup',
    );

    const compact = screen.getByTestId('setup-compact-progress');
    expect(compact.className).toContain('lg:hidden');
    expect(compact).toHaveAttribute('role', 'status');
    expect(compact).toHaveAttribute('aria-live', 'polite');
    expect(compact.textContent).toContain('Step 2 of 2');
    expect(compact.textContent).toContain('Address');

    const sidebar = screen.getByTestId('setup-sidebar');
    expect(sidebar.className).toContain('hidden');
    expect(sidebar.className).toContain('lg:block');
    const stepList = screen.getByTestId('setup-step-list');
    expect(sidebar).toContainElement(stepList);

    const footer = screen.getByTestId('setup-footer');
    expect(footer.className).toContain('flex-col');
    expect(footer.className).toContain('min-w-0');

    const panel = screen.getByTestId('setup-step-panel');
    expect(panel).toHaveAttribute('tabindex', '-1');
    expect(panel).toHaveFocus();
    expect(container.querySelector('main')).toBeNull();
  });

  it('RoleSetupWizard keeps one primary action, live status above actions and aria-labelled secondary controls', async () => {
    setupFx.getSetupChecklist.mockResolvedValue({
      role: 'ADMIN',
      steps: [
        {
          id: 'user.preferences_language',
          entity: null,
          title_i18n_key: 'setup.steps.user.preferences_language',
          kind: 'derived',
          completed: true,
          optional: false,
        },
        {
          id: 'user.linked_self_patient',
          entity: null,
          title_i18n_key: 'setup.steps.user.linked_self_patient',
          kind: 'derived',
          completed: true,
          optional: false,
        },
      ],
      completion: 1,
    });
    renderWithProviders(<RoleSetupWizard />, '/setup/wizard');

    expect(await screen.findByTestId('setup-compact-progress')).toBeInTheDocument();
    const status = screen.getByTestId('wizard-status');
    expect(status).toHaveAttribute('role', 'status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status.textContent).toContain(en.setup.all_complete);
    expect(screen.getAllByTestId('wizard-primary-action')).toHaveLength(1);
    expect(screen.getByRole('button', { name: en.setup.previous })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: en.setup.minimize })).toBeInTheDocument();
    const footer = screen.getByTestId('wizard-footer');
    expect(footer.className).toContain('min-w-0');
  });

  it('PatientSetupWizard keeps the same compact footer/status contract and hides the vertical list on phone', async () => {
    const user = userEvent.setup();
    patientFx.getPatient.mockResolvedValue({
      id: 'p1',
      name: { given: ['Synthetic'], family: 'Demo' },
      gender: 'unknown',
      birth_date: '1990-01-01',
      mrn: 'DEMO-0001',
    });
    setupFx.getSetupChecklist.mockResolvedValue({
      role: 'ADMIN',
      entity: 'patient',
      entity_id: 'p1',
      steps: [
        {
          id: 'patient.birth_date',
          entity: 'patient',
          title_i18n_key: 'setup.steps.patient.birth_date',
          kind: 'inline_form',
          completed: false,
          optional: false,
        },
        {
          id: 'patient.address',
          entity: 'patient',
          title_i18n_key: 'setup.steps.patient.address',
          kind: 'derived',
          completed: false,
          optional: false,
        },
      ],
      completion: 0,
    });
    renderWithProviders(
      <Routes>
        <Route path="/patients/:patientId/setup" element={<PatientSetupWizard />} />
      </Routes>,
      '/patients/p1/setup',
    );

    expect(await screen.findByTestId('setup-compact-progress')).toBeInTheDocument();
    expect(screen.getByTestId('setup-sidebar').className).toContain('hidden');
    expect(screen.getByTestId('wizard-status')).toHaveAttribute('role', 'status');
    expect(screen.getAllByTestId('wizard-primary-action')).toHaveLength(1);
    const primary = screen.getByTestId('wizard-primary-action');
    expect(primary).toHaveAttribute('data-primary-action', 'true');
    expect(primary.textContent).toContain(en.setup.save_and_continue);
    const saveAction = screen.getByTestId('section-save-action');
    expect(saveAction.className).not.toContain('bg-blue-600');
    expect(saveAction.className).not.toContain('bg-green-700');
    expect(document.querySelectorAll('[data-primary-action]')).toHaveLength(1);
    expect(screen.getByRole('button', { name: en.setup.minimize })).toBeInTheDocument();

    // Inline save & continue saves via the registered section handler and advances only after onSaved.
    await user.click(primary);
    await waitFor(() =>
      expect(patientFx.updatePatient).toHaveBeenCalledWith('p1', expect.objectContaining({
        birth_date: '1990-01-01',
        gender: 'unknown',
        mrn: 'DEMO-0001',
      })),
    );
    await waitFor(() =>
      expect(screen.getByTestId('setup-compact-progress').textContent).toContain('Address'),
    );
  });

  it('negative fixtures: footer overflow/full-list-above-action and multiple primary actions are detected', () => {
    function wizardIssues(el: Element): string[] {
      const issues: string[] = [];
      const primaries = el.querySelectorAll('[data-primary-action], [data-testid="wizard-primary-action"]');
      const filledSaveBars = Array.from(el.querySelectorAll('[data-testid="section-save-action"]'))
        .filter((save) => /\b(?:bg-blue-600|bg-green-700)\b/.test(save.className));
      if (primaries.length > 1 || filledSaveBars.length > 0) issues.push('multiple primary actions');
      const visibleList = Array.from(el.querySelectorAll('[data-testid="setup-step-list"]')).some(
        (node) => !(node.closest('[data-testid="setup-sidebar"]')?.className ?? '').includes('hidden'),
      );
      if (visibleList) issues.push('full vertical step list above action');
      return issues;
    }
    const broken = document.createElement('div');
    broken.innerHTML = `
      <div data-testid="setup-sidebar"><div data-testid="setup-step-list">steps</div></div>
      <button data-testid="wizard-primary-action" data-primary-action="true" class="bg-blue-600">Next</button>
      <button data-testid="section-save-action" class="bg-blue-600">Save</button>`;
    expect(wizardIssues(broken)).toEqual(
      expect.arrayContaining(['multiple primary actions', 'full vertical step list above action']),
    );
    const fixed = document.createElement('div');
    fixed.innerHTML = `
      <div data-testid="setup-sidebar" class="hidden lg:block"><div data-testid="setup-step-list">steps</div></div>
      <button data-testid="section-save-action" class="border bg-white">Save</button>
      <button data-testid="wizard-primary-action" data-primary-action="true" class="bg-blue-600">Save &amp; continue</button>`;
    expect(wizardIssues(fixed)).toEqual([]);
  });
});

describe('Layout shell regressions: route key, error boundary, scroll reset', () => {
  it('keeps ErrorBoundary/LoadingState and resets main scroll on route change', async () => {
    const user = userEvent.setup();
    const scrollTo = vi.fn();
    Object.defineProperty(HTMLElement.prototype, 'scrollTo', {
      configurable: true,
      value: scrollTo,
    });
    setViewport(1366, 768);
    renderWithProviders(
      <Routes>
        <Route element={<Layout />}>
          <Route
            path="/dashboard"
            element={
              <div>
                <span>dashboard route</span>
                <Link to="/other">go other</Link>
              </div>
            }
          />
          <Route path="/other" element={<div>other route</div>} />
        </Route>
      </Routes>,
      '/dashboard',
    );

    expect(screen.getByText('dashboard route')).toBeInTheDocument();
    expect(scrollTo).toHaveBeenCalled();
    scrollTo.mockClear();
    await user.click(screen.getByRole('link', { name: 'go other' }));
    expect(await screen.findByText('other route')).toBeInTheDocument();
    await waitFor(() => expect(scrollTo).toHaveBeenCalledWith({ top: 0 }));
  });
});

describe('W1 layer tokens and raw-z inventory', () => {
  const w1Files = [
    'components/layout/Layout.tsx',
    'components/layout/Header.tsx',
    'components/layout/Sidebar.tsx',
    'components/layout/TenantSwitcher.tsx',
    'components/ui/PageHeader.tsx',
    'components/ui/StickyToolbar.tsx',
    'components/patients/PatientSelect.tsx',
    'pages/Examinations/ExaminationDetail.tsx',
    'components/anatomy/AnatomySearchPopup.tsx',
  ];

  const rawZPattern = /(?<![\w-])z-(?:\d+|\[(?:-?\d+|.*?)\])(?![\w-])/g;

  function rawZClasses(source: string): string[] {
    return Array.from(source.matchAll(rawZPattern))
      .map((match) => match[0])
      .filter((cls) => cls !== 'z-[var(--ha-z-control)]'
        && cls !== 'z-[var(--ha-z-sticky)]'
        && cls !== 'z-[var(--ha-z-header)]'
        && cls !== 'z-[var(--ha-z-dropdown)]'
        && cls !== 'z-[var(--ha-z-overlay)]'
        && cls !== 'z-[var(--ha-z-sidebar)]'
        && cls !== 'z-[var(--ha-z-modal)]'
        && cls !== 'z-[var(--ha-z-popover)]'
        && cls !== 'z-[var(--ha-z-toast)]');
  }

  function parseThemeTokens(css: string): { light: Record<string, string>; dark: Record<string, string> } {
    const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '');
    const light: Record<string, string> = {};
    const dark: Record<string, string> = {};
    const blockRe = /([^{}]+)\{([^{}]*)\}/g;
    let m: RegExpExecArray | null;
    while ((m = blockRe.exec(stripped))) {
      const selector = m[1].trim();
      const target = selector === ':root' ? light : selector === '.dark' ? dark : null;
      if (!target) continue;
      for (const decl of m[2].matchAll(/--[a-z0-9-]+\s*:\s*[^;]+;/gi)) {
        const [name, value] = decl[0].split(':');
        target[name.trim()] = value.replace(';', '').trim();
      }
    }
    return { light, dark };
  }

  it('defines the --ha-z-* ladder identically in :root and .dark and keeps the computed order', () => {
    const css = readFileSync(join(SRC, 'theme.css'), 'utf8');
    const { light, dark } = parseThemeTokens(css);
    const expected: Record<string, number> = {
      '--ha-z-control': 50,
      '--ha-z-sticky': 450,
      '--ha-z-header': 500,
      '--ha-z-dropdown': 600,
      '--ha-z-overlay': 900,
      '--ha-z-sidebar': 950,
      '--ha-z-modal': 1000,
      '--ha-z-popover': 1050,
      '--ha-z-toast': 1200,
    };
    for (const [token, value] of Object.entries(expected)) {
      expect(light[token], `light ${token}`).toBe(String(value));
      expect(dark[token], `dark ${token}`).toBe(String(value));
    }
    const ordered = Object.entries(expected).sort((a, b) => a[1] - b[1]);
    const values = ordered.map(([, value]) => Number(light[Object.keys(expected).find((k) => expected[k] === value)!]));
    expect(values).toEqual([...values].sort((a, b) => a - b));
    expect(Number(light['--ha-z-control'])).toBeLessThan(Number(light['--ha-z-sticky']));
    expect(Number(light['--ha-z-sidebar'])).toBeLessThan(Number(light['--ha-z-modal']));
    expect(Number(light['--ha-z-modal'])).toBeLessThan(Number(light['--ha-z-popover']));
    expect(Number(light['--ha-z-popover'])).toBeLessThan(Number(light['--ha-z-toast']));
    // Negative fixture: reversing the ladder is caught.
    expect(Number(light['--ha-z-modal']) < Number(light['--ha-z-sidebar'])).toBe(false);
    const indexCss = readFileSync(join(SRC, 'index.css'), 'utf8');
    expect(indexCss).not.toContain('--ha-z-');
  });

  it('contains no raw numeric z literals in W1-owned files and keeps the exact token conversions', () => {
    for (const rel of w1Files) {
      const source = readFileSync(join(SRC, rel), 'utf8');
      expect(rawZClasses(source), `${rel} raw z literals`).toEqual([]);
    }
    expect(readFileSync(join(SRC, 'components/ui/StickyToolbar.tsx'), 'utf8'))
      .toContain('z-[var(--ha-z-sticky)]');
    expect(readFileSync(join(SRC, 'components/patients/PatientSelect.tsx'), 'utf8'))
      .toContain('z-[var(--ha-z-dropdown)]');
    expect(readFileSync(join(SRC, 'components/layout/TenantSwitcher.tsx'), 'utf8'))
      .toContain('z-[var(--ha-z-dropdown)]');
    expect(readFileSync(join(SRC, 'pages/Examinations/ExaminationDetail.tsx'), 'utf8'))
      .toContain('z-[var(--ha-z-dropdown)]');
    expect(readFileSync(join(SRC, 'components/anatomy/AnatomySearchPopup.tsx'), 'utf8'))
      .toContain('z-[var(--ha-z-dropdown)]');
    expect(readFileSync(join(SRC, 'components/layout/Sidebar.tsx'), 'utf8'))
      .toContain('z-[var(--ha-z-control)]');
    expect(readFileSync(join(SRC, 'components/layout/Header.tsx'), 'utf8'))
      .toContain('z-[var(--ha-z-header)]');
    expect(readFileSync(join(SRC, 'components/layout/Layout.tsx'), 'utf8'))
      .toContain('z-[var(--ha-z-sidebar)]');

    // Negative fixture: a raw numeric literal is detected.
    expect(rawZClasses('<div className="fixed z-900" />')).toEqual(['z-900']);
    expect(rawZClasses('<div className="z-[var(--ha-z-sidebar)]" />')).toEqual([]);
  });

  it('keeps theme.css declaration-only and free of new library --as-* / z token changes', () => {
    const css = readFileSync(join(SRC, 'theme.css'), 'utf8');
    const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '');
    expect(stripped).not.toContain('!important');
    const selectors = [...stripped.matchAll(/([^{}]+)\{/g)].map((m) => m[1].trim());
    for (const selector of selectors) {
      expect(selector === ':root' || selector === '.dark').toBe(true);
    }
    // W1 adds app-scoped --ha-z-* only; no new --as-* names beyond the pinned set.
    const allowedAs = new Set([
      '--as-tone-0', '--as-tone-50', '--as-tone-100', '--as-tone-200', '--as-tone-300',
      '--as-tone-500', '--as-tone-700', '--as-tone-900',
      '--as-accent', '--as-accent-strong', '--as-primary', '--as-primary-fg',
      '--as-primary-tint', '--as-primary-on-tint', '--as-secondary', '--as-secondary-fg',
      '--as-surface', '--as-surface-raised', '--as-border', '--as-fg', '--as-muted',
      '--as-muted-fg', '--as-success', '--as-success-fg', '--as-warning', '--as-warning-fg',
      '--as-danger', '--as-danger-fg', '--as-ai', '--as-ai-fg', '--as-focus-ring',
      '--as-overlay', '--as-radius', '--as-z-modal', '--as-z-popover',
    ]);
    for (const m of stripped.matchAll(/(--as-[a-z0-9-]+)\s*:/gi)) {
      expect(allowedAs.has(m[1]), `unexpected library token ${m[1]}`).toBe(true);
    }
  });
});
