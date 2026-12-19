import React, { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AudioLines,
  ChevronDown,
  Cpu,
  Database,
  Eye,
  Languages,
  MessageSquare,
  ShieldCheck,
  Sparkles,
  Tag,
  Wrench,
  X,
  type LucideIcon,
} from 'lucide-react';
import {
  ModelPicker,
  TaskAssignmentPicker,
  type ModelPickerProvider,
  type TaskAssignmentSection,
} from '@neuronection/assistant-ui';
import { useAIConfigStore } from '../../store/slices/aiConfigSlice';
import { aiConfigApi, DECISION_DEFAULT_TASK_TYPE, isDecisionSlot, type ProviderPreset } from '../../api/aiConfig';
import {
  AI_DECISION_TASK_IDS,
  AI_TASK_DEFS,
  AI_TASKS,
  isDecisionTask,
  type AiTaskDef,
} from '../../generated/taskRegistry';
import {
  aiApiScopeFor,
  aiScopeLabelKey,
  isEmbeddingsModel,
  isInheritedProviderScope,
  isScopePolicyAllowedAt,
  isTaskAllowedAtScope,
} from '../../utils/aiTaskScope';
import { Button } from '../ui/Button';
import { ProviderSetupModal } from './byok/ProviderSetupModal';

/** Presentation only: which icon a row renders. The task LIST itself is the
 *  generated TaskDef registry — adding a task is a backend registry entry plus
 *  a regeneration, never an edit here (plan 4 W1). */
const CAPABILITY_ICONS: Record<string, LucideIcon> = {
  text: MessageSquare,
  vision: Eye,
  stt: AudioLines,
  embeddings: Database,
  decision: Sparkles,
};

const DECISION_KIND_ICONS: Record<string, LucideIcon> = {
  decision_tool_dispatch: Wrench,
  decision_boolean_gate: ShieldCheck,
  decision_choice: Languages,
  decision_score: Tag,
};

function taskRow(task: AiTaskDef) {
  return {
    value: task.id,
    labelKey: task.labelKey,
    requires: task.capability,
    icon: DECISION_KIND_ICONS[task.id] ?? CAPABILITY_ICONS[task.capability] ?? Cpu,
  };
}

/** The uniform "Default models" rows (plan 29 uniform ruling + ADR-0037
 *  single-slot defaults): one picker per capability default. Tasks and
 *  defaults are filtered by the active surface's scope policy (plan 260). */
const defaultSlotRowsFor = (allowedTasks: readonly AiTaskDef[]) =>
  allowedTasks.filter((task) => task.capabilityDefault && !isDecisionTask(task.id)).map(taskRow);

/** ADR-0036: the decision default row rides the "Default models" section like
 *  every capability default (single picker; the kind rows carry the PHI opt-in
 *  explicitly below). */
const decisionDefaultRowFor = (allowedTasks: readonly AiTaskDef[]) => {
  const def = AI_TASK_DEFS[DECISION_DEFAULT_TASK_TYPE];
  if (!def || !allowedTasks.some((task) => task.id === def.id)) return null;
  return {
    ...taskRow(def),
    hintKey: 'settings.ai.task_decision_default_hint',
  };
};

/** Decision kind slots (plan 26 / ADR-0032): generated health task ids for the
 *  family `decision:<cap>` slots. Empty = inherits the Default decision model. */
const decisionSlotRowsFor = (allowedTasks: readonly AiTaskDef[]) =>
  AI_DECISION_TASK_IDS.filter((taskId) =>
    allowedTasks.some((task) => task.id === taskId),
  ).map((taskId) => ({
    ...taskRow(AI_TASK_DEFS[taskId]),
    hintKey: `settings.ai.slot_${taskId}_hint`,
  }));

/** Every remaining specialist task (no capability default, no decision slot). */
const specialistTaskRowsFor = (allowedTasks: readonly AiTaskDef[]) =>
  allowedTasks.filter((task) => !task.capabilityDefault && !isDecisionTask(task.id)).map(taskRow);

