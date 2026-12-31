import { useState, useEffect } from 'react';
import { Activity, AlertCircle, Clock, RefreshCw, FileText, Search, Filter, Terminal, Cpu } from 'lucide-react';
import api from '../api/axios';
import { TaskLogViewer } from '../components/ui/TaskLogViewer';
import { DataTable, FlowStatusCard, type FlowStep } from '@neuronection/assistant-ui';
import { PageHeader } from '../components/ui/PageHeader';
import { StickyActionBar } from '../components/shared/StickyActionBar';
import { useTranslation } from 'react-i18next';
import { toast } from 'react-toastify';
import { apiDetail } from '../api/axios';
import { LoadingState } from '../components/ui/LoadingState';

interface ProcessingDocument {
  id: string;
  examination_id?: string;
  filename: string;
  status: string;
  progress: number;
  created_at: string;
  age_minutes: number;
  error_message?: string;
}

interface ProcessingExamination {
  id: string;
  category: string;
  status: string;
  progress: number;
  created_at: string;
  age_minutes: number;
  error_message?: string;
}

interface TaskStats {
  documents: {
    by_status: Record<string, number>;
    stalled: number;
  };
  examinations: {
    by_status: Record<string, number>;
    stalled: number;
  };
}

// The OCR/extraction pipeline stages (mirrors the backend extraction_status
// vocabulary) — rendered as FlowStatusCard steps per active examination.
const EXAM_STAGES: Array<{ id: string; label: string }> = [
  { id: 'aggregating', label: 'task_monitor.stage_aggregating' },
  { id: 'analyzing_text', label: 'task_monitor.stage_analyzing_text' },
  { id: 'defining_ontology', label: 'task_monitor.stage_defining_ontology' },
  { id: 'persisting_results', label: 'task_monitor.stage_persisting' },
];

function examFlowSteps(
  exam: ProcessingExamination,
  t: (key: string) => string
): FlowStep[] {
  const currentIdx = Math.min(Math.floor(exam.progress / 25), EXAM_STAGES.length - 1);
  return EXAM_STAGES.map((stage, i) => ({
    id: stage.id,
    label: t(stage.label),
    status: exam.status === 'failed'
      ? (i === currentIdx ? 'failed' : i < currentIdx ? 'done' : 'pending')
      : exam.status === 'completed' || i < currentIdx
        ? 'done'
        : i === currentIdx ? 'running' : 'pending',
  }));
}

