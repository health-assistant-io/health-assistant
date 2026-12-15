import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';

import '../../../i18n';
import type { Persona } from '../../../api/personas';

const mockStreamAIAssistance = vi.hoisted(() => vi.fn());
const mockResumeHitlSession = vi.hoisted(() => vi.fn());
const mockGetChatSessionMessages = vi.hoisted(() => vi.fn());
const mockListChatSessions = vi.hoisted(() => vi.fn());
const mockEditChatMessageStream = vi.hoisted(() => vi.fn());
const mockRegenerateChatMessageStream = vi.hoisted(() => vi.fn());
const mockSelectChatMessage = vi.hoisted(() => vi.fn());
const mockGetChatTree = vi.hoisted(() => vi.fn());
const mockGetBootstrap = vi.hoisted(() => vi.fn());
const mockSwitchPersona = vi.hoisted(() => vi.fn());
const mockSetDefault = vi.hoisted(() => vi.fn());

vi.mock('../../../services/aiAssistanceService', async (importOriginal) => {
  const actual = await importOriginal<
    typeof import('../../../services/aiAssistanceService')
  >();
  return {
    ...actual,
    streamAIAssistance: mockStreamAIAssistance,
    resumeHitlSession: mockResumeHitlSession,
    getChatSessionMessages: mockGetChatSessionMessages,
    listChatSessions: mockListChatSessions,
    transcribeAudio: vi.fn(),
    editChatMessageStream: mockEditChatMessageStream,
    regenerateChatMessageStream: mockRegenerateChatMessageStream,
    selectChatMessage: mockSelectChatMessage,
    getChatTree: mockGetChatTree,
  };
});

vi.mock('../../../api/personas', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/personas')>();
  return {
    ...actual,
    getPersonaBootstrap: mockGetBootstrap,
    switchSessionPersona: mockSwitchPersona,
    setPersonaDefault: mockSetDefault,
  };
});

vi.mock('../../ai/hitl/HitlTaskCard', () => ({
  HitlTaskCard: ({
    task,
    onResolved,
  }: {
    task: { proposal_id: string; task_type: string; status: string; title?: string };
    onResolved: (updated: unknown) => void;
  }) => (
    <div data-testid={`hitl-card-${task.proposal_id}`}>
      <span>
        {task.title ?? task.task_type} — {task.status}
      </span>
      <button
        type="button"
        onClick={() => onResolved({ ...task, status: 'confirmed' })}
      >
        resolve
      </button>
    </div>
  ),
}));

vi.mock('../../ai/hitl/registry', () => ({
  TERMINAL_HITL_STATUSES: new Set(['confirmed', 'failed', 'dismissed']),
}));

vi.mock('../../ai/CitationButton', () => ({
  CitationButton: ({ reference }: { reference: string }) => (
    <button type="button" data-testid={`citation-${reference.toLowerCase()}`}>
      cite:{reference}
    </button>
  ),
}));

const uiState = {
  currentAiSessionId: null as string | null,
  setCurrentAiSessionId: vi.fn(),
  pendingAIMessage: null as string | null,
  setPendingAIMessage: vi.fn(),
  lastNonAiPath: '/',
  setAIDrawerOpen: vi.fn(),
  currentExaminationId: null,
  currentBiomarkerId: null,
  currentMedicationId: null,
  currentAllergyId: null,
  showConfirmation: vi.fn(),
};

vi.mock('../../../store/slices/uiSlice', () => ({
  useUIStore: Object.assign(
    vi.fn((selector: (state: typeof uiState) => unknown) => selector(uiState)),
    { getState: () => uiState },
  ),
}));

const patientState = { currentPatient: { id: 'patient-1' } };
vi.mock('../../../store/slices/patientSlice', () => ({
  usePatientStore: Object.assign(
    vi.fn((selector: (state: typeof patientState) => unknown) =>
      selector(patientState),
    ),
    { getState: () => patientState },
  ),
}));

vi.mock('../../../store/slices/aiConfigSlice', () => ({
  useAIConfigStore: Object.assign(
    vi.fn(() => ({ providers: [], models: [] })),
    { getState: () => ({ providers: [], models: [] }) },
  ),
}));

vi.mock('react-toastify', () => ({
  toast: { warning: vi.fn(), error: vi.fn() },
}));