/** One Decision kinds group row (single-picker ruling, 2026-10-14):
 *  composed from the library `ModelPicker` — no explicit inherit option:
 *  an unset kind simply *is* the inherit state (the runtime already
 *  resolves it from the Default decision model). Presentation ruling
 *  (2026-10-14): the unset trigger reads the short muted state word
 *  ("Inherited"); which model it inherits from is a small "Defaults to
 *  {model}" meta line under the description, not the trigger. Clearing
 *  (X) returns the kind to inherit. The D17 PHI opt-in stays on the
 *  assignment row. */
function DecisionKindRow({
  label,
  description,
  icon: Icon,
  catalog,
  modelValue,
  inheritedLabel,
  clearLabel,
  disabled,
  meta,
  onAssign,
}: {
  label: string;
  description: string;
  icon: LucideIcon;
  catalog: ModelPickerProvider[];
  modelValue: string | null;
  inheritedLabel: string;
  clearLabel: string;
  disabled: boolean;
  meta?: React.ReactNode;
  onAssign: (modelId: string | null) => void;
}) {
  return (
    <div className="flex flex-col gap-2 rounded-[var(--as-radius-lg)] border border-[var(--as-border)] bg-[var(--as-surface-raised)] p-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex min-w-0 flex-1 items-center gap-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-[var(--as-radius)] bg-[var(--as-muted)] text-[var(--as-muted-fg)]">
          <Icon className="size-4" aria-hidden />
        </span>
        <div className="min-w-0">
          <p className="truncate text-sm font-semibold text-[var(--as-fg)]">{label}</p>
          <p className="truncate text-xs text-[var(--as-muted-fg)]">{description}</p>
          {meta ?? null}
        </div>
      </div>
      <div className="flex items-center gap-1.5 self-center">
        <ModelPicker
          providers={catalog}
          value={modelValue ?? ''}
          placeholder={inheritedLabel}
          onChange={(modelId: string | null) => onAssign(modelId)}
          disabled={disabled}
          clearable={false}
          label={label}
          hideLabel
          className="w-56"
        />
        {modelValue ? (
          <button
            type="button"
            aria-label={`${clearLabel} — ${label}`}
            disabled={disabled}
            onClick={() => onAssign(null)}
            className="cursor-pointer rounded-[var(--as-radius-sm)] p-1.5 text-[var(--as-muted-fg)] transition-colors hover:bg-[var(--as-muted)] hover:text-[var(--as-fg)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--as-focus-ring)] disabled:pointer-events-none disabled:opacity-50"
          >
            <X className="size-4" aria-hidden />
          </button>
        ) : null}
      </div>
    </div>
  );
}

const PHI_TOGGLE_KEY = 'settings.ai.phi_override';

interface TaskAssignmentProps {
  scope?: 'global' | 'tenant' | 'user';
  userId?: string;
  tenantId?: string;
}

