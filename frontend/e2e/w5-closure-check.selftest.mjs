#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { validateClosureData, validateManualEvidenceText, computeAccountHandle, buildManifest, REQUIRED_CAPTURE_SCENES } from './w5-closure-check.mjs';
import { allowlistDigest } from './w5-guard-policy.mjs';
import { loadArtifactPatterns } from './artifact-guard.mjs';

const failures = [];
const check = (name, fn) => { try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); } };
const expectFail = (name, fixture, pattern) => {
  const res = validateClosureData(fixture);
  if (res.ok) failures.push(`${name}: expected failure but passed`);
  else if (pattern && !res.errors.some((e) => pattern.test(e))) failures.push(`${name}: missing error ${pattern}: ${res.errors.join('; ')}`);
};

const commitSha = 'a'.repeat(40);
const baseSha = '3dabdb364953743a23f0cd7bc58652f94bf81dfd';
const runNonce = 'run-1234567890';
const userId = '11111111-1111-4111-8111-111111111111';
const patterns = loadArtifactPatterns();
const digestMap = (value = true) => Object.fromEntries(new Array(31).fill(0).map((_, i) => [`p${i}`, value]));
const manualText = `---
deferredResidualMap: {"dialogs/modals":["UX-INT-20"]}
scopeLimit: 390/1366 only; 1920/2560 owned by 0020 W4
uxXc10KeyboardScroll: pass evidence/manual-keyboard.md
localeMechanism: GET-only /api/v1/settings/effective route-fulfill settings.localization.language=<locale> sources.localization.language=user; writes:0; documentElement.lang attested
demo_mode: true
---
# Manual evidence
## mobile drawer
pass en el es de fr zh-Hans
## tabs
pass
## dialogs/modals
pass; overlay-centering; dvh/max-height; critical metadata untruncated; --as-focus-ring; no translate-*; body-region scroll
## route transitions/skeleton/loading
pass
## states & recovery
pass
## search palette
pass
## form errors
pass
## records list
pass; critical metadata untruncated; catalog observation; settings
## settings
pass
`;
function validFixture() {
  const oneEntry = { ruleId: 'color-contrast', routeId: 'dashboard', viewport: 'phone-390', theme: 'light', nodeCount: 1 };
  const img = (file) => ({ file, route: '/', viewportTheme: '390-light', outcome: 'checked', affected: false, checklist: { noCredentialEmailIdentifierToken: true }, provenanceRecordPath: 'capture-provenance.json' });
  const images = ['a.png','b.png','c.png','d.png','e.png','f.png','g.png','h.png','i.png','j.png','k.png'].map(img);
  const allowEntries = Array.from({ length: 1 }, () => ({ just: true }));
  return {
    patterns,
    checks: { commitSha, runNonce, expectedBaseSha: baseSha, implementerHandle: 'tooling-dev' },
    reportMeta: { closureMode: true, measureMode: false, mutateDisableDetector: false, uxMode: 'full', commitSha, runNonce },
    reportRows: [oneEntry],
    reportSkips: { skipped: 0 },
    popup: { exit: 0, commitSha, runNonce, mutateDisableDetector: false, browsers: ['chromium', 'firefox', 'webkit'] },
    guards: {
      matrix: { loginPosts: 1, refreshPosts: 0, distinctUserIpUa: { demo: 1, systemAdmin: 0, total: 1 }, allowedGetByEndpoint: { '/api/v1/admin/audit': 1 }, denied: { gets: [], posts: [], ws: [], frames: [] } },
      popup: { loginPosts: 1, refreshPosts: 0, distinctUserIpUa: { demo: 1, systemAdmin: 0, total: 1 }, allowedGetByEndpoint: {}, denied: { gets: [], posts: [], ws: [], frames: [] } },
      capture: { loginPosts: 1, refreshPosts: 0, distinctUserIpUa: { demo: 1, systemAdmin: 0, total: 1 }, allowedGetByEndpoint: {}, denied: { gets: [], posts: [], ws: [], frames: [] } },
      manual: { loginPosts: 12, refreshPosts: 0, distinctUserIpUa: { demo: 6, systemAdmin: 6, total: 12 }, allowedGetByEndpoint: {}, localeInterceptions: { count: 12, byLocale: { en: 2, el: 2, es: 2, de: 2, fr: 2, 'zh-Hans': 2 }, writes: 0 }, denied: { gets: [], posts: [], ws: [], frames: [] } },
    },
    records: {
      coverage: { exit: 0, W5_RUN_NONCE: runNonce, W5_COMMIT_SHA: commitSha, inputSha256: 'b'.repeat(64) },
      negative: { exit: 0, W5_RUN_NONCE: runNonce, W5_COMMIT_SHA: commitSha, inputSha256: 'b'.repeat(64) },
      mutate: { exit: 0, W5_RUN_NONCE: runNonce, W5_COMMIT_SHA: commitSha, inputSha256: 'b'.repeat(64) },
      writers: { exit: 0, W5_RUN_NONCE: runNonce, W5_COMMIT_SHA: commitSha, inputSha256: 'b'.repeat(64), activeOtherSessions: [] },
      cleanup: { exit: 0, W5_RUN_NONCE: runNonce, W5_COMMIT_SHA: commitSha, inputSha256: 'b'.repeat(64), userId, deletedAt: new Date().toISOString(), verified: true, deletionVerified: true, cleanupTargetVerified: true },
      manualCheck: { exit: 0, W5_RUN_NONCE: runNonce, W5_COMMIT_SHA: commitSha, inputSha256: 'b'.repeat(64) },
      invariants: { exit: 0, W5_RUN_NONCE: runNonce, W5_COMMIT_SHA: commitSha, inputSha256: 'b'.repeat(64), match: true, beforeCounts: { patients: 1 }, afterCounts: { patients: 1 }, exclusions: [], guardCounts: { loginPosts: 1 }, phase: 'after' },
      manualInvariants: { exit: 0, W5_RUN_NONCE: runNonce, W5_COMMIT_SHA: commitSha, inputSha256: 'b'.repeat(64), match: true, beforeCounts: { patients: 1 }, afterCounts: { patients: 1 }, exclusions: [], guardCounts: { loginPosts: 12, refreshPosts: 0 }, phase: 'after-manual' },
    },
    residuals: { version: 1, baseSha, baseJsonSha256: 'c'.repeat(64), entries: [oneEntry], overflow: [] },
    residualsSha256: 'd'.repeat(64),
    baseJsonSha256: 'c'.repeat(64),
    baseShaFromJson: baseSha,
    manualEvidenceText: manualText,
    configPin: { trace: 'off', video: 'off', screenshot: 'off', serviceWorkers: 'block', storageState: false, metadata: true },
    guardContextMax: { matrix: { '/api/v1/admin/audit': 1 }, popup: {}, capture: {}, manual: {} },
    guardContextFiles: { matrix: 1, popup: 1, capture: 1, manual: 12 },
    evidenceDirOk: true,
    verificationOnlyScopeOk: true,
    scopeDisallowedPaths: [],
    localeMechanism: { method: 'get-only-effective-settings-route-fulfill', endpoint: 'GET /api/v1/settings/effective', overrideKeys: ['settings.localization.language', 'sources.localization.language'], writes: 0, locales: ['en', 'el', 'es', 'de', 'fr', 'zh-Hans'], renderedLocales: ['en', 'el', 'es', 'de', 'fr', 'zh-Hans'], attestation: 'documentElement.lang + manual evidence' },
    securityReview: { reviewer: 'security-reviewer', date: '2026-12-26', commitSha, residualId: 'RS-PROC-1', status: 'open', owner: 'ilias', expiry: 'W6/020-W4 closure', acknowledged: true, ownerAccepted: true, ledgerRef: 'RS-PROC-1 row', ledgerSha256: 'e'.repeat(64) },
    allowlistReview: { reviewer: 'security-reviewer', date: '2026-12-26', commitSha, sortedEntriesSha256: allowlistDigest(), entries: [] },
    baselineReview: { reviewer: 'tester', date: '2026-12-26', baseSha, baseJsonSha256: 'c'.repeat(64), residualsSha256: 'd'.repeat(64), method: 'full', artifactPath: 'base.json' },
    docsImageReview: { reviewer: 'ux-designer', date: '2026-12-26', images: images, scopeNote: 'reviewed-no-change' },
    plan0020Text: 'docs-image carry-forward row exists',
    ledgerRow: '| RS-PROC-1 | accepted | signed 2026-12-26 by ilias | owner ilias expiry W6/020-W4 closure |',
    ledgerRowSha256: 'e'.repeat(64),
    securityResiduals: [{ id: 'RS-PROC-1', status: 'open', owner: 'ilias', expiry: 'W6/020-W4 closure' }],
    coreClean: true, headEqualsCommit: true, baseIsAncestor: true, prHeadOk: true,
    coreAllowlistDigests: digestMap(true),
    evidenceMediaTracked: false,
    capture: { manifest: { instance: 'neuronection_health_demo', demoMode: true, commitSha, runNonce, scenes: REQUIRED_CAPTURE_SCENES, viewports: new Array(5).fill({}), themes: ['light','dark'], captureCount: 2 }, provenance: [{ path: 'captures/a.png', sha256: 'a'.repeat(64), masked: true }, { path: 'captures/b.png', sha256: 'b'.repeat(64), masked: true }] },
    captureFilesOk: true,
  };
}
// valid baseline fixture uses allowlist entries from canonical policy
const baseFix = validFixture();
baseFix.allowlistReview.entries = (await import('./w5-guard-policy.mjs')).getAllowlist().map((e) => ({ method: e.method, pathTemplate: e.pathTemplate, sideEffectFree: e.sideEffectFree, sideEffect: e.sideEffect, bound: e.bound, guardReportKey: e.guardReportKey, justification: e.justification }));
check('valid fixture passes', () => { const r = validateClosureData(baseFix); if (!r.ok) throw new Error(r.errors.join('; ')); });
// manual evidence fixtures
check('manual evidence valid', () => { const r = validateManualEvidenceText(manualText, { patterns }); if (!r.ok) throw new Error(r.errors.join('; ')); });
check('manual gap uxXc10 fails', () => { const r = validateManualEvidenceText(manualText.replace('uxXc10KeyboardScroll: pass evidence/manual-keyboard.md', 'uxXc10KeyboardScroll: gap owner 0024'), { patterns }); if (r.ok) throw new Error('should fail'); });
check('manual missing locale fails', () => { const r = validateManualEvidenceText(manualText.replace(/zh-Hans/g, 'zh'), { patterns }); if (r.ok) throw new Error('should fail'); });
check('manual not-run fails', () => { const r = validateManualEvidenceText(manualText + '\nnot-run\n', { patterns }); if (r.ok) throw new Error('should fail'); });
check('manual missing localeMechanism fails', () => { const r = validateManualEvidenceText(manualText.replace(/^localeMechanism:.*$/m, ''), { patterns }); if (r.ok) throw new Error('should fail'); });
check('manual secret fails', () => { const r = validateManualEvidenceText(manualText + '\ncontact demo@example.test\n', { patterns }); if (r.ok) throw new Error('should fail'); });

