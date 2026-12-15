import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { toast } from 'react-toastify';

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

vi.mock('../../../../services/seedSourcesService', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('../../../../services/seedSourcesService')>();
  return {
    ...actual,
    listSeedSources: vi.fn(),
    getCatalogStatus: vi.fn(),
    installDefaultCatalog: vi.fn(),
  };
});

import { CatalogPickerStep } from '../CatalogPickerStep';
import {
  getCatalogStatus,
  installDefaultCatalog,
  listSeedSources,
  type InstallDefaultPreview,
  type SeedPlanDoc,
  type SeedSource,
  type SeedSourceVersion,
} from '../../../../services/seedSourcesService';
import type { SetupStep } from '../../../../types/setup';

const step: SetupStep = {
  id: 'system.catalog_seeded',
  title_i18n_key: 'setup.steps.catalog.title',
  kind: 'inline_form',
  completed: false,
  optional: false,
};

const mocked = {
  listSeedSources: vi.mocked(listSeedSources),
  getCatalogStatus: vi.mocked(getCatalogStatus),
  installDefaultCatalog: vi.mocked(installDefaultCatalog),
};

function syntheticTile(overrides: Partial<SeedSource> = {}): SeedSource {
  return {
    id: null as unknown as string,
    tenant_id: null,
    kind: 'default',
    uri: 'https://github.com/health-assistant-io/health-assistant-seeds',
    ref_spec: 'v2026.12.04.3',
    subpath: 'packs/neuronection/health-core-catalog',
    priority: 0,
    scope: 'system',
    enabled: false,
    operator_import: false,
    auth_secret_ref: null,
    current_version_id: null,
    last_check_at: null,
    last_error: null,
    created_at: null,
    updated_at: null,
    versions: [],
    synthetic: true,
    available: true,
    snapshot: true,
    provisional: false,
    installable: false,
    install_endpoint: null,
    pack_id: 'health-core-catalog',
    pack_version: '1.0.1',
    digest: 'd'.repeat(64),
    notices: [],
    update_available: null,
    ...overrides,
  };
}

function planDoc(): SeedPlanDoc {
  const entry = (seed_key: string, action: SeedPlanDoc['stages'][string][number]['action']) => ({
    stage: 'medications',
    entity_type: 'medication',
    seed_key,
    entity_id: null,
    action,
    content_hash: null,
    update_available: false,
    conflict: null,
    warnings: [],
  });
  return {
    pack: {
      id: 'health-core-catalog',
      version: '1.0.1',
      digest: 'd'.repeat(64),
      scope: 'system',
      priority: 0,
    },
    source: { id: 'src-default', kind: 'default' },
    stages: {
      medications: [entry('medication:a', 'create'), entry('medication:b', 'create')],
      biomarkers: [entry('biomarker:c', 'update')],
    },
    retire: [],
    warnings: [],
    errors: [],
    summary: { create: 2, update: 1, noop: 0, skip: 0, conflict: 0, retire: 0, warnings: 0, errors: 0 },
  };
}

function installPreview(): InstallDefaultPreview {
  const version: SeedSourceVersion = {
    id: 'ver-default',
    source_id: 'src-default',
    digest: 'd'.repeat(64),
    commit_sha: null,
    etag: null,
    status: 'pending',
    reason: null,
    approved_by: null,
    approved_at: null,
    contract_version: '1.0',
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-01T10:00:00Z',
    pack_id: 'health-core-catalog',
    pack_version: '1.0.1',
    pack_scope: 'system',
    pack_priority: 0,
    pack_files: 1,
    is_current: false,
    latest_run: null,
  };
  return {
    status: 'preview',
    sync: { status: 'registered' },
    version,
    source: syntheticTile({ id: 'src-default', kind: 'default' }),
    plan: planDoc(),
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocked.getCatalogStatus.mockResolvedValue({ empty: false, catalogs: [] });
  mocked.installDefaultCatalog.mockResolvedValue(installPreview());
});

describe('CatalogPickerStep', () => {
  it('does not offer Install for a snapshot-only tile and shows the reason', async () => {
    mocked.listSeedSources.mockResolvedValue([syntheticTile()]);

    render(<CatalogPickerStep step={step} title="Catalog" />);

    expect(await screen.findByText(/Discovery only/)).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Install default catalog' }),
    ).not.toBeInTheDocument();
    expect(mocked.installDefaultCatalog).not.toHaveBeenCalled();
  });

  it('previews the plan first and requires an explicit confirm to install', async () => {
    const user = userEvent.setup();
    mocked.listSeedSources.mockResolvedValue([
      syntheticTile({
        uri: 'app://default/seed-bundle',
        ref_spec: null,
        subpath: null,
        snapshot: false,
        installable: true,
        install_endpoint: '/api/v1/admin/seed-sources/install-default',
      }),
    ]);

    render(<CatalogPickerStep step={step} title="Catalog" />);

    const install = await screen.findByRole('button', {
      name: 'Install default catalog',
    });
    await user.click(install);

    await waitFor(() =>
      expect(mocked.installDefaultCatalog).toHaveBeenCalledWith({ apply: false }),
    );
    expect(mocked.installDefaultCatalog).not.toHaveBeenCalledWith(
      expect.objectContaining({ apply: true }),
    );
    expect(await screen.findByText('Review before installing')).toBeInTheDocument();
    expect(screen.getByText(/3 planned/)).toBeInTheDocument();
    expect(screen.getByText('medications (2)')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Confirm & install' }));
    await waitFor(() =>
      expect(mocked.installDefaultCatalog).toHaveBeenCalledWith({
        apply: true,
        versionId: 'ver-default',
        digest: 'd'.repeat(64),
      }),
    );
    expect(toast.success).toHaveBeenCalledWith('Default catalog installed and applied.');
  });

  it('labels a provisional snapshot and still hides Install', async () => {
    mocked.listSeedSources.mockResolvedValue([syntheticTile({ provisional: true })]);

    render(<CatalogPickerStep step={step} title="Catalog" />);

    expect(
      await screen.findByText('Provisional — not yet published'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Install default catalog' }),
    ).not.toBeInTheDocument();
  });
});
