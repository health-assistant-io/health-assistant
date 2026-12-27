import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'react-toastify';
import { AlertTriangle, CheckCircle2, Download, FolderInput, PackageCheck } from 'lucide-react';
import { Button, ErrorBanner } from '@neuronection/assistant-ui';
import { seedErrorText } from '../../../utils/seedErrors';
import type { SetupStep } from '../../../types/setup';
import {
  getCatalogStatus,
  installDefaultCatalog,
  listSeedSources,
  seedApiError,
  type CatalogStatus,
  type InstallDefaultPreview,
  type SeedPackRole,
  type SeedSource,
} from '../../../services/seedSourcesService';

interface CatalogPickerStepProps {
  step: SetupStep;
  /** Localised title (parent translates `title_i18n_key`). */
  title: string;
  /** Localised explanation. */
  description?: string;
  /** Navigate to a route (in-app). */
  onNavigate?: (route: string) => void;
}

const ROLE_ORDER: SeedPackRole[] = ['catalog', 'supplement', 'overlay'];

function sourceRole(source: SeedSource): SeedPackRole {
  return (
    source.pack_role ??
    source.versions.find((version) => version.is_current)?.pack_role ??
    'catalog'
  );
}

/**
 * The setup wizard's Catalog step (plan 80 P2.9).
 *
 * Shows the image-baked default catalog as a synthetic "available" tile
 * (the backend merges it from the baked bundle before any DB row exists),
 * grouped by pack role. Install is two-step: the first click prepares the
 * version and shows the read-only plan (stage/item counts), and only the
 * explicit confirm re-calls with ``apply: true`` and the preview's
 * version/digest. The admin can also import another pack or continue without
 * a catalog (advanced: the clinical write gate stays on). Pack version,
 * digest and notices are shown before the install.
 */
