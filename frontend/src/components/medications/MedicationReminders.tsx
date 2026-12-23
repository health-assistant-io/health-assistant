import { useState, useEffect, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { Bell, Plus, Trash2, Clock, Calendar, ShieldCheck } from 'lucide-react';
import { notificationService, NotificationTrigger } from '../../services/notificationService';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useUIStore } from '../../store/slices/uiSlice';

interface Props {
  medicationId: string;
  medicationName: string;
}

const ALL_DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const;

const DAY_LABEL_KEYS: Record<string, string> = {
  mon: 'medications.calendar.days.mon',
  tue: 'medications.calendar.days.tue',
  wed: 'medications.calendar.days.wed',
  thu: 'medications.calendar.days.thu',
  fri: 'medications.calendar.days.fri',
  sat: 'medications.calendar.days.sat',
  sun: 'medications.calendar.days.sun',
};

export function MedicationReminders({ medicationId, medicationName }: Props) {
  const { t } = useTranslation();
  const { currentPatient } = usePatientStore();
  const showConfirmation = useUIStore((state) => state.showConfirmation);
  const [triggers, setTriggers] = useState<NotificationTrigger[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showAddForm, setShowAddForm] = useState(false);

  // Form state
  const [time, setTime] = useState('09:00');
  const [days, setDays] = useState<string[]>([...ALL_DAYS]);

  const loadTriggers = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const fetched = await notificationService.getTriggers(currentPatient?.id);
      const forThisMedication = (Array.isArray(fetched) ? fetched : []).filter(
        (trigger) => trigger.reference_id === medicationId
      );
      setTriggers(forThisMedication);
    } catch (err) {
      console.error('Failed to load medication reminders:', err);
      setError(t('medications.reminder_load_failed'));
      setTriggers([]);
    } finally {
      setLoading(false);
    }
  }, [currentPatient?.id, medicationId, t]);

  useEffect(() => {
    loadTriggers();
  }, [loadTriggers]);

  const dayLabel = (day: string) => {
    const key = DAY_LABEL_KEYS[day];
    return key ? t(key) : day;
  };

  const daysSummary = (triggerDays?: string[]) => {
    if (!triggerDays || triggerDays.length === 0 || triggerDays.length === ALL_DAYS.length) {
      return t('medications.reminder_every_day');
    }
    return triggerDays.map(dayLabel).join(', ');
  };

  const handleAddTrigger = async () => {
    if (!currentPatient?.id) {
      setError(t('medications.reminder_no_patient'));
      return;
    }
    if (days.length === 0) {
      setError(t('medications.reminder_pick_day'));
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await notificationService.createTrigger({
        patient_id: currentPatient.id,
        title: t('medications.reminder_notification_title', { name: medicationName }),
        body: t('medications.reminder_notification_body', { name: medicationName }),
        notification_type: 'MEDICATION_REMINDER',
        trigger_type: 'RECURRING',
        config: {
          at: time,
          days,
          medication_id: medicationId,
          medication_name: medicationName,
        },
        reference_id: medicationId,
      });
      setShowAddForm(false);
      await loadTriggers();
    } catch (err) {
      console.error('Failed to create reminder:', err);
      setError(t('medications.reminder_create_failed'));
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteTrigger = (trigger: NotificationTrigger) => {
    showConfirmation({
      title: t('common.delete'),
      message: t('medications.reminder_delete_confirm'),
      confirmLabel: t('common.delete'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        setDeletingId(trigger.id);
        setError(null);
        try {
          await notificationService.deleteTrigger(trigger.id);
          setTriggers((prev) => prev.filter((item) => item.id !== trigger.id));
        } catch (err) {
          console.error('Failed to delete reminder:', err);
          setError(t('medications.reminder_delete_failed'));
        } finally {
          setDeletingId(null);
        }
      },
    });
  };

  return (
    <div className="bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border p-4 sm:p-6 mt-6">
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-lg font-bold text-brand-navy dark:text-dark-text flex items-center">
          <Bell className="w-5 h-5 mr-2 text-indigo-500" />
          {t('common.smart_reminders')}
        </h2>
        <button
          type="button"
          onClick={() => setShowAddForm((prev) => !prev)}
          aria-label={t('medications.add_reminder')}
          title={t('medications.add_reminder')}
          className="p-1.5 bg-indigo-50 dark:bg-indigo-900/20 text-indigo-600 dark:text-indigo-400 rounded-lg hover:bg-indigo-100 transition-colors"
        >
          <Plus className="w-4 h-4" />
        </button>
      </div>

      {showAddForm && (
        <div className="mb-6 p-4 bg-gray-50 dark:bg-dark-bg rounded-xl border border-gray-100 dark:border-dark-border space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label
                htmlFor="medication-reminder-time"
                className="block text-xs font-bold text-gray-400 uppercase mb-2"
              >
                {t('common.reminder_time')}
              </label>
              <div className="relative">
                <Clock className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
                <input
                  id="medication-reminder-time"
                  type="time"
                  value={time}
                  onChange={(e) => setTime(e.target.value)}
                  className="w-full pl-10 pr-4 py-2 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border rounded-lg text-sm"
                />
              </div>
            </div>
            <div>
              <span className="block text-xs font-bold text-gray-400 uppercase mb-2">
                {t('common.reminder_days')}
              </span>
              <div className="flex flex-wrap gap-1" role="group" aria-label={t('common.reminder_days')}>
                {ALL_DAYS.map((day) => {
                  const selected = days.includes(day);
                  return (
                    <button
                      key={day}
                      type="button"
                      aria-pressed={selected}
                      onClick={() =>
                        setDays((prev) =>
                          prev.includes(day) ? prev.filter((d) => d !== day) : [...prev, day]
                        )
                      }
                      className={`px-2 py-1 text-[10px] font-bold rounded-md border transition-all ${
                        selected
                          ? 'bg-indigo-600 border-indigo-600 text-white'
                          : 'bg-white dark:bg-dark-surface border-gray-200 dark:border-dark-border text-gray-400'
                      }`}
                    >
                      {dayLabel(day)}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
          <div className="flex justify-end space-x-2">
            <button
              type="button"
              onClick={() => setShowAddForm(false)}
              className="px-4 py-2 text-sm font-semibold text-gray-500 hover:text-gray-700"
            >
              {t('common.cancel')}
            </button>
            <button
              type="button"
              onClick={handleAddTrigger}
              disabled={saving}
              className="px-4 py-2 bg-indigo-600 text-white rounded-lg text-sm font-bold shadow-md shadow-indigo-200 hover:bg-indigo-700 disabled:opacity-50"
            >
              {saving ? t('common.saving') : t('common.save')}
            </button>
          </div>
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="mb-4 px-4 py-3 rounded-xl bg-rose-50 dark:bg-rose-900/20 border border-rose-100 dark:border-rose-900/30 text-sm text-rose-700 dark:text-rose-300"
        >
          {error}
        </div>
      )}

      <div className="space-y-3">
        {loading && triggers.length === 0 && (
          <div className="text-center py-6 text-xs text-gray-400">{t('common.loading')}</div>
        )}

        {!loading &&
          triggers.map((trigger) => {
            const triggerTime = trigger.config?.at as string | undefined;
            const triggerDays = trigger.config?.days as string[] | undefined;
            return (
              <div
                key={trigger.id}
                className="flex items-center justify-between p-3 bg-indigo-50/30 dark:bg-indigo-900/5 border border-indigo-100 dark:border-indigo-900/20 rounded-xl"
              >
                <div className="flex items-center space-x-3">
                  <div className="w-10 h-10 bg-white dark:bg-dark-surface rounded-full flex items-center justify-center text-indigo-600 shadow-xs border border-indigo-50 dark:border-indigo-900/30">
                    <Clock className="w-5 h-5" />
                  </div>
                  <div>
                    <p className="text-sm font-bold text-gray-900 dark:text-dark-text">{trigger.title}</p>
                    <p className="text-xs text-indigo-600 dark:text-indigo-400 font-medium flex items-center">
                      <Calendar className="w-3 h-3 mr-1" />
                      {triggerTime ? `${triggerTime} · ${daysSummary(triggerDays)}` : daysSummary(triggerDays)}
                    </p>
                  </div>
                </div>
                <div className="flex items-center space-x-2">
                  <div
                    className={`px-2 py-1 text-[10px] font-bold rounded-sm uppercase flex items-center ${
                      trigger.enabled
                        ? 'bg-green-100 dark:bg-green-900/30 text-green-700 dark:text-green-400'
                        : 'bg-gray-100 dark:bg-dark-bg text-gray-500 dark:text-dark-muted'
                    }`}
                  >
                    <ShieldCheck className="w-3 h-3 mr-1" />
                    {trigger.enabled ? t('common.active') : t('common.disabled')}
                  </div>
                  <button
                    type="button"
                    onClick={() => handleDeleteTrigger(trigger)}
                    disabled={deletingId === trigger.id}
                    aria-label={t('medications.delete_reminder')}
                    title={t('medications.delete_reminder')}
                    className="p-1.5 text-gray-300 hover:text-red-500 transition-colors disabled:opacity-50"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              </div>
            );
          })}

        {!loading && triggers.length === 0 && !showAddForm && (
          <div className="text-center py-6 border-2 border-dashed border-gray-100 dark:border-dark-border rounded-2xl">
            <Bell className="w-8 h-8 text-gray-200 dark:text-dark-border mx-auto mb-2" />
            <p className="text-xs text-gray-400">{t('medications.no_active_reminders')}</p>
          </div>
        )}
      </div>
    </div>
  );
}
