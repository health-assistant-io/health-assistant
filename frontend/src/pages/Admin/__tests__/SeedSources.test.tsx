import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { toast } from 'react-toastify';
import { useAccessStore } from '../../../store/slices/accessSlice';
import { useUIStore } from '../../../store/slices/uiSlice';

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown) => {
    if (typeof opts === 'string') return opts;
    if (opts && typeof opts === 'object' && 'defaultValue' in (opts as object)) {
      return String((opts as { defaultValue: string }).defaultValue).replace(
        /\{\{(\w+)\}\}/g,
        (_m, name: string) => String((opts as Record<string, unknown>)[name] ?? `{{${name}}}`),
      );
    }
    return key;
  };
  return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

vi.mock('react-toastify', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock('../../../services/seedService', () => ({
  downloadSeedsZip: vi.fn(async () => undefined),
}));

vi.mock('../../../api/axios', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));

import api from '../../../api/axios';

import SeedSources from '../SeedSources';
import {
  approveSeedVersion,
  adoptSeedUpdates,
  checkSeedSourceUpdates,
  installDefaultCatalog,
  listSeedSources,
  pinSeedSource,
  planSeedVersion,
  retireSeedSource,
  revokeSeedVersion,
  syncSeedSource,
  type InstallDefaultPreview,
  type SeedPlanDoc,
  type SeedSource,
  type SeedSourceVersion,
  type SeedUpdateCheck,
} from '../../../services/seedSourcesService';

vi.mock('../../../services/seedSourcesService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../services/seedSourcesService')>();
  return {
    ...actual,
    listSeedSources: vi.fn(),
    syncSeedSource: vi.fn(),
    checkSeedSourceUpdates: vi.fn(),
    pinSeedSource: vi.fn(),
    retireSeedSource: vi.fn(),
    revokeSeedVersion: vi.fn(),
    approveSeedVersion: vi.fn(),
    adoptSeedUpdates: vi.fn(),
    planSeedVersion: vi.fn(),
    installDefaultCatalog: vi.fn(),
  };
});

const mocked = {
  listSeedSources: vi.mocked(listSeedSources),
  syncSeedSource: vi.mocked(syncSeedSource),
  checkSeedSourceUpdates: vi.mocked(checkSeedSourceUpdates),
  pinSeedSource: vi.mocked(pinSeedSource),
  retireSeedSource: vi.mocked(retireSeedSource),
  revokeSeedVersion: vi.mocked(revokeSeedVersion),
  approveSeedVersion: vi.mocked(approveSeedVersion),
  adoptSeedUpdates: vi.mocked(adoptSeedUpdates),
  planSeedVersion: vi.mocked(planSeedVersion),
  installDefaultCatalog: vi.mocked(installDefaultCatalog),
};

function sourceRow(overrides: Partial<SeedSource> = {}): SeedSource {
  return {
    id: 'src-1',
    tenant_id: null,
    kind: 'git',
    uri: 'https://github.com/org/catalog-packs.git',
    ref_spec: 'v1.0.0',
    subpath: 'packs/core',
    priority: 100,
    scope: 'system',
    enabled: true,
    retired: false,
    operator_import: false,
    auth_secret_ref: 'github-read',
    current_version_id: 'ver-1',
    last_check_at: '2026-11-09T10:00:00Z',
    last_error: null,
    created_at: '2026-11-09T09:00:00Z',
    updated_at: '2026-11-09T10:00:00Z',
    versions: [
      {
        id: 'ver-1',
        source_id: 'src-1',
        digest: 'a'.repeat(64),
        commit_sha: 'abc1234',
        etag: null,
        status: 'pending',
        reason: null,
        approved_by: null,
        approved_at: null,
        contract_version: '1.0',
        created_at: '2026-11-09T10:00:00Z',
        updated_at: '2026-11-09T10:00:00Z',
        pack_id: 'acme-catalog',
        pack_version: '1.2.0',
        pack_scope: 'system',
        pack_priority: 100,
        pack_files: 12,
        is_current: false,
        latest_run: null,
      },
    ],
    ...overrides,
  };
}

