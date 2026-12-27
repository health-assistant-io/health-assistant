import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'react-toastify';
import { Link as LinkIcon } from 'lucide-react';
import { EmptyState } from '@neuronection/assistant-ui';
import { PageHeader } from '../../components/ui/PageHeader';
import { useUIStore } from '../../store/slices/uiSlice';
import { LoadingState } from '../../components/ui/LoadingState';
import { IntegrationCard } from '../../components/ui/integrations';
import { adminExtension } from '../../components/integrations/integrationViews';
import {
  integrationService,
  type SystemIntegrationRow,
} from '../../services/integrationService';

const SystemIntegrations = () => {
  const { t } = useTranslation();
  const [rows, setRows] = useState<SystemIntegrationRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyDomain, setBusyDomain] = useState<string | null>(null);
  const showConfirmation = useUIStore((s) => s.showConfirmation);

  const load = useCallback(async () => {
    try {
      setLoading(true);
      setRows(await integrationService.listSystemIntegrations());
    } catch (error) {
      console.error('Failed to load system integrations', error);
      toast.error(t('system_integrations.error', 'Failed to load system integrations.'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  const handleToggle = async (domain: string, enabled: boolean) => {
    setBusyDomain(domain);
    try {
      await integrationService.setSystemIntegrationEnabled(domain, enabled);
      toast.success(
        t('system_integrations.toggleSuccess', {
          action: enabled
            ? t('system_integrations.enable', 'Enable').toLowerCase()
            : t('system_integrations.disable', 'Disable').toLowerCase(),
          domain,
          defaultValue: 'Integration {{domain}} updated.',
        }),
      );
      await load();
    } catch (error) {
      console.error(`Failed to update integration ${domain}`, error);
      toast.error(
        t('system_integrations.toggleError', {
          action: enabled
            ? t('system_integrations.enable', 'Enable').toLowerCase()
            : t('system_integrations.disable', 'Disable').toLowerCase(),
          domain,
          defaultValue: 'Failed to update the integration {{domain}}.',
        }),
      );
    } finally {
      setBusyDomain(null);
    }
  };

  const cardLabels = useMemo(
    () => ({
      capabilitiesLabel: t('system_integrations.capabilities', 'Declared capabilities'),
      enableLabel: t('system_integrations.enable', 'Enable'),
      disableLabel: t('system_integrations.disable', 'Disable'),
      enabledAriaLabel: t('system_integrations.toggleAria', 'Global availability'),
    }),
    [t],
  );

  return (
    <div className="space-y-6">
      <PageHeader
        title={t('system_integrations.title', 'System Integrations')}
        subtitle={t(
          'system_integrations.subtitle',
          'Manage global availability of third-party integrations',
        )}
        icon={<LinkIcon className="w-8 h-8 text-blue-600" />}
      />

      {loading ? (
        <LoadingState variant="section" />
      ) : rows.length === 0 ? (
        <EmptyState
          title={t('system_integrations.empty', 'No integrations discovered in the system.')}
        />
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          {rows.map((row) => {
            const busy = busyDomain === row.domain;
            const requestToggle = (next: boolean) => {
              if (next) {
                void handleToggle(row.domain, true);
                return;
              }
              showConfirmation({
                title: t('system_integrations.confirm_disable_title'),
                message: t('system_integrations.confirm_disable_message', { domain: row.domain }),
                confirmLabel: t('system_integrations.disable'),
                confirmVariant: 'danger',
                onConfirm: () => handleToggle(row.domain, false),
              });
            };
            return (
            <IntegrationCard
              key={row.domain}
              extension={adminExtension(row)}
              instanceCount={null}
              busy={busy}
              labels={cardLabels}
              renderActions={() => (
                <div className="flex items-center gap-3">
                  <span className="text-xs font-bold text-gray-600 dark:text-dark-muted">
                    {row.is_enabled ? t('system_integrations.enabled_status') : t('system_integrations.disabled_status')}
                  </span>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={row.is_enabled}
                    aria-label={row.is_enabled
                      ? t('system_integrations.toggle_enabled_aria', { domain: row.domain })
                      : t('system_integrations.toggle_disabled_aria', { domain: row.domain })}
                    disabled={busy}
                    onClick={() => requestToggle(!row.is_enabled)}
                    className={`relative inline-flex min-h-11 min-w-11 items-center justify-center rounded-lg ${busy ? 'opacity-60' : ''}`}
                  >
                    <span className={`flex h-6 w-11 items-center rounded-full p-0.5 transition-colors ${row.is_enabled ? 'bg-blue-600' : 'bg-gray-300 dark:bg-gray-600'}`}>
                      <span className={`h-5 w-5 rounded-full bg-white shadow transition-transform ${row.is_enabled ? 'translate-x-5' : 'translate-x-0'}`} />
                    </span>
                  </button>
                </div>
              )}
            >
              <div className="text-xs text-muted-fg dark:text-dark-muted space-y-1">
                <p>
                  {t('system_integrations.domain', 'Integration domain')}:{' '}
                  <code className="font-mono">{row.domain}</code>
                </p>
                {!row.on_filesystem && (
                  <p className="text-amber-700 dark:text-amber-400">
                    {t('system_integrations.stale', 'Unknown (not on filesystem)')}
                  </p>
                )}
              </div>
            </IntegrationCard>
            );
          })}
        </div>
      )}
    </div>
  );
};

export default SystemIntegrations;
