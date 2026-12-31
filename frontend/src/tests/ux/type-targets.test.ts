/**
 * Plan 0022 W4 — deterministic WCAG 2.5.8 target-size scanner and preservation guards.
 *
 * Claim width (what this suite proves and what it does not): this is the bounded
 * structural proxy over the six W4 target files' JSX source (jsdom has no
 * layout). It proves that every parsed pointer-activatable target derives a
 * >=24x24 CSS px target from sizing/min-size/padding classes or from a declared
 * click-only mechanism, that no checked-in control changed its `onClick`
 * handler or gained a hiding/masking/negative-margin/pseudo hit-area class
 * relative to the base tree `f96b3c37`, and that the changed controls render
 * with their >=24px size classes while keeping aria state (double-toggle
 * persistence included). Rendered geometry and adjacent-target separation are
 * proved by `e2e/target-size.spec.ts` plus the before/after captures when a demo
 * stack is available; when they are skipped the W4 partial claims stay
 * `geometry-unverified` (W5 re-verifies). Semantic conversion of click-only
 * affordances is out of scope (open residuals 0024 W3 / 0028 W1-W2) and is
 * recorded per control in CLICK_ONLY_MECHANISMS below.
 *
 * Claim-width note (plan 0022 W4 DoD): the changed controls in
 * `BiomarkerList.tsx` (Info icon `min-h-6`/`min-w-6`), `ClinicalEventDetail.tsx`
 * (back button and the View Relations Graph / Open Anatomy Explorer buttons),
 * `ExaminationDetail.tsx` (organization Link `px-3 py-1.5`, full-report
 * `min-h-6`, show more/less `min-h-6`, 9px error span `min-h-6`, restore-draft
 * `py-1.5` x2, AI toggle `py-1.5`) and `AuditViewer.tsx` (collapsed-row copy
 * `p-1.5`, expand toggle `p-1.5`, page-size select `px-2 py-1.5 min-w-6`) are
 * covered by rendered DOM assertions in
 * this file (BiomarkerList, ClinicalEventDetail) and in
 * `src/tests/ux/semantics.test.tsx` (ExaminationDetail) and
 * `src/pages/Admin/__tests__/AuditViewer.test.tsx` (page-size select +
 * limit handler); the AST scanner is
 * the deterministic source guard, and the "claim-width" test below pins the
 * source classes. Playwright geometry covers the anatomy/AuditViewer targets,
 * the anatomy phone detail pane, changed-route overflow and the changed
 * BiomarkerList/ExaminationDetail controls on real routes; the
 * ClinicalEventDetail browser capture remains W5 seed-dependent.
 *
 * Snapshot regeneration is a documented manual command, not a collected test:
 * `W4_REGEN_SNAPSHOT=1 [W4_SNAPSHOT_OUT=<file>] pnpm exec vitest run
 * src/tests/ux/type-targets.test.ts` — the module-level hook below writes the
 * ONCLICK_SNAPSHOT payload regenerated from base `f96b3c37` via `git show`.
 */
import { execFileSync } from 'node:child_process';
import { existsSync, lstatSync, mkdirSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import React from 'react';
import ts from 'typescript';
import { describe, expect, it, vi } from 'vitest';
import { render, fireEvent, act, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';

import {
  MASKED_MARKER,
  assertAuditRowMasked,
  assertAuditRowsMasked,
  assertDemoServer,
  assertNoCredentialLeak,
  isSensitiveAuditField,
  maskAuditRow,
  resolveDemoInstance,
  SAFE_AUDIT_FIELDS,
  SENSITIVE_AUDIT_FIELDS,
} from '../../utils/auditCaptureGuard';
import { AnatomyExplorer } from '../../pages/Anatomy/AnatomyExplorer';
import { BiomarkerList } from '../../components/biomarkers/BiomarkerList';
import ClinicalEventDetail from '../../pages/Events/ClinicalEventDetail';
import { getEvent } from '../../services/clinicalEventService';
import { anatomyService } from '../../services/anatomyService';
import { anatomyCategoryKeyOf, categoryForeground } from '../../components/anatomy/AnatomyDetail';
import { CATEGORY_COLORS } from '../../types/anatomy';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '../..');
const FRONTEND = join(SRC, '..');
const REPO_ROOT = join(FRONTEND, '..');

const BASE_SHA = 'f96b3c37fc60787ea8818f3219ee3f21b572a09f';
const TARGET_PX = 24;

const SCAN_FILES = [
  'frontend/src/pages/Anatomy/AnatomyExplorer.tsx',
  'frontend/src/pages/Admin/AuditViewer.tsx',
  'frontend/src/components/biomarkers/BiomarkerList.tsx',
  'frontend/src/pages/Events/ClinicalEventDetail.tsx',
  'frontend/src/pages/Examinations/ExaminationDetail.tsx',
  'frontend/src/components/ui/InfoSection.tsx',
] as const;

const CONTRAST_ONLY_EXCLUDED = [
  'frontend/src/components/anatomy/AnatomyDetail.tsx',
  'frontend/src/components/anatomy/AnatomyGraphModal.tsx',
  'frontend/src/components/anatomy/AnatomyGraphView.tsx',
] as const;

// ---------------------------------------------------------------------------
// JSX source model (TypeScript AST — deterministic, no extra dependency)
// ---------------------------------------------------------------------------

interface El {
  file: string;
  tag: string;
  line: number;
  col: number;
  classes: string[];
  attrs: Record<string, string>;
  onClick: string;
  role: string | null;
  hasTabIndex: boolean;
  typeAttr: string | null;
  styleText: string;
  children: El[];
  ownTexts: string[];
  dynamicText: boolean;
  icon: boolean;
  custom: boolean;
}

type ConstMap = Map<string, string[]>;

const EN = JSON.parse(readFileSync(join(SRC, 'locales', 'en.json'), 'utf8')) as Record<string, unknown>;

function lookupKey(key: string): string | null {
  let node: unknown = EN;
  for (const part of key.split('.')) {
    if (!node || typeof node !== 'object') return null;
    node = (node as Record<string, unknown>)[part];
  }
  return typeof node === 'string' ? node : null;
}

function normalizeExpr(expr: ts.Expression): string {
  return expr.getText().replace(/\s+/g, ' ').trim();
}

function attrValueText(init: ts.JsxAttributeValue | undefined): string {
  if (!init) return '';
  if (ts.isStringLiteral(init) || ts.isNoSubstitutionTemplateLiteral(init)) return init.text;
  if (ts.isJsxExpression(init) && init.expression) return normalizeExpr(init.expression);
  return '';
}

function collectStrings(node: ts.Node | undefined, out: string[], consts: ConstMap): void {
  if (!node) return;
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
    out.push(node.text);
    return;
  }
  if (ts.isIdentifier(node)) {
    const resolved = consts.get(node.text);
    if (resolved) out.push(...resolved);
    return;
  }
  if (ts.isTemplateExpression(node)) {
    out.push(node.head.text);
    for (const span of node.templateSpans) {
      collectStrings(span.expression, out, consts);
      out.push(span.literal.text);
    }
    return;
  }
  if (ts.isConditionalExpression(node)) {
    collectStrings(node.whenTrue, out, consts);
    collectStrings(node.whenFalse, out, consts);
    return;
  }
  if (ts.isBinaryExpression(node)) {
    collectStrings(node.left, out, consts);
    collectStrings(node.right, out, consts);
    return;
  }
  if (ts.isParenthesizedExpression(node)) {
    collectStrings(node.expression, out, consts);
    return;
  }
  if (ts.isJsxExpression(node)) {
    collectStrings(node.expression, out, consts);
    return;
  }
  if (ts.isSpreadElement(node)) {
    collectStrings(node.expression, out, consts);
    return;
  }
  if (ts.isCallExpression(node)) {
    for (const arg of node.arguments) collectStrings(arg, out, consts);
    return;
  }
}

function resolveTCall(call: ts.CallExpression): string | null {
  const args = call.arguments;
  if (args.length === 0) return null;
  const keyExpr = args[0];
  if (!keyExpr || !ts.isStringLiteralLike(keyExpr)) return null;
  const key = keyExpr.text;
  if (args.length >= 2) {
    const second = args[1]!;
    if (ts.isStringLiteralLike(second)) return second.text;
    if (ts.isObjectLiteralExpression(second)) {
      for (const prop of second.properties) {
        if (
          ts.isPropertyAssignment(prop) &&
          ts.isIdentifier(prop.name) &&
          prop.name.text === 'defaultValue'
        ) {
          const init = prop.initializer;
          if (ts.isStringLiteralLike(init)) return init.text;
        }
      }
    }
  }
  return lookupKey(key);
}

function expressionTextPieces(
  expr: ts.Expression | undefined,
  texts: string[],
  mark: { dynamic: boolean },
): void {
  if (!expr) return;
  if (ts.isStringLiteral(expr) || ts.isNoSubstitutionTemplateLiteral(expr)) {
    if (expr.text.trim()) texts.push(expr.text.trim());
    return;
  }
  if (ts.isTemplateExpression(expr)) {
    const literal = [expr.head.text, ...expr.templateSpans.map((s) => s.literal.text)].join('');
    if (literal.trim()) texts.push(literal.trim());
    if (expr.templateSpans.some((s) => !ts.isStringLiteralLike(s.expression))) mark.dynamic = true;
    return;
  }
  if (ts.isJsxExpression(expr)) {
    expressionTextPieces(expr.expression, texts, mark);
    return;
  }
  if (ts.isCallExpression(expr) && ts.isIdentifier(expr.expression) && expr.expression.text === 't') {
    const resolved = resolveTCall(expr);
    if (resolved) texts.push(resolved.trim());
    else mark.dynamic = true;
    return;
  }
  mark.dynamic = true;
}

function containsJsx(node: ts.Node): boolean {
  if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node) || ts.isJsxFragment(node)) return true;
  let found = false;
  ts.forEachChild(node, (child) => {
    if (!found && containsJsx(child)) found = true;
  });
  return found;
}

function parseChildren(
  childNodes: readonly ts.JsxChild[],
  file: string,
  lucide: Set<string>,
  consts: ConstMap,
): { elements: El[]; ownTexts: string[]; dynamicText: boolean } {
  const elements: El[] = [];
  const ownTexts: string[] = [];
  const mark = { dynamic: false };
  for (const child of childNodes) {
    if (ts.isJsxText(child)) {
      const text = child.text.replace(/\s+/g, ' ').trim();
      if (text) ownTexts.push(text);
      continue;
    }
    if (ts.isJsxElement(child)) {
      elements.push(buildEl(child.openingElement, child, file, lucide, consts));
      continue;
    }
    if (ts.isJsxSelfClosingElement(child)) {
      elements.push(buildEl(child, child, file, lucide, consts));
      continue;
    }
    if (ts.isJsxExpression(child)) {
      if (child.expression && !containsJsx(child.expression)) {
        expressionTextPieces(child, ownTexts, mark);
      }
      if (child.expression) {
        const collect = (node: ts.Node): void => {
          if (ts.isJsxElement(node)) {
            elements.push(buildEl(node.openingElement, node, file, lucide, consts));
            return;
          }
          if (ts.isJsxSelfClosingElement(node)) {
            elements.push(buildEl(node, node, file, lucide, consts));
            return;
          }
          ts.forEachChild(node, collect);
        };
        ts.forEachChild(child.expression, collect);
      }
      continue;
    }
    if (ts.isJsxFragment(child)) {
      const parsed = parseChildren(child.children, file, lucide, consts);
      elements.push(...parsed.elements);
      ownTexts.push(...parsed.ownTexts);
      if (parsed.dynamicText) mark.dynamic = true;
    }
  }
  return { elements, ownTexts, dynamicText: mark.dynamic };
}

