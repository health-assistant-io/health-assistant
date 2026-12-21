import { describe, it, expect, vi, beforeEach } from 'vitest';
import api from '../../api/axios';
import { getCgmAnalytics } from '../cgmService';
import { makeCgmResponse } from '../../components/biomarkers/__tests__/cgmTestFixtures';

describe('cgmService.getCgmAnalytics', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.get = vi.fn();
  });

  it('GETs /analytics/cgm with patient_id, days, biomarker_code and timezone', async () => {
    const response = makeCgmResponse();
    (api.get as any).mockResolvedValueOnce({ data: response });

    const result = await getCgmAnalytics({
      patientId: 'p1',
      days: 30,
      biomarkerCode: '2339-0',
      timezone: 'Europe/Athens',
    });

    expect(api.get).toHaveBeenCalledWith('/analytics/cgm', {
      params: {
        patient_id: 'p1',
        days: 30,
        biomarker_code: '2339-0',
        timezone: 'Europe/Athens',
      },
    });
    expect(result).toEqual(response);
    expect(result.metrics?.timeInRange.percent).toBe(72.5);
    expect(result.agp.bins).toHaveLength(48);
    expect(result.schemaVersion).toBe(1);
  });

  it('maps explicit start/end dates and threshold overrides', async () => {
    (api.get as any).mockResolvedValueOnce({ data: makeCgmResponse() });

    await getCgmAnalytics({
      patientId: 'p2',
      startDate: '2026-12-01',
      endDate: '2026-12-10',
      biomarkerCode: 'glucose-fasting',
      timezone: 'UTC',
      thresholds: { veryLow: 50, low: 65, high: 190, veryHigh: 260 },
    });

    expect(api.get).toHaveBeenCalledWith('/analytics/cgm', {
      params: {
        patient_id: 'p2',
        start_date: '2026-12-01',
        end_date: '2026-12-10',
        biomarker_code: 'glucose-fasting',
        timezone: 'UTC',
        very_low: 50,
        low: 65,
        high: 190,
        very_high: 260,
      },
    });
  });

  it('omits undefined optional parameters', async () => {
    (api.get as any).mockResolvedValueOnce({ data: makeCgmResponse() });

    await getCgmAnalytics({ patientId: 'p1', days: 14 });

    expect(api.get).toHaveBeenCalledWith('/analytics/cgm', {
      params: { patient_id: 'p1', days: 14 },
    });
  });

  it('propagates request errors to the caller', async () => {
    const error = {
      response: {
        status: 400,
        data: { detail: { code: 'cgm_invalid_window', message: 'invalid' } },
      },
    };
    (api.get as any).mockRejectedValueOnce(error);

    await expect(getCgmAnalytics({ patientId: 'p1', days: 200 })).rejects.toBe(error);
  });
});
