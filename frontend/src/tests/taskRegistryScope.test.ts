import { describe, expect, it } from 'vitest';
import {
  AI_TASKS,
  AI_TASK_DEFS,
  type AiTaskScopePolicy,
} from '../generated/taskRegistry';

const EXPECTED_POLICIES: Record<string, AiTaskScopePolicy> = {
  embed: 'system_only',
  suggest_category_icon: 'system_only',
  generate_category_icon: 'system_only',
  define_anatomy_graph: 'tenant_overridable',
  chat: 'user_overridable',
  default: 'user_overridable',
  ocr: 'user_overridable',
  transcription: 'user_overridable',
  decision: 'user_overridable',
};

describe('generated AI task registry — scope policy (plan 260)', () => {
  it('declares a valid scope policy on every registry task', () => {
    for (const task of AI_TASKS) {
      expect(['system_only', 'tenant_overridable', 'user_overridable']).toContain(
        task.scopePolicy,
      );
    }
  });

  it('pins the health task-scope classification', () => {
    for (const [taskId, policy] of Object.entries(EXPECTED_POLICIES)) {
      expect(AI_TASK_DEFS[taskId]?.scopePolicy, taskId).toBe(policy);
    }
    expect(AI_TASK_DEFS.embed.capability).toBe('embeddings');
    expect(AI_TASK_DEFS.embed.scopePolicy).toBe('system_only');
  });
});
