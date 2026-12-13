import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import contractJson from '../../../contracts/admin-surface.json';
import manifestJson from '../../../contracts/admin-routes.json';
import sourceJson from '../../../contracts/admin-routes.source.json';

/**
 * Admin-surface conformance wall (ADR-0082, plan 88/88c).
 *
 * The vendored `contracts/admin-surface.json` is the family declaration; the
 * generated `contracts/admin-routes.json` is the extraction of health's real
 * admin router/nav, committed from `contracts/admin-routes.source.json`. This
 * test proves the half the family JSON gate cannot: every admin route maps to
 * a declared resource (or carries an owned, expiring review), every declared
 * health home is covered, permissions/scopes are not silently downgraded, and
 * the source and manifest cannot drift apart.
 *
 * `tools.personas` is `aligned` after the plan 88 adoption step, so its
 * tenant/system admin homes and the personal `/settings/personas` home are
 * all required.
 */

interface ContractResource {
  id: string;
  baseline?: {
    permission?: { permission_catalog?: Record<string, string> };
    actions?: string[];
  };
  product_configs?: Record<
    string,
    {
      placement?: { shell?: string; admin_nav?: string };
      scopes?: string[];
      ui_routes?: Record<string, string>;
      route_floor?: Record<string, string>;
      handler_authoritative?: boolean;
      handler_test?: string;
      permission?: { permission_catalog?: Record<string, string> };
      safety?: {
        destructive?: string[];
        confirmation?: string;
        bulk_erase_forbidden?: boolean;
        requires_step_up?: string[];
        step_up?: {
          mode?: string;
          owner?: string;
          expiry?: string;
          reason?: string;
          test?: string;
        };
      };
      adoption?: { status?: string; expiry?: string; reason?: string };
    }
  >;
}

interface Contract {
  schema: number;
  contract: string;
  resources: ContractResource[];
  products: Record<string, unknown>;
}

interface AdminRoute {
  method?: string;
  path?: string;
  name?: string;
  class?: string;
  permission?: string;
  role?: string;
  scope?: string;
  variant?: string;
  resource?: string;
  ui_route?: string;
  source?: string;
  manual_review?: {
    reason?: string;
    owner?: string;
    target_phase?: string;
    expiry?: string;
    baseline_count?: number;
  };
}

interface Manifest {
  schema: number;
  product: string;
  generated_by: string;
  routes: AdminRoute[];
}

const PRODUCT = 'health-assistant/core';
const contract = contractJson as unknown as Contract;
const manifest = manifestJson as unknown as Manifest;
const source = sourceJson as unknown as { schema: number; product: string; routes: AdminRoute[] };

const SCOPES = ['system', 'tenant', 'user'];
const METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];

const configFor = (resourceId: string) =>
  contract.resources.find((resource) => resource.id === resourceId)?.product_configs?.[
    PRODUCT
  ];

const allowedPermissions = (resourceId: string): Set<string> => {
  const resource = contract.resources.find((entry) => entry.id === resourceId);
  if (!resource) return new Set();
  const config = configFor(resourceId);
  return new Set([
    ...Object.values(resource.baseline?.permission?.permission_catalog ?? {}),
    ...Object.values(config?.permission?.permission_catalog ?? {}),
  ]);
};

const uiScopes = (config: NonNullable<ReturnType<typeof configFor>>) => {
  const map = new Map<string, Set<string>>();
  for (const [scope, route] of Object.entries(config.ui_routes ?? {})) {
    const set = map.get(route) ?? new Set<string>();
    set.add(scope);
    map.set(route, set);
  }
  return map;
};

const id = (route: AdminRoute) => `${route.method ?? '?'} ${route.path ?? '?'}`;

const today = () => new Date().toISOString().slice(0, 10);

const isValidDate = (value: unknown) =>
  typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(value));

/**
 * The conformance rule set. Returns findings (empty means conformant), so the
 * negative cases below exercise the same code the real manifest passes.
 */
