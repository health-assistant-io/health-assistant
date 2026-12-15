import { describe, expect, it } from 'vitest';

import {
  systemSettingsNav,
  tenantSettingsNav,
  userSettingsNav,
} from '../config/settingsNav';
import { AI_TABS } from '../pages/Settings/AIConfig';
import { TOOLS_TAB_SECTIONS } from '../pages/Settings/ToolsConfig';
import mapJson from '../../../contracts/settings-map.json';

// Settings-structure conformance wall (ADR-0033 / plan 27): the settings
// nav in this app must match the family contract vendored at
// core/contracts/settings-map.json. Placement changes go through the dev
// canonical copy first — never by editing the vendored file (which
// scripts/verify-wiring.sh keeps byte-identical) or the nav arrays alone.
const map = mapJson as {
  domains?: {
    id: string;
    adopters?: Record<string, string>;
    scope?: string;
    secrets?: string;
  }[];
  products: Record<
    string,
    {
      tabs: {
        id: string;
        group: string;
        admin?: boolean;
        scope?: string;
        sections?: { id: string; domains: string[]; status?: string }[];
      }[];
      target_tabs?: string[];
    }
  >;
};

const declared = map.products['health-assistant/core'].tabs;

const declaredSections = (tabId: string) =>
  (declared.find((tab) => tab.id === tabId)?.sections ?? []).map(
    (section) => section.id,
  );

describe('settings-map contract', () => {
  it('the declared ai-config sections match the app’s AI tabs', () => {
    expect(declaredSections('ai-config')).toEqual([...AI_TABS]);
  });

  it('the declared tools sections match the app’s tools sections', () => {
    expect(declaredSections('tools')).toEqual([...TOOLS_TAB_SECTIONS]);
  });

  // INV-1 (enforced part): aligned sections host only their own group's
  // domains — agent behavior never drifts back into the AI config.
  it('the ai-config tab hosts only ai.* domains', () => {
    const ai = declared.find((tab) => tab.id === 'ai-config');
    expect(ai).toBeDefined();
    for (const section of ai!.sections ?? []) {
      expect(section.status ?? 'aligned').toBe('aligned');
      for (const domain of section.domains) {
        expect(domain.startsWith('ai.')).toBe(true);
      }
    }
  });

  it('the tools tab hosts only tools.* domains', () => {
    const tools = declared.find((tab) => tab.id === 'tools');
    expect(tools).toBeDefined();
    for (const section of tools!.sections ?? []) {
      expect(section.status ?? 'aligned').toBe('aligned');
      for (const domain of section.domains) {
        expect(domain.startsWith('tools.')).toBe(true);
      }
    }
  });

  it('app.storage is aligned for health and exposed in the system nav', () => {
    const storage = map.domains?.find((entry) => entry.id === 'app.storage');
    expect(storage).toBeDefined();
    expect(storage!.adopters?.['health-assistant/core']).toBe('aligned');
    expect(storage!.scope).toBe('instance (admin)');
    expect(storage!.secrets).toBe('none');

    expect(
      systemSettingsNav.some((item) => item.to === '/admin/system/storage'),
    ).toBe(true);
    const adminSystem = declared.find((tab) => tab.id === 'admin-system');
    const storageSection = adminSystem?.sections?.find(
      (section) => section.id === 'storage',
    );
    expect(storageSection?.domains).toEqual(['app.storage']);
  });

  it('the tier navs expose the tools page next to AI configuration', () => {
    expect(
      tenantSettingsNav.some((item) => item.to === '/admin/tenant/tools'),
    ).toBe(true);
    expect(
      systemSettingsNav.some((item) => item.to === '/admin/system/tools'),
    ).toBe(true);
  });

  it('the user-tier nav has no tools entry (agent settings are tier-scoped)', () => {
    // The agent-behavior setting is tenant/system-scoped; the user nav
    // must not advertise a tools surface that does not exist.
    expect(
      tenantSettingsNav.filter((item) => item.to.endsWith('/tools')).length,
    ).toBe(1);
  });

  it('declares the persona tabs and target order (plan 87c T5)', () => {
    const personas = declared.find((tab) => tab.id === 'personas');
    expect(personas).toBeDefined();
    expect(personas!.group).toBe('tools');
    expect(personas!.scope).toBe('user');
    expect(personas!.admin).toBeUndefined();
    expect(declaredSections('personas')).toEqual(['personas']);
    expect((personas!.sections ?? [])[0].domains).toEqual(['tools.personas']);

    const admin = declared.find((tab) => tab.id === 'personas-admin');
    expect(admin).toBeDefined();
    expect(admin!.group).toBe('tools');
    expect(admin!.admin).toBe(true);
    expect(admin!.scope).toBe('tenant + system');
    expect(declaredSections('personas-admin')).toEqual(['personas']);

    const product = map.products['health-assistant/core'];
    expect(product.target_tabs).toEqual([
      'general',
      'user-nav',
      'ai-config',
      'personas',
      'data',
      'tools',
      'personas-admin',
      'integrations',
      'anatomy-atlas',
      'admin-system',
    ]);
  });

  it('keeps tools.personas out of the ai tab (INV-1)', () => {
    const ai = declared.find((tab) => tab.id === 'ai-config');
    for (const section of ai!.sections ?? []) {
      expect(section.domains).not.toContain('tools.personas');
    }
    const tools = declared.find((tab) => tab.id === 'tools');
    for (const section of tools!.sections ?? []) {
      expect(section.domains).not.toContain('tools.personas');
    }
  });

  it('marks the health persona domain aligned and exposes the nav entries', () => {
    const personas = map.domains?.find((entry) => entry.id === 'tools.personas');
    expect(personas).toBeDefined();
    expect(personas!.adopters?.['health-assistant/core']).toBe('aligned (plan 87c T5)');

    expect(
      userSettingsNav.some((item) => item.to === '/settings/personas'),
    ).toBe(true);
    expect(
      tenantSettingsNav.some((item) => item.to === '/admin/tenant/personas'),
    ).toBe(true);
    expect(
      systemSettingsNav.some((item) => item.to === '/admin/system/personas'),
    ).toBe(true);
  });
});
