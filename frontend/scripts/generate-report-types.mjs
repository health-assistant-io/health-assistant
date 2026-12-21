#!/usr/bin/env node
// Zero-dependency deterministic TypeScript emitter for report response graphs.
// Each entry in REPORT_TARGETS names a schema component and its committed
// output file; the generator emits every component reachable from that root
// through `$ref` into the target path.
//
// Usage (from frontend/):
//   node scripts/generate-report-types.mjs          # write every target
//   node scripts/generate-report-types.mjs --check  # exit 1 on any drift

import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const REPO_ROOT = resolve(FRONTEND_ROOT, '..');
const SCHEMA_RELATIVE =
  'backend/app/extensions/builtin/health_assistant_bridge/schema/bridge-api.schema.json';
const SCHEMA_PATH = resolve(REPO_ROOT, SCHEMA_RELATIVE);
const SCRIPT_RELATIVE = 'frontend/scripts/generate-report-types.mjs';

export const REPORT_TARGETS = [
  {
    id: 'cgm',
    component: 'CGMResponse',
    outputRelative: 'frontend/src/generated/cgmAnalytics.ts',
  },
];

const PRIMITIVES = new Map([
  ['string', 'string'],
  ['integer', 'number'],
  ['number', 'number'],
  ['boolean', 'boolean'],
  ['null', 'null'],
]);

function fail(message, code = 2) {
  console.error(`generate-report-types: ${message}`);
  process.exit(code);
}

function resolveTargets(targets) {
  if (!Array.isArray(targets) || targets.length === 0) {
    fail('no report targets are configured');
  }
  const seenIds = new Set();
  const seenOutputs = new Set();
  return targets.map((target) => {
    if (!target || typeof target !== 'object') {
      fail('invalid report target');
    }
    const { id, component, outputRelative } = target;
    if (typeof id !== 'string' || !id.trim()) {
      fail('report target is missing an id');
    }
    if (typeof component !== 'string' || !component.trim()) {
      fail(`report target ${id} is missing a component`);
    }
    if (typeof outputRelative !== 'string' || !outputRelative.trim()) {
      fail(`report target ${id} is missing an output path`);
    }
    if (seenIds.has(id)) {
      fail(`duplicate report target id ${id}`);
    }
    if (seenOutputs.has(outputRelative)) {
      fail(`duplicate report target output ${outputRelative}`);
    }
    const outputPath = resolve(REPO_ROOT, outputRelative);
    const rel = relative(REPO_ROOT, outputPath);
    if (!rel || rel.startsWith('..') || isAbsolute(rel)) {
      fail(`report target ${id} output must stay inside the repository: ${outputRelative}`);
    }
    seenIds.add(id);
    seenOutputs.add(outputRelative);
    return { id, component, outputRelative, outputPath };
  });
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

function collectReachableComponents(components, rootComponent) {
  if (!components || typeof components !== 'object') {
    fail('schema has no components map');
  }
  if (!components[rootComponent]) {
    fail(`schema component ${rootComponent} not found`);
  }

  const reachable = new Set([rootComponent]);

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

  visit(components[rootComponent]);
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

function generateTarget(schema, target) {
  const components = schema.components;
  const reachable = collectReachableComponents(components, target.component);
  const names = [...reachable].sort();

  const body = names
    .map((name) => emitComponent(name, components[name]))
    .join('\n\n');

  return [
    '// GENERATED FILE — DO NOT EDIT.',
    `// Source: ${SCHEMA_RELATIVE} (components reachable from ${target.component})`,
    `// Generator: ${SCRIPT_RELATIVE}`,
    '// Regenerate: cd frontend && node scripts/generate-report-types.mjs',
    '// Check: cd frontend && node scripts/generate-report-types.mjs --check',
    '',
    body,
    '',
  ].join('\n');
}

export function main(argv = process.argv.slice(2)) {
  const check = argv.includes('--check');
  const targets = resolveTargets(REPORT_TARGETS);
  const schema = readSchema();
  const outputs = targets.map((target) => ({
    target,
    output: generateTarget(schema, target),
  }));

  if (check) {
    let drifted = false;
    for (const { target, output } of outputs) {
      if (!existsSync(target.outputPath)) {
        console.error(
          `generate-report-types: ${target.outputRelative} is missing — run "cd frontend && node scripts/generate-report-types.mjs"`,
        );
        drifted = true;
        continue;
      }
      const existing = readFileSync(target.outputPath, 'utf8');
      if (existing !== output) {
        console.error(
          `generate-report-types: ${target.outputRelative} is out of date — run "cd frontend && node scripts/generate-report-types.mjs"`,
        );
        drifted = true;
        continue;
      }
      console.log(
        `generate-report-types: OK (${target.outputRelative} matches ${target.component} graph)`,
      );
    }
    process.exit(drifted ? 1 : 0);
  }

  for (const { target, output } of outputs) {
    mkdirSync(dirname(target.outputPath), { recursive: true });
    writeFileSync(target.outputPath, output, 'utf8');
    console.log(`generate-report-types: wrote ${target.outputRelative}`);
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
