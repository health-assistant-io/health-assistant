import { describe, it, expect, vi, beforeEach } from 'vitest';
import api from '../../api/axios';
import { integrationService, type ConsentDecisionRequest } from '../integrationService';

vi.mock('../../api/axios', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    delete: vi.fn(),
  },
}));

describe('integrationService catalog / lifecycle methods', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('GETs the schema-versioned catalog scoped to the patient', async () => {
    const payload = { schemaVersion: 1, catalog: { integrations: [], devices: { devices: [] } } };
    (api.get as any).mockResolvedValue({ data: payload });
    const result = await integrationService.getCatalog('pat-1');
    expect(api.get).toHaveBeenCalledWith('/integrations/catalog?patient_id=pat-1');
    expect(result).toEqual(payload);
  });

  it('fetches catalog assets as a blob by encoded asset id', async () => {
    const blob = new Blob(['png'], { type: 'image/png' });
    (api.get as any).mockResolvedValue({ data: blob });
    const result = await integrationService.getCatalogAsset('withings');
    expect(api.get).toHaveBeenCalledWith('/integrations/catalog/assets/withings', {
      responseType: 'blob',
    });
    expect(result).toBe(blob);
  });

  it('GETs bundled-manifest consent state for a domain', async () => {
    const consent = {
      extensionId: 'withings',
      version: '1.1.0',
      capabilities: ['sync', 'secrets'],
      decisions: {},
      echo: { digest: 'a'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
    };
    (api.get as any).mockResolvedValue({ data: consent });
    const result = await integrationService.getConsent('withings');
    expect(api.get).toHaveBeenCalledWith('/integrations/withings/consent');
    expect(result).toEqual(consent);
  });

  it('POSTs consent decisions with the host echo', async () => {
    const body: ConsentDecisionRequest = {
      decisions: { sync: 'granted', secrets: 'denied' },
      echo: { digest: 'b'.repeat(64), capabilities: ['sync', 'secrets'], version: '1.1.0' },
    };
    (api.post as any).mockResolvedValue({ data: { ...body, decisions: body.decisions } });
    const result = await integrationService.recordConsent('withings', body);
    expect(api.post).toHaveBeenCalledWith('/integrations/withings/consent', body);
    expect(result.decisions).toEqual(body.decisions);
  });

  it('POSTs pause and resume with the patient query', async () => {
    (api.post as any).mockResolvedValue({ data: { status: 'PAUSED' } });
    await integrationService.pauseIntegration('inst-1', 'pat-1');
    expect(api.post).toHaveBeenCalledWith('/integrations/instance/inst-1/pause?patient_id=pat-1');

    (api.post as any).mockResolvedValue({ data: { status: 'ACTIVE' } });
    await integrationService.resumeIntegration('inst-1', 'pat-1');
    expect(api.post).toHaveBeenCalledWith('/integrations/instance/inst-1/resume?patient_id=pat-1');
  });

  it('accepts pause/resume without a patient id', async () => {
    (api.post as any).mockResolvedValue({ data: { status: 'PAUSED' } });
    await integrationService.pauseIntegration('inst-1');
    expect(api.post).toHaveBeenCalledWith('/integrations/instance/inst-1/pause');
  });

  it('GETs instance diagnostics scoped to the patient', async () => {
    const diagnostics = { integrationId: 'inst-1', requestCount: 3, circuit: { state: 'closed' } };
    (api.get as any).mockResolvedValue({ data: diagnostics });
    const result = await integrationService.getDiagnostics('inst-1', 'pat-1');
    expect(api.get).toHaveBeenCalledWith(
      '/integrations/instance/inst-1/diagnostics?patient_id=pat-1',
    );
    expect(result).toEqual(diagnostics);
  });

  it('DELETEs an instance and returns the dataRetention summary', async () => {
    const result = {
      message: 'Integration removed successfully.',
      dataRetention: {
        deleted: ['integration_instance', 'integration_credentials'],
        retained: ['stored_observations_and_clinical_records', 'revoked_share_links'],
      },
    };
    (api.delete as any).mockResolvedValue({ data: result });
    const response = await integrationService.removeIntegration('inst-1', 'pat-1');
    expect(api.delete).toHaveBeenCalledWith('/integrations/instance/inst-1?patient_id=pat-1');
    expect(response.dataRetention?.deleted).toContain('integration_instance');
    expect(response.dataRetention?.retained).toContain('revoked_share_links');
  });
});
