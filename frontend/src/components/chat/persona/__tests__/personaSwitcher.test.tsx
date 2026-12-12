import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { axe } from 'jest-axe';

import '../../../../i18n';
import type { Persona, PersonaDefault } from '../../../../api/personas';
import {
  PersonaControllerContext,
  type PersonaController,
} from '../usePersonaController';
import { HealthPersonaSwitcher } from '../HealthPersonaSwitcher';
import { PersonaPendingStrip } from '../PersonaPendingStrip';

function persona(overrides: Partial<Persona> & Pick<Persona, 'id' | 'name'>): Persona {
  return {
    key: overrides.id,
    seed_key: null,
    scope: 'system',
    tenant_id: null,
    user_id: null,
    description: '',
    icon: 'sparkles',
    accent: 'neutral',
    status: 'published',
    copyable: true,
    forked_from_id: null,
    current_version_id: 'v1',
    created_at: null,
    updated_at: null,
    current_version: {
      id: 'v1',
      version: 1,
      default_locale: 'en',
      prompt_template: '',
      template_engine: 'restricted',
      response_language: 'auto',
      language_notes: '',
      variables_schema: {},
      generation_config: {},
      content_hash: 'h',
      published_at: '2026-01-01T00:00:00Z',
      created_at: '2026-01-01T00:00:00Z',
      tool_rules: [],
      skill_defaults: [],
    },
    ...overrides,
  };
}

const general = persona({
  id: 'general',
  name: 'General assistant',
  description: 'Balanced general help.',
});
const ward = persona({
  id: 'ward',
  name: 'Ward handoff',
  description: 'Read-only handoff.',
  current_version: {
    ...general.current_version!,
    id: 'v2',
    response_language: 'el',
    tool_rules: [{ tool_key: 'get_recent_labs', mode: 'deny' }],
  },
});
const mine = persona({
  id: 'mine',
  name: 'Interview coach',
  description: 'Blunt interview practice.',
  scope: 'user',
  tenant_id: 'tenant-1',
  user_id: 'user-1',
  current_version: {
    ...general.current_version!,
    id: 'v3',
    response_language: 'de',
    tool_rules: [],
  },
});

function makeController(overrides: Partial<PersonaController> = {}): PersonaController {
  const personas = overrides.personas ?? [general, ward, mine];
  const defaultPersona: PersonaDefault = overrides.defaultPersona ?? {
    scope: 'system',
    persona_id: general.id,
    locked: false,
  };
  const activeId = overrides.activeId !== undefined ? overrides.activeId : general.id;
  const pendingId = overrides.pendingId !== undefined ? overrides.pendingId : null;
  const nameOf = (id: string | null) =>
    id === null ? null : (personas.find((row) => row.id === id)?.name ?? null);
  return {
    enabled: true,
    loading: false,
    personas,
    defaultPersona,
    activeId,
    activeName: nameOf(activeId),
    pendingId,
    pendingName: nameOf(pendingId),
    switching: false,
    offline: false,
    blocked: false,
    listError: null,
    switchError: null,
    switchErrorCode: null,
    openSignal: 0,
    requestOpen: vi.fn(),
    reload: vi.fn(async () => undefined),
    select: vi.fn(async () => undefined),
    undo: vi.fn(async () => undefined),
    makeDefault: vi.fn(async () => undefined),
    selectDefault: vi.fn(async () => undefined),
    dismissSwitchError: vi.fn(),
    beforeSend: vi.fn(async () => ({ ok: true })),
    resetForNewChat: vi.fn(),
    ...overrides,
  };
}

function renderSwitcher(controller: PersonaController) {
  const result = render(
    <PersonaControllerContext.Provider value={controller}>
      <HealthPersonaSwitcher surface="page" />
      <PersonaPendingStrip
        onSwitchDefault={() => void controller.selectDefault()}
        onOpen={() => controller.requestOpen()}
      />
    </PersonaControllerContext.Provider>,
  );
  return { ...result, controller };
}

async function openPicker() {
  const user = userEvent.setup();
  await user.click(
    screen.getByRole('button', { name: /Persona: General assistant\. Change persona/ }),
  );
  return { user, dialog: screen.getByRole('dialog', { name: 'Choose a persona' }) };
}

