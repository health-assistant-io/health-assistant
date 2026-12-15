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

    // Deep linkable section hash expands the target row on load.
    const deep = renderEditor('/settings/personas/general#persona-section-generation');
    await waitFor(() =>
      expect(within(deep.container).getByRole('button', { name: /Generation/ })).toHaveAttribute(
        'aria-expanded',
        'true',
      ),
    );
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

    const schemaPath = join(
      dirname(fileURLToPath(import.meta.url)),
      '../../../../../../contracts/personas/persona.schema.json',
    );
    const schema = JSON.parse(readFileSync(schemaPath, 'utf8')) as Schema;
    const validate = makeValidator(schema);
    expect(validate(payload, schema, '$')).toEqual([]);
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
