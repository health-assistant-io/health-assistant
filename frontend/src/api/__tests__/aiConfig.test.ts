import { beforeEach, describe, expect, it, vi } from 'vitest';

import api from '../axios';
import { aiConfigApi } from '../aiConfig';

vi.mock('../axios', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
}));

const ok = { data: {} };

describe('aiConfig API canonical paths (plan 89-4c)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    (api.get as any).mockResolvedValue(ok);
    (api.post as any).mockResolvedValue(ok);
    (api.put as any).mockResolvedValue(ok);
    (api.delete as any).mockResolvedValue(ok);
  });

  it('uses /ai for providers, models and task assignments', async () => {
    await aiConfigApi.getProviders();
    await aiConfigApi.getProvider('provider-1');
    await aiConfigApi.getProviderWithModels('provider-1');
    await aiConfigApi.fetchExternalModels('provider-1');
    await aiConfigApi.getModelsForProvider('provider-1');
    await aiConfigApi.getModel('model-1');
    await aiConfigApi.getTaskAssignments();
    await aiConfigApi.getTaskAssignment('assignment-1');
    await aiConfigApi.getActiveTaskAssignment('chat');

    expect(api.get).toHaveBeenNthCalledWith(1, '/ai/providers?');
    expect(api.get).toHaveBeenNthCalledWith(2, '/ai/providers/provider-1');
    expect(api.get).toHaveBeenNthCalledWith(3, '/ai/providers/provider-1/with-models');
    expect(api.get).toHaveBeenNthCalledWith(
      4,
      '/ai/providers/provider-1/fetch-external-models',
    );
    expect(api.get).toHaveBeenNthCalledWith(5, '/ai/providers/provider-1/models?');
    expect(api.get).toHaveBeenNthCalledWith(6, '/ai/models/model-1');
    expect(api.get).toHaveBeenNthCalledWith(7, '/ai/tasks?');
    expect(api.get).toHaveBeenNthCalledWith(8, '/ai/tasks/assignment-1');
    expect(api.get).toHaveBeenNthCalledWith(9, '/ai/tasks/active/chat?');
  });

  it('keeps product-specific/config paths under /ai-config', async () => {
    await aiConfigApi.updateAISettings({ ai_agent_max_iterations: 4 });
    await aiConfigApi.getConfigSummary();
    await aiConfigApi.getDefaultForTask('chat');
    await aiConfigApi.listProviderPresets();

    expect(api.put).toHaveBeenCalledWith('/ai-config/settings?scope=TENANT', {
      ai_agent_max_iterations: 4,
    });
    expect(api.get).toHaveBeenNthCalledWith(1, '/ai-config/summary?');
    expect(api.get).toHaveBeenNthCalledWith(2, '/ai-config/default-for-task/chat?');
    expect(api.get).toHaveBeenNthCalledWith(3, '/ai-config/provider-presets');
  });

  it('uses /ai for provider/model/assignment writes', async () => {
    await aiConfigApi.createProvider({
      name: 'Provider',
      provider_type: 'openai',
      api_base: 'https://api.example.com/v1',
    });
    await aiConfigApi.updateProvider('provider-1', { name: 'Renamed' });
    await aiConfigApi.deleteProvider('provider-1');
    await aiConfigApi.createModel('provider-1', {
      provider_id: 'provider-1',
      name: 'Model',
      model_name: 'model-1',
    });
    await aiConfigApi.updateModel('model-1', { name: 'Renamed' });
    await aiConfigApi.deleteModel('model-1');
    await aiConfigApi.createTaskAssignment({ task_type: 'chat' });
    await aiConfigApi.updateTaskAssignment('assignment-1', { provider_id: 'provider-1' });
    await aiConfigApi.deleteTaskAssignment('assignment-1');

    expect(api.post).toHaveBeenNthCalledWith(1, '/ai/providers', expect.any(Object));
    expect(api.put).toHaveBeenNthCalledWith(1, '/ai/providers/provider-1', {
      name: 'Renamed',
    });
    expect(api.delete).toHaveBeenNthCalledWith(1, '/ai/providers/provider-1');
    expect(api.post).toHaveBeenNthCalledWith(
      2,
      '/ai/providers/provider-1/models',
      expect.any(Object),
    );
    expect(api.put).toHaveBeenNthCalledWith(2, '/ai/models/model-1', {
      name: 'Renamed',
    });
    expect(api.delete).toHaveBeenNthCalledWith(2, '/ai/models/model-1');
    expect(api.post).toHaveBeenNthCalledWith(3, '/ai/tasks', expect.any(Object));
    expect(api.put).toHaveBeenNthCalledWith(3, '/ai/tasks/assignment-1', {
      provider_id: 'provider-1',
    });
    expect(api.delete).toHaveBeenNthCalledWith(3, '/ai/tasks/assignment-1');
  });
});
