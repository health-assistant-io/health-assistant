import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { axe } from 'jest-axe';

import '../../../../i18n';
import type {
  Persona,
  PersonaDefault,
  PersonaTool,
  PersonaToolsResponse,
} from '../../../../api/personas';
import { useAccessStore } from '../../../../store/slices/accessSlice';
import { PersonaEditorPage } from '../PersonaEditorPage';

const api = vi.hoisted(() => ({
  getPersonaForScope: vi.fn(),
  createPersonaForScope: vi.fn(),
  updatePersonaForScope: vi.fn(),
  deletePersonaForScope: vi.fn(),
  archivePersona: vi.fn(),
  duplicatePersona: vi.fn(),
  duplicatePersonaForScope: vi.fn(),
  publishPersona: vi.fn(),
  diffPersona: vi.fn(),
  restorePersonaVersion: vi.fn(),
  listPersonaVersions: vi.fn(),
  discardPersonaDraft: vi.fn(),
  reviewPersonaLocale: vi.fn(),
  getPersonaLocales: vi.fn(),
  getPersonaLocalesForScope: vi.fn(),
  getPersonaTools: vi.fn(),
  listPersonaTools: vi.fn(),
  listSkillCatalog: vi.fn(),
  getPersonaSkills: vi.fn(),
  putPersonaSkills: vi.fn(),
  previewPersona: vi.fn(),
  getPersonaBootstrap: vi.fn(),
  getAdminDefault: vi.fn(),
  setPersonaDefault: vi.fn(),
  setAdminDefault: vi.fn(),
  setAdminDefaultLock: vi.fn(),
  personaErrorDetail: vi.fn(),
}));

vi.mock('../../../../api/personas', () => api);

const general: Persona = {
  id: 'general',
  key: 'general',
  seed_key: 'general',
  scope: 'user',
  tenant_id: 't1',
  user_id: 'u1',
  name: 'General assistant',
  description: 'Balanced help.',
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
    prompt_template: 'Hello {{user.first_name}}',
    template_engine: 'restricted',
    response_language: 'auto',
    language_notes: '',
    variables_schema: {},
    generation_config: {},
    content_hash: 'h',
    published_at: '2026-12-11T10:00:00Z',
    created_at: '2026-12-11T10:00:00Z',
    tool_rules: [{ tool_key: 'get_patient_summary', mode: 'allow' }],
    skill_defaults: [],
  },
};

const tools: PersonaTool[] = [
  {
    tool_key: 'ask_user',
    name: 'ask_user',
    description: '',
    category: 'system',
    risk_class: 'read-only',
    persona_selectable: false,
    always_on: true,
    available: true,
    locked: false,
    locked_decision: null,
  },
  {
    tool_key: 'get_patient_summary',
    name: 'get_patient_summary',
    description: '',
    category: 'data',
    risk_class: 'read-only',
    persona_selectable: true,
    always_on: false,
    available: true,
    locked: false,
    locked_decision: null,
  },
  {
    tool_key: 'search_medications',
    name: 'search_medications',
    description: '',
    category: 'retrieval',
    risk_class: 'read-only',
    persona_selectable: true,
    always_on: false,
    available: true,
    locked: false,
    locked_decision: null,
  },
  {
    tool_key: 'propose_define_allergy',
    name: 'propose_define_allergy',
    description: '',
    category: 'action',
    risk_class: 'state-changing',
    persona_selectable: true,
    always_on: false,
    available: true,
    locked: false,
    locked_decision: null,
  },
  {
    tool_key: 'get_clinical_events',
    name: 'get_clinical_events',
    description: '',
    category: 'data',
    risk_class: 'read-only',
    persona_selectable: true,
    always_on: false,
    available: false,
    locked: true,
    locked_decision: 'deny',
  },
];

const toolsResponse: PersonaToolsResponse = {
  tools,
  rules: [{ tool_key: 'get_patient_summary', mode: 'allow' }],
  unavailable_tools: [],
};

const defaultRow: PersonaDefault = { scope: 'user', persona_id: 'general', locked: false };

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

