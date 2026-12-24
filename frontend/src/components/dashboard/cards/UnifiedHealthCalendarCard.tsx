import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { 
  Pill,
  ShieldAlert,
  FileText,
  Activity,
  Settings as SettingsIcon,
  Check,
  X as CloseIcon,
  Layout,
  Grid,
  List as ListIcon,
  TrendingUp,
  Eye,
  EyeOff,
  Maximize2,
  Minimize2
} from 'lucide-react';
import { 
  format, 
  startOfMonth, 
  endOfMonth, 
  addMonths,
  subMonths
} from 'date-fns';
import { getMedicationOccurrences } from '../../../utils/medicationScheduler';
import { adaptClinicalEventToEvents } from '../../../utils/calendarUtils';
import { SummaryModal } from '../../shared/SummaryModal';
import { ExaminationPreview } from '../../examinations/ExaminationPreview';
import { getExaminationDocuments } from '../../../services/examinationService';
import { UniversalCalendar } from '../../ui/UniversalCalendar';
import { getEventSummaryProps } from '../../../utils/summaryModalUtils';
import { toPlainText, toSnippet } from '../../../utils/textFormat';

export const UnifiedHealthCalendarCard = React.forwardRef((props: any, ref: any) => {
  const { t } = useTranslation();
  const { id, isEditMode, onRemove, style, className, onMouseDown, onMouseUp, onTouchEnd, children, 
    medications, allergies, examinations, clinicalEvents,
    onUpdateConfig, config
  } = props;
  
  const navigate = useNavigate();
  const [currentDate] = useState(new Date());
  const [searchTerm] = useState('');
  const [selectedEventDocs, setSelectedEventDocs] = useState<any[]>([]);
  const [loadingDocs, setLoadingDocs] = useState(false);
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);

  const viewType = ['timeline', 'classic', 'list', 'history'].includes(config.viewType)
    ? config.viewType
    : 'timeline';
  const selectedCategories = Array.isArray(config.categories)
    ? config.categories
    : ['medications', 'allergies', 'examinations', 'clinical-events'];
  const compactMode = config.compactMode ?? false;
  const hideHeader = config.hideHeader ?? false;
  const fitToContainer = config.fitToContainer ?? false;
  const timelineDays = Math.max(1, Math.min(14, Math.round(Number(config.timelineDays) || 3)));

  const updateConfig = (newConfig: any) => {
    if (onUpdateConfig) {
      onUpdateConfig(id, { ...config, ...newConfig });
    }
  };

  const toggleCategory = (cat: string) => {
    const newCategories = selectedCategories.includes(cat)
      ? selectedCategories.filter((c: string) => c !== cat)
      : [...selectedCategories, cat];
    updateConfig({ categories: newCategories });
  };

  React.useEffect(() => {
    if (selectedEventId) {
      setLoadingDocs(true);
      getExaminationDocuments(selectedEventId)
        .then(docs => {
          setSelectedEventDocs(docs);
        })
        .catch(console.error)
        .finally(() => setLoadingDocs(false));
    } else {
      setSelectedEventDocs([]);
    }
  }, [selectedEventId]);

  const getEvents = React.useMemo(() => {
    const events: any[] = [];
    const start = startOfMonth(subMonths(currentDate, 6));
    const end = endOfMonth(addMonths(currentDate, 6));

    if (selectedCategories.includes('medications')) {
      const medOccs = getMedicationOccurrences(medications || [], start, end);
      medOccs.forEach(occ => {
        const medicationId = occ.record.code.catalog_id || occ.record.id;
        events.push({
          id: occ.id,
          rawId: occ.record.id,
          navigationPath: `/medications/details/${medicationId}`,
          type: 'medication',
          title: toPlainText(occ.name),
          subtitle: occ.dosage ? toSnippet(occ.dosage, 80) : undefined,
          date: occ.date,
          time: occ.time,
          icon: Pill,
          color: 'blue',
          originalData: occ.record
        });
      });
    }

    if (selectedCategories.includes('allergies')) {
      (allergies || []).forEach((allergy: any) => {
        const date = allergy.last_occurrence ? new Date(allergy.last_occurrence) : 
                     (allergy.onset_date ? new Date(allergy.onset_date) : null);
        if (date && date >= start && date <= end) {
          events.push({
            id: `allergy-${allergy.id}`,
            rawId: allergy.id,
            navigationPath: `/patients/${allergy.patient_id}`,
            type: 'allergy',
            title: toPlainText(allergy.code.text),
            subtitle: `${t('allergies.modal.criticality')}: ${allergy.criticality || t('common.unknown')} - ${t('documents_explorer.status')}: ${allergy.clinical_status}`,
            date: date,
            time: format(date, 'HH:mm'),
            icon: ShieldAlert,
            color: 'red',
            originalData: allergy
          });
        }
      });
    }

    if (selectedCategories.includes('examinations')) {
      (examinations || []).forEach((exam: any) => {
        const date = new Date(exam.examination_date);
        if (date >= start && date <= end) {
          events.push({
            id: `exam-${exam.id}`,
            rawId: exam.id,
            navigationPath: `/examinations/${exam.id}`,
            type: 'examination',
            title: toPlainText(exam.category) || t('examinations.clinical_examination'),
            subtitle: toSnippet(exam.notes, 80) || toSnippet(exam.impressions, 80) || t('examinations.no_notes'),
            date: date,
            time: format(date, 'HH:mm'),
            icon: FileText,
            color: 'indigo',
            originalData: exam
          });
        }
      });
    }

    if (selectedCategories.includes('clinical-events')) {
      (clinicalEvents || []).forEach((ce: any) => {
        const ceEvents = adaptClinicalEventToEvents(ce, start, end);
        ceEvents.forEach(e => {
          events.push({
            ...e,
            icon: Activity,
            color: 'amber'
          });
        });
      });
    }

    return events.filter(e => 
      e.title.toLowerCase().includes(searchTerm.toLowerCase()) || 
      (e.subtitle && e.subtitle.toLowerCase().includes(searchTerm.toLowerCase()))
    ).sort((a, b) => a.date.getTime() - b.date.getTime() || (a.time || '').localeCompare(b.time || ''));
  }, [medications, allergies, examinations, clinicalEvents, selectedCategories, currentDate, searchTerm]);

  return (
    <div 
      ref={ref}
      style={{ ...style, zIndex: (isSettingsOpen ? 100 : style?.zIndex || 1) }}
      data-testid="health-calendar-card"
      className={`${className || ''} bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border flex flex-col relative group overflow-hidden`}
      onMouseDown={onMouseDown}
      onMouseUp={onMouseUp}
      onTouchEnd={onTouchEnd}
    >
      {isEditMode && (
        <div className="absolute top-2 right-2 flex items-center space-x-1 z-50 opacity-0 group-hover:opacity-100 transition-opacity">
          <button
            type="button"
            aria-label={t('dashboard.calendar_settings.title')}
            aria-expanded={isSettingsOpen}
            onClick={(e) => { e.stopPropagation(); setIsSettingsOpen(!isSettingsOpen); }}
            className={`p-1.5 rounded-lg border shadow-xs transition-all active:scale-95 ${isSettingsOpen ? 'bg-blue-600 text-white border-blue-700' : 'bg-white dark:bg-dark-surface text-muted-fg border-gray-100 dark:border-dark-border hover:bg-gray-50'}`}
          >
            <SettingsIcon className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            aria-label={t('common.remove_card')}
            onClick={(e) => { e.stopPropagation(); onRemove(id); }}
            className="p-1.5 bg-white dark:bg-dark-surface text-red-700 dark:text-red-400 rounded-lg border border-gray-100 dark:border-dark-border shadow-xs hover:bg-red-50 transition-all active:scale-95"
          >
            <CloseIcon className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
        </div>
      )}

      {isSettingsOpen && (
        <div className="absolute inset-0 z-60 overflow-y-auto bg-white/95 p-4 backdrop-blur-xs animate-in fade-in duration-200 custom-scrollbar dark:bg-dark-surface/95 sm:p-6">
          <div className="mb-4 flex items-center justify-between gap-2">
            <h3 className="flex items-center text-sm font-black uppercase tracking-widest text-gray-900 dark:text-dark-text">
              <SettingsIcon className="mr-2 h-4 w-4 text-blue-600" aria-hidden="true" />
              {t('dashboard.calendar_settings.title')}
            </h3>
            <button
              type="button"
              aria-label={t('common.close')}
              onClick={() => setIsSettingsOpen(false)}
              className="rounded-lg p-1.5 transition-colors hover:bg-gray-100 dark:hover:bg-dark-bg"
            >
              <CloseIcon className="h-4 w-4 text-muted-fg" aria-hidden="true" />
            </button>
          </div>

          <div className="space-y-5">
            <div className="space-y-2">
              <label className="text-[10px] font-black uppercase tracking-wider text-muted-fg">
                {t('dashboard.calendar_settings.view_mode')}
              </label>
              <div className="grid grid-cols-2 gap-2">
                {[
                  { id: 'timeline', icon: Layout, label: t('calendar.views.timeline') },
                  { id: 'classic', icon: Grid, label: t('calendar.views.classic') },
                  { id: 'list', icon: ListIcon, label: t('calendar.views.list') },
                  { id: 'history', icon: TrendingUp, label: t('calendar.views.history') }
                ].map(mode => (
                  <button
                    key={mode.id}
                    type="button"
                    data-testid={`calendar-view-${mode.id}`}
                    aria-pressed={viewType === mode.id}
                    onClick={() => updateConfig({ viewType: mode.id })}
                    className={`flex items-center gap-2 rounded-xl border px-3 py-2.5 text-xs transition-all ${viewType === mode.id ? 'border-blue-700 bg-blue-600 text-white shadow-lg shadow-blue-500/20' : 'border-transparent bg-gray-50 text-gray-600 hover:border-gray-200 dark:bg-dark-bg dark:text-muted-fg'}`}
                  >
                    <mode.icon className="h-3.5 w-3.5" aria-hidden="true" />
                    <span className="truncate font-bold">{mode.label}</span>
                  </button>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <label className="text-[10px] font-black uppercase tracking-wider text-muted-fg">
                {t('dashboard.calendar_settings.display')}
              </label>
              <div className="space-y-2">
                <button
                  type="button"
                  role="switch"
                  aria-checked={compactMode}
                  data-testid="calendar-setting-compact"
                  onClick={() => updateConfig({ compactMode: !compactMode })}
                  className="flex w-full items-center justify-between rounded-xl border border-transparent bg-gray-50 p-2.5 transition-all hover:border-gray-200 dark:bg-dark-bg"
                >
                  <div className="flex items-center gap-2.5">
                    {compactMode ? <Minimize2 className="h-4 w-4 text-blue-600" aria-hidden="true" /> : <Maximize2 className="h-4 w-4 text-muted-fg" aria-hidden="true" />}
                    <span className="text-xs font-bold text-gray-700 dark:text-dark-text">{t('dashboard.calendar_settings.compact_mode')}</span>
                  </div>
                  <span className={`relative h-4 w-8 shrink-0 rounded-full transition-colors ${compactMode ? 'bg-blue-600' : 'bg-gray-300 dark:bg-gray-600'}`} aria-hidden="true">
                    <span className={`absolute top-0.5 h-3 w-3 rounded-full bg-white transition-all ${compactMode ? 'left-4.5' : 'left-0.5'}`} />
                  </span>
                </button>

                <button
                  type="button"
                  role="switch"
                  aria-checked={hideHeader}
                  data-testid="calendar-setting-hide-header"
                  onClick={() => updateConfig({ hideHeader: !hideHeader })}
                  className="flex w-full items-center justify-between rounded-xl border border-transparent bg-gray-50 p-2.5 transition-all hover:border-gray-200 dark:bg-dark-bg"
                >
                  <div className="flex items-center gap-2.5">
                    {hideHeader ? <EyeOff className="h-4 w-4 text-blue-600" aria-hidden="true" /> : <Eye className="h-4 w-4 text-muted-fg" aria-hidden="true" />}
                    <span className="text-xs font-bold text-gray-700 dark:text-dark-text">{t('dashboard.calendar_settings.hide_header')}</span>
                  </div>
                  <span className={`relative h-4 w-8 shrink-0 rounded-full transition-colors ${hideHeader ? 'bg-blue-600' : 'bg-gray-300 dark:bg-gray-600'}`} aria-hidden="true">
                    <span className={`absolute top-0.5 h-3 w-3 rounded-full bg-white transition-all ${hideHeader ? 'left-4.5' : 'left-0.5'}`} />
                  </span>
                </button>
              </div>
            </div>

            <div className="space-y-2">
              <label className="text-[10px] font-black uppercase tracking-wider text-muted-fg">
                {t('dashboard.calendar_settings.categories')}
              </label>
              <div className="space-y-2">
                {[
                  { id: 'medications', icon: Pill, label: t('common.medications'), color: 'text-blue-600' },
                  { id: 'allergies', icon: ShieldAlert, label: t('common.allergies'), color: 'text-red-700 dark:text-red-400' },
                  { id: 'examinations', icon: FileText, label: t('common.examinations'), color: 'text-indigo-600' },
                  { id: 'clinical-events', icon: Activity, label: t('events.title'), color: 'text-amber-700 dark:text-amber-400' }
                ].map(cat => {
                  const active = selectedCategories.includes(cat.id);
                  return (
                    <button
                      key={cat.id}
                      type="button"
                      role="switch"
                      aria-checked={active}
                      data-testid={`calendar-category-${cat.id}`}
                      onClick={() => toggleCategory(cat.id)}
                      className="flex w-full items-center justify-between rounded-xl border border-transparent bg-gray-50 p-2.5 transition-all hover:border-gray-200 dark:bg-dark-bg"
                    >
                      <div className="flex items-center gap-2.5">
                        <cat.icon className={`h-4 w-4 ${active ? cat.color : 'text-muted-fg'}`} aria-hidden="true" />
                        <span className="text-xs font-bold text-gray-700 dark:text-dark-text">{cat.label}</span>
                      </div>
                      {active ? (
                        <Check className="h-4 w-4 text-blue-600" aria-hidden="true" />
                      ) : (
                        <span className="h-4 w-4 rounded-sm border-2 border-gray-300 dark:border-dark-border" aria-hidden="true" />
                      )}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          <button
            type="button"
            onClick={() => setIsSettingsOpen(false)}
            className="mt-6 w-full rounded-xl bg-blue-600 py-2.5 text-[10px] font-black uppercase tracking-[0.2em] text-white shadow-lg shadow-blue-500/20 transition-all hover:bg-blue-700 active:scale-95"
          >
            {t('dashboard.calendar_settings.apply')}
          </button>
        </div>
      )}

      <div className="flex-1 min-h-0 flex flex-col">
        <UniversalCalendar
          events={getEvents}
          compact={compactMode}
          transparent={true}
          title={t('dashboard.cards.health_timeline')}
          subtitle={t('dashboard.cards.unified_schedule')}
          titleTo="/calendar"
          view={viewType as any}
          onViewChange={(next) => updateConfig({ viewType: next })}
          defaultView={viewType as any}
          hideHeader={hideHeader}
          fitToContainer={fitToContainer}
          timelineDays={timelineDays}
          mode="card"
          renderModal={(event, onClose) => {
            const modalProps = getEventSummaryProps(event, t);

            if (event.type === 'examination' && event.originalData?.id && selectedEventId !== event.originalData.id) {
              setSelectedEventId(event.originalData.id);
            }
            
            const handleClose = () => {
              setSelectedEventId(null);
              onClose();
            };

            return (
              <SummaryModal
                isOpen={!!event}
                onClose={handleClose}
                {...modalProps}
                mainAction={{
                  label: t('common.view_details'),
                  onClick: () => {
                    const navPath = modalProps.navigationPath || (event as any).navigationPath;
                    if (navPath) {
                      navigate(navPath);
                    }
                    handleClose();
                  }
                }}
              >
                {event.type === 'examination' && event.originalData && (
                  <div className="mt-5 border-t border-gray-100 dark:border-dark-border pt-5">
                    {loadingDocs ? (
                      <div className="flex flex-col items-center justify-center py-10">
                        <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-600 mb-2"></div>
                        <p className="text-xs text-muted-fg">{t('common.loading_examination_details')}</p>
                      </div>
                    ) : (
                      <ExaminationPreview 
                        selectedExam={event.originalData}
                        examDocuments={selectedEventDocs}
                        embedded
                        hideHeader={true}
                        onDocumentClick={(doc) => navigate(`/documents/${doc.id}`)}
                        onInfoClick={(b) => b.definitionId && navigate(`/biomarkers/details/${b.definitionId}`)}
                      />
                    )}
                  </div>
                )}

                {event.type === 'allergy' && event.originalData?.reactions && (
                  <div className="mt-4">
                    <h4 className="text-[10px] font-black text-red-700 dark:text-red-400 uppercase tracking-widest mb-3">Observed Reactions</h4>
                    <div className="flex flex-wrap gap-2">
                      {event.originalData.reactions.map((r: any, idx: number) => (
                        <span key={idx} className="px-4 py-2 bg-red-50 dark:bg-red-900/20 text-red-700 dark:text-red-400 rounded-xl text-xs font-black uppercase tracking-wider border border-red-100 dark:border-red-900/30">
                          {r.manifestation}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </SummaryModal>
            );
          }}
        />
      </div>

      {children}
    </div>
  );
});