export function auditAdminSurface(
  surface: Contract,
  routes: Manifest,
  rawSource: { schema: number; product: string; routes: AdminRoute[] },
): string[] {
  const findings: string[] = [];
  if (surface.schema !== 1 || surface.contract !== 'admin-surface') {
    findings.push('contract must be schema 1 admin-surface');
  }
  if (routes.schema !== 1) findings.push('manifest schema must be 1');
  if (routes.product !== PRODUCT) findings.push(`manifest product must be ${PRODUCT}`);
  if (routes.generated_by !== 'scripts/generate-admin-routes.py') {
    findings.push('manifest must be generator output (generated_by mismatch)');
  }
  if (rawSource.schema !== 1) findings.push('source schema must be 1');
  if (rawSource.product !== PRODUCT) findings.push(`source product must be ${PRODUCT}`);

  const resources = new Map(surface.resources.map((resource) => [resource.id, resource]));
  const seen = new Set<string>();
  const declaredUi = new Set<string>();

  for (const route of routes.routes) {
    const where = id(route);
    if (!route.method || !METHODS.includes(route.method.toUpperCase())) {
      findings.push(`${where}: invalid or missing method`);
    }
    if (!route.path || !route.path.startsWith('/')) {
      findings.push(`${where}: invalid or missing path`);
    }
    if (!route.name) findings.push(`${where}: missing route name`);
    if (route.class && route.class !== 'session') {
      findings.push(`${where}: admin route must be a session route`);
    }
    const key = `${route.method?.toUpperCase()} ${route.path}`;
    if (seen.has(key)) findings.push(`${where}: duplicate manifest route`);
    seen.add(key);

    if (route.scope !== undefined && !SCOPES.includes(route.scope)) {
      findings.push(`${where}: scope ${route.scope!} is not system|tenant|user`);
    }

    const review = route.manual_review;
    if (review) {
      if (!review.reason?.trim()) findings.push(`${where}: manual_review needs reason`);
      if (!review.owner?.trim()) findings.push(`${where}: manual_review needs owner`);
      if (!review.target_phase) findings.push(`${where}: manual_review needs target_phase`);
      if (!isValidDate(review.expiry)) {
        findings.push(`${where}: manual_review needs an ISO expiry`);
      } else if (review.expiry! < today()) {
        findings.push(`${where}: manual_review expired on ${review.expiry}`);
      }
      if (!Number.isInteger(review.baseline_count) || (review.baseline_count ?? 0) <= 0) {
        findings.push(`${where}: manual_review needs a positive baseline_count`);
      }
    }

    if (!route.resource) {
      if (!review) findings.push(`${where}: no resource and no manual_review (silent drop)`);
      continue;
    }

    const resource = resources.get(route.resource);
    const config = configFor(route.resource);
    if (!resource) {
      findings.push(`${where}: maps to undeclared resource ${route.resource}`);
      continue;
    }
    if (!config) findings.push(`${where}: resource ${route.resource} has no health config`);
    if (config?.adoption?.status === 'n/a') {
      findings.push(`${where}: maps to n/a resource ${route.resource}`);
    }

    const allowed = allowedPermissions(route.resource);
    if (route.permission !== undefined && !allowed.has(route.permission)) {
      findings.push(
        `${where}: permission ${route.permission} is not declared for ${route.resource}`,
      );
    }
    if (route.role !== undefined && route.role !== 'is_admin') {
      findings.push(`${where}: unexpected role ${route.role}`);
    }

    if (config && route.scope !== undefined && !(config.scopes ?? []).includes(route.scope)) {
      findings.push(
        `${where}: scope ${route.scope} is not declared for ${route.resource}`,
      );
    }

    if (route.ui_route) {
      declaredUi.add(route.ui_route);
      const scopes = uiScopes(config ?? {});
      if (!scopes.has(route.ui_route)) {
        findings.push(
          `${where}: ui_route ${route.ui_route} is not declared for ${route.resource}`,
        );
      } else if (route.scope !== undefined && !scopes.get(route.ui_route)!.has(route.scope)) {
        findings.push(
          `${where}: scope ${route.scope} does not match ui_route ${route.ui_route} scope`,
        );
      }
    }

    if (!review) {
      if (!route.permission && !route.role) {
        findings.push(`${where}: mapped route needs a permission/role`);
      }
      if (!route.scope) findings.push(`${where}: mapped route needs a scope`);
    }
  }

  // Contract -> manifest: every declared health home must be represented by
  // at least one real route row.
  for (const resource of surface.resources) {
    const config = resource.product_configs?.[PRODUCT];
    if (!config || config.adoption?.status === 'n/a') continue;
    const resourceRoutes = routes.routes.filter((route) => route.resource === resource.id);
    if (resourceRoutes.length === 0) {
      findings.push(`resource ${resource.id}: no manifest route`);
    }
    for (const ui of Object.values(config.ui_routes ?? {})) {
      if (!declaredUi.has(ui)) {
        findings.push(`contract ui_route ${ui} for ${resource.id} is missing from manifest`);
      }
    }
  }

  // Source <-> manifest: no hand edit and no ungenerated source row.
  const sourceKeys = new Set(rawSource.routes.map(id));
  const manifestKeys = new Set(routes.routes.map(id));
  for (const key of sourceKeys) {
    if (!manifestKeys.has(key)) findings.push(`drift: ${key} in source but not manifest`);
  }
  for (const key of manifestKeys) {
    if (!sourceKeys.has(key)) findings.push(`drift: ${key} in manifest but not source`);
  }

  return findings;
}