function renderEditor(path = '/settings/personas/general', scope: 'user' | 'tenant' = 'user') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route
          path="/settings/personas/:personaId"
          element={<PersonaEditorPage scope={scope} />}
        />
        <Route path="/settings/personas/new" element={<PersonaEditorPage scope={scope} />} />
        <Route
          path="/admin/tenant/personas/:personaId"
          element={<PersonaEditorPage scope={scope} />}
        />
        <Route path="/admin/tenant/personas/new" element={<PersonaEditorPage scope={scope} />} />
        <Route path="/settings/personas" element={<div>list</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('Persona editor', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setAccess(['persona:read', 'persona:write']);
    api.getPersonaForScope.mockResolvedValue(general);
    api.getPersonaTools.mockResolvedValue(toolsResponse);
    api.listPersonaTools.mockResolvedValue({ tools, rules: [], unavailable_tools: [] });
    api.getPersonaLocales.mockResolvedValue([]);
    api.getPersonaLocalesForScope.mockResolvedValue([]);
    api.listSkillCatalog.mockResolvedValue([]);
    api.getPersonaSkills.mockResolvedValue([]);
    api.listPersonaVersions.mockResolvedValue([]);
    api.discardPersonaDraft.mockResolvedValue(general);
    api.reviewPersonaLocale.mockResolvedValue({
      id: 'loc-1',
      locale: 'en',
      revision: 1,
      name: 'General assistant',
      description: 'Balanced help.',
      language_notes: '',
      status: 'published',
      source: 'authored',
      source_hash: '',
      reviewed_by: 'u1',
      reviewed_at: '2026-12-12T10:00:00Z',
      content_hash: 'h',
    });
    api.getPersonaBootstrap.mockResolvedValue({ default: defaultRow, personas: [general] });
    api.getAdminDefault.mockRejectedValue(new Error('404'));
    api.previewPersona.mockResolvedValue({
      rendered: 'Hello Example',
      language_notes: '',
      token_estimate: 3,
      unknown_variables: [],
    });
    api.updatePersonaForScope.mockResolvedValue(general);
    api.setPersonaDefault.mockResolvedValue(defaultRow);
    api.personaErrorDetail.mockReturnValue(null);
  });

  it('loads the persona, tool matrix with PHI/managed rows and a synthetic preview', async () => {
    renderEditor();

    expect(await screen.findByPlaceholderText('e.g. Ward handoff')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Hello {{user.first_name}}')).toBeInTheDocument();
    expect(
      screen.getByText("A persona can narrow the tools you already have. It can't unlock new ones."),
    ).toBeInTheDocument();
    expect(screen.getAllByText('PHI').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Managed by your organization').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Always available').length).toBeGreaterThan(0);
    expect(await screen.findByText('Hello Example')).toBeInTheDocument();
  });

  it('guards unsaved changes with beforeunload and saves on Ctrl+S', async () => {
    const user = userEvent.setup();
    api.updatePersonaForScope.mockResolvedValue({ ...general, name: 'General assistant 2' });
    renderEditor();

    const name = await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.clear(name);
    await user.type(name, 'General assistant 2');

    const beforeUnload = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(beforeUnload);
    expect(beforeUnload.defaultPrevented).toBe(true);

    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.name).toBe('General assistant 2');
    expect(payload.default_locale).toBe('en');
    expect(payload.avatar).toBeNull();
    expect(payload.tags).toEqual([]);
    expect(payload).not.toHaveProperty('template_engine');
  });

  it('blocks an empty name before calling the API', async () => {
    const user = userEvent.setup();
    renderEditor('/settings/personas/new');

    const name = await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.type(name, 'x');
    await user.clear(name);
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });

    expect((await screen.findAllByText('Enter a name.')).length).toBeGreaterThan(0);
    expect(api.createPersonaForScope).not.toHaveBeenCalled();
  });

  it('asks a user to attest possible PHI and resubmits with phi_attestation', async () => {
    const user = userEvent.setup();
    api.updatePersonaForScope
      .mockRejectedValueOnce({
        response: {
          status: 422,
          data: {
            detail: {
              code: 'phi_attestation_required',
              message: 'attest',
              fields: [{ field: 'prompt_template' }],
            },
          },
        },
      })
      .mockResolvedValueOnce(general);
    api.personaErrorDetail.mockReturnValueOnce({
      code: 'phi_attestation_required',
      message: 'attest',
      fields: [{ field: 'prompt_template' }],
    });

    renderEditor();
    const name = await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.type(name, '!');
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });

    expect(await screen.findByText('Possible patient information')).toBeInTheDocument();
    expect(screen.getByText(/The detector flagged: Instructions/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Save anyway' }));

    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalledTimes(2));
    const second = api.updatePersonaForScope.mock.calls[1][2];
    expect(second.phi_attestation).toBe(true);
  });

  it('blocks tenant PHI with a field error and no override', async () => {
    const user = userEvent.setup();
    api.getPersonaForScope.mockResolvedValue({ ...general, scope: 'tenant', user_id: null });
    api.listPersonaTools.mockResolvedValue({ tools, rules: [], unavailable_tools: [] });
    api.updatePersonaForScope.mockRejectedValueOnce({
      response: {
        status: 422,
        data: {
          detail: {
            code: 'phi_detected',
            message: 'blocked',
            fields: [{ field: 'prompt_template' }],
          },
        },
      },
    });
    api.personaErrorDetail.mockReturnValue({
      code: 'phi_detected',
      message: 'blocked',
      fields: [{ field: 'prompt_template' }],
    });

    renderEditor('/admin/tenant/personas/general', 'tenant');
    const prompt = await screen.findByDisplayValue('Hello {{user.first_name}}');
    await user.type(prompt, ' patient');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(
      (await screen.findAllByText(
        'This text may contain patient information and cannot be saved for an organization persona.',
      )).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText('Possible patient information')).not.toBeInTheDocument();
  });

  it('publishes with the change note in the request body', async () => {
    const user = userEvent.setup();
    const tenantPersona = { ...general, scope: 'tenant' as const, user_id: null };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    api.diffPersona.mockResolvedValue({
      from_version: null,
      to_version: tenantPersona.current_version,
      changed: ['prompt_template'],
      from_hash: null,
      to_hash: 'h',
    });
    api.publishPersona.mockResolvedValue(tenantPersona.current_version);
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.click(screen.getByRole('button', { name: 'Publish' }));
    const note = await screen.findByLabelText('Change note');
    await user.type(note, 'Clarified the tone');
    const publishButtons = screen.getAllByRole('button', { name: 'Publish' });
    await user.click(publishButtons[publishButtons.length - 1]);

    await waitFor(() =>
      expect(api.publishPersona).toHaveBeenCalledWith(
        'tenant',
        'general',
        'h',
        'Clarified the tone',
      ),
    );
  });

  it('hides the inactive health skills editor (no runtime consumer in v1)', async () => {
    const tenantPersona = { ...general, scope: 'tenant' as const, user_id: null };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByPlaceholderText('e.g. Ward handoff');
    expect(screen.queryByText('Skills')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Add a skill')).not.toBeInTheDocument();
  });

  it('syncs draft and baseline from the save response (save-then-clean)', async () => {
    const user = userEvent.setup();
    api.updatePersonaForScope.mockResolvedValue({ ...general, name: 'Trimmed name' });
    renderEditor();

    const name = await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.clear(name);
    await user.type(name, '  Trimmed name  ');
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });

    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.getByPlaceholderText('e.g. Ward handoff')).toHaveValue('Trimmed name'),
    );
    const beforeUnload = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(beforeUnload);
    expect(beforeUnload.defaultPrevented).toBe(false);
  });

  it('blocks publishing while dirty and shows the save-first explanation', async () => {
    const user = userEvent.setup();
    const tenantPersona = { ...general, scope: 'tenant' as const, user_id: null };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    renderEditor('/admin/tenant/personas/general', 'tenant');

    const name = await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.type(name, '!');
    await user.click(screen.getByRole('button', { name: 'Publish' }));

    expect(
      await screen.findByText('Publishing is blocked: Save your changes before publishing.'),
    ).toBeInTheDocument();
    const buttons = screen.getAllByRole('button', { name: 'Publish' });
    expect(buttons[buttons.length - 1]).toBeDisabled();
  });

  it('admin can discard a staged draft', async () => {
    const user = userEvent.setup();
    const tenantPersona = {
      ...general,
      scope: 'tenant' as const,
      user_id: null,
      has_draft: true,
      draft_revision: 2,
    };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    api.discardPersonaDraft.mockResolvedValue({ ...tenantPersona, has_draft: false });
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.click(screen.getByRole('button', { name: 'Discard draft' }));
    const confirmButtons = await screen.findAllByRole('button', { name: 'Discard draft' });
    await user.click(confirmButtons[confirmButtons.length - 1]);
    await waitFor(() =>
      expect(api.discardPersonaDraft).toHaveBeenCalledWith('tenant', 'general'),
    );
  });

  it('admin duplicate uses the scoped endpoint', async () => {
    const user = userEvent.setup();
    const tenantPersona = { ...general, scope: 'tenant' as const, user_id: null };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    api.duplicatePersonaForScope.mockResolvedValue({ ...tenantPersona, id: 'copy-1' });
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.click(screen.getByRole('button', { name: 'Duplicate' }));

    await waitFor(() =>
      expect(api.duplicatePersonaForScope).toHaveBeenCalledWith('tenant', 'general'),
    );
    expect(api.createPersonaForScope).not.toHaveBeenCalled();
  });

  it('saves tag editor input as API snake_case tags', async () => {
    const user = userEvent.setup();
    renderEditor();

    await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.click(screen.getByRole('button', { name: 'Add tag' }));
    await user.type(await screen.findByLabelText('Label 1'), 'triage');
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });

    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.tags).toEqual([{ label: 'triage' }]);
  });

  it('edits localized metadata with a locale dropdown/source language and reviews a staged locale', async () => {
    const user = userEvent.setup();
    const tenantPersona = {
      ...general,
      scope: 'tenant' as const,
      user_id: null,
      has_draft: true,
      draft_revision: 2,
    };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    api.getPersonaLocalesForScope.mockResolvedValue([
      {
        id: 'l2',
        locale: 'el',
        revision: 1,
        name: 'Γενικός βοηθός',
        description: '',
        language_notes: '',
        status: 'needs-review',
        source: 'machine',
        source_hash: '',
        reviewed_by: null,
        reviewed_at: null,
        content_hash: 'lh',
      },
    ]);
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByPlaceholderText('e.g. Ward handoff');
    const localeTrigger = await screen.findByRole('button', { name: /Locale:/ });
    await user.click(localeTrigger);
    await user.click(await screen.findByRole('menuitemradio', { name: /Ελληνικά \(el\)/ }));

    expect(screen.getAllByRole('combobox').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByDisplayValue('Γενικός βοηθός')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Mark reviewed' }));
    await waitFor(() =>
      expect(api.reviewPersonaLocale).toHaveBeenCalledWith('tenant', 'general', 'el', true),
    );
  });

  it('routes source-locale row edits to persona fields and the save payload', async () => {
    const user = userEvent.setup();
    const tenantPersona = {
      ...general,
      scope: 'tenant' as const,
      user_id: null,
      has_draft: true,
      draft_revision: 2,
    };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    api.getPersonaLocalesForScope.mockResolvedValue([
      {
        id: 'l-en',
        locale: 'en',
        revision: 1,
        name: 'General assistant',
        description: 'Balanced help.',
        language_notes: '',
        status: 'draft',
        source: 'authored',
        source_hash: '',
        reviewed_by: null,
        reviewed_at: null,
        content_hash: 'en-hash',
      },
    ]);
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByPlaceholderText('e.g. Ward handoff');
    const localizedName = await screen.findByLabelText('Localized name');
    await user.clear(localizedName);
    await user.type(localizedName, 'Care coordinator');
    expect(screen.getByLabelText('Name')).toHaveValue('Care coordinator');

    const localizedDescription = screen.getByLabelText('Localized description');
    await user.clear(localizedDescription);
    await user.type(localizedDescription, 'Coordinated care');
    expect(screen.getByLabelText('Description')).toHaveValue('Coordinated care');

    const topName = screen.getByLabelText('Name');
    await user.clear(topName);
    await user.type(topName, 'Top edited');
    expect(screen.getByLabelText('Localized name')).toHaveValue('Top edited');

    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.name).toBe('Top edited');
    expect(payload.description).toBe('Coordinated care');
    expect(payload.locale_variants).toEqual([
      expect.objectContaining({
        locale: 'en',
        name: 'Top edited',
        description: 'Coordinated care',
      }),
    ]);
  });

  it('focuses the version history section from the list history deep link', async () => {
    const tenantPersona = { ...general, scope: 'tenant' as const, user_id: null };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    renderEditor('/admin/tenant/personas/general?history=1', 'tenant');

    await screen.findByPlaceholderText('e.g. Ward handoff');
    await waitFor(() =>
      expect(screen.getByTestId('persona-history-section')).toHaveFocus(),
    );
  });

  it('shows version history, compares a version and restores after confirmation', async () => {
    const user = userEvent.setup();
    const tenantPersona = {
      ...general,
      scope: 'tenant' as const,
      user_id: null,
      current_version_id: 'v1',
    };
    const v1 = {
      ...general.current_version!,
      id: 'v1',
      version: 1,
      published_at: '2026-12-10T10:00:00Z',
      content_hash: 'h1',
    };
    const v2 = {
      ...general.current_version!,
      id: 'v2',
      version: 2,
      published_at: null,
      prompt_template: 'Hello {{user.first_name}} v2',
      content_hash: 'h2',
    };
    api.getPersonaForScope.mockResolvedValue({ ...tenantPersona, current_version: v2 });
    api.listPersonaVersions.mockResolvedValue([v2, v1]);
    api.diffPersona.mockResolvedValue({
      from_version: v1,
      to_version: v2,
      changed: ['prompt_template'],
      from_hash: 'h1',
      to_hash: 'h2',
    });
    api.restorePersonaVersion.mockResolvedValue(v1);
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByPlaceholderText('e.g. Ward handoff');
    expect(await screen.findByText('Version 1')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Compare version 1' }));
    await waitFor(() =>
      expect(api.diffPersona).toHaveBeenCalledWith('tenant', 'general', {
        fromVersion: 'v1',
        toVersion: null,
      }),
    );
    await user.click(screen.getByRole('button', { name: 'Restore version 1' }));
    await user.click(await screen.findByRole('button', { name: 'Restore' }));
    await waitFor(() =>
      expect(api.restorePersonaVersion).toHaveBeenCalledWith('tenant', 'general', 'v1'),
    );
  });

  it('has no axe violations with the matrix and preview open', async () => {
    const { container } = renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');
    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });
});
