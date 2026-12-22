import React from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';
import { usePatientStore } from '../../store/slices/patientSlice';
import { getPatient } from '../../services/patientService';

interface PatientContextBannerProps {
  /** Patient id attached to the loaded record. */
  recordPatientId?: string | null;
  /** Optional pre-resolved display name for the record patient. */
  patientName?: string | null;
}

function displayName(patient: any): string {
  if (!patient) return '';
  if (typeof patient.name === 'string') return patient.name;
  const given = Array.isArray(patient.name?.given) ? patient.name.given.join(' ') : '';
  const family = patient.name?.family ?? '';
  return `${given} ${family}`.trim();
}

/**
 * Persistent guard shown when a deep-linked record belongs to a patient other
 * than the active chart. Prevents a record from silently rendering under the
 * wrong patient header.
 */
export const PatientContextBanner: React.FC<PatientContextBannerProps> = ({
  recordPatientId,
  patientName,
}) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { currentPatient, patients, setCurrentPatient } = usePatientStore();
  const [resolvedName, setResolvedName] = React.useState<string>('');
  const [switching, setSwitching] = React.useState(false);

  const mismatch = !!recordPatientId && !!currentPatient && recordPatientId !== currentPatient.id;

  React.useEffect(() => {
    if (!mismatch || !recordPatientId) return;
    if (patientName) {
      setResolvedName(patientName);
      return;
    }
    const local = patients.find((p) => p.id === recordPatientId);
    if (local) {
      setResolvedName(displayName(local));
      return;
    }
    let cancelled = false;
    getPatient(recordPatientId)
      .then((p: any) => {
        if (!cancelled) setResolvedName(displayName(p));
      })
      .catch(() => {
        if (!cancelled) setResolvedName('');
      });
    return () => {
      cancelled = true;
    };
  }, [mismatch, recordPatientId, patientName, patients]);

  if (!mismatch) return null;

  const handleSwitch = async () => {
    if (!recordPatientId) return;
    setSwitching(true);
    try {
      const local = patients.find((p) => p.id === recordPatientId);
      const target = local ?? (await getPatient(recordPatientId));
      if (target) {
        setCurrentPatient(target as any);
      }
    } catch {
      navigate(`/patients/${recordPatientId}`);
    } finally {
      setSwitching(false);
    }
  };

  const label = resolvedName || t('common.another_patient', { defaultValue: 'another patient' });

  return (
    <div
      role="alert"
      data-testid="patient-context-banner"
      className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200"
    >
      <div className="flex min-w-0 items-center gap-2">
        <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
        <span className="font-semibold">
          {t('common.viewing_other_patient', {
            defaultValue: 'Viewing record for {{name}}',
            name: label,
          })}
        </span>
      </div>
      <button
        type="button"
        onClick={handleSwitch}
        disabled={switching}
        className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-amber-700 disabled:opacity-60"
      >
        {t('common.switch_patient', { defaultValue: 'Switch to this patient' })}
      </button>
    </div>
  );
};
