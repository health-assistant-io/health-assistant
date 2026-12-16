import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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
import {
  buildPersonaPackPreview,
  draftFromPersona,
  emptyDraft,
  slugifyPersonaKey,
} from '../personaEditorModel';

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
  created_by: 'author-1',
  source_description: 'Balanced help.',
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
    content_hash: 'a'.repeat(64),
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
];

const toolsResponse: PersonaToolsResponse = {
  tools,
  rules: [{ tool_key: 'get_patient_summary', mode: 'allow' }],
  unavailable_tools: [],
};

const defaultRow: PersonaDefault = { scope: 'user', persona_id: 'general', locked: false };

const scrollIntoViewMock = vi.fn();
const schemaPath = join(
  dirname(fileURLToPath(import.meta.url)),
  '../../../../../../contracts/personas/persona.schema.json',
);
const personaSchema = JSON.parse(readFileSync(schemaPath, 'utf8')) as Schema;
const validatePersonaSchema = makeValidator(personaSchema);

function expectValidPersonaPack(payload: unknown) {
  expect(validatePersonaSchema(payload, personaSchema, '$')).toEqual([]);
}

function personaWith(overrides: Partial<Persona> = {}): Persona {
  return {
    ...general,
    ...overrides,
    current_version: overrides.current_version ?? general.current_version,
  };
}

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

// Minimal JSON Schema subset validator for the vendored persona contract.
type Schema = Record<string, unknown>;
type Validator = (value: unknown, schema: Schema, path: string) => string[];

