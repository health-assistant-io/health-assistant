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
  PERSONA_MEDIA_RAW_MAX_BYTES,
  PersonaMediaUploadError,
  createPersonaForScope,
  discardPersonaDraft,
  duplicatePersonaForScope,
  isPersonaMediaFallbackError,
  localizePersona,
  personaMediaErrorCode,
  publishPersona,
  restorePersonaVersion,
  reviewPersonaLocale,
  updatePersonaForScope,
  uploadPersonaMedia,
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
        source: 'machine',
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

  it('maps contract asset refs through draft and payload without losing data_url compatibility', () => {
    const assetId = 'a'.repeat(64);
    const tagAssetId = 'b'.repeat(64);
    const assetPersona = makePersona({
      avatar: { asset_id: assetId, url: `/api/v1/personas/media/${assetId}` },
      tags: [
        {
          label: 'ward',
          asset_id: tagAssetId,
          url: `/api/v1/personas/media/${tagAssetId}/thumb`,
        },
      ],
    });
    const draft = draftFromPersona(assetPersona);
    expect(draft.avatar).toBeNull();
    expect(draft.avatar_asset).toEqual({
      asset_id: assetId,
      url: `/api/v1/personas/media/${assetId}`,
    });
    expect(draft.tags).toEqual([
      {
        label: 'ward',
        asset_id: tagAssetId,
        url: `/api/v1/personas/media/${tagAssetId}`,
      },
    ]);

    const payload = draftToPayload(draft, {
      toolRulesTouched: false,
      localeVariantsTouched: false,
    });
    expect(payload.avatar).toEqual({
      asset_id: assetId,
      url: `/api/v1/personas/media/${assetId}`,
    });
    expect(payload.tags).toEqual([
      {
        label: 'ward',
        asset_id: tagAssetId,
        url: `/api/v1/personas/media/${tagAssetId}`,
      },
    ]);
    expect(payload).not.toHaveProperty('template_engine');
  });

  it('drops remote avatar/tag URLs from draft payloads', () => {
    const remotePersona = makePersona({
      avatar: { data_url: undefined, asset_id: 'c'.repeat(64), url: 'https://evil.example/x.png' },
      tags: [{ label: 'remote', url: 'https://evil.example/tag.png' }],
    });
    const draft = draftFromPersona(remotePersona);
    expect(JSON.stringify(draft)).not.toContain('evil.example');
    const payload = draftToPayload(draft, {
      toolRulesTouched: false,
      localeVariantsTouched: false,
    });
    expect(JSON.stringify(payload)).not.toContain('evil.example');
  });

  it('uploads persona media as multipart FormData with kind and progress', async () => {
    const asset = {
      asset_id: 'd'.repeat(64),
      kind: 'avatar' as const,
      url: `/api/v1/personas/media/${'d'.repeat(64)}`,
      thumb_url: `/api/v1/personas/media/${'d'.repeat(64)}/thumb`,
      width: 128,
      height: 128,
      bytes: 1024,
      content_type: 'image/webp',
      sha256: 'd'.repeat(64),
    };
    const onProgress = vi.fn();
    post.mockImplementation(async (_url: string, _body: unknown, config: { onUploadProgress?: (e: { loaded: number; total: number }) => void }) => {
      config.onUploadProgress?.({ loaded: 50, total: 100 });
      return { data: asset };
    });
    const file = new File(['abc'], 'avatar.png', { type: 'image/png' });
    const result = await uploadPersonaMedia('avatar', file, { onProgress });

    expect(result).toEqual(asset);
    expect(post).toHaveBeenCalledTimes(1);
    const [url, body, config] = post.mock.calls[0];
    expect(url).toBe('/personas/media');
    expect(body).toBeInstanceOf(FormData);
    expect((body as FormData).get('file')).toBeInstanceOf(File);
    expect(config.params).toEqual({ kind: 'avatar' });
    expect(onProgress.mock.calls.map((call) => call[0])).toEqual([50, 100]);
  });

  it('pre-checks the 5 MiB raw cap before calling the endpoint', async () => {
    const file = new File(['x'], 'huge.png', { type: 'image/png' });
    Object.defineProperty(file, 'size', { value: PERSONA_MEDIA_RAW_MAX_BYTES + 1 });
    const error = await uploadPersonaMedia('avatar', file).catch((caught) => caught);
    expect(error).toBeInstanceOf(PersonaMediaUploadError);
    expect(personaMediaErrorCode(error)).toBe('media_too_large');
    expect(post).not.toHaveBeenCalled();
  });

  it('extracts typed upload error codes from ApiError detail bodies', async () => {
    post.mockRejectedValue({
      response: {
        status: 503,
        data: {
          detail: {
            code: 'media_upload_disabled',
            message: 'Persona media upload is disabled.',
          },
        },
      },
    });
    const file = new File(['abc'], 'avatar.png', { type: 'image/png' });
    const error = await uploadPersonaMedia('tag', file).catch((caught) => caught);
    expect(personaMediaErrorCode(error)).toBe('media_upload_disabled');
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

  it('localize posts to the scoped stateless endpoint', async () => {
    post.mockResolvedValue({
      data: {
        localizations: [
          {
            locale: 'el',
            name: 'Βοηθός',
            description: 'Περιγραφή',
            language_notes: '',
            source: 'machine',
          },
        ],
      },
    });
    const result = await localizePersona('tenant', {
      source_locale: 'en',
      source: { name: 'Assistant', description: '', language_notes: '' },
      target_locales: ['el'],
      persona_id: 'p1',
    });
    expect(post).toHaveBeenCalledWith('/admin/personas/localize', {
      source_locale: 'en',
      source: { name: 'Assistant', description: '', language_notes: '' },
      target_locales: ['el'],
      persona_id: 'p1',
    });
    expect(result.localizations[0].source).toBe('machine');
  });

  it('allows fallback only for endpoint-unavailable/disabled/network errors', () => {
    const responseError = (status: number, code?: string) => ({
      response: { status, data: { detail: { code: code ?? 'error', message: 'x' } } },
    });
    expect(isPersonaMediaFallbackError({ response: { status: 0 } })).toBe(true);
    expect(isPersonaMediaFallbackError({ code: 'ERR_NETWORK' })).toBe(true);
    expect(isPersonaMediaFallbackError(new Error('offline'))).toBe(true);
    for (const status of [404, 405, 501]) {
      expect(isPersonaMediaFallbackError(responseError(status))).toBe(true);
    }
    for (const code of ['media_upload_disabled', 'media_disabled', 'media_storage_unavailable']) {
      expect(isPersonaMediaFallbackError(responseError(503, code))).toBe(true);
    }
    // Validation/auth/rate-limit and generic server errors must surface typed.
    for (const status of [400, 401, 403, 413, 415, 422, 429, 500, 502]) {
      expect(isPersonaMediaFallbackError(responseError(status))).toBe(false);
    }
    expect(isPersonaMediaFallbackError(responseError(503, 'other'))).toBe(false);
    expect(
      isPersonaMediaFallbackError(new PersonaMediaUploadError('media_too_large', 'too large')),
    ).toBe(false);
  });
});
