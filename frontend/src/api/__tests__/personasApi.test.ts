import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
const patch = vi.hoisted(() => vi.fn());
const put = vi.hoisted(() => vi.fn());
const del = vi.hoisted(() => vi.fn());

vi.mock('../axios', () => ({
  default: { get, post, patch, put, delete: del },
}));

import {
  createPersonaForScope,
  discardPersonaDraft,
  duplicatePersonaForScope,
  publishPersona,
  restorePersonaVersion,
  reviewPersonaLocale,
  updatePersonaForScope,
  type Persona,
  type PersonaLocale,
} from '../personas';
import {
  draftFromPersona,
  draftToPayload,
} from '../../components/settings/personas/personaEditorModel';

const AVATAR = 'data:image/png;base64,iVBORw0KGgo=';
const TAG_IMAGE = 'data:image/webp;base64,UklGRg==';

function makePersona(overrides: Partial<Persona> = {}): Persona {
  return {
    id: 'p1',
    key: 'ward-handoff',
    seed_key: null,
    scope: 'tenant',
    tenant_id: 't1',
    user_id: null,
    name: 'Ward handoff',
    description: 'Read-only handoff.',
    icon: 'heart-pulse',
    accent: 'primary',
    avatar: { data_url: AVATAR },
    tags: [{ label: 'ward', icon: 'heart-pulse', image_url: TAG_IMAGE }],
    default_locale: 'en',
    status: 'published',
    copyable: true,
    forked_from_id: null,
    current_version_id: 'v1',
    has_draft: true,
    draft_revision: 2,
    draft_hash: 'hash-1',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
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
      content_hash: 'hash-1',
      published_at: null,
      created_at: '2026-01-01T00:00:00Z',
      tool_rules: [{ tool_key: 'get_patient_summary', mode: 'allow' }],
      skill_defaults: [],
    },
    ...overrides,
  };
}

describe('persona API payload contract (no persona-module mocks)', () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
    patch.mockReset();
    put.mockReset();
    del.mockReset();
  });

  it('maps API snake_case avatar/tags to the draft and back with default_locale', () => {
    const locales: PersonaLocale[] = [
      {
        id: 'l1',
        locale: 'el',
        revision: 2,
        name: 'Παράδοση βάρδιας',
        description: '',
        language_notes: '',
        status: 'needs-review',
        source: 'machine',
        source_hash: 'src',
        reviewed_by: null,
        reviewed_at: null,
        content_hash: 'lh',
      },
    ];
    const draft = draftFromPersona(makePersona(), locales);
    expect(draft.avatar).toBe(AVATAR);
    expect(draft.default_locale).toBe('en');
    expect(draft.tags).toEqual([
      { label: 'ward', icon: 'heart-pulse', image_url: TAG_IMAGE },
    ]);

    const payload = draftToPayload(draft, {
      toolRulesTouched: true,
      localeVariantsTouched: true,
      expectedDraftRevision: 2,
    });
    expect(payload).toMatchObject({
      name: 'Ward handoff',
      default_locale: 'en',
      avatar: { data_url: AVATAR },
      tags: [{ label: 'ward', icon: 'heart-pulse', image_url: TAG_IMAGE }],
      expected_draft_revision: 2,
    });
    expect(payload).not.toHaveProperty('template_engine');
    expect(payload.locale_variants).toEqual([
      {
        locale: 'el',
        name: 'Παράδοση βάρδιας',
        description: '',
        language_notes: '',
      },
    ]);
  });

  it('PATCH update omits template_engine and sends the exact snake_case payload', async () => {
    const persona = makePersona();
    const draft = draftFromPersona(persona);
    const payload = draftToPayload(draft, {
      toolRulesTouched: false,
      localeVariantsTouched: false,
      expectedDraftRevision: 2,
    });
    patch.mockResolvedValue({ data: persona });

    await updatePersonaForScope('tenant', 'p1', payload);

    expect(patch).toHaveBeenCalledTimes(1);
    const [url, body] = patch.mock.calls[0];
    expect(url).toBe('/admin/personas/p1');
    expect(body).not.toHaveProperty('template_engine');
    expect(body).toMatchObject({
      name: 'Ward handoff',
      default_locale: 'en',
      avatar: { data_url: AVATAR },
      tags: [{ label: 'ward', icon: 'heart-pulse', image_url: TAG_IMAGE }],
      expected_draft_revision: 2,
    });
  });

  it('create carries the server-assigned restricted engine and mandatory default_locale', async () => {
    const persona = makePersona();
    const draft = draftFromPersona(persona);
    const payload = draftToPayload(draft, {
      toolRulesTouched: false,
      localeVariantsTouched: false,
    });
    post.mockResolvedValue({ data: persona });

    await createPersonaForScope('tenant', {
      ...payload,
      template_engine: 'restricted',
    });

    expect(post).toHaveBeenCalledWith('/admin/personas', {
      ...payload,
      template_engine: 'restricted',
    });
  });

  it('publish sends expected_hash, change note and expected_revision', async () => {
    post.mockResolvedValue({ data: makePersona().current_version });
    await publishPersona('tenant', 'p1', 'hash-1', 'Clarified tone', 2);
    expect(post).toHaveBeenCalledWith('/admin/personas/p1/publish', {
      expected_hash: 'hash-1',
      expected_revision: 2,
      change_note: 'Clarified tone',
    });
  });

  it('discard, restore, duplicate and locale review use the scoped endpoints', async () => {
    del.mockResolvedValue({ data: makePersona({ has_draft: false }) });
    post.mockResolvedValue({ data: { id: 'v2' } });
    get.mockResolvedValue({ data: [] });

    await discardPersonaDraft('tenant', 'p1');
    expect(del).toHaveBeenCalledWith('/admin/personas/p1/draft');

    await restorePersonaVersion('tenant', 'p1', 'v0');
    expect(post).toHaveBeenCalledWith('/admin/personas/p1/restore', {
      version_id: 'v0',
    });

    await duplicatePersonaForScope('tenant', 'p1');
    expect(post).toHaveBeenCalledWith('/admin/personas/p1/duplicate', {});

    await reviewPersonaLocale('tenant', 'p1', 'el', true);
    expect(post).toHaveBeenCalledWith('/admin/personas/p1/locales/el/review', {
      reviewed: true,
    });
  });
});