function makeValidator(rootSchema: Schema): Validator {
  const errors: string[] = [];
  const resolveRef = (ref: string): Schema => {
    const parts = ref.replace(/^#\//, '').split('/');
    let node: unknown = rootSchema;
    for (const part of parts) node = (node as Record<string, unknown>)?.[part];
    return (node ?? {}) as Schema;
  };
  const typeOf = (value: unknown): string => {
    if (value === null) return 'null';
    if (Array.isArray(value)) return 'array';
    if (typeof value === 'number') return Number.isInteger(value) ? 'integer' : 'number';
    return typeof value;
  };
  const matchesType = (value: unknown, expected: unknown): boolean => {
    const types = Array.isArray(expected) ? expected : [expected];
    const actual = typeOf(value);
    return types.some(
      (type) => type === actual || (type === 'number' && actual === 'integer'),
    );
  };
  const visit: Validator = (value, schema, path) => {
    const local: string[] = [];
    if (typeof schema.$ref === 'string') {
      local.push(...visit(value, resolveRef(schema.$ref), path));
    }
    if (schema.type !== undefined && !matchesType(value, schema.type)) {
      local.push(`${path}: expected ${String(schema.type)}, got ${typeOf(value)}`);
      return local;
    }
    if ('const' in schema && value !== schema.const) {
      local.push(`${path}: expected const ${JSON.stringify(schema.const)}`);
    }
    if (Array.isArray(schema.enum) && !schema.enum.includes(value)) {
      local.push(`${path}: not in enum`);
    }
    if (typeof value === 'string') {
      if (typeof schema.minLength === 'number' && value.length < schema.minLength) {
        local.push(`${path}: too short`);
      }
      if (typeof schema.maxLength === 'number' && value.length > schema.maxLength) {
        local.push(`${path}: too long`);
      }
      if (typeof schema.pattern === 'string' && !new RegExp(schema.pattern).test(value)) {
        local.push(`${path}: pattern mismatch`);
      }
    }
    if (typeof value === 'number') {
      if (typeof schema.minimum === 'number' && value < schema.minimum) {
        local.push(`${path}: below minimum`);
      }
      if (typeof schema.maximum === 'number' && value > schema.maximum) {
        local.push(`${path}: above maximum`);
      }
    }
    if (Array.isArray(value)) {
      if (typeof schema.maxItems === 'number' && value.length > schema.maxItems) {
        local.push(`${path}: too many items`);
      }
      if (schema.items && typeof schema.items === 'object') {
        value.forEach((item, index) => {
          local.push(...visit(item, schema.items as Schema, `${path}[${index}]`));
        });
      }
    }
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      const record = value as Record<string, unknown>;
      if (Array.isArray(schema.required)) {
        for (const key of schema.required) {
          if (!(key in record)) local.push(`${path}: missing ${key}`);
        }
      }
      if (typeof schema.maxProperties === 'number' && Object.keys(record).length > schema.maxProperties) {
        local.push(`${path}: too many properties`);
      }
      if (schema.propertyNames && typeof schema.propertyNames === 'object') {
        for (const key of Object.keys(record)) {
          local.push(...visit(key, schema.propertyNames as Schema, `${path}.${key}`));
        }
      }
      const properties = (schema.properties ?? {}) as Record<string, Schema>;
      for (const [key, child] of Object.entries(record)) {
        if (properties[key]) {
          local.push(...visit(child, properties[key], `${path}.${key}`));
        } else if (schema.additionalProperties === false) {
          local.push(`${path}: additional property ${key}`);
        } else if (schema.additionalProperties && typeof schema.additionalProperties === 'object') {
          local.push(
            ...visit(child, schema.additionalProperties as Schema, `${path}.${key}`),
          );
        }
      }
    }
    if (Array.isArray(schema.allOf)) {
      for (const branch of schema.allOf) {
        local.push(...visit(value, branch as Schema, path));
      }
    }
    if (Array.isArray(schema.anyOf)) {
      const branchErrors = (schema.anyOf as Schema[]).map((branch) => visit(value, branch, path));
      if (branchErrors.every((list) => list.length > 0)) local.push(`${path}: anyOf failed`);
    }
    if (Array.isArray(schema.oneOf)) {
      const matches = (schema.oneOf as Schema[]).filter(
        (branch) => visit(value, branch, path).length === 0,
      );
      if (matches.length !== 1) local.push(`${path}: oneOf matched ${matches.length}`);
    }
    return local;
  };
  return (value, schema, path) => {
    errors.length = 0;
    return visit(value, schema, path);
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  scrollIntoViewMock.mockReset();
  Object.defineProperty(Element.prototype, 'scrollIntoView', {
    configurable: true,
    value: scrollIntoViewMock,
  });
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
  api.getPersonaBootstrap.mockResolvedValue({ default: defaultRow, personas: [general] });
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

describe('Persona editor polish (plan 253 decision 3)', () => {
  it('shows an immutable key/ID subtitle, description counter and source/custom/reset indicator', async () => {
    const user = userEvent.setup();
    renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');

    expect(screen.getByTestId('persona-key-subtitle')).toHaveTextContent('Key: general');
    expect(screen.getByTestId('persona-key-subtitle')).toHaveTextContent('ID: general');
    expect(screen.queryByDisplayValue('general')).not.toBeInTheDocument();
    expect(screen.getByTestId('persona-description-counter')).toHaveTextContent(
      `${'Balanced help.'.length} / 120 characters`,
    );
    expect(screen.getByTestId('persona-description-source')).toHaveTextContent('Source');

    const description = screen.getByLabelText('Description');
    await user.clear(description);
    await user.type(description, 'Custom text');
    expect(screen.getByTestId('persona-description-counter')).toHaveTextContent('11 / 120 characters');
    expect(screen.getByTestId('persona-description-custom')).toHaveTextContent('Custom');

    await user.click(screen.getByRole('button', { name: 'Reset to source' }));
    expect(screen.getByLabelText('Description')).toHaveValue('Balanced help.');
    expect(screen.getByTestId('persona-description-source')).toHaveTextContent('Source');
  });

  it('shows Custom for hand-authored descriptions (including empty) with no source fallback and no reset claim', async () => {
    for (const description of ['Hand-authored copy.', '']) {
      api.getPersonaForScope.mockResolvedValue(
        personaWith({ source_description: null, description }),
      );
      const rendered = renderEditor();
      await screen.findByPlaceholderText('e.g. Ward handoff');
      expect(rendered.getByTestId('persona-description-custom')).toHaveTextContent('Custom');
      expect(rendered.queryByTestId('persona-description-source')).not.toBeInTheDocument();
      expect(
        rendered.queryByRole('button', { name: 'Reset to source' }),
      ).not.toBeInTheDocument();
      rendered.unmount();
    }
  });

  it('keeps a sticky footer state matrix with invalid/pristine/dirty/saving/saved and conflict explanations', async () => {
    const user = userEvent.setup();
    api.updatePersonaForScope.mockResolvedValue({ ...general, name: 'General assistant 2' });
    renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');

    const footer = screen.getByTestId('persona-sticky-footer');
    expect(footer).toHaveClass('sticky', 'bottom-0');
    const save = screen.getByRole('button', { name: 'Save changes' });
    expect(save).toBeDisabled();
    expect(save).toHaveAccessibleDescription('No changes to save.');
    expect(save).toHaveAttribute('aria-describedby', 'persona-save-explanation');

    const name = screen.getByPlaceholderText('e.g. Ward handoff');
    await user.type(name, ' 2');
    expect(screen.getByTestId('persona-unsaved-badge')).toHaveTextContent('Unsaved changes');
    expect(save).toBeEnabled();
    expect(save).toHaveAccessibleDescription('You have unsaved changes.');

    await user.click(save);
    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled());
    expect(screen.getByRole('button', { name: 'Save changes' })).toHaveAccessibleDescription('Saved');
  });

  it('disables Save & Create with an explanation while invalid and still surfaces Ctrl+S validation', async () => {
    renderEditor('/settings/personas/new');
    await screen.findByPlaceholderText('e.g. Ward handoff');

    const save = screen.getByRole('button', { name: 'Save & Create' });
    expect(save).toBeDisabled();
    expect(save).toHaveAccessibleDescription('Enter a name.');
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    expect(api.createPersonaForScope).not.toHaveBeenCalled();
    expect(screen.getAllByText('Enter a name.').length).toBeGreaterThan(0);
  });

  it('disables saving on draft conflict and offers retry', async () => {
    const user = userEvent.setup();
    api.updatePersonaForScope.mockRejectedValueOnce({
      response: {
        status: 409,
        data: { detail: { code: 'draft_conflict', message: 'conflict' } },
      },
    });
    api.personaErrorDetail.mockReturnValueOnce({
      code: 'draft_conflict',
      message: 'conflict',
      fields: [],
    });
    renderEditor();
    const name = await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.type(name, '!');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    expect(
      (await screen.findAllByText('The persona changed elsewhere. Reload and try again.')).length,
    ).toBeGreaterThan(0);
    const save = screen.getByRole('button', { name: 'Save changes' });
    expect(save).toBeDisabled();
    expect(save).toHaveAccessibleDescription(
      'The persona changed elsewhere. Reload and try again.',
    );
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(api.getPersonaForScope).toHaveBeenCalledTimes(2));
  });

  it('confirms reset of unsaved changes and preserves the discard-on-back guard', async () => {
    const user = userEvent.setup();
    renderEditor();
    const name = await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.type(name, ' edited');

    await user.click(screen.getByRole('button', { name: 'Reset' }));
    expect(await screen.findByText('Reset unsaved changes?')).toBeInTheDocument();
    const confirm = screen.getAllByRole('button', { name: 'Reset' });
    await user.click(confirm[confirm.length - 1]);
    expect(screen.getByPlaceholderText('e.g. Ward handoff')).toHaveValue('General assistant');
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();

    await user.type(screen.getByPlaceholderText('e.g. Ward handoff'), ' edited');
    await user.click(screen.getByRole('button', { name: 'Back to personas' }));
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Stay' }));
    expect(screen.getByPlaceholderText('e.g. Ward handoff')).toHaveValue('General assistant edited');
  });

  it('renders expandable summary rows with aria-expanded, +N overflow, keyboard Enter/Space and hash deep links', async () => {
    const user = userEvent.setup();
    api.getPersonaLocales.mockResolvedValue([
      {
        id: 'l1',
        locale: 'en',
        revision: 1,
        name: 'General assistant',
        description: 'Balanced help.',
        language_notes: '',
        status: 'published',
        source: 'authored',
        source_hash: '',
        reviewed_by: null,
        reviewed_at: null,
        content_hash: 'h',
      },
      {
        id: 'l2',
        locale: 'el',
        revision: 1,
        name: 'Γενικός βοηθός',
        description: '',
        language_notes: '',
        status: 'draft',
        source: 'authored',
        source_hash: '',
        reviewed_by: null,
        reviewed_at: null,
        content_hash: 'h',
      },
      {
        id: 'l3',
        locale: 'fr',
        revision: 1,
        name: 'Assistant général',
        description: '',
        language_notes: '',
        status: 'draft',
        source: 'authored',
        source_hash: '',
        reviewed_by: null,
        reviewed_at: null,
        content_hash: 'h',
      },
    ]);
    renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');

    const locales = screen.getByRole('button', { name: /Languages & locales/ });
    expect(locales).toHaveAttribute('aria-expanded', 'true');
    expect(locales).toHaveTextContent('3 localized');
    expect(locales).toHaveTextContent('+1');
    expect(screen.getByRole('button', { name: /Tools/ })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('button', { name: /Tools/ })).toHaveTextContent('2 available');

    const rules = screen.getByRole('button', { name: /Tool rules/ });
    expect(rules).toHaveAttribute('aria-expanded', 'false');
    rules.focus();
    await user.keyboard(' ');
    expect(rules).toHaveAttribute('aria-expanded', 'true');
    expect(document.getElementById('persona-section-tool_rules-content')).toHaveTextContent(
      'get_patient_summary',
    );

    const generation = screen.getByRole('button', { name: /Generation/ });
    expect(generation).toHaveAttribute('aria-expanded', 'false');
    generation.focus();
    await user.keyboard('{Enter}');
    expect(generation).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('No custom generation settings are stored.')).toBeInTheDocument();

    // Deep linkable section hash expands the target row on load and scrolls it into view.
    const deep = renderEditor('/settings/personas/general#persona-section-generation');
    await waitFor(() =>
      expect(within(deep.container).getByRole('button', { name: /Generation/ })).toHaveAttribute(
        'aria-expanded',
        'true',
      ),
    );
    await waitFor(() => expect(scrollIntoViewMock).toHaveBeenCalled());
    expect(document.getElementById('persona-section-generation')).toBeInTheDocument();
    expect(document.getElementById('persona-section-changes')).not.toBeInTheDocument();
  });

  it('scrolls the section on toggle and supports the version-history hash id', async () => {
    const user = userEvent.setup();
    const tenantPersona = {
      ...general,
      scope: 'tenant' as const,
      user_id: null,
      tenant_id: 't1',
    };
    api.getPersonaForScope.mockResolvedValue(tenantPersona);
    renderEditor('/admin/tenant/personas/general', 'tenant');
    await screen.findByPlaceholderText('e.g. Ward handoff');
    const rules = screen.getByRole('button', { name: /Tool rules/ });
    await user.click(rules);
    expect(rules).toHaveAttribute('aria-expanded', 'true');
    await waitFor(() => expect(scrollIntoViewMock).toHaveBeenCalled());

    scrollIntoViewMock.mockReset();
    const history = renderEditor(
      '/admin/tenant/personas/general#persona-section-history',
      'tenant',
    );
    await waitFor(() =>
      expect(within(history.container).getByTestId('persona-history-section')).toHaveFocus(),
    );
    await waitFor(() => expect(scrollIntoViewMock).toHaveBeenCalled());
    expect(
      within(history.container).getByTestId('persona-history-section').id,
    ).toBe('persona-section-history');
  });

  it('opens the unsaved prompt diff from View changes', async () => {
    const user = userEvent.setup();
    renderEditor();
    const prompt = await screen.findByLabelText('Instructions');
    await user.clear(prompt);
    await user.type(prompt, 'Clarified prompt');
    const compare = screen.getByRole('button', { name: 'View changes' });
    expect(compare).toHaveAttribute('aria-expanded', 'false');
    await user.click(compare);
    expect(compare).toHaveAttribute('aria-expanded', 'true');
    const diff = document.getElementById('persona-unsaved-diff');
    expect(diff).toBeInTheDocument();
    expect(diff).toHaveTextContent('Change 1 of 1');
    expect(screen.getAllByText('Instructions').length).toBeGreaterThan(0);
  });

  it('shows a contract-valid Preview JSON with copy announcement and no internal fields', async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });
    renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');

    const row = screen.getByRole('button', { name: /Preview JSON/ });
    expect(row).toHaveAttribute('aria-expanded', 'false');
    await user.click(row);
    expect(row).toHaveAttribute('aria-expanded', 'true');
    const pre = screen.getByTestId('persona-preview-json');
    const payload = JSON.parse(pre.textContent ?? '{}');

    expectValidPersonaPack(payload);
    const serialized = pre.textContent ?? '';
    for (const internal of ['draft_hash', 'seed_key', 'media_omitted', 'has_draft', 'current_version', 'api_key']) {
      expect(serialized).not.toContain(internal);
    }

    await user.click(screen.getByRole('button', { name: 'Copy JSON' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(serialized));
    expect(await screen.findByText('Copied JSON to the clipboard.')).toBeInTheDocument();
  });

  it('uploads an avatar to the media endpoint, displays the asset and sends asset refs in the payload', async () => {
    const user = userEvent.setup();
    const assetId = 'e'.repeat(64);
    api.uploadPersonaMedia.mockResolvedValue({
      asset_id: assetId,
      kind: 'avatar',
      url: `/api/v1/personas/media/${assetId}`,
      thumb_url: `/api/v1/personas/media/${assetId}/thumb`,
      width: 128,
      height: 128,
      bytes: 1024,
      content_type: 'image/webp',
      sha256: assetId,
    });
    const { container } = renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');

    const picker = container.querySelector('[data-as="persona-avatar-picker"]') as HTMLElement;
    const input = picker.querySelector('input[type="file"]') as HTMLInputElement;
    const bytes = new Uint8Array(24);
    bytes.set([137, 80, 78, 71, 13, 10, 26, 10]);
    const view = new DataView(bytes.buffer);
    view.setUint32(16, 64);
    view.setUint32(20, 64);
    const file = new File([bytes], 'avatar.png', { type: 'image/png' });
    fireEvent.change(input, { target: { files: [file] } });

    await user.click(await screen.findByRole('button', { name: 'Apply crop' }));
    await waitFor(() => expect(api.uploadPersonaMedia).toHaveBeenCalledTimes(1));
    expect(api.uploadPersonaMedia.mock.calls[0][0]).toBe('avatar');
    await waitFor(() =>
      expect(picker.querySelector('img')?.getAttribute('src')).toBe(
        `/api/v1/personas/media/${assetId}`,
      ),
    );

    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.avatar).toEqual({
      asset_id: assetId,
      url: `/api/v1/personas/media/${assetId}`,
    });
  });

  it('uploads a tag logo through the media endpoint and sends tag asset refs in the payload', async () => {
    const user = userEvent.setup();
    const assetId = '7'.repeat(64);
    api.uploadPersonaMedia.mockResolvedValue({
      asset_id: assetId,
      kind: 'tag',
      url: `/api/v1/personas/media/${assetId}`,
      thumb_url: `/api/v1/personas/media/${assetId}/thumb`,
      width: 64,
      height: 64,
      bytes: 512,
      content_type: 'image/webp',
      sha256: assetId,
    });
    const { container } = renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');
    await user.click(screen.getByRole('button', { name: 'Add tag' }));
    await user.type(await screen.findByLabelText('Label 1'), 'ward');
    const tagRow = container.querySelector('[data-as="persona-tag-row"]') as HTMLElement;
    const input = tagRow.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(['fake'], 'logo.png', { type: 'image/png' });
    fireEvent.change(input, { target: { files: [file] } });

    await user.click(await screen.findByRole('button', { name: 'Apply crop' }));
    await waitFor(() => expect(api.uploadPersonaMedia).toHaveBeenCalledTimes(1));
    expect(api.uploadPersonaMedia.mock.calls[0][0]).toBe('tag');
    await waitFor(() =>
      expect(tagRow.querySelector('img')?.getAttribute('src')).toBe(
        `/api/v1/personas/media/${assetId}/thumb`,
      ),
    );
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.tags).toEqual([
      {
        label: 'ward',
        asset_id: assetId,
        url: `/api/v1/personas/media/${assetId}`,
      },
    ]);
  });

  it('falls back to the client data_url encode path when the upload endpoint is disabled or fails', async () => {
    const user = userEvent.setup();
    api.uploadPersonaMedia.mockRejectedValue({
      response: {
        status: 503,
        data: { detail: { code: 'media_upload_disabled', message: 'disabled' } },
      },
    });
    const originalImage = globalThis.Image;
    const originalGetContext = HTMLCanvasElement.prototype.getContext;
    const originalToDataURL = HTMLCanvasElement.prototype.toDataURL;
    class FakeImage {
      naturalWidth = 64;
      naturalHeight = 64;
      width = 64;
      height = 64;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      set src(_value: string) {
        queueMicrotask(() => this.onload?.());
      }
    }
    Object.defineProperty(globalThis, 'Image', {
      configurable: true,
      value: FakeImage,
    });
    HTMLCanvasElement.prototype.getContext = vi.fn(() => ({ drawImage: vi.fn() })) as never;
    HTMLCanvasElement.prototype.toDataURL = vi.fn(
      () => 'data:image/webp;base64,UklGRg==',
    ) as never;
    try {
      const { container } = renderEditor();
      await screen.findByPlaceholderText('e.g. Ward handoff');
      const picker = container.querySelector('[data-as="persona-avatar-picker"]') as HTMLElement;
      const input = picker.querySelector('input[type="file"]') as HTMLInputElement;
      const file = new File(['fake'], 'avatar.png', { type: 'image/png' });
      fireEvent.change(input, { target: { files: [file] } });

      await user.click(await screen.findByRole('button', { name: 'Apply crop' }));
      await waitFor(() => expect(api.uploadPersonaMedia).toHaveBeenCalledTimes(1));
      await waitFor(() =>
        expect(picker.querySelector('img')?.getAttribute('src')).toBe(
          'data:image/webp;base64,UklGRg==',
        ),
      );
      fireEvent.keyDown(window, { key: 's', ctrlKey: true });
      await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
      const payload = api.updatePersonaForScope.mock.calls[0][2];
      expect(payload.avatar).toEqual({ data_url: 'data:image/webp;base64,UklGRg==' });
    } finally {
      Object.defineProperty(globalThis, 'Image', {
        configurable: true,
        value: originalImage,
      });
      HTMLCanvasElement.prototype.getContext = originalGetContext;
      HTMLCanvasElement.prototype.toDataURL = originalToDataURL;
    }
  });

  it('surfaces typed upload errors for validation, auth, rate-limit and server failures without fallback', async () => {
    for (const { status, code, message } of [
      {
        status: 422,
        code: 'avatar_invalid',
        message: 'The server rejected this image. Check the file type and size and try again.',
      },
      {
        status: 401,
        code: 'unauthorized',
        message:
          'You do not have permission to upload persona media. Sign in again or contact an administrator.',
      },
      {
        status: 429,
        code: 'rate_limited',
        message: 'Too many uploads. Wait a moment and try again.',
      },
      {
        status: 500,
        code: 'internal_error',
        message: 'The server could not process the upload. Try again later.',
      },
    ]) {
      api.uploadPersonaMedia.mockReset();
      api.uploadPersonaMedia.mockRejectedValue({
        response: { status, data: { detail: { code, message } } },
      });
      api.updatePersonaForScope.mockClear();
      const user = userEvent.setup();
      const { container, unmount } = renderEditor();
      await screen.findByPlaceholderText('e.g. Ward handoff');
      const picker = container.querySelector('[data-as="persona-avatar-picker"]') as HTMLElement;
      const input = picker.querySelector('input[type="file"]') as HTMLInputElement;
      const file = new File(['fake'], 'avatar.png', { type: 'image/png' });
      fireEvent.change(input, { target: { files: [file] } });
      await user.click(await screen.findByRole('button', { name: 'Apply crop' }));
      expect(await screen.findByTestId('persona-upload-error')).toHaveTextContent(message);
      expect(picker.querySelector('img')).not.toBeInTheDocument();
      await user.type(screen.getByPlaceholderText('e.g. Ward handoff'), '!');
      fireEvent.keyDown(window, { key: 's', ctrlKey: true });
      await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
      const payload = api.updatePersonaForScope.mock.calls[0][2];
      expect(payload.avatar).toBeNull();
      unmount();
    }
  });

  it('builds schema-valid previews for dirty drafts, creates, tenant/system scopes and engines', () => {
    const base = personaWith({
      description: 'Balanced help.',
      avatar: null,
      tags: [],
      source_description: null,
      created_by: 'author-1',
      current_version: {
        ...general.current_version!,
        prompt_template: 'Hello {{user.first_name}}',
        language_notes: '',
        response_language: 'auto',
        default_locale: 'en',
        generation_config: {},
        skill_defaults: [],
        tool_rules: [],
        variables_schema: {},
        template_engine: 'restricted',
      },
    });
    const draft = draftFromPersona(base, []);
    const pristine = buildPersonaPackPreview(draft, base, 'user');
    expectValidPersonaPack(pristine);
    expect(pristine.version).toMatchObject({
      content_hash: 'f1083c3781b6153471411710ba583ffe78e296e56dfef6e58c6b6a1d06c760ee',
    });
    expect(pristine.persona).toMatchObject({
      key: 'general',
      created_by: 'author-1',
    });

    draft.name = 'Ward handoff';
    draft.description = 'Read-only summaries';
    draft.icon = 'heart-pulse';
    draft.accent = 'success';
    draft.prompt_template = 'Hello {{user.first_name}}, today is {{today}}.';
    draft.language_notes = 'Be concise.';
    draft.response_language = 'auto';
    draft.default_locale = 'en';
    draft.tool_rules = { get_patient_summary: 'allow', search_medications: 'deny' };
    draft.tags = [{ label: 'Cardiology', icon: 'heart' }];
    draft.locale_variants = {
      el: {
        name: 'Παράδοση βάρδιας',
        description: 'Περίληψη',
        language_notes: '',
        source: 'authored',
        status: 'draft',
      },
    };
    const richPersona = personaWith({
      ...base,
      key: 'ward-handoff',
      name: 'Ward handoff',
      description: 'Read-only summaries',
      icon: 'heart-pulse',
      accent: 'success',
      avatar: null,
      tags: [],
      current_version: {
        ...base.current_version!,
        prompt_template: 'Hello {{user.first_name}}, today is {{today}}.',
        language_notes: 'Be concise.',
        generation_config: { temperature: 0.7, max_tokens: 1024, stop: ['END'] },
        skill_defaults: [
          {
            skill_key: 'clinical-summary',
            skill_version_id: null,
            activation: 'always',
            variables: { lang: 'en' },
            priority: 1,
          },
        ],
        tool_rules: [
          { tool_key: 'get_patient_summary', mode: 'allow' },
          { tool_key: 'search_medications', mode: 'deny' },
        ],
      },
    });
    draft.avatar = null;
    draft.avatar_asset = null;
    const rich = buildPersonaPackPreview(draft, richPersona, 'user');
    expectValidPersonaPack(rich);
    expect(rich.version).toMatchObject({
      content_hash: '6c52bed30e79db234eef7d7a761f33ca580be437fb8e663f8c34144640c3cb0a',
    });
    expect((rich.version as { variables_schema: Record<string, unknown> }).variables_schema).toMatchObject({
      today: { type: 'string', required: false, description: '' },
    });

    draft.prompt_template = 'Hello {{user.first_name}} {{patient.name}} {{today}}';
    const unknownToken = buildPersonaPackPreview(draft, richPersona, 'user');
    expectValidPersonaPack(unknownToken);
    const projected = (
      unknownToken.version as { variables_schema: Record<string, unknown> }
    ).variables_schema;
    expect(projected).toMatchObject({
      'user.first_name': { type: 'string', required: false, description: '' },
      today: { type: 'string', required: false, description: '' },
    });
    expect(projected['patient.name']).toBeUndefined();
    expect((rich.persona as { tags: unknown[] }).tags).toEqual([
      { label: 'Cardiology', icon: 'heart' },
    ]);

    const userNew = buildPersonaPackPreview(
      { ...emptyDraft(), name: 'Ärzte Team', description: 'Neu' },
      null,
      'user',
    );
    expectValidPersonaPack(userNew);
    expect(userNew.persona).toMatchObject({
      key: 'arzte-team',
      status: 'published',
      created_by: null,
    });
    const tenantNew = buildPersonaPackPreview(
      { ...emptyDraft(), name: 'Ward handoff' },
      null,
      'tenant',
    );
    expectValidPersonaPack(tenantNew);
    expect(tenantNew.persona).toMatchObject({
      key: 'ward-handoff',
      status: 'draft',
      tenant_ref: 'current-tenant',
      user_ref: null,
    });
    const systemNew = buildPersonaPackPreview(
      { ...emptyDraft(), name: '医生助手' },
      null,
      'system',
    );
    expectValidPersonaPack(systemNew);
    expect(systemNew.persona).toMatchObject({
      key: 'p-persona',
      status: 'draft',
      tenant_ref: null,
      user_ref: null,
    });

    const systemSeed = personaWith({
      ...base,
      scope: 'system',
      tenant_id: null,
      user_id: null,
      current_version: { ...base.current_version!, template_engine: 'jinja_sandboxed' },
    });
    const systemDraft = draftFromPersona(systemSeed, []);
    const systemPreview = buildPersonaPackPreview(systemDraft, systemSeed, 'system');
    expectValidPersonaPack(systemPreview);
    expect((systemPreview.version as { template_engine: string }).template_engine).toBe(
      'jinja_sandboxed',
    );

    const tenantEngine = personaWith({
      ...base,
      scope: 'tenant',
      user_id: null,
      current_version: { ...base.current_version!, template_engine: 'jinja_sandboxed' },
    });
    const tenantPreview = buildPersonaPackPreview(
      draftFromPersona(tenantEngine, []),
      tenantEngine,
      'tenant',
    );
    expectValidPersonaPack(tenantPreview);
    expect((tenantPreview.version as { template_engine: string }).template_engine).toBe(
      'restricted',
    );
  });

  it('matches backend slugify_key for non-ASCII and edge names', () => {
    expect(slugifyPersonaKey('Ward Handoff')).toBe('ward-handoff');
    expect(slugifyPersonaKey('  Ärzte  Team ')).toBe('arzte-team');
    expect(slugifyPersonaKey('Straße')).toBe('strasse');
    expect(slugifyPersonaKey('Ομάδα Υγείας')).toBe('p-persona');
    expect(slugifyPersonaKey('医生助手')).toBe('p-persona');
    expect(slugifyPersonaKey('ab')).toBe('ab');
    expect(slugifyPersonaKey('a')).toBe('a-persona');
    expect(slugifyPersonaKey('---')).toBe('p-persona');
    expect(slugifyPersonaKey('A'.repeat(70))).toBe('a'.repeat(64));
  });

  it('removes an existing asset avatar and clears the asset ref on save', async () => {
    const user = userEvent.setup();
    const assetId = 'f'.repeat(64);
    api.getPersonaForScope.mockResolvedValue({
      ...general,
      avatar: { asset_id: assetId, url: `/api/v1/personas/media/${assetId}` },
      tags: [
        {
          label: 'ward',
          asset_id: '9'.repeat(64),
          url: `/api/v1/personas/media/${'9'.repeat(64)}/thumb`,
        },
      ],
    });
    const { container } = renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');
    expect(
      [...container.querySelectorAll('[data-as="persona-tag-chip"] img')].map((img) =>
        img.getAttribute('src'),
      ),
    ).toContain(`/api/v1/personas/media/${'9'.repeat(64)}/thumb`);
    const picker = container.querySelector('[data-as="persona-avatar-picker"]') as HTMLElement;
    await waitFor(() =>
      expect(picker.querySelector('img')?.getAttribute('src')).toBe(
        `/api/v1/personas/media/${assetId}`,
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Remove avatar' }));
    expect(picker.querySelector('img')).not.toBeInTheDocument();
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    await waitFor(() => expect(api.updatePersonaForScope).toHaveBeenCalled());
    const payload = api.updatePersonaForScope.mock.calls[0][2];
    expect(payload.avatar).toBeNull();
    expect(payload.tags).toEqual([
      {
        label: 'ward',
        asset_id: '9'.repeat(64),
        url: `/api/v1/personas/media/${'9'.repeat(64)}`,
      },
    ]);
  });

  it('keeps calm tokens, AI settings link, 44px targets and no axe violations across expanded sections', async () => {
    const user = userEvent.setup();
    const { container } = renderEditor();
    await screen.findByPlaceholderText('e.g. Ward handoff');
    const link = screen.getByRole('link', { name: /AI settings/ });
    expect(link).toHaveAttribute('href', '/settings/ai-config');
    expect(screen.getByRole('heading', { name: 'Uses your configured chat model / task assignment' })).toBeInTheDocument();
    expect(container.querySelector('[data-testid="persona-sticky-footer"]')).toHaveClass(
      'bg-[var(--as-surface)]/95',
    );
    expect(screen.getByRole('button', { name: 'Save changes' })).toHaveClass('max-sm:min-h-11');
    expect(screen.getByTestId('persona-editor-user')).toHaveClass('min-w-0');
    await user.click(screen.getByRole('button', { name: /Preview JSON/ }));
    await user.click(screen.getByRole('button', { name: 'View changes' }));
    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });
});
