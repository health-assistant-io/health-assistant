import React, { useState, useEffect, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useParams, useNavigate, Link, useSearchParams } from 'react-router-dom';
import { integrationService, CustomAction } from '../../services/integrationService';
import { notificationService, type NotificationKindState } from '../../services/notificationService';
import { usePatientStore } from '../../store/slices/patientSlice';
import { LoadingState } from '../../components/ui/LoadingState';
import { NoPatientState } from '../../components/ui/NoPatientState';
import { DataTable, Tabs } from '@neuronection/assistant-ui';
import { Activity, ArrowLeft, RefreshCw, Layers, Database, Clock, Settings, Trash2, CheckCircle, XCircle, Edit2, Zap, FileText, Bug, ArrowUpDown, ArrowDown, ArrowUp, Server, Cloud, Upload, Ban, PauseCircle, Play } from 'lucide-react';
import { toast } from 'react-toastify';
import ConfigFlowModal from '../../components/integrations/ConfigFlowModal';
import IntegrationDocsDialog from '../../components/integrations/IntegrationDocsDialog';
import ActionResultBlocks from '../../components/integrations/ActionResultBlocks';
import { BridgeConnectCard } from '../../components/integrations/BridgeConnectCard';
import PatientPickerModal from '../../components/integrations/PatientPickerModal';
import { DebugConsole } from '../../components/integrations/DebugConsole';
import { detailExtension } from '../../components/integrations/integrationViews';
import IntegrationDiagnostics from '../../components/integrations/IntegrationDiagnostics';
import UninstallIntegrationDialog from '../../components/integrations/UninstallIntegrationDialog';
import { errorDetailOf, makeTranslate, reasonMessage } from '../../components/integrations/catalogCopy';
import { ActionResultDialog, IntegrationCard } from '../../components/ui/integrations';
import { ExaminationCard } from '../../components/examinations/ExaminationCard';
import type { ActionResult } from '../../services/integrationService';

import { formatTimestamp, uiLocale } from '../../lib/dateFormats';

type IntegrationTab = 'overview' | 'examinations' | 'biomarkers' | 'data' | 'settings' | 'notifications';
export const INTEGRATION_TAB_ALLOWLIST: readonly IntegrationTab[] = [
  'overview',
  'examinations',
  'biomarkers',
  'data',
  'settings',
];

export function resolveIntegrationTab(
  raw: string | null | undefined,
  notificationsVisible: boolean,
): IntegrationTab {
  const allowed: readonly IntegrationTab[] = notificationsVisible
    ? [...INTEGRATION_TAB_ALLOWLIST, 'notifications']
    : INTEGRATION_TAB_ALLOWLIST;
  if (typeof raw === 'string' && (allowed as readonly string[]).includes(raw)) {
    return raw as IntegrationTab;
  }
  return 'overview';
}

const IntegrationBackButton: React.FC<{ onBack: () => void; label: string }> = ({ onBack, label }) => (
  <div className="mb-6 min-w-0">
    <button
      type="button"
      onClick={onBack}
      className="flex min-h-6 max-w-full items-center break-words text-left text-sm font-bold text-muted-fg transition-colors hover:text-blue-600"
    >
      <ArrowLeft className="w-4 h-4 mr-1 shrink-0" />{label}
    </button>
  </div>
);

