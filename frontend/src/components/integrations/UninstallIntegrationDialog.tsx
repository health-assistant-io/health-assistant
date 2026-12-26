import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, CheckCircle2, Trash2 } from 'lucide-react';
import { Button } from '../ui/Button';
import { Modal } from '../ui/Modal';
import { integrationService, type UninstallResult } from '../../services/integrationService';
import {
  DEFAULT_UNINSTALL_DELETED_IDS,
  DEFAULT_UNINSTALL_RETAINED_IDS,
  deletedRetentionLabel,
  errorDetailOf,
  makeTranslate,
  reasonMessage,
  retainedRetentionLabel,
} from './catalogCopy';

interface Props {
  integrationId: string;
  patientId: string;
  name: string;
  onClose: () => void;
  onRemoved?: (result: UninstallResult) => void;
}

const UninstallIntegrationDialog: React.FC<Props> = ({
  integrationId,
  patientId,
  name,
  onClose,
  onRemoved,
}) => {
  const { t: rawT } = useTranslation();
  const t = makeTranslate(rawT);
  const [phase, setPhase] = useState<'confirm' | 'removing' | 'done'>('confirm');
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<UninstallResult | null>(null);

  const confirm = async () => {
    setPhase('removing');
    setError(null);
    try {
      const response = await integrationService.removeIntegration(integrationId, patientId);
      const normalised: UninstallResult =
        response && typeof response === 'object' ? response : {};
      setResult(normalised);
      setPhase('done');
      onRemoved?.(normalised);
    } catch (err) {
      const info = errorDetailOf(err);
      setError(
        info.code || info.reasonKey
          ? reasonMessage(info.reasonKey ?? info.code, t)
          : info.message ||
              t('integrationCatalog.uninstall.error', 'Could not remove the integration.'),
      );
      setPhase('confirm');
    }
  };

  const responseDeleted = result?.dataRetention?.deleted;
  const responseRetained = result?.dataRetention?.retained;
  const deletedIds =
    Array.isArray(responseDeleted) && responseDeleted.length > 0
      ? responseDeleted.filter((item): item is string => typeof item === 'string')
      : [...DEFAULT_UNINSTALL_DELETED_IDS];
  const retainedIds =
    Array.isArray(responseRetained) && responseRetained.length > 0
      ? responseRetained.filter((item): item is string => typeof item === 'string')
      : [...DEFAULT_UNINSTALL_RETAINED_IDS];

  return (
    <Modal
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={
        phase === 'done'
          ? t('integrationCatalog.uninstall.doneTitle', 'Integration removed')
          : t('integrationCatalog.uninstall.title', 'Remove {{name}}?', { name })
      }
      description={
        phase === 'done'
          ? t(
              'integrationCatalog.uninstall.doneHint',
              'The connection was removed. Retained data stays in the record.',
            )
          : t(
              'integrationCatalog.uninstall.description',
              'Removing this integration stops syncing and deletes the connection. Records already stored stay in the patient record.',
            )
      }
      size="md"
      closeLabel={t('integrationCatalog.uninstall.close', 'Close')}
    >
      <div className="space-y-4" data-testid="uninstall-dialog">
        {phase === 'done' ? (
          <div className="space-y-3" role="status" aria-live="polite">
            <CheckCircle2 className="h-8 w-8 text-emerald-700 dark:text-emerald-400" aria-hidden="true" />
            <div className="grid gap-3 sm:grid-cols-2">
              <div data-testid="uninstall-deleted-list">
                <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
                  {t('integrationCatalog.uninstall.deletedTitle', 'Deleted')}
                </h4>
                <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-gray-600 dark:text-gray-300">
                  {deletedIds.map((id) => (
                    <li key={id}>{deletedRetentionLabel(id, t)}</li>
                  ))}
                </ul>
              </div>
              <div data-testid="uninstall-retained-list">
                <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
                  {t('integrationCatalog.uninstall.retainedTitle', 'Kept')}
                </h4>
                <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-gray-600 dark:text-gray-300">
                  {retainedIds.map((id) => (
                    <li key={id}>{retainedRetentionLabel(id, t)}</li>
                  ))}
                </ul>
              </div>
            </div>
            <div className="flex justify-end border-t border-gray-100 pt-3 dark:border-dark-border">
              <Button onClick={onClose} data-testid="uninstall-close">
                {t('integrationCatalog.uninstall.close', 'Close')}
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div data-testid="uninstall-confirm-deleted">
                <h4 className="flex items-center gap-1.5 text-sm font-semibold text-red-700 dark:text-red-300">
                  <Trash2 className="h-4 w-4" aria-hidden="true" />
                  {t('integrationCatalog.uninstall.deletedTitle', 'Deleted')}
                </h4>
                <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-gray-600 dark:text-gray-300">
                  {DEFAULT_UNINSTALL_DELETED_IDS.map((id) => (
                    <li key={id}>{deletedRetentionLabel(id, t)}</li>
                  ))}
                </ul>
              </div>
              <div data-testid="uninstall-confirm-retained">
                <h4 className="text-sm font-semibold text-gray-900 dark:text-white">
                  {t('integrationCatalog.uninstall.retainedTitle', 'Kept')}
                </h4>
                <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-gray-600 dark:text-gray-300">
                  {DEFAULT_UNINSTALL_RETAINED_IDS.map((id) => (
                    <li key={id}>{retainedRetentionLabel(id, t)}</li>
                  ))}
                </ul>
              </div>
            </div>

            {error && (
              <div
                role="alert"
                aria-live="assertive"
                data-testid="uninstall-error"
                className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-300"
              >
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                <span>{error}</span>
              </div>
            )}

            <div className="flex justify-end gap-2 border-t border-gray-100 pt-3 dark:border-dark-border">
              <Button variant="ghost" onClick={onClose} disabled={phase === 'removing'}>
                {t('integrationCatalog.uninstall.cancel', 'Cancel')}
              </Button>
              <Button
                variant="destructive"
                onClick={() => void confirm()}
                disabled={phase === 'removing'}
                data-testid="uninstall-confirm"
              >
                {phase === 'removing'
                  ? t('integrationCatalog.uninstall.removing', 'Removing…')
                  : t('integrationCatalog.uninstall.confirm', 'Remove integration')}
              </Button>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
};

export default UninstallIntegrationDialog;
