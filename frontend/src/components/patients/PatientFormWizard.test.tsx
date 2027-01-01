import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { PatientFormWizard } from './PatientFormWizard';
import { createPatient, updatePatient } from '../../services/patientService';
import { useAuthStore } from '../../store/slices/authSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import type { Patient } from '../../types/patient';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: unknown) => (typeof fallback === 'string' ? fallback : key),
  }),
}));

vi.mock('../../services/patientService', () => ({
  createPatient: vi.fn(),
  updatePatient: vi.fn(),
}));

vi.mock('../../services/setupService', () => ({
  getExtensionCatalog: vi.fn().mockResolvedValue({ extensions: [] }),
}));

vi.mock('../ui/DatePicker', () => ({
  DatePicker: ({ value, onChange }: { value?: string; onChange: (v: string) => void }) => (
    <input aria-label="birth-date" value={value ?? ''} onChange={(e) => onChange(e.target.value)} />
  ),
}));

const mockedCreate = vi.mocked(createPatient);
const mockedUpdate = vi.mocked(updatePatient);

function fieldInput(label: string): HTMLInputElement {
  const labelEl = screen.getByText(label);
  const input = labelEl.parentElement?.querySelector('input');
  if (!input) throw new Error(`Input for label "${label}" not found`);
  return input as HTMLInputElement;
}

async function goToContacts() {
  fireEvent.click(screen.getByRole('button', { name: /setup\.next/ }));
  await screen.findByText('Postal code');
}

describe('PatientFormWizard address line shape', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.setState({ user: null });
    usePatientStore.setState({ currentPatient: null });
    mockedCreate.mockResolvedValue({ id: 'p-new', name: { given: ['Иван'], family: 'Иванов' }, gender: 'male' } as Patient);
    mockedUpdate.mockImplementation(async (id, data) => ({ id, ...data }) as Patient);
  });

  it('wraps typed Street into FHIR line array on create', async () => {
    render(<PatientFormWizard isOpen onClose={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('First name'), { target: { value: 'Иван' } });
    fireEvent.change(screen.getByLabelText('Last name'), { target: { value: 'Иванов' } });
    await goToContacts();

    fireEvent.change(screen.getByPlaceholderText('123 Main St'), { target: { value: 'Тестовая, 1к1, кв. 2' } });
    fireEvent.change(fieldInput('City'), { target: { value: 'Москва' } });
    fireEvent.click(screen.getByRole('button', { name: 'Skip & finish' }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1));
    expect(mockedCreate).toHaveBeenCalledTimes(1);
    expect(mockedUpdate).toHaveBeenCalledWith(
      'p-new',
      expect.objectContaining({
        address: [{ line: ['Тестовая, 1к1, кв. 2'], city: 'Москва' }],
      }),
    );
  });

  it('omits line when only City is filled', async () => {
    render(<PatientFormWizard isOpen onClose={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('First name'), { target: { value: 'Иван' } });
    fireEvent.change(screen.getByLabelText('Last name'), { target: { value: 'Иванов' } });
    await goToContacts();

    fireEvent.change(fieldInput('City'), { target: { value: 'Москва' } });
    fireEvent.click(screen.getByRole('button', { name: 'Skip & finish' }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1));
    const payload = mockedUpdate.mock.calls[0][1] as { address?: Array<Record<string, unknown>> | null };
    expect(payload.address).toEqual([{ city: 'Москва' }]);
    expect(payload.address?.[0]).not.toHaveProperty('line');
  });

  it('sends address null when all address fields are empty', async () => {
    render(<PatientFormWizard isOpen onClose={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('First name'), { target: { value: 'Иван' } });
    fireEvent.change(screen.getByLabelText('Last name'), { target: { value: 'Иванов' } });
    await goToContacts();

    fireEvent.click(screen.getByRole('button', { name: 'Skip & finish' }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1));
    expect(mockedUpdate).toHaveBeenCalledWith('p-new', expect.objectContaining({ address: null }));
  });

  it('renders existing FHIR line array in Street input and saves it back as list', async () => {
    const patient = {
      id: 'p-edit',
      name: { given: ['Иван'], family: 'Иванов' },
      gender: 'male',
      address: [{ line: ['ул. Ленина', 'д. 1'], city: 'Москва' }],
    } as Patient;

    render(<PatientFormWizard isOpen patient={patient} onClose={vi.fn()} />);
    await goToContacts();

    expect((screen.getByPlaceholderText('123 Main St') as HTMLInputElement).value).toBe('ул. Ленина, д. 1');
    fireEvent.click(screen.getByRole('button', { name: /setup\.next/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'common.save' }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1));
    expect(mockedCreate).not.toHaveBeenCalled();
    expect(mockedUpdate).toHaveBeenCalledWith(
      'p-edit',
      expect.objectContaining({
        address: [{ line: ['ул. Ленина, д. 1'], city: 'Москва' }],
      }),
    );
  });
});