describe('persona switcher adapter (plan 87c T4)', () => {
  it('renders the active persona on a named trigger and groups the visible scopes', async () => {
    renderSwitcher(makeController());
    const trigger = screen.getByRole('button', {
      name: /Persona: General assistant\. Change persona/,
    });
    expect(trigger).toHaveTextContent('General assistant');
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog');

    const { dialog } = await openPicker();
    expect(
      within(dialog).getByText(/A persona changes how the assistant replies here/),
    ).toBeInTheDocument();
    expect(within(dialog).getAllByText('Yours').length).toBeGreaterThan(0);
    expect(within(dialog).getAllByText('System').length).toBeGreaterThan(0);
    const current = within(dialog).getByRole('button', {
      name: 'General assistant — System',
    });
    expect(current).toHaveAttribute('aria-current', 'true');
    expect(within(dialog).getByText('Read-only handoff.')).toBeInTheDocument();
    expect(within(dialog).getByText('Replies in Ελληνικά')).toBeInTheDocument();
  });

  it('keeps the active persona and shows Pending on the trigger', () => {
    renderSwitcher(makeController({ pendingId: ward.id }));
    const trigger = screen.getByRole('button', {
      name: /Persona: General assistant\. Change persona/,
    });
    expect(trigger).toHaveTextContent('General assistant');
    expect(trigger).toHaveTextContent('Pending');
    expect(trigger.getAttribute('aria-label')).toContain('Pending: Ward handoff');
    expect(screen.getByTestId('persona-pending-strip')).toHaveTextContent(
      'Ward handoff will reply from your next message',
    );
  });

  it('search matches name, description and reply language; no match names the query and Clear restores', async () => {
    renderSwitcher(makeController());
    const { user, dialog } = await openPicker();
    const search = within(dialog).getByRole('textbox', { name: 'Search personas' });

    await user.type(search, 'read-only');
    expect(
      within(dialog).getByRole('button', { name: 'Ward handoff — System' }),
    ).toBeInTheDocument();
    expect(
      within(dialog).queryByRole('button', { name: 'General assistant — System' }),
    ).not.toBeInTheDocument();

    await user.clear(search);
    await user.type(search, 'Deutsch');
    expect(
      within(dialog).getByRole('button', { name: 'Interview coach — Yours' }),
    ).toBeInTheDocument();

    await user.clear(search);
    await user.type(search, 'zzz-nope');
    expect(within(dialog).getByText(/No personas match/)).toHaveTextContent('zzz-nope');
    const clearButtons = within(dialog).getAllByRole('button', { name: 'Clear' });
    await user.click(clearButtons[clearButtons.length - 1]);
    expect(
      within(dialog).getByRole('button', { name: 'General assistant — System' }),
    ).toBeInTheDocument();
  });

  it('selects a persona through the controller', async () => {
    const controller = makeController();
    renderSwitcher(controller);
    const { user, dialog } = await openPicker();
    await user.click(
      within(dialog).getByRole('button', { name: 'Ward handoff — System' }),
    );
    expect(controller.select).toHaveBeenCalledWith('ward');
  });

  it('offers Make default on a non-default row and hides it on the default row', async () => {
    const controller = makeController();
    renderSwitcher(controller);
    const { user, dialog } = await openPicker();
    await user.click(
      within(dialog).getByRole('button', { name: 'Make Ward handoff the default' }),
    );
    expect(controller.makeDefault).toHaveBeenCalledWith('ward');
    expect(
      within(dialog).queryByRole('button', {
        name: 'Make General assistant the default',
      }),
    ).not.toBeInTheDocument();
  });

  it('disables the trigger offline with a reconnect reason', async () => {
    renderSwitcher(makeController({ offline: true }));
    const trigger = screen.getByRole('button', {
      name: /Persona: General assistant\. Change persona/,
    });
    expect(trigger).toBeDisabled();
    expect(trigger).toHaveAttribute('title', 'Reconnect to change persona');

    const user = userEvent.setup();
    await user.click(trigger);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('shows a list error with Retry', async () => {
    const controller = makeController({ listError: 'Could not load personas.' });
    renderSwitcher(controller);
    const user = userEvent.setup();
    await user.click(
      screen.getByRole('button', { name: /Persona: General assistant/ }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Choose a persona' });
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Could not load personas.');
    await user.click(within(dialog).getByRole('button', { name: 'Retry' }));
    expect(controller.reload).toHaveBeenCalledTimes(1);
  });

  it('renders the empty state when no personas are visible', async () => {
    renderSwitcher(makeController({ personas: [], activeId: null, defaultPersona: null }));
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Choose a persona' }));
    expect(screen.getByText('No personas available')).toBeInTheDocument();
  });

  it('renders the loading skeleton with aria-busy', async () => {
    renderSwitcher(makeController({ loading: true }));
    const user = userEvent.setup();
    await user.click(
      screen.getByRole('button', { name: /Persona: General assistant/ }),
    );
    expect(screen.getByText('Loading personas…')).toBeInTheDocument();
    expect(
      document.querySelector('[data-as="persona-picker-loading"]'),
    ).toHaveAttribute('aria-busy', 'true');
  });

  it('offers Switch to default on a forbidden selection', async () => {
    const controller = makeController({
      switchError: "You don't have access to this persona.",
      switchErrorCode: 'persona_forbidden',
    });
    renderSwitcher(controller);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent("You don't have access to this persona.");
    await userEvent.setup().click(screen.getByRole('button', { name: 'Switch to default' }));
    expect(controller.selectDefault).toHaveBeenCalledTimes(1);
  });

  it('uses the sanctioned popover width so it fits at 320 px', async () => {
    renderSwitcher(makeController());
    const { dialog } = await openPicker();
    expect(dialog.className).toContain('w-[min(22.5rem,calc(100vw_-_2rem))]');
    expect(dialog.className).toContain('max-h-[min(70vh,520px)]');
  });

  it('has no axe violations with the picker open', async () => {
    const { container } = renderSwitcher(makeController());
    await openPicker();
    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });
});
