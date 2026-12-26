#!/usr/bin/env node
/** Plan 0022 W5 — DB before/after invariant snapshot producer/verifier. */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const CORE_ROOT = resolve(FRONTEND_ROOT, '..');
const PYTHON_CANDIDATES = [
  resolve(CORE_ROOT, 'backend/venv/bin/python'),
  resolve(CORE_ROOT, '../core/backend/venv/bin/python'),
];

const PY_SNAPSHOT = String.raw`
import asyncio, base64, datetime, decimal, hashlib, json, os, sys, uuid

def load_env_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith('#') or '=' not in s:
                continue
            k, v = s.split('=', 1)
            k = k.strip()
            if k in os.environ:
                continue
            if not (k.startswith(('POSTGRES_', 'HA_', 'REDIS_'))):
                continue
            os.environ[k] = v.strip().strip('"').strip("'")

async def main():
    env_file = os.environ.get('HA_ENV_FILE')
    if not env_file:
        print('w5-invariants: HA_ENV_FILE required', file=sys.stderr); sys.exit(2)
    load_env_file(env_file)
    from sqlalchemy import text
    from app.core.database import AsyncSessionLocal
    from app.core.config import settings
    db_name = settings.POSTGRES_DB
    if db_name != 'neuronection_health_demo':
        print('w5-invariants: refusing non-demo DB', file=sys.stderr); sys.exit(3)
    excl = {'password_hash', 'full_name', 'email', 'mfa_secret_enc', 'mfa_recovery_codes', 'ip', 'user_agent'}
    def excluded(col):
        c = col.lower()
        return c in excl or c.endswith('_token') or c.endswith('_hash')
    def canon(v):
        if v is None or isinstance(v, (str, int, bool)):
            return v
        if isinstance(v, float):
            return v
        if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
            return v.isoformat()
        if isinstance(v, decimal.Decimal):
            return str(v)
        if isinstance(v, uuid.UUID):
            return str(v)
        if isinstance(v, (bytes, bytearray, memoryview)):
            return base64.b64encode(bytes(v)).decode('ascii')
        if isinstance(v, (list, tuple)):
            return [canon(x) for x in v]
        if isinstance(v, dict):
            return {str(k): canon(val) for k, val in sorted(v.items(), key=lambda kv: str(kv[0]))}
        return str(v)
    async with AsyncSessionLocal() as session:
        curdb = (await session.execute(text('SELECT current_database()'))).scalar_one()
        if curdb != 'neuronection_health_demo':
            print('w5-invariants: connected DB mismatch', file=sys.stderr); sys.exit(3)
        # assert demo_mode true
        demo = (await session.execute(text("SELECT value FROM instance_settings WHERE key='demo_mode'"))).scalar_one_or_none()
        if str(demo).lower() != 'true':
            print('w5-invariants: demo_mode not true', file=sys.stderr); sys.exit(3)
        tables = [r[0] for r in (await session.execute(text("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name"))).all()]
        pk_rows = (await session.execute(text("""
            SELECT c.relname, a.attname
            FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=ANY(i.indkey)
            WHERE i.indisprimary AND n.nspname='public'
            ORDER BY c.relname, array_position(i.indkey, a.attnum)
        """))).all()
        pks = {}
        for t, col in pk_rows:
            pks.setdefault(t, []).append(col)
        out = {'tables': {}, 'exclusions': sorted(excl), 'database': 'neuronection_health_demo'}
        for table in tables:
            qcols = [r[0] for r in (await session.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=:t ORDER BY ordinal_position"), {'t': table})).all()]
            cols = [c for c in qcols if not excluded(c)]
            if not cols:
                cols = qcols
            col_sql = ', '.join('"' + c.replace('"', '""') + '"' for c in cols)
            rows = (await session.execute(text('SELECT ' + col_sql + ' FROM "' + table.replace('"', '""') + '"'))).all()
            pkc = pks.get(table) or [c for c in qcols if c == 'id'] or qcols
            row_list = []
            for r in rows:
                rmap = {c: canon(v) for c, v in zip(cols, r)}
                key_vals = [canon(rmap.get(c, '')) for c in pkc]
                key = '|'.join('' if kv is None else str(kv) for kv in key_vals)
                h = hashlib.sha256(json.dumps(rmap, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
                meta = {}
                if table == 'audit_events':
                    meta = {k: rmap.get(k) for k in ('action', 'resource_type', 'chain_key', 'seq', 'user_id')}
                elif table in ('notification_recipients', 'notification_deliveries', 'notification_subscriptions', 'mobile_push_targets'):
                    meta = {'user_id': rmap.get('user_id')}
                elif table == 'notification_dedup_claims':
                    meta = {'dedup_key': rmap.get('dedup_key'), 'notification_id': rmap.get('notification_id')}
                elif table == 'users':
                    meta = {'id': rmap.get('id'), 'role': rmap.get('role'), 'tenant_id': rmap.get('tenant_id')}
                    # marker presence only (non-secret boolean)
                    settings_val = rmap.get('settings')
                    meta['synthetic'] = bool(isinstance(settings_val, dict) and settings_val.get('synthetic_w5_nonce'))
                elif table == 'auth_sessions':
                    meta = {'user_id': rmap.get('user_id')}
                row_list.append({'key': key, 'hash': h, 'meta': meta})
            row_list.sort(key=lambda x: x['key'])
            out['tables'][table] = {'count': len(rows), 'rows': row_list}
        print(json.dumps(out))

asyncio.run(main())
`;

