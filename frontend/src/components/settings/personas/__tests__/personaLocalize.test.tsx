import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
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
  uploadPersonaMedia: vi.fn(),
  localizePersona: vi.fn(),
}));

vi.mock('../../../../api/personas', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../../api/personas')>();
  return { ...actual, ...api };
});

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
    content_hash: 'h'.repeat(64),
    published_at: '2026-12-11T10:00:00Z',
    created_at: '2026-12-11T10:00:00Z',
    tool_rules: [{ tool_key: 'get_patient_summary', mode: 'allow' }],
    skill_defaults: [],
  },
};

const tools: PersonaTool[] = [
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
        <Route
          path="/admin/tenant/personas/:personaId"
          element={<PersonaEditorPage scope={scope} />}
        />
        <Route path="/settings/personas" element={<div>list</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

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
  api.getPersonaBootstrap.mockResolvedValue({
    enabled: true,
    localize_available: true,
    localize_disabled_reason: null,
    default: defaultRow,
    personas: [general],
  });
  api.getAdminDefault.mockRejectedValue(new Error('404'));
  api.previewPersona.mockResolvedValue({
    rendered: 'Hello Example',
    language_notes: '',
    token_estimate: 3,
    unknown_variables: [],
  });
  api.updatePersonaForScope.mockResolvedValue(general);
  api.createPersonaForScope.mockResolvedValue(general);
  api.personaErrorDetail.mockReturnValue(null);
});

async function openGenerateDialog() {
  const user = userEvent.setup();
  const view = renderEditor();
  await screen.findByPlaceholderText('e.g. Ward handoff');
  await user.click(screen.getByRole('button', { name: 'Generate from en' }));
  const dialog = await screen.findByRole('dialog');
  return { user, dialog, container: view.container };
}

