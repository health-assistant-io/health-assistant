import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown) => {
    if (typeof opts === 'string') return opts;
    let value = String(key).split('.').pop() ?? key;
    if (opts && typeof opts === 'object') {
      value = value.replace(/\{\{(\w+)\}\}/g, (_m, name: string) =>
        String((opts as Record<string, unknown>)[name] ?? `{{${name}}}`)
      );
    }
    return value;
  };
  return {
    useTranslation: () => ({ t, i18n: { language: 'en' } }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

const { getTriggersMock, createTriggerMock, deleteTriggerMock } = vi.hoisted(() => ({
  getTriggersMock: vi.fn(),
  createTriggerMock: vi.fn(),
  deleteTriggerMock: vi.fn(),
}));

vi.mock('../../../store/slices/uiSlice', () => {
  const state = {
    showConfirmation: (options: { onConfirm: () => void }) => options.onConfirm(),
  };
  const useUIStore = (selector?: (value: typeof state) => unknown) =>
    selector ? selector(state) : state;
  return { useUIStore };
});

vi.mock('../../../services/notificationService', () => ({
  notificationService: {
    getTriggers: (...args: unknown[]) => getTriggersMock(...args),
    createTrigger: (...args: unknown[]) => createTriggerMock(...args),
    deleteTrigger: (...args: unknown[]) => deleteTriggerMock(...args),
  },
}));

import { usePatientStore } from '../../../store/slices/patientSlice';
import { MedicationReminders } from '../MedicationReminders';
import type { NotificationTrigger } from '../../../services/notificationService';

const MEDICATION_ID = 'med-1';

const medicationTrigger: NotificationTrigger = {
  id: 'trig-1',
  patient_id: 'p1',
  trigger_type: 'RECURRING',
  notification_type: 'MEDICATION_REMINDER',
  config: { at: '08:00', days: ['mon', 'wed'] },
  title: 'Time to take Aspirin',
  enabled: true,
  reference_id: MEDICATION_ID,
};

const otherMedicationTrigger: NotificationTrigger = {
  id: 'trig-2',
  patient_id: 'p1',
  trigger_type: 'RECURRING',
  notification_type: 'MEDICATION_REMINDER',
  config: { at: '21:00', days: ['sun'] },
  title: 'Time to take Ibuprofen',
  enabled: true,
  reference_id: 'other-med',
};

function renderReminders() {
  return render(<MedicationReminders medicationId={MEDICATION_ID} medicationName="Aspirin" />);
}

describe('MedicationReminders (BUG-005)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getTriggersMock.mockResolvedValue([]);
    createTriggerMock.mockResolvedValue({ id: 'trig-new' });
    deleteTriggerMock.mockResolvedValue({ status: 'ok' });
    usePatientStore.setState({
      currentPatient: { id: 'p1', name: { family: 'Doe', given: ['Jane'] }, gender: 'female' },
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders only the triggers for this medication with time, days and active state', async () => {
    getTriggersMock.mockResolvedValue([medicationTrigger, otherMedicationTrigger]);

    renderReminders();

    expect(await screen.findByText('Time to take Aspirin')).toBeInTheDocument();
    expect(screen.getByText(/08:00/)).toBeInTheDocument();
    expect(screen.getByText(/mon, wed/)).toBeInTheDocument();
    expect(screen.getByText('active')).toBeInTheDocument();
    // Triggers belonging to another medication are not shown.
    expect(screen.queryByText('Time to take Ibuprofen')).not.toBeInTheDocument();
  });

  it('never renders the fake "Daily Routine" placeholder card', async () => {
    getTriggersMock.mockResolvedValue([medicationTrigger]);

    renderReminders();

    await screen.findByText('Time to take Aspirin');
    expect(screen.queryByText('Daily Routine')).not.toBeInTheDocument();
    expect(screen.queryByText(/Mon, Wed, Fri at 09:00 AM/)).not.toBeInTheDocument();
  });

  it('shows the empty state when the medication has no reminders', async () => {
    getTriggersMock.mockResolvedValue([]);

    renderReminders();

    expect(await screen.findByText('no_active_reminders')).toBeInTheDocument();
    expect(screen.queryByText('Daily Routine')).not.toBeInTheDocument();
  });

  it('creates a reminder through the trigger service', async () => {
    getTriggersMock.mockResolvedValue([]);
    const user = userEvent.setup();

    renderReminders();

    await user.click(await screen.findByRole('button', { name: 'add_reminder' }));
    await user.click(screen.getByRole('button', { name: 'save' }));

    await waitFor(() => expect(createTriggerMock).toHaveBeenCalledTimes(1));
    expect(createTriggerMock).toHaveBeenCalledWith(
      expect.objectContaining({
        patient_id: 'p1',
        notification_type: 'MEDICATION_REMINDER',
        trigger_type: 'RECURRING',
        reference_id: MEDICATION_ID,
        config: expect.objectContaining({
          at: '09:00',
          days: expect.arrayContaining(['mon', 'wed', 'fri']),
        }),
      })
    );
  });

  it('deletes a reminder through the trigger service', async () => {
    getTriggersMock.mockResolvedValue([medicationTrigger]);
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const user = userEvent.setup();

    renderReminders();

    await user.click(await screen.findByRole('button', { name: 'delete_reminder' }));

    await waitFor(() => expect(deleteTriggerMock).toHaveBeenCalledWith('trig-1'));
    await waitFor(() => expect(screen.queryByText('Time to take Aspirin')).not.toBeInTheDocument());
  });
});
