#!/usr/bin/env node
// check-zh-hans.mjs — H3 substitute gate (plan 73 P6; H3 waived by H12).
// Runs on the health app's zh-Hans catalogue (no build needed).
//
// The catalogue is one nested `common` namespace per locale file; `flatten`
// below walks every namespace, so the checks apply to each leaf string.
//
// Asserts, for frontend/src/locales/zh-Hans.json:
//   - no Traditional-only Han characters (documented proper-name exceptions)
//   - 您 and 你 are not mixed within the catalogue (waiver H3)
//   - {placeholders} / {{placeholders}} and <markup> match the en source key
//   - no untranslated strings (byte-identical to en, minus proper names,
//     brands, URLs, emails, numbers and placeholders)
//   - every target key exists in en (extra keys are the translation gate's job,
//     but reporting them here names the file:line)
//
// Findings are printed as `zh-Hans.json:<line>: <key path>: <message>`; any
// finding exits 1.

import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');
const SOURCE = join(ROOT, 'frontend/src/locales/en.json');
const TARGET = join(ROOT, 'frontend/src/locales/zh-Hans.json');

// Unambiguous Traditional-only forms (standard Simplified uses a different
// character). Curated, not exhaustive: the review pass is the quality gate;
// this is the mechanical smoke test the H3 waiver names. 臺/灣 are proper-name
// forms (see PROPER_NAME_EXCEPTIONS) and remain in the list so the scanner
// still sees them outside those names.
const TRADITIONAL_ONLY = new Set([
  '與','為','這','個','們','來','時','說','會','對','開','關','國','學','覺','應','當','經','過','還','進','樣','麼','點','電','話','語','讀','寫','聽','見','讓','給','從','東','車','門','問','間','實','現','發','變','體','認','識','謝','請','誰','嗎','雖','隨','難','雞','鳥','魚','龍','龜','雲','臺','灣','爺','媽','兒','孫','愛','戀','憂','慮','歡','樂','傷','腦','軟','網','資','訊','設','備','驗','證','儲','檔','選','擇','刪','編','輯','複','製','貼','連','線','帳','號','碼','隱','錯','誤','幫','裡','於','項','內','圖','聲','視','麥','風','鍵','盤','螢','頁','結','載','預','階','簡','單','雜','確','敗','輸','夾','統','務','機','遠','離','註','冊','員','戶','轉','傳','級','無','啟','鎖','鑰','憑','權','絕','許','訂','別','數','總','計','範','圍','週','鐘','現','齡','餘','該','須','夠','沒','則','後','馬','暫','繼','續','試','匯',
]);

// Common medical/administrative Traditional-only forms. Their Simplified
// forms are 医药检报导动态际画标题类组织构制厂业产质据库显输. `Set.add`
// dedupes the ones already curated above (現, 輸).
for (const char of '醫藥檢報導動態際畫標題類組織構製廠業產質據庫顯輸') {
  TRADITIONAL_ONLY.add(char);
}

// Proper names that legitimately keep a Traditional form in zh-Hans copy.
// Removed from the value before the character scan, so 臺灣/臺北 pass while a
// stray 臺 anywhere else still fails.
const PROPER_NAME_EXCEPTIONS = [
  '臺灣', '臺北', '臺中', '臺南', '臺東', '高雄', '香港', '澳門', '繁體中文', '繁體',
];

// Byte-identical values that are legitimately untranslated (names, brands,
// protocol/format tokens). Anything else identical to en is a finding.
const UNTRANSLATED_OK = new Set([
  'Neuronection', 'GitHub', 'Discord', 'LinkedIn', 'X', 'Health Assistant',
  'Career Assistant', 'Study Assistant', 'Desktop Assistant', 'Apache-2.0',
  'Docker', 'Docker Compose', 'Dockerfile', 'FastAPI', 'PostgreSQL',
  'TimescaleDB', 'Celery', 'Redis', 'React', 'Vite', 'Android', 'Kotlin',
  'Python', 'TypeScript', 'Linux', 'Windows', 'macOS', 'Electron', 'JSON',
  'JSONB', 'API', 'CPU', 'RAM', 'GB', 'KB', 'MB', 'MCP', 'SDK', 'CLI', 'URL',
  'SQL', 'SQLite', 'CV', 'AI', 'MIT', 'GPL', 'OpenAI', 'Anthropic', 'Google',
  'Gemini', 'Claude', 'GPT', 'LLM', 'BYOK', 'PWA', 'ORM', 'YAML', 'TOML',
  'FHIR', 'HL7', 'OCR', 'PDF', 'CSV', 'AES', 'TLS', 'HTTPS', 'HTTP', 'SaaS',
  'UI', 'UX', 'OS', 'ID', 'IP', 'DNS', 'SMTP', 'OAuth', 'SAML', 'SSO',
  'Kubernetes', 'nginx', 'Cloudflare', 'Gitea', 'GitHub Actions', 'Homebrew',
  'apt', 'pip', 'npm', 'pnpm', 'uv', 'cargo', 'git', 'main', 'beta', 'alpha',
  'CV Studio', 'SRS', 'LaTeX', 'Markdown',
  'KaTeX', 'PDF', 'EPUB', 'Study Assistant', 'YouTube', 'arXiv',
  'OpenAlex', 'Crossref', 'SSE',
  'Health Assistant AI', 'YYYY-MM-DD (ISO)', 'MacBook Touch ID',
  '123 Main St', '123 Main St, Athens, 10000, GR',
]);


