import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Eye, FileText, AudioLines, Cpu, Sparkles } from 'lucide-react';
import {
  ErrorBanner,
  ModelRegistry,
  type CapabilityDescriptor,
  type ModelRegistryDraft,
  type ModelRegistryModel,
  type ModelRegistryPatch,
} from '@neuronection/assistant-ui';
import { useAIConfigStore } from '../../store/slices/aiConfigSlice';
import { apiDetail } from '../../api/axios';
import { AIModelCapability } from '../../api/aiConfig';
import { useUIStore } from '../../store/slices/uiSlice';
import { isEmbeddingsModel, type AiConfigScope } from '../../utils/aiTaskScope';

// Reasoning-effort values accepted for reasoning-family models (OpenAI
// chat completions); 'none' makes them function-tool compatible.
const REASONING_EFFORT_OPTIONS = ['none', 'minimal', 'low', 'medium', 'high'];

const CAP_ICONS: Record<AIModelCapability, typeof FileText> = {
  text: FileText,
  vision: Eye,
  tools: Cpu,
  stt: AudioLines,
  tts: AudioLines,
  embeddings: FileText,
  decision: Sparkles,
};

/** App-side capability inference for provider catalogs that don't report
 *  capabilities (mirrors the §15 inference: whisper → stt, tts → tts). */
function inferRemoteCaps(externalId: string): string[] {
  const id = externalId.toLowerCase();
  if (/embed|bge/.test(id)) return ['embeddings'];
  if (/whisper|transcribe|stt/.test(id)) return ['stt'];
  if (/^tts|tts-|speech|voice/.test(id)) return ['tts'];
  if (/vision|vl|llava|omni|gpt-4o|gpt-4\.1|gpt-4-turbo|multimodal/.test(id))
    return ['text', 'vision'];
  return ['text'];
}

interface RemoteState {
  models: { id: string; caps: string[] }[];
  state: 'loading' | 'error' | 'ready';
  error: string | null;
}

