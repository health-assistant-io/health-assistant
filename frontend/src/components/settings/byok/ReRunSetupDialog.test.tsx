import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ReRunSetupDialog } from './ReRunSetupDialog';
import type { AIProvider, AIConfigSummary } from '../../../api/aiConfig';

const setupProvider = vi.fn().mockResolvedValue({});

const storeState = {
  setupProvider,
  configSummary: null as AIConfigSummary | null,
};

vi.mock('../../../store/slices/aiConfigSlice', () => ({
  useAIConfigStore: Object.assign(
    vi.fn((selector?: (s: any) => any) => (selector ? selector(storeState) : storeState)),
    { getState: vi.fn(() => storeState) },
  ),
}));

const listProviderPresets = vi.fn();

vi.mock('../../../api/aiConfig', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/aiConfig')>();
  return {
    ...actual,
    aiConfigApi: {
      ...actual.aiConfigApi,
      listProviderPresets: () => listProviderPresets(),
    },
  };
});

const PROVIDER: AIProvider = {
  id: 'prov-1',
  name: 'OpenRouter',
  scope: 'USER',
  provider_type: 'openai',
  api_base: 'https://openrouter.ai/api/v1',
  preset_key: 'openrouter',
  is_active: true,
  is_local: false,
};

const OPENROUTER_PRESET = {
  key: 'openrouter',
  name: 'OpenRouter',
  provider_type: 'openai',
  wire_type: 'openai_compatible',
  base_url: 'https://openrouter.ai/api/v1',
  fixed_base: true,
  local: false,
  key_url: null,
  preferred_model: null,
  curated_models: ['openrouter/auto'],
  stt_model: null,
  decision_models: [
    {
      id: 'openrouter.jev-latest',
      name: 'Jev via OpenRouter (latest)',
      transport: 'systemone',
      caps: ['tool-dispatch', 'boolean-gate', 'choice', 'score'],
      provisional: true,
    },
  ],
  decision_default: 'openrouter.jev-latest',
  provisional: null,
  steps: null,
  free_tier_note: null,
};

const OPENAI_PRESET = {
  ...OPENROUTER_PRESET,
  key: 'openai',
  name: 'OpenAI',
  decision_models: null,
  decision_default: null,
};

const STRINGS: Record<string, string> = {
  'settings.ai.setup.automatically': 'Set up automatically',
  'settings.ai.setup.review.key_note':
    '{{name}} will be re-checked against the vendor catalog. Your stored key is reused — it is never displayed.',
  'settings.ai.setup.review.models_label': 'Curated models',
  'settings.ai.setup.review.fill_text': 'Fill text/chat default',
  'settings.ai.setup.review.fill_vision': 'Fill vision default',
  'settings.ai.setup.review.fill_decision': 'Set the default decision model',
  'settings.ai.setup.review.fill_embeddings': 'Fill embeddings default',
  'settings.ai.setup.review.now': 'now: {{model}}',
  'settings.ai.setup.review.unset': 'not set',
  'settings.ai.setup.review.footnote':
    'Setup only fills empty slots — it never removes your models or overrides live assignments.',
  'settings.ai.setup.review.apply': 'Apply',
  'settings.ai.cancel': 'Cancel',
};

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, params?: Record<string, unknown>) => {
      const raw = STRINGS[key] ?? key;
      if (!params) return raw;
      return Object.entries(params).reduce(
        (acc, [k, v]) => acc.split(`{{${k}}}`).join(String(v)),
        raw,
      );
    },
  }),
}));

function renderDialog(provider: AIProvider = PROVIDER) {
  const onClose = vi.fn();
  render(<ReRunSetupDialog provider={provider} onClose={onClose} />);
  return { onClose };
}

beforeEach(() => {
  vi.clearAllMocks();
  setupProvider.mockResolvedValue({});
});

