#!/usr/bin/env node
/** Plan 0022 W5 — fail-closed selftested SYSTEM_ADMIN cleanup/verification wrapper. */
import { createHash } from 'node:crypto';
import { existsSync, lstatSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, relative, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const CORE_ROOT = resolve(FRONTEND_ROOT, '..');
const RESULTS_ROOT = resolve(FRONTEND_ROOT, 'test-results');
const PY = [resolve(CORE_ROOT, 'backend/venv/bin/python'), resolve(CORE_ROOT, 'backend/.venv/bin/python'), resolve(CORE_ROOT, '../core/.venv/bin/python'), resolve(CORE_ROOT, '../core/backend/venv/bin/python')].find(existsSync);

const PY_CLEANUP = String.raw`
import asyncio, datetime, json, os, sys, uuid
def load_env(path):
    for line in open(path, encoding='utf-8'):
        s=line.strip()
        if not s or s.startswith('#') or '=' not in s: continue
        k,v=s.split('=',1); k=k.strip()
        if k in os.environ: continue
        if k.startswith(('POSTGRES_','HA_','REDIS_')): os.environ[k]=v.strip().strip('"').strip("'")
async def main():
    env_file=os.environ.get('HA_ENV_FILE')
    if not env_file: print('cleanup failed: env file required', file=sys.stderr); sys.exit(2)
    load_env(env_file)
    payload=json.loads(sys.stdin.read() or '{}')
    try:
        uid=uuid.UUID(str(payload.get('userId','')))
    except Exception:
        print('cleanup failed: invalid recorded id', file=sys.stderr); sys.exit(2)
    nonce=str(payload.get('nonce',''))
    if not nonce:
        print('cleanup failed: missing nonce marker', file=sys.stderr); sys.exit(2)
    tenant_id_raw=str(payload.get('tenantId') or '')
    tenant_uid=None
    if tenant_id_raw:
        try:
            tenant_uid=uuid.UUID(tenant_id_raw)
        except Exception:
            print('cleanup failed: invalid recorded tenant id', file=sys.stderr); sys.exit(2)
    from sqlalchemy import text
    from app.core.database import AsyncSessionLocal, engine
    try:
        async with AsyncSessionLocal() as session:
            db=(await session.execute(text('SELECT current_database()'))).scalar_one()
            if db != 'neuronection_health_demo':
                print('cleanup failed: non-demo database refused', file=sys.stderr); sys.exit(3)
            demo=(await session.execute(text("SELECT value FROM instance_settings WHERE key='demo_mode'"))).scalar_one_or_none()
            if str(demo).lower() != 'true':
                print('cleanup failed: demo_mode not true', file=sys.stderr); sys.exit(3)
            row=(await session.execute(text('SELECT id, role::text, settings FROM users WHERE id = :uid'), {'uid': uid})).mappings().first()
            if row is None:
                print(json.dumps({'deleted': False, 'verified': True, 'deletionVerified': True, 'cleanupTargetVerified': True, 'deletedAt': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'userId': str(uid)}))
                return
            role=str(row['role'] or '').upper()
            settings=row['settings'] or {}
            marker=settings.get('synthetic_w5_nonce') if isinstance(settings, dict) else None
            if role != 'SYSTEM_ADMIN' or marker != nonce:
                print('cleanup failed: target role/marker mismatch (zero writes)', file=sys.stderr); sys.exit(4)
            if tenant_uid is not None:
                trow=(await session.execute(text('SELECT id, settings FROM tenants WHERE id = :tid'), {'tid': tenant_uid})).mappings().first()
                if trow is None:
                    print('cleanup failed: recorded synthetic tenant missing (zero writes)', file=sys.stderr); sys.exit(4)
                tsettings=trow['settings'] or {}
                if not isinstance(tsettings, dict) or tsettings.get('synthetic_w5_nonce') != nonce:
                    print('cleanup failed: synthetic tenant marker mismatch (zero writes)', file=sys.stderr); sys.exit(4)
                other=(await session.execute(text('SELECT count(*) FROM users WHERE tenant_id = :tid AND id <> :uid'), {'tid': tenant_uid, 'uid': uid})).scalar_one()
                if other:
                    print('cleanup failed: synthetic tenant still has other users (zero writes)', file=sys.stderr); sys.exit(4)
            # explicit dependent cleanup only for this user where no FK cascade guarantees removal
            await session.execute(text('DELETE FROM auth_sessions WHERE user_id = :uid'), {'uid': uid})
            for table in ('notification_recipients','notification_deliveries','notification_subscriptions','mobile_push_targets'):
                try:
                    await session.execute(text(f'DELETE FROM {table} WHERE user_id = :uid'), {'uid': uid})
                except Exception:
                    await session.rollback()
                    raise
            await session.execute(text('DELETE FROM users WHERE id = :uid'), {'uid': uid})
            if tenant_uid is not None:
                await session.execute(text('DELETE FROM tenants WHERE id = :tid'), {'tid': tenant_uid})
            await session.commit()
            left=(await session.execute(text('SELECT 1 FROM users WHERE id = :uid'), {'uid': uid})).first()
            if left is not None:
                print('cleanup failed: user row still present', file=sys.stderr); sys.exit(5)
            print(json.dumps({'deleted': True, 'verified': True, 'deletionVerified': True, 'cleanupTargetVerified': True, 'deletedAt': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'userId': str(uid)}))
    finally:
        if engine:
            await engine.dispose()
asyncio.run(main())
`;

export function resolveCleanupOut(outArg, cwd = process.cwd()) {
  if (!outArg) throw new Error('w5-system-admin-cleanup: --out required');
  if (String(outArg).includes('frontend/frontend')) throw new Error('w5-system-admin-cleanup: nested frontend/frontend --out rejected');
  const abs = isAbsolute(outArg) ? resolve(outArg) : resolve(cwd, outArg);
  const rel = relative(RESULTS_ROOT, abs);
  if (rel.startsWith('..') || isAbsolute(rel)) throw new Error('w5-system-admin-cleanup: --out must resolve inside frontend/test-results/');
  if (rel.split('/').includes('..')) throw new Error('w5-system-admin-cleanup: --out traversal rejected');
  if (!/^w5-system-admin-cleanup(-trap)?\.json$/.test(rel)) throw new Error('w5-system-admin-cleanup: unexpected cleanup record name');
  return abs;
}

export function validateIdentity(identity) {
  if (!identity || typeof identity !== 'object') throw new Error('w5-system-admin-cleanup: invalid identity');
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(identity.userId || ''))) throw new Error('w5-system-admin-cleanup: invalid recorded userId');
  if (identity.role !== 'SYSTEM_ADMIN') throw new Error('w5-system-admin-cleanup: identity role mismatch');
  if (!identity.nonce || String(identity.nonce).length < 8) throw new Error('w5-system-admin-cleanup: identity nonce missing');
  if (identity.syntheticTenantId != null && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(identity.syntheticTenantId))) throw new Error('w5-system-admin-cleanup: invalid syntheticTenantId');
  return identity;
}