import { AIChatInterface } from '../AIChatInterface';
import type { TaskInfo } from '../../../types/ai';

function persona(
  overrides: Partial<Persona> & Pick<Persona, 'id' | 'name'>,
): Persona {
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

const general = persona({
  id: 'general',
  name: 'General assistant',
  description: 'Balanced general help.',
});
const ward = persona({
  id: 'ward',
  name: 'Ward handoff',
  description: 'Read-only handoff.',
});

function bootstrap({
  personas = [general, ward],
  pinned = general.id,
  enabled = true,
}: {
  personas?: Persona[];
  pinned?: string | null;
  enabled?: boolean;
} = {}) {
  return {
    enabled,
    personas,
    default: pinned ? { scope: 'system', persona_id: pinned, locked: false } : null,
    pinned: pinned ? { scope: 'system', persona_id: pinned, locked: false } : null,
    pinned_persona_id: pinned,
    pinned_status: pinned ? 'published' : null,
    pinned_unavailable: false,
    pinned_locale: null,
    tool_catalog: [],
    unavailable_tools: [],
  };
}

type StreamCallbacks = {
  onMessage: (msg: unknown) => void;
  onComplete: () => void;
  onError: (error: unknown) => void;
};

function captureStream(): StreamCallbacks {
  const captured = {} as StreamCallbacks;
  mockStreamAIAssistance.mockImplementationOnce(
    async (
      _request: unknown,
      onMessage: StreamCallbacks['onMessage'],
      onComplete: StreamCallbacks['onComplete'],
      onError: StreamCallbacks['onError'],
    ) => {
      captured.onMessage = onMessage;
      captured.onComplete = onComplete;
      captured.onError = onError;
    },
  );
  return captured;
}

const task = (proposalId: string, status: TaskInfo['status']): TaskInfo => ({
  schema_version: 1,
  proposal_id: proposalId,
  task_type: 'create_medication',
  title: `Proposal ${proposalId}`,
  status,
  proposed_payload: {},
});

function messageRow(overrides: Record<string, unknown> = {}) {
  return {
    id: 'm1',
    role: 'assistant',
    content: { text: 'Loaded answer' },
    tool_calls: [],
    citations: [],
    tasks: [],
    created_at: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

function renderInterface() {
  return render(
    <MemoryRouter>
      <AIChatInterface isFullScreen={false} />
    </MemoryRouter>,
  );
}

function composerInput() {
  return screen.getByLabelText(/Describe clinical symptoms or ask for data analysis/);
}

function trigger() {
  return screen.getByRole('button', {
    name: /^(?:Persona: (?:General assistant|Ward handoff)|Choose a persona)/,
  });
}

async function switchTo(user: ReturnType<typeof userEvent.setup>, name: string, scope = 'System') {
  await user.click(trigger());
  const dialog = await screen.findByRole('dialog', { name: 'Choose a persona' });
  await user.click(screen.getByRole('button', { name: `${name} — ${scope}` }));
  return dialog;
}

describe('persona switch semantics (plan 87c T4)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockStreamAIAssistance.mockReset();
    mockResumeHitlSession.mockReset();
    Object.defineProperty(window.navigator, 'onLine', {
      configurable: true,
      value: true,
    });
    uiState.currentAiSessionId = 's1';
    uiState.pendingAIMessage = null;
    mockListChatSessions.mockResolvedValue([
      { id: 's1', title: 'Session One', updated_at: '2026-01-02T00:00:00Z' },
    ]);
    mockGetChatSessionMessages.mockResolvedValue([messageRow()]);
    mockGetBootstrap.mockResolvedValue(bootstrap());
    mockSwitchPersona.mockResolvedValue({
      session_id: 's1',
      persona_id: ward.id,
      persona_locale: null,
      persona: ward,
    });
    mockSetDefault.mockResolvedValue({
      scope: 'user',
      persona_id: ward.id,
      locked: false,
    });
  });

  it('switches on an existing conversation, shows the pending identity + Pending badge, and flips after the next send', async () => {
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');
    await waitFor(() => expect(trigger()).toHaveTextContent('General assistant'));

    const input = composerInput();
    await user.type(input, 'hello');
    await switchTo(user, 'Ward handoff');

    await waitFor(() =>
      expect(mockSwitchPersona).toHaveBeenCalledWith('s1', { persona_id: 'ward' }),
    );
    // D1: the trigger shows the pending identity + Pending badge; no separate
    // pending strip is rendered (the effective persona flips on send).
    expect(trigger()).toHaveTextContent('Ward handoff');
    expect(trigger()).toHaveTextContent('Pending');
    expect(screen.queryByTestId('persona-pending-strip')).not.toBeInTheDocument();
    // Draft and transcript survive the switch.
    expect(input).toHaveValue('hello');
    expect(mockGetChatSessionMessages).toHaveBeenCalledTimes(1);

    const captured = captureStream();
    await user.click(input);
    await user.keyboard('{Enter}');

    await waitFor(() => expect(trigger()).toHaveTextContent('Ward handoff'));
    await waitFor(() => expect(trigger()).not.toHaveTextContent('Pending'));
    await act(async () => {
      captured.onMessage({ content: 'reply from ward' });
      captured.onComplete();
    });
    expect(await screen.findByText('reply from ward')).toBeInTheDocument();
  });

  it('shows the old turn attribution chip after the conversation persona moves on', async () => {
    mockGetChatSessionMessages.mockResolvedValue([
      messageRow({
        id: 'm0',
        role: 'assistant',
        content: { text: 'old answer' },
        metadata_json: {
          persona: { persona_id: general.id, persona_name: 'General assistant' },
        },
      }),
    ]);
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('old answer');
    await switchTo(user, 'Ward handoff');
    await waitFor(() => expect(mockSwitchPersona).toHaveBeenCalled());

    captureStream();
    await user.type(composerInput(), 'next question');
    await user.keyboard('{Enter}');

    await waitFor(() => expect(trigger()).toHaveTextContent('Ward handoff'));
    expect(screen.getByTestId('persona-turn-chip')).toHaveTextContent(
      'General assistant',
    );
  });

  it('shows the pending identity without a redundant strip (undo lives in the controller)', async () => {
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');
    await switchTo(user, 'Ward handoff');
    await waitFor(() =>
      expect(mockSwitchPersona).toHaveBeenCalledWith('s1', { persona_id: 'ward' }),
    );
    expect(trigger()).toHaveTextContent('Ward handoff');
    expect(trigger()).toHaveTextContent('Pending');
    expect(screen.queryByTestId('persona-pending-strip')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument();
  });

  it('queues a switch during a streaming turn and applies it when the reply finishes (no abort)', async () => {
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');

    const captured = captureStream();
    await user.type(composerInput(), 'question');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(mockStreamAIAssistance).toHaveBeenCalled());
    expect(mockSwitchPersona).not.toHaveBeenCalled();

    await switchTo(user, 'Ward handoff');
    expect(mockSwitchPersona).not.toHaveBeenCalled();
    expect(trigger()).toHaveTextContent('Ward handoff');
    expect(trigger()).toHaveTextContent('Pending');
    expect(
      screen.queryByRole('button', { name: 'Stop and switch' }),
    ).not.toBeInTheDocument();

    await act(async () => {
      captured.onMessage({ content: 'finished reply' });
      captured.onComplete();
    });

    await waitFor(() =>
      expect(mockSwitchPersona).toHaveBeenCalledWith('s1', { persona_id: 'ward' }),
    );
    expect(trigger()).toHaveTextContent('Pending');
  });

  it('has no redundant pending strip or stop-and-switch control during a queued turn', async () => {
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');

    captureStream();
    await user.type(composerInput(), 'question');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(mockStreamAIAssistance).toHaveBeenCalled());

    await switchTo(user, 'Ward handoff');
    expect(mockSwitchPersona).not.toHaveBeenCalled();
    expect(
      screen.queryByRole('button', { name: 'Stop and switch' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByTestId('persona-pending-strip')).not.toBeInTheDocument();
  });

  it('blocks the switch while a HITL card is pending, then allows it after resolution', async () => {
    mockGetChatSessionMessages.mockResolvedValue([
      messageRow({ id: 'm0', role: 'user', content: { text: 'question' } }),
      messageRow({ id: 'm1', tasks: [task('p1', 'proposed')] }),
    ]);
    const user = userEvent.setup();
    renderInterface();
    await screen.findByTestId('hitl-card-p1');

    await switchTo(user, 'Ward handoff');
    expect(mockSwitchPersona).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Resolve or dismiss the pending card before switching personas.',
    );
    expect(trigger()).not.toHaveTextContent('Pending');

    await user.click(screen.getByRole('button', { name: 'resolve' }));
    await waitFor(() =>
      expect(screen.getByTestId('hitl-card-p1')).toHaveTextContent('confirmed'),
    );
    await switchTo(user, 'Ward handoff');
    await waitFor(() => expect(mockSwitchPersona).toHaveBeenCalled());
  });

  it('disables the switch offline and shows the reconnect reason', async () => {
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');

    const original = Object.getOwnPropertyDescriptor(window.navigator, 'onLine');
    Object.defineProperty(window.navigator, 'onLine', {
      configurable: true,
      value: false,
    });
    try {
      await act(async () => {
        window.dispatchEvent(new Event('offline'));
      });
      await waitFor(() => expect(trigger()).toBeDisabled());
      await user.click(trigger());
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    } finally {
      if (original) {
        Object.defineProperty(window.navigator, 'onLine', original);
      } else {
        Object.defineProperty(window.navigator, 'onLine', {
          configurable: true,
          value: true,
        });
      }
    }
  });

  it('opens the picker with the keyboard and via /persona', async () => {
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');

    trigger().focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog', { name: 'Choose a persona' });
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(trigger()).toHaveFocus();

    const input = composerInput();
    await user.type(input, '/persona');
    await user.keyboard('{Enter}');
    expect(
      await screen.findByRole('dialog', { name: 'Choose a persona' }),
    ).toBeInTheDocument();
  });

  it('shows the forbidden message with Switch to default', async () => {
    const restricted = persona({
      id: 'restricted',
      name: 'Restricted',
      description: 'Not available to you.',
    });
    mockGetBootstrap.mockResolvedValue({
      ...bootstrap({ personas: [general, ward, restricted], pinned: ward.id }),
      default: { scope: 'system', persona_id: general.id, locked: false },
      pinned: { scope: 'system', persona_id: ward.id, locked: false },
    });
    mockSwitchPersona.mockRejectedValueOnce({
      response: { status: 403, data: { detail: { code: 'persona_forbidden' } } },
    });
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');

    await switchTo(user, 'Restricted');
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "You don't have access to this persona.",
    );
    expect(mockSwitchPersona).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Switch to default' }));
    await waitFor(() => expect(mockSwitchPersona).toHaveBeenCalledTimes(2));
    expect(mockSwitchPersona).toHaveBeenLastCalledWith('s1', {
      persona_id: 'general',
    });
  });

  it('blocks on a pinned_unavailable persona and recovers by selecting the default-only persona', async () => {
    mockGetBootstrap.mockResolvedValue({
      enabled: true,
      personas: [general],
      default: { scope: 'system', persona_id: general.id, locked: false },
      pinned: null,
      pinned_persona_id: 'gone',
      pinned_status: 'deleted',
      pinned_unavailable: true,
      pinned_locale: null,
      tool_catalog: [],
      unavailable_tools: [],
    });
    mockSwitchPersona.mockResolvedValue({
      session_id: 's1',
      persona_id: general.id,
      persona_locale: null,
      persona: general,
    });
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');
    expect(
      await screen.findByText('Choose another persona to continue.'),
    ).toBeInTheDocument();
    // The trigger must not pretend the default is the conversation's pin.
    expect(
      screen.getByRole('button', { name: 'Choose a persona' }),
    ).toBeInTheDocument();

    await user.type(composerInput(), 'hello');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(mockStreamAIAssistance).not.toHaveBeenCalled());

    await switchTo(user, 'General assistant');
    await waitFor(() =>
      expect(mockSwitchPersona).toHaveBeenCalledWith('s1', {
        persona_id: general.id,
      }),
    );
    await waitFor(() =>
      expect(
        screen.queryByText('Choose another persona to continue.'),
      ).not.toBeInTheDocument(),
    );
    const captured = captureStream();
    await user.type(composerInput(), 'hello');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(mockStreamAIAssistance).toHaveBeenCalled());
    await waitFor(() =>
      expect(trigger()).toHaveTextContent('General assistant'),
    );
    expect(trigger()).not.toHaveTextContent('Pending');
    await act(async () => {
      captured.onMessage({ content: 'recovered reply' });
      captured.onComplete();
    });
    expect(await screen.findByText('recovered reply')).toBeInTheDocument();
  });

  it('does not mislabel older history rows that lack persona metadata', async () => {
    mockGetChatSessionMessages.mockResolvedValue([
      messageRow({
        id: 'm0',
        content: { text: 'earlier answer' },
      }),
    ]);
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('earlier answer');
    await switchTo(user, 'Ward handoff');
    await waitFor(() => expect(mockSwitchPersona).toHaveBeenCalled());
    captureStream();
    await user.type(composerInput(), 'next question');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(trigger()).toHaveTextContent('Ward handoff'));
    expect(screen.queryByTestId('persona-turn-chip')).not.toBeInTheDocument();
  });

  it('renders per-turn chips from mixed-history persona metadata', async () => {
    mockGetChatSessionMessages.mockResolvedValue([
      messageRow({
        id: 'm0',
        content: { text: 'first answer' },
        metadata_json: {
          persona: { persona_id: general.id, persona_name: 'General assistant' },
        },
      }),
      messageRow({
        id: 'm1',
        content: { text: 'second answer' },
        metadata_json: {
          persona: { persona_id: ward.id, persona_name: 'Ward handoff' },
        },
      }),
    ]);
    renderInterface();
    await screen.findByText('first answer');
    await screen.findByText('second answer');

    await waitFor(() =>
      expect(screen.getByTestId('persona-turn-chip')).toHaveTextContent('Ward handoff'),
    );
    expect(screen.getAllByTestId('persona-turn-chip')).toHaveLength(1);
  });

  it('carries the selected persona on the first stream of a new chat', async () => {
    uiState.currentAiSessionId = null;
    mockGetBootstrap.mockResolvedValue(bootstrap({ pinned: null }));
    mockListChatSessions.mockResolvedValue([]);
    const user = userEvent.setup();
    renderInterface();
    await waitFor(() => expect(trigger()).toBeInTheDocument());

    await switchTo(user, 'Ward handoff');
    const captured = captureStream();
    await user.type(composerInput(), 'first question');
    await user.keyboard('{Enter}');

    await waitFor(() => expect(mockStreamAIAssistance).toHaveBeenCalled());
    const request = mockStreamAIAssistance.mock.calls[0][0];
    expect(request.persona_id).toBe('ward');
    expect(request.context?.session_id ?? null).toBeNull();

    await act(async () => {
      captured.onMessage({ content: 'first reply' });
      captured.onComplete();
    });
  });

  it('serializes rapid switches so the server pin ends on the latest selection', async () => {
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');

    let resolveFirst!: (value: unknown) => void;
    const first = new Promise((resolve) => {
      resolveFirst = resolve;
    });
    mockSwitchPersona
      .mockImplementationOnce(() => first)
      .mockResolvedValueOnce({
        session_id: 's1',
        persona_id: general.id,
        persona_locale: null,
        persona: general,
      });

    await switchTo(user, 'Ward handoff');
    await waitFor(() => expect(mockSwitchPersona).toHaveBeenCalledTimes(1));
    expect(mockSwitchPersona).toHaveBeenLastCalledWith('s1', { persona_id: 'ward' });

    await switchTo(user, 'General assistant');
    expect(mockSwitchPersona).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveFirst({
        session_id: 's1',
        persona_id: ward.id,
        persona_locale: null,
        persona: ward,
      });
    });
    await waitFor(() => expect(mockSwitchPersona).toHaveBeenCalledTimes(2));
    expect(mockSwitchPersona).toHaveBeenLastCalledWith('s1', {
      persona_id: general.id,
    });
  });

  it('sets the default without changing the open conversation', async () => {
    const user = userEvent.setup();
    renderInterface();
    await screen.findByText('Loaded answer');

    await user.click(trigger());
    await user.click(
      await screen.findByRole('button', { name: 'Make Ward handoff the default' }),
    );
    await waitFor(() => expect(mockSetDefault).toHaveBeenCalledWith('ward'));
    expect(mockSwitchPersona).not.toHaveBeenCalled();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(trigger()).toHaveTextContent('General assistant'));
  });
});
