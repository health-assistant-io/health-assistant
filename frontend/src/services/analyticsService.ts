import api from '../api/axios';
import { db } from './db';
import { DataSourceType } from '../types/biomarker';

export { getCgmAnalytics } from './cgmService';
export type {
  CgmAgp,
  CgmAgpBin,
  CgmAgpReason,
  CgmAnalyticsParams,
  CgmAnalyticsResponse,
  CgmBurdenStat,
  CgmGmi,
  CgmMetrics,
  CgmQuality,
  CgmRangeStat,
  CgmSource,
  CgmThresholdOverrides,
  CgmThresholdRangeStat,
  CgmThresholds,
  CgmWindow,
} from './cgmService';

export async function getDashboardData(
  _tenantId: string,
  patientId?: string,
  period: string = 'last-30-days'
): Promise<{
  recent_documents: Array<{
    id: string;
    filename: string;
    created_at: string;
  }>;
  upcoming_appointments: Array<{
    id: string;
    title: string;
    date: string;
  }>;
  alerts: Array<{
    type: string;
    message: string;
    timestamp: string;
  }>;
  summary: {
    total_documents: number;
    total_observations: number;
    last_upload: string;
  };
  latest_examination?: {
    id: string;
    examination_date: string;
    notes: string;
    category: string;
    doctor_name: string;
  };
  latest_imaging?: Array<{
    id: string;
    date: string;
    title: string;
    status: string;
    conclusion?: string;
  }>;
  latest_labs?: Array<{
    name: string;
    result: any;
    unit: string;
    date: string;
    status: string;
  }>;
}> {
  try {
    const response = await api.get<{
      recent_documents: Array<{ id: string; filename: string; created_at: string }>;
      upcoming_appointments: Array<{ id: string; title: string; date: string }>;
      alerts: Array<{ type: string; message: string; timestamp: string }>;
      summary: { total_documents: number; total_observations: number; last_upload: string };
      latest_examination?: any;
      latest_imaging?: any[];
      latest_labs?: any[];
    }>(
      '/analytics/dashboard',
      {
        params: {
          patient_id: patientId,
          period
        }
      }
    );
    
    // Cache the dashboard data if we have patientId
    if (patientId && response.data) {
       db.dashboardData.put({
          patient_id: patientId,
          period,
          data: response.data,
          updatedAt: Date.now()
       });
    }
    
    return response.data;
  } catch (error) {
    if (!navigator.onLine && patientId) {
      const cached = await db.dashboardData.where({ patient_id: patientId, period }).first();
      if (cached) return cached.data;
    }
    throw error;
  }
}

export async function getCachedDashboardData(patientId: string, period: string) {
  const cached = await db.dashboardData.where({ patient_id: patientId, period }).first();
  return cached?.data || null;
}

export async function getBiomarkerTrends(
  _tenantId: string,
  biomarkerCodes?: string,
  period: string = 'last-6-months',
  patientId?: string,
  aggregation?: string
): Promise<{
  biomarkers: {
    [key: string]: Array<{
      date: string;
      value: number;
      unit: string;
      name: string;
      examination_id?: string;
      examination_name?: string;
      status?: string;
      source_type?: DataSourceType;
      source_name?: string;
      source_id?: string;
      source_category?: string;
    }>;
  };
}> {
  try {
    const response = await api.get<{
      biomarkers: {
        [key: string]: Array<{
          date: string;
          value: number;
          unit: string;
          name: string;
        }>;
      };
    }>(`/analytics/trends`, {
      params: {
        biomarker_codes: biomarkerCodes,
        period,
        patient_id: patientId,
        aggregation: aggregation
      }
    });
    
    // Proactively cache if we are online and have patient context
    if (patientId && response.data && !biomarkerCodes) {
       db.biomarkerTrends.put({
          patient_id: patientId,
          period,
          data: response.data,
          updatedAt: Date.now()
       });
    }
    
    return response.data;
  } catch (error) {
    if (!navigator.onLine && patientId && !biomarkerCodes) {
      const cached = await db.biomarkerTrends.where({ patient_id: patientId, period }).first();
      if (cached) return cached.data;
    }
    throw error;
  }
}

