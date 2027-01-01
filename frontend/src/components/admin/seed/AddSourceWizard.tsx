import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'react-toastify';
import { CloudUpload, PackagePlus } from 'lucide-react';
import { Button, Input, PanelModal } from '@neuronection/assistant-ui';
import { ErrorBanner } from '@neuronection/assistant-ui';
import {
  createSeedSource,
  seedApiError,
  syncSeedSource,
  uploadSeedPack,
  type CreateSourcePayload,
  type SeedSourceScope,
} from '../../../services/seedSourcesService';
import { seedErrorText } from '../../../utils/seedErrors';

type CreatableKind = 'file' | 'git' | 'registry';
const KINDS: CreatableKind[] = ['file', 'git', 'registry'];
const PRIORITY_DEFAULTS = { system: '100', tenant: '250' } as const;
const KIND_HINTS: Record<CreatableKind, string> = {
  file: 'Upload a seed pack from your computer.',
  git: 'Fetch a seed pack from a Git repository over HTTPS.',
  registry: 'Fetch a seed pack archive from an HTTPS URL.',
};
const KIND_HINT_KEYS: Record<CreatableKind, string> = {
  file: 'seed_sources.wizard.kind_file_hint',
  git: 'seed_sources.wizard.kind_git_hint',
  registry: 'seed_sources.wizard.kind_registry_hint',
};

interface OfficialSourceHint {
  uri: string;
  refSpec?: string | null;
  subpath?: string | null;
}

interface AddSourceWizardProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** SYSTEM_ADMIN may pick either scope; a tenant admin always creates
   * tenant overlays (the backend derives it from the session role). */
  canChooseScope: boolean;
  /** The official public seed repo advertised by the snapshot tile, when
   * present — offered as a one-click prefill for git sources. */
  official?: OfficialSourceHint | null;
  onCreated: (sourceId: string) => void | Promise<void>;
}

/** The add-source wizard: pick a kind, fill the descriptor (git/registry
 * URL + secret slot (+ pinned ref + subpath for git), or a file upload),
 * register, then make the first pack land as a pending version — file
 * sources upload the chosen pack, git/registry sources sync the pinned ref
 * immediately. */
