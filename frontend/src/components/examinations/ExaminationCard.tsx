import React from 'react';
import { useTranslation } from 'react-i18next';
import { Check, Activity, ExternalLink, Pill, FileText, FlaskConical, ChevronRight } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { DynamicIcon } from '../ui/DynamicIcon';
import { ActiveTaskBadge } from '../ui/ActiveTaskBadge';
import { getExamCategory, getCategoryStyles, stripHtml } from '../../utils/examinationUtils';
import { AssociatedEvents } from '../events/AssociatedEvents';
import { TaskProgressIndicator } from '../ui/TaskProgressIndicator';
import { CardStyles } from '../../utils/cardStyles';
import { ListRow } from '../shared/ListRow';

import { uiLocale } from '../../lib/dateFormats';
import { diagnosisChipClass } from '../../utils/diagnosisChips';
import { formatDoctorName } from '../../utils/doctorName';
interface Doctor {
  id: string;
  name: string;
}

interface Examination {
  id: string;
  patient_id: string;
  examination_date: string;
  notes: string;
  category?: string;
  category_concept?: {
    name: string;
    icon?: any;
    color?: string;
  };
  doctors?: Doctor[];
  organization?: {
    id: string;
    name: string;
  };
  diagnoses?: string[];
  medications?: any[];
  observations?: any[];
  extraction_status?: string;
  extraction_progress?: number;
  error_message?: string;
  document_statuses?: any[];
}

interface Props {
  examination: Examination;
  isSelected?: boolean;
  onClick?: () => void;
  isEditMode?: boolean;
  isSelectable?: boolean;
  onSelectToggle?: (id: string) => void;
  className?: string;
  showTechnicalDetails?: boolean;
  showExternalLink?: boolean;
  showOpenButton?: boolean;
  variant?: 'default' | 'compact' | 'row';
  categoryIconOnly?: boolean;
  allowEventInteraction?: boolean;
}

