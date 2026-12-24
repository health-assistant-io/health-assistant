import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'react-toastify';
import {
  DatabaseZap,
  Download,
  GitBranch,
  HardDriveUpload,
  History,
  Package,
  Plus,
  RefreshCw,
  Ban,
  Search,
} from 'lucide-react';
import { Badge, Button, EmptyState, PanelModal, ScrollRegion } from '@neuronection/assistant-ui';
import { ErrorBanner } from '@neuronection/assistant-ui';
import { PageHeader } from '../../components/ui/PageHeader';
import { LoadingState } from '../../components/ui/LoadingState';
import { AddSourceWizard } from '../../components/admin/seed/AddSourceWizard';
import { PlanPreviewModal } from '../../components/admin/seed/PlanPreviewModal';
import { RunsModal } from '../../components/admin/seed/RunsModal';
import { useAccessStore } from '../../store/slices/accessSlice';
import { useUIStore } from '../../store/slices/uiSlice';
import { downloadSeedsZip } from '../../services/seedService';
import {
  checkSeedSourceUpdates,
  installDefaultCatalog,
  listSeedSources,
  pinSeedSource,
  retireSeedSource,
  revokeSeedVersion,
  seedApiError,
  setSeedSourceEnabled,
  syncSeedSource,
  type SeedSource,
  type SeedSourceVersion,
  type SeedUpdateCheck,
} from '../../services/seedSourcesService';

import { formatTimestamp } from '../../lib/dateFormats';
import { seedErrorText } from '../../utils/seedErrors';
import { runModeLabel, runStatusLabel, versionStatusLabel } from '../../utils/seedStatus';
const KIND_ICON: Record<string, typeof Package> = {
  bundled: DatabaseZap,
  file: HardDriveUpload,
  git: GitBranch,
  registry: Package,
};

function shortDigest(digest: string | null | undefined): string {
  return digest ? `${digest.slice(0, 10)}…` : '—';
}

const RUN_TONE: Record<string, 'success' | 'warning' | 'danger' | 'secondary'> = {
  ok: 'success',
  partial: 'warning',
  failed: 'danger',
  conflicted: 'danger',
  running: 'secondary',
};

const VERSION_TONE: Record<string, 'success' | 'warning' | 'danger' | 'secondary'> = {
  approved: 'success',
  pending: 'warning',
  rejected: 'danger',
  revoked: 'secondary',
};

/** The seed source lane admin surface (ADR 0056): sources table + add-source
 * wizard + plan preview + per-source history. `scope` selects the surface
 * (`/admin/system/*` for the system lane, `/admin/tenant/*` for overlays) —
 * the server scopes rows per actor either way. */
