import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import PatientList from './PatientList';
import { useAuthStore } from '../../store/slices/authSlice';
import { usePatientStore } from '../../store/slices/patientSlice';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock('../../services/patientService', () => ({
  listPatients: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  deletePatient: vi.fn(),
  updatePatient: vi.fn().mockResolvedValue({}),
}));

vi.mock('../../components/patients/PatientFormWizard', () => ({
  PatientFormWizard: ({ isOpen }: { isOpen: boolean }) =>
    isOpen ? <div data-testid="patient-create-modal" /> : null,
}));

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <PatientList />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  useAuthStore.setState({
    user: { id: 'user-1', email: 'member@example.test', role: 'USER', settings: {} },
  });
  usePatientStore.setState({ patients: [], currentPatient: null });
});

describe('PatientList create/link intent (BUG-019)', () => {
  it('opens the create modal for ?new=patient', async () => {
    renderAt('/patients?new=patient');
    expect(await screen.findByTestId('patient-create-modal')).toBeInTheDocument();
  });

  it('opens the link flow, not the create modal, for ?link=patient', async () => {
    renderAt('/patients?link=patient');
    expect(await screen.findByText('patients.link_title')).toBeInTheDocument();
    expect(screen.queryByTestId('patient-create-modal')).not.toBeInTheDocument();
  });
});
