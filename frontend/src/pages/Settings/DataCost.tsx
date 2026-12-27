import React from 'react';
import { Coins } from 'lucide-react';
import { DataCostTab } from '../../components/settings/DataCostTab';
import { PageHeader } from '../../components/ui/PageHeader';
import { useAuthStore } from '../../store/slices/authSlice';
import { useTranslation } from 'react-i18next';

interface DataCostProps {
  scope?: 'global' | 'tenant';
}

/** Tenant/system AI usage ledger + price editor (plan 58 P2). */
export const DataCost: React.FC<DataCostProps> = ({ scope = 'tenant' }) => {
  const { t } = useTranslation();
  const { user } = useAuthStore();
  const tenantId = user?.tenant_id;
  const isGlobal = scope === 'global';

  return (
    <div className="space-y-6">
      <PageHeader
        title={isGlobal ? t('settings.cost_global_title') : t('settings.cost_title')}
        subtitle={t('settings.cost_intro')}
        icon={<Coins className="w-8 h-8" />}
      />
      {isGlobal || tenantId ? (
        <div className="bg-white dark:bg-dark-surface rounded-lg shadow-sm p-6 mb-20">
          <DataCostTab tenantId={isGlobal ? undefined : tenantId} scope={scope} />
        </div>
      ) : (
        <p className="text-sm text-muted-fg">{t('settings.cost_select_tenant')}</p>
      )}
    </div>
  );
};