function pythonBin() {
  for (const p of PYTHON_CANDIDATES) if (existsSync(p)) return p;
  throw new Error('w5-invariants: backend venv python not found');
}

function spawnSnapshot() {
  const py = pythonBin();
  const worktreeBackend = resolve(CORE_ROOT, 'backend');
  const env = {
    PATH: process.env.PATH || '/usr/bin:/bin',
    HOME: process.env.HOME || '/tmp',
    PYTHONPATH: `${worktreeBackend}:${CORE_ROOT}`,
    HA_ENV_FILE: process.env.HA_ENV_FILE || '',
  };
  if (!env.HA_ENV_FILE) throw new Error('w5-invariants: HA_ENV_FILE required');
  const res = spawnSync(py, ['-c', PY_SNAPSHOT], { env, cwd: CORE_ROOT, shell: false, encoding: 'utf8', maxBuffer: 512 * 1024 * 1024 });
  if (res.status !== 0) throw new Error('w5-invariants: snapshot query failed (value-free)');
  try { return JSON.parse(res.stdout); } catch { throw new Error('w5-invariants: invalid snapshot output'); }
}

function arrayEq(a, b) { return JSON.stringify(a) === JSON.stringify(b); }

export function compareSnapshots(before, after, guard, opts = {}) {
  const errors = [];
  const bTables = before?.tables ?? {};
  const aTables = after?.tables ?? {};
  const g = guard ?? {};
  const loginPosts = Number(g.loginPosts) || 0;
  const refreshPosts = Number(g.refreshPosts) || 0;
  const systemAdminLogins = Number(g.distinctUserIpUa?.systemAdmin) || 0;
  const totalAuthEvents = loginPosts + Math.min(refreshPosts, 8 * Math.max(1, loginPosts + 1));
  const allowedGet = g.allowedGetByEndpoint ?? {};
  const tracked = opts.trackedUserIds
    ? new Set(opts.trackedUserIds)
    : (() => {
        const set = new Set();
        for (const row of bTables.users?.rows ?? []) {
          const m = row.meta || {};
          const role = String(m.role || '').toUpperCase();
          if (m.synthetic === true || role === 'ADMIN') {
            if (m.id) { set.add(String(m.id)); set.add(`user:${m.id}`); }
          }
        }
        return set;
      })();
  const mutableTables = new Set(['auth_sessions', 'audit_events', 'audit_chain_heads', 'notifications', 'notification_recipients', 'notification_deliveries', 'notification_dedup_claims', 'notification_subscriptions', 'users']);
  const tableNames = new Set([...Object.keys(bTables), ...Object.keys(aTables)]);
  for (const table of tableNames) {
    const b = bTables[table];
    const a = aTables[table];
    if (!b || !a) { errors.push(`table presence changed ${table}`); continue; }
    if (!mutableTables.has(table)) {
      if (b.count !== a.count || !arrayEq(b.rows, a.rows)) errors.push(`domain table changed ${table} before=${b.count} after=${a.count}`);
      continue;
    }
    if (table === 'users') {
      const bMap = new Map(b.rows.map((r) => [r.key, r]));
      const aMap = new Map(a.rows.map((r) => [r.key, r]));
      if (bMap.size !== aMap.size) errors.push(`users row set changed before=${bMap.size} after=${aMap.size}`);
      for (const [key, row] of bMap) {
        const nrow = aMap.get(key);
        if (!nrow) { errors.push('users row deleted'); continue; }
        if (nrow.hash !== row.hash) {
          const synthetic = Boolean(row.meta?.synthetic);
          const trackedOk = tracked ? tracked.has(key) : false;
          if (!synthetic && !trackedOk) errors.push('third-account users row changed');
        }
      }
      continue;
    }
    if (table === 'audit_chain_heads') {
      if (b.count !== a.count) errors.push(`audit_chain_heads row count changed before=${b.count} after=${a.count}`);
      const bKeys = new Set(b.rows.map((r) => r.key));
      const aKeys = new Set(a.rows.map((r) => r.key));
      for (const k of bKeys) if (!aKeys.has(k)) errors.push('audit_chain_heads row removed');
      for (const k of aKeys) if (!bKeys.has(k)) errors.push('audit_chain_heads row added');
      const bAudit = new Map((bTables.audit_events?.rows || []).map((r) => [r.key, r]));
      const addedAudit = (aTables.audit_events?.rows || []).filter((r) => !bAudit.has(r.key));
      const changedHeads = a.rows.filter((r) => {
        const old = b.rows.find((x) => x.key === r.key);
        return old && old.hash !== r.hash;
      });
      if (changedHeads.length && addedAudit.length === 0) errors.push('audit_chain_heads changed without new audit rows');
      for (const row of addedAudit) {
        const ck = String(row.meta?.chain_key || '');
        if (!aKeys.has(ck)) errors.push('audit row references missing chain head');
      }
      continue;
    }
    if (table === 'auth_sessions') {
      const bMap = new Map(b.rows.map((r) => [r.key, r]));
      const aMap = new Map(a.rows.map((r) => [r.key, r]));
      const changed = new Set();
      for (const [k, r] of bMap) if (!aMap.has(k) || aMap.get(k).hash !== r.hash) changed.add(k);
      for (const k of aMap.keys()) if (!bMap.has(k)) changed.add(k);
      if (changed.size > totalAuthEvents + 2) errors.push(`auth_sessions changes out of bound (${changed.size})`);
      for (const k of changed) {
        const row = aMap.get(k) ?? bMap.get(k);
        const uid = row?.meta?.user_id;
        if (tracked && uid && !tracked.has(`user:${uid}`) && !tracked.has(String(uid))) errors.push('auth_sessions foreign third-account row');
      }
      continue;
    }
    if (table === 'audit_events') {
      const bMap = new Map(b.rows.map((r) => [r.key, r]));
      const aMap = new Map(a.rows.map((r) => [r.key, r]));
      for (const [k, r] of bMap) {
        const nrow = aMap.get(k);
        if (!nrow || nrow.hash !== r.hash) errors.push('pre-existing audit row mutated/deleted');
      }
      const added = a.rows.filter((r) => !bMap.has(r.key));
      const actions = { authLogin: 0, mfaChallenge: 0, mfaVerify: 0, auditView: 0, readRows: 0, recordAccessDoc: 0, aiPrices: 0, aiCosts: 0 };
      for (const row of added) {
        const m = row.meta || {};
        if (m.action === 'auth.login' && m.resource_type === 'auth') actions.authLogin += 1;
        else if ((m.action === 'auth.mfa_challenge' || m.action === 'auth.mfa_verify') && m.resource_type === 'auth') { if (m.action === 'auth.mfa_challenge') actions.mfaChallenge += 1; else actions.mfaVerify += 1; }
        else if (m.action === 'admin.audit_view' && m.resource_type === 'audit') actions.auditView += 1;
        else if (String(m.action || '').startsWith('read_')) actions.readRows += 1;
        else if (m.action === 'record_access' && m.resource_type === 'Document') actions.recordAccessDoc += 1;
        else if (m.action === 'ai.prices.global_read' && m.resource_type === 'ai_price_override') actions.aiPrices += 1;
        else if (m.action === 'ai.costs.global_read' && m.resource_type === 'ai_call_log') actions.aiCosts += 1;
        else errors.push(`unexpected audit action inserted: ${m.action || 'unknown'}`);
      }
      if (actions.authLogin > loginPosts) errors.push(`auth.login count ${actions.authLogin} > loginPosts ${loginPosts}`);
      if (actions.mfaChallenge > systemAdminLogins || actions.mfaVerify > systemAdminLogins) errors.push('MFA audit rows out of bound for SYSTEM_ADMIN logins');
      const auditListGets = Number(allowedGet['/api/v1/admin/audit']) || 0;
      if (actions.auditView > auditListGets) errors.push(`admin.audit_view count ${actions.auditView} > guard audit GETs ${auditListGets}`);
      const detailGets = Object.entries(allowedGet).filter(([k]) => /^\/api\/v1\/(patients|examinations|documents|medications|allergies)\/:id$/.test(k)).reduce((s, [, v]) => s + Number(v || 0), 0);
      if (actions.readRows > detailGets + 2) errors.push(`read_* audit rows ${actions.readRows} out of bound`);
      const docGets = Number(allowedGet['/api/v1/documents/:id/download']) || 0;
      if (actions.recordAccessDoc > docGets) errors.push(`record_access Document rows ${actions.recordAccessDoc} > download GETs ${docGets}`);
      const priceGets = Number(allowedGet['/api/v1/ai/prices']) || 0;
      if (actions.aiPrices > priceGets) errors.push(`ai.prices.global_read rows ${actions.aiPrices} > prices GETs ${priceGets}`);
      const costGets = Number(allowedGet['/api/v1/ai/usage/costs']) || 0;
      if (actions.aiCosts > costGets) errors.push(`ai.costs.global_read rows ${actions.aiCosts} > costs GETs ${costGets}`);
      continue;
    }
    if (table === 'notification_dedup_claims') {
      const bKeys = new Set(b.rows.map((r) => r.key));
      const added = a.rows.filter((r) => !bKeys.has(r.key));
      const maxNotif = Math.max(1, Number(g.distinctUserIpUa?.total) || 0);
      if (added.length > maxNotif) errors.push(`dedup rows out of bound (${added.length} > ${maxNotif})`);
      for (const row of added) {
        const dk = String(row.meta?.dedup_key || '');
        if (!/^signin:[0-9a-f-]{36}:/.test(dk) && !/^signin:/.test(dk)) errors.push('foreign dedup_key inserted');
      }
      if (b.rows.some((r) => !a.rows.find((x) => x.key === r.key && x.hash === r.hash))) errors.push('notification_dedup_claims mutated/deleted');
      continue;
    }
    if (['notifications', 'notification_recipients', 'notification_deliveries', 'notification_subscriptions'].includes(table)) {
      const bMap = new Map(b.rows.map((r) => [r.key, r]));
      const added = a.rows.filter((r) => !bMap.has(r.key));
      const maxNotif = Math.max(1, (Number(g.distinctUserIpUa?.total) || 0) * 4);
      if (added.length > maxNotif) errors.push(`${table} rows out of bound (${added.length})`);
      for (const row of added) {
        const uid = row.meta?.user_id;
        if (tracked && uid && !tracked.has(`user:${uid}`) && !tracked.has(String(uid))) errors.push(`${table} foreign user row`);
      }
      for (const r of b.rows) if (!a.rows.find((x) => x.key === r.key && x.hash === r.hash)) errors.push(`${table} pre-existing row mutated/deleted`);
      continue;
    }
  }
  return { ok: errors.length === 0, errors };
}

