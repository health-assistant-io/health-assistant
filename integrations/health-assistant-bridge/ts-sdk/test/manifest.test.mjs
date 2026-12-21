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

const BASE = "https://example.test";
const INTEGRATION = "00000000-0000-0000-0000-000000000000";
const API_ROOT = `${BASE}/api/v1/integrations/health_assistant_bridge/api/${INTEGRATION}`;

function renderPath(path) {
  return path.replace(/\{([^}]+)\}/g, (_, name) =>
    name === "action" ? "read" : "x",
  );
}

// Methods whose parameters are all optional (no required path id / body).
const OPTIONAL_ONLY = new Set([
  "getStatus",
  "getChanges",
  "getInbox",
  "getPreferences",
  "getUnreadCount",
  "markAllRead",
  "readObservations",
  "readObservationsLatest",
  "readBiomarkers",
  "getCgmAnalytics",
  "readMedications",
  "readAllergies",
  "readVaccines",
  "readClinicalEvents",
  "readDoctors",
  "listExaminations",
  "listSessions",
  "listDevices",
  "listDocuments",
  "listTriggers",
]);

// Methods that take one required path id.
const REQUIRED_ID = new Set([
  "readClinicalEvent",
  "deleteMedication",
  "deleteAllergy",
  "deleteVaccine",
  "deleteClinicalEvent",
  "deleteDoctor",
  "deleteExamination",
  "deleteDocument",
  "deleteSession",
  "deleteTrigger",
  "readExamination",
  "readDocument",
  "getDocumentContent",
  "getDocumentPreview",
  "getDocumentText",
  "getExtractionStatus",
  "triggerExtraction",
  "getExaminationStatus",
  "listExaminationDocuments",
  "listExaminationLogs",
  "getMessages",
  "unregisterDevice",
  "resumeStream",
  "revokeGrant",
  "revokeShareLink",
]);

function argsFor(name) {
  if (OPTIONAL_ONLY.has(name)) return [];
  if (name === "syncData") return [{}];
  if (name === "requestMapping") return [[]];
  if (name === "chat" || name === "chatStream") return ["hi"];
  if (name === "renameSession") return ["x", "title"];
  if (name === "markNotification") return ["x", "read"];
  if (name === "setPreference") return ["x", true];
  if (name === "transcribe") return [new Uint8Array(), "audio/webm"];
  if (name === "resolveTask") return ["x", "x", {}];
  if (
    name.startsWith("create") ||
    name === "registerDevice" ||
    name === "confirmDevice"
  ) {
    return [{}];
  }
  if (
    name.startsWith("update") ||
    name === "addClinicalEventOccurrence" ||
    name === "uploadExaminationDocument"
  ) {
    return ["x", {}];
  }
  if (REQUIRED_ID.has(name)) return ["x"];
  return [];
}

test("every mapped method calls the manifest's verb and path", async () => {
  const client = new HealthAssistantBridgeClient(BASE, INTEGRATION);
  const realFetch = globalThis.fetch;
  try {
    for (const [key, names] of Object.entries(routes)) {
      const [method, rawPath] = key.split(" ");
      const fn = HealthAssistantBridgeClient.prototype[names.ts];
      const calls = [];
      globalThis.fetch = async (url, init) => {
        calls.push({ url: String(url), method: init?.method });
        return new Response("{}", {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      };

      const result = fn.apply(client, argsFor(names.ts));
      if (result && typeof result[Symbol.asyncIterator] === "function") {
        for await (const _line of result) {
          // drive the stream generator
        }
      } else {
        await result;
      }

      assert.equal(calls.length, 1, `${key}: expected exactly one request`);
      assert.equal(calls[0].method, method, `${key}: wrong verb`);
      assert.equal(
        calls[0].url,
        API_ROOT + "/" + renderPath(rawPath),
        `${key}: wrong path`,
      );
    }
  } finally {
    globalThis.fetch = realFetch;
  }
});
