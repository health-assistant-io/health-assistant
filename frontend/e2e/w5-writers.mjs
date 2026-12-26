#!/usr/bin/env node
/** Plan 0022 W5 — exclusive demo-DB writer precondition check. */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, readdirSync, readlinkSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const CORE_ROOT = resolve(FRONTEND_ROOT, '..');
const OUT = resolve(FRONTEND_ROOT, 'test-results', 'w5-writers.json');
const PY = [resolve(CORE_ROOT, 'backend/venv/bin/python'), resolve(CORE_ROOT, 'backend/.venv/bin/python'), resolve(CORE_ROOT, '../core/.venv/bin/python'), resolve(CORE_ROOT, '../core/backend/venv/bin/python')].find(existsSync);

const PY_QUERY = String.raw`
import asyncio, json, os, sys
def load_env(path):
    for line in open(path, encoding='utf-8'):
        s=line.strip()
        if not s or s.startswith('#') or '=' not in s: continue
        k,v=s.split('=',1); k=k.strip()
        if k in os.environ: continue
        if k.startswith(('POSTGRES_','HA_','REDIS_')): os.environ[k]=v.strip().strip('"').strip("'")
async def main():
    env_file=os.environ.get('HA_ENV_FILE')
    if not env_file: print('w5-writers: HA_ENV_FILE required', file=sys.stderr); sys.exit(2)
    load_env(env_file)
    from sqlalchemy import text
    from app.core.database import AsyncSessionLocal
    async with AsyncSessionLocal() as s:
        db=(await s.execute(text('SELECT current_database()'))).scalar_one()
        if db != 'neuronection_health_demo':
            print('w5-writers: wrong database', file=sys.stderr); sys.exit(3)
        rows=(await s.execute(text("""
            SELECT pid::text, usename, state, application_name, client_addr::text, client_port::text
            FROM pg_stat_activity
            WHERE datname = current_database() AND state = 'active' AND pid <> pg_backend_pid()
        """))).all()
        print(json.dumps([{'pid': r[0], 'role': r[1] or 'unknown', 'state': r[2], 'app': r[3] or '', 'addr': r[4], 'port': r[5]} for r in rows]))
asyncio.run(main())
`;

export function computeActiveOtherSessions(rows) {
  const counts = new Map();
  for (const r of rows || []) {
    const role = String(r.role || 'unknown').slice(0, 40);
    counts.set(role, (counts.get(role) || 0) + 1);
  }
  return [...counts.entries()].map(([role, count]) => ({ role, count })).sort((a, b) => a.role.localeCompare(b.role));
}

export function parseProcNetTcpInodePorts(text) {
  const out = new Map();
  for (const line of String(text || '').split('\n').slice(1)) {
    const parts = line.trim().split(/\s+/);
    if (parts.length < 10) continue;
    const local = parts[1] || '';
    const inode = parts[9];
    const portHex = local.includes(':') ? local.split(':').pop() : '';
    if (!inode || !portHex) continue;
    const port = parseInt(portHex, 16);
    if (Number.isFinite(port) && port > 0) out.set(String(inode), String(port));
  }
  return out;
}

export function discoverExcludedBringupPorts(opts = {}) {
  const procRoot = opts.procRoot || '/proc';
  const coreRoot = opts.coreRoot || CORE_ROOT;
  const excluded = new Set();
  try {
    const pids = readdirSync(procRoot).filter((name) => /^\d+$/.test(name));
    const inodePorts = new Map();
    for (const netFile of ['tcp', 'tcp6']) {
      try {
        const text = readFileSync(`${procRoot}/net/${netFile}`, 'utf8');
        for (const [inode, port] of parseProcNetTcpInodePorts(text)) inodePorts.set(inode, port);
      } catch { /* optional proc file */ }
    }
    for (const pid of pids) {
      try {
        const cwd = readlinkSync(`${procRoot}/${pid}/cwd`);
        if (!cwd.startsWith(coreRoot)) continue;
        const cmd = readFileSync(`${procRoot}/${pid}/cmdline`, 'utf8').replace(/\0/g, ' ');
        if (!/(?:uvicorn|vite)/.test(cmd)) continue;
        for (const fd of readdirSync(`${procRoot}/${pid}/fd`)) {
          let target = '';
          try { target = readlinkSync(`${procRoot}/${pid}/fd/${fd}`); } catch { continue; }
          const m = /^socket:\[(\d+)\]$/.exec(target);
          if (m && inodePorts.has(m[1])) excluded.add(inodePorts.get(m[1]));
        }
      } catch { /* process exited or unreadable */ }
    }
  } catch { /* fail closed: no exclusions */ }
  return excluded;
}