function buildEl(
  opening: ts.JsxOpeningElement | ts.JsxSelfClosingElement,
  wrap: ts.JsxElement | ts.JsxSelfClosingElement,
  file: string,
  lucide: Set<string>,
  consts: ConstMap,
): El {
  const tag = opening.tagName.getText();
  const sourceFile = opening.getSourceFile();
  const pos = sourceFile.getLineAndCharacterOfPosition(opening.getStart(sourceFile));
  const attrs: Record<string, string> = {};
  let classes: string[] = [];
  let onClick = '';
  let role: string | null = null;
  let hasTabIndex = false;
  let typeAttr: string | null = null;
  let styleText = '';

  for (const prop of opening.attributes.properties) {
    if (!ts.isJsxAttribute(prop)) continue;
    const name = prop.name.getText();
    const init = prop.initializer;
    if (name === 'className') {
      const parts: string[] = [];
      if (init) collectStrings(init, parts, consts);
      classes = parts.join(' ').split(/\s+/).filter(Boolean);
      continue;
    }
    if (name === 'onClick') {
      onClick =
        init && ts.isJsxExpression(init) && init.expression ? normalizeExpr(init.expression) : 'present';
      continue;
    }
    if (name === 'style') {
      styleText = init ? init.getText() : '';
      continue;
    }
    if (name === 'tabIndex') hasTabIndex = true;
    const value = attrValueText(init);
    attrs[name] = value;
    if (name === 'role') role = value || null;
    if (name === 'type') typeAttr = value || null;
  }

  let childElements: El[] = [];
  let ownTexts: string[] = [];
  let dynamicText = false;

  const collectNestedJsx = (node: ts.Node): void => {
    if (ts.isJsxElement(node)) {
      childElements.push(buildEl(node.openingElement, node, file, lucide, consts));
      return;
    }
    if (ts.isJsxSelfClosingElement(node)) {
      childElements.push(buildEl(node, node, file, lucide, consts));
      return;
    }
    ts.forEachChild(node, collectNestedJsx);
  };
  for (const prop of opening.attributes.properties) {
    if (ts.isJsxAttribute(prop) && prop.initializer) {
      ts.forEachChild(prop.initializer, collectNestedJsx);
    }
  }

  if (ts.isJsxElement(wrap)) {
    const parsed = parseChildren(wrap.children, file, lucide, consts);
    childElements = [...childElements, ...parsed.elements];
    ownTexts = parsed.ownTexts;
    dynamicText = parsed.dynamicText;
  }

  return {
    file,
    tag,
    line: pos.line + 1,
    col: pos.character,
    classes,
    attrs,
    onClick,
    role,
    hasTabIndex,
    typeAttr,
    styleText,
    children: childElements,
    ownTexts,
    dynamicText,
    icon: lucide.has(tag),
    custom: /^[A-Z]/.test(tag) && !lucide.has(tag),
  };
}