export function AddSourceWizard({
  open,
  onOpenChange,
  canChooseScope,
  official,
  onCreated,
}: AddSourceWizardProps) {
  const { t } = useTranslation();
  const defaultPriority = PRIORITY_DEFAULTS[canChooseScope ? 'system' : 'tenant'];
  const [kind, setKind] = useState<CreatableKind>('file');
  const [uri, setUri] = useState('');
  const [refSpec, setRefSpec] = useState('');
  const [subpath, setSubpath] = useState('');
  const [authSecretRef, setAuthSecretRef] = useState('');
  const [priority, setPriority] = useState<string>(defaultPriority);
  const [scope, setScope] = useState<SeedSourceScope>('system');
  const [operatorImport, setOperatorImport] = useState(false);
  const [packId, setPackId] = useState('');
  const [packVersion, setPackVersion] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [registeredId, setRegisteredId] = useState<string | null>(null);
  const [error, setError] = useState<{ code: string; message: string } | null>(null);

  const isFile = kind === 'file';
  const needsUri = kind !== 'file';
  const needsSecret = kind === 'git' || kind === 'registry';
  const effectiveScope: SeedSourceScope = canChooseScope ? scope : 'tenant';
  const canOperatorImport =
    canChooseScope &&
    effectiveScope === 'system' &&
    (kind === 'file' || kind === 'git');
  const priorityBand = useMemo(
    () =>
      effectiveScope === 'tenant'
        ? t('seed_sources.wizard.priority_band_tenant', 'tenant band: 200–999')
        : t('seed_sources.wizard.priority_band_system', 'system band: 0–199'),
    [effectiveScope, t],
  );
  const priorityHint = `${priorityBand} · ${t(
    'seed_sources.wizard.priority_note',
    'Used for single-file uploads; higher numbers take precedence. Full packs set their own priority.',
  )}`;

  const reset = () => {
    setKind('file');
    setUri('');
    setRefSpec('');
    setSubpath('');
    setAuthSecretRef('');
    setPriority(defaultPriority);
    setScope('system');
    setOperatorImport(false);
    setPackId('');
    setPackVersion('');
    setFile(null);
    setRegisteredId(null);
    setError(null);
  };

  const submit = async () => {
    setBusy(true);
    setError(null);
    const payload: CreateSourcePayload = {
      kind,
      priority: Number(priority) || 0,
    };
    if (canChooseScope) payload.scope = scope;
    if (needsUri) payload.uri = uri;
    if (needsSecret && authSecretRef) payload.auth_secret_ref = authSecretRef;
    if (kind === 'git') {
      if (refSpec) payload.ref_spec = refSpec;
      if (subpath) payload.subpath = subpath;
    }
    if (canOperatorImport && operatorImport) payload.operator_import = true;
    try {
      // Once registered, a retry (after a failed sync/upload) must reuse the
      // same source row instead of creating a duplicate descriptor.
      let sourceId = registeredId;
      if (!sourceId) {
        const source = await createSeedSource(payload);
        sourceId = source.id;
        setRegisteredId(sourceId);
      }
      try {
        if (isFile && file) {
          await uploadSeedPack(sourceId, file, {
            packId: packId || undefined,
            version: packVersion || undefined,
          });
        } else if (!isFile) {
          await syncSeedSource(sourceId);
        }
      } catch (actionErr) {
        await onCreated(sourceId);
        throw actionErr;
      }
      const producedVersion = (isFile && Boolean(file)) || !isFile;
      toast.success(
        producedVersion
          ? t(
              'seed_sources.wizard.created_pending',
              'Source registered — pending version ready for review.',
            )
          : t('seed_sources.wizard.created', 'Source registered.'),
      );
      await onCreated(sourceId);
      reset();
      onOpenChange(false);
    } catch (err) {
      console.error('Failed to create seed source', err);
      setError(
        seedApiError(err) ?? {
          code: 'CREATE_FAILED',
          message: t('seed_sources.wizard.failed', 'Failed to register the source.'),
        },
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <PanelModal
      open={open}
      onOpenChange={(next) => {
        if (!next) reset();
        onOpenChange(next);
      }}
      title={t('seed_sources.wizard.title', 'Add a seed source')}
      description={t(
        'seed_sources.wizard.subtitle',
        'Choose where the pack comes from. Nothing changes the catalog until you review and approve it.',
      )}
      headerIcon={<PackagePlus className="h-5 w-5 text-blue-600" />}
      bodyClassName="max-h-[65vh] overflow-y-auto p-5 sm:p-6"
      footer={
        <div className="flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            onClick={() => {
              reset();
              onOpenChange(false);
            }}
          >
            {t('common.cancel', 'Cancel')}
          </Button>
          <Button type="button" loading={busy} disabled={busy} onClick={submit}>
            {isFile && file
              ? t('seed_sources.wizard.create_and_upload', 'Register & upload pack')
              : t('seed_sources.wizard.create', 'Register source')}
          </Button>
        </div>
      }
    >
      <fieldset
        disabled={Boolean(registeredId)}
        className="min-w-0 space-y-4 border-0 p-0 m-0"
      >
        <ErrorBanner message={error ? seedErrorText(error, t) : null} />
        {registeredId && (
          <p className="text-xs text-amber-700 dark:text-amber-300">
            {t(
              'seed_sources.wizard.retry_hint',
              'Source created. Retry to fetch its pack again, or close this window and add another source.',
            )}
          </p>
        )}

        <fieldset className="space-y-1">
          <legend className="text-sm font-semibold text-gray-900 dark:text-dark-text">
            {t('seed_sources.wizard.kind', 'Kind')}
          </legend>
          <div className="flex gap-2">
            {KINDS.map((k) => (
              <button
                key={k}
                type="button"
                aria-pressed={kind === k}
                onClick={() => setKind(k)}
                className={`rounded-lg border px-3 py-1.5 text-sm capitalize ${
                  kind === k
                    ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300'
                    : 'border-gray-200 dark:border-dark-border text-gray-600 dark:text-dark-muted'
                }`}
              >
                {k}
              </button>
            ))}
          </div>
          <p className="text-xs text-muted-fg dark:text-dark-muted">
            {t(KIND_HINT_KEYS[kind], KIND_HINTS[kind])}
          </p>
        </fieldset>

        {kind === 'git' && official?.uri.startsWith('https://') && (
          <div className="space-y-1 rounded-xl border border-blue-200 dark:border-blue-800 bg-blue-50/60 dark:bg-blue-900/10 p-3">
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                setUri(official.uri);
                if (official.refSpec) setRefSpec(official.refSpec);
                if (official.subpath) setSubpath(official.subpath);
              }}
            >
              {t('seed_sources.wizard.use_official', 'Use official repository')}
            </Button>
            <p className="text-xs text-gray-600 dark:text-dark-muted">
              {t(
                'seed_sources.wizard.use_official_hint',
                'Fills the official repository URL, release tag and pack folder.',
              )}
            </p>
          </div>
        )}

        {needsUri && (
          <Input
            label={t('seed_sources.wizard.uri', 'URL (https-only)')}
            placeholder={
              kind === 'git'
                ? 'https://github.com/health-assistant-io/health-assistant-seeds'
                : 'https://example.com/packs'
            }
            value={uri}
            onChange={(e) => setUri(e.target.value)}
          />
        )}
        {kind === 'git' && (
          <>
            <Input
              label={t('seed_sources.wizard.ref', 'Ref (tag, branch or commit)')}
              hint={t(
                'seed_sources.wizard.ref_hint',
                "Leave empty to use the repository's default branch.",
              )}
              placeholder="v2026.12.10.1"
              value={refSpec}
              onChange={(e) => setRefSpec(e.target.value)}
            />
            <Input
              label={t('seed_sources.wizard.subpath', 'Subpath inside the repo')}
              hint={t(
                'seed_sources.wizard.subpath_hint',
                'Folder containing manifest.json, e.g. packs/neuronection/health-core-catalog.',
              )}
              placeholder="packs/neuronection/health-core-catalog"
              value={subpath}
              onChange={(e) => setSubpath(e.target.value)}
            />
          </>
        )}
        {needsSecret && (
          <Input
            label={t('seed_sources.wizard.secret_slot', 'Credential slot (optional)')}
            hint={t(
              'seed_sources.wizard.secret_slot_hint',
              'Name of a server-side secret slot for private sources. Never paste a token here.',
            )}
            placeholder="github-read"
            value={authSecretRef}
            onChange={(e) => setAuthSecretRef(e.target.value)}
          />
        )}

        {isFile && (
          <Input
            label={t('seed_sources.wizard.priority', 'Priority')}
            hint={priorityHint}
            type="number"
            value={priority}
            onChange={(e) => setPriority(e.target.value)}
          />
        )}

        {canOperatorImport && (
          <div className="space-y-1 rounded-xl border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 p-3">
            <label className="flex items-start gap-2 text-sm font-medium text-gray-900 dark:text-dark-text">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={operatorImport}
                onChange={(e) => setOperatorImport(e.target.checked)}
              />
              {t('seed_sources.wizard.operator_import', 'Operator import')}
            </label>
            <p className="text-xs text-gray-600 dark:text-dark-muted">
              {t(
                'seed_sources.wizard.operator_import_hint',
                "Accept this source's own licence outside the public allowlist. The pack must still ship notices[] and a complete third_party[]; path safety, digests and caps are never waived.",
              )}
            </p>
          </div>
        )}

        {canChooseScope && (
          <fieldset className="space-y-1">
            <legend className="text-sm font-semibold text-gray-900 dark:text-dark-text">
              {t('seed_sources.wizard.scope', 'Scope')}
            </legend>
            <div className="flex gap-2">
              {(['system', 'tenant'] as SeedSourceScope[]).map((s) => (
                <button
                  key={s}
                  type="button"
                  aria-pressed={scope === s}
                  onClick={() => {
                    setScope(s);
                    // The scope's priority band flips with the scope — a
                    // tenant overlay defaults into 200+, a system source
                    // into 0–199 (only when the field still holds a
                    // band default, never over a typed value).
                    if (priority === PRIORITY_DEFAULTS.system || priority === PRIORITY_DEFAULTS.tenant) {
                      setPriority(PRIORITY_DEFAULTS[s]);
                    }
                  }}
                  className={`rounded-lg border px-3 py-1.5 text-sm capitalize ${
                    scope === s
                      ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300'
                      : 'border-gray-200 dark:border-dark-border text-gray-600 dark:text-dark-muted'
                  }`}
                >
                  {s}
                </button>
              ))}
            </div>
            <p className="text-xs text-muted-fg dark:text-dark-muted">
              {t(
                'seed_sources.wizard.scope_hint',
                'System sources are shared by all tenants; tenant overlays only extend your own tenant.',
              )}
            </p>
          </fieldset>
        )}

      </fieldset>
      {isFile && (
        <div className="mt-4 space-y-2 rounded-xl border border-dashed border-gray-200 dark:border-dark-border p-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-gray-900 dark:text-dark-text">
            <CloudUpload className="h-4 w-4" aria-hidden />
            {t('seed_sources.wizard.first_pack', 'First pack (optional now)')}
          </div>
          <p className="text-xs text-muted-fg dark:text-dark-muted">
            {t(
              'seed_sources.wizard.upload_hint',
              'A full pack zip (manifest.json + items/) or a single item-file JSON. The parsed digest lands as a pending version.',
            )}
          </p>
          <input
            type="file"
            aria-label={t('seed_sources.wizard.first_pack', 'First pack (optional now)')}
            accept=".zip,.json"
            disabled={busy}
            className="block w-full max-w-full text-sm"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <Input
              label={t('seed_sources.wizard.pack_id', 'Pack id (single-file uploads)')}
              placeholder="my-catalog"
              value={packId}
              disabled={busy}
              onChange={(e) => setPackId(e.target.value)}
            />
            <Input
              label={t('seed_sources.wizard.pack_version', 'Pack version')}
              placeholder="1.0.0"
              value={packVersion}
              disabled={busy}
              onChange={(e) => setPackVersion(e.target.value)}
            />
          </div>
        </div>
      )}
    </PanelModal>
  );
}