describe('ReRunSetupDialog (five-bind review body)', () => {
  it('offers the decision switch when the preset declares decision models and sends bind_decision', async () => {
    listProviderPresets.mockResolvedValue({
      order: ['openrouter'],
      presets: { openrouter: OPENROUTER_PRESET },
      disabled: {},
    });
    const user = userEvent.setup();
    const { onClose } = renderDialog();

    const decisionSwitch = await screen.findByRole('switch', { name: /Set the default decision model/ });
    expect(decisionSwitch).toBeChecked();
    // ADR-0036 §3: the review reads the single default slot like any
    // capability row.
    expect(screen.getAllByText('now: not set').length).toBeGreaterThan(0);

    await user.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() =>
      expect(setupProvider).toHaveBeenCalledWith(
        'openrouter',
        expect.objectContaining({
          options: expect.objectContaining({
            bind_chat: true,
            bind_vision: true,
            bind_stt: true,
            bind_decision: true,
          }),
        }),
      ),
    );
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('omits the decision switch for presets without decision models and sends bind_decision: false', async () => {
    listProviderPresets.mockResolvedValue({
      order: ['openai'],
      presets: { openai: OPENAI_PRESET },
      disabled: {},
    });
    const user = userEvent.setup();
    renderDialog({ ...PROVIDER, preset_key: 'openai', name: 'OpenAI' });

    await screen.findByText('Fill text/chat default');
    expect(
      screen.queryByRole('switch', { name: /Fill empty decision slots/ }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() =>
      expect(setupProvider).toHaveBeenCalledWith(
        'openai',
        expect.objectContaining({
          options: expect.objectContaining({ bind_decision: false }),
        }),
      ),
    );
  });

  it('respects an explicit opt-out of the decision fill', async () => {
    listProviderPresets.mockResolvedValue({
      order: ['openrouter'],
      presets: { openrouter: OPENROUTER_PRESET },
      disabled: {},
    });
    const user = userEvent.setup();
    renderDialog();

    const decisionSwitch = await screen.findByRole('switch', { name: /Set the default decision model/ });
    await user.click(decisionSwitch);
    expect(decisionSwitch).not.toBeChecked();

    await user.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() =>
      expect(setupProvider).toHaveBeenCalledWith(
        'openrouter',
        expect.objectContaining({
          options: expect.objectContaining({ bind_decision: false }),
        }),
      ),
    );
  });

  it('hides the embeddings switch for user and tenant providers and sends bind_embeddings: false', async () => {
    const MISTRAL_PRESET = {
      ...OPENAI_PRESET,
      key: 'mistral',
      name: 'Mistral',
      curated_models: ['mistral-large-latest', 'mistral-embed'],
      embeddings_model: 'mistral-embed',
    };
    listProviderPresets.mockResolvedValue({
      order: ['mistral'],
      presets: { mistral: MISTRAL_PRESET },
      disabled: {},
    });
    const user = userEvent.setup();
    renderDialog({ ...PROVIDER, scope: 'USER', preset_key: 'mistral', name: 'Mistral' });

    await screen.findByText('Fill text/chat default');
    expect(
      screen.queryByRole('switch', { name: /Fill embeddings default/ }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('mistral-embed')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() =>
      expect(setupProvider).toHaveBeenCalledWith(
        'mistral',
        expect.objectContaining({
          options: expect.objectContaining({
            bind_embeddings: false,
            curated_ids: ['mistral-large-latest'],
          }),
        }),
      ),
    );
  });

  it('offers the embeddings switch for system providers and sends bind_embeddings', async () => {
    const MISTRAL_PRESET = {
      ...OPENAI_PRESET,
      key: 'mistral',
      name: 'Mistral',
      curated_models: ['mistral-large-latest', 'mistral-embed'],
      embeddings_model: 'mistral-embed',
    };
    listProviderPresets.mockResolvedValue({
      order: ['mistral'],
      presets: { mistral: MISTRAL_PRESET },
      disabled: {},
    });
    const user = userEvent.setup();
    renderDialog({ ...PROVIDER, scope: 'SYSTEM', preset_key: 'mistral', name: 'Mistral' });

    const embeddingsSwitch = await screen.findByRole('switch', {
      name: /Fill embeddings default/,
    });
    expect(embeddingsSwitch).toBeChecked();
    expect(screen.getByText('mistral-embed')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() =>
      expect(setupProvider).toHaveBeenCalledWith(
        'mistral',
        expect.objectContaining({
          options: expect.objectContaining({
            bind_embeddings: true,
            curated_ids: ['mistral-large-latest', 'mistral-embed'],
          }),
        }),
      ),
    );
  });
});