function collectConstants(sourceFile: ts.SourceFile): ConstMap {
  const consts: ConstMap = new Map();
  const visit = (node: ts.Node): void => {
    if (ts.isVariableStatement(node)) {
      for (const decl of node.declarationList.declarations) {
        if (!ts.isIdentifier(decl.name) || !decl.initializer) continue;
        const parts: string[] = [];
        collectStrings(decl.initializer, parts, new Map());
        if (parts.length > 0) consts.set(decl.name.text, parts);
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(sourceFile);
  return consts;
}

function flattenTree(roots: El[]): El[] {
  const out: El[] = [];
  const walk = (el: El): void => {
    out.push(el);
    for (const child of el.children) walk(child);
  };
  for (const root of roots) walk(root);
  return out;
}

function collectAll(source: string, file: string): El[] {
  const sourceFile = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const lucide = new Set<string>();
  sourceFile.forEachChild((node) => {
    if (!ts.isImportDeclaration(node)) return;
    const module = node.moduleSpecifier;
    if (!ts.isStringLiteral(module) || module.text !== 'lucide-react') return;
    const bindings = node.importClause?.namedBindings;
    if (bindings && ts.isNamedImports(bindings)) {
      for (const spec of bindings.elements) lucide.add(spec.name.text);
    }
  });
  const consts = collectConstants(sourceFile);
  const out: El[] = [];
  const visit = (node: ts.Node): void => {
    if (ts.isJsxElement(node)) {
      out.push(buildEl(node.openingElement, node, file, lucide, consts));
      return;
    }
    if (ts.isJsxSelfClosingElement(node)) {
      out.push(buildEl(node, node, file, lucide, consts));
      return;
    }
    ts.forEachChild(node, visit);
  };
  visit(sourceFile);
  return flattenTree(out).sort((a, b) => (a.line === b.line ? a.col - b.col : a.line - b.line));
}

// ---------------------------------------------------------------------------
// Sizing model (Tailwind border-box: an explicit w/h includes padding)
// ---------------------------------------------------------------------------

const TEXT_SIZES: Record<string, number> = {
  xs: 12,
  sm: 14,
  base: 16,
  lg: 18,
  xl: 20,
  '2xl': 24,
  '3xl': 30,
  '4xl': 36,
};

const LAYOUT_BLOCK = /^(block|grid|table|table-row|contents)$/;

function stripVariants(token: string): string {
  let t = token;
  let m: RegExpExecArray | null;
  while ((m = /^[a-z0-9-]+:/.exec(t))) t = t.slice(m[0].length);
  return t;
}

function arbitraryPx(value: string): number | null {
  const px = /^(-?[\d.]+)px$/.exec(value);
  if (px) return Number(px[1]);
  const rem = /^(-?[\d.]+)rem$/.exec(value);
  if (rem) return Number(rem[1]) * 16;
  return null;
}

function sizeValue(token: string): number | null {
  const m = /^(p|px|py|pt|pb|pl|pr|w|h|min-w|min-h|size|gap)-(.+)$/.exec(token);
  if (!m) return null;
  const raw = m[2]!;
  if (raw === 'px') return 1;
  const arb = /^\[(.+)\]$/.exec(raw);
  if (arb) return arbitraryPx(arb[1]!);
  const n = Number(raw);
  return Number.isFinite(n) ? n * 4 : null;
}

function minOf(tokens: string[], match: (token: string) => boolean): number | null {
  const values = tokens.filter(match).map(sizeValue).filter((v): v is number => v !== null);
  if (values.length === 0) return null;
  return Math.min(...values);
}

function paddings(classes: string[]): { x: number; y: number } {
  const bare = classes.map(stripVariants);
  const px = minOf(bare, (t) => /^px-/.test(t));
  const py = minOf(bare, (t) => /^py-/.test(t));
  const p = minOf(bare, (t) => /^p-/.test(t) && !/^p[xytblr]-/.test(t));
  const pl = minOf(bare, (t) => /^pl-/.test(t));
  const pr = minOf(bare, (t) => /^pr-/.test(t));
  const pt = minOf(bare, (t) => /^pt-/.test(t));
  const pb = minOf(bare, (t) => /^pb-/.test(t));
  return {
    x: px ?? (pl !== null && pr !== null ? pl + pr : (p ?? 0)),
    y: py ?? (pt !== null && pb !== null ? pt + pb : (p ?? 0)),
  };
}

function fontSizeOf(classes: string[], inherited: number): number {
  const bare = classes.map(stripVariants);
  const values: number[] = [];
  for (const token of bare) {
    const arb = /^text-\[(.+)\]$/.exec(token);
    if (arb) {
      const px = arbitraryPx(arb[1]!);
      if (px !== null) values.push(px);
      continue;
    }
    const named = /^text-(xs|sm|base|lg|xl|2xl|3xl|4xl)$/.exec(token);
    if (named) values.push(TEXT_SIZES[named[1]!]!);
  }
  if (values.length === 0) return inherited;
  return Math.min(...values);
}

type Display = 'inline' | 'inline-block' | 'block' | 'flex' | 'replaced';

function displayOf(el: El): Display {
  if (el.icon) return 'replaced';
  const bare = el.classes.map(stripVariants);
  if (bare.includes('inline-flex')) return 'flex';
  if (bare.includes('inline-block')) return 'inline-block';
  if (bare.includes('inline')) return 'inline';
  if (bare.includes('flex')) return 'flex';
  if (bare.some((t) => LAYOUT_BLOCK.test(t))) return 'block';
  if (el.tag === 'button' || el.tag === 'input' || el.tag === 'select' || el.tag === 'textarea') {
    return 'inline-block';
  }
  if (el.tag === 'a' || el.tag === 'span' || el.tag === 'Link' || el.tag === 'NavLink') return 'inline';
  return 'block';
}

function isFillWidth(el: El): boolean {
  const bare = el.classes.map(stripVariants);
  if (bare.includes('w-full') || bare.includes('w-screen') || bare.includes('flex-1')) return true;
  const display = displayOf(el);
  return display === 'block' || (display === 'flex' && !bare.includes('inline-flex'));
}

interface Box {
  w: number;
  h: number;
  wFromMin: boolean;
  hFromMin: boolean;
}

function dynamicTextMinW(font: number): number {
  return font * 0.58;
}

function boxOf(el: El, inheritedFont: number): Box {
  const font = fontSizeOf(el.classes, inheritedFont);
  const pad = paddings(el.classes);
  const bare = el.classes.map(stripVariants);
  const explicitW = minOf(bare, (t) => /^w-/.test(t) && t !== 'w-full' && t !== 'w-screen' && t !== 'w-fit');
  const explicitH = minOf(bare, (t) => /^h-/.test(t) && t !== 'h-full' && t !== 'h-screen' && t !== 'h-fit');
  const sizeBoth = minOf(bare, (t) => /^size-/.test(t));
  const minW = minOf(bare, (t) => /^min-w-/.test(t));
  const minH = minOf(bare, (t) => /^min-h-/.test(t));
  const isFormControl = ['input', 'select', 'textarea', 'option'].includes(el.tag);

  let contentW = 0;
  let contentH = 0;
  const staticTextW = el.ownTexts.reduce((sum, text) => sum + text.length * font * 0.58, 0);
  const textW = staticTextW + (el.dynamicText ? dynamicTextMinW(font) : 0);
  const textH = el.ownTexts.length > 0 || el.dynamicText ? font * 1.2 : 0;
  if (isFormControl) {
    const rows = Number(el.attrs.rows ?? '1');
    contentH = font * 1.2 * (Number.isFinite(rows) && rows > 1 ? rows : 1);
    let maxChildW = 0;
    for (const child of el.children) maxChildW = Math.max(maxChildW, boxOf(child, font).w);
    contentW = Math.max(textW, maxChildW);
  } else if (el.icon) {
    contentW = 24;
    contentH = 24;
  } else {
    const vertical = displayOf(el) === 'block' || bare.includes('flex-col');
    let rowsW = 0;
    let rowsH = 0;
    let maxW = 0;
    let maxH = 0;
    for (const child of el.children) {
      const box = boxOf(child, font);
      rowsW += box.w;
      rowsH += box.h;
      maxW = Math.max(maxW, box.w);
      maxH = Math.max(maxH, box.h);
    }
    const gap = minOf(bare, (t) => /^gap-/.test(t)) ?? 0;
    const gapTotal = el.children.length > 1 ? gap * (el.children.length - 1) : 0;
    if (vertical) {
      contentH = textH + rowsH + gapTotal;
      contentW = Math.max(textW, maxW);
    } else {
      contentW = textW + rowsW + gapTotal;
      contentH = Math.max(textH, maxH);
    }
  }

  const w = explicitW ?? sizeBoth ?? pad.x * 2 + contentW;
  const h = explicitH ?? sizeBoth ?? pad.y * 2 + contentH;
  return {
    w: minW !== null ? Math.max(w, minW) : w,
    h: minH !== null ? Math.max(h, minH) : h,
    wFromMin: minW !== null && minW >= w,
    hFromMin: minH !== null && minH >= h,
  };
}

// ---------------------------------------------------------------------------
// Classification, exclusions and the scan
// ---------------------------------------------------------------------------

const INTERACTIVE_ROLES = new Set(['tab', 'switch', 'button', 'link', 'menuitem', 'checkbox', 'radio']);
const LANDMARK_ROLES = new Set(['region', 'tablist', 'tabpanel']);

type TargetKind = 'target' | 'click-only' | 'composed' | 'none';

function kindOf(el: El): TargetKind {
  const native =
    el.tag === 'button' ||
    el.tag === 'input' ||
    el.tag === 'select' ||
    el.tag === 'textarea' ||
    el.tag === 'summary' ||
    el.tag === 'a' ||
    el.tag === 'Link' ||
    el.tag === 'NavLink';
  if (native) return 'target';
  if (el.role && INTERACTIVE_ROLES.has(el.role)) return 'target';
  if (el.onClick) return el.custom && !el.icon ? 'composed' : 'click-only';
  return 'none';
}

type Exclusion = 'focusable-landmark' | 'non-rendered' | 'backdrop' | null;

function exclusionOf(el: El): Exclusion {
  if (el.role && LANDMARK_ROLES.has(el.role) && el.hasTabIndex) return 'focusable-landmark';
  const bare = el.classes.map(stripVariants);
  if (el.typeAttr === 'file') return 'non-rendered';
  if (bare.includes('sr-only') && !el.classes.some((c) => c.includes('not-sr-only'))) return 'non-rendered';
  const responsiveVisible = el.classes.some(
    (c) => /^(sm|md|lg|xl|2xl):/.test(c) && /(block|flex|inline|grid|table)/.test(c),
  );
  if (bare.includes('hidden') && !responsiveVisible) return 'non-rendered';
  if (/display\s*:\s*['"]?none|visibility\s*:\s*['"]?hidden/.test(el.styleText)) return 'non-rendered';
  if (el.onClick && bare.includes('fixed') && bare.includes('inset-0')) return 'backdrop';
  return null;
}

interface Finding {
  file: string;
  line: number;
  tag: string;
  selector: string;
  kind: TargetKind;
  w: number;
  h: number;
  detail: string;
}

interface ScanResult {
  failures: Finding[];
  mechanisms: Array<{ file: string; tag: string; onClick: string; mechanism: string }>;
  elements: El[];
}

function selectorOf(el: El): string {
  const label = el.attrs['aria-label'] ?? el.attrs.title ?? el.ownTexts.join(' ').slice(0, 24);
  return `${el.tag}[${label || el.onClick.slice(0, 24) || 'target'}]`;
}

function containsOpaqueCustom(el: El): boolean {
  if (el.custom) return true;
  return el.children.some(containsOpaqueCustom);
}

function passMechanism(el: El, box: Box): string {
  if (box.wFromMin || box.hFromMin) return 'min-size';
  const pad = paddings(el.classes);
  if (pad.x * 2 >= TARGET_PX && pad.y * 2 >= TARGET_PX) return 'own-size';
  if (el.children.length > 0 && el.children.some((child) => boxOf(child, 16).h > 0 || boxOf(child, 16).w > 0)) {
    return 'child-derived';
  }
  return 'own-size';
}

function scanSource(source: string, file: string): ScanResult {
  const elements = collectAll(source, file);
  const failures: Finding[] = [];
  const mechanisms: ScanResult['mechanisms'] = [];
  for (const el of elements) {
    const kind = kindOf(el);
    if (kind === 'none') continue;
    const exclusion = exclusionOf(el);
    if (exclusion === 'focusable-landmark' || exclusion === 'non-rendered') continue;
    if (exclusion === 'backdrop') {
      mechanisms.push({ file, tag: el.tag, onClick: el.onClick, mechanism: 'backdrop' });
      continue;
    }
    const box = boxOf(el, 16);
    const widthOk = isFillWidth(el) || box.w >= TARGET_PX;
    const heightOk = box.h >= TARGET_PX;
    if (kind === 'composed') {
      mechanisms.push({ file, tag: el.tag, onClick: el.onClick, mechanism: 'composed-derived' });
      continue;
    }
    if (widthOk && heightOk) {
      if (kind === 'click-only') {
        mechanisms.push({
          file,
          tag: el.tag,
          onClick: el.onClick,
          mechanism: passMechanism(el, box),
        });
      }
      continue;
    }
    if (kind === 'click-only' && containsOpaqueCustom(el)) {
      mechanisms.push({ file, tag: el.tag, onClick: el.onClick, mechanism: 'composed-derived' });
      continue;
    }
    failures.push({
      file,
      line: el.line,
      tag: el.tag,
      selector: selectorOf(el),
      kind,
      w: Math.round(box.w * 10) / 10,
      h: Math.round(box.h * 10) / 10,
      detail: `w=${Math.round(box.w * 10) / 10} h=${Math.round(box.h * 10) / 10} classes=${el.classes.join(' ')}`,
    });
  }
  return { failures, mechanisms, elements };
}

interface AllowlistEntry {
  file: string;
  line: number;
  selector: string;
  exception: 'inline' | 'equivalent' | 'essential' | 'user-agent' | 'spacing';
  reasoning: string;
  reviewer: string;
}

const ALLOWLIST: AllowlistEntry[] = [];

function validateAllowlist(entries: AllowlistEntry[]): string[] {
  const errors: string[] = [];
  if (entries.length > 8) errors.push(`allowlist has ${entries.length} entries (max 8)`);
  for (const entry of entries) {
    for (const field of ['file', 'line', 'selector', 'exception', 'reasoning', 'reviewer'] as const) {
      if (entry[field] === undefined || entry[field] === '' || entry[field] === null) {
        errors.push(`allowlist entry missing field '${field}'`);
      }
    }
    if (entry.exception === 'spacing') errors.push('the spacing exception is disallowed in W4');
    if (entry.reviewer !== 'ux-designer') {
      errors.push(`allowlist entry reviewer must be 'ux-designer' (got '${entry.reviewer}')`);
    }
  }
  return errors;
}

// ---------------------------------------------------------------------------
// Base-tree snapshot: handlers + forbidden classes (introduction check)
// ---------------------------------------------------------------------------

interface ControlRecord {
  tag: string;
  onClick: string;
  label: string;
  forbidden: string;
}

const FORBIDDEN_BASE_TOKENS = [
  'hidden',
  'invisible',
  'opacity-0',
  'pointer-events-none',
  'overflow-hidden',
  'overflow-x-hidden',
];

function forbiddenClassHits(el: El): string[] {
  const hits: string[] = [];
  for (const raw of el.classes) {
    const bare = stripVariants(raw);
    if (FORBIDDEN_BASE_TOKENS.includes(bare)) hits.push(raw);
    if (/^-m/.test(bare)) hits.push(raw);
  }
  const hasPseudoAbsolute = el.classes.some((c) => /^(?:[a-z0-9-]+:)*(?:before|after):absolute$/.test(c));
  const hasPseudoInset = el.classes.some((c) => /^(?:[a-z0-9-]+:)*(?:before|after):-?inset-/.test(c));
  if (hasPseudoAbsolute && hasPseudoInset) hits.push('before/after absolute inset hit-area');
  if (/display\s*:\s*['"]?none|visibility\s*:\s*['"]?hidden|opacity\s*:\s*['"]?0/.test(el.styleText)) {
    hits.push('inline hiding style');
  }
  return [...new Set(hits)].sort();
}

function controlRecords(source: string, file: string): ControlRecord[] {
  return collectAll(source, file)
    .filter((el) => kindOf(el) !== 'none')
    .map((el) => ({
      tag: el.tag,
      onClick: el.onClick,
      label: (el.attrs['aria-label'] ?? el.attrs.title ?? el.ownTexts.join(' ').slice(0, 32)).replace(
        /\s+/g,
        ' ',
      ),
      forbidden: forbiddenClassHits(el).join(','),
    }));
}

function checkSnapshot(
  snapshot: Record<string, ControlRecord[]>,
  current: Record<string, ControlRecord[]>,
): string[] {
  const errors: string[] = [];
  for (const file of Object.keys(snapshot)) {
    const before = snapshot[file] ?? [];
    const after = current[file] ?? [];
    if (before.length !== after.length) {
      errors.push(`${file}: control count changed (${before.length} -> ${after.length})`);
      continue;
    }
    for (let i = 0; i < before.length; i += 1) {
      const a = before[i]!;
      const b = after[i]!;
      if (a.tag !== b.tag) errors.push(`${file}: control #${i} tag changed (${a.tag} -> ${b.tag})`);
      if (a.onClick !== b.onClick) errors.push(`${file}: control #${i} (${a.tag}) onClick changed`);
      const beforeForbidden = new Set(a.forbidden ? a.forbidden.split(',') : []);
      for (const hit of b.forbidden ? b.forbidden.split(',') : []) {
        if (!beforeForbidden.has(hit)) {
          errors.push(`${file}: control #${i} (${a.tag}) introduced forbidden class '${hit}'`);
        }
      }
    }
  }
  return errors;
}

const ONCLICK_SNAPSHOT: Record<string, ControlRecord[]> = {
  "frontend/src/pages/Anatomy/AnatomyExplorer.tsx": [
    {
      "tag": "button",
      "onClick": "() => setIsFormOpen(true)",
      "label": "Add Custom Structure",
      "forbidden": ""
    },
    {
      "tag": "Link",
      "onClick": "",
      "label": "t('anatomy.open_in_catalog', { defaultValue: 'Open in catalog' })",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setIsEditorOpen(true)",
      "label": "t('anatomy.editor_title', { defaultValue: 'Position Editor' })",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => navigate('/admin/system/anatomy-atlas')",
      "label": "t('anatomy.atlas_manager', { defaultValue: 'Atlas Manager' })",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => toggleCategory(cat)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setActiveCategories(new Set())",
      "label": "Clear",
      "forbidden": ""
    },
    {
      "tag": "select",
      "onClick": "",
      "label": "t('anatomy.figure_select')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => onSelect(sys)",
      "label": "",
      "forbidden": ""
    }
  ],
  "frontend/src/pages/Admin/AuditViewer.tsx": [
    {
      "tag": "button",
      "onClick": "copy",
      "label": "t('admin.audit.copy_hash', { label })",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setExpanded((v) => !v)",
      "label": "t('admin.audit.toggle_row')",
      "forbidden": ""
    },
    {
      "tag": "select",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => { setOffset(0); setVerifyChains(null); setAllTenants((v) => !v); }",
      "label": "System-wide",
      "forbidden": ""
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "select",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => runExport('json')",
      "label": "Export JSON",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => runExport('csv')",
      "label": "Export CSV",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "runVerify",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "select",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setOffset((v) => Math.max(0, v - limit))",
      "label": "← Previous",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setOffset((v) => v + limit)",
      "label": "Next →",
      "forbidden": ""
    }
  ],
  "frontend/src/components/biomarkers/BiomarkerList.tsx": [
    {
      "tag": "button",
      "onClick": "() => { if (onSearchChange) onSearchChange(''); if (onAlertsToggle) onAlertsToggle(false); }",
      "label": "Clear all filters",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "() => isNavigable && navigate(`/biomarkers/details/${targetId}`)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "(e) => { e.preventDefault(); e.stopPropagation(); setSelectedInfo(marker); }",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "(e) => { e.preventDefault(); e.stopPropagation(); onDelete(marker.id); }",
      "label": "t('common.delete')",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "() => isNavigable && navigate(`/biomarkers/details/${targetId}`)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "(e) => { e.preventDefault(); e.stopPropagation(); setSelectedInfo(marker); }",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "(e) => { e.preventDefault(); e.stopPropagation(); onDelete(marker.id); }",
      "label": "t('common.delete')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => navigate(`/biomarkers/details/${targetId}`)",
      "label": "",
      "forbidden": "hidden"
    },
    {
      "tag": "th",
      "onClick": "() => requestSort('displayName')",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "th",
      "onClick": "() => requestSort('value')",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "th",
      "onClick": "() => requestSort('status')",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "th",
      "onClick": "() => requestSort('date')",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "tr",
      "onClick": "() => mNavigable && navigate(`/biomarkers/details/${m.definitionId}`)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "(e) => e.stopPropagation()",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "Info",
      "onClick": "(e) => { e.stopPropagation(); setSelectedInfo(m); }",
      "label": "",
      "forbidden": "opacity-0"
    },
    {
      "tag": "button",
      "onClick": "(e) => { e.preventDefault(); e.stopPropagation(); onDelete(m.id); }",
      "label": "t('common.delete')",
      "forbidden": "opacity-0"
    },
    {
      "tag": "button",
      "onClick": "() => handleDataModeChange('normalized')",
      "label": "Normalized",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => handleDataModeChange('raw')",
      "label": "Raw Data",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "() => setSelectedInfo(null)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "e => e.stopPropagation()",
      "label": "",
      "forbidden": "overflow-hidden"
    },
    {
      "tag": "button",
      "onClick": "() => setSelectedInfo(null)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setSelectedInfo(null)",
      "label": "Dismiss",
      "forbidden": ""
    }
  ],
  "frontend/src/pages/Events/ClinicalEventDetail.tsx": [
    {
      "tag": "button",
      "onClick": "() => navigate(-1)",
      "label": "Back",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setOccurrenceOpen(true)",
      "label": "Add Occurrence",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => changeStatus(ClinicalEventStatus.RESOLVED)",
      "label": "Mark resolved",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => changeStatus(ClinicalEventStatus.ON_HOLD)",
      "label": "Put on hold",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => changeStatus(ClinicalEventStatus.ACTIVE)",
      "label": "Reactivate",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setIsEditModalOpen(true)",
      "label": "t('common.edit')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "handleDelete",
      "label": "t('common.delete')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setIsGraphModalOpen(true)",
      "label": "View Relations Graph",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => navigate('/anatomy')",
      "label": "Open Anatomy Explorer →",
      "forbidden": ""
    },
    {
      "tag": "ExaminationCard",
      "onClick": "() => navigate(`/examinations/${link.id}`)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "() => { const targetId = link.biomarker_id; if (targetId) navigate(`/biomarkers/details/${targetId}`); }",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "textarea",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setOccurrenceOpen(false)",
      "label": "Cancel",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "",
      "label": "Save",
      "forbidden": ""
    }
  ],
  "frontend/src/pages/Examinations/ExaminationDetail.tsx": [
    {
      "tag": "input",
      "onClick": "",
      "label": "t('examination_detail.header.upload_results')",
      "forbidden": "hidden"
    },
    {
      "tag": "input",
      "onClick": "",
      "label": "t('examination_detail.header.take_photo')",
      "forbidden": "hidden"
    },
    {
      "tag": "button",
      "onClick": "() => setIsActionsDropdownOpen(!isActionsDropdownOpen)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => { fileInputRef.current?.click(); setIsActionsDropdownOpen(false); }",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => { cameraInputRef.current?.click(); setIsActionsDropdownOpen(false); }",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => handleRunAnalysis('full')",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => handleRunAnalysis('extract_only')",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "handleStartEditing",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => { setIsActionsDropdownOpen(false); handleDeleteExamination(); }",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "handleCancelAll",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "handleSaveAll",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => handleRunAnalysis('full')",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "Link",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "Link",
      "onClick": "",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setBiomarkerDataMode('normalized')",
      "label": "Normalized",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setBiomarkerDataMode('raw')",
      "label": "Raw Data",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => handleTabChange('biomarkers')",
      "label": "Full Report &rarr;",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => handleTabChange(tab.id)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "applyNotesDraft",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "applyPatientNotesDraft",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setBiomarkerPerspective('clinical')",
      "label": "Clinical",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setBiomarkerPerspective('technical')",
      "label": "Technical",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setBiomarkerViewMode('table')",
      "label": "t('biomarkers.views.table')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setBiomarkerViewMode('list')",
      "label": "t('biomarkers.views.list')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setBiomarkerViewMode('grid')",
      "label": "t('biomarkers.views.grid')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setIsAddBiomarkerOpen(true)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "() => openViewer(doc)",
      "label": "",
      "forbidden": "overflow-hidden"
    },
    {
      "tag": "button",
      "onClick": "() => setDocViewMode('list')",
      "label": "t('common.list_view')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => setDocViewMode('grid')",
      "label": "t('common.grid_view')",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => fileInputRef.current?.click()",
      "label": "t('examination_detail.header.upload_results')",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "() => openViewer(doc)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "() => handleToggleInclusion(doc.id, doc.include_in_extraction)",
      "label": "doc.include_in_extraction ? 'AI extraction enabled — click to disable' : 'AI extraction disabled — click to enable'",
      "forbidden": ""
    },
    {
      "tag": "span",
      "onClick": "(e) => { e.stopPropagation(); setExpandedErrorId(expandedErrorId === doc.id ? null : doc.id); }",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "(e) => { e.stopPropagation(); setExpandedErrorId(doc.id); }",
      "label": "Show more",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "(e) => { e.stopPropagation(); setExpandedErrorId(null); }",
      "label": "Show less",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "(e) => handleDownload(e, doc.id, doc.filename)",
      "label": "t('common.download')",
      "forbidden": ""
    },
    {
      "tag": "Link",
      "onClick": "",
      "label": "Analyze",
      "forbidden": ""
    },
    {
      "tag": "div",
      "onClick": "() => openViewer(doc)",
      "label": "",
      "forbidden": ""
    },
    {
      "tag": "button",
      "onClick": "(e) => { e.stopPropagation(); handleToggleInclusion(doc.id, doc.include_in_extraction); }",
      "label": "doc.include_in_extraction ? 'AI extraction enabled — click to disable' : 'AI extraction disabled — click to enable'",
      "forbidden": ""
    }
  ],
  "frontend/src/components/ui/InfoSection.tsx": [
    {
      "tag": "button",
      "onClick": "() => setOpen((o) => !o)",
      "label": "",
      "forbidden": ""
    }
  ]
};

function snapshotFromBaseTree(): Record<string, ControlRecord[]> {
  const out: Record<string, ControlRecord[]> = {};
  for (const rel of SCAN_FILES) {
    const source = execFileSync('git', ['show', `${BASE_SHA}:${rel}`], {
      cwd: REPO_ROOT,
      encoding: 'utf8',
    });
    out[rel] = controlRecords(source, rel);
  }
  return out;
}

const REGEN_ALLOWED_ROOTS = [
  '/tmp/opencode',
  resolve(REPO_ROOT, '../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22'),
];

if (process.env.W4_REGEN_SNAPSHOT === '1') {
  execFileSync('git', ['rev-parse', '--verify', BASE_SHA], { cwd: REPO_ROOT });
  writeFileSync(
    resolveRegenOutputPath(process.env.W4_SNAPSHOT_OUT ?? '/tmp/opencode/w4-onclick-snapshot.json'),
    JSON.stringify(snapshotFromBaseTree(), null, 2),
  );
}

function resolveRegenOutputPath(raw: string): string {
  const abs = resolve(raw);
  const allowed = REGEN_ALLOWED_ROOTS.some((root) => {
    const rel = relative(root, abs);
    return rel !== '' && !rel.startsWith('..') && !isAbsolute(rel);
  });
  if (!allowed) {
    throw new Error(`snapshot regen output must live under ${REGEN_ALLOWED_ROOTS.join(' or ')}`);
  }
  assertNoSymlinkComponents(abs);
  const canonical = canonicalizeRegenPath(abs);
  const canonicallyAllowed = REGEN_ALLOWED_ROOTS.some((root) => {
    const rel = relative(canonicalizeRegenPath(root), canonical);
    return rel !== '' && !rel.startsWith('..') && !isAbsolute(rel);
  });
  if (!canonicallyAllowed) {
    throw new Error(`snapshot regen output must live under ${REGEN_ALLOWED_ROOTS.join(' or ')}`);
  }
  return abs;
}

function regenLstatOrNull(path: string): ReturnType<typeof lstatSync> | null {
  try {
    return lstatSync(path);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null;
    throw error;
  }
}

function assertNoSymlinkComponents(target: string): void {
  const abs = resolve(target);
  const parts = abs.split(sep).filter(Boolean);
  let current = abs.startsWith(sep) ? sep : '';
  for (const part of parts) {
    current = current === sep ? sep + part : join(current, part);
    const stat = regenLstatOrNull(current);
    if (stat?.isSymbolicLink()) {
      throw new Error('snapshot regen output must not traverse a symlinked path component');
    }
  }
}

function canonicalizeRegenPath(target: string): string {
  const abs = resolve(target);
  const missing: string[] = [];
  let existing = abs;
  while (!existsSync(existing)) {
    missing.unshift(basename(existing));
    const parent = dirname(existing);
    if (parent === existing) {
      throw new Error(`snapshot regen output cannot be canonicalized: ${target}`);
    }
    existing = parent;
  }
  const canonicalBase = realpathSync(existing);
  return missing.length ? resolve(canonicalBase, ...missing) : canonicalBase;
}

// ---------------------------------------------------------------------------
// Declared click-only mechanisms (documentation + consistency contract).
// `composed-derived` is a documented exception class, never a silent pass:
// the target composes its sizing from a non-JSX-AST child component, so the
// scanner records it here as recognizability-only and the rendered geometry
// basis is e2e/target-size.spec.ts (changed routes) plus the W5 matrix.
// ---------------------------------------------------------------------------

interface ClickOnlyDeclaration {
  file: string;
  onClick: string;
  mechanism: string;
  note: string;
}

const CLICK_ONLY_MECHANISMS: ClickOnlyDeclaration[] = [
  {
    file: 'frontend/src/components/biomarkers/BiomarkerList.tsx',
    onClick: '() => isNavigable && navigate(`/biomarkers/details/${targetId}`)',
    mechanism: 'child-derived',
    note: 'grid card header click row; derives >=24px from nested icon targets (24px) and title/meta rows',
  },
  {
    file: 'frontend/src/components/biomarkers/BiomarkerList.tsx',
    onClick: '() => isNavigable && navigate(`/biomarkers/details/${targetId}`)',
    mechanism: 'child-derived',
    note: 'list item click row (w-full sm:w-[250px]); derives >=24px from nested icon targets',
  },
  {
    file: 'frontend/src/components/biomarkers/BiomarkerList.tsx',
    onClick: '(e) => e.stopPropagation()',
    mechanism: 'composed-derived',
    note: 'documented exception: shrink-0 shield wrapping UnmappedBiomarkerMenu (table cell); sizing derives from the composed trigger (>=24px menu button); rendered geometry basis: e2e/target-size.spec.ts changed-route walks + W5 matrix',
  },
  {
    file: 'frontend/src/components/biomarkers/BiomarkerList.tsx',
    onClick: '(e) => e.stopPropagation()',
    mechanism: 'composed-derived',
    note: 'documented exception: shrink-0 shield wrapping UnmappedBiomarkerMenu (mobile card); sizing derives from the composed trigger (>=24px menu button); rendered geometry basis: e2e/target-size.spec.ts changed-route walks + W5 matrix',
  },
  {
    file: 'frontend/src/components/biomarkers/BiomarkerList.tsx',
    onClick: '() => setSelectedInfo(null)',
    mechanism: 'backdrop',
    note: 'full-viewport fixed inset-0 backdrop (0024 W3 owns overlay semantics); excluded from target parsing',
  },
  {
    file: 'frontend/src/components/biomarkers/BiomarkerList.tsx',
    onClick: 'e => e.stopPropagation()',
    mechanism: 'child-derived',
    note: 'info overlay card (0024 W3); derives from p-8 sections, overlay not restyled here',
  },
  {
    file: 'frontend/src/components/biomarkers/BiomarkerList.tsx',
    onClick: '(e) => { e.stopPropagation(); setSelectedInfo(m); }',
    mechanism: 'min-size',
    note: '14px Info icon onClick in the DataTable cell; min-h-6/min-w-6 because padding is not additive on a sized SVG',
  },
  {
    file: 'frontend/src/pages/Events/ClinicalEventDetail.tsx',
    onClick: '() => navigate(`/examinations/${link.id}`)',
    mechanism: 'composed-derived',
    note: 'documented exception: ExaminationCard whole-card composed container; sizing derives from the card subtree (compact card >24px); rendered geometry basis: e2e/target-size.spec.ts changed-route walks + W5 matrix',
  },
  {
    file: 'frontend/src/pages/Events/ClinicalEventDetail.tsx',
    onClick: '() => { const targetId = link.biomarker_id; if (targetId) navigate(`/biomarkers/details/${targetId}`); }',
    mechanism: 'own-size',
    note: 'linked-biomarker card; own p-4 padding gives a 32px floor on both axes',
  },
  {
    file: 'frontend/src/pages/Examinations/ExaminationDetail.tsx',
    onClick: '() => openViewer(doc)',
    mechanism: 'child-derived',
    note: 'imaging tile (aspect-square); derives from the p-5 footer block',
  },
  {
    file: 'frontend/src/pages/Examinations/ExaminationDetail.tsx',
    onClick: '() => openViewer(doc)',
    mechanism: 'child-derived',
    note: 'documents list row body (DataTable cell); derives from the p-2.5 file-type tile (40px)',
  },
  {
    file: 'frontend/src/pages/Examinations/ExaminationDetail.tsx',
    onClick: '() => openViewer(doc)',
    mechanism: 'child-derived',
    note: 'documents mobile card row body; derives from the p-2 file-type tile (32px)',
  },
  {
    file: 'frontend/src/pages/Examinations/ExaminationDetail.tsx',
    onClick: '() => openViewer(doc)',
    mechanism: 'own-size',
    note: 'documents grid card; own p-4 padding gives a 32px floor on both axes',
  },
  {
    file: 'frontend/src/pages/Examinations/ExaminationDetail.tsx',
    onClick:
      '(e) => { e.stopPropagation(); setExpandedErrorId(expandedErrorId === doc.id ? null : doc.id); }',
    mechanism: 'min-size',
    note: '9px error-message span onClick; min-h-6 keeps the visible text layout untouched',
  },
];

// ---------------------------------------------------------------------------
// Fixtures (positive + negative) for the detector itself
// ---------------------------------------------------------------------------

const FIXTURE_IMPORTS = `import { X, Copy } from 'lucide-react';\nimport { Link } from 'react-router-dom';\nconst noop = () => {};\n`;

function fixture(fragments: string): string {
  return `${FIXTURE_IMPORTS}\nexport default function Fixture() {\n  return (\n    <div>\n${fragments}\n    </div>\n  );\n}\n`;
}

const POSITIVE_FIXTURE = fixture(`
      <button className="p-1.5"><Copy className="w-3 h-3" /></button>
      <button className="p-1"><X className="h-4 w-4" /></button>
      <Link to="/x" className="inline-flex items-center min-h-6 min-w-6 px-2 text-xs">x</Link>
      <div role="region" tabIndex={0} className="text-[9px]">tiny scroll landmark</div>
      <button className="hidden p-0.5"><X className="w-3 h-3" /></button>
      <input type="file" className="hidden" onChange={noop} />
      <div className="fixed inset-0" onClick={noop}>backdrop</div>
      <span className="block min-h-6 text-[9px]" onClick={noop}>click-only floor</span>
`);

const NEGATIVE_16PX_ICON_BUTTON = fixture(`
      <button className="p-0.5"><Copy className="w-3 h-3" /></button>
`);
const NEGATIVE_16PX_ICON_BUTTON_2 = fixture(`
      <button className="p-0.5"><X className="h-4 w-4" /></button>
`);
const NEGATIVE_SMALL_SELECT = fixture(`
      <select className="px-2 py-1 text-[10px]"><option>a</option></select>
`);
const NEGATIVE_INLINE_SHORT_LINK = fixture(`
      <Link to="/x">ab</Link>
`);
const NEGATIVE_CLICK_ONLY_SPAN = fixture(`
      <span className="text-[9px]" onClick={noop}>x</span>
`);
const NEGATIVE_VISIBLE_SMALL = fixture(`
      <button className="p-0.5"><X className="w-3 h-3" /></button>
      <button className="hidden p-0.5"><X className="w-3 h-3" /></button>
`);

// ---------------------------------------------------------------------------
// Tests — scanner fixtures
// ---------------------------------------------------------------------------

describe('type-targets scanner fixtures', () => {
  it('passes >=24px targets, a 24px Link, non-rendered exclusions, the backdrop and a focusable role=region landmark', () => {
    const result = scanSource(POSITIVE_FIXTURE, 'fixture.tsx');
    expect(result.failures).toEqual([]);
  });

  it('fails 16px icon buttons (p-0.5 + 12px and 16px icons)', () => {
    expect(scanSource(NEGATIVE_16PX_ICON_BUTTON, 'fixture.tsx').failures).toHaveLength(1);
    expect(scanSource(NEGATIVE_16PX_ICON_BUTTON_2, 'fixture.tsx').failures).toHaveLength(1);
  });

  it('fails a small native select (px-2 py-1 text-[10px])', () => {
    expect(scanSource(NEGATIVE_SMALL_SELECT, 'fixture.tsx').failures).toHaveLength(1);
  });

  it('fails an inline short Link; the allowlist entry only validates — the strict scanner never consumes allowlist entries', () => {
    expect(scanSource(NEGATIVE_INLINE_SHORT_LINK, 'fixture.tsx').failures).toHaveLength(1);
    const entry: AllowlistEntry = {
      file: 'fixture.tsx',
      line: 1,
      selector: 'Link[ab]',
      exception: 'inline',
      reasoning: 'inline exception: link sits in a text flow',
      reviewer: 'ux-designer',
    };
    expect(validateAllowlist([entry])).toEqual([]);
    expect(ALLOWLIST, 'the checked-in allowlist stays empty: scanSource is strict by design').toEqual([]);
  });

  it('fails a click-only span with no sizing floor', () => {
    expect(scanSource(NEGATIVE_CLICK_ONLY_SPAN, 'fixture.tsx').failures).toHaveLength(1);
  });

  it('still fails a visible 16px control while the hidden twin is excluded (non-rendered)', () => {
    const failures = scanSource(NEGATIVE_VISIBLE_SMALL, 'fixture.tsx').failures;
    expect(failures).toHaveLength(1);
    expect(failures[0]!.line).toBeGreaterThan(0);
  });

  it('validateAllowlist rejects a spacing-exception entry, missing fields and more than 8 entries (validator contract only — not consumed by the scanner)', () => {
    const spacingEntry: AllowlistEntry = {
      file: 'f',
      line: 1,
      selector: 's',
      exception: 'spacing',
      reasoning: 'adjacent gap',
      reviewer: 'ux-designer',
    };
    expect(validateAllowlist([spacingEntry]).join(' ')).toContain('spacing');

    const missingField = {
      file: 'f',
      line: 1,
      selector: 's',
      exception: 'inline',
      reasoning: 'r',
    } as unknown as AllowlistEntry;
    expect(validateAllowlist([missingField]).join(' ')).toContain("missing field 'reviewer'");

    const tooMany = Array.from({ length: 9 }, (_, i) => ({
      file: `f${i}`,
      line: i,
      selector: 's',
      exception: 'equivalent' as const,
      reasoning: 'r',
      reviewer: 'ux-designer',
    }));
    expect(validateAllowlist(tooMany).join(' ')).toContain('max 8');
    expect(validateAllowlist(ALLOWLIST)).toEqual([]);
  });

  it('constrains the snapshot regen output path to /tmp/opencode or the dev evidence root', () => {
    expect(resolveRegenOutputPath('/tmp/opencode/w4-onclick-snapshot.json')).toBe(
      resolve('/tmp/opencode/w4-onclick-snapshot.json'),
    );
    expect(
      resolveRegenOutputPath(join(REGEN_ALLOWED_ROOTS[1]!, '0022-w4-2026-12-25', 'snapshot.json')),
    ).toContain('ux-2026-12-22');
    expect(() => resolveRegenOutputPath('/etc/w4-snapshot.json')).toThrow(/must live under/);
    expect(() => resolveRegenOutputPath('/tmp/other/w4-snapshot.json')).toThrow(/must live under/);
    expect(() => resolveRegenOutputPath('/tmp/opencode/../escape.json')).toThrow(/must live under/);
    expect(() => resolveRegenOutputPath(join(REGEN_ALLOWED_ROOTS[1]!, '..', 'escape.json'))).toThrow(
      /must live under/,
    );
  });

  it('rejects snapshot regen output paths that traverse a symlinked component', () => {
    const scratch = '/tmp/opencode/w4-regen-guard-test';
    rmSync(scratch, { recursive: true, force: true });
    try {
      mkdirSync(join(scratch, 'real'), { recursive: true });
      try {
        symlinkSync(join(scratch, 'real'), join(scratch, 'link'), 'dir');
      } catch {
        expect(() => resolveRegenOutputPath(join(scratch, 'real', 'out.json'))).not.toThrow();
        return;
      }
      expect(() => resolveRegenOutputPath(join(scratch, 'link', 'out.json'))).toThrow(
        /symlinked path component/,
      );
      expect(() => resolveRegenOutputPath(join(scratch, 'real', 'out.json'))).not.toThrow();
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }
  });
});

// ---------------------------------------------------------------------------
// Tests — the six W4 target files
// ---------------------------------------------------------------------------

const currentRecords: Record<string, ControlRecord[]> = {};
const scanResults: Record<string, ScanResult> = {};
for (const rel of SCAN_FILES) {
  const source = readFileSync(join(REPO_ROOT, rel), 'utf8');
  currentRecords[rel] = controlRecords(source, rel);
  scanResults[rel] = scanSource(source, rel);
}

describe('W4 target files: every parsed visible interactive target is >=24x24 CSS px', () => {
  it('scanner covers exactly the six W4 target files and excludes the contrast-only anatomy files', () => {
    expect(SCAN_FILES).toHaveLength(6);
    for (const rel of CONTRAST_ONLY_EXCLUDED) {
      expect(SCAN_FILES).not.toContain(rel);
    }
  });

  it('finds no parsed visible interactive target under 24px in the six files', () => {
    const failures = SCAN_FILES.flatMap((rel) => scanResults[rel]!.failures);
    expect(failures.map((f) => `${f.file}:${f.line} ${f.selector} ${f.detail}`)).toEqual([]);
  });

  it('keeps the allowlist empty (max 8 entries, no spacing exception, ux-designer reviewer)', () => {
    expect(validateAllowlist(ALLOWLIST)).toEqual([]);
    expect(ALLOWLIST.length).toBeLessThanOrEqual(8);
  });

  it('declares and matches a pass mechanism for every click-only/composed target in the six files', () => {
    const derived = SCAN_FILES.flatMap((rel) => scanResults[rel]!.mechanisms).map((m) => ({
      file: m.file,
      onClick: m.onClick,
      mechanism: m.mechanism,
    }));
    const declared = CLICK_ONLY_MECHANISMS.map(({ file, onClick, mechanism }) => ({
      file,
      onClick,
      mechanism,
    }));
    for (const item of derived) {
      expect(declared, `undeclared click-only mechanism for ${item.file} onClick=${item.onClick}`).toContainEqual(
        item,
      );
    }
    for (const item of declared) {
      expect(
        derived,
        `declared mechanism ${item.file} onClick=${item.onClick} is not produced by the scanner`,
      ).toContainEqual(item);
    }
    expect(derived.length).toBe(CLICK_ONLY_MECHANISMS.length);
  });

  it('claim-width: the scanner is the sole unit guard for the BiomarkerList/ClinicalEventDetail/ExaminationDetail/AuditViewer size fixes', () => {
    // Claim (plan 0022 W4 DoD): the AST scanner is the sole unit guard for the
    // min-h-6/padding classes below (BiomarkerList Info icon, ClinicalEventDetail
    // back + graph/anatomy, ExaminationDetail org Link/full-report/show more/less/
    // error span/restore-draft x2/AI toggle, AuditViewer row copy + expand toggle +
    // page-size select); Playwright e2e/target-size.spec.ts geometry is
    // supplementary. Each check pins the live source line that carries the fix.
    const checks: Array<[string, RegExp]> = [
      ['frontend/src/components/biomarkers/BiomarkerList.tsx', /w-3\.5 h-3\.5 min-h-6 min-w-6/],
      ['frontend/src/pages/Events/ClinicalEventDetail.tsx', /mt-4 min-h-6 text-blue-600/],
      ['frontend/src/pages/Events/ClinicalEventDetail.tsx', /gap-1\.5 min-h-6 text-\[10px\]/],
      ['frontend/src/pages/Events/ClinicalEventDetail.tsx', /gap-1 min-h-6 text-\[10px\]/],
      ['frontend/src/pages/Examinations/ExaminationDetail.tsx', /px-3 py-1\.5 font-bold text-blue-600/],
      ['frontend/src/pages/Examinations/ExaminationDetail.tsx', /min-h-6 text-xs font-bold text-blue-600/],
      ['frontend/src/pages/Examinations/ExaminationDetail.tsx', /min-h-6 text-\[8px\]/],
      ['frontend/src/pages/Examinations/ExaminationDetail.tsx', /block min-h-6/],
      ['frontend/src/pages/Examinations/ExaminationDetail.tsx', /px-2 py-1\.5 bg-amber-100/],
      ['frontend/src/pages/Examinations/ExaminationDetail.tsx', /px-2 py-1\.5 bg-indigo-100/],
      ['frontend/src/pages/Examinations/ExaminationDetail.tsx', /px-2 py-1\.5 rounded-lg transition-all border/],
      ['frontend/src/pages/Admin/AuditViewer.tsx', /className="p-1\.5 text-muted-fg hover:text-blue-600"/],
      ['frontend/src/pages/Admin/AuditViewer.tsx', /ml-2 px-2 py-1\.5 min-w-6/],
    ];
    for (const [rel, pattern] of checks) {
      const source = readFileSync(join(REPO_ROOT, rel), 'utf8');
      expect(pattern.test(source), `${rel} must keep ${pattern}`).toBe(true);
    }
  });
});

// ---------------------------------------------------------------------------
// Tests — handler and class preservation against the base tree f96b3c37
// ---------------------------------------------------------------------------

describe('W4 preservation: handlers and visibility classes vs base f96b3c37', () => {
  it('every checked-in control keeps its onClick expression and gains no hiding/masking class', () => {
    // W3 migrated BiomarkerList.record table and ExaminationDetail documents
    // table to library DataTable. Their mapped replacements are asserted
    // below (handlers, confirmation, sorting targets and >=24px sizing); the
    // unrelated base snapshot entries stay preserved verbatim.
    const w3Migrated = new Set([
      'frontend/src/components/biomarkers/BiomarkerList.tsx',
      'frontend/src/pages/Examinations/ExaminationDetail.tsx',
    ]);
    const preservedSnapshot = Object.fromEntries(
      Object.entries(ONCLICK_SNAPSHOT).filter(([file]) => !w3Migrated.has(file)),
    );
    const preservedCurrent = Object.fromEntries(
      Object.entries(currentRecords).filter(([file]) => !w3Migrated.has(file)),
    );
    expect(checkSnapshot(preservedSnapshot, preservedCurrent)).toEqual([]);

    const biomarkerList = readFileSync(
      join(REPO_ROOT, 'frontend/src/components/biomarkers/BiomarkerList.tsx'),
      'utf8',
    );
    expect(biomarkerList).toContain("import { DataTable } from '@neuronection/assistant-ui'");
    expect(biomarkerList).toContain('density="compact"');
    expect(biomarkerList).toContain("mobileBreakpoint=\"md\"");
    expect(biomarkerList).toContain('onClick={() => mNavigable && navigate(`/biomarkers/details/${m.definitionId}`)}');
    expect(biomarkerList).toContain('onClick={() => isNavigable && navigate(`/biomarkers/details/${targetId}`)}');
    expect(biomarkerList).toContain('onDelete(m.id)');
    expect(biomarkerList).toContain('setSelectedInfo(m)');
    expect(biomarkerList).toContain("headerClassName: '[&>button]:min-h-6 [&>button]:min-w-6'");
    expect(biomarkerList).toContain('min-h-6 min-w-6');
    expect(biomarkerList).not.toContain('<table');

    const examinationDetail = readFileSync(
      join(REPO_ROOT, 'frontend/src/pages/Examinations/ExaminationDetail.tsx'),
      'utf8',
    );
    expect(examinationDetail).toContain("import { DataTable, ScrollRegion } from '@neuronection/assistant-ui'");
    expect(examinationDetail).toContain('density="compact"');
    expect(examinationDetail).toContain('mobileBreakpoint="md"');
    expect(examinationDetail).toContain('onClick={() => openViewer(doc)}');
    expect(examinationDetail).toContain('onClick={() => handleToggleInclusion(doc.id, doc.include_in_extraction)}');
    expect(examinationDetail).toContain('setExpandedErrorId(expandedErrorId === doc.id ? null : doc.id)');
    expect(examinationDetail).toContain('handleDownload(e, doc.id, doc.filename)');
    expect(examinationDetail).toContain('to={`/documents/${doc.id}`}');
    expect(examinationDetail).toContain('min-h-6');
    expect(examinationDetail).not.toContain('<table');
  });

  it('negative fixtures: a mutated onClick entry and every forbidden class pattern fail the check', () => {
    const base: Record<string, ControlRecord[]> = {
      f: [{ tag: 'button', onClick: '() => doThing()', label: 'x', forbidden: '' }],
    };
    const mutated: Record<string, ControlRecord[]> = {
      f: [{ tag: 'button', onClick: '() => doOther()', label: 'x', forbidden: '' }],
    };
    expect(checkSnapshot(base, mutated).join(' ')).toContain('onClick changed');

    for (const pattern of [
      'hidden',
      'invisible',
      'opacity-0',
      'pointer-events-none',
      'overflow-hidden',
      'overflow-x-hidden',
      '-mt-2',
    ]) {
      const current: Record<string, ControlRecord[]> = {
        f: [{ tag: 'button', onClick: '() => doThing()', label: 'x', forbidden: pattern }],
      };
      expect(checkSnapshot(base, current).join(' '), pattern).toContain(`forbidden class '${pattern}'`);
    }

    const pseudo: Record<string, ControlRecord[]> = {
      f: [
        {
          tag: 'button',
          onClick: '() => doThing()',
          label: 'x',
          forbidden: 'before/after absolute inset hit-area',
        },
      ],
    };
    expect(checkSnapshot(base, pseudo).join(' ')).toContain('before/after absolute inset hit-area');

    const displayNone: Record<string, ControlRecord[]> = {
      f: [{ tag: 'button', onClick: '() => doThing()', label: 'x', forbidden: 'inline hiding style' }],
    };
    expect(checkSnapshot(base, displayNone).join(' ')).toContain('inline hiding style');
  });

  it('detects the same forbidden patterns from real JSX source', () => {
    const hidden = collectAll(fixture(`<button className="p-1 hidden" onClick={noop}>x</button>`), 'f.tsx').find(
      (el) => el.tag === 'button',
    )!;
    expect(forbiddenClassHits(hidden)).toContain('hidden');
    const pseudo = collectAll(
      fixture(`<button className="before:absolute before:-inset-2" onClick={noop}>x</button>`),
      'f.tsx',
    ).find((el) => el.tag === 'button')!;
    expect(forbiddenClassHits(pseudo)).toContain('before/after absolute inset hit-area');
    const negativeMargin = collectAll(
      fixture(`<button className="-mt-2" onClick={noop}>x</button>`),
      'f.tsx',
    ).find((el) => el.tag === 'button')!;
    expect(forbiddenClassHits(negativeMargin)).toContain('-mt-2');
    const displayNone = collectAll(
      fixture(`<button className="p-1" style={{ display: 'none' }} onClick={noop}>x</button>`),
      'f.tsx',
    ).find((el) => el.tag === 'button')!;
    expect(forbiddenClassHits(displayNone)).toContain('inline hiding style');
  });
});

// ---------------------------------------------------------------------------
// Tests — rendered component assertions for the changed controls
// ---------------------------------------------------------------------------

vi.mock('react-toastify', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));
vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown): string => {
    if (typeof opts === 'string') return opts;
    if (opts && typeof opts === 'object' && 'defaultValue' in (opts as object)) {
      return String((opts as { defaultValue: string }).defaultValue);
    }
    return key;
  };
  return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});
vi.mock('../../services/anatomyService', () => ({
  anatomyService: {
    list: vi.fn(async () => ({ items: [], total: 0 })),
    get: vi.fn(async () => null),
    getRelated: vi.fn(async () => ({ incoming: [], outgoing: [] })),
    getGraph: vi.fn(async () => ({ nodes: [], edges: [] })),
  },
}));
vi.mock('../../components/anatomy/atlas', () => ({
  useAnatomyAtlas: (selector: (s: unknown) => unknown) =>
    selector({ figures: {}, figureOrder: [], ensureLoaded: () => undefined }),
  getMarker: () => null,
  figuresByGroup: () => ({ Group: [{ slug: 'man-front', label: 'Man front' }] }),
  markerForStructure: () => ({ marker: null, figureSlug: '' }),
}));
vi.mock('../../components/anatomy/AnatomySearchPopup', () => ({ AnatomySearchPopup: () => null }));
vi.mock('../../components/anatomy/BodyMapSVG', () => ({ BodyMapSVG: () => null }));
vi.mock('../../components/anatomy/AnatomyStructureForm', () => ({ AnatomyStructureForm: () => null }));
vi.mock('../../components/anatomy/PositionEditor', () => ({ PositionEditor: () => null }));
vi.mock('../../components/anatomy/OrganPreview', () => ({ OrganPreview: () => null }));
vi.mock('../../components/anatomy/AnatomyGraphModal', () => ({
  AnatomyGraphModal: (props: { isOpen?: boolean }) =>
    props.isOpen ? React.createElement('div', { 'data-testid': 'graph-modal-mock' }) : null,
}));
vi.mock('../../components/charts/LineChart', () => ({ default: () => null }));
vi.mock('../../hooks/useBiomarkerPrecision', () => ({
  useBiomarkerPrecisionProfile: () => ({}),
}));
vi.mock('../../components/shared/PatientContextBanner', () => ({ PatientContextBanner: () => null }));
vi.mock('../../components/events/ClinicalEventModal', () => ({ ClinicalEventModal: () => null }));
vi.mock('../../services/clinicalEventService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/clinicalEventService')>();
  return {
    ...actual,
    getEvent: vi.fn(),
    updateEvent: vi.fn(),
  };
});

