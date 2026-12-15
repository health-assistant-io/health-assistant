// The generated layer is the shipped model layer (B1.3): no hand-written
// entry point may redeclare a schema component. `types.test-d.ts` only proves
// the generic envelope, so this source guard is what stops a reintroduced
// `interface Medication` in the shipped TS entry from passing `npm test`.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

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

const schema = JSON.parse(readFileSync(SCHEMA, "utf8"));

const ENTRY_POINTS = [
  path.join(BRIDGE_ROOT, "ts-sdk", "src", "index.ts"),
  path.join(BRIDGE_ROOT, "python-sdk", "health_assistant_bridge", "client.py"),
  path.join(BRIDGE_ROOT, "python-sdk", "health_assistant_bridge", "async_client.py"),
  path.join(BRIDGE_ROOT, "python-sdk", "health_assistant_bridge", "__init__.py"),
];

const HAND_TYPE = /^\s*(?:export\s+)?(?:class|interface)\s+([A-Za-z0-9_]+)\b/gm;

test("no shipped entry point redeclares a schema component", () => {
  const components = new Set(Object.keys(schema.components));
  for (const entry of ENTRY_POINTS) {
    const source = readFileSync(entry, "utf8");
    for (const match of source.matchAll(HAND_TYPE)) {
      const declared = match[1];
      if (declared === "BridgeClientOptions" || declared === "BridgeException") {
        // Non-wire ergonomics/transport types are allowed.
        continue;
      }
      assert.equal(
        components.has(declared),
        false,
        `${path.relative(BRIDGE_ROOT, entry)} redeclares schema component ${declared}`,
      );
    }
  }

  assert.equal(
    existsSync(
      path.join(
        BRIDGE_ROOT,
        "python-sdk",
        "health_assistant_bridge",
        "models.py",
      ),
    ),
    false,
    "models.py must not exist",
  );
});