const IntegrationDetail: React.FC = () => {
  const { t: rawT } = useTranslation();
  const t = makeTranslate(rawT);
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { currentPatient } = usePatientStore();
  const [details, setDetails] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [showDocs, setShowDocs] = useState(false);
  const [isEditingConfig, setIsEditingConfig] = useState(false);
  const [actionResult, setActionResult] = useState<{ result: ActionResult; label: string } | null>(null);
  const [showPatientPicker, setShowPatientPicker] = useState(false);
  const [showRemove, setShowRemove] = useState(false);
  const [removedOnDetail, setRemovedOnDetail] = useState(false);
  const [resuming, setResuming] = useState(false);
  const [lifecycleError, setLifecycleError] = useState<{
    message: string;
    action?: { label: string; onAction: () => void };
  } | null>(null);
  // Per-integration notification kinds (null = not yet loaded; empty array =
  // provider declares none → tab stays hidden). Read from the unified
  // /notifications/preferences endpoint scoped to this instance.
  const [notifKinds, setNotifKinds] = useState<NotificationKindState[] | null>(null);
  const [notifBusy, setNotifBusy] = useState<string | null>(null); // kind_id while toggling

  const notificationsVisible = Boolean(notifKinds && notifKinds.length > 0);
  const activeTab = resolveIntegrationTab(searchParams.get('tab'), notificationsVisible);

  const handleTabChange = (tabId: string) => {
    const next = resolveIntegrationTab(tabId, notificationsVisible);
    setSearchParams({ tab: next });
  };

  type SortColumn = 'date' | 'sync_time' | 'metric' | 'value';
  type SortDirection = 'asc' | 'desc';
  const [sortColumn, setSortColumn] = useState<SortColumn>('date');
  const [sortDirection, setSortDirection] = useState<SortDirection>('desc');

  const [available, setAvailable] = useState<any[]>([]);

  useEffect(() => {
    if (id && currentPatient) {
      loadDetails();
      integrationService.getAvailable().then(setAvailable).catch(console.error);
    }
  }, [id, currentPatient]);

  // Load this integration instance's notification kinds via the unified
  // preferences endpoint (scoped by integration_id). Cheap call, single endpoint.
  useEffect(() => {
    if (!id) return;
    setNotifKinds(null);
    notificationService
      .getPreferences(id)
      .then((kinds) => setNotifKinds(kinds))
      .catch(() => setNotifKinds([]));
  }, [id]);

  const handleToggleNotifKind = async (kind: NotificationKindState) => {
    const nextEnabled = !kind.enabled;
    setNotifBusy(kind.kind_id);
    // Optimistic
    setNotifKinds((prev) =>
      prev?.map((k) => (k.kind_id === kind.kind_id ? { ...k, enabled: nextEnabled } : k)) ?? prev
    );
    try {
      await notificationService.setPreference(kind.kind_id, nextEnabled);
    } catch (err: any) {
      // Revert on failure
      setNotifKinds((prev) =>
        prev?.map((k) => (k.kind_id === kind.kind_id ? { ...k, enabled: !nextEnabled } : k)) ?? prev
      );
      toast.error(err?.response?.data?.detail ?? t('integrations.toast_preference_failed'));
    } finally {
      setNotifBusy(null);
    }
  };

  const loadDetails = async () => {
    if (!currentPatient || !id) return;
    setLoading(true);
    try {
      const data = await integrationService.getDetails(id, currentPatient.id);
      setDetails(data);
    } catch (error) {
      console.error("Failed to load integration details", error);
      toast.error(t('integrations.toast_load_failed'));
      navigate('/settings/integrations');
    } finally {
      setLoading(false);
    }
  };

  const handleAuthorize = async () => {
    if (!currentPatient || !id || !details?.domain) return;
    try {
      const { authorize_url } = await integrationService.oauthStart(details.domain, id, currentPatient.id);
      window.location.href = authorize_url;
    } catch (error: any) {
      const detail =
        error?.response?.data?.detail || t('integrations.toast_auth_failed');
      toast.error(detail);
    }
  };

  const sortedData = useMemo(() => {
    if (!details?.recent_data) return [];
    return [...details.recent_data].sort((a, b) => {
      let aVal = a[sortColumn];
      let bVal = b[sortColumn];

      if (sortColumn === 'date' || sortColumn === 'sync_time') {
        if (!aVal) return sortDirection === 'asc' ? 1 : -1;
        if (!bVal) return sortDirection === 'asc' ? -1 : 1;
        return sortDirection === 'asc'
          ? new Date(aVal).getTime() - new Date(bVal).getTime()
          : new Date(bVal).getTime() - new Date(aVal).getTime();
      }

      if (sortColumn === 'value') {
        const numA = parseFloat(aVal);
        const numB = parseFloat(bVal);
        if (!isNaN(numA) && !isNaN(numB)) {
          return sortDirection === 'asc' ? numA - numB : numB - numA;
        }
      }

      const strA = String(aVal || '').toLowerCase();
      const strB = String(bVal || '').toLowerCase();
      if (strA < strB) return sortDirection === 'asc' ? -1 : 1;
      if (strA > strB) return sortDirection === 'asc' ? 1 : -1;
      return 0;
    });
  }, [details?.recent_data, sortColumn, sortDirection]);

  const handleSync = async () => {
    if (!currentPatient || !id) return;
    setSyncing(true);
    try {
      await integrationService.syncIntegration(id, currentPatient.id);
      toast.success(t('integrations.toast_sync_completed'));
      await loadDetails();
    } catch (error) {
      console.error("Sync failed", error);
      toast.error(t('integrations.toast_sync_failed'));
    } finally {
      setSyncing(false);
    }
  };

  const handleToggleDebug = async () => {
    if (!currentPatient || !id) return;
    try {
      const res = await integrationService.toggleDebugMode(id, currentPatient.id);
      toast.success(res.message);
      await loadDetails();
    } catch (error) {
      console.error("Toggle debug failed", error);
      toast.error(t('integrations.toast_debug_failed'));
    }
  };

  const handleResume = async () => {
    if (!currentPatient || !id) return;
    setResuming(true);
    setLifecycleError(null);
    try {
      await integrationService.resumeIntegration(id, currentPatient.id);
      toast.success(t('integrationCatalog.list.resumed', 'Integration resumed.'));
      await loadDetails();
    } catch (error) {
      const info = errorDetailOf(error);
      const message =
        info.code || info.reasonKey
          ? reasonMessage(info.reasonKey ?? info.code, t)
          : info.message ||
              t('integrationCatalog.list.toggleError', 'Could not update the integration.');
      const code = info.code ?? '';
      if (code === 'consent_required' && details?.domain) {
        setLifecycleError({
          message,
          action: {
            label: t('integrationCatalog.list.reviewPermissions', 'Review permissions'),
            onAction: () =>
              navigate('/settings/integrations', {
                state: {
                  openPermissions: {
                    domain: details.domain,
                    instanceId: id,
                    missingCapabilities: info.missingCapabilities ?? [],
                  },
                },
              }),
          },
        });
      } else if (
        code === 'integration_revoked' ||
        code === 'incompatible' ||
        code === 'catalog_entry_mismatch' ||
        code === 'catalog_unavailable'
      ) {
        setLifecycleError({
          message,
          action: {
            label: t('integrationCatalog.list.backToIntegrations', 'Go to integrations'),
            onAction: () => navigate('/settings/integrations'),
          },
        });
      } else {
        setLifecycleError({
          message,
          action: {
            label: t('integrationCatalog.catalog.retry', 'Try again'),
            onAction: () => {
              void handleResume();
            },
          },
        });
      }
    } finally {
      setResuming(false);
    }
  };

  const handleCustomAction = async (action: CustomAction) => {
    if (!currentPatient || !id) return;
    // Interactive actions open a dedicated modal instead of firing blind.
    if (action.modal === 'patient_picker') {
      setShowPatientPicker(true);
      return;
    }
    try {
      toast.info(t('integrations.action_executing', { action: action.label }));
      const response = await integrationService.executeAction(id, currentPatient.id, action.id);
      toast.success(response.message || t('integrations.toast_action_ok'));
      // If the action returned structured display blocks, show them in the
      // result modal. Otherwise the toast above is enough (backwards compat).
      if (response.results && Array.isArray(response.results) && response.results.length > 0) {
        setActionResult({ result: response, label: action.label });
      }
      await loadDetails();
    } catch (error: any) {
      toast.error(error.response?.data?.detail || t('integrations.toast_action_failed'));
    }
  };

  if (!currentPatient) {
    return <NoPatientState icon={Server} contextKey="integration_detail" />;
  }

  if (loading) {
    return (
      <div className="w-full min-w-0 max-w-6xl mx-auto pb-20">
        <IntegrationBackButton
          onBack={() => navigate('/settings/integrations')}
          label={t('integrations.back_to_integrations')}
        />
        <LoadingState variant="section" />
      </div>
    );
  }

  if (!details) {
    return (
      <div className="w-full min-w-0 max-w-6xl mx-auto pb-20">
        <IntegrationBackButton
          onBack={() => navigate('/settings/integrations')}
          label={t('integrations.back_to_integrations')}
        />
        <div className="min-w-0 break-words">{t('integrations.detail_not_found')}</div>
      </div>
    );
  }

  const isConnected = details.status === 'active' || details.status === 'ACTIVE';
  const isError = details.status === 'error' || details.status === 'ERROR';
  const isPaused = details.status === 'PAUSED' || details.status === 'paused';

  const manifest = available.find(a => a.domain === details.domain);

  const renderDirectionBadge = (direction?: string) => {
    if (!direction) return null;
    const map: Record<string, { icon: any; label: string; cls: string }> = {
      both: { icon: ArrowUpDown, label: t('integrations.direction_both'), cls: 'text-purple-600 bg-purple-50 dark:bg-purple-900/30 dark:text-purple-400' },
      pull_only: { icon: ArrowDown, label: t('integrations.direction_pull_only'), cls: 'text-blue-600 bg-blue-50 dark:bg-blue-900/30 dark:text-blue-400' },
      push_only: { icon: ArrowUp, label: t('integrations.direction_push_only'), cls: 'text-emerald-700 bg-emerald-50 dark:bg-emerald-900/30 dark:text-emerald-400' },
      none: { icon: Ban, label: t('integrations.direction_none'), cls: 'text-muted-fg bg-gray-100 dark:bg-gray-800' },
    };
    const cfg = map[direction];
    if (!cfg) return null;
    const Icon = cfg.icon;
    return (
      <span className={`flex items-center text-xs font-bold px-2 py-0.5 rounded-full`}>
        <Icon className="w-3 h-3 mr-1" /> {cfg.label}
      </span>
    );
  };

  const tabItems = [
    { value: 'overview', label: t('common.overview') },
    { value: 'examinations', label: t('common.examinations') },
    { value: 'biomarkers', label: t('common.biomarkers') },
    { value: 'data', label: t('integrations.tab_raw_data') },
    ...(notificationsVisible
      ? [{ value: 'notifications', label: t('common.notifications') }]
      : []),
    { value: 'settings', label: t('common.settings') },
  ];

  const dataColumns = [
    {
      id: 'date',
      header: t('integrations.col_recorded_time'),
      sortable: true,
      headerClassName: '[&>button]:min-h-6 [&>button]:min-w-6',
      cell: (item: any) => (
        <span className="whitespace-nowrap text-xs text-muted-fg dark:text-dark-muted">
          {new Date(item.date).toLocaleString(undefined, {
            month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
          })}
        </span>
      ),
    },
    {
      id: 'sync_time',
      header: t('integrations.col_synced_time'),
      sortable: true,
      headerClassName: '[&>button]:min-h-6 [&>button]:min-w-6',
      cell: (item: any) => (
        <span className="whitespace-nowrap text-xs italic text-muted-fg dark:text-dark-muted">
          {item.sync_time ? new Date(item.sync_time).toLocaleString(undefined, {
            month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
          }) : t('integrations.unknown')}
        </span>
      ),
    },
    {
      id: 'metric',
      header: t('integrations.col_metric'),
      sortable: true,
      headerClassName: '[&>button]:min-h-6 [&>button]:min-w-6',
      cell: (item: any) => (
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {item.biomarker_id ? (
            <Link to={`/biomarkers/details/${item.biomarker_id}`} className="break-words text-blue-600 hover:text-blue-800 dark:text-blue-400 dark:hover:text-blue-300 hover:underline transition-colors">
              {item.metric}
            </Link>
          ) : (
            <span className="break-words">{item.metric}</span>
          )}
          {item.examination_id && (
            <Link
              to={`/examinations/${item.examination_id}`}
              title={t('integrations.view_source_examination')}
              className="flex min-h-6 min-w-6 items-center justify-center rounded-md bg-indigo-50 p-1 text-indigo-600 transition-colors hover:bg-indigo-100 dark:bg-indigo-900/30 dark:text-indigo-400 dark:hover:bg-indigo-900/50"
            >
              <FileText className="w-3 h-3" />
            </Link>
          )}
        </div>
      ),
    },
    {
      id: 'value',
      header: t('integrations.col_value'),
      sortable: true,
      headerClassName: '[&>button]:min-h-6 [&>button]:min-w-6',
      cell: (item: any) => (
        <span className="whitespace-nowrap text-sm text-gray-900 dark:text-dark-text">
          <span className="font-black text-blue-600 dark:text-blue-400">{item.value}</span>
          <span className="ml-1 text-xs font-bold text-muted-fg dark:text-dark-muted">{item.unit}</span>
        </span>
      ),
    },
  ];

  const recentDataMobileCard = (item: any) => (
    <div className="min-w-0 space-y-1.5 text-xs">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {item.biomarker_id ? (
          <Link to={`/biomarkers/details/${item.biomarker_id}`} className="break-words text-sm font-bold text-blue-600 hover:underline dark:text-blue-400">
            {item.metric}
          </Link>
        ) : (
          <span className="break-words text-sm font-bold">{item.metric}</span>
        )}
        {item.examination_id && (
          <Link
            to={`/examinations/${item.examination_id}`}
            title={t('integrations.view_source_examination')}
            className="flex min-h-6 min-w-6 items-center justify-center rounded-md bg-indigo-50 p-1 text-indigo-600 transition-colors hover:bg-indigo-100 dark:bg-indigo-900/30 dark:text-indigo-400 dark:hover:bg-indigo-900/50"
          >
            <FileText className="w-3 h-3" />
          </Link>
        )}
      </div>
      <p className="min-w-0 break-words">
        <span className="font-black text-blue-600 dark:text-blue-400">{item.value}</span>
        <span className="ml-1 font-bold text-muted-fg dark:text-dark-muted">{item.unit}</span>
      </p>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-fg dark:text-dark-muted">
        <span>{t('integrations.col_recorded_time')}: {new Date(item.date).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</span>
        <span>{t('integrations.col_synced_time')}: {item.sync_time ? new Date(item.sync_time).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : t('integrations.unknown')}</span>
      </div>
    </div>
  );

  return (
    <div className="w-full min-w-0 max-w-6xl mx-auto pb-20">
      <IntegrationBackButton
        onBack={() => navigate('/settings/integrations')}
        label={t('integrations.back_to_integrations')}
      />

      {/* Instance identity through the kit card (plan 33 Phase D): name/
          version/origin/tier/capabilities are the kit's; connection state,
          sync direction, categories and the page actions stay app content in
          the card's detail/action slots. */}
      {lifecycleError && (
        <div
          role="alert"
          aria-live="assertive"
          data-testid="detail-lifecycle-error"
          className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300"
        >
          <span>{lifecycleError.message}</span>
          {lifecycleError.action && (
            <button
              type="button"
              onClick={lifecycleError.action.onAction}
              data-testid="detail-lifecycle-action"
              className="text-xs font-semibold underline"
            >
              {lifecycleError.action.label}
            </button>
          )}
        </div>
      )}

      <div className="mb-6 min-w-0 max-w-full">
      <IntegrationCard
        className="min-w-0 max-w-full"
        extension={detailExtension(details, manifest)}
        icon={Layers}
        renderActions={() => (
          <div className="flex min-w-0 max-w-full flex-wrap gap-2 sm:gap-3">
            {isPaused && (
              <button
                onClick={() => void handleResume()}
                disabled={resuming}
                data-testid="detail-resume-button"
                className="flex max-w-full items-center rounded-xl bg-emerald-50 px-3 py-2 text-sm font-bold text-emerald-700 transition-colors hover:bg-emerald-100 disabled:opacity-50 sm:px-4 dark:bg-emerald-900/20 dark:text-emerald-300"
              >
                <Play className="mr-2 h-4 w-4 shrink-0" aria-hidden />
                <span className="break-words">
                {resuming
                  ? t('integrationCatalog.list.resuming', 'Resuming…')
                  : t('integrationCatalog.list.resumeAction', 'Resume integration')}
                </span>
              </button>
            )}
            <button
              onClick={handleToggleDebug}
              className={`flex max-w-full items-center px-3 py-2 sm:px-4 rounded-xl font-bold text-sm transition-colors border ${
                details?.is_debug_enabled
                  ? 'bg-yellow-50 text-yellow-700 border-yellow-200 hover:bg-yellow-100 dark:bg-yellow-900/20 dark:text-yellow-400 dark:border-yellow-800'
                  : 'bg-white text-gray-700 border-gray-200 hover:bg-gray-50 dark:bg-dark-surface dark:text-dark-text dark:border-dark-border dark:hover:bg-dark-bg'
              }`}
            >
              <Bug className="w-4 h-4 mr-2 shrink-0" aria-hidden />
              {details?.is_debug_enabled ? t('integrations.debug_on', 'Debug ON') : t('integrations.debug_off', 'Debug OFF')}
            </button>
            <button
              onClick={() => setShowDocs(true)}
              className="flex max-w-full items-center px-3 py-2 sm:px-4 bg-gray-50 text-gray-700 dark:bg-dark-bg dark:text-dark-text rounded-xl font-bold text-sm hover:bg-gray-100 dark:hover:bg-dark-surface transition-colors border border-gray-200 dark:border-dark-border"
            >
              <FileText className="w-4 h-4 mr-2 shrink-0" aria-hidden />
              <span className="break-words">{t('integrations.docs.title')}</span>
            </button>
            <button
              onClick={handleSync}
              disabled={syncing || (!isConnected && !isError)}
              className="flex max-w-full items-center px-3 py-2 sm:px-4 bg-blue-50 text-blue-600 rounded-xl font-bold text-sm hover:bg-blue-100 transition-colors disabled:opacity-50"
            >
              <RefreshCw className={`w-4 h-4 mr-2 shrink-0 ${syncing ? 'animate-spin' : ''}`} aria-hidden />
              <span className="break-words">{isError ? t('integrations.retry_sync') : t('integrations.sync_now')}</span>
            </button>
          </div>
        )}
      >
        <div className="flex min-w-0 max-w-full items-center flex-wrap gap-2">
          {manifest?.categories?.map((cat: string) => (
            <span key={cat} className="inline-block px-2 py-0.5 text-[10px] font-semibold tracking-wide text-indigo-600 bg-indigo-50 dark:bg-indigo-900/30 dark:text-indigo-400 rounded-sm border border-indigo-100 dark:border-indigo-800">
              {cat}
            </span>
          ))}
          {isPaused ? (
            <span
              data-testid="detail-paused-badge"
              className="flex items-center text-xs font-bold text-amber-700 bg-amber-50 dark:bg-amber-900/30 dark:text-amber-300 px-2 py-0.5 rounded-full"
            >
              <PauseCircle className="w-3 h-3 mr-1" aria-hidden /> {t('integrationCatalog.status.paused', 'Paused')}
            </span>
          ) : isConnected ? (
            <span className="flex items-center text-xs font-bold text-emerald-700 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-900/30 px-2 py-0.5 rounded-full">
              <CheckCircle className="w-3 h-3 mr-1" aria-hidden /> {t('integrations.list.statusOk')}
            </span>
          ) : isError ? (
            <span className="flex items-center text-xs font-bold text-red-700 dark:text-red-400 bg-red-50 dark:bg-red-900/30 px-2 py-0.5 rounded-full">
              <XCircle className="w-3 h-3 mr-1" aria-hidden /> {t('integrations.status_error')}
            </span>
          ) : (
            <span className="flex items-center text-xs font-bold text-muted-fg bg-gray-100 dark:bg-gray-800 px-2 py-0.5 rounded-full">
              <Settings className="w-3 h-3 mr-1" aria-hidden /> {t('integrations.status_pending')}
            </span>
          )}
          {(details.sync_status?.conditions ?? []).includes('needs-config') && (
            <span className="flex items-center text-xs font-bold text-amber-700 bg-amber-50 dark:bg-amber-900/30 dark:text-amber-400 px-2 py-0.5 rounded-full">
              {t('integrations.list.needsConfig')}
            </span>
          )}
          {renderDirectionBadge(details.sync_direction)}
          {details.last_synced_at && (
            <span className="text-xs text-muted-fg font-medium flex items-center ml-1">
              <Clock className="w-3 h-3 mr-1" aria-hidden /> {t('integrations.list.lastSynced')}: {formatTimestamp(new Date(details.last_synced_at))}
            </span>
          )}
        </div>
      </IntegrationCard>
      </div>

      <Tabs
        items={tabItems}
        value={activeTab}
        onValueChange={handleTabChange}
        ariaLabel={t('a11y.integration_tabs')}
        idBase="integration-detail-tabs"
        className="mb-8 min-w-0 max-w-full max-sm:[&_[role=tablist]]:flex-wrap max-sm:[&_[role=tablist]]:overflow-x-visible"
      >

      {activeTab === 'overview' && (
        <>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 sm:gap-6 lg:gap-8 min-w-0">
          {isPaused && (
            <div className="lg:col-span-2 bg-amber-50 dark:bg-amber-900/20 rounded-4xl p-4 sm:p-6 lg:p-8 border border-amber-200 dark:border-amber-800 shadow-xs">
              <div className="flex flex-wrap items-center justify-between gap-4">
                <div className="flex items-center gap-3">
                  <PauseCircle className="h-6 w-6 text-amber-700 dark:text-amber-400" aria-hidden />
                  <div>
                    <h3 className="text-lg font-bold text-gray-900 dark:text-dark-text">
                      {t('integrationCatalog.list.pausedTitle', 'This integration is paused')}
                    </h3>
                    <p className="text-sm text-gray-600 dark:text-dark-muted">
                      {t(
                        'integrationCatalog.list.pausedHint',
                        'Paused integrations stop syncing. Existing records stay in place.',
                      )}
                    </p>
                  </div>
                </div>
                <button
                  onClick={() => void handleResume()}
                  disabled={resuming}
                  className="inline-flex items-center rounded-xl bg-emerald-700 px-5 py-2.5 text-sm font-bold text-white transition-colors hover:bg-emerald-700 disabled:opacity-50"
                >
                  <Play className="mr-2 h-4 w-4" aria-hidden />
                  {resuming
                    ? t('integrationCatalog.list.resuming', 'Resuming…')
                    : t('integrationCatalog.list.resumeAction', 'Resume integration')}
                </button>
              </div>
            </div>
          )}
          {details.domain === 'health_assistant_bridge' && (
            <BridgeConnectCard
              instanceId={details.id}
              patientId={currentPatient?.id}
              hasApiSecret={Boolean(details.user_config?.api_secret)}
              connectUrl={details.user_config?.connect_url as string | undefined}
            />
          )}
          {details.status === 'PENDING' && (
            <div className="lg:col-span-2 bg-blue-50 dark:bg-blue-900/20 rounded-4xl p-4 sm:p-6 lg:p-8 border border-blue-200 dark:border-blue-800 shadow-xs">
              <div className="flex items-center justify-between flex-wrap gap-4">
                <div className="flex items-center">
                  <Cloud className="w-6 h-6 mr-3 text-blue-600" />
                  <div>
                    <h3 className="text-lg font-bold text-gray-900 dark:text-dark-text">{t('integrations.auth_required')}</h3>
                    <p className="text-sm text-gray-600 dark:text-dark-muted">
                      {t('integrations.auth_required_desc')}
                    </p>
                  </div>
                </div>
                <button
                  onClick={handleAuthorize}
                  className="inline-flex items-center px-5 py-2.5 border border-transparent rounded-xl shadow-xs text-sm font-bold text-white bg-blue-600 hover:bg-blue-700 active:scale-95 transition-all"
                >{t('integrations.authorize')}</button>
              </div>
            </div>
          )}
          {details.custom_actions && details.custom_actions.length > 0 && (
            <div className="min-w-0 bg-white dark:bg-dark-surface rounded-4xl p-4 sm:p-6 lg:p-8 border border-gray-100 dark:border-dark-border shadow-xs">
              <h3 className="flex items-center text-lg font-bold text-gray-900 dark:text-dark-text mb-6">
                <Zap className="w-5 h-5 mr-2 text-yellow-700 dark:text-yellow-400" />{t('integrations.actions')}</h3>
              <div className="flex flex-wrap gap-3">
                {details.custom_actions.map((action: CustomAction) => (
                  <button
                    key={action.id}
                    onClick={() => handleCustomAction(action)}
                    className={`inline-flex items-center px-4 py-2 border rounded-xl shadow-xs text-sm font-medium focus:outline-hidden ${
                      action.style === 'danger' ? 'border-transparent text-red-700 bg-red-100 hover:bg-red-200' :
                      action.style === 'warning' ? 'border-transparent text-yellow-800 bg-yellow-100 hover:bg-yellow-200' :
                      action.style === 'primary' ? 'border-transparent text-white bg-blue-600 hover:bg-blue-700' :
                      'border-gray-300 text-gray-700 bg-white hover:bg-gray-50 dark:bg-dark-bg dark:text-dark-text dark:border-dark-border dark:hover:bg-dark-surface'
                    }`}
                  >
                    {action.label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {details.push_status && (
            <div className="min-w-0 bg-white dark:bg-dark-surface rounded-4xl p-4 sm:p-6 lg:p-8 border border-gray-100 dark:border-dark-border shadow-xs">
              <h3 className="flex items-center text-lg font-bold text-gray-900 dark:text-dark-text mb-6">
                <Upload className="w-5 h-5 mr-2 text-emerald-700 dark:text-emerald-400" /> {t('integrations.last_push')}
              </h3>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 mb-4">
                {[
                  { label: t('integrations.pushed'), value: details.push_status.pushed, color: 'text-emerald-700 dark:text-emerald-400' },
                  { label: t('integrations.created'), value: details.push_status.created, color: 'text-blue-600' },
                  { label: t('integrations.updated'), value: details.push_status.updated, color: 'text-indigo-600' },
                  { label: t('integrations.skipped_412'), value: details.push_status.skipped, color: 'text-muted-fg' },
                ].map((stat) => (
                  <div key={stat.label} className="bg-gray-50 dark:bg-dark-bg rounded-xl p-4 border border-gray-100 dark:border-dark-border text-center">
                    <div className={`text-2xl font-black ${stat.color}`}>{stat.value ?? 0}</div>
                    <div className="text-[10px] font-bold text-muted-fg uppercase tracking-wider mt-1">{stat.label}</div>
                  </div>
                ))}
              </div>
              <div className="flex items-center justify-between flex-wrap gap-2 text-xs">
                <span className={`inline-flex items-center px-2 py-0.5 rounded-full font-bold ${details.push_status.errors > 0 ? 'text-red-700 dark:text-red-400 bg-red-50 dark:bg-red-900/30' : 'text-emerald-700 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-900/30'}`}>
                  {details.push_status.errors > 0
                    ? t('integrations.errors_count', { count: details.push_status.errors })
                    : t('integrations.no_errors')}
                </span>
                {details.push_status.at && (
                  <span className="text-muted-fg font-medium flex items-center">
                    <Clock className="w-3 h-3 mr-1" /> {formatTimestamp(new Date(details.push_status.at))}
                  </span>
                )}
              </div>
            </div>
          )}
          
          <div className="min-w-0 bg-white dark:bg-dark-surface rounded-4xl p-4 sm:p-6 lg:p-8 border border-gray-100 dark:border-dark-border shadow-xs flex flex-col">
            <h3 className="flex items-center text-lg font-bold text-gray-900 dark:text-dark-text mb-6">
               <Activity className="w-5 h-5 mr-2 text-muted-fg" /> {t('integrations.sync_history')}
            </h3>
            <div className="space-y-4 pr-2 min-w-0 break-words">
              {details.sync_history && details.sync_history.length > 0 ? (
                details.sync_history.map((log: any) => (
                  <div key={log.id} className="flex flex-col p-4 bg-gray-50 dark:bg-dark-bg rounded-xl border border-gray-100 dark:border-dark-border">
                    <div className="flex items-center justify-between mb-2">
                      <span className="text-[10px] font-black text-muted-fg uppercase tracking-widest">
                        {formatTimestamp(new Date(log.started_at))}
                      </span>
                      {log.status === 'success' ? (
                        <span className="flex items-center text-[10px] font-bold text-emerald-700 dark:text-emerald-400">
                          <CheckCircle className="w-3 h-3 mr-1" /> {t('integrations.sync_success')}
                        </span>
                      ) : (
                        <span className="flex items-center text-[10px] font-bold text-red-700 dark:text-red-400">
                          <XCircle className="w-3 h-3 mr-1" /> {t('integrations.sync_failed')}
                        </span>
                      )}
                    </div>
                    <div className="flex items-baseline space-x-1">
                      <span className="text-lg font-black text-gray-700 dark:text-dark-text">{log.records_synced}</span>
                      <span className="text-[10px] font-bold text-muted-fg uppercase">{t('integrations.records')}</span>
                    </div>
                    {log.error_message && (
                      <p className="mt-2 text-xs text-red-700 dark:text-red-400 font-medium">{log.error_message}</p>
                    )}
                  </div>
                ))
              ) : (
                <p className="text-sm text-muted-fg italic text-center py-4">{t('integrations.no_sync_history')}</p>
              )}
            </div>
          </div>
        </div>
        {id && (
          <div className="mt-8">
            <IntegrationDiagnostics
              integrationId={id}
              patientId={currentPatient.id}
              onSyncNow={isPaused ? undefined : handleSync}
              syncing={syncing}
            />
          </div>
        )}
        </>
      )}

      {activeTab === 'examinations' && (
        <div className="min-w-0 bg-white dark:bg-dark-surface rounded-4xl p-4 sm:p-6 lg:p-8 border border-gray-100 dark:border-dark-border shadow-xs">
          <h3 className="flex items-center text-lg font-bold text-gray-900 dark:text-dark-text mb-6">
            <FileText className="w-5 h-5 mr-2 text-indigo-600" /> {t('integrations.synced_reports')}
          </h3>
          {details.synced_examinations && details.synced_examinations.length > 0 ? (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 sm:gap-6 min-w-0">
                {details.synced_examinations.map((exam: any) => (
                  <div key={exam.id} className="min-w-0">
                    <ExaminationCard 
                      examination={exam} 
                      showOpenButton={false}
                      onClick={() => navigate(`/examinations/${exam.id}`)}
                      className="hover:border-indigo-300 dark:hover:border-indigo-700 transition-colors"
                    />
                  </div>
                ))}
            </div>
          ) : (
             <div className="text-center py-12 bg-gray-50 dark:bg-dark-bg rounded-2xl border border-dashed border-gray-200 dark:border-dark-border">
                <FileText className="w-8 h-8 mx-auto text-muted-fg mb-3" />
                <p className="text-sm font-medium text-muted-fg">{t('integrations.no_examinations')}</p>
             </div>
          )}
        </div>
      )}

      {activeTab === 'biomarkers' && (
        <div className="min-w-0 bg-white dark:bg-dark-surface rounded-4xl p-4 sm:p-6 lg:p-8 border border-gray-100 dark:border-dark-border shadow-xs">
          <h3 className="flex items-center text-lg font-bold text-gray-900 dark:text-dark-text mb-6">
            <Database className="w-5 h-5 mr-2 text-blue-600" /> {t('integrations.exposed_dictionary')}
          </h3>
          {details.exposed_items && details.exposed_items.length > 0 ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 min-w-0">
              {details.exposed_items.map((item: any) => (
                <Link 
                  to={`/biomarkers/details/${item.id}`} 
                  key={item.id}
                  className="flex min-w-0 flex-col p-4 bg-gray-50 dark:bg-dark-bg rounded-2xl border border-gray-100 dark:border-dark-border hover:border-blue-200 dark:hover:border-blue-900 transition-all group"
                >
                  <span className="break-words text-sm font-bold text-gray-900 dark:text-dark-text group-hover:text-blue-600">{item.name}</span>
                  <div className="flex flex-wrap items-center justify-between gap-2 mt-2">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <span className="text-[10px] uppercase font-black text-muted-fg bg-white dark:bg-dark-surface px-2 py-0.5 rounded-sm border border-gray-100 dark:border-dark-border">{item.category}</span>
                      {details.synced_examinations && details.synced_examinations.length > 0 && (
                         <span className="text-[10px] uppercase font-bold text-indigo-600 dark:text-indigo-400 bg-indigo-50 dark:bg-indigo-900/30 px-1.5 py-0.5 rounded-sm flex items-center">
                           <FileText className="w-2.5 h-2.5 mr-1" />
                           {t('integrations.report_sourced')}
                         </span>
                      )}
                    </div>
                    {item.last_seen && (
                      <span className="text-[10px] text-muted-fg font-medium">Seen: {new Date(item.last_seen).toLocaleDateString(uiLocale())}</span>
                    )}
                  </div>
                </Link>
              ))}
            </div>
          ) : (
            <div className="text-center py-12 bg-gray-50 dark:bg-dark-bg rounded-2xl border border-dashed border-gray-200 dark:border-dark-border">
              <Database className="w-8 h-8 mx-auto text-muted-fg mb-3" />
              <p className="text-sm font-medium text-muted-fg">{t('integrations.no_biomarker_dictionary')}</p>
            </div>
          )}
        </div>
      )}

      {activeTab === 'data' && (
        <div className="min-w-0 bg-white dark:bg-dark-surface rounded-4xl p-4 sm:p-6 lg:p-8 border border-gray-100 dark:border-dark-border shadow-xs">
          <h3 className="flex items-center text-lg font-bold text-gray-900 dark:text-dark-text mb-6">
            <Activity className="w-5 h-5 mr-2 text-green-700 dark:text-green-400" /> {t('integrations.recent_raw_measurements')}
          </h3>
          <div className="min-w-0 max-w-full">
            <DataTable<any>
              columns={dataColumns}
              rows={sortedData}
              rowKey={(item) => String(item.id)}
              density="compact"
              stickyHeader
              mobileBreakpoint="md"
              sort={{ columnId: sortColumn, direction: sortDirection }}
              onSortChange={(next) => {
                if (!next) {
                  setSortColumn('date');
                  setSortDirection('desc');
                  return;
                }
                setSortColumn(next.columnId as SortColumn);
                setSortDirection(next.direction);
              }}
              labels={{ region: t('a11y.integration_data_table'), retry: t('common.retry') }}
              mobileCard={recentDataMobileCard}
              emptyNode={
                <div className="text-center py-12 bg-gray-50 dark:bg-dark-bg rounded-2xl border border-dashed border-gray-200 dark:border-dark-border">
                  <Activity className="w-8 h-8 mx-auto text-muted-fg mb-3" />
                  <p className="text-sm font-medium text-muted-fg">{t('integrations.no_recent_raw_data')}</p>
                </div>
              }
            />
          </div>
        </div>
      )}

      {activeTab === 'notifications' && notifKinds && notifKinds.length > 0 && (
        <div className="bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border p-6">
          <h3 className="text-base font-bold text-gray-900 dark:text-dark-text mb-1">
            {t('integrations.notification_types')}
          </h3>
          <p className="text-sm text-muted-fg dark:text-dark-muted mb-5">
            {t('integrations.notification_types_desc')}
          </p>
          <div className="space-y-3">
            {notifKinds.map((k) => (
              <div
                key={k.kind_id}
                className="flex items-start justify-between gap-4 p-4 border border-gray-100 dark:border-dark-border rounded-xl"
              >
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-bold text-gray-900 dark:text-dark-text">{k.label}</p>
                </div>
                <button
                  onClick={() => handleToggleNotifKind(k)}
                  disabled={notifBusy === k.kind_id || !k.mutable}
                  className={`relative inline-flex h-5 w-9 shrink-0 rounded-full transition-colors mt-1 disabled:opacity-50 ${
                    k.enabled ? 'bg-blue-600' : 'bg-gray-300 dark:bg-dark-border'
                  }`}
                  title={
                    k.mutable
                      ? k.enabled
                        ? t('integrations.click_to_disable')
                        : t('integrations.click_to_enable')
                      : t('integrations.cannot_be_disabled')
                  }
                >
                  <span
                    className={`inline-block h-4 w-4 bg-white rounded-full shadow transform transition-transform mt-0.5 ${
                      k.enabled ? 'translate-x-4' : 'translate-x-0.5'
                    }`}
                  />
                </button>
              </div>
            ))}
          </div>
          <p className="text-xs text-muted-fg dark:text-dark-muted mt-5 leading-relaxed">
            {t('integrations.notifications_hint_before')}
            <button onClick={() => navigate('/notifications/settings')} className="text-blue-600 dark:text-blue-400 hover:underline">
              {t('notifications.settings_link')}
            </button>
            {t('integrations.notifications_hint_after')}
          </p>
        </div>
      )}

      {activeTab === 'settings' && (
        <div className="space-y-8 min-w-0">
          <div className="min-w-0 bg-white dark:bg-dark-surface rounded-4xl p-4 sm:p-6 lg:p-8 border border-gray-100 dark:border-dark-border shadow-xs">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-6">
              <h3 className="flex min-w-0 items-center text-lg font-bold text-gray-900 dark:text-dark-text">
                <Settings className="w-5 h-5 mr-2 shrink-0 text-muted-fg" /> <span className="break-words">{t('integrations.configuration')}</span>
              </h3>
              <button
                onClick={() => setIsEditingConfig(true)}
                className="flex min-h-6 items-center space-x-2 px-3 py-1.5 text-xs font-bold text-gray-600 dark:text-dark-muted hover:text-blue-600 dark:hover:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-900/20 rounded-lg transition-colors border border-gray-200 dark:border-dark-border hover:border-blue-200 dark:hover:border-blue-800"
              >
                <Edit2 className="w-3 h-3" />
                <span>{t('integrations.edit_configuration')}</span>
              </button>
            </div>
            {details.user_config ? (
              <pre className="min-w-0 max-w-full whitespace-pre-wrap break-all bg-gray-50 dark:bg-dark-bg p-4 rounded-xl text-xs text-gray-600 dark:text-dark-muted border border-gray-100 dark:border-dark-border">
                {JSON.stringify(details.user_config, null, 2)}
              </pre>
            ) : (
              <p className="text-sm text-muted-fg">{t('integrations.no_configuration')}</p>
            )}
          </div>
          
          {details.is_debug_enabled && (
            <DebugConsole integrationId={id!} patientId={currentPatient!.id} />
          )}

          <div className="min-w-0 bg-white dark:bg-dark-surface rounded-4xl p-4 sm:p-6 lg:p-8 border border-red-200 dark:border-red-900/30 shadow-xs">
            <h3 className="flex items-center text-lg font-bold text-red-700 dark:text-red-400 mb-6">
              {t('integrations.danger_zone')}
            </h3>
            <p className="text-sm text-muted-fg dark:text-dark-muted mb-4">
              {t('integrations.remove_warning')}
            </p>
            <button 
              onClick={() => setShowRemove(true)}
              className="flex items-center px-4 py-2 bg-red-50 text-red-700 rounded-xl font-bold text-sm hover:bg-red-100 transition-colors"
            >
              <Trash2 className="w-4 h-4 mr-2" />
              {t('integrations.remove_integration')}
            </button>
          </div>
        </div>
      )}
      </Tabs>

      {isEditingConfig && details?.domain && (
        <ConfigFlowModal
          domain={details.domain}
          integrationId={id}
          initialData={details.user_config || {}}
          onClose={() => setIsEditingConfig(false)}
          onSuccess={() => {
            setIsEditingConfig(false);
            loadDetails();
          }}
          onConsentRequired={(missing) => {
            if (!id) return;
            const domain = details.domain;
            setIsEditingConfig(false);
            navigate('/settings/integrations', {
              state: {
                openPermissions: {
                  domain,
                  instanceId: id,
                  missingCapabilities: missing,
                },
              },
            });
          }}
        />
      )}

      {showDocs && details?.domain && (
        <IntegrationDocsDialog
          domain={details.domain}
          onClose={() => setShowDocs(false)}
        />
      )}

      {actionResult && (
        <ActionResultDialog
          open
          onOpenChange={(open) => {
            if (!open) setActionResult(null);
          }}
          status="ready"
          labels={{
            title: actionResult.label
              ? `${actionResult.label} — ${t('integrations.result.title', 'Result')}`
              : t('integrations.result.title', 'Result'),
            closeLabel: t('integrations.result.close', 'Done'),
          }}
          renderChrome={() => <ActionResultBlocks result={actionResult.result} />}
        />
      )}

      {showPatientPicker && id && currentPatient && (
        <PatientPickerModal
          integrationId={id}
          patientId={currentPatient.id}
          onClose={() => setShowPatientPicker(false)}
          onSelected={() => loadDetails()}
        />
      )}

      {showRemove && id && currentPatient && (
        <UninstallIntegrationDialog
          integrationId={id}
          patientId={currentPatient.id}
          name={details.instance_name || details.domain || id}
          onClose={() => {
            setShowRemove(false);
            if (removedOnDetail) navigate('/settings/integrations');
          }}
          onRemoved={() => setRemovedOnDetail(true)}
        />
      )}
    </div>
  );
};

export default IntegrationDetail;