function TaskManager() {
  const { t } = useTranslation();
  const [processingDocs, setProcessingDocs] = useState<ProcessingDocument[]>([]);
  const [processingExams, setProcessingExams] = useState<ProcessingExamination[]>([]);
  const [stats, setStats] = useState<TaskStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [filterStatus, setFilterStatus] = useState<string>('all');
  const [searchTerm, setSearchTerm] = useState('');
  const [filtersOpen, setFiltersOpen] = useState(true);
  const [isLogViewerOpen, setIsLogViewerOpen] = useState(false);
  const [selectedLogId, setSelectedLogId] = useState<string | null>(null);

  const openLogs = (id: string) => {
    setSelectedLogId(id);
    setIsLogViewerOpen(true);
  };

  const fetchTaskData = async () => {
    setLoading(true);
    try {
      const [docsRes, examsRes, statsRes] = await Promise.all([
        api.get('/task-monitor/documents/processing'),
        api.get('/task-monitor/examinations/processing'),
        api.get('/task-monitor/stats')
      ]);
      setProcessingDocs(docsRes.data);
      setProcessingExams(examsRes.data);
      setStats(statsRes.data);
    } catch (error) {
      console.error('Failed to fetch task data', error);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchTaskData();
  }, []);

  const retryDocument = async (docId: string) => {
    try {
      await api.post(`/task-monitor/documents/retry/${docId}`);
      await fetchTaskData();
    } catch (error) {
      console.error('Failed to retry document', error);
      toast.error(apiDetail(error) || t('task_monitor.toast_retry_document_failed'));
    }
  };

  const retryExamination = async (examId: string) => {
    try {
      await api.post(`/task-monitor/examinations/retry/${examId}`);
      await fetchTaskData();
    } catch (error) {
      console.error('Failed to retry examination', error);
      toast.error(apiDetail(error) || t('task_monitor.toast_retry_examination_failed'));
    }
  };

  const filteredDocs = processingDocs.filter(doc => {
    const matchesStatus = filterStatus === 'all' || doc.status === filterStatus;
    const matchesSearch = doc.filename.toLowerCase().includes(searchTerm.toLowerCase());
    return matchesStatus && matchesSearch;
  });

  const filteredExams = processingExams.filter(exam => {
    const matchesStatus = filterStatus === 'all' || exam.status === filterStatus;
    const matchesSearch = exam.category?.toLowerCase().includes(searchTerm.toLowerCase());
    return matchesStatus && matchesSearch;
  });

  const statusBadgeClass = (status: string) =>
    status === 'completed'
      ? 'bg-green-100 text-green-700'
      : status === 'failed'
        ? 'bg-red-100 text-red-700'
        : 'bg-yellow-100 text-yellow-700';

  const logButton = (id: string, tone: string) => (
    <button
      type="button"
      onClick={() => openLogs(id)}
      className={`inline-flex min-h-6 min-w-6 items-center justify-center rounded-sm p-2 transition-colors hover:bg-gray-100 dark:hover:bg-dark-bg ${tone}`}
      title={t('common.view_technical_logs')}
      aria-label={t('common.view_technical_logs')}
    >
      <Terminal className="w-4 h-4" aria-hidden="true" />
    </button>
  );

  const docColumns = [
    {
      id: 'filename',
      header: t('task_monitor.col_filename'),
      cell: (doc: ProcessingDocument) => (
        <span className="block min-w-0 break-words text-sm font-bold">{doc.filename}</span>
      ),
    },
    {
      id: 'status',
      header: t('common.status'),
      cell: (doc: ProcessingDocument) => (
        <span className={`inline-flex px-2 py-1 rounded text-xs font-bold uppercase ${statusBadgeClass(doc.status)}`}>
          {doc.status}
        </span>
      ),
    },
    {
      id: 'progress',
      header: t('task_monitor.col_progress'),
      cell: (doc: ProcessingDocument) => (
        <div className="flex min-w-0 items-center space-x-2">
          <div className="w-20 h-2 bg-gray-200 rounded-full overflow-hidden">
            <div className="h-full bg-blue-600" style={{ width: `${doc.progress}%` }} />
          </div>
          <span className="text-xs">{doc.progress}%</span>
        </div>
      ),
    },
    {
      id: 'age',
      header: t('task_monitor.col_age'),
      cell: (doc: ProcessingDocument) => (
        <div className="flex items-center space-x-1 text-xs">
          {doc.age_minutes > 60 && (
            <span className="px-2 py-0.5 bg-red-100 text-red-700 rounded-sm text-[9px] font-bold uppercase">{t('task_monitor.badge_stalled')}</span>
          )}
          {doc.age_minutes > 10 && doc.age_minutes <= 60 && (
            <Clock className="w-3 h-3 text-amber-700 dark:text-amber-400" />
          )}
          <span>{Math.round(doc.age_minutes)} {t('task_monitor.minutes_short')}</span>
        </div>
      ),
    },
    {
      id: 'error',
      header: t('task_monitor.col_error'),
      cell: (doc: ProcessingDocument) => (
        <div className="min-w-0 max-w-48 whitespace-normal break-words text-xs">
          {doc.error_message ? (
            <span className="break-words text-red-700 dark:text-red-400">{doc.error_message}</span>
          ) : (
            <span className="text-amber-700 dark:text-amber-400">
              {doc.age_minutes > 60 ? t('task_monitor.stalled_over_hour') : t('task_monitor.status_processing')}
            </span>
          )}
        </div>
      ),
    },
    {
      id: 'actions',
      header: t('common.actions'),
      align: 'end' as const,
      sticky: 'right' as const,
      cell: (doc: ProcessingDocument) => (
        <div className="flex min-w-0 flex-wrap items-center justify-end gap-2">
          {logButton(doc.examination_id || doc.id, 'text-blue-600')}
          <button
            type="button"
            onClick={() => retryDocument(doc.id)}
            className="min-h-6 whitespace-nowrap rounded-sm bg-blue-600 px-3 py-1 text-xs text-white transition-colors hover:bg-blue-700"
            title={t('task_monitor.retry_ocr_title')}
          >
            {t('task_monitor.retry_ocr')}
          </button>
        </div>
      ),
    },
  ];

  const examColumns = [
    {
      id: 'category',
      header: t('common.category'),
      cell: (exam: ProcessingExamination) => (
        <span className="block min-w-0 break-words text-sm font-bold">{exam.category || t('task_monitor.general')}</span>
      ),
    },
    {
      id: 'status',
      header: t('common.status'),
      cell: (exam: ProcessingExamination) => (
        <span className={`inline-flex px-2 py-1 rounded text-xs font-bold uppercase ${
          exam.status === 'completed' ? 'bg-green-100 text-green-700' :
          exam.status === 'failed' ? 'bg-red-100 text-red-700' :
          'bg-blue-100 text-blue-700'
        }`}>
          {exam.status}
        </span>
      ),
    },
    {
      id: 'progress',
      header: t('task_monitor.col_progress'),
      cell: (exam: ProcessingExamination) => (
        <div className="flex min-w-0 items-center space-x-2">
          <div className="w-20 h-2 bg-gray-200 rounded-full overflow-hidden">
            <div className="h-full bg-indigo-600" style={{ width: `${exam.progress}%` }} />
          </div>
          <span className="text-xs">{exam.progress}%</span>
        </div>
      ),
    },
    {
      id: 'age',
      header: t('task_monitor.col_age'),
      cell: (exam: ProcessingExamination) => (
        <div className="flex items-center space-x-1 text-xs">
          {exam.age_minutes > 10 && <Clock className="w-3 h-3 text-amber-700 dark:text-amber-400" />}
          <span>{Math.round(exam.age_minutes)} {t('task_monitor.minutes_short')}</span>
        </div>
      ),
    },
    {
      id: 'error',
      header: t('task_monitor.col_error'),
      cell: (exam: ProcessingExamination) => (
        <div className="min-w-0 max-w-48 whitespace-normal break-words text-xs">
          {exam.error_message ? (
            <span className="break-words text-red-700 dark:text-red-400" title={exam.error_message}>{exam.error_message}</span>
          ) : (
            <span className="text-indigo-600">
              {exam.status === 'aggregating'
                ? t('task_monitor.stage_aggregating_text')
                : exam.status === 'analyzing_text'
                  ? t('task_monitor.stage_ai_analysis')
                  : exam.status === 'defining_ontology'
                    ? t('task_monitor.stage_ai_ontology')
                    : exam.status === 'persisting_results'
                      ? t('task_monitor.stage_saving_to_db')
                      : t('task_monitor.status_processing')}
            </span>
          )}
        </div>
      ),
    },
    {
      id: 'actions',
      header: t('common.actions'),
      align: 'end' as const,
      sticky: 'right' as const,
      cell: (exam: ProcessingExamination) => (
        <div className="flex min-w-0 flex-wrap items-center justify-end gap-2">
          {logButton(exam.id, 'text-indigo-600')}
          {exam.status !== 'completed' && (
            <button
              type="button"
              onClick={() => retryExamination(exam.id)}
              className="min-h-6 whitespace-nowrap rounded-sm bg-indigo-600 px-3 py-1 text-xs text-white hover:bg-indigo-700"
            >
              {t('task_monitor.retry')}
            </button>
          )}
        </div>
      ),
    },
  ];

  return (
    <div className="w-full min-w-0 max-w-7xl mx-auto pb-10">
      <PageHeader
        title={t('task_monitor.title')}
        subtitle={t('task_monitor.subtitle')}
        icon={<Cpu className="size-5" />}
        breadcrumbs={[]}
        showBackButton={true}
      />

      <StickyActionBar
        childrenFullWidth
        heading={<span className="text-xs font-black uppercase tracking-widest text-muted-fg">{t('task_monitor.filters')}</span>}
        actions={
          <button
            type="button"
            onClick={fetchTaskData}
            className="flex min-h-6 items-center space-x-2 rounded-xl bg-blue-600 px-4 py-2.5 text-sm font-bold text-white shadow-lg shadow-blue-200/50 transition-all hover:bg-blue-700 active:scale-95 sm:px-6 dark:shadow-none"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            <span>{t('common.refresh')}</span>
          </button>
        }
      >
        <button
          type="button"
          onClick={() => setFiltersOpen((open) => !open)}
          aria-expanded={filtersOpen}
          aria-controls="task-monitor-filters"
          className="inline-flex min-h-6 min-w-6 shrink-0 items-center gap-1.5 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs font-bold text-gray-700 transition-colors hover:bg-gray-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)] dark:border-dark-border dark:bg-dark-surface dark:text-dark-text"
        >
          <Filter className="w-4 h-4 text-muted-fg" aria-hidden="true" />
          <span>{filtersOpen ? t('task_monitor.hide_filters') : t('task_monitor.show_filters')}</span>
        </button>
        <div
          id="task-monitor-filters"
          className={`${filtersOpen ? 'flex' : 'hidden'} w-full min-w-0 flex-wrap items-center gap-3 rounded-xl bg-gray-50 p-3 dark:bg-dark-bg sm:p-4`}
        >
          <div className="flex min-w-0 items-center space-x-2">
            <Filter className="w-4 h-4 text-muted-fg" aria-hidden="true" />
            <select
              value={filterStatus}
              aria-label={t('common.status')}
              onChange={(e) => setFilterStatus(e.target.value)}
              className="min-h-6 max-w-full px-3 py-2 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border rounded-lg text-sm"
            >
              <option value="all">{t('task_monitor.filter_all_status')}</option>
              <option value="processing">{t('task_monitor.status_processing')}</option>
              <option value="uploaded">{t('task_monitor.status_uploaded')}</option>
              <option value="failed">{t('task_monitor.status_failed')}</option>
            </select>
          </div>
          <div className="relative min-w-0 flex-1 basis-full sm:basis-auto">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-fg" aria-hidden="true" />
            <input
              type="text"
              placeholder={t('task_monitor.search_placeholder')}
              aria-label={t('common.search')}
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              className="w-full min-h-6 pl-10 pr-4 py-2 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border rounded-lg text-sm"
            />
          </div>
        </div>
      </StickyActionBar>

      {loading ? (
        <div className="mt-6 min-w-0">
          <LoadingState variant="section" message={t('common.loading')} />
        </div>
      ) : (
        <>
          {/* Statistics Cards */}
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4 sm:gap-6 mb-8 mt-6">
            <div className="min-w-0 bg-white dark:bg-dark-surface rounded-xl p-4 sm:p-6 border border-gray-100 dark:border-dark-border">
              <div className="flex items-center justify-between mb-4">
                <div className="flex min-w-0 items-center space-x-3">
                  <FileText className="w-5 h-5 text-blue-600 shrink-0" aria-hidden="true" />
                  <h3 className="min-w-0 break-words text-sm font-bold uppercase">{t('task_monitor.documents')}</h3>
                </div>
              </div>
              <div className="space-y-2">
                <div className="flex justify-between gap-2">
                  <span className="text-xs text-muted-fg">{t('task_monitor.processing')}</span>
                  <span className="text-sm font-bold">{stats?.documents.by_status['processing'] || 0}</span>
                </div>
                <div className="flex justify-between gap-2">
                  <span className="text-xs text-muted-fg">{t('task_monitor.stalled')}</span>
                  <span className="text-sm font-bold text-red-700 dark:text-red-400">{stats?.documents.stalled || 0}</span>
                </div>
              </div>
            </div>

            <div className="min-w-0 bg-white dark:bg-dark-surface rounded-xl p-4 sm:p-6 border border-gray-100 dark:border-dark-border">
              <div className="flex items-center justify-between mb-4">
                <div className="flex min-w-0 items-center space-x-3">
                  <Activity className="w-5 h-5 text-indigo-600 shrink-0" aria-hidden="true" />
                  <h3 className="min-w-0 break-words text-sm font-bold uppercase">{t('common.examinations')}</h3>
                </div>
              </div>
              <div className="space-y-2">
                <div className="flex justify-between gap-2">
                  <span className="text-xs text-muted-fg">{t('task_monitor.processing')}</span>
                  <span className="text-sm font-bold">{stats?.examinations.by_status['processing'] || 0}</span>
                </div>
                <div className="flex justify-between gap-2">
                  <span className="text-xs text-muted-fg">{t('task_monitor.stalled')}</span>
                  <span className="text-sm font-bold text-red-700 dark:text-red-400">{stats?.examinations.stalled || 0}</span>
                </div>
              </div>
            </div>

            <div className="min-w-0 bg-white dark:bg-dark-surface rounded-xl p-4 sm:p-6 border border-gray-100 dark:border-dark-border">
              <div className="flex items-center justify-between mb-4">
                <div className="flex min-w-0 items-center space-x-3">
                  <Clock className="w-5 h-5 text-amber-700 dark:text-amber-400 shrink-0" aria-hidden="true" />
                  <h3 className="min-w-0 break-words text-sm font-bold uppercase">{t('task_monitor.system_health')}</h3>
                </div>
              </div>
              <div className="space-y-2">
                <div className="flex justify-between gap-2">
                  <span className="text-xs text-muted-fg">{t('task_monitor.total_stalled')}</span>
                  <span className="text-sm font-bold text-red-700 dark:text-red-400">
                    {(stats?.documents.stalled || 0) + (stats?.examinations.stalled || 0)}
                  </span>
                </div>
                <div className="text-xs text-muted-fg mt-2 break-words">
                  {t('task_monitor.tasks_running_10_min')}
                </div>
              </div>
            </div>
          </div>

          {/* Documents Table */}
          <div className="min-w-0 bg-white dark:bg-dark-surface rounded-xl border border-gray-100 dark:border-dark-border mb-8">
            <div className="p-4 border-b border-gray-100 dark:border-dark-border flex flex-wrap items-center justify-between gap-2 min-w-0">
              <h2 className="min-w-0 break-words text-lg font-bold">
                {t('task_monitor.processing_documents', { n: filteredDocs.length })}
              </h2>
              {stats && stats.documents.stalled > 0 && (
                <div className="flex items-center gap-2 text-red-700 dark:text-red-400">
                  <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                  <span className="text-sm font-bold">{t('task_monitor.stalled_count', { n: stats.documents.stalled })}</span>
                </div>
              )}
            </div>
            {stats && stats.documents.stalled > 0 && (
              <div className="m-4 min-w-0 rounded-lg border border-amber-200 bg-amber-50 p-4 dark:border-amber-900/30 dark:bg-amber-900/10">
                <div className="flex min-w-0 items-start space-x-3">
                  <AlertCircle className="w-5 h-5 shrink-0 text-amber-700 dark:text-amber-400" aria-hidden="true" />
                  <div className="min-w-0 break-words text-xs text-amber-800 dark:text-amber-200">
                    <p className="font-bold mb-2">{t('task_monitor.stalled_title')}</p>
                    <ul className="list-disc list-inside space-y-1">
                      <li>{t('task_monitor.stalled_reason_api')}</li>
                      <li>{t('task_monitor.stalled_reason_path')}</li>
                      <li>{t('task_monitor.stalled_reason_worker')}</li>
                      <li>{t('task_monitor.stalled_reason_network')}</li>
                    </ul>
                    <p className="mt-2 font-bold">{t('task_monitor.stalled_action')}</p>
                  </div>
                </div>
              </div>
            )}
            <div className="min-w-0 p-2 sm:p-4">
              <DataTable<ProcessingDocument>
                columns={docColumns}
                rows={filteredDocs}
                rowKey={(doc) => doc.id}
                density="compact"
                stickyHeader
                mobileBreakpoint="md"
                labels={{ region: t('a11y.task_documents_table'), retry: t('common.retry') }}
                emptyNode={
                  <p className="px-4 py-8 text-center text-sm text-muted-fg">{t('task_monitor.no_documents')}</p>
                }
                mobileCard={(doc) => (
                  <div className="min-w-0 space-y-2 text-xs">
                    <p className="break-words text-sm font-bold text-gray-900 dark:text-dark-text">{doc.filename}</p>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`inline-flex px-2 py-1 rounded text-xs font-bold uppercase ${statusBadgeClass(doc.status)}`}>
                        {doc.status}
                      </span>
                      <span>{t('task_monitor.col_progress')}: {doc.progress}%</span>
                      <span>{t('task_monitor.col_age')}: {Math.round(doc.age_minutes)} {t('task_monitor.minutes_short')}</span>
                    </div>
                    <div className="min-w-0 whitespace-normal break-words">
                      {doc.error_message ? (
                        <span className="break-words text-red-700 dark:text-red-400">{doc.error_message}</span>
                      ) : (
                        <span className="text-amber-700 dark:text-amber-400">
                          {doc.age_minutes > 60 ? t('task_monitor.stalled_over_hour') : t('task_monitor.status_processing')}
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {logButton(doc.examination_id || doc.id, 'text-blue-600')}
                      <button
                        type="button"
                        onClick={() => retryDocument(doc.id)}
                        className="min-h-6 whitespace-nowrap rounded-sm bg-blue-600 px-3 py-1 text-xs text-white transition-colors hover:bg-blue-700"
                        title={t('task_monitor.retry_ocr_title')}
                      >
                        {t('task_monitor.retry_ocr')}
                      </button>
                    </div>
                  </div>
                )}
              />
            </div>
          </div>

          {/* Examinations Table */}
          <div className="min-w-0 bg-white dark:bg-dark-surface rounded-xl border border-gray-100 dark:border-dark-border">
            <div className="p-4 border-b border-gray-100 dark:border-dark-border flex flex-wrap items-center justify-between gap-2 min-w-0">
              <h2 className="min-w-0 break-words text-lg font-bold">
                {t('task_monitor.processing_examinations', { n: filteredExams.length })}
              </h2>
              {stats && stats.examinations.stalled > 0 && (
                <div className="flex items-center gap-2 text-red-700 dark:text-red-400">
                  <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                  <span className="text-sm font-bold">{t('task_monitor.stalled_count', { n: stats.examinations.stalled })}</span>
                </div>
              )}
            </div>
            {filteredExams.length > 0 && (
              <div className="p-4 border-b border-gray-100 dark:border-dark-border min-w-0">
                <h2 className="text-lg font-bold mb-4">{t('task_monitor.active_pipelines')}</h2>
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  {filteredExams.slice(0, 6).map(exam => {
                    const failed = exam.status === 'failed';
                    return (
                      <FlowStatusCard
                        key={exam.id}
                        title={exam.category || t('task_monitor.general')}
                        steps={examFlowSteps(exam, t)}
                        status={failed ? 'failed' : 'running'}
                        error={failed ? { code: 'extraction_failed', message: exam.error_message || '', retryable: false } : undefined}
                      />
                    );
                  })}
                </div>
              </div>
            )}
            <div className="min-w-0 p-2 sm:p-4">
              <DataTable<ProcessingExamination>
                columns={examColumns}
                rows={filteredExams}
                rowKey={(exam) => exam.id}
                density="compact"
                stickyHeader
                mobileBreakpoint="md"
                labels={{ region: t('a11y.task_examinations_table'), retry: t('common.retry') }}
                emptyNode={
                  <p className="px-4 py-8 text-center text-sm text-muted-fg">{t('task_monitor.no_examinations')}</p>
                }
                mobileCard={(exam) => (
                  <div className="min-w-0 space-y-2 text-xs">
                    <p className="break-words text-sm font-bold text-gray-900 dark:text-dark-text">
                      {exam.category || t('task_monitor.general')}
                    </p>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`inline-flex px-2 py-1 rounded text-xs font-bold uppercase ${
                        exam.status === 'completed' ? 'bg-green-100 text-green-700' :
                        exam.status === 'failed' ? 'bg-red-100 text-red-700' :
                        'bg-blue-100 text-blue-700'
                      }`}>
                        {exam.status}
                      </span>
                      <span>{t('task_monitor.col_progress')}: {exam.progress}%</span>
                      <span>{t('task_monitor.col_age')}: {Math.round(exam.age_minutes)} {t('task_monitor.minutes_short')}</span>
                    </div>
                    <div className="min-w-0 whitespace-normal break-words">
                      {exam.error_message ? (
                        <span className="break-words text-red-700 dark:text-red-400">{exam.error_message}</span>
                      ) : (
                        <span className="text-indigo-600">{t('task_monitor.status_processing')}</span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {logButton(exam.id, 'text-indigo-600')}
                      {exam.status !== 'completed' && (
                        <button
                          type="button"
                          onClick={() => retryExamination(exam.id)}
                          className="min-h-6 whitespace-nowrap rounded-sm bg-indigo-600 px-3 py-1 text-xs text-white hover:bg-indigo-700"
                        >
                          {t('task_monitor.retry')}
                        </button>
                      )}
                    </div>
                  </div>
                )}
              />
            </div>
          </div>
        </>
      )}

      {selectedLogId && (
        <TaskLogViewer
          examinationId={selectedLogId}
          isOpen={isLogViewerOpen}
          onClose={() => {
            setIsLogViewerOpen(false);
            setSelectedLogId(null);
          }}
        />
      )}
    </div>
  );
}

export default TaskManager;