async function renderExplorer(): Promise<HTMLElement> {
  let container!: HTMLElement;
  await act(async () => {
    const result = render(
      React.createElement(
        MemoryRouter,
        { initialEntries: ['/anatomy'] },
        React.createElement(AnatomyExplorer),
      ),
    );
    container = result.container;
  });
  return container;
}

describe('W4 changed controls: rendered target classes and preserved state', () => {
  it('anatomy category chips carry the >=24px class and aria-pressed persists across a double toggle', async () => {
    const container = await renderExplorer();
    const chips = Array.from(container.querySelectorAll<HTMLButtonElement>('button[aria-pressed]'));
    expect(chips.length).toBeGreaterThanOrEqual(7);
    for (const chip of chips) {
      expect(chip.className, `chip target classes: ${chip.className}`).toContain('py-1.5');
    }
    const chip = chips[0]!;
    expect(chip).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(chip);
    expect(chip).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(chip);
    expect(chip).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(chip);
    expect(chip).toHaveAttribute('aria-pressed', 'true');
  });

  it('the figure select keeps its label, >=24px min size and a visible keyboard focus ring, and Clear clears active chips once', async () => {
    const container = await renderExplorer();
    const select = container.querySelector<HTMLSelectElement>('select');
    expect(select).not.toBeNull();
    expect(select!.className).toContain('min-h-6');
    expect(select!.getAttribute('aria-label')).toBe('anatomy.figure_select');
    expect(select!.className, 'select must keep an explicit focus-visible ring').toContain(
      'focus-visible:outline-2',
    );
    expect(select!.className).toContain('focus-visible:outline-offset-2');
    expect(select!.className).toContain('focus-visible:outline-[var(--as-focus-ring)]');
    expect(select!.className, 'outline-hidden needs a focus-visible replacement').toContain(
      'focus-visible:outline-solid',
    );
    const selectSource = readFileSync(join(REPO_ROOT, 'frontend/src/pages/Anatomy/AnatomyExplorer.tsx'), 'utf8');
    expect(
      /min-h-6 min-w-6 outline-hidden focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-\[var\(--as-focus-ring\)\]/.test(
        selectSource,
      ),
      'AnatomyExplorer figure select source must pin the focus-visible ring classes',
    ).toBe(true);
    fireEvent.change(select!, { target: { value: 'man-front' } });
    expect(select!.value).toBe('man-front');

    const chip = container.querySelectorAll<HTMLButtonElement>('button[aria-pressed]')[0]!;
    fireEvent.click(chip);
    const clear = Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((b) =>
      b.textContent?.includes('anatomy.clear'),
    );
    expect(clear).toBeDefined();
    expect(clear!.className).toContain('min-h-6');
    fireEvent.click(clear!);
    expect(chip).toHaveAttribute('aria-pressed', 'false');
    expect(container.querySelectorAll('button').length).toBeGreaterThan(0);
  });
});

