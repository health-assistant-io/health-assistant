#!/usr/bin/env node
/** Plan 0022 W5 — exclusive demo-DB writer precondition check. */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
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
  const active = computeActiveOtherSessions(rows);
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
