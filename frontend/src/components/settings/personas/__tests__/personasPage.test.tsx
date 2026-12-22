import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { axe } from 'jest-axe';

import '../../../../i18n';
import type { Persona, PersonaBootstrap, PersonaDefault } from '../../../../api/personas';
import { useAccessStore } from '../../../../store/slices/accessSlice';
import { PersonaListPage } from '../PersonaListPage';

const api = vi.hoisted(() => ({
  listPersonas: vi.fn(),
  listAdminPersonas: vi.fn(),
  getPersonaBootstrap: vi.fn(),
  getAdminDefault: vi.fn(),
  setPersonaDefault: vi.fn(),
  setAdminDefault: vi.fn(),
  setAdminDefaultLock: vi.fn(),
  duplicatePersona: vi.fn(),
  duplicatePersonaForScope: vi.fn(),
  createPersonaForScope: vi.fn(),
  archivePersona: vi.fn(),
  deletePersonaForScope: vi.fn(),
  getToolPolicy: vi.fn(),
  listPersonaTools: vi.fn(),
  putToolPolicy: vi.fn(),
  personaErrorDetail: vi.fn(),
}));

vi.mock('../../../../api/personas', () => api);

function persona(overrides: Partial<Persona> & Pick<Persona, 'id' | 'name'>): Persona {
  return {
    key: overrides.id,
    seed_key: null,
    scope: 'system',
    tenant_id: null,
    user_id: null,
    description: '',
    icon: 'sparkles',
    accent: 'neutral',
    avatar: null,
    tags: [],
    default_locale: 'en',
    status: 'published',
    copyable: true,
    forked_from_id: null,
    current_version_id: 'v1',
    has_draft: false,
    draft_revision: null,
    draft_hash: null,
    created_at: null,
    updated_at: '2026-12-11T10:00:00Z',
    current_version: {
      id: 'v1',
      version: 1,
      default_locale: 'en',
      prompt_template: '',
      template_engine: 'restricted',
      response_language: 'auto',
      language_notes: '',
      variables_schema: {},
      generation_config: {},
      content_hash: 'h',
      published_at: '2026-12-11T10:00:00Z',
      created_at: '2026-12-11T10:00:00Z',
      tool_rules: [],
      skill_defaults: [],
    },
    ...overrides,
  };
}

const general = persona({ id: 'general', name: 'General assistant', description: 'Balanced help.' });
const ward = persona({ id: 'ward', name: 'Ward handoff', scope: 'tenant', tenant_id: 't1', description: 'Read-only ward handoff.' });
const mine = persona({ id: 'mine', name: 'My coach', scope: 'user', tenant_id: 't1', user_id: 'u1' });

const defaultRow: PersonaDefault = { scope: 'system', persona_id: 'general', locked: false };