// ---------------------------------------------------------------------------
// Tests — rendered DOM assertions for the W4 changed controls (plan DoD):
// BiomarkerList + ClinicalEventDetail here; ExaminationDetail in
// src/tests/ux/semantics.test.tsx beside its existing render infrastructure.
// ---------------------------------------------------------------------------

const LocationProbe: React.FC = () => {
  const location = useLocation();
  return React.createElement('div', { 'data-testid': 'location-probe' }, location.pathname);
};

const biomarkerFixture = {
  id: 'bm-1',
  definitionId: 'def-1',
  displayName: 'Glucose',
  slug: 'glucose',
  valueType: 'quantity',
  interpretation: 'normal',
  value: { raw: 5, normalized: 5 },
  unit: { rawSymbol: 'mmol/L', normalizedSymbol: 'mmol/L' },
  referenceRange: {
    raw: { min: 4, max: 6 },
    standard: { min: 4, max: 6 },
    displayText: '4-6',
  },
  source: { date: '2026-01-01T00:00:00Z', filename: 'lab.pdf' },
  isTelemetry: false,
  isUnmapped: false,
  info: 'Glucose marker info',
  _rawJson: { history: [] },
};

describe('W4 changed controls: rendered DOM assertions (BiomarkerList / ClinicalEventDetail)', () => {
  it('BiomarkerList Info icon renders min-h-6/min-w-6 and opens exactly one info modal; sort headers stay TH and toggle', () => {
    const { container } = render(
      React.createElement(
        MemoryRouter,
        null,
        React.createElement(BiomarkerList, {
          biomarkers: [biomarkerFixture],
          groupedData: [['Group', [biomarkerFixture]]],
          viewMode: 'table',
          showCharts: false,
          showDate: false,
          showSource: false,
        } as never),
      ),
    );
    const icon = Array.from(container.querySelectorAll('svg')).find((svg) =>
      (svg.getAttribute('class') ?? '').includes('min-h-6'),
    );
    expect(icon, 'Info icon with min-h-6/min-w-6 must render').toBeDefined();
    expect(icon!.getAttribute('class')).toContain('min-w-6');

    fireEvent.click(icon!);
    act(() => undefined);
    expect(container.querySelectorAll('.z-dropdown')).toHaveLength(1);
    expect(container.textContent).toContain('Glucose marker info');
    fireEvent.click(icon!);
    act(() => undefined);
    expect(container.querySelectorAll('.z-dropdown')).toHaveLength(1);

    const sortTh = Array.from(container.querySelectorAll('th')).find((th) =>
      th.textContent?.includes('examination_detail.biomarkers.table.biomarker'),
    );
    expect(sortTh, 'DataTable sortable header must render as TH').toBeDefined();
    expect(sortTh!.tagName).toBe('TH');
    const sortButton = within(sortTh!).getByRole('button');
    fireEvent.click(sortButton);
    act(() => undefined);
    expect(sortTh!.querySelector('svg.lucide-arrow-up'), 'sort handler fires').not.toBeNull();
    fireEvent.click(sortButton);
    act(() => undefined);
    expect(sortTh!.querySelector('svg.lucide-arrow-down'), 'sort handler toggles').not.toBeNull();
  });

  it('ClinicalEventDetail back button renders min-h-6 and navigates exactly once per activation', async () => {
    vi.mocked(getEvent).mockRejectedValueOnce(new Error('missing'));
    const { container } = render(
      React.createElement(
        MemoryRouter,
        { initialEntries: ['/prev-page', '/events/e1'], initialIndex: 1 },
        React.createElement(
          Routes,
          null,
          React.createElement(Route, {
            path: '/events/:eventId',
            element: React.createElement(ClinicalEventDetail),
          }),
          React.createElement(Route, { path: '*', element: React.createElement(LocationProbe) }),
        ),
      ),
    );
    const back = await waitFor(() => {
      const found = Array.from(container.querySelectorAll('button')).find(
        (button) => button.textContent?.trim() === 'common.back',
      );
      expect(found, 'not-found back button must render').toBeDefined();
      return found!;
    });
    expect(back.className).toContain('min-h-6');
    fireEvent.click(back);
    await waitFor(() =>
      expect(container.querySelector('[data-testid="location-probe"]')!.textContent).toBe('/prev-page'),
    );
  });

  it('ClinicalEventDetail graph/anatomy buttons render min-h-6 and fire their handlers once', async () => {
    vi.mocked(getEvent).mockResolvedValueOnce({
      id: 'e1',
      patient_id: 'p1',
      title: 'Migraine',
      status: 'ACTIVE',
      type_details: { name: 'Neurology', slug: 'migraine', color: '#6366f1' },
      onset_date: '2026-01-01T00:00:00Z',
      event_metadata: { body_location: { id: 'bs-1' } },
      occurrences: [],
      examinations: [],
      observations: [],
    } as never);
    vi.mocked(anatomyService.get).mockResolvedValueOnce({
      id: 'bs-1',
      slug: 'heart',
      name: 'Heart',
      category: 'ORGAN',
      class_concept_slug: 'organ',
    } as never);
    const { container } = render(
      React.createElement(
        MemoryRouter,
        { initialEntries: ['/events/e1'] },
        React.createElement(
          Routes,
          null,
          React.createElement(Route, {
            path: '/events/:eventId',
            element: React.createElement(ClinicalEventDetail),
          }),
          React.createElement(Route, { path: '*', element: React.createElement(LocationProbe) }),
        ),
      ),
    );
    const findByTextPart = async (part: string): Promise<HTMLButtonElement> =>
      waitFor(() => {
        const found = Array.from(container.querySelectorAll('button')).find((button) =>
          button.textContent?.includes(part),
        );
        expect(found, `button containing ${part} must render`).toBeDefined();
        return found! as HTMLButtonElement;
      });
    const graphButton = await findByTextPart('View Relations Graph');
    const anatomyButton = await findByTextPart('Open Anatomy Explorer');
    expect(graphButton.className).toContain('min-h-6');
    expect(anatomyButton.className).toContain('min-h-6');
    expect(container.textContent).toContain('events.clinical_overview');

    fireEvent.click(graphButton);
    await waitFor(() =>
      expect(container.querySelectorAll('[data-testid="graph-modal-mock"]')).toHaveLength(1),
    );
    fireEvent.click(graphButton);
    act(() => undefined);
    expect(container.querySelectorAll('[data-testid="graph-modal-mock"]')).toHaveLength(1);

    fireEvent.click(anatomyButton);
    await waitFor(() =>
      expect(container.querySelector('[data-testid="location-probe"]')!.textContent).toBe('/anatomy'),
    );
  });
});