function readSnapshot(path) { return JSON.parse(readFileSync(resolve(path), 'utf8')); }
function writeJson(path, value) { mkdirSync(dirname(resolve(path)), { recursive: true }); writeFileSync(resolve(path), JSON.stringify(value, null, 2) + '\n'); }
function readGuard(paths) {
  const merged = { loginPosts: 0, refreshPosts: 0, distinctUserIpUa: { demo: 0, systemAdmin: 0, total: 0 }, allowedGetByEndpoint: {}, denied: { gets: [], posts: [], ws: [], frames: [] } };
  for (const p of paths) {
    if (!p) continue;
    const g = JSON.parse(readFileSync(resolve(p), 'utf8'));
    merged.loginPosts += Number(g.loginPosts) || 0;
    merged.refreshPosts += Number(g.refreshPosts) || 0;
    merged.distinctUserIpUa.total += Number(g.distinctUserIpUa?.total) || 0;
    merged.distinctUserIpUa.demo += Number(g.distinctUserIpUa?.demo) || 0;
    merged.distinctUserIpUa.systemAdmin += Number(g.distinctUserIpUa?.systemAdmin) || 0;
    for (const [k, v] of Object.entries(g.allowedGetByEndpoint || {})) merged.allowedGetByEndpoint[k] = (merged.allowedGetByEndpoint[k] ?? 0) + (Number(v) || 0);
    for (const b of ['gets', 'posts', 'ws', 'frames']) merged.denied[b].push(...(g.denied?.[b] || []));
  }
  return merged;
}

