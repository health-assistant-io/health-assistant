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
  status: 'published',
  copyable: true,
  forked_from_id: null,
  current_version_id: 'v1',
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

    expect(await screen.findByDisplayValue('General assistant')).toBeInTheDocument();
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

    const name = await screen.findByDisplayValue('General assistant');
    await user.clear(name);
    await user.type(name, 'General assistant 2');

    const beforeUnload = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(beforeUnload);
    expect(beforeUnload.defaultPrevented).toBe(true);

    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.name).toBe('General assistant 2');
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
    const name = await screen.findByDisplayValue('General assistant');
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

    await screen.findByDisplayValue('General assistant');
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

  it('admin skill picker pins the chosen version on save', async () => {
    const user = userEvent.setup();
    const tenantPersona = { ...general, scope: 'tenant' as const, user_id: null };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    api.listSkillCatalog.mockResolvedValue([
      {
        id: 'p1',
        key: 'triage',
        name: 'Triage',
        description: 'Triage skill',
        scope: 'tenant',
        status: 'published',
        version: {
          id: 'sv1',
          version: 1,
          activation: 'off',
          capabilities: ['triage'],
          instructions_template: 'Do triage.',
        },
        current: true,
      },
    ]);
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByDisplayValue('General assistant');
    await user.selectOptions(await screen.findByLabelText('Add a skill'), 'sv1');
    await user.click(screen.getByRole('button', { name: 'Add' }));
    // Make the draft dirty so the save bar is enabled.
    await user.type(screen.getByDisplayValue('General assistant'), '!');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.skill_defaults).toEqual([
      expect.objectContaining({ skill_key: 'triage', skill_version_id: 'sv1' }),
    ]);
  });

  it('admin duplicate uses the scoped endpoint', async () => {
    const user = userEvent.setup();
    const tenantPersona = { ...general, scope: 'tenant' as const, user_id: null };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    api.duplicatePersonaForScope.mockResolvedValue({ ...tenantPersona, id: 'copy-1' });
    renderEditor('/admin/tenant/personas/general', 'tenant');

    await screen.findByDisplayValue('General assistant');
    await user.click(screen.getByRole('button', { name: 'Duplicate' }));

    await waitFor(() =>
      expect(api.duplicatePersonaForScope).toHaveBeenCalledWith('tenant', 'general'),
    );
    expect(api.createPersonaForScope).not.toHaveBeenCalled();
  });

  it('has no axe violations with the matrix and preview open', async () => {
    const { container } = renderEditor();
    await screen.findByDisplayValue('General assistant');
    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });
});
