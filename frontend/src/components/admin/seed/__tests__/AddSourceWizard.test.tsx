import { useState } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AddSourceWizard } from '../AddSourceWizard';
import { createSeedSource, syncSeedSource, uploadSeedPack } from '../../../../services/seedSourcesService';

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown) => {
    if (typeof opts === 'string') return opts;
    if (opts && typeof opts === 'object' && 'defaultValue' in (opts as object)) {
      return String((opts as { defaultValue: string }).defaultValue);
    }
    return key;
  };
  return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

vi.mock('react-toastify', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock('../../../../services/seedSourcesService', async (importOriginal) => {
  const actual = await importOriginal<
    typeof import('../../../../services/seedSourcesService')
  >();
  return {
    ...actual,
    createSeedSource: vi.fn(async () => ({ id: 'src-new' }) as never),
    syncSeedSource: vi.fn(async () => ({}) as never),
    uploadSeedPack: vi.fn(async () => ({}) as never),
  };
});

const mockedCreate = vi.mocked(createSeedSource);
const mockedSync = vi.mocked(syncSeedSource);
const mockedUpload = vi.mocked(uploadSeedPack);

beforeEach(() => {
  vi.clearAllMocks();
});

describe('AddSourceWizard', () => {
  it('offers the secret slot for git and registry sources, not for file', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);

    expect(screen.queryByLabelText(/Credential slot/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'git' }));
    expect(screen.getByLabelText(/Credential slot/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'registry' }));
    expect(screen.getByLabelText(/Credential slot/)).toBeInTheDocument();
  });

  it('hides the priority control for git and registry sources', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);

    expect(screen.getByLabelText('Priority')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'git' }));
    expect(screen.queryByLabelText('Priority')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'registry' }));
    expect(screen.queryByLabelText('Priority')).not.toBeInTheDocument();
  });

  it('prefills the official repository URL, ref and subpath', async () => {
    const user = userEvent.setup();
    render(
      <AddSourceWizard
        open
        onOpenChange={() => {}}
        canChooseScope
        official={{
          uri: 'https://github.com/health-assistant-io/health-assistant-seeds',
          refSpec: 'v2026.12.10.1',
          subpath: 'packs/neuronection/health-core-catalog',
        }}
        onCreated={() => {}}
      />,
    );
    await user.click(screen.getByRole('button', { name: 'git' }));
    await user.click(screen.getByRole('button', { name: 'Use official repository' }));
    expect(screen.getByLabelText(/URL/)).toHaveValue(
      'https://github.com/health-assistant-io/health-assistant-seeds',
    );
    expect(screen.getByLabelText(/Ref \(/)).toHaveValue('v2026.12.10.1');
    expect(screen.getByLabelText(/Subpath/)).toHaveValue('packs/neuronection/health-core-catalog');
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() =>
      expect(mockedCreate).toHaveBeenCalledWith(
        expect.objectContaining({
          kind: 'git',
          uri: 'https://github.com/health-assistant-io/health-assistant-seeds',
          ref_spec: 'v2026.12.10.1',
          subpath: 'packs/neuronection/health-core-catalog',
        }),
      ),
    );
  });

  it('offers operator import only for a system-scope file or git source', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);

    expect(screen.getByLabelText(/Operator import/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'registry' }));
    expect(screen.queryByLabelText(/Operator import/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'git' }));
    expect(screen.getByLabelText(/Operator import/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'tenant' }));
    expect(screen.queryByLabelText(/Operator import/)).not.toBeInTheDocument();
  });

  it('never offers operator import to a tenant admin', () => {
    render(
      <AddSourceWizard
        open
        onOpenChange={() => {}}
        canChooseScope={false}
        onCreated={() => {}}
      />,
    );
    expect(screen.queryByLabelText(/Operator import/)).not.toBeInTheDocument();
  });

  it('sends operator_import for a checked system file source', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);

    await user.click(screen.getByLabelText(/Operator import/));
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() =>
      expect(mockedCreate).toHaveBeenCalledWith(
        expect.objectContaining({ kind: 'file', operator_import: true }),
      ),
    );
  });

  it('sends auth_secret_ref for a registry source', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);
    await user.click(screen.getByRole('button', { name: 'registry' }));
    await user.type(screen.getByLabelText(/URL/), 'https://registry.example.com/pack.zip');
    await user.type(screen.getByLabelText(/Credential slot/), 'registry-read');
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() =>
      expect(mockedCreate).toHaveBeenCalledWith(
        expect.objectContaining({
          kind: 'registry',
          uri: 'https://registry.example.com/pack.zip',
          auth_secret_ref: 'registry-read',
        }),
      ),
    );
  });

  it('syncs a git source right after registering it', async () => {
    const user = userEvent.setup();
    const onCreated = vi.fn();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={onCreated} />);
    await user.click(screen.getByRole('button', { name: 'git' }));
    await user.type(screen.getByLabelText(/URL/), 'https://github.com/org/seeds');
    await user.type(screen.getByLabelText(/Ref \(/), 'v2026.12.10.1');
    await user.type(screen.getByLabelText(/Subpath/), 'packs/core');
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() => expect(mockedSync).toHaveBeenCalledWith('src-new'));
    expect(onCreated).toHaveBeenCalledWith('src-new');
  });

  it('reuses the registered source when retrying after a failed sync', async () => {
    mockedSync.mockRejectedValueOnce(new Error('boom'));
    const user = userEvent.setup();
    const onCreated = vi.fn();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={onCreated} />);
    await user.click(screen.getByRole('button', { name: 'git' }));
    await user.type(screen.getByLabelText(/URL/), 'https://github.com/org/seeds');
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() => expect(mockedSync).toHaveBeenCalledTimes(1));
    expect(onCreated).toHaveBeenCalledWith('src-new');

    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() => expect(mockedSync).toHaveBeenCalledTimes(2));
    expect(mockedCreate).toHaveBeenCalledTimes(1);
  });

  it('locks fields after creation and resets the registered source on Cancel', async () => {
    mockedSync.mockRejectedValueOnce(new Error('boom'));
    mockedCreate
      .mockResolvedValueOnce({ id: 'src-first' } as never)
      .mockResolvedValueOnce({ id: 'src-second' } as never);
    const user = userEvent.setup();
    function Host() {
      const [open, setOpen] = useState(true);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            Reopen
          </button>
          <AddSourceWizard
            open={open}
            onOpenChange={setOpen}
            canChooseScope
            onCreated={() => {}}
          />
        </>
      );
    }
    render(<Host />);
    await user.click(screen.getByRole('button', { name: 'git' }));
    await user.type(screen.getByLabelText(/URL/), 'https://github.com/org/first');
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() => expect(mockedSync).toHaveBeenCalledWith('src-first'));
    expect(screen.getByLabelText(/URL/)).toBeDisabled();

    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByLabelText(/URL/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Reopen' }));
    await user.click(screen.getByRole('button', { name: 'git' }));
    await user.type(screen.getByLabelText(/URL/), 'https://github.com/org/second');
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(2));
    expect(mockedCreate.mock.calls[1][0]).toEqual(
      expect.objectContaining({ uri: 'https://github.com/org/second' }),
    );
    await vi.waitFor(() => expect(mockedSync).toHaveBeenCalledWith('src-second'));
  });

  it('syncs a registry source right after registering it', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);
    await user.click(screen.getByRole('button', { name: 'registry' }));
    await user.type(screen.getByLabelText(/URL/), 'https://registry.example.com/pack.zip');
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() => expect(mockedSync).toHaveBeenCalledWith('src-new'));
  });

  it('renders a scrollable body region so the footer never overlaps the file input', () => {
    const { baseElement } = render(
      <AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />,
    );
    const body = baseElement.querySelector('[data-as="panel-modal-body"]');
    expect(body).not.toBeNull();
    expect(body!.className).toContain('overflow-y-auto');
  });

  it('keeps the file input enabled after a failed upload so it can be replaced and retried', async () => {
    mockedUpload
      .mockRejectedValueOnce(new Error('PACK_INVALID'))
      .mockResolvedValueOnce({ id: 'ver-1' } as never);
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);

    const input = screen.getByLabelText('First pack (optional now)');
    expect(input).toBeInstanceOf(HTMLInputElement);
    const first = new File(['{"items":[]}'], 'allergies.json', { type: 'application/json' });
    await user.upload(input as HTMLInputElement, first);
    await user.click(screen.getByRole('button', { name: 'Register & upload pack' }));

    await vi.waitFor(() => expect(mockedUpload).toHaveBeenCalledTimes(1));
    await vi.waitFor(() => expect(input).toBeEnabled());

    const second = new File(['{"items":[]}'], 'medications.json', { type: 'application/json' });
    await user.upload(input as HTMLInputElement, second);
    await user.click(screen.getByRole('button', { name: 'Register & upload pack' }));

    await vi.waitFor(() => expect(mockedUpload).toHaveBeenCalledTimes(2));
    expect(mockedCreate).toHaveBeenCalledTimes(1);
    expect(mockedUpload.mock.calls[1][0]).toBe('src-new');
    expect(mockedUpload.mock.calls[1][1]).toBe(second);
  });

  it('does not sync an empty file source', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);
    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() => expect(mockedCreate).toHaveBeenCalled());
    expect(mockedSync).not.toHaveBeenCalled();
  });

  it('defaults the priority into the scope band when the scope flips', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);

    expect(screen.getByLabelText('Priority')).toHaveValue(100);
    await user.click(screen.getByRole('button', { name: 'tenant' }));
    expect(screen.getByLabelText('Priority')).toHaveValue(250);
    await user.click(screen.getByRole('button', { name: 'system' }));
    expect(screen.getByLabelText('Priority')).toHaveValue(100);
  });

  it('keeps a typed priority when the scope flips', async () => {
    const user = userEvent.setup();
    render(<AddSourceWizard open onOpenChange={() => {}} canChooseScope onCreated={() => {}} />);
    await user.clear(screen.getByLabelText('Priority'));
    await user.type(screen.getByLabelText('Priority'), '42');
    await user.click(screen.getByRole('button', { name: 'tenant' }));
    expect(screen.getByLabelText('Priority')).toHaveValue(42);
  });

  it('defaults a tenant admin into the tenant band when the scope is not choosable', async () => {
    const user = userEvent.setup();
    render(
      <AddSourceWizard
        open
        onOpenChange={() => {}}
        canChooseScope={false}
        onCreated={() => {}}
      />,
    );

    expect(screen.getByLabelText('Priority')).toHaveValue(250);
    expect(screen.getByText(/tenant band: 200–999/)).toBeInTheDocument();
    expect(screen.queryByText(/system band: 0–199/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'tenant' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Register source' }));
    await vi.waitFor(() =>
      expect(mockedCreate).toHaveBeenCalledWith(
        expect.objectContaining({ kind: 'file', priority: 250 }),
      ),
    );
    expect(mockedCreate.mock.calls[0][0]).not.toHaveProperty('scope');
  });
});