function countDigests(snapshot) {
  const counts = {};
  for (const [t, v] of Object.entries(snapshot.tables || {})) counts[t] = v.count;
  return counts;
}

function selfTest() {
  const fail = [];
  const t = (name, cond) => { if (!cond) fail.push(name); };
  const mk = (tables) => ({ tables });
  const row = (key, hash, meta = {}) => ({ key, hash, meta });
  const base = mk({
    patients: { count: 1, rows: [row('p1', 'h1')] },
    users: { count: 3, rows: [row('u1', 'uh1', { id: 'u1', synthetic: true, role: 'SYSTEM_ADMIN' }), row('u2', 'uh2', { id: 'u2', synthetic: false, role: 'ADMIN' }), row('u3', 'uh3', { id: 'u3', synthetic: false, role: 'USER' })] },
    auth_sessions: { count: 0, rows: [] },
    audit_events: { count: 1, rows: [row('c|1', 'a1', { action: 'seed', resource_type: 'x', chain_key: 'c', seq: 1 })] },
    audit_chain_heads: { count: 1, rows: [row('c', 'head1')] },
    notification_dedup_claims: { count: 0, rows: [] },
    notifications: { count: 0, rows: [] },
    notification_recipients: { count: 0, rows: [] },
    notification_deliveries: { count: 0, rows: [] },
  });
  const afterLogin = structuredClone(base);
  afterLogin.tables.auth_sessions = { count: 1, rows: [row('s1', 'sh1', { user_id: 'u1' })] };
  afterLogin.tables.audit_events.rows.push(row('c|2', 'a2', { action: 'auth.login', resource_type: 'auth', chain_key: 'c', seq: 2, user_id: 'u1' }));
  afterLogin.tables.audit_events.count += 1;
  t('sanctioned login passes', compareSnapshots(base, afterLogin, { loginPosts: 1, refreshPosts: 0, distinctUserIpUa: { total: 1 }, allowedGetByEndpoint: {} }).ok);
  const afterAudit = structuredClone(base);
  afterAudit.tables.audit_events.rows.push(row('c|2', 'a2', { action: 'admin.audit_view', resource_type: 'audit', chain_key: 'c', seq: 2 }));
  afterAudit.tables.audit_events.count += 1;
  t('bounded audit view passes', compareSnapshots(base, afterAudit, { loginPosts: 0, allowedGetByEndpoint: { '/api/v1/admin/audit': 1 } }).ok);
  const foreignAudit = structuredClone(base);
  foreignAudit.tables.audit_events.rows.push(row('c|2', 'bad', { action: 'record_access', resource_type: 'Document', chain_key: 'c', seq: 2 }));
  foreignAudit.tables.audit_events.count += 1;
  t('foreign record_access fails', !compareSnapshots(base, foreignAudit, { loginPosts: 0, allowedGetByEndpoint: {} }).ok);
  const domain = structuredClone(base);
  domain.tables.patients.rows[0].hash = 'changed';
  t('domain change fails', !compareSnapshots(base, domain, { loginPosts: 0 }).ok);
  const thirdUser = structuredClone(base);
  thirdUser.tables.users.rows[2].hash = 'changed';
  t('third-account users change fails', !compareSnapshots(base, thirdUser, { loginPosts: 0 }).ok);
  const syntheticUser = structuredClone(base);
  syntheticUser.tables.users.rows[0].hash = 'changed';
  t('synthetic user allowed', compareSnapshots(base, syntheticUser, { loginPosts: 0 }).ok);
  const demoUser = structuredClone(base);
  demoUser.tables.users.rows[1].hash = 'changed';
  t('demo admin user allowed', compareSnapshots(base, demoUser, { loginPosts: 0 }).ok);
  const defaultForeignSession = structuredClone(base);
  defaultForeignSession.tables.auth_sessions = { count: 1, rows: [row('s1', 'sh1', { user_id: 'u3' })] };
  t('foreign auth_session fails without explicit tracked set', !compareSnapshots(base, defaultForeignSession, { loginPosts: 1 }).ok);
  const defaultForeignNotif = structuredClone(base);
  defaultForeignNotif.tables.notification_recipients = { count: 1, rows: [row('n1', 'nh1', { user_id: 'u3' })] };
  t('foreign notification fails without explicit tracked set', !compareSnapshots(base, defaultForeignNotif, { loginPosts: 1, distinctUserIpUa: { total: 1 } }).ok);
  const foreignSession = structuredClone(afterLogin);
  t('foreign auth_session fails when tracked', !compareSnapshots(base, foreignSession, { loginPosts: 1 }, { trackedUserIds: ['user:u2'] }).ok);
  const foreignNotif = structuredClone(base);
  foreignNotif.tables.notification_recipients = { count: 1, rows: [row('n1', 'nh1', { user_id: 'u2' })] };
  t('foreign notification fails when tracked', !compareSnapshots(base, foreignNotif, { loginPosts: 1, distinctUserIpUa: { total: 1 } }, { trackedUserIds: ['user:u1'] }).ok);
  const outOfBound = structuredClone(afterAudit);
  t('audit view out of bound fails', !compareSnapshots(base, outOfBound, { loginPosts: 0, allowedGetByEndpoint: { '/api/v1/admin/audit': 0 } }).ok);
  const aiAudit = structuredClone(base);
  aiAudit.tables.audit_events.rows.push(row('c|3', 'a3', { action: 'ai.prices.global_read', resource_type: 'ai_price_override', chain_key: 'c', seq: 3 }));
  aiAudit.tables.audit_events.count += 1;
  t('ai prices audit bounded passes', compareSnapshots(base, aiAudit, { loginPosts: 0, allowedGetByEndpoint: { '/api/v1/ai/prices': 1 } }).ok);
  t('ai prices audit out of bound fails', !compareSnapshots(base, aiAudit, { loginPosts: 0, allowedGetByEndpoint: { '/api/v1/ai/prices': 0 } }).ok);
  const chainHead = structuredClone(afterAudit);
  chainHead.tables.audit_chain_heads = { count: 1, rows: [row('c', 'head2')] };
  t('audit_chain_heads advances with added audit row', compareSnapshots(base, chainHead, { loginPosts: 0, allowedGetByEndpoint: { '/api/v1/admin/audit': 1 } }).ok);
  const chainHeadAlone = structuredClone(base);
  chainHeadAlone.tables.audit_chain_heads = { count: 1, rows: [row('c', 'head2')] };
  t('audit_chain_heads change without audit rows fails', !compareSnapshots(base, chainHeadAlone, { loginPosts: 0 }).ok);
  const preMut = structuredClone(base);
  preMut.tables.audit_events.rows[0].hash = 'mutated';
  t('pre-existing audit mutation fails', !compareSnapshots(base, preMut, { loginPosts: 1 }).ok);
  if (fail.length) { console.error('w5-invariants.selftest FAILED'); fail.forEach((f) => console.error(' -', f)); process.exit(1); }
  console.log('w5-invariants.selftest OK');
}