function versionRow(id: string, overrides: Partial<SeedSourceVersion> = {}): SeedSourceVersion {
  return {
    id,
    source_id: 'src-1',
    digest: 'b'.repeat(64),
    commit_sha: null,
    etag: null,
    status: 'pending',
    reason: null,
    approved_by: null,
    approved_at: null,
    contract_version: '1.0',
    created_at: '2026-11-09T10:00:00Z',
    updated_at: '2026-11-09T10:00:00Z',
    pack_id: 'acme-catalog',
    pack_version: '1.2.0',
    pack_scope: 'system',
    pack_priority: 100,
    pack_files: 12,
    is_current: false,
    latest_run: null,
    ...overrides,
  };
}

function planDoc(): SeedPlanDoc {
  return {
    pack: { id: 'acme-catalog', version: '1.2.0', digest: 'a'.repeat(64), scope: 'system', priority: 100 },
    source: { id: 'src-1', kind: 'git' },
    stages: {
      medications: [
        {
          stage: 'medications',
          entity_type: 'medication',
          seed_key: 'medication:aspirin',
          entity_id: null,
          action: 'skip',
          content_hash: 'h1',
          update_available: true,
          conflict: { reason: 'user_modified_freeze' },
          warnings: [],
        },
        {
          stage: 'medications',
          entity_type: 'medication',
          seed_key: 'medication:new-med',
          entity_id: null,
          action: 'create',
          content_hash: 'h2',
          update_available: false,
          conflict: null,
          warnings: [],
        },
      ],
    },
    retire: [],
    warnings: ['homoglyph warning'],
    errors: [],
    summary: { create: 1, update: 0, noop: 0, skip: 1, conflict: 0, retire: 0, warnings: 1, errors: 0 },
  };
}

function installPreview(): InstallDefaultPreview {
  const version = versionRow('ver-default', {
    source_id: 'src-default',
    status: 'pending',
    digest: 'd'.repeat(64),
    pack_id: 'default-catalog',
    pack_version: '1.0.0',
  });
  const source = sourceRow({
    id: 'src-default',
    kind: 'default',
    uri: 'app://default/seed-bundle',
    ref_spec: null,
    subpath: null,
    priority: 0,
    current_version_id: null,
    versions: [version],
  });
  return { status: 'preview', sync: { status: 'registered' }, version, source, plan: planDoc() };
}

/** Fire the confirmation the page parked in the ui store (the global
 * ConfirmationModal is the one that would call onConfirm in the app). */
async function confirmPendingDialog(): Promise<void> {
  const modal = useUIStore.getState().confirmationModal;
  expect(modal).not.toBeNull();
  await modal?.onConfirm();
  useUIStore.getState().hideConfirmation();
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.post).mockResolvedValue({ data: {} } as never);
  useUIStore.setState({ confirmationModal: null });
  useAccessStore.setState({
    permissions: new Set(['seed_source:read', 'seed_source:manage', 'seed_source:approve']),
    roles: ['SYSTEM_ADMIN'],
    tenant: { id: 't1', name: 'Clinic' },
    patientGrants: [],
    pendingGrants: [],
    isHydrated: true,
    hasError: false,
  });
  mocked.listSeedSources.mockResolvedValue([sourceRow()]);
});

