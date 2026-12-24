import { useState, useEffect } from 'react';
import { Activity, AlertCircle, Clock, RefreshCw, FileText, Search, Filter, Terminal, Cpu } from 'lucide-react';
import api from '../api/axios';
import { TaskLogViewer } from '../components/ui/TaskLogViewer';
import { FlowStatusCard, type FlowStep } from '@neuronection/assistant-ui';
import { PageHeader } from '../components/ui/PageHeader';
import { StickyToolbar } from '../components/ui/StickyToolbar';
import { useTranslation } from 'react-i18next';
import { toast } from 'react-toastify';
import { apiDetail } from '../api/axios';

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

  if (loading) {
    return (
      <div className="flex items-center justify-center py-40">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600"></div>
      </div>
    );
  }

  return (
    <div className="w-full max-w-7xl mx-auto pb-10">
      <PageHeader
        title={t('task_monitor.title')}
        subtitle={t('task_monitor.subtitle')}
        icon={<Cpu className="size-5" />}
        breadcrumbs={[]}
        showBackButton={true}
      />

      <StickyToolbar
        actions={
          <button 
            onClick={fetchTaskData}
            className="flex items-center space-x-2 px-6 py-2.5 bg-blue-600 text-white rounded-xl hover:bg-blue-700 transition-all shadow-lg shadow-blue-200/50 dark:shadow-none font-bold active:scale-95"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            <span>{t('common.refresh')}</span>
          </button>
        }
      />

      {/* Statistics Cards */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-6 mb-8">
        <div className="bg-white dark:bg-dark-surface rounded-xl p-6 border border-gray-100 dark:border-dark-border">
          <div className="flex items-center justify-between mb-4">
            <div className="flex items-center space-x-3">
              <FileText className="w-5 h-5 text-blue-600" />
              <h3 className="text-sm font-bold uppercase">{t('task_monitor.documents')}</h3>
            </div>
          </div>
          <div className="space-y-2">
            <div className="flex justify-between">
              <span className="text-xs text-muted-fg">{t('task_monitor.processing')}</span>
              <span className="text-sm font-bold">{stats?.documents.by_status['processing'] || 0}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-xs text-muted-fg">{t('task_monitor.stalled')}</span>
              <span className="text-sm font-bold text-red-700 dark:text-red-400">{stats?.documents.stalled || 0}</span>
            </div>
          </div>
        </div>

        <div className="bg-white dark:bg-dark-surface rounded-xl p-6 border border-gray-100 dark:border-dark-border">
          <div className="flex items-center justify-between mb-4">
            <div className="flex items-center space-x-3">
              <Activity className="w-5 h-5 text-indigo-600" />
              <h3 className="text-sm font-bold uppercase">{t('common.examinations')}</h3>
            </div>
          </div>
          <div className="space-y-2">
            <div className="flex justify-between">
              <span className="text-xs text-muted-fg">{t('task_monitor.processing')}</span>
              <span className="text-sm font-bold">{stats?.examinations.by_status['processing'] || 0}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-xs text-muted-fg">{t('task_monitor.stalled')}</span>
              <span className="text-sm font-bold text-red-700 dark:text-red-400">{stats?.examinations.stalled || 0}</span>
            </div>
          </div>
        </div>

        <div className="bg-white dark:bg-dark-surface rounded-xl p-6 border border-gray-100 dark:border-dark-border">
          <div className="flex items-center justify-between mb-4">
            <div className="flex items-center space-x-3">
              <Clock className="w-5 h-5 text-amber-700 dark:text-amber-400" />
              <h3 className="text-sm font-bold uppercase">{t('task_monitor.system_health')}</h3>
            </div>
          </div>
          <div className="space-y-2">
            <div className="flex justify-between">
              <span className="text-xs text-muted-fg">{t('task_monitor.total_stalled')}</span>
              <span className="text-sm font-bold text-red-700 dark:text-red-400">
                {(stats?.documents.stalled || 0) + (stats?.examinations.stalled || 0)}
              </span>
            </div>
            <div className="text-xs text-muted-fg mt-2">
              Tasks running {'>'} 10 minutes
            </div>
          </div>
        </div>
      </div>

      {/* Filters */}
      <div className="flex items-center space-x-4 mb-6 bg-gray-50 dark:bg-dark-bg p-4 rounded-xl">
        <div className="flex items-center space-x-2">
          <Filter className="w-4 h-4 text-muted-fg" />
          <select 
            value={filterStatus}
            aria-label={t('common.status')}
            onChange={(e) => setFilterStatus(e.target.value)}
            className="px-3 py-2 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border rounded-lg text-sm"
          >
            <option value="all">{t('task_monitor.filter_all_status')}</option>
            <option value="processing">{t('task_monitor.status_processing')}</option>
            <option value="uploaded">{t('task_monitor.status_uploaded')}</option>
            <option value="failed">{t('task_monitor.status_failed')}</option>
          </select>
        </div>
        <div className="flex-1 relative">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-fg" />
          <input 
            type="text"
            placeholder={t('task_monitor.search_placeholder')}
            aria-label={t('common.search')}
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            className="w-full pl-10 pr-4 py-2 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border rounded-lg text-sm"
          />
        </div>
      </div>

      {/* Documents Table */}
      <div className="bg-white dark:bg-dark-surface rounded-xl border border-gray-100 dark:border-dark-border overflow-hidden mb-8">
        <div className="p-4 border-b border-gray-100 dark:border-dark-border flex items-center justify-between">
          <h2 className="text-lg font-bold">Processing Documents ({filteredDocs.length})</h2>
          {stats && stats.documents.stalled > 0 && (
            <div className="flex items-center space-x-2 text-red-700 dark:text-red-400">
              <AlertCircle className="w-4 h-4" />
              <span className="text-sm font-bold">{stats.documents.stalled} stalled</span>
            </div>
          )}
          {stats && stats.documents.stalled > 0 && (
            <div className="bg-amber-50 dark:bg-amber-900/10 border border-amber-200 dark:border-amber-900/30 rounded-lg p-4 mt-4">
              <div className="flex items-start space-x-3">
                <AlertCircle className="w-5 h-5 text-amber-700 dark:text-amber-400" />
                <div className="text-xs text-amber-800 dark:text-amber-200">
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
        </div>
        <div role="region" tabIndex={0} aria-label={t('task_monitor.documents')} className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]">
          <table className="min-w-full">
            <thead className="bg-gray-50 dark:bg-dark-bg">
              <tr>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('task_monitor.col_filename')}</th>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('common.status')}</th>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('task_monitor.col_progress')}</th>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('task_monitor.col_age')}</th>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('task_monitor.col_error')}</th>
                <th className="px-6 py-3 text-right text-xs font-bold uppercase">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100 dark:divide-dark-border">
              {filteredDocs.map(doc => (
                <tr key={doc.id} className="hover:bg-gray-50 dark:hover:bg-dark-bg">
                  <td className="px-6 py-4 text-sm font-bold">{doc.filename}</td>
                  <td className="px-6 py-4">
                    <span className={`px-2 py-1 rounded text-xs font-bold uppercase ${
                      doc.status === 'completed' ? 'bg-green-100 text-green-700' :
                      doc.status === 'failed' ? 'bg-red-100 text-red-700' :
                      'bg-yellow-100 text-yellow-700'
                    }`}>
                      {doc.status}
                    </span>
                  </td>
                  <td className="px-6 py-4">
                    <div className="flex items-center space-x-2">
                      <div className="w-20 h-2 bg-gray-200 rounded-full overflow-hidden">
                        <div className="h-full bg-blue-600" style={{ width: `${doc.progress}%` }} />
                      </div>
                      <span className="text-xs">{doc.progress}%</span>
                    </div>
                  </td>
                  <td className="px-6 py-4 text-xs">
                    <div className="flex items-center space-x-1">
                      {doc.age_minutes > 60 && (
                        <span className="px-2 py-0.5 bg-red-100 text-red-700 rounded-sm text-[9px] font-bold uppercase">{t('task_monitor.badge_stalled')}</span>
                      )}
                      {doc.age_minutes > 10 && doc.age_minutes <= 60 && (
                        <Clock className="w-3 h-3 text-amber-700 dark:text-amber-400" />
                      )}
                      <span>{Math.round(doc.age_minutes)} min</span>
                    </div>
                  </td>
                  <td className="px-6 py-4 text-xs max-w-48">
                    {doc.error_message ? (
                      <span className="text-red-700 dark:text-red-400 truncate">{doc.error_message}</span>
                    ) : (
                      <span className="text-amber-700 dark:text-amber-400">
                        {doc.age_minutes > 60 ? 'Stalled (>1 hour)' : 'Processing'}
                      </span>
                    )}
                  </td>
                  <td className="px-6 py-4 text-right">
                    <div className="flex items-center justify-end space-x-2">
                      <button 
                        type="button"
                        onClick={() => openLogs(doc.examination_id || doc.id)}
                        className="p-2 hover:bg-gray-100 dark:hover:bg-dark-bg rounded-sm text-blue-600 transition-colors"
                        title={t('common.view_technical_logs')}
                        aria-label={t('common.view_technical_logs')}
                      >
                        <Terminal className="w-4 h-4" aria-hidden="true" />
                      </button>
                      <button 
                        onClick={() => retryDocument(doc.id)}
                        className="px-3 py-1 bg-blue-600 text-white rounded-sm text-xs hover:bg-blue-700 transition-colors"
                        title={t('task_monitor.retry_ocr_title')}
                      >
                        {t('task_monitor.retry_ocr')}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
              {filteredDocs.length === 0 && (
                <tr>
<td className="px-6 py-8 text-center text-muted-fg" colSpan={6}>
                  {t('task_monitor.no_documents')}
                </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Examinations Table */}
      <div className="bg-white dark:bg-dark-surface rounded-xl border border-gray-100 dark:border-dark-border overflow-hidden">
        <div className="p-4 border-b border-gray-100 dark:border-dark-border flex items-center justify-between">
          <h2 className="text-lg font-bold">Processing Examinations ({filteredExams.length})</h2>
        </div>
        {filteredExams.length > 0 && (
          <div className="p-4 border-b border-gray-100 dark:border-dark-border">
            <h2 className="text-lg font-bold mb-4">{t('task_monitor.active_pipelines')}</h2>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {filteredExams.slice(0, 6).map(exam => {
                const failed = exam.status === 'failed';
                return (
                  <FlowStatusCard
                    key={exam.id}
                    title={exam.category || 'General'}
                    steps={examFlowSteps(exam, t)}
                    status={failed ? 'failed' : 'running'}
                    error={failed ? { code: 'extraction_failed', message: exam.error_message || '', retryable: false } : undefined}
                  />
                );
              })}
            </div>
          </div>
        )}
        <div>
          {stats && stats.examinations.stalled > 0 && (
            <div className="flex items-center space-x-2 text-red-700 dark:text-red-400">
              <AlertCircle className="w-4 h-4" />
              <span className="text-sm font-bold">{stats.examinations.stalled} stalled</span>
            </div>
          )}
        </div>
        <div role="region" tabIndex={0} aria-label={t('common.examinations')} className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]">
          <table className="min-w-full">
            <thead className="bg-gray-50 dark:bg-dark-bg">
              <tr>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('common.category')}</th>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('common.status')}</th>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('task_monitor.col_progress')}</th>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('task_monitor.col_age')}</th>
                <th className="px-6 py-3 text-left text-xs font-bold uppercase">{t('task_monitor.col_error')}</th>
                <th className="px-6 py-3 text-right text-xs font-bold uppercase">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100 dark:divide-dark-border">
              {filteredExams.map(exam => (
                <tr key={exam.id} className="hover:bg-gray-50 dark:hover:bg-dark-bg">
                  <td className="px-6 py-4 text-sm font-bold">{exam.category || 'General'}</td>
                  <td className="px-6 py-4">
                    <span className={`px-2 py-1 rounded text-xs font-bold uppercase ${
                      exam.status === 'completed' ? 'bg-green-100 text-green-700' :
                      exam.status === 'failed' ? 'bg-red-100 text-red-700' :
                      'bg-blue-100 text-blue-700'
                    }`}>
                      {exam.status}
                    </span>
                  </td>
                  <td className="px-6 py-4">
                    <div className="flex items-center space-x-2">
                      <div className="w-20 h-2 bg-gray-200 rounded-full overflow-hidden">
                        <div className="h-full bg-indigo-600" style={{ width: `${exam.progress}%` }} />
                      </div>
                      <span className="text-xs">{exam.progress}%</span>
                    </div>
                  </td>
                  <td className="px-6 py-4 text-xs">
                    <div className="flex items-center space-x-1">
                      {exam.age_minutes > 10 && <Clock className="w-3 h-3 text-amber-700 dark:text-amber-400" />}
                      <span>{Math.round(exam.age_minutes)} {t('task_monitor.minutes_short')}</span>
                    </div>
                  </td>
                  <td className="px-6 py-4 text-xs max-w-48">
                    {exam.error_message ? (
                      <span className="text-red-700 dark:text-red-400 truncate" title={exam.error_message}>{exam.error_message}</span>
                    ) : (
                      <span className="text-indigo-600">
                        {exam.status === 'aggregating'
                          ? t('task_monitor.stage_aggregating_text')
                          : 
                         exam.status === 'analyzing_text'
                            ? t('task_monitor.stage_ai_analysis')
                            :
                         exam.status === 'defining_ontology'
                              ? t('task_monitor.stage_ai_ontology')
                              :
                         exam.status === 'persisting_results'
                              ? t('task_monitor.stage_saving_to_db')
                              : t('task_monitor.status_processing')}
                      </span>
                    )}
                  </td>
                  <td className="px-6 py-4 text-right">
                    <div className="flex items-center justify-end space-x-2">
                      <button 
                        type="button"
                        onClick={() => openLogs(exam.id)}
                        className="p-2 hover:bg-gray-100 dark:hover:bg-dark-bg rounded-sm text-indigo-600 transition-colors"
                        title={t('common.view_technical_logs')}
                        aria-label={t('common.view_technical_logs')}
                      >
                        <Terminal className="w-4 h-4" aria-hidden="true" />
                      </button>
                      {exam.status !== 'completed' && (
                        <button 
                          onClick={() => retryExamination(exam.id)}
                          className="px-3 py-1 bg-indigo-600 text-white rounded-sm text-xs hover:bg-indigo-700"
                        >
                          {t('task_monitor.retry')}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {filteredExams.length === 0 && (
                <tr>
<td className="px-6 py-8 text-center text-muted-fg" colSpan={5}>
                  {t('task_monitor.no_examinations')}
                </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
      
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