export async function getDashboardBiomarkerTrends(
  tenantId: string,
  biomarkerCodes: string,
  patientId: string,
): Promise<{ biomarkers: Record<string, any[]> }> {
  const allTime = await getBiomarkerTrends(
    tenantId,
    biomarkerCodes,
    'all-time',
    patientId,
    '1 month',
  );
  const allBiomarkers = allTime?.biomarkers ?? {};
  const telemetrySlugs = Object.entries(allBiomarkers)
    .filter(([, points]) =>
      Array.isArray(points) &&
      points.some((point: any) => point?.source_type === 'telemetry'),
    )
    .map(([slug]) => slug);
  if (telemetrySlugs.length === 0) return { biomarkers: allBiomarkers };

  const merged: Record<string, any[]> = { ...allBiomarkers };
  const remaining = new Set(telemetrySlugs);
  for (const window of [
    { period: 'last-7-days', aggregation: '1 hour' },
    { period: 'last-30-days', aggregation: '1 day' },
  ]) {
    if (remaining.size === 0) break;
    try {
      const recent = await getBiomarkerTrends(
        tenantId,
        Array.from(remaining).join(','),
        window.period,
        patientId,
        window.aggregation,
      );
      const recentBiomarkers = recent?.biomarkers ?? {};
      for (const slug of Array.from(remaining)) {
        const points = recentBiomarkers[slug];
        if (Array.isArray(points) && points.length > 0) {
          merged[slug] = points;
          remaining.delete(slug);
        }
      }
    } catch {
      // Keep the all-time series when a recent telemetry fetch is unavailable.
    }
  }
  return { biomarkers: merged };
}

export async function getCachedBiomarkerTrends(patientId: string, period: string) {
  const cached = await db.biomarkerTrends.where({ patient_id: patientId, period }).first();
  return cached?.data || null;
}

export async function getAnalyticsSummary(
  _tenantId: string,
  patientId?: string,
  period: string = 'last-year'
): Promise<{
  total_documents: number;
  total_observations: number;
  total_medications: number;
  active_alerts: number;
  last_upload: string;
}> {
  const response = await api.get<{
    total_documents: number;
    total_observations: number;
    total_medications: number;
    active_alerts: number;
    last_upload: string;
  }>(
    '/analytics/summary',
    {
      params: {
        patient_id: patientId,
        period
      }
    }
  );
  return response.data;
}

export async function getCategoryAnalytics(
  categoryName: string,
  patientId?: string
): Promise<any> {
  const response = await api.get(`/analytics/category/${categoryName}`, {
    params: {
      patient_id: patientId
    }
  });
  return response.data;
}

export async function getAvailableCategories(patientId?: string): Promise<string[]> {
  const response = await api.get<{ categories: string[] }>('/analytics/available-categories', {
    params: {
      patient_id: patientId
    }
  });
  return response.data.categories;
}

export interface BiomarkerAnomaly {
  type: 'statistical_anomaly';
  kind?: 'spike' | 'drop';
  message: string;
  severity: 'info' | 'warning' | 'critical';
  biomarker?: string;
  biomarker_slug?: string;
  biomarker_id?: string;
  value?: number;
  unit?: string;
  z_score?: number;
  window_start?: string;
  window_end?: string;
  detected_at?: string;
  resolved_at?: string | null;
}

export async function getAnomalies(patientId?: string, biomarkerCodes?: string): Promise<BiomarkerAnomaly[]> {
  try {
    const response = await api.get<{ anomalies: BiomarkerAnomaly[] }>('/analytics/anomalies', {
      params: { patient_id: patientId, biomarker_codes: biomarkerCodes }
    });
    return response.data.anomalies ?? [];
  } catch {
    return [];
  }
}
