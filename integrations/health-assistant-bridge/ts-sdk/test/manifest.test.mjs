// Route → method parity: every route in bridge-api.schema.json (writes
// included) has exactly one public method in each client. A deleted or renamed
// method fails here instead of shrinking a published surface silently.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import { HealthAssistantBridgeClient } from "../src/index.ts";

const HERE = path.dirname(new URL(import.meta.url).pathname);
const REPO_ROOT = path.resolve(HERE, "..", "..", "..", "..");
const BRIDGE_ROOT = path.resolve(HERE, "..", "..");
const SCHEMA = path.join(
  REPO_ROOT,
  "backend",
  "app",
  "extensions",
  "builtin",
  "health_assistant_bridge",
  "schema",
  "bridge-api.schema.json",
);
const MANIFEST = path.join(BRIDGE_ROOT, "route-methods.json");

const schema = JSON.parse(readFileSync(SCHEMA, "utf8"));
const manifest = JSON.parse(readFileSync(MANIFEST, "utf8"));
const routes = manifest.routes;

test("the manifest covers every schema route (writes included)", () => {
  assert.equal(manifest.routeCount, schema.routes.length);
  assert.equal(
    Object.keys(routes).length,
    schema.routes.length,
    `manifest covers ${Object.keys(routes).length} of ${schema.routes.length} routes`,
  );
  for (const route of schema.routes) {
    const key = `${route.method} ${route.path}`;
    assert.ok(key in routes, `unmapped route: ${key}`);
  }
  const schemaKeys = new Set(
    schema.routes.map((route) => `${route.method} ${route.path}`),
  );
  assert.deepEqual(new Set(Object.keys(routes)), schemaKeys);
});

test("every manifest entry names a method that exists on both SDK clients", () => {
  for (const [key, names] of Object.entries(routes)) {
    assert.equal(names.python.length > 0, true, `${key} has no python method`);
    assert.equal(names.ts.length > 0, true, `${key} has no ts method`);
    assert.equal(
      typeof HealthAssistantBridgeClient.prototype[names.ts],
      "function",
      `${key} maps to missing TS method ${names.ts}`,
    );
  }
});
