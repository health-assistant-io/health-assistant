// Conformance wall for the TypeScript SDK (B1.4).
//
// Reads the same schema/fixtures.json as the Python and Kotlin runners (no
// local copy) and checks the *built* model layer in dist/: every typed
// component must have a generated declaration in dist/generated-models.d.ts
// and every conformance decode fixture must be JSON-serialisable. TypeScript
// types are erased at runtime, so the compile-time half of the wall is the
// separate `npm run test:types` pass over test/types.test-d.ts.
//
// The runner builds dist/ first (scripts/run-bridge-conformance.sh); run the
// build yourself when invoking this file directly.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";

const here = path.dirname(new URL(import.meta.url).pathname);
const repoRoot = path.resolve(here, "..", "..", "..", "..");
const schemaDir = path.join(
  repoRoot,
  "backend",
  "app",
  "extensions",
  "builtin",
  "health_assistant_bridge",
  "schema",
);
const distDir = path.resolve(here, "..", "dist");

const schema = JSON.parse(
  readFileSync(path.join(schemaDir, "bridge-api.schema.json"), "utf8"),
);
const fixtures = JSON.parse(
  readFileSync(path.join(schemaDir, "fixtures.json"), "utf8"),
);

const components = schema.components;
const conformance = fixtures.conformance.components;

// Generated names are the component names verbatim (B1.1); read them from the
// built declaration file so a missing regeneration fails here, not downstream.
const declared = new Set(
  readFileSync(path.join(distDir, "generated-models.d.ts"), "utf8")
    .matchAll(/^export (?:interface|type|const) (\w+)/gm)
    .map((match) => match[1]),
);

test("every component has a conformance decode fixture", () => {
  assert.deepEqual(new Set(Object.keys(conformance)), new Set(Object.keys(components)));
  for (const [name, entry] of Object.entries(conformance)) {
    assert.ok("decode" in entry, `${name} has no conformance decode fixture`);
    assert.ok(
      ["L0", "L1", "L2", "L3"].includes(entry.level),
      `${name} carries an unknown conformance level ${entry.level}`,
    );
  }
});

test("the built model layer declares every typed component", () => {
  const typed = Object.entries(components)
    .filter(([, component]) => component["x-sdk"])
    .map(([name]) => name);
  assert.ok(typed.length > 0, "the schema declares no typed components");
  for (const name of typed) {
    assert.ok(declared.has(name), `dist/generated-models.d.ts is missing ${name}`);
  }
});

test("conformance decode fixtures are JSON round-trippable", () => {
  for (const [name, entry] of Object.entries(conformance)) {
    const text = JSON.stringify(entry.decode);
    assert.notEqual(text, undefined, `${name} decode fixture is not JSON-serialisable`);
    assert.deepEqual(JSON.parse(text), entry.decode, `${name} decode fixture drifted`);
  }
});

test("conformance request fixtures decode beside their components", () => {
  for (const [name, entry] of Object.entries(conformance)) {
    if (entry.request === null) continue;
    assert.ok(components[name], `${name} request fixture has no schema component`);
    assert.notEqual(
      JSON.stringify(entry.request),
      undefined,
      `${name} request fixture is not JSON-serialisable`,
    );
  }
});