export const TaskAssignment: React.FC<TaskAssignmentProps> = ({
  scope = 'user',
  userId,
  tenantId,
}) => {
  const { t } = useTranslation();
  const {
    providers,
    models,
    taskAssignments,
    configSummary,
    createTaskAssignment,
    updateTaskAssignment,
    deleteTaskAssignment,
    isLoading,
    error,
    clearError,
  } = useAIConfigStore();
  const apiScope = aiApiScopeFor(scope);
  const allowedTasks = AI_TASKS.filter((task) => {
    if (!isTaskAllowedAtScope(task, scope)) return false;
    const summaryPolicy = configSummary?.tasks?.[task.id]?.scope_policy;
    return summaryPolicy ? isScopePolicyAllowedAt(summaryPolicy, scope) : true;
  });
  const defaultSlotTasks = defaultSlotRowsFor(allowedTasks);
  const decisionDefaultRow = decisionDefaultRowFor(allowedTasks);
  const decisionSlotTasks = decisionSlotRowsFor(allowedTasks);
  const specialistTaskRows = specialistTaskRowsFor(allowedTasks);
  const [setupOpen, setSetupOpen] = useState(false);
  const [presets, setPresets] = useState<Record<string, ProviderPreset> | null>(null);

  useEffect(() => {
    if (presets) return;
    let cancelled = false;
    aiConfigApi
      .listProviderPresets()
      .then((data) => {
        if (!cancelled) setPresets(data.presets);
      })
      .catch(() => {
        if (!cancelled) setPresets({});
      });
    return () => {
      cancelled = true;
    };
  }, [presets]);

  /** Decision pre-suggestion (display-only, §15 embeddings-wave companion):
   *  the first preset-stamped provider whose preset declares a
   *  `decision_default` — surfaced as a hint on EMPTY decision pickers,
   *  never auto-assigned. */
  const suggestedDecisionDefault = useMemo(() => {
    if (!presets) return null;
    for (const provider of providers) {
      const preset = provider.preset_key ? presets[provider.preset_key] : undefined;
      if (preset?.decision_default) return preset.decision_default;
    }
    return null;
  }, [presets, providers]);

  const assignmentFor = (taskType: string) => {
    if (!isTaskAllowedAtScope(AI_TASK_DEFS[taskType], scope)) return undefined;
    return taskAssignments.find(
      (a) =>
        a.task_type === taskType &&
        !a.revoked_at &&
        (!a.scope || a.scope === apiScope),
    );
  };

  const catalog: ModelPickerProvider[] = useMemo(() => {
    const groups: Record<string, ModelPickerProvider> = {};
    for (const model of models) {
      if (!model.is_active) continue;
      if (scope !== 'global' && isEmbeddingsModel(model)) continue;
      const capabilities = model.capabilities?.length ? model.capabilities : ['text'];
      groups[model.provider_id] = groups[model.provider_id] ?? {
        id: model.provider_id,
        name: providers.find((p) => p.id === model.provider_id)?.name ?? `#${model.provider_id}`,
        models: [],
      };
      groups[model.provider_id].models.push({
        id: model.id,
        name: model.name || model.model_name,
        capabilities:
          scope === 'global'
            ? capabilities
            : capabilities.filter((cap) => cap !== 'embeddings'),
      });
    }
    return Object.values(groups);
  }, [providers, models, scope]);

  const decisionCatalog: ModelPickerProvider[] = useMemo(
    () =>
      catalog
        .map((provider) => ({
          ...provider,
          models: provider.models.filter((model) =>
            model.capabilities?.includes('decision'),
          ),
        }))
        .filter((provider) => provider.models.length > 0),
    [catalog],
  );

  const value: Record<string, string | null> = {};
  for (const task of [
    ...defaultSlotTasks,
    ...specialistTaskRows,
    ...decisionSlotTasks.map((entry) => ({ value: entry.value as string })),
    ...(decisionDefaultRow ? [decisionDefaultRow] : []),
  ]) {
    value[task.value] = assignmentFor(task.value)?.model_id ?? null;
  }

  // Single-picker ruling + presentation ruling (2026-10-14): an unset
  // kind's trigger reads the short muted state word "Inherited"; the
  // detail — which model the Default decision model row resolves to,
  // client-side from the value map (the runtime resolves the same thing
  // when a kind is unset) — becomes a "Defaults to {model}" meta line,
  // shown only while that row resolves. Overridden kinds show the model
  // name in the trigger and get no meta line.
  const decisionDefaultId = value[DECISION_DEFAULT_TASK_TYPE] ?? null;
  const decisionDefaultSummary = configSummary?.tasks?.[DECISION_DEFAULT_TASK_TYPE];
  const decisionDefaultName =
    decisionCatalog.flatMap((p) => p.models).find((m) => m.id === decisionDefaultId)?.name ??
    decisionDefaultSummary?.model?.name ??
    decisionDefaultSummary?.model?.model_name ??
    null;
  const inheritedLabel = t('settings.ai.inherited');
  const defaultsToLabel = decisionDefaultName
    ? t('settings.ai.defaults_to', { model: decisionDefaultName })
    : null;

  // D7 "Simplify": only when all four kinds resolve to one model and the
  // default is empty — a suggestion, never automatic.
  let simplifyModelId: string | null = null;
  if (!decisionDefaultId) {
    let resolved: string | null = null;
    let uniform = true;
    for (const task of decisionSlotTasks) {
      const kindModel = value[task.value] ?? null;
      if (!kindModel) {
        uniform = false;
        break;
      }
      if (resolved === null) resolved = kindModel;
      else if (resolved !== kindModel) {
        uniform = false;
        break;
      }
    }
    if (uniform && resolved !== null) simplifyModelId = resolved;
  }

  const assign = async (taskType: string, modelId: string | null) => {
    if (!isTaskAllowedAtScope(AI_TASK_DEFS[taskType], scope)) return;
    const existing = assignmentFor(taskType);
    if (!modelId) {
      if (existing) {
        await deleteTaskAssignment(existing.id);
      }
      return;
    }
    const selectedModel = models.find((m) => m.id === modelId);
    if (!selectedModel) return;
    if (scope !== 'global' && isEmbeddingsModel(selectedModel)) return;
    const providerId = selectedModel.provider_id;
    if (existing) {
      await updateTaskAssignment(existing.id, {
        provider_id: providerId,
        model_id: modelId,
      });
    } else {
      await createTaskAssignment({
        task_type: taskType,
        scope: apiScope,
        provider_id: providerId,
        model_id: modelId,
        ...(scope === 'user' && userId ? { user_id: userId } : {}),
        ...(scope === 'tenant' && tenantId ? { tenant_id: tenantId } : {}),
      });
    }
  };

  // §15 defaults-first IA (desktop parity): the modality slots (text /
  // vision / stt / embeddings) lead, the Decision models group follows
  // (D3/D12 — the verbatim privacy notice ships as its description, per
  // §13.5), derived tasks last.
  const sections: TaskAssignmentSection[] = [
    {
      id: 'defaults',
      label: t('settings.ai.section_defaults'),
      description:
        scope === 'global'
          ? t('settings.ai.section_defaults_hint')
          : t('settings.ai.section_defaults_hint_no_embeddings'),
      tasks: [
        ...defaultSlotTasks.map((task) => ({
          id: task.value,
          label: t(task.labelKey),
          requires: task.requires,
          icon: task.icon,
        })),
        // ADR-0036: the decision default row rides the uniform section
        // like every capability default (single picker per ADR-0037).
        ...(decisionDefaultRow
          ? [
              {
                id: decisionDefaultRow.value,
                label: t(decisionDefaultRow.labelKey),
                description: t(decisionDefaultRow.hintKey),
                requires: decisionDefaultRow.requires,
                icon: decisionDefaultRow.icon,
              },
            ]
          : []),
      ],
    },
    {
      id: 'other',
      label: t('settings.ai.section_tasks'),
      tasks: specialistTaskRows.map((task) => ({
        id: task.value,
        label: t(task.labelKey),
        requires: task.requires,
        icon: task.icon,
      })),
    },
  ];

  const togglePhi = async (taskType: string, phiAllowed: boolean) => {
    const existing = assignmentFor(taskType);
    if (!existing) return;
    await updateTaskAssignment(existing.id, { phi_allowed: phiAllowed });
  };

  const defaultTaskIds = new Set([
    ...defaultSlotTasks.map((task) => task.value),
    ...(decisionDefaultRow ? [decisionDefaultRow.value] : []),
  ]);
  const overrideCount = taskAssignments.filter(
    (assignment) =>
      !assignment.revoked_at &&
      (!assignment.scope || assignment.scope === apiScope) &&
      isTaskAllowedAtScope(AI_TASK_DEFS[assignment.task_type], scope) &&
      !defaultTaskIds.has(assignment.task_type),
  ).length;

  const renderInheritedMeta = (taskId: string) => {
    const summaryTask = configSummary?.tasks?.[taskId];
    const providerScope = summaryTask?.provider?.scope;
    if (!providerScope || !isInheritedProviderScope(providerScope, apiScope)) return null;
    return (
      <p
        className="text-xs italic text-gray-500 dark:text-gray-400"
        data-testid={`task-inherited-${taskId}`}
      >
        {t('settings.ai.inherited_from', { scope: t(aiScopeLabelKey(providerScope)) })}
      </p>
    );
  };

  const renderMeta = (task: { id: string }) => {
    const assigned = assignmentFor(task.id);
    const taskDef = AI_TASK_DEFS[task.id];
    const summaryScopePolicy = configSummary?.tasks?.[task.id]?.scope_policy;
    const scopePolicy = summaryScopePolicy ?? taskDef?.scopePolicy;
    if (scope === 'global' && scopePolicy === 'system_only') {
      return (
        <p
          className="text-xs italic text-gray-500 dark:text-gray-400"
          data-testid={`task-system-only-${task.id}`}
        >
          {t('settings.ai.system_only_hint')}
        </p>
      );
    }
    // The decision default row: D17 PHI opt-in + the empty-default
    // hint/suggestion + the D7 Simplify chip.
    if (task.id === DECISION_DEFAULT_TASK_TYPE) {
      return (
        <div className="space-y-1">
          {assigned ? (
            <label className="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
              <input
                type="checkbox"
                checked={assigned.phi_allowed ?? false}
                onChange={(e) =>
                  void togglePhi(task.id, e.target.checked).catch(() => undefined)
                }
              />
              {t('settings.ai.phi_override')}
            </label>
          ) : null}
          {!assigned ? (
            <div className="space-y-1">
              {renderInheritedMeta(task.id)}
              <p className="text-xs italic text-gray-400 dark:text-gray-500">
                {t('settings.ai.decision_defaults_empty_hint')}
                {suggestedDecisionDefault
                  ? ' ' +
                    t('settings.ai.suggested_default', {
                      model: suggestedDecisionDefault,
                    })
                  : ''}
              </p>
              {simplifyModelId ? (
                <button
                  type="button"
                  className="rounded-full border border-gray-200 px-2.5 py-1 text-[11px] text-gray-600 hover:bg-gray-50 dark:border-dark-border dark:text-dark-muted"
                  onClick={() =>
                    void assign(DECISION_DEFAULT_TASK_TYPE, simplifyModelId).catch(
                      () => undefined,
                    )
                  }
                >
                  {t('settings.ai.decision_simplify_use_as_default', {
                    model:
                      decisionCatalog
                        .flatMap((p) => p.models)
                        .find((m) => m.id === simplifyModelId)?.name ?? simplifyModelId,
                  })}
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      );
    }
    if (isDecisionSlot(task.id)) return null;
    if (assigned) return null;
    const inheritedMeta = renderInheritedMeta(task.id);
    if (inheritedMeta) return inheritedMeta;
    return (
      <p className="text-xs italic text-gray-500 dark:text-gray-500">
        {t('settings.ai.not_assigned_hint', {
          scope:
            scope === 'user'
              ? t('settings.ai.scope_org')
              : t('settings.ai.scope_system'),
        })}
      </p>
    );
  };

  return (
    <div className="max-w-3xl space-y-4">
      <p className="text-sm text-gray-500 dark:text-dark-muted">{t('settings.ai.tasks_hint')}</p>
      {!configSummary?.tasks?.default?.model ? (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50 p-3 dark:border-amber-900/50 dark:bg-amber-900/20">
          <span className="text-sm text-amber-700 dark:text-amber-400">
            {t('settings.ai.setup.no_model_deep_link')}
          </span>
          <Button size="sm" variant="ghost" onClick={() => setSetupOpen(true)}>
            <Sparkles aria-hidden />
            {t('settings.ai.setup.open')}
          </Button>
        </div>
      ) : null}
      {error ? (
        <div
          role="alert"
          className="flex items-center justify-between rounded-lg border border-red-200 bg-red-100 p-3 dark:border-red-900/50 dark:bg-red-900/30"
        >
          <span className="text-sm text-red-700 dark:text-red-300">{error}</span>
          <button
            type="button"
            onClick={clearError}
            className="px-2 py-1 text-xs font-bold underline"
          >
            {t('settings.ai.dismiss')}
          </button>
        </div>
      ) : null}
      <TaskAssignmentPicker
        sections={[sections[0]]}
        providers={catalog}
        value={value}
        onAssign={(taskId, modelId) =>
          void assign(taskId, modelId || null).catch(() => undefined)
        }
        clearLabel={t('settings.ai.clear_assignment')}
        disabled={isLoading}
        renderMeta={renderMeta}
      />

      {/* ADR-0070: per-task overrides (specialist tasks + decision kinds) are
          advanced, collapsed by default in every scope. */}
      <details
        className="group rounded-lg border border-gray-200 bg-white dark:border-dark-border dark:bg-dark-surface"
        key={scope}
        data-testid="task-overrides-advanced"
      >
        <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2">
          <span className="text-sm font-semibold text-gray-900 dark:text-dark-text">
            {t('settings.ai.advanced_title')}
          </span>
          <span className="flex items-center gap-2 text-xs text-gray-500 dark:text-dark-muted">
            {t('settings.ai.advanced_count', { count: overrideCount })}
            <ChevronDown className="size-4 transition-transform group-open:rotate-180" aria-hidden />
          </span>
        </summary>
        <div className="space-y-3 border-t border-gray-200 p-3 dark:border-dark-border">
          <p className="text-xs text-gray-500 dark:text-dark-muted">
            {t('settings.ai.advanced_hint')}
          </p>
          <TaskAssignmentPicker
            sections={[sections[1]]}
            providers={catalog}
            value={value}
            onAssign={(taskId, modelId) =>
              void assign(taskId, modelId || null).catch(() => undefined)
            }
            clearLabel={t('settings.ai.clear_assignment')}
            disabled={isLoading}
            renderMeta={renderMeta}
          />
          {/* Decision kinds group (single-picker ruling, 2026-10-14): the
              four kind rows — empty = inherits the Default decision model
              (trigger reads the short "Inherited" state word; the resolved
              model is the "Defaults to …" meta line); the privacy notice
              (§13.5) is the section description. */}
          <div className="flex flex-col gap-2">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-dark-muted">
                {t('settings.ai.section_decision_kinds')}
              </p>
              <p className="mt-0.5 text-xs text-gray-500 dark:text-dark-muted">
                {t('settings.ai.decision_privacy')}
              </p>
            </div>
            {decisionSlotTasks.map((task) => {
              const kindModel = value[task.value] ?? null;
              const kindAssigned = assignmentFor(task.value);
              return (
                <DecisionKindRow
                  key={task.value}
                  label={t(task.labelKey)}
                  description={t(task.hintKey)}
                  icon={task.icon}
                  catalog={decisionCatalog}
                  modelValue={kindModel}
                  inheritedLabel={inheritedLabel}
                  clearLabel={t('settings.ai.clear_assignment')}
                  disabled={isLoading}
                  meta={
                    <div className="space-y-1">
                      {!kindModel ? renderInheritedMeta(task.value) : null}
                      {!kindModel && defaultsToLabel ? (
                        <p className="text-xs text-gray-500 dark:text-gray-400">{defaultsToLabel}</p>
                      ) : null}
                      {kindAssigned ? (
                        // D17 PHI scope guard: the explicit opt-in lives on
                        // the decision assignment itself.
                        <label className="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
                          <input
                            type="checkbox"
                            checked={kindAssigned.phi_allowed ?? false}
                            onChange={(e) =>
                              void togglePhi(task.value, e.target.checked).catch(() => undefined)
                            }
                          />
                          {t(PHI_TOGGLE_KEY)}
                        </label>
                      ) : null}
                      {!kindModel && suggestedDecisionDefault && !decisionDefaultId ? (
                        <p
                          className="text-xs italic text-gray-400 dark:text-gray-500"
                          data-testid="decision-suggestion"
                        >
                          {t('settings.ai.suggested_default', { model: suggestedDecisionDefault })}
                        </p>
                      ) : null}
                    </div>
                  }
                  onAssign={(modelId) =>
                    void assign(task.value, modelId).catch(() => undefined)
                  }
                />
              );
            })}
          </div>
        </div>
      </details>
      <ProviderSetupModal
        open={setupOpen}
        scope={scope}
        onClose={() => setSetupOpen(false)}
        onManual={() => setSetupOpen(false)}
        onContinueToTasks={() => setSetupOpen(false)}
      />
    </div>
  );
};