export function simulateCleanupFixture({ users, sessions, notifications, audit, userId, nonce, tenantId = null, tenants = new Map() }) {
  const user = users.get(userId);
  if (!user) return { verified: true, deletionVerified: true, cleanupTargetVerified: true, deleted: false, users, sessions, notifications, audit, tenants };
  if (user.role !== 'SYSTEM_ADMIN' || user.marker !== nonce) throw new Error('cleanup marker/role mismatch');
  if (tenantId) {
    const tenant = tenants.get(tenantId);
    if (!tenant || tenant.marker !== nonce) throw new Error('synthetic tenant marker mismatch');
    if ([...users.values()].some((u) => u.id !== userId && u.tenantId === tenantId)) throw new Error('synthetic tenant has other users');
  }
  users.delete(userId);
  if (tenantId) tenants.delete(tenantId);
  for (const k of [...sessions.keys()]) if (sessions.get(k).user_id === userId) sessions.delete(k);
  for (const k of [...notifications.keys()]) if (notifications.get(k).user_id === userId) notifications.delete(k);
  // append-only audit rows retained; chain intact
  return { verified: true, deletionVerified: true, cleanupTargetVerified: true, deleted: true, users, sessions, notifications, audit, tenants };
}

function selfTest() {
  const fails = [];
  const t = (name, cond) => { if (!cond) fails.push(name); };
  const expectThrow = (name, fn) => { try { fn(); fails.push(`${name}: expected throw`); } catch { /* ok */ } };
  // path resolution: cd frontend and cd core root both accepted; nested/out-of-tree rejected
  t('out-frontend-cwd', resolveCleanupOut('test-results/w5-system-admin-cleanup.json', FRONTEND_ROOT) === resolve(RESULTS_ROOT, 'w5-system-admin-cleanup.json'));
  t('out-core-cwd', resolveCleanupOut('frontend/test-results/w5-system-admin-cleanup-trap.json', CORE_ROOT) === resolve(RESULTS_ROOT, 'w5-system-admin-cleanup-trap.json'));
  expectThrow('nested-out', () => resolveCleanupOut('frontend/frontend/test-results/w5-system-admin-cleanup.json', FRONTEND_ROOT));
  expectThrow('outside-out', () => resolveCleanupOut('/tmp/w5-system-admin-cleanup.json'));
  expectThrow('unexpected-name', () => resolveCleanupOut('test-results/other.json', FRONTEND_ROOT));
  // identity & marker fixtures
  const uid = '11111111-1111-4111-8111-111111111111';
  const nonce = 'nonce-' + 'x'.repeat(12);
  const tenantId = '22222222-2222-4222-8222-222222222222';
  validateIdentity({ userId: uid, role: 'SYSTEM_ADMIN', createdAt: new Date().toISOString(), nonce });
  validateIdentity({ userId: uid, role: 'SYSTEM_ADMIN', createdAt: new Date().toISOString(), nonce, syntheticTenantId: tenantId });
  expectThrow('identity-role', () => validateIdentity({ userId: uid, role: 'ADMIN', nonce }));
  expectThrow('identity-tenant', () => validateIdentity({ userId: uid, role: 'SYSTEM_ADMIN', nonce, syntheticTenantId: 'bad' }));
  expectThrow('identity-sql', () => validateIdentity({ userId: "x'; DROP TABLE users", role: 'SYSTEM_ADMIN', nonce }));
  // create -> login -> delete -> verify fixture with dependent rows + audit chain preserved
  const auditRow = { chain_key: 'system', seq: 1, entry_hash: 'a'.repeat(64) };
  const users = new Map([[uid, { role: 'SYSTEM_ADMIN', marker: nonce }]]);
  const sessions = new Map([['s1', { user_id: uid }]]);
  const notifications = new Map([['n1', { user_id: uid }]]);
  const audit = [auditRow];
  const res = simulateCleanupFixture({ users, sessions, notifications, audit, userId: uid, nonce });
  t('delete-verified', res.deleted && res.deletionVerified && res.cleanupTargetVerified && users.size === 0 && sessions.size === 0 && notifications.size === 0);
  t('audit-chain-retained', res.audit.length === 1 && res.audit[0].entry_hash === 'a'.repeat(64));
  const again = simulateCleanupFixture({ users, sessions, notifications, audit, userId: uid, nonce });
  t('idempotent-absent', again.verified && again.deletionVerified && again.deleted === false);
  const tUsers = new Map([[uid, { id: uid, role: 'SYSTEM_ADMIN', marker: nonce, tenantId }]]);
  const tTenants = new Map([[tenantId, { marker: nonce }]]);
  const tres = simulateCleanupFixture({ users: tUsers, sessions: new Map(), notifications: new Map(), audit, userId: uid, nonce, tenantId, tenants: tTenants });
  t('synthetic-tenant-deleted', tres.deleted && tTenants.size === 0);
  const tOtherUsers = new Map([[uid, { id: uid, role: 'SYSTEM_ADMIN', marker: nonce, tenantId }], ['u2', { id: 'u2', role: 'USER', tenantId }]]);
  expectThrow('synthetic-tenant-other-users', () => simulateCleanupFixture({ users: tOtherUsers, sessions: new Map(), notifications: new Map(), audit, userId: uid, nonce, tenantId, tenants: new Map([[tenantId, { marker: nonce }]]) }));
  const wrong = new Map([[uid, { role: 'SYSTEM_ADMIN', marker: 'other' }]]);
  expectThrow('marker-mismatch-zero-writes', () => simulateCleanupFixture({ users: wrong, sessions: new Map(), notifications: new Map(), audit, userId: uid, nonce }));
  t('marker-mismatch-preserved', wrong.has(uid));
  if (fails.length) { console.error('w5-system-admin-cleanup.selftest FAILED'); fails.forEach((f) => console.error(' -', f)); process.exit(1); }
  console.log('w5-system-admin-cleanup.selftest OK');
}