export const ExaminationCard: React.FC<Props> = ({ 
  examination, 
  isSelected = false, 
  onClick, 
  isEditMode, 
  isSelectable,
  onSelectToggle,
  className = '',
  showTechnicalDetails = true,
  showExternalLink = false,
  showOpenButton = true,
  variant = 'default',
  categoryIconOnly = false,
  allowEventInteraction = true
}) => {
  const { t } = useTranslation();
  const navigate = useNavigate();

  const styles = getCategoryStyles(examination);
  const category = getExamCategory(examination);

  const getTitle = () => {
    if (examination.organization?.name) {
      return examination.organization.name;
    }
    if (examination.doctors?.length! > 0) {
      return `${formatDoctorName(examination.doctors![0].name, t('doctors.dr'))}${examination.doctors!.length > 1 ? ' +' : ''}`;
    }
    return t('examinations.clinical_examination');
  };

  const getCompactTitle = () => {
    if (examination.organization?.name) {
      return examination.organization.name;
    }
    if (examination.doctors?.length! > 0) {
      return formatDoctorName(examination.doctors![0].name, t('doctors.dr'));
    }
    return t('examinations.clinical_examination');
  };

  const hasData = (examination.observations?.length ?? 0) > 0 || 
                  (examination.medications?.length ?? 0) > 0 || 
                  (examination.document_statuses?.length ?? 0) > 0;

  if (variant === 'compact') {
    return (
      <div 
        onClick={onClick}
        className={`${CardStyles.compact(isSelected)} ${className}`}
      >
        <div className={CardStyles.header}>
          <div className="flex items-center space-x-2">
            <span className={CardStyles.date(isSelected)}>
              {examination.examination_date ? new Date(examination.examination_date).toLocaleDateString(uiLocale()) : t('common.unknown_date')}
            </span>
          </div>
          <div className="flex items-center space-x-2">
             <span 
               className={`${categoryIconOnly ? '' : styles.className} ${categoryIconOnly ? '' : 'text-[8px]! px-1.5 py-0.5'} flex items-center`}
               style={categoryIconOnly ? { color: styles.style?.color } : styles.style}
               title={category}
             >
               {categoryIconOnly && examination.category_concept?.icon ? (
                 <DynamicIcon icon={examination.category_concept.icon as any} className="w-4 h-4" />
               ) : (
                 category
               )}
           </span>
           <div className="flex items-center space-x-1">
             {showOpenButton && (
               <button 
                 onClick={(e) => {
                   e.stopPropagation();
                   navigate(`/examinations/${examination.id}`);
                 }}
                 className="text-muted-fg hover:text-blue-500 transition-colors"
                 title={t('common.details')}
               >
                 <ExternalLink className="w-3 h-3" />
               </button>
             )}
             {showExternalLink && (
                <button 
                  onClick={(e) => {
                    e.stopPropagation();
                    window.open(`/examinations/${examination.id}`, '_blank');
                  }}
                  className="text-muted-fg hover:text-blue-500 transition-colors"
                >
                  <ExternalLink className="w-3 h-3" />
                </button>
             )}
           </div>
          </div>
        </div>
        
        <div className="flex items-center justify-between">
          <h4 className={CardStyles.title(isSelected)}>
             {getCompactTitle()}
          </h4>
          <span className={CardStyles.description}>
            {stripHtml(examination.notes) || (!hasData ? t('examinations.no_notes') : '')}
          </span>
        </div>
      </div>
    );
  }

  if (variant === 'row') {
    const rowTitle = getTitle();
    return (
      <ListRow onClick={onClick} isSelected={isSelected} className={className}>
        <div className="flex min-w-0 items-start gap-3">
          {(isEditMode || isSelectable) && (
            <input
              type="checkbox"
              className="mt-1 h-4 w-4 shrink-0 rounded-sm border-gray-300 text-blue-600"
              checked={isSelected}
              readOnly
              onClick={(e) => { e.stopPropagation(); onSelectToggle?.(examination.id); }}
            />
          )}
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className={CardStyles.date(isSelected)}>
                {examination.examination_date ? new Date(examination.examination_date).toLocaleDateString(uiLocale()) : t('common.unknown_date')}
              </span>
              <span className="inline-flex items-center gap-1 text-[11px] font-semibold" style={{ color: styles.style?.color }} title={category}>
                {examination.category_concept?.icon && <DynamicIcon icon={examination.category_concept.icon as any} className="h-3.5 w-3.5" />}
                {!categoryIconOnly ? category : null}
              </span>
              <ActiveTaskBadge />
            </div>
            <h4 className={`${CardStyles.title(isSelected)} mt-0.5 truncate`}>{rowTitle}</h4>
            {examination.diagnoses && examination.diagnoses.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-1">
                {examination.diagnoses.slice(0, 2).map((diagnosis, idx) => (
                  <span key={idx} className={`inline-block rounded-md border px-2 py-0.5 text-[10px] font-bold ${diagnosisChipClass(diagnosis)}`}>
                    {diagnosis}
                  </span>
                ))}
                {examination.diagnoses.length > 2 && (
                  <span className="inline-block rounded-md border border-gray-100 bg-gray-50 px-2 py-0.5 text-[10px] font-bold text-muted-fg dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted">
                    +{examination.diagnoses.length - 2}
                  </span>
                )}
              </div>
            )}
            {(examination.notes || !hasData) && (
              <p className={CardStyles.description}>{examination.notes ? stripHtml(examination.notes) : t('examinations.no_notes')}</p>
            )}
            {hasData && (
              <div className="mt-1.5 flex flex-wrap items-center gap-2">
                {examination.observations && examination.observations.length > 0 && (
                  <span className="flex items-center rounded-md border border-gray-100 bg-gray-50 px-2 py-0.5 text-[10px] font-bold text-muted-fg dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted">
                    <FlaskConical className="mr-1 h-3 w-3 text-blue-600" />{examination.observations.length}
                  </span>
                )}
                {examination.medications && examination.medications.length > 0 && (
                  <span className="flex items-center rounded-md border border-gray-100 bg-gray-50 px-2 py-0.5 text-[10px] font-bold text-muted-fg dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted">
                    <Pill className="mr-1 h-3 w-3 text-purple-600" />{examination.medications.length}
                  </span>
                )}
                {examination.document_statuses && examination.document_statuses.length > 0 && (
                  <span className="flex items-center rounded-md border border-gray-100 bg-gray-50 px-2 py-0.5 text-[10px] font-bold text-muted-fg dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted">
                    <FileText className="mr-1 h-3 w-3 text-orange-700 dark:text-orange-400" />{examination.document_statuses.length}
                  </span>
                )}
              </div>
            )}
            {showTechnicalDetails && (
              <div className="mt-1.5">
                <TaskProgressIndicator
                  examinationId={examination.id}
                  examinationStatus={examination.extraction_status}
                  examinationProgress={examination.extraction_progress}
                  errorMessage={examination.error_message}
                  documents={examination.document_statuses}
                  compact={true}
                />
              </div>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {showOpenButton && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); navigate(`/examinations/${examination.id}`); }}
                className="inline-flex min-h-9 min-w-9 items-center justify-center rounded-lg border border-gray-100 bg-white text-muted-fg hover:text-blue-600 dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted"
                title={t('common.details')}
                aria-label={t('common.details')}
              >
                <ExternalLink className="h-4 w-4" />
              </button>
            )}
            <ChevronRight className="h-4 w-4 text-muted-fg dark:text-dark-border" aria-hidden="true" />
          </div>
        </div>
      </ListRow>
    );
  }

  return (
    <div 
      className={`${CardStyles.container(isSelected, isEditMode || isSelectable)} shrink-0 ${className}`} 
      onClick={onClick}
    >
      <div className={CardStyles.inner}>
        {(isEditMode || isSelectable) && (
          <div className="absolute left-3 top-5 z-20" onClick={(e) => {
            e.stopPropagation();
            onSelectToggle?.(examination.id);
          }}>
             <input 
                type="checkbox" 
                className="w-4 h-4 rounded-sm border-gray-300 text-blue-600 focus:ring-blue-500 transition-all cursor-pointer"
                checked={isSelected}
                readOnly
              />
          </div>
        )}
        
        <div className={CardStyles.header}>
          <div className="flex items-center space-x-2">
            <span className={CardStyles.date(isSelected)}>
              {examination.examination_date ? new Date(examination.examination_date).toLocaleDateString(uiLocale()) : t('common.unknown_date')}
            </span>
          </div>
          <div className="flex items-center space-x-2">
              <span 
                className={`${categoryIconOnly ? '' : styles.className} flex items-center gap-1`}
                style={categoryIconOnly ? { color: styles.style?.color } : styles.style}
                title={category}
              >
                  {examination.category_concept?.icon && (
                    <DynamicIcon 
                      icon={examination.category_concept.icon as any} 
                      className={categoryIconOnly ? "w-5 h-5" : "w-2.5 h-2.5"} 
                    />
                  )}

                {!categoryIconOnly && category}
              </span>

            {(examination.diagnoses?.length! > 0 || examination.medications?.length! > 0) && (
              <ActiveTaskBadge />
            )}
            {showOpenButton && (
              <button 
                onClick={(e) => {
                  e.stopPropagation();
                  navigate(`/examinations/${examination.id}`);
                }}
                className="p-1.5 bg-white dark:bg-dark-bg text-muted-fg hover:text-blue-500 rounded-lg border border-gray-100 dark:border-dark-border transition-all shadow-xs hover:shadow-md"
                title={t('common.details')}
              >
                <ExternalLink className="w-3 h-3" />
              </button>
            )}
            </div>
          </div>
          
          <h4 className={CardStyles.title(isSelected)}>
            {getTitle()}
          </h4>
          
          {examination.diagnoses && examination.diagnoses.length > 0 && (
            <div className="flex flex-wrap gap-1 mt-1 mb-2">
              {examination.diagnoses.slice(0, 2).map((diagnosis, idx) => (
                <span key={idx} className={`inline-block px-2 py-0.5 text-[10px] font-bold rounded-md border ${diagnosisChipClass(diagnosis)}`}>
                  {diagnosis}
                </span>
              ))}
              {examination.diagnoses.length > 2 && (
                <span className="inline-block px-2 py-0.5 bg-gray-50 dark:bg-dark-bg text-muted-fg dark:text-dark-muted text-[10px] font-bold rounded-md border border-gray-100 dark:border-dark-border">
                  +{examination.diagnoses.length - 2}
                </span>
              )}
            </div>
          )}

          {examination.notes ? (
            <div className={CardStyles.description}>
              {stripHtml(examination.notes)}
            </div>
          ) : !hasData && (
            <div className={CardStyles.description}>
              {t('examinations.no_notes')}
            </div>
          )}

          {hasData && (
            <div className="mt-3 flex items-center space-x-2">
              {examination.observations && examination.observations.length > 0 && (
                <span className="flex items-center text-[10px] font-bold text-muted-fg dark:text-dark-muted bg-gray-50 dark:bg-dark-bg px-2 py-1 rounded-md border border-gray-100 dark:border-dark-border">
                  <FlaskConical className="w-3 h-3 mr-1 text-blue-600" />
                  {examination.observations.length} Biomarkers
                </span>
              )}
              {examination.medications && examination.medications.length > 0 && (
                <span className="flex items-center text-[10px] font-bold text-muted-fg dark:text-dark-muted bg-gray-50 dark:bg-dark-bg px-2 py-1 rounded-md border border-gray-100 dark:border-dark-border">
                  <Pill className="w-3 h-3 mr-1 text-purple-600" />
                  {examination.medications.length} Medications
                </span>
              )}
              {examination.document_statuses && examination.document_statuses.length > 0 && (
                <span className="flex items-center text-[10px] font-bold text-muted-fg dark:text-dark-muted bg-gray-50 dark:bg-dark-bg px-2 py-1 rounded-md border border-gray-100 dark:border-dark-border">
                  <FileText className="w-3 h-3 mr-1 text-orange-700 dark:text-orange-400" />
                  {examination.document_statuses.length} Files
                </span>
              )}
            </div>
          )}
  
          {showTechnicalDetails && (
            <>
              <div className="mt-4">
                <AssociatedEvents 
                  examinationId={examination.id} 
                  patientId={examination.patient_id} 
                  compact={true} 
                  readOnly={!allowEventInteraction}
                />
              </div>

            <div className="mt-3">
              <TaskProgressIndicator 
                examinationId={examination.id}
                examinationStatus={examination.extraction_status}
                examinationProgress={examination.extraction_progress}
                errorMessage={examination.error_message}
                documents={examination.document_statuses}
                compact={true}
              />
            </div>
          </>
        )}
      </div>
    </div>
  );
};

