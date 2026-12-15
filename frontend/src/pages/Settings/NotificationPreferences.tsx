import { useTranslation } from 'react-i18next';
import { Bell } from 'lucide-react';

import { PageHeader } from '../../components/ui/PageHeader';
import { NotificationSettings } from '../../components/notifications/NotificationSettings';

/** User notification preferences (plan 84): the settings home for channels,
 * quiet hours and per-kind routing. The Notification Center keeps the inbox,
 * rules, reminders and admin surfaces. */
export default function NotificationPreferences() {
  const { t } = useTranslation();
  return (
    <div className="space-y-6">
      <PageHeader
        title={t('notifications.settings_tab', 'Notification settings')}
        subtitle={t('notifications.settings_subtitle', 'Choose how and when Health Assistant notifies you.')}
        icon={<Bell className="h-8 w-8" />}
      />
      <NotificationSettings />
    </div>
  );
}
