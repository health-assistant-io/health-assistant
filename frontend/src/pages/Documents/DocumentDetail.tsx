import React, { useState, useRef, useCallback } from 'react';
import { toast } from 'react-toastify';
import { apiDetail } from '../../api/axios';
import { useUIStore } from '../../store/slices/uiSlice';
import { useParams, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getDocument, downloadDocument, getExtractionStatus, triggerExtraction, deleteDocument, updateDocument, triggerDocumentDownload } from '../../services/documentService';
import { getPatient } from '../../services/patientService';
import { getExamination } from '../../services/examinationService';
import { InstanceField } from '../../components/instances/InstanceField';
import type { InstanceSelection } from '../../components/instances/types';
import '../../features/instances/adapters'; // registers the instance adapters
import { getDocumentCategories } from '../../services/conceptService';
import { TaskProgressIndicator } from '../../components/ui/TaskProgressIndicator';
import { useBiomarkers } from '../../hooks/useBiomarkers';
import { getStatusColorClass, isAbnormal, formatBiomarkerValue } from '../../utils/biomarkerUtils';
import { useBiomarkerPrecisionProfile } from '../../hooks/useBiomarkerPrecision';
import { AuthenticatedText } from '../../components/ui/AuthenticatedText';
import { AuthenticatedImage } from '../../components/ui/AuthenticatedImage';
import { AuthenticatedPdf } from '../../components/ui/AuthenticatedPdf';
import { AuthenticatedImageViewer } from '../../components/ui/AuthenticatedImageViewer';
import { AuthenticatedDicomViewer } from '../../components/ui/AuthenticatedDicomViewer';
import { AuthenticatedPdfViewer } from '../../components/ui/AuthenticatedPdfViewer';
import { AuthenticatedTextViewer } from '../../components/ui/AuthenticatedTextViewer';
import { User, Clock, FileText, Database, Shield, Download, Trash2, RotateCw, Maximize2, MoreVertical, RefreshCw } from 'lucide-react';
import { LoadingState } from '../../components/ui/LoadingState';
import { PageHeader } from '../../components/ui/PageHeader';
import { StickyToolbar } from '../../components/ui/StickyToolbar';
import { ScrollRegion, DataTable } from '@neuronection/assistant-ui';
import { PatientContextBanner } from '../../components/shared/PatientContextBanner';

