import { Activity, type LucideIcon } from 'lucide-react';
import type { ComponentType } from 'react';

import type { Biomarker } from '../../types/biomarker';
import { CgmAnalyticsTab } from './CgmAnalyticsTab';

export interface ReportComponentProps {
  biomarker: Biomarker;
  patientId: string;
}

export type ReportId = 'cgm';

export interface ReportDefinition {
  readonly labelKey: string;
  readonly icon: LucideIcon;
  readonly component: ComponentType<ReportComponentProps>;
}

const REPORT_REGISTRY: ReadonlyMap<ReportId, ReportDefinition> = new Map<
  ReportId,
  ReportDefinition
>([
  [
    'cgm',
    {
      labelKey: 'biomarkers.tab_cgm',
      icon: Activity,
      component: CgmAnalyticsTab,
    },
  ],
]);

export const REPORT_IDS: readonly ReportId[] = Array.from(REPORT_REGISTRY.keys());

export function getReportDefinition(id: string): ReportDefinition | null {
  if (typeof id !== 'string') return null;
  return REPORT_REGISTRY.get(id as ReportId) ?? null;
}

export function reportIdsFromBiomarker(
  availableReports: readonly string[] | null | undefined,
): ReportId[] {
  if (!Array.isArray(availableReports)) return [];
  const seen = new Set<ReportId>();
  const ids: ReportId[] = [];
  for (const id of availableReports) {
    if (typeof id !== 'string') continue;
    if (!getReportDefinition(id)) continue;
    const reportId = id as ReportId;
    if (seen.has(reportId)) continue;
    seen.add(reportId);
    ids.push(reportId);
  }
  return ids;
}
