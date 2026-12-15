import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';

import '../../../../i18n';
import type { Persona } from '../../../../api/personas';

const mocks = vi.hoisted(() => ({
  getBootstrap: vi.fn(),
  switchPersona: vi.fn(),
  setDefault: vi.fn(),
}));

vi.mock('../../../../api/personas', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../../api/personas')>();
  return {
    ...actual,
    getPersonaBootstrap: mocks.getBootstrap,
    switchSessionPersona: mocks.switchPersona,
    setPersonaDefault: mocks.setDefault,
  };
});

import { usePersonaController } from '../usePersonaController';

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
    updated_at: null,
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
      published_at: '2026-01-01T00:00:00Z',
      created_at: '2026-01-01T00:00:00Z',
      tool_rules: [],
      skill_defaults: [],
    },
    ...overrides,
  };
}

const general = persona({ id: 'general', name: 'General assistant' });
const ward = persona({ id: 'ward', name: 'Ward handoff' });

describe('usePersonaController switch/undo races', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(window.navigator, 'onLine', {
      configurable: true,
      value: true,
    });
    mocks.getBootstrap.mockResolvedValue({
      enabled: true,
      personas: [general, ward],
      default: { scope: 'system', persona_id: general.id, locked: false },
      pinned: { scope: 'system', persona_id: general.id, locked: false },
      pinned_persona_id: general.id,
      pinned_status: 'published',
      pinned_unavailable: false,
      pinned_locale: null,
      tool_catalog: [],
      unavailable_tools: [],
    });
    mocks.setDefault.mockResolvedValue({
      scope: 'user',
      persona_id: general.id,
      locked: false,
    });
  });

  it('undo cancels an in-flight switch and re-pins the previous persona', async () => {
    let resolveFirst!: (value: unknown) => void;
    const first = new Promise((resolve) => {
      resolveFirst = resolve;
    });
    mocks.switchPersona
      .mockImplementationOnce(() => first)
      .mockResolvedValueOnce({
        session_id: 's1',
        persona_id: general.id,
        persona_locale: null,
        persona: general,
      });

    const { result } = renderHook(() =>
      usePersonaController({
        sessionId: 's1',
        sending: false,
        hasPendingHitl: false,
      }),
    );
    await waitFor(() => expect(result.current.activeId).toBe(general.id));

    act(() => {
      void result.current.select(ward.id);
    });
    await waitFor(() => expect(mocks.switchPersona).toHaveBeenCalledTimes(1));
    expect(result.current.pendingId).toBe(ward.id);
    expect(result.current.switching).toBe(true);

    let undoPromise!: Promise<void>;
    act(() => {
      undoPromise = result.current.undo();
    });
    expect(result.current.pendingId).toBeNull();
    expect(result.current.switching).toBe(false);

    act(() => {
      resolveFirst({
        session_id: 's1',
        persona_id: ward.id,
        persona_locale: null,
        persona: ward,
      });
    });
    await act(async () => {
      await undoPromise;
    });
    await waitFor(() => expect(mocks.switchPersona).toHaveBeenCalledTimes(2));
    expect(mocks.switchPersona).toHaveBeenLastCalledWith('s1', {
      persona_id: general.id,
    });
    expect(result.current.activeId).toBe(general.id);
    expect(result.current.pendingId).toBeNull();
  });
});