export const ModelsTab: React.FC<{ scope?: AiConfigScope }> = ({ scope = 'global' }) => {
  const { t } = useTranslation();
  const showConfirmation = useUIStore((state) => state.showConfirmation);
  const {
    providers,
    models,
    createModel,
    updateModel,
    deleteModel,
    fetchExternalModels,
    error,
    clearError,
  } = useAIConfigStore();
  const embeddingsAllowed = scope === 'global';
  const capsForScope = (caps: string[]) =>
    embeddingsAllowed ? caps : caps.filter((cap) => cap !== 'embeddings');

  const [expandedProviderId, setExpandedProviderId] = useState<string | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);
  const [remote, setRemote] = useState<RemoteState>({ models: [], state: 'ready', error: null });

  useEffect(() => {
    if (!expandedProviderId && providers.length > 0) {
      setExpandedProviderId(providers[0].id);
    }
  }, [expandedProviderId, providers]);

  useEffect(() => {
    if (!expandedProviderId) return;
    const provider = providers.find((p) => p.id === expandedProviderId);
    if (!provider || provider.provider_type !== 'openai') {
      setRemote({ models: [], state: 'ready', error: null });
      return;
    }
    let cancelled = false;
    setRemote({ models: [], state: 'loading', error: null });
    fetchExternalModels(expandedProviderId)
      .then((list) => {
        if (!cancelled) {
          setRemote({
            models: (list ?? [])
              .map((m: any) => ({ id: m.id, caps: inferRemoteCaps(m.id) }))
              .filter(
                (entry: { caps: string[] }) =>
                  embeddingsAllowed || !entry.caps.includes('embeddings'),
              ),
            state: 'ready',
            error: null,
          });
        }
      })
      .catch((err: any) => {
        if (!cancelled) {
          setRemote({ models: [], state: 'error', error: apiDetail(err) || 'Failed to fetch models' });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [expandedProviderId, providers, fetchExternalModels, retryNonce, embeddingsAllowed]);

  const registryProviders = providers.map((provider) => ({
    id: provider.id,
    name: provider.name,
    type: provider.provider_type,
    baseUrl: provider.api_base || undefined,
  }));

  const visibleModels = embeddingsAllowed
    ? models
    : models.filter((model) => !isEmbeddingsModel(model));
  const registryModels: ModelRegistryModel[] = visibleModels.map((model) => ({
    id: model.id,
    providerId: model.provider_id,
    externalId: model.model_name,
    label: model.name || undefined,
    caps: model.capabilities?.length ? model.capabilities : ['text'],
    enabled: model.is_active,
    reasoningEffort:
      typeof model.settings?.reasoning_effort === 'string'
        ? model.settings.reasoning_effort
        : undefined,
    temperature: model.temperature ?? null,
    maxTokens: model.max_tokens ?? null,
    decisionTransport: model.decision_transport ?? undefined,
    extra: model.description ? { description: model.description } : undefined,
  }));

  const capDescriptors: CapabilityDescriptor[] = (
    ['text', 'vision', 'tools', 'stt', 'tts', 'embeddings', 'decision'] as AIModelCapability[]
  )
    .filter((cap) => embeddingsAllowed || cap !== 'embeddings')
    .map((cap) => ({
      value: cap,
      label: t(`settings.ai.caps_${cap}`),
      icon: CAP_ICONS[cap],
    }));

  const handleAdd = async (providerId: string, draft: ModelRegistryDraft) => {
    await createModel(providerId, {
      name: draft.label?.trim() || draft.externalId,
      model_name: draft.externalId,
      description: draft.extra?.description?.trim() || undefined,
      capabilities: capsForScope(draft.caps) as AIModelCapability[],
      decision_transport: draft.decisionTransport ?? null,
      is_active: true,
      max_tokens: draft.maxTokens ?? undefined,
      temperature: draft.temperature ?? undefined,
      settings: draft.reasoningEffort
        ? { reasoning_effort: draft.reasoningEffort }
        : undefined,
    });
  };

  const handleUpdate = async (model: ModelRegistryModel, patch: ModelRegistryPatch) => {
    // settings is replaced wholesale by the API — merge the reasoning_effort
    // key into the model's existing settings so other keys survive.
    let settingsPatch: Record<string, any> | undefined;
    if ('reasoningEffort' in patch) {
      const raw = models.find((m) => m.id === model.id);
      const settings = { ...(raw?.settings ?? {}) };
      if (patch.reasoningEffort) {
        settings.reasoning_effort = patch.reasoningEffort;
      } else {
        delete settings.reasoning_effort;
      }
      settingsPatch = settings;
    }
    await updateModel(model.id, {
      ...(patch.label !== undefined ? { name: patch.label } : {}),
      ...(patch.caps !== undefined
        ? { capabilities: capsForScope(patch.caps) as AIModelCapability[] }
        : {}),
      ...(patch.temperature !== undefined ? { temperature: patch.temperature } : {}),
      ...(patch.maxTokens !== undefined ? { max_tokens: patch.maxTokens } : {}),
      ...(patch.decisionTransport !== undefined
        ? { decision_transport: patch.decisionTransport || null }
        : {}),
      ...(settingsPatch !== undefined ? { settings: settingsPatch } : {}),
      ...(patch.extra && 'description' in patch.extra
        ? { description: patch.extra.description.trim() || null }
        : {}),
    });
  };

  const handleDelete = (model: ModelRegistryModel) => {
    showConfirmation({
      title: t('settings.ai.delete_model'),
      message: t('settings.ai.delete_model_confirm'),
      confirmLabel: t('settings.ai.delete_model'),
      cancelLabel: t('settings.ai.cancel'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        await deleteModel(model.id);
      },
    });
  };

  return (
    <div className="space-y-4">
      <p className="text-sm text-gray-500 dark:text-dark-muted">{t('settings.ai.hint')}</p>
      <ModelRegistry
        providers={registryProviders}
        models={registryModels}
        caps={capDescriptors}
        standaloneCaps={
          embeddingsAllowed
            ? ['stt', 'tts', 'embeddings', 'decision']
            : ['stt', 'tts', 'decision']
        }
        standaloneLabel={t('settings.ai.caps_standalone')}
        capImplications={{ vision: ['text'], tools: ['text'] }}
        defaultCaps={(provider) =>
          provider.type === 'decision' ? ['decision'] : ['text', 'vision', 'tools']
        }
        modifiersLabel={t('settings.ai.caps_modifiers')}
        decisionTransport="systemone"
        decisionTransportLabel={t('settings.ai.transport')}
        useCatalogLabel={t('settings.ai.use_catalog')}
        providerContextLabel={t('settings.ai.provider_context')}
        expandedProviderId={expandedProviderId}
        onExpandedProviderChange={setExpandedProviderId}
        remoteModels={remote.models}
        remoteState={remote.state}
        remoteError={remote.error}
        onRetryRemote={() => setRetryNonce((n) => n + 1)}
        onAddModel={(pid, draft) => void handleAdd(pid, draft).catch(() => undefined)}
        onUpdateModel={(model, patch) => void handleUpdate(model, patch).catch(() => undefined)}
        onDeleteModel={handleDelete}
        onToggleEnabled={(model, enabled) =>
          void updateModel(model.id, { is_active: enabled }).catch(() => undefined)
        }
        enableLabel={t('settings.ai.enabled')}
        extraFields={[
          {
            key: 'description',
            label: t('settings.ai.description'),
            placeholder: t('settings.ai.description_placeholder'),
            multiline: true,
          },
        ]}
        capsLabel={t('settings.ai.caps_label')}
        capsHint={t('settings.ai.caps_hint')}
        temperatureLabel={t('settings.ai.temperature')}
        maxTokensLabel={t('settings.ai.max_tokens')}
        reasoningEffortOptions={REASONING_EFFORT_OPTIONS}
        reasoningEffortLabel={t('settings.ai.reasoning_effort')}
        labelLabel={t('settings.ai.display_label')}
        saveLabel={t('settings.ai.save')}
        cancelLabel={t('settings.ai.cancel')}
        addLabel={t('settings.ai.add_model')}
        addAllLabel={t('settings.ai.add_all')}
        addTitle={t('settings.ai.add_model')}
        editTitle={t('settings.ai.edit_model')}
        selectModelLabel={t('settings.ai.select_model')}
        manualIdToggleLabel={t('settings.ai.manual_id')}
        editLabel={t('settings.ai.edit_model')}
        removeLabel={t('settings.ai.remove')}
        missingLabel={t('settings.ai.missing')}
        searchPlaceholder={t('settings.ai.search_models')}
        searchLabel={t('settings.ai.search_models')}
        emptyProviderLabel={t('settings.ai.empty_provider')}
        externalIdRequiredLabel={t('settings.ai.id_required')}
        remoteEmptyLabel={t('settings.ai.remote_empty')}
        remoteLoadingLabel={t('settings.ai.remote_loading')}
        retryLabel={t('settings.ai.retry')}
        customOptionLabel={t('settings.ai.custom_option')}
        providersEmptyLabel={t('settings.ai.providers_empty')}
        addDraftLabel={t('settings.ai.add_model')}
      />
      {error ? (
        <ErrorBanner
          message={error}
          action={
            <button
              onClick={clearError}
              className="px-2 py-1 text-xs font-bold underline"
            >
              {t('settings.ai.dismiss')}
            </button>
          }
        />
      ) : null}
    </div>
  );
};
