#!/usr/bin/env node
// Zero-dependency deterministic TypeScript emitter for the bridge CGM response
// graph. Reads the canonical schema's `CGMResponse` component plus every
// component reachable through `$ref` and writes the committed TS file.
//
// Usage (from frontend/):
//   node scripts/generate-cgm-types.mjs          # write src/generated/cgmAnalytics.ts
//   node scripts/generate-cgm-types.mjs --check  # exit 1 on drift

import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const SCHEMA_RELATIVE =
  'backend/app/extensions/builtin/health_assistant_bridge/schema/bridge-api.schema.json';
const SCHEMA_PATH = resolve(FRONTEND_ROOT, '..', SCHEMA_RELATIVE);
const OUTPUT_RELATIVE = 'frontend/src/generated/cgmAnalytics.ts';
const OUTPUT_PATH = join(FRONTEND_ROOT, 'src', 'generated', 'cgmAnalytics.ts');
const ROOT_COMPONENT = 'CGMResponse';

const PRIMITIVES = new Map([
  ['string', 'string'],
  ['integer', 'number'],
  ['number', 'number'],
  ['boolean', 'boolean'],
  ['null', 'null'],
]);

function fail(message) {
  console.error(`generate-cgm-types: ${message}`);
  process.exit(2);
}

function readSchema() {
  if (!existsSync(SCHEMA_PATH)) {
    fail(`canonical schema not found at ${SCHEMA_PATH}`);
  }
  try {
    return JSON.parse(readFileSync(SCHEMA_PATH, 'utf8'));
  } catch (error) {
    fail(`could not parse schema: ${error.message}`);
  }
}

function collectReachableComponents(components) {
  if (!components || typeof components !== 'object') {
    fail('schema has no components map');
  }
  if (!components[ROOT_COMPONENT]) {
    fail(`schema component ${ROOT_COMPONENT} not found`);
  }

  const reachable = new Set([ROOT_COMPONENT]);

  const visit = (node) => {
    if (Array.isArray(node)) {
      for (const item of node) visit(item);
      return;
    }
    if (!node || typeof node !== 'object') return;

    if (typeof node.$ref === 'string') {
      const match = /^#\/components\/(.+)$/.exec(node.$ref);
      if (!match) {
        fail(`unsupported $ref ${JSON.stringify(node.$ref)}`);
      }
      const name = match[1];
      if (!components[name]) {
        fail(`$ref points at missing component ${name}`);
      }
      if (!reachable.has(name)) {
        reachable.add(name);
        visit(components[name]);
      }
    }

    for (const [key, value] of Object.entries(node)) {
      if (key === '$ref') continue;
      visit(value);
    }
  };

  visit(components[ROOT_COMPONENT]);
  return reachable;
}

const unique = (values) => [...new Set(values)];

function componentName(ref) {
  const match = /^#\/components\/(.+)$/.exec(ref);
  if (!match) fail(`unsupported $ref ${JSON.stringify(ref)}`);
  return match[1];
}

function propertyKey(key) {
  return /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(key) ? key : JSON.stringify(key);
}

function renderInlineObject(node) {
  const properties = node.properties ?? {};
  const keys = Object.keys(properties).sort();
  if (keys.length === 0) {
    if (node.additionalProperties && typeof node.additionalProperties === 'object') {
      return `Record<string, ${renderType(node.additionalProperties)}>`;
    }
    return 'Record<string, unknown>';
  }
  const required = new Set(node.required ?? []);
  const fields = keys.map(
    (key) =>
      `${propertyKey(key)}${required.has(key) ? '' : '?'}: ${renderType(properties[key])}`,
  );
  return `{ ${fields.join('; ')} }`;
}

function renderType(node) {
  if (!node || typeof node !== 'object') return 'unknown';

  if (typeof node.$ref === 'string') {
    return componentName(node.$ref);
  }

  if (Array.isArray(node.anyOf)) {
    return unique(node.anyOf.map(renderType)).join(' | ');
  }
  if (Array.isArray(node.oneOf)) {
    return unique(node.oneOf.map(renderType)).join(' | ');
  }
  if (Array.isArray(node.allOf)) {
    return unique(node.allOf.map(renderType)).join(' & ');
  }

  if (Array.isArray(node.enum)) {
    const values = unique(node.enum.map((value) => JSON.stringify(value)));
    if (
      Array.isArray(node.type) &&
      node.type.includes('null') &&
      !node.enum.includes(null)
    ) {
      values.push('null');
    }
    return values.join(' | ');
  }

  if (Array.isArray(node.type)) {
    return unique(
      node.type.map((typeName) => renderType({ ...node, type: typeName })),
    ).join(' | ');
  }

  if (typeof node.type === 'string') {
    if (PRIMITIVES.has(node.type)) return PRIMITIVES.get(node.type);
    if (node.type === 'array') {
      const item = renderType(node.items ?? {});
      return item.includes(' | ') || item.includes(' & ') ? `(${item})[]` : `${item}[]`;
    }
    if (node.type === 'object') return renderInlineObject(node);
  }

  if (node.properties) return renderInlineObject(node);
  return 'unknown';
}

function emitComponent(name, schemaNode) {
  if (
    schemaNode &&
    schemaNode.type === 'object' &&
    schemaNode.properties &&
    !schemaNode.anyOf
  ) {
    const properties = schemaNode.properties;
    const required = new Set(schemaNode.required ?? []);
    const lines = Object.keys(properties)
      .sort()
      .map(
        (key) =>
          `  ${propertyKey(key)}${required.has(key) ? '' : '?'}: ${renderType(properties[key])};`,
      );
    return `export interface ${name} {\n${lines.join('\n')}\n}`;
  }
  return `export type ${name} = ${renderType(schemaNode)};`;
}

function generate() {
  const schema = readSchema();
  const components = schema.components;
  const reachable = collectReachableComponents(components);
  const names = [...reachable].sort();

  const body = names
    .map((name) => emitComponent(name, components[name]))
    .join('\n\n');

  return [
    '// GENERATED FILE — DO NOT EDIT.',
    `// Source: ${SCHEMA_RELATIVE} (components reachable from ${ROOT_COMPONENT})`,
    '// Generator: frontend/scripts/generate-cgm-types.mjs',
    '// Regenerate: cd frontend && node scripts/generate-cgm-types.mjs',
    '// Check: cd frontend && node scripts/generate-cgm-types.mjs --check',
    '',
    body,
    '',
  ].join('\n');
}

const output = generate();

if (process.argv.includes('--check')) {
  if (!existsSync(OUTPUT_PATH)) {
    console.error(
      `generate-cgm-types: ${OUTPUT_RELATIVE} is missing — run "cd frontend && node scripts/generate-cgm-types.mjs"`,
    );
    process.exit(1);
  }
  const existing = readFileSync(OUTPUT_PATH, 'utf8');
  if (existing !== output) {
    console.error(
      `generate-cgm-types: ${OUTPUT_RELATIVE} is out of date — run "cd frontend && node scripts/generate-cgm-types.mjs"`,
    );
    process.exit(1);
  }
  console.log(`generate-cgm-types: OK (${OUTPUT_RELATIVE} matches ${ROOT_COMPONENT} graph)`);
  process.exit(0);
}

mkdirSync(dirname(OUTPUT_PATH), { recursive: true });
writeFileSync(OUTPUT_PATH, output, 'utf8');
console.log(`generate-cgm-types: wrote ${OUTPUT_RELATIVE}`);
