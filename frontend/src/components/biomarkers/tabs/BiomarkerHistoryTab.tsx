/**
 * BiomarkerDetail "Observations" tab — the longitudinal results table.
 * Extracted from the inline body so the detail page stays navigable as new
 * tabs are added. Offers:
 *  - header "Log Reading" button + empty-state CTA
 *  - per-row Edit + Delete actions for manually-created records
 *
 * Branches on ``biomarker.value_type``:
 *  - QUANTITY: numeric value badge + unit column.
 *  - STATE: color-coded state pill; unit column hidden (categorical = unitless).
 */
import React from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { DataTable } from '@neuronection/assistant-ui';
import { ChevronRight, Layers, Activity, Pencil, Trash2 } from 'lucide-react';
import { formatUnit, formatBiomarkerValue } from '../../../utils/biomarkerUtils';
import type { BiomarkerPrecisionProfile } from '../../../utils/biomarkerUtils';
import type { Biomarker } from '../../../types/biomarker';

interface BiomarkerHistoryTabProps {
  biomarker: Biomarker;
  filteredTrends: any[];
  precisionProfile: BiomarkerPrecisionProfile;
  /** Fired when the user clicks "Log Reading". Parent owns the modal mount. */
  onLogReading?: () => void;
  /** Fired when the user clicks the row's edit button. Parent owns the modal. */
  onEditRecord?: (trendRow: any) => void;
  /** Fired when the user clicks the row's delete button. Parent owns the confirm. */
  onDeleteRecord?: (trendRow: any) => void;
}