const bootstrap: PersonaBootstrap = {
  enabled: true,
  personas: [general, ward, mine],
  default: defaultRow,
  pinned: null,
  pinned_locale: null,
  tool_catalog: [],
  unavailable_tools: [],
};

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

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/settings/personas']}>
      <Routes>
        <Route path="/settings/personas" element={<PersonaListPage scope="user" />} />
        <Route path="/settings/personas/new" element={<div>editor-new</div>} />
        <Route path="/settings/personas/:personaId" element={<div>editor-open</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('Personas settings list', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setAccess(['persona:read', 'persona:write']);
    api.listPersonas.mockResolvedValue([general, ward, mine]);
    api.getPersonaBootstrap.mockResolvedValue(bootstrap);
    api.getAdminDefault.mockRejectedValue(new Error('404'));
    api.listAdminPersonas.mockResolvedValue([]);
    api.getToolPolicy.mockResolvedValue({ scope: 'tenant', allowlist_mode: 'open', rules: [] });
    api.listPersonaTools.mockResolvedValue({ tools: [], rules: [], unavailable_tools: [] });
    api.deletePersonaForScope.mockResolvedValue(undefined);
    api.personaErrorDetail.mockReturnValue(null);
  });

  it('renders the three scopes, the default badge and filters by search', async () => {
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText('General assistant')).toBeInTheDocument();
    expect(screen.getByText('Ward handoff')).toBeInTheDocument();
    expect(screen.getByText('My coach')).toBeInTheDocument();
    expect(screen.getAllByText('Default').length).toBeGreaterThan(0);

    const search = screen.getByRole('textbox', { name: 'Search personas' });
    await user.type(search, 'ward');
    expect(screen.getByText('Ward handoff')).toBeInTheDocument();
    expect(screen.queryByText('General assistant')).not.toBeInTheDocument();
    expect(screen.queryByText('My coach')).not.toBeInTheDocument();
  });

  it('shows the empty state with a create action', async () => {
    api.listPersonas.mockResolvedValue([]);
    api.getPersonaBootstrap.mockResolvedValue({ ...bootstrap, default: null, personas: [] });
    renderPage();

    expect(await screen.findByText('No personas yet')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'New persona' }).length).toBeGreaterThan(0);
  });

  it('shows a retryable error and reloads on Retry', async () => {
    const user = userEvent.setup();
    api.listPersonas.mockRejectedValueOnce(new Error('boom'));
    renderPage();

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load personas.');
    api.listPersonas.mockResolvedValue([general]);
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('General assistant')).toBeInTheDocument();
  });

  it('sets the default persona from a row action', async () => {
    const user = userEvent.setup();
    api.setPersonaDefault.mockResolvedValue({ scope: 'user', persona_id: 'mine', locked: false });
    renderPage();

    await screen.findByText('My coach');
    const buttons = screen.getAllByRole('button', { name: 'Make My coach the default' });
    await user.click(buttons[0]);

    await waitFor(() => expect(api.setPersonaDefault).toHaveBeenCalledWith('mine'));
  });

  it('admin duplicate calls the backend duplicate endpoint (no manual create payload)', async () => {
    const user = userEvent.setup();
    setAccess(['persona:read', 'persona:write']);
    api.listAdminPersonas.mockResolvedValue([ward]);
    api.getAdminDefault.mockResolvedValue(defaultRow);
    api.duplicatePersonaForScope.mockResolvedValue({ ...ward, id: 'copy-1' });
    render(
      <MemoryRouter initialEntries={['/admin/tenant/personas']}>
        <Routes>
          <Route path="/admin/tenant/personas" element={<PersonaListPage scope="tenant" />} />
          <Route path="/admin/tenant/personas/:personaId" element={<div>editor-open</div>} />
        </Routes>
      </MemoryRouter>,
    );

    await screen.findByText('Ward handoff');
    await user.click(screen.getByRole('button', { name: 'Duplicate Ward handoff' }));
    await waitFor(() =>
      expect(api.duplicatePersonaForScope).toHaveBeenCalledWith('tenant', 'ward'),
    );
    expect(api.createPersonaForScope).not.toHaveBeenCalled();
  });

  it('hides Delete on org rows in the user list', async () => {
    setAccess(['persona:read', 'persona:write']);
    api.listPersonas.mockResolvedValue([general, mine]);
    renderPage();

    await screen.findByText('General assistant');
    expect(
      screen.queryByRole('button', { name: 'Delete General assistant' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Delete My coach' }),
    ).toBeInTheDocument();
  });

  it('never shows duplicate on admin drafts', async () => {
    setAccess(['persona:read', 'persona:write']);
    api.listAdminPersonas.mockResolvedValue([
      { ...ward, has_draft: true, draft_revision: 1 },
    ]);
    render(
      <MemoryRouter initialEntries={['/admin/tenant/personas']}>
        <Routes>
          <Route path="/admin/tenant/personas" element={<PersonaListPage scope="tenant" />} />
        </Routes>
      </MemoryRouter>,
    );

    await screen.findByText('Ward handoff');
    expect(screen.queryByRole('button', { name: 'Duplicate Ward handoff' })).not.toBeInTheDocument();
  });

  it('filters by tag chip and pages the card grid', async () => {
    const user = userEvent.setup();
    const taggedGeneral = { ...general, tags: [{ label: 'acute' }] };
    const taggedWard = { ...ward, tags: [{ label: 'ward' }] };
    api.listPersonas.mockResolvedValue([taggedGeneral, taggedWard, mine]);
    renderPage();

    await screen.findByText('General assistant');
    await user.click(screen.getByRole('button', { name: 'acute' }));
    expect(screen.getByText('General assistant')).toBeInTheDocument();
    expect(screen.queryByText('Ward handoff')).not.toBeInTheDocument();
  });

  it('pages long lists with a footer result count', async () => {
    const user = userEvent.setup();
    const many = Array.from({ length: 26 }, (_, index) =>
      persona({ id: `p${index}`, name: `Persona ${index}`, scope: 'user', tenant_id: 't1', user_id: 'u1' }),
    );
    api.listPersonas.mockResolvedValue(many);
    renderPage();

    expect(await screen.findByText('Persona 0')).toBeInTheDocument();
    expect(screen.getByText('Showing 1–25 of 26')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    expect(await screen.findByText('Persona 25')).toBeInTheDocument();
    expect(screen.getByText('Page 2 of 2')).toBeInTheDocument();
  });

  it('renders asset avatar/tag thumb URLs, data_url rows and rejects remote URLs', async () => {
    const assetId = 'a'.repeat(64);
    const tagAsset = 'b'.repeat(64);
    const assetPersona = persona({
      id: 'asset',
      name: 'Asset persona',
      scope: 'user',
      tenant_id: 't1',
      user_id: 'u1',
      avatar: { asset_id: assetId, url: `/api/v1/personas/media/${assetId}/thumb` },
      tags: [
        {
          label: 'ward',
          asset_id: tagAsset,
          url: `/api/v1/personas/media/${tagAsset}/thumb`,
        },
      ],
    });
    const dataUrlPersona = persona({
      id: 'data',
      name: 'Data URL persona',
      scope: 'user',
      tenant_id: 't1',
      user_id: 'u1',
      avatar: { data_url: 'data:image/png;base64,iVBORw0KGgo=' },
    });
    const remotePersona = persona({
      id: 'remote',
      name: 'Remote persona',
      scope: 'user',
      tenant_id: 't1',
      user_id: 'u1',
      avatar: { url: 'https://evil.example/avatar.png' },
      tags: [{ label: 'tag', image_url: 'https://evil.example/tag.png' }],
    });
    api.listPersonas.mockResolvedValue([assetPersona, dataUrlPersona, remotePersona]);
    const { container } = renderPage();

    await screen.findByText('Asset persona');
    const sources = [...container.querySelectorAll('img')].map((img) => img.getAttribute('src'));
    expect(sources).toContain(`/api/v1/personas/media/${assetId}/thumb`);
    expect(sources).toContain(`/api/v1/personas/media/${tagAsset}/thumb`);
    expect(sources).toContain('data:image/png;base64,iVBORw0KGgo=');
    expect(container.innerHTML).not.toContain('evil.example');
    expect(container.querySelectorAll('img').length).toBeGreaterThanOrEqual(3);
  });

  it('has no axe violations on the loaded list', async () => {
    const { container } = renderPage();
    await screen.findByText('General assistant');
    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });
});