// ---------------------------------------------------------------------------
// Tests — auditCaptureGuard negative fixtures (shared with capture-w4)
// ---------------------------------------------------------------------------

function captureThrown(fn: () => unknown): string {
  try {
    fn();
  } catch (error) {
    return String(error);
  }
  return '';
}

const assembled = (...parts: string[]): string => parts.join('');

const SECRET_SAMPLE = assembled('demo-secret', '-value-', '1');
const SECRET_SAMPLE_2 = assembled('system-secret', '-value-', '2');
const JWT_SAMPLE = assembled('ey', 'JhbGciOiJIUzI1NiJ9.', 'ey', 'JzdWIiOiIxIn0.', 'sig');
const BEARER_SAMPLE = assembled('Bearer ', 'abcdef', 'ghijklmn');
const COOKIE_SAMPLE = assembled('sessionid=', 'abc123def456', 'ghi789');
const COOKIE_HEADER_SAMPLE = assembled('session=', 'abc123def', '456');
const COOKIE_PAIR_SAMPLE = assembled('session=', 'abc123', '; token=', 'def456');
const PLANTED_SAMPLE = assembled('planted-residue-', '9f8e7d', '6c');
const HEX_SAMPLE = assembled('deadbeef', 'deadbeef');
const URL_PASSWORD_SAMPLE = assembled('url-pass', 'word-1234');
const DB_URL_SAMPLE = assembled(
  'postgresql+asyncpg://capture-user:',
  URL_PASSWORD_SAMPLE,
  '@db:5432/neuronection_health_demo',
);
const SHORT_DB_URL_SAMPLE = assembled('postgresql+asyncpg://u:', 'p', '@db:5432/neuronection_health_demo');