describe('Persona editor AI localization (ADR-0087)', () => {
  it('disables generate with a localized reason when the feature is disabled or unassigned', async () => {
    api.getPersonaBootstrap.mockResolvedValue({
      enabled: true,
      localize_available: false,
      localize_disabled_reason: 'disabled',
      default: defaultRow,
      personas: [general],
    });
    const view = renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');
    expect(screen.getByRole('button', { name: 'Generate from en' })).toBeDisabled();
    expect(
      screen.getAllByText('Persona localization is disabled in AI settings.').length,
    ).toBeGreaterThan(0);
    view.unmount();

    api.getPersonaBootstrap.mockResolvedValue({
      enabled: true,
      localize_available: false,
      localize_disabled_reason: 'unassigned',
      default: defaultRow,
      personas: [general],
    });
    renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');
    expect(screen.getByRole('button', { name: 'Generate from en' })).toBeDisabled();
    expect(
      screen.getAllByText(
        'Assign the Persona metadata localization task in AI settings to enable it.',
      ).length,
    ).toBeGreaterThan(0);
  });

  it('generates draft machine rows only, marks dirty, preserves source and sends source on save', async () => {
    api.localizePersona.mockResolvedValue({
      localizations: [
        {
          locale: 'el',
          name: 'Γενικός βοηθός',
          description: 'Ισορροπημένη βοήθεια.',
          language_notes: '',
          source: 'machine',
        },
      ],
    });
    const { user, dialog } = await openGenerateDialog();
    await user.click(within(dialog).getByRole('checkbox', { name: /^el/ }));
    await user.click(
      within(dialog).getByRole('checkbox', {
        name: /selected metadata is sent to the configured AI provider/,
      }),
    );
    expect(
      within(dialog).getByRole('button', { name: 'Generate with AI' }),
    ).toBeEnabled();
    await user.click(within(dialog).getByRole('button', { name: 'Generate with AI' }));

    await waitFor(() =>
      expect(api.localizePersona).toHaveBeenCalledWith('user', {
        source_locale: 'en',
        source: {
          name: 'General assistant',
          description: 'Balanced help.',
          language_notes: '',
        },
        target_locales: ['el'],
        phi_attestation: false,
        persona_id: 'general',
      }),
    );
    expect(await screen.findByText(/AI-generated — review: el/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeEnabled();
    expect(api.updatePersonaForScope).not.toHaveBeenCalled();
    expect(api.publishPersona).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue('General assistant')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.locale_variants).toEqual([
      {
        locale: 'el',
        name: 'Γενικός βοηθός',
        description: 'Ισορροπημένη βοήθεια.',
        language_notes: '',
        source: 'machine',
      },
    ]);
  });

  it('requires overwrite confirmation for an existing non-empty locale', async () => {
    api.getPersonaLocales.mockResolvedValue([
      {
        id: 'l1',
        locale: 'el',
        revision: 1,
        name: 'Υπάρχον',
        description: '',
        language_notes: '',
        status: 'published',
        source: 'authored',
        source_hash: 'h',
        reviewed_by: null,
        reviewed_at: null,
        content_hash: 'h',
      },
    ]);
    const { user, dialog } = await openGenerateDialog();
    await user.click(within(dialog).getByRole('checkbox', { name: /^el/ }));
    await user.click(
      within(dialog).getByRole('checkbox', {
        name: /selected metadata is sent to the configured AI provider/,
      }),
    );
    const generate = within(dialog).getByRole('button', { name: 'Generate with AI' });
    expect(generate).toBeDisabled();
    const overwrite = within(dialog).getByRole('checkbox', {
      name: /existing translations for the selected languages will be replaced/,
    });
    await user.click(overwrite);
    expect(generate).toBeEnabled();
    api.localizePersona.mockResolvedValue({
      localizations: [
        {
          locale: 'el',
          name: 'Νέο',
          description: '',
          language_notes: '',
          source: 'machine',
        },
      ],
    });
    await user.click(generate);
    await waitFor(() =>
      expect(api.localizePersona).toHaveBeenCalledWith(
        'user',
        expect.objectContaining({ target_locales: ['el'] }),
      ),
    );
    expect(await screen.findByText(/AI-generated — review: el/)).toBeInTheDocument();
  });

  it('shows localized per-locale errors with a retry and partial results', async () => {
    api.personaErrorDetail.mockImplementation((error: unknown) => {
      const detail = (error as { detail?: unknown })?.detail;
      return detail ?? null;
    });
    api.localizePersona
      .mockRejectedValueOnce({ detail: { code: 'localize_provider_error', message: 'x', fields: [] } })
      .mockResolvedValueOnce({
        localizations: [
          {
            locale: 'el',
            name: 'Βοηθός',
            description: '',
            language_notes: '',
            source: 'machine',
          },
        ],
      });
    const { user, dialog } = await openGenerateDialog();
    await user.click(within(dialog).getByRole('checkbox', { name: /^el/ }));
    await user.click(
      within(dialog).getByRole('checkbox', {
        name: /selected metadata is sent to the configured AI provider/,
      }),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Generate with AI' }));

    expect(
      await screen.findByText(/The localization provider is unavailable/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Retry el' }));
    await waitFor(() => expect(api.localizePersona).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/AI-generated — review: el/)).toBeInTheDocument();
    expect(screen.getByDisplayValue('Βοηθός')).toBeInTheDocument();
  });

  it('requires explicit acknowledgement before publishing unreviewed machine locales', async () => {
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
        id: 'l1',
        locale: 'el',
        revision: 1,
        name: 'Μηχανή',
        description: '',
        language_notes: '',
        status: 'draft',
        source: 'machine',
        source_hash: 'h',
        reviewed_by: null,
        reviewed_at: null,
        content_hash: 'h',
      },
    ]);
    api.diffPersona.mockResolvedValue({
      from_version: null,
      to_version: tenantPersona.current_version,
      changed: ['locale_variants'],
      from_hash: null,
      to_hash: 'h',
    });
    api.publishPersona.mockResolvedValue(tenantPersona.current_version);
    const user = userEvent.setup();
    renderEditor('/admin/tenant/personas/general', 'tenant');
    await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.click(screen.getByRole('button', { name: 'Publish' }));
    expect(
      await screen.findByText(/1 machine-generated locale\(s\) have not been reviewed: el/),
    ).toBeInTheDocument();
    await user.type(screen.getByLabelText('Change note'), 'Updated locales');
    const buttons = screen.getAllByRole('button', { name: 'Publish' });
    expect(buttons[buttons.length - 1]).toBeDisabled();
    await user.click(
      screen.getByRole('checkbox', {
        name: /machine-generated localizations are unreviewed/,
      }),
    );
    expect(buttons[buttons.length - 1]).toBeEnabled();
    await user.click(buttons[buttons.length - 1]);
    await waitFor(() =>
      expect(api.publishPersona).toHaveBeenCalledWith(
        'tenant',
        'general',
        'h',
        'Updated locales',
        2,
      ),
    );
  });

  it('has no axe violations with the target selector dialog open', async () => {
    const { container } = await openGenerateDialog();
    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });
});
