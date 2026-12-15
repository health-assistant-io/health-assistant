import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { axe } from 'jest-axe';

import '../../../../i18n';
import type { Persona } from '../../../../api/personas';
import { ChatDrawer } from '../../../ui/chat';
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
    avatar: null,
    tags: [],
    default_locale: 'en',
    status: 'published',
    copyable: true,
    forked_from_id: null,
    current_version_id: 'v1',
    has_draft: false,
    draft_revision: null,
    draft_hash: null,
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
});

function controller(overrides: Partial<PersonaController> = {}): PersonaController {
  return {
    enabled: true,
    loading: false,
    personas: [general, ward],
    defaultPersona: { scope: 'system', persona_id: general.id, locked: false },
    activeId: general.id,
    activeName: general.name,
    pendingId: null,
    pendingName: null,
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

function renderInDrawer(ctl: PersonaController) {
  return render(
    <PersonaControllerContext.Provider value={ctl}>
      <ChatDrawer
        open
        onOpenChange={() => undefined}
        width={384}
        minWidth={384}
        title="Assistant"
        panel={
          <div className="flex flex-col gap-2 p-3">
            <HealthPersonaSwitcher surface="drawer" size="sm" />
            <PersonaPendingStrip sending={false} />
          </div>
        }
      />
    </PersonaControllerContext.Provider>,
  );
}

function renderOnPage(ctl: PersonaController) {
  return render(
    <PersonaControllerContext.Provider value={ctl}>
      <HealthPersonaSwitcher surface="page" />
    </PersonaControllerContext.Provider>,
  );
}

function trigger() {
  return screen.getByRole('button', {
    name: /Persona: General assistant\. Change persona/,
  });
}

async function openPicker(user = userEvent.setup()) {
  await user.click(trigger());
  return screen.findByRole('dialog', { name: 'Choose a persona' });
}

async function expectNoAxeViolations() {
  const results = await axe(document.body);
  expect(results.violations).toEqual([]);
}

describe('persona accessibility (plan 87c T4/A19/A20/A21)', () => {
  it('keeps the drawer minimum at 384 px and opens the picker inside its focus scope', async () => {
    renderInDrawer(controller());
    const drawer = screen.getByRole('dialog', { name: 'Assistant' });
    expect(drawer).toHaveStyle({ width: '384px' });
    expect(trigger()).toHaveAttribute('aria-haspopup', 'dialog');

    const user = userEvent.setup();
    const picker = await openPicker(user);
    await waitFor(() =>
      expect(within(picker).getByRole('button', { name: 'Search personas' })).toHaveFocus(),
    );
    expect(picker.className).toContain('w-[min(22.5rem,calc(100vw_-_2rem))]');
  });

  it('returns focus to the trigger after selecting from the drawer picker', async () => {
    const ctl = controller();
    renderInDrawer(ctl);
    const user = userEvent.setup();
    const picker = await openPicker(user);
    await user.click(
      within(picker).getByRole('button', { name: 'Ward handoff — System' }),
    );
    await waitFor(() => expect(trigger()).toHaveFocus());
    expect(ctl.select).toHaveBeenCalledWith('ward');
  });

  it('closes on Escape and restores focus to the trigger', async () => {
    renderInDrawer(controller());
    const user = userEvent.setup();
    await openPicker(user);
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Choose a persona' })).not.toBeInTheDocument(),
    );
    expect(trigger()).toHaveFocus();
  });

  it('exposes aria-current on the active row and a data row per persona', async () => {
    renderOnPage(controller());
    const user = userEvent.setup();
    const picker = await openPicker(user);
    const current = within(picker).getByRole('button', {
      name: 'General assistant — System',
    });
    expect(current).toHaveAttribute('aria-current', 'true');
    expect(
      within(picker).getByRole('button', { name: 'Ward handoff — System' }),
    ).not.toHaveAttribute('aria-current');
  });

  it('has no axe violations on the page with the picker open', async () => {
    renderOnPage(controller());
    await openPicker();
    await expectNoAxeViolations();
  });

  it('has no axe violations in the drawer with the picker open', async () => {
    renderInDrawer(controller());
    await openPicker();
    await expectNoAxeViolations();
  });

  it('renders no pending strip (identity lives on the trigger) and has no axe violations', async () => {
    renderInDrawer(
      controller({ pendingId: ward.id, pendingName: ward.name }),
    );
    await expectNoAxeViolations();
    expect(screen.queryByTestId('persona-pending-strip')).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', {
        name: 'Persona: Ward handoff. Change persona — Pending, applies from your next message',
      }),
    ).toBeInTheDocument();
  });

  it('has no axe violations for an actionable blocked strip in the drawer', async () => {
    renderInDrawer(controller({ blocked: true }));
    await expectNoAxeViolations();
    expect(screen.getByRole('alert')).toHaveTextContent('Choose another persona to continue.');
  });
});