const PLACEHOLDER = /\{\{?[A-Za-z0-9_]+\}?\}/g;
const MARKUP = /<\/?[A-Za-z][^>]*>/g;

const flatten = (value, prefix = []) => {
  if (typeof value === 'string') return [{ path: prefix, value }];
  if (Array.isArray(value)) {
    return value.flatMap((item, i) => flatten(item, [...prefix, String(i)]));
  }
  if (value && typeof value === 'object') {
    return Object.entries(value).flatMap(([key, item]) => flatten(item, [...prefix, key]));
  }
  return [];
};

const tokens = (value, rx) => (value.match(rx) ?? []).sort();

/**
 * Check one zh-Hans catalogue against its en source.
 * Returns { findings, strings } — findings are `target:line: key: message`.
 */
function checkZhHans(sourcePath, targetPath) {
  const findings = [];
  const fail = (line, path, message) => findings.push(`${targetPath}:${line}: ${path}: ${message}`);

  const source = JSON.parse(readFileSync(sourcePath, 'utf8'));
  const sourceLeaves = flatten(source);
  const sourceByPath = new Map(sourceLeaves.map((leaf) => [leaf.path.join('.'), leaf.value]));

  if (!existsSync(targetPath)) {
    findings.push(`${targetPath}: missing — the translation run must create it`);
    return { findings, strings: 0 };
  }

  const raw = readFileSync(targetPath, 'utf8');
  let target;
  try {
    target = JSON.parse(raw);
  } catch (error) {
    findings.push(`${targetPath}: does not parse: ${error.message}`);
    return { findings, strings: 0 };
  }

  const targetLeaves = flatten(target);
  if (targetLeaves.length === 0) {
    findings.push(`${targetPath}: empty (0 strings) — the translation run must fill it`);
    return { findings, strings: 0 };
  }

  const lines = raw.split('\n');
  const lineFor = (leaf) => {
    const needle = JSON.stringify(leaf.value);
    const byValue = lines.findIndex((line) => line.includes(needle));
    if (byValue !== -1) return byValue + 1;
    const key = leaf.path[leaf.path.length - 1];
    const byKey = lines.findIndex((line) => line.trim().startsWith(`"${key}"`));
    return byKey === -1 ? 1 : byKey + 1;
  };

  // Legitimately identical to en: machine identifiers (`google`,
// `openai_compatible`), keyboard shortcuts, single letters/units and
// placeholder-only templates (`{{value}} MB`, `v{{version}}`).
const SHORTCUT = /^(?:Ctrl|Alt|Shift|Cmd|Meta|Esc|Enter|Tab|Space|K)(?:\s+(?:Ctrl|Alt|Shift|Cmd|Meta|Esc|Enter|Tab|Space|K|[A-Z]))*$/;
const isMachineOrTemplate = (value, sourceValue) => {
  const trimmed = value.trim();
  if (trimmed.length <= 1) return true;
  if (/^[a-z0-9_.:-]+$/.test(trimmed)) return true;
  if (SHORTCUT.test(trimmed)) return true;
  const rest = trimmed.replace(PLACEHOLDER, '').replace(/[\s\p{P}\p{S}]/gu, '');
  if (rest.length <= 1) return true;
  if (/^[A-Z]{1,3}$/.test(rest)) return true;
  // Placeholder-bearing labels whose only literal text is a unit/format.
  if (PLACEHOLDER.test(sourceValue) && /^[A-Za-z%×·#./-]{0,4}$/.test(rest)) return true;
  return false;
};

const isCodeOrUrl = (value) =>
    /^(?:https?:\/\/|mailto:|\/|#)/.test(value) ||
    /^[\s\p{P}\p{S}\p{N}]+$/u.test(value) ||
    !/\p{L}/u.test(value);

  let youCount = 0;
  let ninCount = 0;
  let firstYou;
  let firstNin;

  for (const leaf of targetLeaves) {
    const keyPath = leaf.path.join('.');
    const line = lineFor(leaf);
    const sourceValue = sourceByPath.get(keyPath);

    if (sourceValue === undefined) {
      fail(line, keyPath, 'key is not in the en source (extra key)');
    } else {
      const sourcePlaceholders = tokens(sourceValue, PLACEHOLDER);
      const targetPlaceholders = tokens(leaf.value, PLACEHOLDER);
      if (sourcePlaceholders.join('|') !== targetPlaceholders.join('|')) {
        fail(
          line,
          keyPath,
          `placeholders differ — en [${sourcePlaceholders.join(', ')}] zh-Hans [${targetPlaceholders.join(', ')}]`,
        );
      }
      const sourceMarkup = tokens(sourceValue, MARKUP);
      const targetMarkup = tokens(leaf.value, MARKUP);
      if (sourceMarkup.join('|') !== targetMarkup.join('|')) {
        fail(
          line,
          keyPath,
          `markup differs — en [${sourceMarkup.join(', ')}] zh-Hans [${targetMarkup.join(', ')}]`,
        );
      }
      if (
        leaf.value === sourceValue &&
        !UNTRANSLATED_OK.has(leaf.value) &&
        !isCodeOrUrl(leaf.value) &&
        !isMachineOrTemplate(leaf.value, sourceValue)
      ) {
        if (/^©\s*\d{4}\s+Neuronection$/.test(leaf.value.trim())) continue;
        fail(line, keyPath, `untranslated string (identical to en: "${leaf.value.slice(0, 60)}")`);
      }
    }

    let cleaned = leaf.value;
    for (const exception of PROPER_NAME_EXCEPTIONS) {
      cleaned = cleaned.split(exception).join('');
    }
    for (const char of cleaned) {
      if (TRADITIONAL_ONLY.has(char)) {
        fail(line, keyPath, `Traditional-only Han character "${char}" — zh-Hans must use the Simplified form`);
      }
    }

    const you = (leaf.value.match(/(?<!迷)您/g) ?? []).length;
    const nin = (leaf.value.match(/(?<!迷)你/g) ?? []).length;
    youCount += you;
    ninCount += nin;
    if (you && firstYou === undefined) firstYou = { line, path: keyPath };
    if (nin && firstNin === undefined) firstNin = { line, path: keyPath };
  }

  if (youCount > 0 && ninCount > 0) {
    const first = firstYou.line <= firstNin.line ? firstYou : firstNin;
    fail(
      first.line,
      first.path,
      `mixed register — 您 (${youCount}) and 你 (${ninCount}) both appear in the zh-Hans catalogue (waiver H3)`,
    );
  }

  return { findings, strings: targetLeaves.length };
}

/** Negative controls: each fixture must FAIL for the named reason. */
function selfTest() {
  let failures = 0;
  const check = (name, ok) => {
    if (ok) console.log(`  ok: ${name}`);
    else {
      failures += 1;
      console.error(`  FAIL: ${name}`);
    }
  };

  const dir = mkdtempSync(join(tmpdir(), 'check-zh-hans-'));
  const source = { common: { close: 'Close', help: 'Help {count} <code>x</code>' } };
  const sourcePath = join(dir, 'en.json');
  writeFileSync(sourcePath, JSON.stringify(source, null, 2));

  const run = (target) => {
    const targetPath = join(dir, `zh-${Math.random().toString(36).slice(2)}.json`);
    writeFileSync(targetPath, JSON.stringify(target, null, 2));
    return checkZhHans(sourcePath, targetPath).findings;
  };

  const clean = run({ common: { close: '关闭', help: '帮助 {count} <code>x</code>' } });
  check('clean fixture passes', clean.length === 0);
  check(
    'Traditional-only character is rejected',
    run({ common: { close: '關閉', help: '帮助 {count} <code>x</code>' } }).some((f) =>
      f.includes('Traditional-only'),
    ),
  );
  for (const char of ['醫', '藥', '檢']) {
    check(
      `medical Traditional character ${char} is rejected`,
      run({ common: { close: char, help: '帮助 {count} <code>x</code>' } }).some((f) =>
        f.includes('Traditional-only'),
      ),
    );
  }
  check(
    'mixed register is rejected',
    run({ common: { close: '关闭', help: '您好，你 {count} <code>x</code>' } }).some((f) =>
      f.includes('mixed register'),
    ),
  );
  check(
    'placeholder drift is rejected',
    run({ common: { close: '关闭', help: '帮助 <code>x</code>' } }).some((f) =>
      f.includes('placeholders differ'),
    ),
  );
  check(
    'untranslated string is rejected',
    run({ common: { close: 'Close', help: '帮助 {count} <code>x</code>' } }).some((f) =>
      f.includes('untranslated string'),
    ),
  );
  check(
    'empty catalogue is rejected',
    run({}).some((f) => f.includes('empty (0 strings)')),
  );

  rmSync(dir, { recursive: true, force: true });
  if (failures > 0) {
    console.error(`check-zh-hans self-test FAILED (${failures})`);
    process.exit(1);
  }
  console.log('check-zh-hans self-test passed');
}

if (process.argv.includes('--self-test')) {
  selfTest();
} else {
  const { findings, strings } = checkZhHans(SOURCE, TARGET);
  if (findings.length > 0) {
    console.error(`check-zh-hans: FAIL — ${findings.length} problem(s):\n${findings.map((f) => `  - ${f}`).join('\n')}`);
    process.exit(1);
  }
  console.log(`check-zh-hans: OK — ${strings} strings: no Traditional-only characters, register consistent, placeholders/markup intact, no untranslated strings.`);
}
