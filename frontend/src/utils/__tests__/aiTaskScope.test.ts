import { describe, expect, it } from 'vitest';
import {
  aiApiScopeFor,
  aiScopeLabelKey,
  isEmbeddingsModel,
  isEmbeddingsTask,
  isInheritedProviderScope,
  isScopePolicyAllowedAt,
  isTaskAllowedAtScope,
} from '../aiTaskScope';
import { AI_TASK_DEFS, AI_TASKS, type AiTaskScopePolicy } from '../../generated/taskRegistry';

describe('AI task scope policy helper (plan 260)', () => {
  it('maps the settings surface to the API scope vocabulary', () => {
    expect(aiApiScopeFor('global')).toBe('SYSTEM');
    expect(aiApiScopeFor('tenant')).toBe('TENANT');
    expect(aiApiScopeFor('user')).toBe('USER');
  });

  it('allows each policy only on the layers named by the registry', () => {
    const policies: AiTaskScopePolicy[] = [
      'system_only',
      'tenant_overridable',
      'user_overridable',
    ];
    for (const policy of policies) {
      expect(isScopePolicyAllowedAt(policy, 'global')).toBe(true);
      expect(isScopePolicyAllowedAt(policy, 'tenant')).toBe(policy !== 'system_only');
      expect(isScopePolicyAllowedAt(policy, 'user')).toBe(policy === 'user_overridable');
    }
  });

  it('filters the generated registry by surface: personal, tenant, system', () => {
    const ids = (scope: 'global' | 'tenant' | 'user') =>
      AI_TASKS.filter((task) => isTaskAllowedAtScope(task, scope)).map((task) => task.id);

    expect(ids('user')).not.toContain('embed');
    expect(ids('user')).not.toContain('define_anatomy_graph');
    expect(ids('user')).not.toContain('suggest_category_icon');
    expect(ids('user')).not.toContain('generate_category_icon');
    expect(ids('user')).toContain('chat');

    expect(ids('tenant')).not.toContain('embed');
    expect(ids('tenant')).not.toContain('suggest_category_icon');
    expect(ids('tenant')).toContain('define_anatomy_graph');

    expect(ids('global')).toEqual(AI_TASKS.map((task) => task.id));
  });

  it('treats embeddings as system-only regardless of registry capability', () => {
    expect(isEmbeddingsTask({ id: 'embed', capability: 'embeddings' })).toBe(true);
    expect(isEmbeddingsTask({ id: 'custom', capability: 'embeddings' })).toBe(true);
    expect(
      isTaskAllowedAtScope(
        { id: 'embed', capability: 'embeddings', scopePolicy: 'system_only' },
        'tenant',
      ),
    ).toBe(false);
    expect(
      isTaskAllowedAtScope(
        { id: 'embed', capability: 'embeddings', scopePolicy: 'system_only' },
        'global',
      ),
    ).toBe(true);
    expect(AI_TASK_DEFS.embed.scopePolicy).toBe('system_only');
  });

  it('detects embedding-capable models', () => {
    expect(isEmbeddingsModel({ capabilities: ['embeddings'] })).toBe(true);
    expect(isEmbeddingsModel({ capabilities: ['text', 'embeddings'] })).toBe(true);
    expect(isEmbeddingsModel({ capabilities: ['text', 'vision'] })).toBe(false);
  });

  it('labels inherited provider scopes consistently with provider badges', () => {
    expect(aiScopeLabelKey('SYSTEM')).toBe('settings.ai.scope_system');
    expect(aiScopeLabelKey('TENANT')).toBe('settings.ai.scope_org');
    expect(aiScopeLabelKey('USER')).toBe('settings.ai.scope_personal');
    expect(isInheritedProviderScope('SYSTEM', 'USER')).toBe(true);
    expect(isInheritedProviderScope('TENANT', 'USER')).toBe(true);
    expect(isInheritedProviderScope('SYSTEM', 'TENANT')).toBe(true);
    expect(isInheritedProviderScope('USER', 'USER')).toBe(false);
    expect(isInheritedProviderScope('TENANT', 'TENANT')).toBe(false);
    expect(isInheritedProviderScope('SYSTEM', 'SYSTEM')).toBe(false);
  });
});