// negatives
const mutate = (fn) => { const f = structuredClone(baseFix); f.allowlistReview.entries = baseFix.allowlistReview.entries; fn(f); return f; };
expectFail('skipped route', mutate((f) => { f.reportSkips.skipped = 1; }), /skipped/);
expectFail('measure mode', mutate((f) => { f.reportMeta.measureMode = true; }), /measureMode/);
expectFail('mutate disabled', mutate((f) => { f.reportMeta.mutateDisableDetector = true; }), /mutateDisableDetector/);
expectFail('stale report nonce', mutate((f) => { f.reportMeta.runNonce = 'old'; }), /runNonce/);
expectFail('unknown baseline entry', mutate((f) => { f.residuals.entries.push({ ruleId: 'target-size', routeId: 'dashboard', viewport: 'phone-390', theme: 'light', nodeCount: 1 }); }), /stale baseline/);
expectFail('padded nodeCount', mutate((f) => { f.reportRows = [{ ruleId: 'color-contrast', routeId: 'dashboard', viewport: 'phone-390', theme: 'light', nodeCount: 99 }]; }), /above/);
expectFail('stale baseline entry', mutate((f) => { f.residuals.entries.push({ ruleId: 'label-content-name-mismatch', routeId: 'settings-personas', viewport: 'phone-390', theme: 'light', nodeCount: 1 }); }), /stale baseline/);
expectFail('stale expected-base-sha', mutate((f) => { f.checks.expectedBaseSha = '5d0336191445d9bed4161748fd4154de04618ba9'; }), /baseSha/);
expectFail('missing popup browser', mutate((f) => { f.popup.browsers = ['chromium', 'firefox']; }), /webkit/);
expectFail('missing popup report', mutate((f) => { delete f.popup; }), /popup/);
expectFail('denied unlisted GET', mutate((f) => { f.guards.matrix.denied.gets.push({ method: 'GET', pathNormalized: '/api/v1/unlisted' }); }), /denied gets/);
expectFail('denied POST', mutate((f) => { f.guards.matrix.denied.posts.push({ method: 'POST', pathNormalized: '/api/v1/delete' }); }), /denied posts/);
expectFail('raw IP in guard', mutate((f) => { f.guards.matrix.ip = '127.0.0.1'; }), /raw IP/);
expectFail('missing coverage record', mutate((f) => { delete f.records.coverage; }), /record missing coverage/);
expectFail('nonzero negative record', mutate((f) => { f.records.negative.exit = 1; }), /negative exit nonzero/);
expectFail('missing cleanup deletedAt', mutate((f) => { delete f.records.cleanup.deletedAt; }), /cleanup verification/);
expectFail('cleanup target false', mutate((f) => { f.records.cleanup.cleanupTargetVerified = false; }), /cleanup verification/);
expectFail('invariants match false', mutate((f) => { f.records.invariants.match = false; }), /invariants match/);
expectFail('manual invariants missing', mutate((f) => { delete f.records.manualInvariants; }), /manualInvariants/);
expectFail('manual invariants phase wrong', mutate((f) => { f.records.manualInvariants.phase = 'after'; }), /manual invariants/);
expectFail('writers active session', mutate((f) => { f.records.writers.activeOtherSessions = [{ role: 'x', count: 1 }]; }), /writers activeOtherSessions/);
expectFail('manual checker nonzero', mutate((f) => { f.records.manualCheck.exit = 2; }), /manualCheck exit nonzero/);
expectFail('manual uxXc gap', mutate((f) => { f.manualEvidenceText = f.manualEvidenceText.replace('uxXc10KeyboardScroll: pass evidence/manual-keyboard.md', 'uxXc10KeyboardScroll: gap owner 0024'); }), /uxXc10/);
expectFail('security review missing owner acceptance', mutate((f) => { f.securityReview.ownerAccepted = false; }), /owner acceptance/);
expectFail('security review reviewer equals implementer', mutate((f) => { f.securityReview.reviewer = 'tooling-dev'; }), /reviewer equals implementer/);
expectFail('security review reviewer email', mutate((f) => { f.securityReview.reviewer = 'demo@example.test'; }), /role\/handle/);
expectFail('owner ledger row missing', mutate((f) => { f.ledgerRow = ''; }), /ledger row/);
expectFail('owner ledger row unsigned', mutate((f) => { f.ledgerRow = '| RS-PROC-1 | open | owner ilias expiry W6/020-W4 closure |'; }), /ledger row/);
expectFail('allowlist digest drift', mutate((f) => { f.allowlistReview.sortedEntriesSha256 = '0'.repeat(64); }), /digest mismatch/);
expectFail('allowlist missing justification', mutate((f) => { f.allowlistReview.entries[0].justification = ''; }), /missing justification/);
expectFail('baseline review hash mismatch', mutate((f) => { f.baselineReview.baseJsonSha256 = '0'.repeat(64); }), /baseline-review/);
expectFail('capture missing scene', mutate((f) => { f.capture.manifest.scenes = f.capture.manifest.scenes.filter((x) => x !== 'route:dashboard'); }), /capture scene missing/);
expectFail('capture missing manifest', mutate((f) => { delete f.capture; }), /capture manifest missing/);
expectFail('capture files missing', mutate((f) => { f.captureFilesOk = false; }), /capture files/);
expectFail('docs review missing affected', mutate((f) => { delete f.docsImageReview.images[0].affected; }), /affected boolean/);
expectFail('docs affected without handoffRef', mutate((f) => { f.docsImageReview.images[0].affected = true; }), /handoffRef/);
expectFail('docs affected without carry-forward row', mutate((f) => { f.docsImageReview.images[0].affected = true; f.docsImageReview.images[0].handoffRef = '0020 W4'; f.plan0020Text = 'no row'; }), /carry-forward/);
expectFail('docs reviewer implementer', mutate((f) => { f.docsImageReview.reviewer = 'tooling-dev'; }), /reviewer equals implementer/);
expectFail('tracked media', mutate((f) => { f.evidenceMediaTracked = true; }), /tracked media/);
expectFail('meta locale writes', mutate((f) => { f.guards.manual.localeInterceptions.writes = 1; }), /manual locale writes/);
expectFail('locale missing', mutate((f) => { delete f.guards.manual.localeInterceptions.byLocale.el; }), /missing locale el/);
expectFail('dirty core tree', mutate((f) => { f.coreClean = false; }), /not clean/);
expectFail('HEAD mismatch', mutate((f) => { f.headEqualsCommit = false; }), /HEAD does not equal/);
expectFail('base not ancestor', mutate((f) => { f.baseIsAncestor = false; }), /ancestor/);
expectFail('allowlist digest uncommitted', mutate((f) => { f.coreAllowlistDigests = digestMap(false); }), /digest mismatch/);
expectFail('config pin trace on', mutate((f) => { f.configPin.trace = 'on'; }), /config pins invalid/);
expectFail('config pin storageState persisted', mutate((f) => { f.configPin.storageState = 'state.json'; }), /config pins invalid/);
expectFail('evidence dir outside canonical root', mutate((f) => { f.evidenceDirOk = false; }), /outside canonical/);
expectFail('verification-only scope violation', mutate((f) => { f.verificationOnlyScopeOk = false; f.scopeDisallowedPaths = ['frontend/src/pages/X.tsx']; }), /verification-only scope violated/);
expectFail('allowlist bound exceeded', mutate((f) => { f.guards.matrix.allowedGetByEndpoint['/api/v1/documents/:id/download'] = 9999; }), /bound exceeded/);
expectFail('allowlist per-context bound exceeded', mutate((f) => { f.guardContextMax.matrix['/api/v1/settings/effective'] = 999; f.guards.matrix.allowedGetByEndpoint['/api/v1/settings/effective'] = 1; }), /per-context bound exceeded/);
expectFail('guard context files missing', mutate((f) => { f.guardContextFiles.popup = 0; }), /guard context files missing/);
expectFail('allowlist entry bound mismatch', mutate((f) => { f.allowlistReview.entries[0].bound += 1; }), /bound mismatch/);
expectFail('allowlist entry side-effect mismatch', mutate((f) => { f.allowlistReview.entries[0].sideEffectFree = !f.allowlistReview.entries[0].sideEffectFree; }), /side-effect mismatch/);
expectFail('security ledger hash missing', mutate((f) => { delete f.securityReview.ledgerSha256; }), /ledgerSha256/);
expectFail('locale mechanism rendered incomplete', mutate((f) => { f.localeMechanism.renderedLocales = ['en']; }), /renderedLocales/);

check('accountHandle deterministic and opaque', () => {
  const h = computeAccountHandle(userId, runNonce);
  if (!/^[0-9a-f]{64}$/.test(h) || h.includes(userId)) throw new Error('accountHandle invalid');
});
check('manifest has opaque accountHandle only', () => {
  const m = buildManifest({ ...baseFix, localeMechanism: baseFix.localeMechanism });
  if (JSON.stringify(m).includes(userId)) throw new Error('manifest leaked raw userId');
  if (!m.systemAdminAccount?.accountHandle) throw new Error('manifest missing accountHandle');
});

if (failures.length) {
  console.error('w5-closure-check.selftest FAILED');
  for (const f of failures) console.error(' -', f);
  process.exit(1);
}
console.log('w5-closure-check.selftest OK');