describe('SeedSources', () => {
  it('renders the sources table with kind, version, digest, priority and scope', async () => {
    render(<SeedSources scope="system" />);
    expect(await screen.findByText(/acme-catalog/)).toBeInTheDocument();
    expect(screen.getByText(/1\.2\.0/)).toBeInTheDocument();
    expect(screen.getByText('aaaaaaaaaa…')).toBeInTheDocument();
    expect(screen.getByText('system')).toBeInTheDocument();
    expect(screen.getByText('100')).toBeInTheDocument();
    expect(screen.getByText('https://github.com/org/catalog-packs.git')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Download seed pack' }),
    ).toBeInTheDocument();
  });

  it('shows the operator-import badge with the declared licence', async () => {
    mocked.listSeedSources.mockResolvedValue([
      sourceRow({
        operator_import: true,
        versions: [
          versionRow('ver-op', {
            pack_license: 'Proprietary — Acme Health',
          }),
        ],
      }),
    ]);
    render(<SeedSources scope="system" />);

    expect(await screen.findByText('Operator import')).toBeInTheDocument();
    expect(screen.getByText(/Proprietary — Acme Health/)).toBeInTheDocument();
  });

  it('gates the seed pack download to system admins (the export route is SYSTEM-scoped)', async () => {
    useAccessStore.setState({
      roles: ['ADMIN'],
      permissions: new Set(['seed_source:read', 'seed_source:manage', 'seed_source:approve']),
    });
    render(<SeedSources scope="tenant" />);
    expect(await screen.findByText('https://github.com/org/catalog-packs.git')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Download seed pack' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Add source' })).toBeInTheDocument();
  });

  it('hides the seed pack download without system admin even on the system scope', async () => {
    useAccessStore.setState({
      roles: ['ADMIN'],
      permissions: new Set(['seed_source:read']),
    });
    render(<SeedSources scope="system" />);
    expect(await screen.findByText('https://github.com/org/catalog-packs.git')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Download seed pack' })).not.toBeInTheDocument();
  });

  it('surfaces last_error on the row', async () => {
    mocked.listSeedSources.mockResolvedValue([
      sourceRow({ last_error: 'DIGEST_DRIFT: upstream moved' }),
    ]);
    render(<SeedSources scope="system" />);
    expect(await screen.findByText(/DIGEST_DRIFT/)).toBeInTheDocument();
  });

  it('shows the empty state when no sources exist', async () => {
    mocked.listSeedSources.mockResolvedValue([]);
    render(<SeedSources scope="tenant" />);
    expect(await screen.findByText('No tenant overlay sources yet.')).toBeInTheDocument();
  });

  it('syncs a source from the row action', async () => {
    const user = userEvent.setup();
    mocked.syncSeedSource.mockResolvedValue({ status: 'registered' });
    render(<SeedSources scope="system" />);
    await user.click(await screen.findByRole('button', { name: 'Sync now' }));
    await waitFor(() => expect(mocked.syncSeedSource).toHaveBeenCalledWith('src-1'));
    await waitFor(() => expect(mocked.listSeedSources).toHaveBeenCalledTimes(2));
  });

  it('checks discovery and pins a newer tag/digest from the Sources page', async () => {
    const user = userEvent.setup();
    const check: SeedUpdateCheck = {
      source_id: 'src-1',
      uri: 'https://github.com/org/catalog-packs.git',
      current_ref: 'v2026.11.01',
      current_version: '2026.11.01',
      current_digest: 'a'.repeat(64),
      baseline: null,
      behind_baseline: true,
      behind_baseline_reason: 'newer_version',
      digest_drift: false,
      candidates: [
        {
          tag: 'v2026.12.03',
          commit: 'c'.repeat(40),
          version: '2026.12.03',
          pack_id: 'acme-catalog',
          pack_path: 'packs/org/catalog',
          digest: 'd'.repeat(64),
          published_digest: `sha256:${'d'.repeat(64)}`,
          role: 'catalog',
          same_version: false,
          digest_changed: true,
        },
      ],
      errors: [],
      truncated: false,
    };
    mocked.checkSeedSourceUpdates.mockResolvedValue(check);
    const pinnedSource = sourceRow({
      ref_spec: 'v2026.12.03',
      versions: [versionRow('ver-new')],
    });
    mocked.pinSeedSource.mockResolvedValue({
      source: pinnedSource,
      sync: { status: 'registered' },
      version: versionRow('ver-new'),
      digest: 'd'.repeat(64),
      commit: 'c'.repeat(40),
    });
    mocked.planSeedVersion.mockResolvedValue(planDoc());
    mocked.listSeedSources.mockResolvedValueOnce([sourceRow()]).mockResolvedValue([pinnedSource]);

    render(<SeedSources scope="system" />);
    await user.click(await screen.findByRole('button', { name: 'Check for updates' }));

    expect(await screen.findByText('v2026.12.03')).toBeInTheDocument();
    expect(screen.getByText('acme-catalog v2026.12.03')).toBeInTheDocument();
    expect(screen.getByText('dddddddddd…')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Use this version' }));

    await waitFor(() =>
      expect(mocked.pinSeedSource).toHaveBeenCalledWith('src-1', {
        ref: 'v2026.12.03',
        digest: 'd'.repeat(64),
        pack_id: 'acme-catalog',
      }),
    );
    // Pin opens the plan preview for the freshly registered pending version.
    expect(await screen.findByText('medication:aspirin')).toBeInTheDocument();
    expect(mocked.planSeedVersion).toHaveBeenCalledWith('ver-new');
  });

  it('shows a refused pin error inside the open updates modal', async () => {
    const user = userEvent.setup();
    mocked.checkSeedSourceUpdates.mockResolvedValue({
      source_id: 'src-1',
      uri: 'https://github.com/org/catalog-packs.git',
      current_ref: null,
      current_version: null,
      current_digest: null,
      baseline: null,
      behind_baseline: false,
      behind_baseline_reason: null,
      digest_drift: false,
      candidates: [
        {
          tag: 'v2026.12.03',
          commit: 'c'.repeat(40),
          version: '2026.12.03',
          pack_id: 'acme-catalog',
          pack_path: 'packs/org/catalog',
          digest: 'd'.repeat(64),
          published_digest: `sha256:${'d'.repeat(64)}`,
          role: 'catalog',
          same_version: false,
          digest_changed: false,
        },
      ],
      errors: [],
      truncated: false,
    });
    mocked.pinSeedSource.mockRejectedValue({
      response: { data: { detail: { code: 'DIGEST_DRIFT', message: 'upstream moved' } } },
    });
    render(<SeedSources scope="system" />);
    await user.click(await screen.findByRole('button', { name: 'Check for updates' }));
    expect(await screen.findByText('v2026.12.03')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Use this version' }));
    expect(await screen.findAllByText(/DIGEST_DRIFT: upstream moved/)).toHaveLength(2);
  });


  it('opens the plan preview for a pending version and approves it', async () => {
    const user = userEvent.setup();
    mocked.planSeedVersion.mockResolvedValue(planDoc());
    mocked.approveSeedVersion.mockResolvedValue({} as never);
    render(<SeedSources scope="system" />);
    await user.click(await screen.findByRole('button', { name: 'Review' }));
    expect(await screen.findByText('medication:aspirin')).toBeInTheDocument();
    expect(
      screen.getByText('Update available — your edit is kept until you adopt'),
    ).toBeInTheDocument();
    expect(screen.getByText('homoglyph warning')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(mocked.approveSeedVersion).toHaveBeenCalledWith('ver-1'));
  });

  it('reviews and approves the new pending version while an approved one is current', async () => {
    const user = userEvent.setup();
    const approved = versionRow('ver-approved', {
      status: 'approved',
      is_current: true,
      created_at: '2026-11-08T10:00:00Z',
      approved_by: 'admin-1',
      approved_at: '2026-11-08T11:00:00Z',
      latest_run: {
        run_id: 'run-1',
        mode: 'apply',
        status: 'ok',
        started_at: '2026-11-08T11:05:00Z',
        stats: { create: 3, update: 0, noop: 9, skip: 0, conflict: 0, retire: 0 },
      },
    });
    const pending = versionRow('ver-pending', {
      digest: 'c'.repeat(64),
      pack_version: '1.3.0',
      created_at: '2026-11-09T12:00:00Z',
    });
    mocked.listSeedSources.mockResolvedValue([
      sourceRow({ current_version_id: 'ver-approved', versions: [pending, approved] }),
    ]);
    mocked.planSeedVersion.mockResolvedValue(planDoc());
    mocked.approveSeedVersion.mockResolvedValue({} as never);

    render(<SeedSources scope="system" />);
    const review = await screen.findByRole('button', { name: 'Review' });
    expect(review).toBeInTheDocument();
    await user.click(review);
    expect(await screen.findByText('medication:aspirin')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(mocked.approveSeedVersion).toHaveBeenCalledWith('ver-pending'));
    expect(mocked.approveSeedVersion).not.toHaveBeenCalledWith('ver-approved');
  });

  it('keeps Plan / apply and Revoke on the applied version while a pending one waits', async () => {
    const user = userEvent.setup();
    const approved = versionRow('ver-approved', {
      status: 'approved',
      is_current: true,
      created_at: '2026-11-08T10:00:00Z',
    });
    const pending = versionRow('ver-pending', {
      digest: 'c'.repeat(64),
      pack_version: '1.3.0',
      created_at: '2026-11-09T12:00:00Z',
    });
    mocked.listSeedSources.mockResolvedValue([
      sourceRow({ current_version_id: 'ver-approved', versions: [pending, approved] }),
    ]);
    mocked.planSeedVersion.mockResolvedValue(planDoc());

    render(<SeedSources scope="system" />);
    await screen.findByRole('button', { name: 'Review' });
    const planApply = screen.getByRole('button', { name: 'Plan / apply' });
    await user.click(planApply);
    expect(await screen.findByText('medication:aspirin')).toBeInTheDocument();
    // The applied version is what the modal planned, not the pending one.
    expect(mocked.planSeedVersion).toHaveBeenCalledWith('ver-approved');
  });

  it('adopts update-available rows from the plan preview', async () => {
    const user = userEvent.setup();
    mocked.planSeedVersion.mockResolvedValue(planDoc());
    mocked.adoptSeedUpdates.mockResolvedValue({ cleared: 1 });
    render(<SeedSources scope="system" />);
    await user.click(await screen.findByRole('button', { name: 'Review' }));
    await user.click(await screen.findByRole('button', { name: 'Adopt updates' }));
    await waitFor(() => expect(mocked.adoptSeedUpdates).toHaveBeenCalledWith('src-1'));
  });

  it('revokes the current version through the confirm dialog', async () => {
    const user = userEvent.setup();
    const row = sourceRow();
    row.versions[0].status = 'approved';
    row.versions[0].is_current = true;
    row.versions[0].latest_run = {
      run_id: 'run-1',
      mode: 'apply',
      status: 'ok',
      started_at: '2026-11-09T10:05:00Z',
      stats: { create: 3, update: 0, noop: 9, skip: 0, conflict: 0, retire: 0 },
    };
    mocked.listSeedSources.mockResolvedValue([row]);
    mocked.revokeSeedVersion.mockResolvedValue({});

    render(<SeedSources scope="system" />);
    await user.click(await screen.findByRole('button', { name: 'Revoke' }));
    await confirmPendingDialog();
    await waitFor(() => expect(mocked.revokeSeedVersion).toHaveBeenCalledWith('ver-1'));
  });

  it('retires a source through the confirm dialog', async () => {
    const user = userEvent.setup();
    mocked.retireSeedSource.mockResolvedValue({ retired: 2, kept: 1 });
    render(<SeedSources scope="system" />);
    await user.click(await screen.findByRole('button', { name: 'Retire' }));
    await confirmPendingDialog();
    await waitFor(() => expect(mocked.retireSeedSource).toHaveBeenCalledWith('src-1'));
  });

  it('renders the synthetic default tile with Available, notices and Install — no null-id actions', async () => {
    const user = userEvent.setup();
    const tile = {
      ...sourceRow(),
      id: null as unknown as string,
      kind: 'default' as const,
      uri: 'app://default/seed-bundle',
      ref_spec: null,
      subpath: null,
      priority: 0,
      enabled: false,
      current_version_id: null,
      versions: [],
      synthetic: true,
      available: true,
      snapshot: false,
      installable: true,
      install_endpoint: '/api/v1/admin/seed-sources/install-default',
      pack_id: 'default-catalog',
      pack_version: '1.0.0',
      digest: 'd'.repeat(64),
      notices: [{ path: 'NOTICE.md' }],
      update_available: null,
    };
    mocked.listSeedSources.mockResolvedValue([tile]);
    mocked.installDefaultCatalog.mockResolvedValue(installPreview());
    mocked.planSeedVersion.mockResolvedValue(planDoc());

    render(<SeedSources scope="system" />);

    expect(await screen.findByText('default-catalog v1.0.0')).toBeInTheDocument();
    expect(screen.getAllByText('Available')).toHaveLength(1);
    expect(screen.getByText('NOTICE.md')).toBeInTheDocument();
    expect(screen.getByText('dddddddddd…')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sync now' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retire' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'History' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Install default catalog' }));
    await waitFor(() =>
      expect(mocked.installDefaultCatalog).toHaveBeenCalledWith({ apply: false }),
    );
    expect(await screen.findByText('medication:aspirin')).toBeInTheDocument();
    expect(mocked.installDefaultCatalog).not.toHaveBeenCalledWith(
      expect.objectContaining({ apply: true }),
    );
    for (const call of vi.mocked(api.post).mock.calls) {
      expect(String(call[0])).not.toContain('/null/');
    }
  });

  it('renders a published snapshot tile as Available and hides Install', async () => {
    const tile = {
      ...sourceRow(),
      id: null as unknown as string,
      kind: 'default' as const,
      uri: 'https://github.com/health-assistant-io/health-assistant-seeds',
      ref_spec: 'v2026.12.04.3',
      subpath: 'packs/neuronection/health-core-catalog',
      priority: 0,
      enabled: false,
      current_version_id: null,
      versions: [],
      synthetic: true,
      available: true,
      snapshot: true,
      provisional: false,
      installable: false,
      install_endpoint: null,
      pack_id: 'health-core-catalog',
      pack_version: '1.0.2',
      digest: 'd'.repeat(64),
      notices: [],
      update_available: null,
    };
    mocked.listSeedSources.mockResolvedValue([tile]);

    render(<SeedSources scope="system" />);

    expect((await screen.findAllByText('Available')).length).toBe(1);
    expect(screen.queryByText('Provisional — not yet published')).not.toBeInTheDocument();
    expect(screen.getByText('health-core-catalog v1.0.2')).toBeInTheDocument();
    expect(
      screen.getByText('https://github.com/health-assistant-io/health-assistant-seeds'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('v2026.12.04.3 · packs/neuronection/health-core-catalog'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Install default catalog' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText('Discovery only — not installable in this build.'),
    ).toBeInTheDocument();
  });

  it('shows a retired source as Retired with only History — no Enable or Retire', async () => {
    mocked.listSeedSources.mockResolvedValue([
      sourceRow({ enabled: false, retired: true }),
    ]);
    render(<SeedSources scope="system" />);

    expect(await screen.findByText('Retired')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'History' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Enable' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Disable' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retire' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sync now' })).not.toBeInTheDocument();
  });

  it('offers the default catalog update and only applies it on click', async () => {
    const user = userEvent.setup();
    const installed = sourceRow({
      id: 'src-default',
      kind: 'default',
      uri: 'app://default/seed-bundle',
      enabled: true,
      current_version_id: 'ver-installed',
      versions: [
        versionRow('ver-installed', {
          source_id: 'src-default',
          status: 'approved',
          is_current: true,
          pack_version: '1.0.0',
          digest: 'a'.repeat(64),
        }),
      ],
      update_available: { from: '1.0.0', to: '1.1.0', digest: 'e'.repeat(64) },
    });
    mocked.listSeedSources.mockResolvedValue([installed]);
    mocked.installDefaultCatalog.mockResolvedValue(installPreview());
    mocked.planSeedVersion.mockResolvedValue(planDoc());

    render(<SeedSources scope="system" />);

    expect(await screen.findByText('Default catalog update available')).toBeInTheDocument();
    expect(screen.getByText(/Version 1\.0\.0 → 1\.1\.0/)).toBeInTheDocument();
    expect(mocked.installDefaultCatalog).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Update' }));
    await waitFor(() =>
      expect(mocked.installDefaultCatalog).toHaveBeenCalledWith({ apply: false }),
    );
    expect(await screen.findByText('medication:aspirin')).toBeInTheDocument();
  });

  it('prepares the default catalog for review instead of claiming an install', async () => {
    const user = userEvent.setup();
    const tile = {
      ...sourceRow(),
      id: null as unknown as string,
      kind: 'default' as const,
      uri: 'app://default/seed-bundle',
      priority: 0,
      enabled: false,
      current_version_id: null,
      versions: [],
      synthetic: true,
      available: true,
      installable: true,
      install_endpoint: '/api/v1/admin/seed-sources/install-default',
      pack_id: 'default-catalog',
      pack_version: '1.0.0',
      digest: 'd'.repeat(64),
      notices: [],
      update_available: null,
    };
    mocked.listSeedSources.mockResolvedValue([tile]);
    mocked.installDefaultCatalog.mockResolvedValue(installPreview());
    mocked.planSeedVersion.mockResolvedValue(planDoc());

    render(<SeedSources scope="system" />);
    await user.click(await screen.findByRole('button', { name: 'Install default catalog' }));

    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(
        'Default catalog prepared for review — nothing installed yet.',
      ),
    );
    expect(toast.success).not.toHaveBeenCalledWith('Default catalog installed and applied.');
  });

  it('hides management actions without seed_source:manage', async () => {
    useAccessStore.setState({ permissions: new Set(['seed_source:read']) });
    render(<SeedSources scope="system" />);
    expect(await screen.findByText('https://github.com/org/catalog-packs.git')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sync now' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add source' })).not.toBeInTheDocument();
  });
});