function main() {
  const argv = process.argv.slice(2);
  if (argv.includes('--self-test')) { selfTest(); return; }
  let identityFile = null; let outArg = null;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--identity-file') identityFile = argv[++i];
    else if (argv[i] === '--out') outArg = argv[++i];
    else throw new Error(`w5-system-admin-cleanup: unknown arg ${argv[i]}`);
  }
  if (!identityFile) throw new Error('w5-system-admin-cleanup: --identity-file required');
  const out = resolveCleanupOut(outArg);
  const idPath = isAbsolute(identityFile) ? identityFile : resolve(process.cwd(), identityFile);
  if (!existsSync(idPath)) throw new Error('w5-system-admin-cleanup: identity file missing');
  const st = lstatSync(idPath);
  if (!st.isFile() || st.isSymbolicLink()) throw new Error('w5-system-admin-cleanup: identity file must be a regular file');
  if ((st.mode & 0o077) !== 0) throw new Error('w5-system-admin-cleanup: identity file must be 0600');
  const identity = validateIdentity(JSON.parse(readFileSync(idPath, 'utf8')));
  if (!process.env.HA_ENV_FILE) throw new Error('w5-system-admin-cleanup: HA_ENV_FILE required');
  if (!PY) throw new Error('w5-system-admin-cleanup: backend venv python not found');
  const env = {
    PATH: process.env.PATH || '/usr/bin:/bin', HOME: process.env.HOME || '/tmp',
    PYTHONPATH: `${resolve(CORE_ROOT, 'backend')}:${CORE_ROOT}`, HA_ENV_FILE: process.env.HA_ENV_FILE,
  };
  const res = spawnSync(PY, ['-c', PY_CLEANUP], { env, cwd: CORE_ROOT, shell: false, encoding: 'utf8', input: JSON.stringify({ userId: identity.userId, nonce: identity.nonce, tenantId: identity.syntheticTenantId || '' }) });
  if (res.status !== 0) throw new Error('w5-system-admin-cleanup: deletion/verification failed (value-free)');
  let result;
  try { result = JSON.parse(String(res.stdout || '').trim().split('\n').filter(Boolean).pop()); } catch { throw new Error('w5-system-admin-cleanup: malformed helper output'); }
  if (!result.verified || !result.deletionVerified || !result.cleanupTargetVerified || String(result.userId) !== identity.userId) throw new Error('w5-system-admin-cleanup: verification fields missing/mismatched');
  const record = {
    command: `w5-system-admin-cleanup --identity-file <redacted> --out ${outArg}`,
    exit: 0,
    deletedAt: result.deletedAt || new Date().toISOString(),
    verified: true,
    deletionVerified: true,
    cleanupTargetVerified: true,
    userId: identity.userId,
    timestamp: new Date().toISOString(),
    W5_RUN_NONCE: process.env.W5_RUN_NONCE || '',
    W5_COMMIT_SHA: process.env.W5_COMMIT_SHA || '',
    inputSha256: createHash('sha256').update(JSON.stringify({ userId: identity.userId, nonce: identity.nonce, verified: true })).digest('hex'),
  };
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, JSON.stringify(record, null, 2) + '\n');
  console.log(JSON.stringify({ ok: true, verified: true }));
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { main(); } catch (e) { console.error(e.message); process.exit(1); }
}