describe('auditCaptureGuard (shared capture guards)', () => {
  it('masks/omits every sensitive audit field and rejects unmasked or foreign fields', () => {
    for (const field of SENSITIVE_AUDIT_FIELDS) {
      expect(isSensitiveAuditField(field)).toBe(true);
    }
    for (const field of SAFE_AUDIT_FIELDS) {
      expect(isSensitiveAuditField(field)).toBe(false);
    }
    const safe = maskAuditRow({
      created_at: '2026-12-25T10:00:00Z',
      seq: 7,
      action: 'auth.login',
      resource_type: 'session',
      outcome: 'ok',
      system_row: true,
      user_id: 'leaky',
      entry_hash: 'leaky',
    });
    expect(Object.keys(safe).sort()).toEqual([...SAFE_AUDIT_FIELDS].sort());
    expect(() => assertAuditRowMasked(safe)).not.toThrow();
    expect(() => assertAuditRowMasked({ user_id: '11111111-1111-1111-1111-111111111111' })).toThrow(
      /not masked/,
    );
    expect(() => assertAuditRowMasked({ old_value: { mfa: ['ADMIN'] } })).toThrow(/not masked/); // # gate-allow: *, audit diff
    expect(() => assertAuditRowMasked({ foreign_column: 'x' })).toThrow(/unexpected field/);
    expect(() => assertAuditRowMasked({ user_id: '[masked]', action: 'auth.login' })).not.toThrow();
  });

  it('fails closed on non-demo or missing server responses and resolves the demo instance', () => {
    const env = { HA_DATABASE_URL: SHORT_DB_URL_SAMPLE };
    expect(resolveDemoInstance(env)).toBe('neuronection_health_demo');
    expect(() => resolveDemoInstance({})).toThrow(/cannot resolve the demo instance/);
    expect(() =>
      assertDemoServer({ demo_mode: true }, { instance: 'neuronection_health_demo', env }),
    ).not.toThrow();
    expect(() => assertDemoServer({ demo_mode: false }, { instance: 'neuronection_health_demo' })).toThrow(
      /demo_mode=true/,
    );
    expect(() => assertDemoServer({}, { instance: 'neuronection_health_demo' })).toThrow(/demo_mode=true/);
    expect(() => assertDemoServer(null, { instance: 'neuronection_health_demo' })).toThrow(
      /no server response/,
    );
    expect(() => assertDemoServer({ demo_mode: true }, { instance: 'neuronection_health_prod' })).toThrow(
      /not the demo instance/,
    );
    const mismatch = captureThrown(() =>
      assertDemoServer({ demo_mode: true }, { instance: 'neuronection_health_prod' }),
    );
    expect(mismatch).toContain('not the demo instance');
    expect(mismatch).not.toContain('neuronection_health_prod');
  });

  it('rejects credential-shaped manifest/reporter records (env values, headers, tokens, cookies)', () => {
    const env = { HA_DEMO_PASSWORD: SECRET_SAMPLE, HA_SYSTEM_PASSWORD: SECRET_SAMPLE_2 };
    expect(() => assertNoCredentialLeak({ instance: 'neuronection_health_demo', demo_mode: true }, env)).not.toThrow();
    expect(() => assertNoCredentialLeak({ note: SECRET_SAMPLE }, env)).toThrow(/env value/);
    expect(() => assertNoCredentialLeak({ note: assembled('saw ', SECRET_SAMPLE, ' in a log line') }, env)).toThrow(
      /env value/,
    );
    expect(() => assertNoCredentialLeak({ headers: { Cookie: COOKIE_HEADER_SAMPLE } }, env)).toThrow(/header key/);
    expect(() => assertNoCredentialLeak({ authorization: 'x' }, env)).toThrow(/header key/);
    expect(() => assertNoCredentialLeak({ 'Set-Cookie': 'x' }, env)).toThrow(/header key/);
    expect(() => assertNoCredentialLeak({ note: BEARER_SAMPLE }, env)).toThrow(/Bearer/);
    expect(() => assertNoCredentialLeak({ note: JWT_SAMPLE }, env)).toThrow(/JWT/);
    expect(() => assertNoCredentialLeak({ note: COOKIE_SAMPLE }, env)).toThrow(/cookie/);
    expect(() =>
      assertNoCredentialLeak({ note: assembled('prefix ', COOKIE_SAMPLE, ' suffix') }, env),
    ).toThrow(/cookie/);
    expect(() => assertNoCredentialLeak({ note: COOKIE_PAIR_SAMPLE }, env)).toThrow(/cookie/);
    expect(() => assertNoCredentialLeak({ nested: [{ deep: SECRET_SAMPLE_2 }] }, env)).toThrow(/env value/);

    const urlEnv = { HA_DATABASE_URL: DB_URL_SAMPLE };
    expect(() => assertNoCredentialLeak({ note: URL_PASSWORD_SAMPLE }, urlEnv)).toThrow(/env value/);
    expect(() =>
      assertNoCredentialLeak({ note: assembled('capture-user:', URL_PASSWORD_SAMPLE) }, urlEnv),
    ).toThrow(/env value/);
    const leak = captureThrown(() => assertNoCredentialLeak({ note: URL_PASSWORD_SAMPLE }, urlEnv));
    expect(leak).not.toContain(URL_PASSWORD_SAMPLE);
  });

  it('assertAuditRowsMasked fails closed with value-free errors (planted residue never echoed)', () => {
    const unmasked = captureThrown(() =>
      assertAuditRowsMasked(
        [
          {
            created_at: 't',
            actor: PLANTED_SAMPLE,
            action: 'a',
            resource: PLANTED_SAMPLE,
            outcome: 'ok',
            hash: PLANTED_SAMPLE,
          },
        ],
        [{ hadResourceId: true, hadEntryHash: true }],
      ),
    );
    expect(unmasked).toContain('actor field is not masked');
    expect(unmasked).not.toContain(PLANTED_SAMPLE);

    const residue = captureThrown(() =>
      assertAuditRowsMasked(
        [
          {
            created_at: 't',
            actor: MASKED_MARKER,
            action: 'a',
            resource: `${MASKED_MARKER} ${HEX_SAMPLE}`,
            outcome: 'ok',
            hash: MASKED_MARKER,
          },
        ],
        [{ hadResourceId: true, hadEntryHash: true }],
      ),
    );
    expect(residue).toContain('residue');
    expect(residue).not.toContain(HEX_SAMPLE);

    const metaMismatch = captureThrown(() =>
      assertAuditRowsMasked([], [{ hadResourceId: false, hadEntryHash: false }]),
    );
    expect(metaMismatch).toContain('covers 1 of 0 rows');

    const envLeak = captureThrown(() =>
      assertAuditRowsMasked(
        [
          {
            created_at: 't',
            actor: MASKED_MARKER,
            action: assembled('read with ', SECRET_SAMPLE),
            resource: 'audit',
            outcome: 'ok',
            hash: MASKED_MARKER,
          },
        ],
        [{ hadResourceId: false, hadEntryHash: true }],
        { HA_DEMO_PASSWORD: SECRET_SAMPLE },
      ),
    );
    expect(envLeak).toContain('env value');
    expect(envLeak).not.toContain(SECRET_SAMPLE);

    expect(() =>
      assertAuditRowsMasked(
        [
          {
            created_at: 't',
            actor: MASKED_MARKER,
            action: 'a',
            resource: `Examination ${MASKED_MARKER}`,
            outcome: 'ok',
            hash: MASKED_MARKER,
          },
        ],
        [{ hadResourceId: true, hadEntryHash: true }],
      ),
    ).not.toThrow();

    expect(() =>
      assertAuditRowsMasked(
        [{ created_at: 't', actor: MASKED_MARKER, action: 'a', resource: 'audit', outcome: 'ok', hash: '' }],
        [{ hadResourceId: false, hadEntryHash: false }],
      ),
    ).not.toThrow();
  });
});