export const BiomarkerHistoryTab: React.FC<BiomarkerHistoryTabProps> = ({
  biomarker,
  filteredTrends,
  precisionProfile,
  onLogReading,
  onEditRecord,
  onDeleteRecord,
}) => {
  const { t } = useTranslation();
  const isState = biomarker.value_type === 'state';
  // State observations are unitless — collapse the unit column for STATE rows.
  const showUnitColumn = !isState;

  /** Integration/telemetry rows are managed by their source system — editing
   *  or deleting them from the UI would be silently overwritten on the next
   *  sync, so hide the affordance for those sources. */
  const isRowEditable = (trendRow: any): boolean => {
    if (biomarker.is_telemetry) return false;
    const st = trendRow.source_type;
    return st !== 'integration' && st !== 'telemetry';
  };

  /** Pick the right badge classes for a STATE row's normal/abnormal flag. */
  const stateBadgeClass = (trendRow: any): string => {
    if (trendRow.state_is_normal === true) {
      return 'text-emerald-700 bg-emerald-50 dark:text-emerald-300 dark:bg-emerald-900/30 border-emerald-200 dark:border-emerald-800/50';
    }
    if (trendRow.state_is_normal === false) {
      return 'text-rose-700 bg-rose-50 dark:text-rose-300 dark:bg-rose-900/30 border-rose-200 dark:border-rose-800/50';
    }
    // Unknown / unresolved — neutral.
    return 'text-gray-600 bg-gray-50 dark:text-dark-muted dark:bg-dark-bg border-gray-200 dark:border-dark-border';
  };

  const renderValueCell = (trendRow: any) => {
    if (isState) {
      const label = trendRow.state_display || trendRow.state || trendRow.value || '—';
      return (
        <span className={`inline-flex items-center px-3 py-1 rounded-lg text-sm font-black border ${stateBadgeClass(trendRow)}`}>
          {label}
        </span>
      );
    }
    return (
      <span className="text-sm font-black text-blue-600 dark:text-blue-400 bg-blue-50 dark:bg-blue-900/30 px-3 py-1 rounded-lg">
        {formatBiomarkerValue(trendRow.value, precisionProfile)}
      </span>
    );
  };

  const renderDateCell = (trendRow: any) => (
    <span className="whitespace-nowrap text-sm font-bold text-gray-900 dark:text-dark-text">
      {new Date(trendRow.date).toLocaleString(undefined, {
        year: 'numeric',
        month: 'short',
        day: 'numeric',
        hour: biomarker?.is_telemetry ? 'numeric' : undefined,
        minute: biomarker?.is_telemetry ? '2-digit' : undefined,
      })}
    </span>
  );

  const renderSourceCell = (trendRow: any) => (
    <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs font-medium text-muted-fg dark:text-dark-text">
      <span className={`px-2 py-0.5 rounded-full text-[10px] uppercase font-bold tracking-widest ${
        trendRow.source_type === 'integration' ? 'bg-purple-50 text-purple-600 dark:bg-purple-900/30 dark:text-purple-400' :
        trendRow.source_type === 'examination' ? 'bg-blue-50 text-blue-600 dark:bg-blue-900/30 dark:text-blue-400' :
        trendRow.source_type === 'document' ? 'bg-orange-50 text-orange-700 dark:bg-orange-900/30 dark:text-orange-400' :
        'bg-gray-100 text-gray-600 dark:bg-dark-bg dark:text-dark-muted'
      }`}>
        {trendRow.source_type && !['manual', 'unknown'].includes(trendRow.source_type)
          ? trendRow.source_type
          : t('biomarkers.source_manual', { defaultValue: 'Manual' })}
      </span>
      {trendRow.source_name && !['manual', 'Manual', 'Manual Entry'].includes(trendRow.source_name) && (
        <span className="min-w-0 break-words">{trendRow.source_name || trendRow.examination_name}</span>
      )}
    </div>
  );

  const renderActions = (trendRow: any) => (
    <div className="inline-flex flex-wrap items-center justify-end gap-1">
      {trendRow.source_type === 'integration' && (
        <Link
          to={`/settings/integrations/${trendRow.source_id || trendRow.source_name}`}
          className="inline-flex min-h-6 min-w-6 items-center justify-center p-2 text-purple-600 hover:bg-purple-50 dark:hover:bg-purple-900/20 rounded-xl transition-colors"
          title="View Integration"
        >
          <Layers className="w-4 h-4" />
        </Link>
      )}
      {trendRow.source_type === 'examination' && trendRow.examination_id && (
        <Link
          to={`/examinations/${trendRow.examination_id}`}
          className="inline-flex min-h-6 min-w-6 items-center justify-center p-2 text-blue-600 hover:bg-blue-50 dark:hover:bg-blue-900/20 rounded-xl transition-colors"
          title="View Examination"
        >
          <ChevronRight className="w-4 h-4" />
        </Link>
      )}
      {onEditRecord && isRowEditable(trendRow) && (
        <button
          type="button"
          onClick={() => onEditRecord(trendRow)}
          className="inline-flex min-h-6 min-w-6 items-center justify-center p-2 text-muted-fg hover:text-blue-600 hover:bg-blue-50 dark:hover:bg-blue-900/20 rounded-xl transition-colors"
          title={t('common.edit', { defaultValue: 'Edit' })}
        >
          <Pencil className="w-4 h-4" />
        </button>
      )}
      {onDeleteRecord && isRowEditable(trendRow) && (
        <button
          type="button"
          onClick={() => onDeleteRecord(trendRow)}
          className="inline-flex min-h-6 min-w-6 items-center justify-center p-2 text-muted-fg hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-900/20 rounded-xl transition-colors"
          title={t('common.delete', { defaultValue: 'Delete' })}
        >
          <Trash2 className="w-4 h-4" />
        </button>
      )}
    </div>
  );

  const columns: Array<{
    id: string;
    header: React.ReactNode;
    align?: 'start' | 'center' | 'end';
    sticky?: 'left' | 'right';
    cell: (row: any) => React.ReactNode;
  }> = [
    {
      id: 'date',
      header: t('dashboard.config.date_range'),
      cell: renderDateCell,
    },
    {
      id: 'value',
      header: isState
        ? t('biomarkers.state_value', 'State')
        : t('biomarkers.latest_result'),
      cell: renderValueCell,
    },
    ...(showUnitColumn
      ? [{
          id: 'unit',
          header: t('biomarkers.standard_unit'),
          cell: (trendRow: any) => (
            <span className="whitespace-nowrap text-xs font-bold text-muted-fg dark:text-dark-muted">
              {formatUnit(trendRow.unit)}
            </span>
          ),
        }]
      : []),
    {
      id: 'source',
      header: t('common.source') || 'Source',
      cell: renderSourceCell,
    },
    {
      id: 'actions',
      header: t('common.actions') || 'Actions',
      align: 'end',
      sticky: 'right',
      cell: renderActions,
    },
  ];

  return (
    <div className="animate-in fade-in duration-300 h-full flex min-w-0 flex-col">
      <div className="min-w-0 max-w-full">
        <DataTable<any>
          columns={columns}
          rows={filteredTrends}
          rowKey={(row, index) => String(row?.id ?? row?.observation_id ?? index)}
          density="compact"
          stickyHeader
          mobileBreakpoint="md"
          labels={{ region: t('a11y.table_biomarker_history'), retry: t('common.retry') }}
          emptyNode={
            <div className="px-4 py-16 text-center">
              <div className="flex flex-col items-center space-y-4">
                <div className="w-14 h-14 rounded-full bg-gray-50 dark:bg-dark-bg flex items-center justify-center">
                  <Activity className="w-6 h-6 text-muted-fg dark:text-dark-muted" />
                </div>
                <p className="text-xs font-black uppercase tracking-widest text-muted-fg dark:text-dark-muted">
                  {t('biomarkers.no_results')}
                </p>
              </div>
            </div>
          }
          mobileCard={(trendRow) => (
            <div className="min-w-0 space-y-2 text-xs">
              <div className="min-w-0 break-words">{renderDateCell(trendRow)}</div>
              <div className="flex flex-wrap items-center gap-2">
                {renderValueCell(trendRow)}
                {showUnitColumn && (
                  <span className="font-bold text-muted-fg dark:text-dark-muted">{formatUnit(trendRow.unit)}</span>
                )}
              </div>
              {renderSourceCell(trendRow)}
              {renderActions(trendRow)}
            </div>
          )}
        />
      </div>
    </div>
  );
};