import { formatTimestamp } from '../../lib/dateFormats';
export default function DocumentDetail() {
  const { t } = useTranslation();
  const showConfirmation = useUIStore((state) => state.showConfirmation);
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [loadError, setLoadError] = React.useState<string | null>(null);
  const [loadNonce, setLoadNonce] = React.useState(0);
  const precisionProfile = useBiomarkerPrecisionProfile();
  const { documentId } = useParams();
  const navigate = useNavigate();
  const [docData, setDocData] = React.useState<Record<string, any> | null>(null);
  const [patientData, setPatientData] = React.useState<any | null>(null);
  const [status, setStatus] = React.useState<string>('loading');
  const [isReprocessing, setIsReprocessing] = React.useState(false);
  const [fileUrl, setFileUrl] = React.useState<string | null>(null);
  const [showRawText, setShowRawText] = React.useState(false);
  const [viewerOpen, setViewerOpen] = React.useState(false);
  const [dicomViewerOpen, setDicomViewerOpen] = React.useState(false);
  const [pdfViewerOpen, setPdfViewerOpen] = React.useState(false);
  const [textViewerOpen, setTextViewerOpen] = React.useState(false);
  const [isEditingCategory, setIsEditingCategory] = useState(false);
  const [selectedCategory, setSelectedCategory] = useState<string>('');
  const [linkedExamLabel, setLinkedExamLabel] = useState<string | null>(null);
  const [linkingExam, setLinkingExam] = useState(false);

  const { biomarkers } = useBiomarkers({ documents: docData ? [docData] : [] });

  const clearPollTimer = useCallback(() => {
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  React.useEffect(() => {
    const fetchData = async () => {
      setLoadError(null);
      clearPollTimer();
      if (!documentId) return;

      try {
        const doc = await getDocument(documentId);
        setDocData(doc);
        if (doc?.entities?.document_category) {
          setSelectedCategory(doc.entities.document_category);
        }

        if (doc.patient_id) {
          try {
            const patient = await getPatient(doc.patient_id);
            setPatientData(patient);
          } catch (pErr) {
            console.error("Failed to fetch patient info", pErr);
          }
        }

        // Resolve a display label for the linked examination (if any) so the
        // picker chip isn't blank for pre-existing links.
        if (doc.examination_id) {
          try {
            const exam = await getExamination(doc.examination_id);
            setLinkedExamLabel(
              exam?.category_concept?.name || exam?.category || 'Examination',
            );
          } catch {
            setLinkedExamLabel('Examination');
          }
        } else {
          setLinkedExamLabel(null);
        }
        
        // Fetch file blob for preview
        try {
          const blob = await downloadDocument(documentId);
          if (blob && blob.size > 0) {
            const url = window.URL.createObjectURL(blob);
            setFileUrl(url);
            console.log('File preview loaded:', doc.filename, blob.size);
          } else {
            console.warn('Empty blob received for preview');
          }
        } catch (previewErr) {
          console.error("Failed to load file preview", previewErr);
        }

        // Poll for extraction status (single tracked timer, cleared on
        // unmount/reprocess so stale pollers never overlap).
        const pollStatus = async () => {
          try {
            const docStatus = await getExtractionStatus(documentId);
            setStatus(docStatus.status);
            setDocData(prev => prev ? { ...prev, progress: docStatus.progress, error_message: docStatus.error_message, status: docStatus.status } : null);

            if (docStatus.status !== 'completed' && docStatus.status !== 'failed') {
              clearPollTimer();
              pollTimerRef.current = setTimeout(pollStatus, 2000);
            }
          } catch (err) {
            console.error('Error polling status:', err);
          }
        };

        pollStatus();
      } catch (error) {
        setLoadError(apiDetail(error) || t('documents.load_failed', { defaultValue: 'Could not load this document.' }));
      }
    };

    fetchData();
    return () => clearPollTimer();
  }, [documentId, navigate, loadNonce, clearPollTimer, t]);

  // Cleanup object URL to prevent memory leaks
  React.useEffect(() => {
    return () => {
      if (fileUrl) {
        window.URL.revokeObjectURL(fileUrl);
      }
    };
  }, [fileUrl]);

  const handleDownload = async () => {
    if (!documentId || !docData) return;

    try {
      await triggerDocumentDownload(documentId, docData.filename || 'document.pdf');
    } catch (error) {
      console.error('Download failed:', error);
      toast.error(apiDetail(error) || t('common.error'));
    }
  };

  const handleReprocess = async () => {
    if (!documentId) return;
    try {
      setIsReprocessing(true);
      await triggerExtraction(documentId);
      setStatus('processing');
      
      // Start polling again (replace any prior timer)
      clearPollTimer();
      const pollStatus = async () => {
        try {
          const docStatus = await getExtractionStatus(documentId);
          setStatus(docStatus.status);
          setDocData(prev => prev ? { ...prev, progress: docStatus.progress, error_message: docStatus.error_message, status: docStatus.status } : null);

          if (docStatus.status !== 'completed' && docStatus.status !== 'failed') {
            clearPollTimer();
            pollTimerRef.current = setTimeout(pollStatus, 2000);
          } else {
            const freshDoc = await getDocument(documentId);
            setDocData(freshDoc);
            if (freshDoc?.entities?.document_category) {
              setSelectedCategory(freshDoc.entities.document_category);
            }
            setIsReprocessing(false);
          }
        } catch (err) {
          console.error('Error polling status:', err);
          setIsReprocessing(false);
        }
      };

      pollStatus();
    } catch (error) {
      console.error('Reprocess failed:', error);
      setIsReprocessing(false);
    }
  };

  const openFileViewer = () => {
    if (!docData) return;
    if (docData.filename.toLowerCase().endsWith('.dcm')) {
      setDicomViewerOpen(true);
    } else if (docData.filename.match(/\.(png|jpe?g|webp|gif|bmp)$/i)) {
      setViewerOpen(true);
    } else if (docData.filename.match(/\.pdf$/i)) {
      setPdfViewerOpen(true);
    } else {
      setTextViewerOpen(true);
    }
  };

  const handleDelete = () => {
    if (!documentId) return;
    showConfirmation({
      title: t('common.delete'),
      message: t('documents.delete_confirm', { defaultValue: 'Delete this document? This action cannot be undone.' }),
      confirmLabel: t('common.delete'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        try {
          await deleteDocument(documentId);
          navigate('/documents');
        } catch (error) {
          toast.error(apiDetail(error) || t('common.error'));
        }
      },
    });
  };

  const saveCategory = async () => {
    if (!documentId || !docData) return;
    try {
      const updatedEntities = {
        ...(docData.entities || {}),
        document_category: selectedCategory
      };
      
      const updatedDoc = await updateDocument(documentId, {
        entities: updatedEntities
      });
      
      setDocData(updatedDoc);
      setIsEditingCategory(false);
    } catch (error) {
      console.error('Failed to update category:', error);
      toast.error(apiDetail(error) || t('common.error'));
    }
  };

  // Link / change / clear the document's examination via the unified picker.
  // Single mode: a new pick replaces; clearing the last chip sends null.
  const linkExamination = async (selection: InstanceSelection[]) => {
    if (!documentId || !docData) return;
    setLinkingExam(true);
    try {
      const examId = selection[0]?.id ?? null;
      const updatedDoc = await updateDocument(documentId, {
        examination_id: examId,
      });
      setDocData(updatedDoc);
      setLinkedExamLabel(selection[0]?.label ?? null);
    } catch (error) {
      console.error('Failed to link examination:', error);
      toast.error(apiDetail(error) || t('common.error'));
    } finally {
      setLinkingExam(false);
    }
  };

  if (loadError && !docData) {
    return (
      <div role="alert" className="mx-auto max-w-lg space-y-4 py-20 text-center">
        <p className="text-sm font-semibold text-red-700 dark:text-red-400">{loadError}</p>
        <div className="flex justify-center gap-2">
          <button
            type="button"
            onClick={() => setLoadNonce((n) => n + 1)}
            className="rounded-xl bg-blue-600 px-4 py-2 text-sm font-bold text-white"
          >
            {t('common.retry')}
          </button>
          <button
            type="button"
            onClick={() => navigate('/documents')}
            className="rounded-xl border border-gray-200 px-4 py-2 text-sm font-bold text-gray-600 dark:border-dark-border dark:text-dark-muted"
          >
            {t('common.back')}
          </button>
        </div>
      </div>
    );
  }

  if (status === 'loading' && !docData) {
    return <LoadingState variant="section" message={t('common.loading')} />;
  }

  const biomarkerColumns = [
    {
      id: 'name',
      header: t('biomarker_catalog.table.name'),
      cell: (b: any) => (
        <span className="block min-w-0 break-words text-sm font-bold text-gray-900 dark:text-dark-text">{b.displayName}</span>
      ),
    },
    {
      id: 'value',
      header: t('biomarkers.latest_result'),
      cell: (b: any) => (
        <span className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-bold">
          <span className="text-blue-600 dark:text-blue-400">{formatBiomarkerValue(b.value.raw, precisionProfile)}</span>
          {isAbnormal(b.interpretation) && (
            <span className={`px-2 py-0.5 rounded-sm text-[10px] uppercase font-bold border ${getStatusColorClass(b.interpretation)}`}>
              {b.interpretation}
            </span>
          )}
        </span>
      ),
    },
    {
      id: 'unit',
      header: t('biomarkers.standard_unit'),
      cell: (b: any) => (
        <span className="whitespace-nowrap text-sm text-muted-fg dark:text-dark-muted">{b.unit.rawSymbol}</span>
      ),
    },
    {
      id: 'reference',
      header: t('biomarkers.clinical_reference'),
      cell: (b: any) => (
        <span className="block min-w-0 break-words text-sm font-medium text-muted-fg dark:text-dark-muted">{b.referenceRange.displayText}</span>
      ),
    },
    {
      id: 'method',
      header: t('documents_explorer.method'),
      cell: (b: any) => (
        <span className="block min-w-0 break-words text-sm italic text-muted-fg dark:text-dark-muted">{b.method || '--'}</span>
      ),
    },
  ];

  return (
    <div className="w-full min-w-0 max-w-full space-y-6">
      <PageHeader
        title={docData?.filename || 'Document'}
        subtitle={
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <p className="min-w-0 break-all text-sm font-medium text-muted-fg dark:text-dark-muted">Clinical Document ID: {documentId?.substring(0,8)}</p>
            <span className="text-muted-fg dark:text-dark-border">•</span>
            <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase tracking-wider ${
              status === 'completed' ? 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400' :
              status === 'failed' ? 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400' :
              'bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-400 animate-pulse'
            }`}>
              {status === 'completed' ? t('common.success') : status === 'failed' ? t('common.error') : t('documents_explorer.processing')}
            </span>
          </div>
        }
        icon={<FileText className="w-8 h-8" />}
        breadcrumbs={[
          { label: t('documents_explorer.repository'), href: '/documents' }
        ]}
        showBackButton={true}
      />

      <PatientContextBanner
        recordPatientId={docData?.patient_id}
        patientName={patientData ? `${(patientData.name?.given || []).join(' ')} ${patientData.name?.family || ''}`.trim() : undefined}
      />

      {docData?.entities?.provenance?.is_mock && (
        <div
          role="note"
          className="flex flex-wrap items-center gap-2 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200"
        >
          <span className="rounded-full bg-amber-700 px-2 py-0.5 text-[11px] font-bold uppercase tracking-wide text-white">
            {t('documents_explorer.demo_mock_badge', { defaultValue: 'Demo mock document' })}
          </span>
          {docData?.entities?.provenance?.source_filename && (
            <span className="font-semibold">
              {t('documents_explorer.source_file', { defaultValue: 'Source file' })}:{' '}
              {docData.entities.provenance.source_filename}
            </span>
          )}
        </div>
      )}

      <StickyToolbar
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={handleDownload}
              className="flex items-center px-4 py-2.5 bg-blue-50 dark:bg-blue-900/20 text-blue-600 dark:text-blue-400 rounded-xl hover:bg-blue-100 dark:hover:bg-blue-900/40 transition-all font-bold text-sm border border-blue-100 dark:border-blue-900/30 active:scale-95"
              title={t('common.download')}
            >
              <Download className="w-4 h-4 mr-2" />
              {t('common.download')}
            </button>

            <button
              onClick={handleReprocess}
              disabled={isReprocessing}
              className="flex items-center px-4 py-2.5 bg-amber-50 dark:bg-amber-900/20 text-amber-700 dark:text-amber-400 rounded-xl hover:bg-amber-100 dark:hover:bg-amber-900/40 transition-all font-bold text-sm border border-amber-100 dark:border-amber-900/30 disabled:opacity-50 active:scale-95"
              title={t('documents_explorer.reprocess')}
            >
              <RefreshCw className={`w-4 h-4 mr-2 ${isReprocessing ? 'animate-spin' : ''}`} />
              {isReprocessing ? t('documents_explorer.processing') : t('documents_explorer.reprocess')}
            </button>
            
            <button
              onClick={handleDelete}
              className="flex items-center px-4 py-2.5 bg-red-50 dark:bg-red-900/20 text-red-700 dark:text-red-400 rounded-xl hover:bg-red-100 dark:hover:bg-red-900/40 transition-all font-bold text-sm border border-red-100 dark:border-red-900/30 active:scale-95"
            >
              <Trash2 className="w-4 h-4 mr-2" />
              {t('common.delete')}
            </button>
          </div>
        }
      />

      <TaskProgressIndicator 
        documents={docData ? [docData] : []}
        errorMessage={docData?.error_message}
      />

      {/* Main Viewer - Displayed by default */}
      <div className={`bg-[#1a1c23] dark:bg-black rounded-2xl overflow-hidden relative shadow-lg min-w-0 ${docData?.filename.match(/\.(pdf|txt|md)$/i) ? 'flex flex-col max-h-[70dvh] min-h-[320px]' : 'min-h-[500px] max-h-[70dvh] flex items-center justify-center'}`}>
        {docData ? (
          docData.filename.match(/\.(png|jpe?g|webp|gif|bmp|dcm)$/i) ? (
            <AuthenticatedImage 
              documentId={docData.id} 
              className="max-h-[70dvh] object-contain" 
              alt="Scan" 
            />
          ) : docData.filename.match(/\.pdf$/i) ? (
            <ScrollRegion
              label={t('a11y.document_preview')}
              className="w-full flex-1 min-w-0 overscroll-contain"
            >
              <div className="w-full h-full flex-1">
                <AuthenticatedPdf 
                  documentId={docData.id} 
                  className="w-full h-full"
                />
              </div>
            </ScrollRegion>
          ) : docData.filename.match(/\.(txt|md)$/i) ? (
            <ScrollRegion
              label={t('a11y.document_preview')}
              className="w-full flex-1 min-w-0 p-4 overscroll-contain"
            >
              <div className="w-full h-full flex-1">
                <AuthenticatedText 
                  documentId={docData.id}
                  filename={docData.filename}
                  className="w-full h-full"
                />
              </div>
            </ScrollRegion>
          ) : (
            <div className="text-muted-fg dark:text-dark-muted text-center">
              <FileText className="w-16 h-16 mx-auto mb-4 opacity-50" />
              <p>{t('documents.preview_unavailable')}</p>
              <button onClick={handleDownload} className="text-blue-600 hover:text-blue-300 hover:underline mt-2 inline-block text-sm">Download File</button>
            </div>
          )
        ) : (
          <div className="animate-pulse flex flex-col items-center">
            <div className="w-16 h-16 bg-gray-800 rounded-full mb-4"></div>
            <div className="h-4 w-48 bg-gray-800 rounded-sm"></div>
          </div>
        )}
        
        {/* Viewer Overlay */}
        {docData && (
          <button 
            onClick={openFileViewer}
            className="absolute top-4 right-4 bg-black/60 backdrop-blur-xs text-white p-2 rounded-lg hover:bg-black/80 transition-colors z-10"
            title="Open Fullscreen"
          >
            <Maximize2 className="w-5 h-5" />
          </button>
        )}
      </div>

      {/* Main Action Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6 min-w-0">
          {/* Examination — editable link (add / change / clear) */}
          <div className="min-w-0 bg-white dark:bg-dark-surface p-4 sm:p-6 rounded-2xl border border-gray-100 dark:border-dark-border shadow-xs">
            <InstanceField
              label={t('documents_explorer.origin')}
              allowedTypes={['examination']}
              patientId={docData?.patient_id}
              mode="single"
              displayMode="cards"
              value={
                docData?.examination_id
                  ? [{ type: 'examination', id: docData.examination_id, label: linkedExamLabel ?? undefined }]
                  : []
              }
              onChange={linkExamination}
              placeholder={t('documents_explorer.link_examination', 'Link an examination…')}
              disabled={linkingExam}
            />
          </div>

          {/* Patient */}
          {docData?.patient_id && (
            <button 
              onClick={() => navigate(`/patients/${docData.patient_id}`)}
              className="flex items-center justify-between bg-white dark:bg-dark-surface p-6 rounded-2xl border border-gray-100 dark:border-dark-border hover:border-blue-200 dark:hover:border-blue-900/50 hover:bg-blue-50/30 dark:hover:bg-blue-900/5 transition-all group text-left shadow-xs"
            >
              <div className="flex items-center space-x-4">
                <div className="p-3 bg-blue-50 dark:bg-blue-900/20 rounded-xl text-blue-600 dark:text-blue-400 group-hover:scale-110 transition-transform">
                  <User className="w-6 h-6" />
                </div>
                <div>
                  <p className="text-[10px] font-bold text-blue-600 dark:text-blue-400 uppercase tracking-widest mb-1">{t('documents_explorer.context')}</p>
                  <p className="font-bold text-gray-900 dark:text-dark-text text-lg">{t('documents_explorer.patient_profile')}</p>
                </div>
              </div>
              <div className="text-blue-300 dark:text-blue-900 group-hover:text-blue-500 transition-colors">
                <svg className="w-6 h-6" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
                </svg>
              </div>
            </button>
          )}
      </div>

      <div className="min-w-0 bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border p-4 sm:p-6 lg:p-8">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 sm:gap-6">
          <div className="space-y-1">
            <h3 className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest flex items-center justify-between">
              {t('documents_explorer.categories')}
              {!isEditingCategory && (
                <button
                  onClick={() => setIsEditingCategory(true)}
                  className="text-blue-600 hover:text-blue-800 dark:text-blue-400 dark:hover:text-blue-300 transition-colors"
                >
                  <svg xmlns="http://www.w3.org/2000/svg" className="h-3 w-3" viewBox="0 0 20 20" fill="currentColor">
                    <path d="M13.586 3.586a2 2 0 112.828 2.828l-.793.793-2.828-2.828.793-.793zM11.379 5.793L3 14.172V17h2.828l8.38-8.379-2.83-2.828z" />
                  </svg>
                </button>
              )}
            </h3>
            {isEditingCategory ? (
              <div className="flex items-center space-x-2 mt-2">
                <select
                  value={selectedCategory}
                  onChange={(e) => setSelectedCategory(e.target.value)}
                  className="block w-full rounded-lg border-gray-200 shadow-xs focus:border-blue-500 focus:ring-blue-500 sm:text-xs dark:bg-dark-bg dark:border-dark-border dark:text-dark-text"
                >
                  <option value="">{t('documents.select_category')}</option>
                  {getDocumentCategories().map((cat) => (
                    <option key={cat.slug} value={cat.slug}>{cat.name}</option>
                  ))}
                </select>
                <button
                  onClick={saveCategory}
                  className="p-1.5 bg-green-50 text-green-700 dark:bg-green-900/20 dark:text-green-400 rounded-lg hover:bg-green-100 transition-colors"
                >
                  <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" /></svg>
                </button>
              </div>
            ) : (
              <p className="text-sm font-bold text-gray-900 dark:text-dark-text capitalize">
                {docData?.entities?.document_category || 'Uncategorized'}
                {docData?.entities?.document_sub_category && <span className="block text-[10px] text-muted-fg font-medium">({docData.entities.document_sub_category})</span>}
              </p>
            )}
          </div>
          <div className="space-y-1">
            <h3 className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest">{t('common.current_patient')}</h3>
            <p className="truncate break-all text-sm font-bold text-gray-900 dark:text-dark-text">
              {patientData ? (
                <span className="flex min-w-0 flex-wrap items-center">
                   <span className="break-words">{patientData.name?.given?.join(' ')} {patientData.name?.family}</span>
                   <span className="ml-1 text-[10px] text-muted-fg font-medium">(MRN: {patientData.mrn || 'N/A'})</span>
                </span>
              ) : 'Unassigned'}
            </p>
          </div>
          <div className="space-y-1 min-w-0">
            <h3 className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest">{t('common.account')}</h3>
            <p className="truncate break-all text-sm font-bold text-gray-900 dark:text-dark-text">{docData?.owner_email || 'System'}</p>
          </div>
          <div className="space-y-1">
            <h3 className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest">{t('examinations.metadata')}</h3>
            <p className="text-sm font-bold text-gray-900 dark:text-dark-text">
              {docData?.file_size ? (docData.file_size / 1024).toFixed(1) : '0'} KB
              <span className="ml-2 px-1.5 py-0.5 bg-gray-100 dark:bg-dark-bg text-[10px] rounded-sm text-muted-fg uppercase">
                {docData?.filename?.split('.').pop()}
              </span>
            </p>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 sm:gap-6 mt-8 pt-8 border-t border-gray-50 dark:border-dark-border">
          <div className="flex min-w-0 items-start space-x-3">
             <div className="p-2 bg-blue-50 dark:bg-blue-900/20 rounded-lg text-blue-600 dark:text-blue-400">
                <Clock className="w-4 h-4" />
             </div>
             <div>
                <p className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest">{t('documents_explorer.audit_info')}</p>
                <div className="mt-1 space-y-0.5">
                   <p className="text-xs text-gray-600 dark:text-dark-text">{t('documents_explorer.created')}: <span className="font-bold">{docData?.created_at ? formatTimestamp(new Date(docData.created_at)) : '-'}</span></p>
                   <p className="text-xs text-gray-600 dark:text-dark-text">{t('documents_explorer.updated')}: <span className="font-bold">{docData?.updated_at ? formatTimestamp(new Date(docData.updated_at)) : '-'}</span></p>
                </div>
             </div>
          </div>
          <div className="flex items-start space-x-3">
             <div className="p-2 bg-purple-50 dark:bg-purple-900/20 rounded-lg text-purple-600 dark:text-purple-400">
                <Database className="w-4 h-4" />
             </div>
             <div>
                <p className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest">{t('documents_explorer.storage_path')}</p>
                <p className="mt-1 text-xs font-mono text-muted-fg dark:text-dark-muted break-all max-w-[200px]" title={docData?.file_path}>
                   .../{docData?.file_path?.split('/').slice(-2).join('/')}
                </p>
             </div>
          </div>
          <div className="flex items-start space-x-3">
             <div className="p-2 bg-amber-50 dark:bg-amber-900/20 rounded-lg text-amber-700 dark:text-amber-400">
                <Shield className="w-4 h-4" />
             </div>
             <div>
                <p className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest">{t('documents_explorer.access_control')}</p>
                <p className="mt-1 text-xs text-gray-600 dark:text-dark-text">
                   {t('documents_explorer.resource_id')}: <span className="font-mono font-bold">{docData?.id?.substring(0,8)}...</span>
                   <br/>
                   {t('documents_explorer.extraction')}: <span className="font-bold">{docData?.include_in_extraction ? 'Enabled' : 'Disabled'}</span>
                </p>
             </div>
          </div>
        </div>
      </div>

      {status === 'completed' && (
        <div className="space-y-6">
          {biomarkers.length > 0 && (
            <div className="min-w-0 bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border p-4 sm:p-6 lg:p-8">
              <h2 className="text-xl font-bold text-gray-900 dark:text-dark-text tracking-tight mb-6 break-words">
                {t('documents_explorer.extracted_biomarkers')}
              </h2>
              <DataTable<any>
                columns={biomarkerColumns}
                rows={biomarkers}
                rowKey={(b) => String(b.id)}
                density="compact"
                stickyHeader
                mobileBreakpoint="md"
                labels={{ region: t('a11y.document_biomarkers_table'), retry: t('common.retry') }}
                emptyNode={
                  <p className="px-4 py-8 text-center text-sm text-muted-fg">{t('biomarkers.no_results')}</p>
                }
                mobileCard={(b) => (
                  <div className="min-w-0 space-y-1.5 text-xs">
                    <p className="break-words text-sm font-bold text-gray-900 dark:text-dark-text">{b.displayName}</p>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-bold text-blue-600 dark:text-blue-400">{formatBiomarkerValue(b.value.raw, precisionProfile)}</span>
                      {isAbnormal(b.interpretation) && (
                        <span className={`px-2 py-0.5 rounded-sm text-[10px] uppercase font-bold border ${getStatusColorClass(b.interpretation)}`}>
                          {b.interpretation}
                        </span>
                      )}
                      <span className="text-muted-fg dark:text-dark-muted">{b.unit.rawSymbol}</span>
                    </div>
                    <div className="flex flex-wrap gap-x-3 gap-y-1 text-muted-fg dark:text-dark-muted">
                      <span>{t('biomarkers.clinical_reference')}: {b.referenceRange.displayText}</span>
                      <span>{t('documents_explorer.method')}: {b.method || '--'}</span>
                    </div>
                  </div>
                )}
              />
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-8">
            {docData?.entities && docData.entities.diagnoses && docData.entities.diagnoses.length > 0 && (
              <div className="bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border p-8">
                <h2 className="text-sm font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest mb-6">
                  {t('documents_explorer.diagnoses_found')}
                </h2>
                <ul className="space-y-4">
                  {docData.entities.diagnoses.map((d: string, idx: number) => (
                    <li key={idx} className="flex items-start">
                      <div className="h-5 w-5 bg-red-50 dark:bg-red-900/20 rounded-full flex items-center justify-center mr-3 mt-0.5 shrink-0">
                        <div className="w-1.5 h-1.5 bg-red-500 rounded-full"></div>
                      </div>
                      <span className="text-sm font-bold text-gray-700 dark:text-dark-text leading-tight">{d}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {docData?.entities && docData.entities.medications && docData.entities.medications.length > 0 && (
              <div className="bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border p-8">
                <h2 className="text-sm font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest mb-6">
                  {t('documents_explorer.medications_noted')}
                </h2>
                <ul className="space-y-4">
                  {docData.entities.medications.map((m: string, idx: number) => (
                    <li key={idx} className="flex items-start">
                      <div className="h-5 w-5 bg-green-50 dark:bg-green-900/20 rounded-full flex items-center justify-center mr-3 mt-0.5 shrink-0">
                        <div className="w-1.5 h-1.5 bg-green-500 rounded-full"></div>
                      </div>
                      <span className="text-sm font-bold text-gray-700 dark:text-dark-text leading-tight">{m}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          {(docData?.extracted_text) && (
            <div className="min-w-0 bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border p-4 sm:p-6 lg:p-8">
              <h2 className="text-sm font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest mb-6">
                {t('documents_explorer.clinical_text')}
              </h2>
              <ScrollRegion
                label={t('a11y.document_extracted_text')}
                maxHeight="24rem"
                className="mt-4 min-w-0 max-w-full border-l-4 border-blue-500 dark:border-blue-600 pl-4 py-2 bg-gray-50 dark:bg-dark-bg rounded-r-xl custom-scrollbar overscroll-contain"
              >
                <p className="text-gray-600 dark:text-dark-muted italic whitespace-pre-wrap break-words text-sm leading-relaxed">
                  {docData.extracted_text || 'No text extracted yet or extraction pending.'}
                </p>
              </ScrollRegion>
              
              <div className="mt-6 flex flex-wrap gap-4">
                <button
                  onClick={() => setShowRawText(true)}
                  className="flex items-center px-6 py-2.5 bg-purple-50 dark:bg-purple-900/20 text-purple-600 dark:text-purple-400 rounded-xl hover:bg-purple-100 dark:hover:bg-purple-900/40 transition-all text-xs font-bold uppercase tracking-wider border border-purple-100 dark:border-purple-900/30 active:scale-95"
                >
                  <FileText className="w-4 h-4 mr-2" />
                  {t('documents_explorer.view_raw_ocr')}
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Full File Viewer Modals */}
      {viewerOpen && docData && (
        <AuthenticatedImageViewer 
          documentId={docData.id} 
          filename={docData.filename} 
          onClose={() => setViewerOpen(false)} 
          onRefresh={() => {
            // If we are on a document detail page and it gets edited, 
            // the original will be hidden in lists, but this page is for the specific ID.
            // We might want to refresh to see if it's now marked as edited.
            window.location.reload(); 
          }}
        />
      )}

      {dicomViewerOpen && docData && (
        <AuthenticatedDicomViewer
          documentId={docData.id}
          filename={docData.filename}
          onClose={() => setDicomViewerOpen(false)}
          onRefresh={() => window.location.reload()}
        />
      )}

      {pdfViewerOpen && docData && (
        <AuthenticatedPdfViewer 
          documentId={docData.id}
          filename={docData.filename}
          onClose={() => setPdfViewerOpen(false)}
        />
      )}

      {textViewerOpen && docData && (
        <AuthenticatedTextViewer 
          documentId={docData.id}
          filename={docData.filename}
          onClose={() => setTextViewerOpen(false)}
        />
      )}

      {/* Raw Extracted Text Modal */}
      {showRawText && docData?.extracted_text && (
        <div className="fixed inset-0 z-modal flex items-center justify-center overflow-x-hidden bg-black/50">
          <div className="relative w-full max-w-5xl p-4 mx-auto max-h-[90vh]">
            <div className="relative bg-white rounded-2xl shadow-sm dark:bg-dark-surface flex flex-col max-h-[90vh]">
              <div className="flex items-center justify-between p-6 border-b rounded-t dark:border-dark-border shrink-0 bg-gray-50 dark:bg-dark-bg">
                <div>
                  <h3 className="text-xl font-bold text-gray-900 dark:text-dark-text">
                    Raw Extracted Text
                  </h3>
                  <p className="text-xs text-muted-fg dark:text-dark-muted mt-1">{t('documents.ocr_hint')}</p>
                </div>
                <button
                  type="button"
                  onClick={() => setShowRawText(false)}
                  className="text-muted-fg bg-transparent hover:bg-gray-200 hover:text-gray-900 rounded-lg text-sm w-8 h-8 inline-flex justify-center items-center dark:hover:bg-dark-border dark:hover:text-white"
                >
                  <svg className="w-3 h-3" aria-hidden="true" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 14 14">
                    <path stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="m1 1 6 6m0 0 6 6M7 7l6-6M7 7l-6 6"/>
                  </svg>
                  <span className="sr-only">{t('common.close_modal')}</span>
                </button>
              </div>
              <ScrollRegion
                label={t('a11y.document_ocr_content')}
                className="p-6 bg-gray-50 dark:bg-dark-bg flex-1 overscroll-contain"
              >
                <div className="bg-white dark:bg-dark-surface rounded-xl border border-gray-200 dark:border-dark-border p-6">
                  <div className="flex items-center justify-between mb-4">
                    <div className="flex items-center space-x-3">
                      <FileText className="w-5 h-5 text-blue-600" />
                      <span className="text-sm font-bold text-gray-700 dark:text-dark-text">Extracted Content</span>
                    </div>
                    <span className="text-xs text-muted-fg dark:text-dark-muted">
                      {docData.extracted_text.length} characters
                    </span>
                  </div>
                  <ScrollRegion
                    label={t('a11y.document_ocr_text')}
                    maxHeight="60vh"
                    className="custom-scrollbar overscroll-contain"
                  >
                    <pre className="text-sm text-gray-700 dark:text-dark-muted whitespace-pre-wrap font-sans leading-relaxed">
                      {docData.extracted_text}
                    </pre>
                  </ScrollRegion>
                </div>
                
                {/* Extraction Metadata */}
                <div className="mt-6 grid grid-cols-2 gap-4">
                  <div className="bg-blue-50 dark:bg-blue-900/20 rounded-xl border border-blue-100 dark:border-blue-900/30 p-4">
                    <h4 className="text-xs font-bold text-blue-700 dark:text-blue-400 uppercase tracking-widest mb-2">Extraction Info</h4>
                    <div className="space-y-1 text-xs text-gray-600 dark:text-dark-muted">
                      <p>Status: <span className="font-bold">{docData.status || 'N/A'}</span></p>
                      <p>Progress: <span className="font-bold">{docData.progress || 0}%</span></p>
                    </div>
                  </div>
                  <div className="bg-purple-50 dark:bg-purple-900/20 rounded-xl border border-purple-100 dark:border-purple-900/30 p-4">
                    <h4 className="text-xs font-bold text-purple-700 dark:text-purple-400 uppercase tracking-widest mb-2">Document Info</h4>
                    <div className="space-y-1 text-xs text-gray-600 dark:text-dark-muted">
                      <p>Size: <span className="font-bold">{docData?.file_size ? (docData.file_size / 1024).toFixed(1) : '0'} KB</span></p>
                      <p>Type: <span className="font-bold">{docData?.filename?.split('.').pop()}</span></p>
                    </div>
                  </div>
                </div>
              </ScrollRegion>
              <div className="flex justify-end p-6 border-t dark:border-dark-border shrink-0 bg-gray-50 dark:bg-dark-bg">
                <button 
                  type="button" 
                  onClick={() => setShowRawText(false)} 
                  className="py-2.5 px-8 text-sm font-bold text-gray-700 bg-white dark:bg-dark-surface rounded-xl border border-gray-200 dark:border-dark-border hover:bg-gray-50 dark:hover:bg-dark-border transition-all active:scale-95"
                >
                  Close
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
