import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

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
  type SeedSource,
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

beforeEach(() => {
  vi.clearAllMocks();
  mocked.getCatalogStatus.mockResolvedValue({ empty: false, catalogs: [] });
  mocked.installDefaultCatalog.mockResolvedValue(undefined as never);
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

  it('offers Install for the image-baked tile and installs it', async () => {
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
    expect(mocked.installDefaultCatalog).toHaveBeenCalledTimes(1);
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