export default function SeedSources({ scope }: { scope: 'system' | 'tenant' }) {
  const { t } = useTranslation();
  const can = useAccessStore((s) => s.can);
  const isSystemAdmin = useAccessStore((s) => s.roles.includes('SYSTEM_ADMIN'));
  const showConfirmation = useUIStore((s) => s.showConfirmation);

  const [sources, setSources] = useState<SeedSource[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{ code: string; message: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [planVersion, setPlanVersion] = useState<SeedSourceVersion | null>(null);
  const [planSourceId, setPlanSourceId] = useState<string | null>(null);
  const [runsSourceId, setRunsSourceId] = useState<string | null>(null);
  const [runsOpen, setRunsOpen] = useState(false);
  const [updateCheck, setUpdateCheck] = useState<SeedUpdateCheck | null>(null);
  const [updateSource, setUpdateSource] = useState<SeedSource | null>(null);
  const [updateLoading, setUpdateLoading] = useState(false);
  const [pinBusy, setPinBusy] = useState<string | null>(null);

  const canManage = can('seed_source:manage');
  const canApprove = can('seed_source:approve');

  const load = useCallback(async (): Promise<SeedSource[]> => {
    setLoading(true);
    setError(null);
    try {
      const rows = await listSeedSources();
      setSources(rows);
      return rows;
    } catch (err) {
      console.error('Failed to load seed sources', err);
      setError(
        seedApiError(err) ?? {
          code: 'LOAD_FAILED',
          message: t('seed_sources.load_failed', 'Failed to load the seed sources.'),
        },
      );
      return [];
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const runAction = async (
    key: string,
    action: () => Promise<unknown>,
    okMessage: string,
  ) => {
    setBusy(key);
    setError(null);
    try {
      await action();
      toast.success(okMessage);
      await load();
    } catch (err) {
      console.error(`seed action ${key} failed`, err);
      setError(
        seedApiError(err) ?? {
          code: 'ACTION_FAILED',
          message: t('seed_sources.action_failed', 'The action failed.'),
        },
      );
    } finally {
      setBusy(null);
    }
  };

  const confirmAction = (opts: {
    title: string;
    message: string;
    confirmLabel: string;
    onConfirm: () => void | Promise<void>;
  }) =>
    showConfirmation({
      title: opts.title,
      message: opts.message,
      confirmLabel: opts.confirmLabel,
      cancelLabel: t('common.cancel', 'Cancel'),
      confirmVariant: 'danger',
      onConfirm: opts.onConfirm,
    });

  const handleSync = (source: SeedSource) =>
    runAction(
      `sync:${source.id}`,
      () => syncSeedSource(source.id),
      t(
        'seed_sources.synced',
        'Sync finished — a new version is pending review.',
      ),
    );

  /** Fetch-free discovery: read the stored repo's tags + each candidate index. */
  const handleCheckUpdates = async (source: SeedSource) => {
    setUpdateSource(source);
    setUpdateCheck(null);
    setUpdateLoading(true);
    setError(null);
    try {
      setUpdateCheck(await checkSeedSourceUpdates(source.id));
    } catch (err) {
      console.error('Failed to check for seed updates', err);
      setError(
        seedApiError(err) ?? {
          code: 'CHECK_FAILED',
          message: t('seed_sources.check_failed', 'Failed to check for updates.'),
        },
      );
      setUpdateSource(null);
    } finally {
      setUpdateLoading(false);
    }
  };

  const handlePin = async (candidate: SeedUpdateCheck['candidates'][number]) => {
    if (!updateSource) return;
    setPinBusy(candidate.tag);
    setError(null);
    try {
      const result = await pinSeedSource(updateSource.id, {
        ref: candidate.tag,
        digest: candidate.digest,
        pack_id: candidate.pack_id,
      });
      toast.success(
        t(
          'seed_sources.pinned',
          'Version selected — the new digest lands as a pending version for review.',
        ),
      );
      setUpdateSource(null);
      setUpdateCheck(null);
      const rows = await load();
      const source = rows.find((row) => row.id === result.source.id);
      const pending =
        source?.versions.find(
          (item) => item.status === 'pending' && (!result.version || item.id === result.version.id),
        ) ??
        source?.versions.find((item) => item.status === 'pending') ??
        result.version;
      if (source && pending) {
        setPlanSourceId(source.id);
        setPlanVersion(pending);
      }
    } catch (err) {
      console.error('Failed to pin seed source', err);
      setError(
        seedApiError(err) ?? {
          code: 'PIN_FAILED',
          message: t('seed_sources.pin_failed', 'The pin was refused.'),
        },
      );
    } finally {
      setPinBusy(null);
    }
  };

  const handleToggle = (source: SeedSource) =>
    runAction(
      `toggle:${source.id}`,
      () => setSeedSourceEnabled(source.id, !source.enabled),
      source.enabled
        ? t('seed_sources.disabled_toast', 'Source disabled.')
        : t('seed_sources.enabled_toast', 'Source enabled.'),
    );

  const handleRetire = (source: SeedSource) =>
    confirmAction({
      title: t('seed_sources.retire_title', 'Retire this source?'),
      message: t(
        'seed_sources.retire_message',
        "This source will stop providing items. Items only this source provides are archived; patient records and other referenced rows are kept. You can't re-enable a retired source.",
      ),
      confirmLabel: t('seed_sources.retire', 'Retire'),
      onConfirm: () =>
        runAction(
          `retire:${source.id}`,
          () => retireSeedSource(source.id),
          t('seed_sources.retired_toast', 'Source retired — its items are retired where nothing else provides them.'),
        ),
    });

  const handleRevoke = (version: SeedSourceVersion) =>
    confirmAction({
      title: t('seed_sources.revoke_title', 'Revoke this version?'),
      message: t(
        'seed_sources.revoke_message',
        'The previous approved version re-applies and restores what this version retired.',
      ),
      confirmLabel: t('seed_sources.revoke', 'Revoke'),
      onConfirm: () =>
        runAction(
          `revoke:${version.id}`,
          () => revokeSeedVersion(version.id),
          t('seed_sources.revoked_toast', 'Version revoked — the previous approved version re-applied.'),
        ),
    });

  const handleDownload = () =>
    void runAction(
      'download',
      () => downloadSeedsZip(),
      t('seed_sources.export_started', 'Seed pack download started.'),
    );

  /** Preview the image-baked default first; the plan modal owns approve/apply. */
  const handleInstallDefault = async () => {
    setBusy('install-default');
    setError(null);
    try {
      const result = await installDefaultCatalog({ apply: false });
      if (result.status !== 'preview') return;
      setPlanSourceId(result.source.id);
      setPlanVersion(result.version);
      toast.success(
        t(
          'seed_sources.catalog.prepared',
          'Default catalog prepared for review — nothing installed yet.',
        ),
      );
    } catch (err) {
      console.error('seed action install-default failed', err);
      setError(
        seedApiError(err) ?? {
          code: 'ACTION_FAILED',
          message: t('seed_sources.action_failed', 'The action failed.'),
        },
      );
    } finally {
      setBusy(null);
    }
  };

  const openPlan = (source: SeedSource, version: SeedSourceVersion) => {
    setPlanSourceId(source.id);
    setPlanVersion(version);
  };

  const openRuns = (source: SeedSource) => {
    setRunsSourceId(source.id);
    setRunsOpen(true);
  };

  /** The actionable version: a pending digest always wins (Review/Approve
   * must reach it — after the first apply, `current_version_id` alone would
   * hide every freshly synced pending version), then the applied current
   * version, then the newest known. */
  const currentVersionOf = (source: SeedSource): SeedSourceVersion | undefined =>
    source.versions.find((v) => v.status === 'pending') ??
    source.versions.find((v) => v.id === source.current_version_id) ??
    source.versions[0];

  /** The applied (approved, `is_current`) version — Plan / apply and Revoke
   * act on it even while a newer pending digest waits for review. An approved
   * version that has not advanced the pointer yet (approve-then-apply) is
   * the fallback so its Plan / apply door never disappears. */
  const appliedVersionOf = (source: SeedSource): SeedSourceVersion | undefined =>
    source.versions.find((v) => v.id === source.current_version_id) ??
    source.versions.find((v) => v.status === 'approved');

  const defaultUpdate = sources.find(
    (source) => source.kind === 'default' && source.update_available,
  )?.update_available;
  const officialSnapshot = sources.find(
    (source) =>
      source.synthetic &&
      source.kind === 'default' &&
      source.snapshot &&
      Boolean(source.uri?.startsWith('https://')),
  );

  /** Notices render as their notice path, else the JSON (catalog packs carry
   * `{path, ...}` entries; a fixture may carry a bare object). */
  const noticeLabel = (notice: Record<string, unknown>): string =>
    String((notice as { path?: unknown }).path ?? JSON.stringify(notice));

  return (
    <div className="space-y-6">
      <PageHeader
        title={t('seed_sources.title', 'Seed sources')}
        subtitle={t(
          'seed_sources.subtitle',
          'Import curated health content from files, Git repositories or registries. Every pack is verified and approved before it changes the catalog.',
        )}
        icon={<DatabaseZap className="w-8 h-8 text-blue-500" />}
      />

      {(canManage || isSystemAdmin) && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-2">
            {canManage && (
              <Button type="button" onClick={() => setWizardOpen(true)}>
                <Plus className="mr-1.5 h-4 w-4" aria-hidden />
                {t('seed_sources.add', 'Add source')}
              </Button>
            )}
            {/* The export route requires SEED_SOURCE_READ@SYSTEM — a
             * permission a tenant admin can hold without being a system
             * admin, so the button follows the role, not `manage`. */}
            {isSystemAdmin && (
              <Button
                type="button"
                variant="outline"
                loading={busy === 'download'}
                onClick={handleDownload}
              >
                <Download className="mr-1.5 h-4 w-4" aria-hidden />
                {t('seed_sources.download', 'Download seed pack')}
              </Button>
            )}
          </div>
          <Button type="button" variant="outline" onClick={() => void load()}>
            <RefreshCw className="mr-1.5 h-4 w-4" aria-hidden />
            {t('common.refresh', 'Refresh')}
          </Button>
        </div>
      )}

      <ErrorBanner message={error ? seedErrorText(error, t) : null} />

      {defaultUpdate && canManage && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 p-4">
          <div>
            <div className="text-sm font-semibold text-amber-900 dark:text-amber-200">
              {t('seed_sources.update_banner_title', 'Default catalog update available')}
            </div>
            <div className="text-xs text-amber-800 dark:text-amber-300 mt-1">
              {t('seed_sources.update_banner_body', {
                from: defaultUpdate.from ?? '—',
                to: defaultUpdate.to ?? '—',
                defaultValue:
                  'Version {{from}} → {{to}}. The installed catalog stays active until you update.',
              })}
            </div>
          </div>
          <Button
            type="button"
            loading={busy === 'install-default'}
            disabled={busy !== null}
            onClick={() => void handleInstallDefault()}
          >
            <RefreshCw className="mr-1.5 h-4 w-4" aria-hidden />
            {t('seed_sources.update', 'Update')}
          </Button>
        </div>
      )}

      {loading ? (
        <LoadingState variant="section" />
      ) : sources.length === 0 ? (
        <EmptyState
          icon={DatabaseZap}
          title={
            scope === 'tenant'
              ? t('seed_sources.empty_tenant', 'No tenant overlay sources yet.')
              : t('seed_sources.empty', 'No seed sources added yet.')
          }
          description={t(
            'seed_sources.empty_hint',
            'Register a git repo, a registry or upload a file pack to extend the catalog.',
          )}
          action={
            canManage ? (
              <Button type="button" onClick={() => setWizardOpen(true)}>
                <Plus className="mr-1.5 h-4 w-4" aria-hidden />
                {t('seed_sources.add', 'Add source')}
              </Button>
            ) : undefined
          }
        />
      ) : (
        <div
          role="region"
          tabIndex={0}
          aria-label={t('a11y.seed_sources')}
          className="overflow-x-auto rounded-2xl border border-gray-100 dark:border-dark-border bg-white dark:bg-dark-surface shadow-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
        >
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wide text-gray-500 dark:text-dark-muted">
                <th className="px-4 py-3">{t('seed_sources.col_kind', 'Kind')}</th>
                <th className="px-4 py-3">{t('seed_sources.col_source', 'Source')}</th>
                <th className="px-4 py-3">{t('seed_sources.col_version', 'Version')}</th>
                <th className="px-4 py-3">{t('seed_sources.col_digest', 'Digest')}</th>
                <th className="px-4 py-3">{t('seed_sources.col_files', 'Files')}</th>
                <th className="px-4 py-3">{t('seed_sources.col_priority', 'Priority')}</th>
                <th className="px-4 py-3">{t('seed_sources.col_scope', 'Scope')}</th>
                <th className="px-4 py-3">{t('seed_sources.col_status', 'Status')}</th>
                <th className="px-4 py-3 text-right">{t('seed_sources.col_actions', 'Actions')}</th>
              </tr>
            </thead>
            <tbody>
              {sources.map((source) => {
                const synthetic = Boolean(source.synthetic) || !source.id;
                const provisional = synthetic && Boolean(source.provisional);
                const installable =
                  synthetic &&
                  source.installable !== false &&
                  Boolean(source.install_endpoint);
                const Icon = KIND_ICON[source.kind] ?? Package;
                const version = synthetic ? undefined : currentVersionOf(source);
                const applied = synthetic ? undefined : appliedVersionOf(source);
                const latest = version?.latest_run ?? null;
                const isBundled = source.kind === 'bundled';
                const packId = synthetic ? source.pack_id ?? null : version?.pack_id ?? null;
                const packVersion = synthetic
                  ? source.pack_version ?? null
                  : version?.pack_version ?? null;
                const digest = synthetic ? source.digest ?? null : version?.digest ?? null;
                const notices = synthetic ? source.notices ?? [] : [];
                return (
                  <tr
                    key={source.id ?? `synthetic-${source.kind}`}
                    className="border-t border-gray-100 dark:border-dark-border align-top"
                  >
                    <td className="px-4 py-3">
                      <span className="inline-flex items-center gap-1.5 capitalize">
                        <Icon className="h-4 w-4 text-gray-400" aria-hidden />
                        {source.kind}
                      </span>
                    </td>
                    <td className="px-4 py-3 max-w-56">
                      <code className="block font-mono text-xs break-all text-gray-800 dark:text-dark-text">
                        {source.uri ?? '—'}
                      </code>
                      <span className="text-xs text-gray-500 dark:text-dark-muted">
                        {[source.ref_spec, source.subpath].filter(Boolean).join(' · ') || '—'}
                      </span>
                      {source.operator_import && (
                        <span className="mt-1 flex flex-wrap items-center gap-1">
                          <Badge variant="warning">
                            {t('seed_sources.operator_import_badge', 'Operator import')}
                          </Badge>
                          <span className="text-xs text-gray-500 dark:text-dark-muted">
                            {t('seed_sources.operator_license', 'Licence')}:{' '}
                            {version?.pack_license ?? '—'}
                          </span>
                        </span>
                      )}
                      {source.last_error && (
                        <span className="mt-1 flex items-start gap-1 text-xs text-red-600 dark:text-red-400">
                          <Ban className="mt-0.5 h-3 w-3 shrink-0" aria-hidden />
                          {source.last_error}
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      {synthetic ? (
                        <div className="space-y-1">
                          {packId && (
                            <span className="block text-xs font-medium text-gray-800 dark:text-dark-text">
                              {packId} v{packVersion ?? '—'}
                            </span>
                          )}
                          {notices.length > 0 && (
                            <ul className="list-disc pl-4 text-xs text-gray-500 dark:text-dark-muted">
                              {notices.slice(0, 5).map((notice, index) => (
                                <li key={index}>{noticeLabel(notice)}</li>
                              ))}
                            </ul>
                          )}
                        </div>
                      ) : version ? (
                        <div className="space-y-1">
                          {version.pack_id && (
                            <span className="block text-xs font-medium text-gray-800 dark:text-dark-text">
                              {version.pack_id} v{version.pack_version ?? '—'}
                            </span>
                          )}
                          <Badge variant={VERSION_TONE[version.status] ?? 'secondary'}>
                            {versionStatusLabel(version.status, t)}
                          </Badge>
                          {latest && (
                            <Badge variant={RUN_TONE[latest.status ?? ''] ?? 'secondary'}>
                              {latest.mode ? runModeLabel(latest.mode, t) : '—'}:{' '}
                              {latest.status ? runStatusLabel(latest.status, t) : '—'}
                            </Badge>
                          )}
                        </div>
                      ) : (
                        <span className="text-xs text-gray-400">—</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <code className="font-mono text-xs text-gray-500 dark:text-dark-muted">
                        {shortDigest(digest)}
                      </code>
                    </td>
                    <td className="px-4 py-3">
                      <span className="text-xs">{synthetic ? '—' : version?.pack_files ?? '—'}</span>
                    </td>
                    <td className="px-4 py-3">
                      <span className="text-xs">{source.priority}</span>
                    </td>
                    <td className="px-4 py-3">
                      <Badge variant={source.scope === 'system' ? 'outline' : 'secondary'}>
                        {source.scope}
                      </Badge>
                    </td>
                    <td className="px-4 py-3">
                      {synthetic ? (
                        <Badge variant={provisional ? 'warning' : 'success'}>
                          {provisional
                            ? t(
                                'seed_sources.provisional',
                                'Provisional — not yet published',
                              )
                            : t('seed_sources.available', 'Available')}
                        </Badge>
                      ) : source.retired ? (
                        <Badge variant="secondary">{t('seed_sources.retired', 'Retired')}</Badge>
                      ) : (
                        <>
                          <Badge variant={source.enabled ? 'success' : 'secondary'}>
                            {source.enabled
                              ? t('seed_sources.enabled', 'Enabled')
                              : t('seed_sources.disabled', 'Disabled')}
                          </Badge>
                          {source.behind_baseline && (
                            <Badge variant="warning">
                              {source.behind_baseline_reason === 'same_version_digest_change'
                                ? t(
                                    'seed_sources.same_version_digest',
                                    'Same version, new digest',
                                  )
                                : t('seed_sources.behind_baseline', 'Behind baseline')}
                            </Badge>
                          )}
                          {source.last_check_at && (
                            <span className="mt-1 block text-xs text-gray-400">
                              {t('seed_sources.last_check', 'checked')}{' '}
                              {formatTimestamp(new Date(source.last_check_at))}
                            </span>
                          )}
                        </>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap justify-end gap-1.5">
                        {synthetic ? (
                          installable ? (
                            canManage && (
                              <Button
                                type="button"
                                loading={busy === 'install-default'}
                                disabled={busy !== null}
                                onClick={() => void handleInstallDefault()}
                              >
                                <Download className="mr-1.5 h-4 w-4" aria-hidden />
                                {t('seed_sources.catalog.install', 'Install default catalog')}
                              </Button>
                            )
                          ) : (
                            <span className="inline-block max-w-60 text-right text-xs text-gray-500 dark:text-dark-muted">
                              {t(
                                'seed_sources.snapshot_discovery_only',
                                'Discovery only — not installable in this build.',
                              )}
                            </span>
                          )
                        ) : source.retired ? (
                          <Button
                            type="button"
                            variant="outline"
                            onClick={() => openRuns(source)}
                          >
                            <History className="mr-1 h-4 w-4" aria-hidden />
                            {t('seed_sources.history', 'History')}
                          </Button>
                        ) : (
                          <>
                            {!isBundled && canManage && (
                              <>
                                {source.kind === 'git' && isSystemAdmin && (
                                  <Button
                                    type="button"
                                    variant="outline"
                                    loading={updateLoading && updateSource?.id === source.id}
                                    disabled={busy !== null || updateLoading}
                                    onClick={() => void handleCheckUpdates(source)}
                                  >
                                    <Search className="mr-1.5 h-4 w-4" aria-hidden />
                                    {t('seed_sources.check_updates', 'Check for updates')}
                                  </Button>
                                )}
                                <Button
                                  type="button"
                                  variant="outline"
                                  loading={busy === `sync:${source.id}`}
                                  disabled={busy !== null || !source.enabled}
                                  onClick={() => handleSync(source)}
                                >
                                  {t('seed_sources.sync_now', 'Sync now')}
                                </Button>
                                <Button
                                  type="button"
                                  variant="outline"
                                  loading={busy === `toggle:${source.id}`}
                                  disabled={busy !== null}
                                  onClick={() => handleToggle(source)}
                                >
                                  {source.enabled
                                    ? t('seed_sources.disable', 'Disable')
                                    : t('seed_sources.enable', 'Enable')}
                                </Button>
                                <Button
                                  type="button"
                                  variant="outline"
                                  loading={busy === `retire:${source.id}`}
                                  onClick={() => handleRetire(source)}
                                  disabled={busy !== null}
                                >
                                  {t('seed_sources.retire', 'Retire')}
                                </Button>
                              </>
                            )}
                            {version && !isBundled && canApprove && version.status === 'pending' && (
                              <Button type="button" onClick={() => openPlan(source, version)}>
                                {t('seed_sources.review', 'Review')}
                              </Button>
                            )}
                            {applied && !isBundled && canManage && applied.status === 'approved' && (
                              <Button
                                type="button"
                                variant="outline"
                                onClick={() => openPlan(source, applied)}
                              >
                                {t('seed_sources.plan_apply', 'Plan / apply')}
                              </Button>
                            )}
                            {version && isBundled && canManage && latest?.status === 'partial' && (
                              <Button
                                type="button"
                                variant="outline"
                                onClick={() => openPlan(source, version)}
                              >
                                {t('seed_sources.reapply_partial', 'Re-apply')}
                              </Button>
                            )}
                            <Button
                              type="button"
                              variant="outline"
                              onClick={() => openRuns(source)}
                            >
                              <History className="mr-1 h-4 w-4" aria-hidden />
                              {t('seed_sources.history', 'History')}
                            </Button>
                            {applied &&
                              applied.is_current &&
                              applied.status === 'approved' &&
                              !isBundled &&
                              canApprove && (
                                <Button
                                  type="button"
                                  variant="outline"
                                  onClick={() => handleRevoke(applied)}
                                  disabled={busy !== null}
                                >
                                  {t('seed_sources.revoke', 'Revoke')}
                                </Button>
                              )}
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <AddSourceWizard
        open={wizardOpen}
        onOpenChange={setWizardOpen}
        canChooseScope={isSystemAdmin}
        official={
          officialSnapshot
            ? {
                uri: officialSnapshot.uri ?? '',
                refSpec: officialSnapshot.ref_spec,
                subpath: officialSnapshot.subpath,
              }
            : null
        }
        onCreated={async (sourceId) => {
          const rows = await load();
          const created = rows.find((source) => source.id === sourceId);
          const pending = created?.versions.find((version) => version.status === 'pending');
          if (created && pending) {
            setPlanSourceId(created.id);
            setPlanVersion(pending);
          }
        }}
      />
      <PlanPreviewModal
        version={planVersion}
        sourceId={planSourceId}
        canManage={canManage}
        canApprove={canApprove}
        onClose={() => {
          setPlanVersion(null);
          void load();
        }}
        onChanged={async () => {
          await load();
        }}
      />
      <RunsModal
        sourceId={runsSourceId}
        open={runsOpen}
        onOpenChange={setRunsOpen}
        canManage={canManage}
        onReapply={(versionId) => {
          const source = sources.find((s) => s.versions.some((v) => v.id === versionId));
          const version = source?.versions.find((v) => v.id === versionId);
          setRunsOpen(false);
          if (source && version) openPlan(source, version);
        }}
      />
      <PanelModal
        open={Boolean(updateSource)}
        onOpenChange={(open) => {
          if (!open) {
            setUpdateSource(null);
            setUpdateCheck(null);
          }
        }}
        title={t('seed_sources.check_updates_title', 'Check for updates')}
        headerIcon={<Search className="h-5 w-5 text-blue-500" />}
      >
        <ScrollRegion
          label={t('a11y.seed_update_dialog')}
          maxHeight="65vh"
        >
        <div className="space-y-4">
          <ErrorBanner message={error ? seedErrorText(error, t) : null} />
          <div className="text-xs text-gray-600 dark:text-dark-muted">
            <code className="font-mono break-all">{updateSource?.uri ?? '—'}</code>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              {updateCheck?.current_ref ||
              updateCheck?.current_version ||
              updateCheck?.current_digest ||
              updateSource?.ref_spec ? (
                <span>
                  {t('seed_sources.current_pin', 'Current pin')}:{' '}
                  {updateCheck?.current_ref ?? updateSource?.ref_spec ?? '—'} ·{' '}
                  {updateCheck?.current_version ?? '—'} ·{' '}
                  {shortDigest(updateCheck?.current_digest)}
                </span>
              ) : (
                <span>{t('seed_sources.no_current_pin', 'No version registered yet')}</span>
              )}
              {updateCheck?.behind_baseline && (
                <Badge variant="warning">
                  {updateCheck.behind_baseline_reason === 'same_version_digest_change'
                    ? t('seed_sources.same_version_digest', 'Same version, new digest')
                    : t('seed_sources.behind_baseline', 'Behind baseline')}
                </Badge>
              )}
              {updateCheck?.digest_drift && (
                <Badge variant="danger">{t('seed_sources.digest_drift', 'Digest drift')}</Badge>
              )}
            </div>
          </div>

          {updateLoading ? (
            <LoadingState variant="section" />
          ) : updateCheck && updateCheck.candidates.length > 0 ? (
            <div
              role="region"
              tabIndex={0}
              aria-label={t('a11y.seed_updates')}
              className="overflow-x-auto rounded-xl border border-gray-100 dark:border-dark-border focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
            >
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs uppercase tracking-wide text-gray-500 dark:text-dark-muted">
                    <th className="px-3 py-2">{t('seed_sources.col_version', 'Version')}</th>
                    <th className="px-3 py-2">{t('seed_sources.col_digest', 'Digest')}</th>
                    <th className="px-3 py-2">{t('seed_sources.col_status', 'Status')}</th>
                    <th className="px-3 py-2 text-right">
                      {t('seed_sources.col_actions', 'Actions')}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {updateCheck.candidates.map((candidate, index) => (
                    <tr
                      key={candidate.tag}
                      className="border-t border-gray-100 dark:border-dark-border align-top"
                    >
                      <td className="px-3 py-2">
                        <span className="block font-medium">{candidate.tag}</span>
                        <span className="text-xs text-gray-500 dark:text-dark-muted">
                          {candidate.pack_id ?? '—'} v{candidate.version ?? '—'}
                        </span>
                      </td>
                      <td className="px-3 py-2">
                        <code className="font-mono text-xs">{shortDigest(candidate.digest)}</code>
                      </td>
                      <td className="px-3 py-2">
                        {candidate.same_version && candidate.digest_changed ? (
                          <Badge variant="warning">
                            {t('seed_sources.same_version_digest', 'Same version, new digest')}
                          </Badge>
                        ) : index === 0 ? (
                          <Badge variant="success">
                            {t('seed_sources.latest_tag', 'Latest release')}
                          </Badge>
                        ) : (
                          <Badge variant="success">
                            {t('seed_sources.newer_tag', 'Newer tag')}
                          </Badge>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right">
                        <Button
                          type="button"
                          loading={pinBusy === candidate.tag}
                          disabled={pinBusy !== null}
                          onClick={() => void handlePin(candidate)}
                        >
                          {t('seed_sources.pin', 'Use this version')}
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              icon={Search}
              title={t('seed_sources.no_updates', 'No newer release tags found.')}
              description={t(
                'seed_sources.no_updates_hint',
                'The source is at or ahead of every published vYYYY.MM.DD[.N] tag.',
              )}
            />
          )}

          {updateCheck && updateCheck.errors.length > 0 && (
            <ul className="list-disc pl-5 text-xs text-amber-700 dark:text-amber-300">
              {updateCheck.errors.map((error) => (
                <li key={error.tag}>
                  {error.tag}: {error.code} — {error.message}
                </li>
              ))}
            </ul>
          )}
          {updateCheck?.truncated && (
            <p className="text-xs text-gray-500 dark:text-dark-muted">
              {t(
                'seed_sources.truncated',
                'Only the newest candidates are shown; re-check after pinning.',
              )}
            </p>
          )}
        </div>
        </ScrollRegion>
      </PanelModal>
    </div>
  );
}