const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T;
const mutable = () => clone(manifest);

describe('admin-surface route manifest', () => {
  const findings = auditAdminSurface(contract, manifest, source);

  it('the real health manifest conforms', () => {
    expect(findings).toEqual([]);
    expect(manifest.routes.length).toBeGreaterThan(0);
  });

  it('every declared health resource is represented (persona adoption is aligned)', () => {
    const represented = new Set(manifest.routes.map((route) => route.resource));
    for (const resource of contract.resources) {
      const config = resource.product_configs?.[PRODUCT];
      if (!config || config.adoption?.status === 'n/a') continue;
      expect(represented.has(resource.id)).toBe(true);
    }
    // The plan 88 adoption step flips tools.personas after the surfaces and
    // the user-persona route rows ship.
    expect(configFor('tools.personas')?.adoption?.status).toBe('aligned');
  });

  it('maps the persona routes to tools.personas with persona:* permissions', () => {
    const personaRoutes = manifest.routes.filter(
      (route) => route.resource === 'tools.personas',
    );
    expect(personaRoutes.length).toBeGreaterThan(0);
    for (const route of personaRoutes) {
      expect(['persona:read', 'persona:write']).toContain(route.permission);
      expect(route.class).toBe('session');
      if (route.variant === 'user') {
        expect(route.scope).toBe('user');
      } else {
        expect(['tenant', 'system']).toContain(route.scope);
      }
    }

    // Every mutating route is persona:write; reads are persona:read.
    for (const route of personaRoutes) {
      if (route.method === 'GET') expect(route.permission).toBe('persona:read');
      else expect(route.permission).toBe('persona:write');
    }

    // Both declared admin homes are carried by a UI nav row.
    for (const home of ['/admin/tenant/personas', '/admin/system/personas']) {
      const row = personaRoutes.find((route) => route.ui_route === home);
      expect(row, `${home} must be in the manifest`).toBeDefined();
      expect(row!.permission).toBe('persona:read');
    }
  });

  it('declares the persona audit, destructive confirmation and admin-only tab', () => {
    const resource = contract.resources.find((entry) => entry.id === 'tools.personas')!;
    const health = configFor('tools.personas')!;
    const auditActions = (
      resource.baseline as unknown as {
        audit?: { actions?: Record<string, string[]>; required?: boolean };
      }
    )?.audit;
    expect(auditActions?.required).toBe(true);
    const actions = auditActions?.actions?.[PRODUCT] ?? [];
    for (const action of [
      'persona.create',
      'persona.update',
      'persona.publish',
      'persona.archive',
      'persona.default.set',
      'persona.default.lock',
    ]) {
      expect(actions).toContain(action);
    }

    expect(health.safety?.destructive).toContain('delete');
    expect(health.safety?.bulk_erase_forbidden).toBe(true);
    expect(health.safety?.requires_step_up).toEqual(
      expect.arrayContaining(['publish', 'default', 'lock', 'delete']),
    );
    expect(health.placement?.shell).toBe('admin');
    expect(health.placement?.admin_nav).toBe('Personas');
  });

  it('wraps every persona admin route in a permission guard (direct URL does not mount)', () => {
    const root = join(dirname(fileURLToPath(import.meta.url)), '..');
    const app = readFileSync(join(root, 'App.tsx'), 'utf8');
    for (const path of [
      'ADMIN_TENANT_PERSONAS_PATH',
      'ADMIN_SYSTEM_PERSONAS_PATH',
    ]) {
      const index = app.indexOf(`path={${path}}`);
      expect(index, `${path} must be routed`).toBeGreaterThan(-1);
      const slice = app.slice(index, index + 320);
      expect(slice).toContain('RequirePermission');
      expect(slice).toMatch(/permission="persona:(read|write)"/);
    }
  });

  it('declares the shipped data-cost and storage admin surfaces honestly', () => {
    const data = configFor('app.data')!;
    expect(data.adoption?.status).toBe('aligned');
    expect(data.scopes).toEqual(['system', 'tenant']);
    expect(data.ui_routes).toEqual({
      system: '/admin/system/data-cost',
      tenant: '/admin/tenant/data-cost',
    });
    expect(data.permission?.permission_catalog?.read).toBe('ai:config_read');
    expect(data.handler_authoritative).toBe(true);
    expect(data.handler_test).toContain('test_admin_surface_declarations');

    const storage = configFor('app.storage')!;
    expect(storage.adoption?.status).toBe('aligned');
    expect(storage.permission?.permission_catalog?.read).toBe('settings:read');

    const dataRows = manifest.routes.filter((route) => route.resource === 'app.data');
    for (const home of ['/admin/system/data-cost', '/admin/tenant/data-cost']) {
      const row = dataRows.find((route) => route.ui_route === home);
      expect(row, `${home} must be in the manifest`).toBeDefined();
      expect(row!.permission).toBe('ai:config_read');
    }
    // The never-shipped contract path must not survive in the manifest.
    expect(dataRows.some((route) => route.ui_route === '/admin/system/data')).toBe(false);
  });

  it('declares the tenant tools page and the handler-authoritative ai surfaces', () => {
    const tools = configFor('tools.agent')!;
    expect(tools.adoption?.status).toBe('aligned');
    expect(tools.scopes).toEqual(['system', 'tenant']);
    expect(tools.ui_routes?.tenant).toBe('/admin/tenant/tools');
    expect(tools.handler_authoritative).toBe(true);
    expect(tools.handler_test).toContain('test_admin_surface_declarations');

    const tenantTools = manifest.routes.find(
      (route) => route.ui_route === '/admin/tenant/tools',
    );
    expect(tenantTools?.permission).toBe('ai:config_read');
    expect(tenantTools?.scope).toBe('tenant');

    const tasks = configFor('ai.tasks')!;
    expect(tasks.adoption?.status).toBe('aligned');
    expect(tasks.handler_authoritative).toBe(true);
    expect(tasks.handler_test).toContain('test_admin_surface_declarations');
  });

  it('maps the anatomy admin surface to catalog:read', () => {
    const anatomy = configFor('app.anatomy_atlas')!;
    expect(anatomy.adoption?.status).toBe('aligned');
    expect(anatomy.permission?.permission_catalog?.read).toBe('catalog:read');
    expect(anatomy.handler_authoritative).toBe(true);
    const row = manifest.routes.find(
      (route) => route.ui_route === '/admin/anatomy-atlas',
    );
    expect(row?.permission).toBe('catalog:read');
  });

  it('claims step-up only where the health step-up service is enforced', () => {
    const personas = configFor('tools.personas')!;
    expect(personas.safety?.step_up?.mode).toBe('mechanism');
    expect(personas.safety?.step_up?.test).toContain(
      'test_persona_admin_is_its_own_step_up_action',
    );

    const tasks = configFor('ai.tasks')!;
    expect(tasks.safety?.step_up?.mode).toBe('delta');
    expect(tasks.safety?.step_up?.owner).toBe('health');
    expect(tasks.safety?.step_up?.reason).toBeTruthy();
    expect(isValidDate(tasks.safety?.step_up?.expiry)).toBe(true);
    expect(tasks.safety?.step_up?.expiry! >= today()).toBe(true);

    for (const rid of ['app.users', 'app.audit']) {
      expect(configFor(rid)!.safety?.step_up?.mode).toBe('mechanism');
    }
  });

  it('the manifest is sorted so a hand edit is visible', () => {
    const keys = manifest.routes.map((route) =>
      [route.path ?? '', route.method ?? '', route.name ?? '', route.ui_route ?? '', route.resource ?? ''].join('\u0000'),
    );
    expect(keys).toEqual([...keys].sort());
  });

  // --- negative cases: each one must be refused ---------------------------

  it('refuses a fabricated resource', () => {
    const broken = mutable();
    const route = broken.routes.find((entry) => !entry.manual_review && entry.resource)!;
    route.resource = 'app.fabricated';
    expect(auditAdminSurface(contract, broken, source)).toContainEqual(
      expect.stringContaining('maps to undeclared resource app.fabricated'),
    );
  });

  it('refuses a missing contract home', () => {
    const broken = mutable();
    const route = broken.routes.find((entry) => entry.ui_route === '/admin/system/tools')!;
    delete route.ui_route;
    expect(auditAdminSurface(contract, broken, source)).toContainEqual(
      expect.stringContaining('contract ui_route /admin/system/tools'),
    );
  });

  it('refuses a downgraded permission on a mapped route', () => {
    const broken = mutable();
    const route = broken.routes.find(
      (entry) => !entry.manual_review && entry.permission === 'user:read',
    )!;
    route.permission = 'patient:read';
    expect(auditAdminSurface(contract, broken, source)).toContainEqual(
      expect.stringContaining('permission patient:read is not declared for app.users'),
    );
  });

  it('refuses a scope that does not match its declared ui_route', () => {
    const broken = mutable();
    const route = broken.routes.find(
      (entry) => entry.ui_route === '/admin/system/users' && !entry.manual_review,
    )!;
    route.scope = 'tenant';
    expect(auditAdminSurface(contract, broken, source)).toContainEqual(
      expect.stringContaining('scope tenant does not match ui_route /admin/system/users'),
    );
  });

  it('refuses an incomplete manual review', () => {
    const broken = mutable();
    const route = broken.routes.find((entry) => entry.manual_review)!;
    delete route.manual_review!.expiry;
    expect(auditAdminSurface(contract, broken, source)).toContainEqual(
      expect.stringContaining('manual_review needs an ISO expiry'),
    );
  });

  it('refuses a silently dropped route (no resource, no review)', () => {
    const broken = mutable();
    const route = broken.routes.find((entry) => entry.resource)!;
    delete route.resource;
    delete route.manual_review;
    expect(auditAdminSurface(contract, broken, source)).toContainEqual(
      expect.stringContaining('silent drop'),
    );
  });

  it('refuses source <-> manifest drift', () => {
    const brokenSource = clone(source);
    brokenSource.routes.splice(0, 1);
    expect(auditAdminSurface(contract, manifest, brokenSource)).toContainEqual(
      expect.stringContaining('drift:'),
    );
  });

  it('refuses a manifest route absent from the source', () => {
    const broken = mutable();
    broken.routes.push({ method: 'GET', path: '/api/v1/admin/fabricated', name: 'fabricated' });
    expect(auditAdminSurface(contract, broken, source)).toContainEqual(
      expect.stringContaining('drift: GET /api/v1/admin/fabricated in manifest but not source'),
    );
  });
});
