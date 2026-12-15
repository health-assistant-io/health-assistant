import { useTranslation } from 'react-i18next';
import { Palette } from 'lucide-react';
import { SettingsPanel } from '../../components/settings/SettingsPanel';
import { GENERAL_SETTING_KEYS } from '../../config/settingsSections';

/**
 * User Appearance & Visualization (plan 82 H2): the display preferences that
 * remain after General takes language, units, theme and date format. This route
 * is kept — the rail entry is real, so redirecting it would create a dead link.
 */
const AppearanceSettings: React.FC = () => {
  const { t } = useTranslation();
  return (
    <SettingsPanel
      level="user"
      title={t('settings.appearance_short', 'Appearance & Visualization')}
      subtitle={t('settings.appearance_subtitle', 'Personal preferences. Override the defaults set by your organization.')}
      icon={<Palette className="w-8 h-8" />}
      excludeKeys={GENERAL_SETTING_KEYS}
    />
  );
};

export default AppearanceSettings;
