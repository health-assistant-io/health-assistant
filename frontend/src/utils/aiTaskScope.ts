import type { AiTaskDef, AiTaskScopePolicy } from '../generated/taskRegistry';

/** Health AI settings surfaces: system admin, tenant admin, personal user. */
export type AiConfigScope = 'global' | 'tenant' | 'user';
export type AiApiScope = 'SYSTEM' | 'TENANT' | 'USER';

const ALLOWED_POLICIES: Record<AiConfigScope, readonly AiTaskScopePolicy[]> = {
  global: ['system_only', 'tenant_overridable', 'user_overridable'],
  tenant: ['tenant_overridable', 'user_overridable'],
  user: ['user_overridable'],
};

export function aiApiScopeFor(scope: AiConfigScope): AiApiScope {
  if (scope === 'global') return 'SYSTEM';
  if (scope === 'tenant') return 'TENANT';
  return 'USER';
}

export function isScopePolicyAllowedAt(
  policy: AiTaskScopePolicy,
  scope: AiConfigScope,
): boolean {
  return ALLOWED_POLICIES[scope].includes(policy);
}

/** Embeddings are system-only (plan 260) — no user or tenant embeds. */
export function isEmbeddingsTask(task: { id?: string; capability?: string }): boolean {
  return task.capability === 'embeddings' || task.id === 'embed';
}

export function isTaskAllowedAtScope(
  task: Pick<AiTaskDef, 'id' | 'capability' | 'scopePolicy'> | undefined,
  scope: AiConfigScope,
): boolean {
  if (!task) return false;
  if (isEmbeddingsTask(task)) return scope === 'global';
  return isScopePolicyAllowedAt(task.scopePolicy, scope);
}

export function isEmbeddingsModel(model: { capabilities?: readonly string[] }): boolean {
  return Boolean(model.capabilities?.includes('embeddings'));
}

/** Inherited-provider scope label key, matching the provider-card badges. */
export function aiScopeLabelKey(scope: AiApiScope): string {
  if (scope === 'SYSTEM') return 'settings.ai.scope_system';
  if (scope === 'TENANT') return 'settings.ai.scope_org';
  return 'settings.ai.scope_personal';
}

const API_SCOPE_RANK: Record<AiApiScope, number> = {
  SYSTEM: 0,
  TENANT: 1,
  USER: 2,
};

/** True when the resolved provider comes from a broader layer than the surface. */
export function isInheritedProviderScope(
  providerScope: AiApiScope,
  activeScope: AiApiScope,
): boolean {
  return API_SCOPE_RANK[providerScope] < API_SCOPE_RANK[activeScope];
}
