import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../api/axios', () => ({ default: { get: vi.fn() } }));
vi.mock('../db', () => ({
  db: { examinations: { get: vi.fn().mockResolvedValue(undefined), put: vi.fn() } },
}));
vi.mock('../aiAssistanceService', () => ({ getAIAssistance: vi.fn() }));

import api from '../../api/axios';
import { getDoctorExaminations, getExaminations } from '../examinationService';

const get = vi.mocked(api.get);
const visits = (count: number, from = 0) =>
  Array.from({ length: count }, (_, i) => ({ id: `e${from + i}` }));

describe('examinationService', () => {
  beforeEach(() => get.mockReset());

  it('sends no doctor filter unless asked', async () => {
    get.mockResolvedValueOnce({ data: [] });
    await getExaminations('p1');
    expect(get).toHaveBeenCalledWith('/examinations', {
      params: { patient_id: 'p1', limit: 50, offset: 0 },
    });
  });

  it('asks the API for one doctor and reads every page', async () => {
    get
      .mockResolvedValueOnce({ data: visits(200) })
      .mockResolvedValueOnce({ data: visits(3, 200) });
    const result = await getDoctorExaminations('d1');
    expect(result).toHaveLength(203);
    expect(get.mock.calls.map(([, config]) => config?.params)).toEqual([
      { doctor_id: 'd1', limit: 200, offset: 0 },
      { doctor_id: 'd1', limit: 200, offset: 200 },
    ]);
  });
});