export function filterRowsExcludingPorts(rows, excludedPorts) {
  const excluded = excludedPorts instanceof Set ? excludedPorts : new Set(excludedPorts || []);
  return (rows || []).filter((r) => !excluded.has(String(r.port ?? '')));
}

function storeRecord(record) {
  mkdirSync(dirname(OUT), { recursive: true });
  writeFileSync(OUT, JSON.stringify(record, null, 2) + '\n');
}

function selfTest() {
  const fails = [];
  let rows = [{ role: 'x', state: 'active' }];
  const res = computeActiveOtherSessions(rows);
  if (rows.length && res.length === 0) fails.push('nonempty rows must produce activeOtherSessions');
  if (computeActiveOtherSessions([]).length !== 0) fails.push('empty rows must yield empty activeOtherSessions');
  const parsed = parseProcNetTcpInodePorts('  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n   0: 0100007F:1538 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 12345 1 0 100 0 0 10 0\n');
  if (parsed.get('12345') !== '5432') fails.push('proc net tcp parser failed');
  const filtered = filterRowsExcludingPorts([{ role: 'a', port: '1111' }, { role: 'b', port: '2222' }], new Set(['1111']));
  if (filtered.length !== 1 || filtered[0].role !== 'b') fails.push('bring-up port exclusion failed');
  if (filterRowsExcludingPorts([{ role: 'a', port: '1111' }], new Set(['1111'])).length !== 0) fails.push('all-excluded should be empty');
  // fixture: record shape is value-free (opaque role/count only)
  const fixture = { command: 'w5-writers', exit: 1, activeOtherSessions: res, W5_RUN_NONCE: 'n', W5_COMMIT_SHA: 'c', inputSha256: 'h', timestamp: new Date().toISOString() };
  const text = JSON.stringify(fixture);
  if (/cmdline|environ|query|password|Bearer/i.test(text)) fails.push('record contains forbidden value');
  if (fails.length) { console.error('w5-writers.selftest FAILED'); fails.forEach((f) => console.error(' -', f)); process.exit(1); }
  console.log('w5-writers.selftest OK');
}

function main() {
  const argv = process.argv.slice(2);
  if (argv.includes('--self-test')) { selfTest(); return; }
  if (!process.env.HA_ENV_FILE) throw new Error('w5-writers: HA_ENV_FILE required');
  if (!PY) throw new Error('w5-writers: backend venv python not found');
  const env = { PATH: process.env.PATH || '/usr/bin:/bin', HOME: process.env.HOME || '/tmp', PYTHONPATH: `${resolve(CORE_ROOT, 'backend')}:${CORE_ROOT}`, HA_ENV_FILE: process.env.HA_ENV_FILE };
  const res = spawnSync(PY, ['-c', PY_QUERY], { env, cwd: CORE_ROOT, shell: false, encoding: 'utf8' });
  if (res.status !== 0) {
    const rec = { command: 'w5-writers', exit: res.status || 1, activeOtherSessions: [], W5_RUN_NONCE: process.env.W5_RUN_NONCE || '', W5_COMMIT_SHA: process.env.W5_COMMIT_SHA || '', inputSha256: 'error', timestamp: new Date().toISOString() };
    storeRecord(rec);
    throw new Error('w5-writers: query failed (value-free)');
  }
  const rows = JSON.parse(res.stdout);
  const excludedPorts = discoverExcludedBringupPorts();
  const active = computeActiveOtherSessions(filterRowsExcludingPorts(rows, excludedPorts));
  const rec = {
    command: 'w5-writers', exit: active.length === 0 ? 0 : 1, activeOtherSessions: active,
    W5_RUN_NONCE: process.env.W5_RUN_NONCE || '', W5_COMMIT_SHA: process.env.W5_COMMIT_SHA || '',
    inputSha256: createHash('sha256').update(JSON.stringify(active)).digest('hex'), timestamp: new Date().toISOString(),
  };
  storeRecord(rec);
  if (active.length > 0) {
    console.error('w5-writers: active other DB session(s) present');
    process.exit(1);
  }
  console.log('w5-writers: OK');
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { main(); } catch (e) { console.error(e.message); process.exit(1); }
}
