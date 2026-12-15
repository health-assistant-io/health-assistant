import { useTranslation } from 'react-i18next';
import { SlidersHorizontal } from 'lucide-react';
import { SettingsPanel } from '../../components/settings/SettingsPanel';
import { GENERAL_SETTING_KEYS } from '../../config/settingsSections';

/**
 * User General (plan 82 H2 / ADR-0080): interface language, units, theme and
 * date format. The tiered definitions stay the server contract — this page
 * only narrows *which* definitions the user panel renders.
 */
const GeneralSettings: React.FC = () => {
  const { t } = useTranslation();
  return (
    <SettingsPanel
      level="user"
      title={t('settings.general_title', 'General')}
      subtitle={t(
        'settings.general_subtitle',
        'Interface language, region, units, theme and date format.',
      )}
      icon={<SlidersHorizontal className="w-8 h-8" />}
      onlyKeys={GENERAL_SETTING_KEYS}
    />
  );
};

export default GeneralSettings;