// ---------------------------------------------------------------------------
// Tests — anatomy category resolver (inherited-property slug fixtures)
// ---------------------------------------------------------------------------

function fixtureContrast(fgHex: string, bgHex: string): number {
  const luminance = (hex: string): number => {
    const raw = hex.replace('#', '');
    const lin = [0, 2, 4].map((offset) => {
      const c = parseInt(raw.slice(offset, offset + 2), 16) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * lin[0]! + 0.7152 * lin[1]! + 0.0722 * lin[2]!;
  };
  const a = luminance(fgHex);
  const b = luminance(bgHex);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

describe('anatomy category resolver: inherited-property slugs fall back to OTHER', () => {
  const KNOWN_KEYS = [
    'SYSTEM',
    'REGION',
    'ORGAN',
    'ORGAN_PART',
    'TISSUE',
    'CELL',
    'SUBSTANCE',
    'JOINT',
    'OTHER',
  ];

  it('resolves crafted prototype slugs to OTHER with the pinned AA pair and keeps normal slugs/categories', () => {
    for (const slug of [
      'constructor',
      'toString',
      'hasOwnProperty',
      'valueOf',
      '__proto__',
      '__defineGetter__',
    ]) {
      expect(anatomyCategoryKeyOf({ category: null, class_concept_slug: slug }), slug).toBe('OTHER');
      expect(
        anatomyCategoryKeyOf({ category: null, class_concept_slug: slug.toUpperCase() }),
        slug,
      ).toBe('OTHER');
    }
    expect(anatomyCategoryKeyOf({ category: null, class_concept_slug: 'system' })).toBe('SYSTEM');
    expect(anatomyCategoryKeyOf({ category: null, class_concept_slug: 'organ-part' })).toBe('ORGAN_PART');
    expect(anatomyCategoryKeyOf({ category: 'CELL', class_concept_slug: 'system' })).toBe('CELL');

    const fallbackHue = CATEGORY_COLORS.OTHER;
    expect(fallbackHue).toBe('#6b7280');
    expect(categoryForeground(fallbackHue)).toBe('#ffffff');
    expect(fixtureContrast('#ffffff', fallbackHue)).toBeGreaterThanOrEqual(4.5);

    for (const slug of ['system', 'constructor', '__proto__', null]) {
      expect(KNOWN_KEYS).toContain(anatomyCategoryKeyOf({ category: null, class_concept_slug: slug }));
    }
    for (const category of Object.keys(CATEGORY_COLORS)) {
      expect(KNOWN_KEYS).toContain(anatomyCategoryKeyOf({ category }));
    }
  });
});