export const CatalogPickerStep: React.FC<CatalogPickerStepProps> = ({
  step,
  title,
  description,
  onNavigate,
}) => {
  const { t } = useTranslation();
  const [sources, setSources] = useState<SeedSource[]>([]);
  const [status, setStatus] = useState<CatalogStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [installing, setInstalling] = useState(false);
  const [preview, setPreview] = useState<InstallDefaultPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [continued, setContinued] = useState(false);

  const load = useCallback(async () => {
    try {
      const [nextSources, nextStatus] = await Promise.all([
        listSeedSources(),
        getCatalogStatus(),
      ]);
      setSources(nextSources);
      setStatus(nextStatus);
      setError(null);
    } catch (err) {
      const typed = seedApiError(err);
      setError(typed ? seedErrorText(typed, t) : t('seed_sources.load_failed', 'Failed to load the seed sources.'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  const available = useMemo(
    () => sources.find((source) => source.synthetic && source.kind === 'default') ?? null,
    [sources],
  );

  const grouped = useMemo(() => {
    const out: Record<SeedPackRole, SeedSource[]> = {
      catalog: [],
      supplement: [],
      overlay: [],
    };
    for (const source of sources) {
      if (source.synthetic) continue;
      out[sourceRole(source)].push(source);
    }
    return out;
  }, [sources]);

  const notices = available?.notices ?? [];
  // A synthetic tile can be the app-shipped discovery snapshot rather than the
  // image-baked bundle: `official_index` marks that one `installable: false`
  // with no `install_endpoint` because install-default reads the image bundle,
  // never the snapshot. Offering Install there would only yield PACK_NOT_FOUND.
  const installable = Boolean(
    available && available.installable !== false && available.install_endpoint,
  );

  const onPreview = async () => {
    setInstalling(true);
    setError(null);
    try {
      const result = await installDefaultCatalog({ apply: false });
      if (result.status !== 'preview') return;
      setPreview(result);
    } catch (err) {
      const typed = seedApiError(err);
      setError(
        typed
          ? seedErrorText(typed, t)
          : t('seed_sources.catalog.preview_failed', 'Could not prepare the catalog preview.'),
      );
    } finally {
      setInstalling(false);
    }
  };

  const onConfirm = async () => {
    if (!preview) return;
    setInstalling(true);
    setError(null);
    try {
      await installDefaultCatalog({
        apply: true,
        versionId: preview.version.id,
        digest: preview.version.digest,
      });
      toast.success(t('seed_sources.catalog.installed', 'Default catalog installed and applied.'));
      setPreview(null);
      await load();
    } catch (err) {
      const typed = seedApiError(err);
      setError(
        typed
          ? seedErrorText(typed, t)
          : t('seed_sources.catalog.install_failed', 'Could not install the default catalog.'),
      );
    } finally {
      setInstalling(false);
    }
  };

  const stageRows = preview
    ? Object.entries(preview.plan.stages).filter(([, entries]) => entries.length > 0)
    : [];
  const totalItems = stageRows.reduce((count, [, entries]) => count + entries.length, 0);
  const planSummary = preview?.plan.summary;

  if (loading) {
    return (
      <div className="py-8 text-center text-sm text-muted-fg dark:text-dark-muted">
        {t('common.loading', 'Loading…')}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start gap-3">
        {step.completed ? (
          <CheckCircle2 className="w-6 h-6 text-green-700 dark:text-green-400 shrink-0 mt-0.5" />
        ) : (
          <PackageCheck className="w-6 h-6 text-blue-600 shrink-0 mt-0.5" />
        )}
        <div className="flex-1">
          <h3 className="text-lg font-bold text-brand-navy dark:text-dark-text">{title}</h3>
          <p className="text-sm text-gray-600 dark:text-dark-muted leading-relaxed mt-1">
            {description ??
              t(
                'seed_sources.catalog.subtitle',
                'Install the pinned default catalog, import another pack, or continue without one (advanced; clinical writes are gated).',
              )}
          </p>
        </div>
      </div>

      {error && <ErrorBanner message={error} />}

      {status?.empty && (
        <div className="rounded-xl p-4 text-sm bg-amber-50 text-amber-800 dark:bg-amber-900/20 dark:text-amber-300 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>
            {t(
              'seed_sources.catalog.banner_empty',
              'No catalog is installed — clinical writes are gated. Install the default catalog or import one.',
            )}
          </span>
        </div>
      )}

      {available ? (
        <div className="rounded-2xl border border-blue-200 dark:border-blue-800 bg-blue-50/60 dark:bg-blue-900/10 p-4 space-y-3">
          <div className="flex items-center justify-between gap-3">
            <div>
              <div className="text-sm font-semibold text-brand-navy dark:text-dark-text">
                {t('seed_sources.catalog.available', 'Default catalog available')}
              </div>
              <div className="text-xs text-gray-600 dark:text-dark-muted mt-1">
                {t('seed_sources.catalog.version', 'Version {{version}}', {
                  version: available.pack_version ?? '—',
                })}
                {' · '}
                {t('seed_sources.catalog.digest', 'Digest {{digest}}', {
                  digest: (available.digest ?? '').slice(0, 12),
                })}
                …
              </div>
            </div>
            {installable ? (
              preview ? (
                <Button onClick={onConfirm} disabled={installing}>
                  <CheckCircle2 className="w-4 h-4 mr-2" />
                  {installing
                    ? t('common.loading', 'Loading…')
                    : t('seed_sources.catalog.confirm_install', 'Confirm & install')}
                </Button>
              ) : (
                <Button onClick={onPreview} disabled={installing}>
                  <Download className="w-4 h-4 mr-2" />
                  {installing
                    ? t('common.loading', 'Loading…')
                    : t('seed_sources.catalog.install', 'Install default catalog')}
                </Button>
              )
            ) : (
              <p className="text-xs text-gray-600 dark:text-dark-muted max-w-56">
                {available.provisional
                  ? t('seed_sources.provisional', 'Provisional — not yet published')
                  : t(
                      'seed_sources.catalog.snapshot_only',
                      'Discovery only — this build has no image-baked catalog to install. The published snapshot is shown for reference.',
                    )}
              </p>
            )}
          </div>

          {preview && (
            <div className="rounded-xl border border-blue-200 dark:border-blue-800 bg-white/70 dark:bg-dark-surface/60 p-3 text-xs space-y-2">
              <div className="font-semibold text-brand-navy dark:text-dark-text">
                {t('seed_sources.catalog.preview_title', 'Review before installing')}
              </div>
              <p className="text-gray-600 dark:text-dark-muted">
                {t(
                  'seed_sources.catalog.preview_hint',
                  'The version is prepared but nothing is installed yet. Confirm to approve and apply this exact version and digest.',
                )}
              </p>
              <p className="text-gray-700 dark:text-dark-text">
                {t('seed_sources.catalog.preview_summary', {
                  total: totalItems,
                  create: planSummary?.create ?? 0,
                  update: planSummary?.update ?? 0,
                  skip: planSummary?.skip ?? 0,
                  conflict: planSummary?.conflict ?? 0,
                  defaultValue:
                    '{{total}} planned — {{create}} create · {{update}} update · {{skip}} skip · {{conflict}} conflict',
                })}
              </p>
              {stageRows.length > 0 && (
                <ul className="list-disc pl-4 space-y-0.5 text-gray-600 dark:text-dark-muted">
                  {stageRows.map(([stage, entries]) => (
                    <li key={stage}>
                      {t('seed_sources.catalog.preview_stage', {
                        stage,
                        count: entries.length,
                        defaultValue: '{{stage}} ({{count}})',
                      })}
                    </li>
                  ))}
                </ul>
              )}
              <div className="flex flex-wrap gap-2 pt-1">
                <Button variant="ghost" onClick={() => setPreview(null)} disabled={installing}>
                  {t('common.cancel', 'Cancel')}
                </Button>
              </div>
            </div>
          )}

          {notices.length > 0 && (
            <div className="text-xs text-gray-600 dark:text-dark-muted">
              <div className="font-semibold mb-1">{t('seed_sources.catalog.notices', 'Notices')}</div>
              <ul className="list-disc pl-4 space-y-0.5">
                {notices.slice(0, 5).map((notice, index) => (
                  <li key={index}>
                    {String((notice as { path?: unknown }).path ?? JSON.stringify(notice))}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      ) : (
        <div className="rounded-xl p-4 text-sm bg-gray-50 text-gray-600 dark:bg-dark-border/40 dark:text-dark-muted">
          {t(
            'seed_sources.catalog.not_available',
            'The image-baked default catalog is not available in this build.',
          )}
        </div>
      )}

      {ROLE_ORDER.map((role) =>
        grouped[role].length === 0 ? null : (
          <div key={role} className="space-y-2">
            <div className="text-xs font-semibold uppercase tracking-wide text-muted-fg dark:text-dark-muted">
              {t(`seed_sources.catalog.role_${role}`, role)}
            </div>
            {grouped[role].map((source) => {
              const current = source.versions.find((version) => version.is_current);
              return (
                <div
                  key={source.id}
                  className="flex items-center justify-between rounded-xl border border-gray-200 dark:border-dark-border px-3 py-2 text-sm"
                >
                  <div className="min-w-0">
                    <div className="font-medium truncate text-brand-navy dark:text-dark-text">
                      {current?.pack_id ?? source.uri ?? source.kind}
                    </div>
                    <div className="text-xs text-muted-fg dark:text-dark-muted">
                      {current?.pack_version ?? '—'}
                      {current?.digest ? ` · ${current.digest.slice(0, 12)}…` : ''}
                    </div>
                  </div>
                  <span
                    className={`text-xs font-medium ${
                      source.current_version_id
                        ? 'text-green-700 dark:text-green-400'
                        : 'text-muted-fg dark:text-dark-muted'
                    }`}
                  >
                    {source.current_version_id
                      ? t('seed_sources.catalog.installed_badge', 'Installed')
                      : t('seed_sources.enabled', 'Enabled')}
                  </span>
                </div>
              );
            })}
          </div>
        ),
      )}

      <div className="flex flex-wrap gap-2 pt-1">
        <Button variant="outline" onClick={() => onNavigate?.('/admin/system/seed-sources')}>
          <FolderInput className="w-4 h-4 mr-2" />
          {t('seed_sources.catalog.import', 'Import a catalog')}
        </Button>
        <Button
          variant="ghost"
          onClick={() => setContinued(true)}
          title={t(
            'seed_sources.catalog.continue_warning',
            'Clinical writes are refused until a catalog is installed.',
          )}
        >
          {t('seed_sources.catalog.continue_without', 'Continue without a catalog')}
        </Button>
      </div>

      {continued && (
        <div className="rounded-xl p-4 text-sm bg-amber-50 text-amber-800 dark:bg-amber-900/20 dark:text-amber-300">
          {t(
            'seed_sources.catalog.continue_warning',
            'Clinical writes (patients, examinations, medications, allergies, vaccines, events and proposals) will be refused until a catalog is installed.',
          )}
        </div>
      )}
    </div>
  );
};

export default CatalogPickerStep;