function main() {
  const argv = process.argv.slice(2);
  if (argv.includes('--self-test')) { selfTest(); return; }
  let phase = 'before'; let beforePath = null; let out = null; const guardPaths = [];
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--phase') phase = argv[++i];
    else if (argv[i] === '--before') beforePath = argv[++i];
    else if (argv[i] === '--out') out = argv[++i];
    else if (argv[i] === '--guard-report') guardPaths.push(argv[++i]);
    else throw new Error(`w5-invariants: unknown arg ${argv[i]}`);
  }
  if (!out) throw new Error('w5-invariants: --out required');
  const nonce = process.env.W5_RUN_NONCE || '';
  const commit = process.env.W5_COMMIT_SHA || '';
  if (phase === 'before') {
    const snap = spawnSnapshot();
    const rec = { version: 1, phase: 'before', command: 'w5-invariants --phase before', W5_RUN_NONCE: nonce, W5_COMMIT_SHA: commit, inputSha256: createHash('sha256').update(JSON.stringify(countDigests(snap))).digest('hex'), timestamp: new Date().toISOString(), snapshot: snap };
    writeJson(out, rec);
    console.log('w5-invariants: before snapshot written');
    return;
  }
  if (!beforePath || guardPaths.length === 0) throw new Error('w5-invariants: --before and --guard-report required');
  const prior = readSnapshot(beforePath);
  const beforeSnap = phase === 'after-manual' ? prior.snapshot : prior.snapshot;
  if (!beforeSnap) throw new Error('w5-invariants: baseline snapshot missing');
  const afterSnap = spawnSnapshot();
  const guard = readGuard(guardPaths);
  const cmp = compareSnapshots(beforeSnap, afterSnap, guard);
  if (!cmp.ok) {
    console.error(`w5-invariants: invariant failure (${cmp.errors.length})`);
    for (const e of cmp.errors.slice(0, 20)) console.error(` - ${e}`);
    process.exit(1);
  }
  const counts = countDigests(afterSnap);
  const rec = {
    version: 1, phase, command: `w5-invariants --phase ${phase}`, exit: 0,
    W5_RUN_NONCE: nonce, W5_COMMIT_SHA: commit,
    inputSha256: createHash('sha256').update(JSON.stringify(counts)).digest('hex'),
    beforeCounts: countDigests(beforeSnap), afterCounts: counts, match: true,
    digestPolicy: 'content-digests-gitignored-only', exclusions: afterSnap.exclusions,
    guardCounts: {
      loginPosts: guard.loginPosts, refreshPosts: guard.refreshPosts,
      distinctUserIpUa: { demo: 0, systemAdmin: 0, total: guard.distinctUserIpUa.total },
      allowedGetByEndpoint: guard.allowedGetByEndpoint,
    },
    snapshot: afterSnap, timestamp: new Date().toISOString(),
  };
  writeJson(out, rec);
  console.log(`w5-invariants: ${phase} OK`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { main(); } catch (e) { console.error(e.message); process.exit(1); }
}
