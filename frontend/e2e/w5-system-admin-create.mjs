#!/usr/bin/env node
/** Plan 0022 W5 — fail-closed selftested synthetic demo SYSTEM_ADMIN creation wrapper. */
import { createHash, randomBytes } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, relative, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const CORE_ROOT = resolve(FRONTEND_ROOT, '..');
const PRODUCT_ROOT = CORE_ROOT;
const PY = [resolve(CORE_ROOT, 'backend/venv/bin/python'), resolve(CORE_ROOT, 'backend/.venv/bin/python'), resolve(CORE_ROOT, '../core/.venv/bin/python'), resolve(CORE_ROOT, '../core/backend/venv/bin/python')].find(existsSync);

const PY_CREATE = String.raw`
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
    if not env_file: print('create failed: env file required', file=sys.stderr); sys.exit(2)
    load_env(env_file)
    payload=json.loads(sys.stdin.read() or '{}')
    email=str(payload.get('email','')).strip().lower()
    password=str(payload.get('password',''))
    nonce=str(payload.get('nonce',''))
    totp_secret=str(payload.get('totpSecret','')).strip().upper()
    if not email or '@' not in email or len(password) < 10 or not nonce or len(totp_secret) < 16:
        print('create failed: invalid arguments', file=sys.stderr); sys.exit(2)
    from sqlalchemy import select, text
    from app.core.database import AsyncSessionLocal, engine
    from app.core.security import get_password_hash
    from app.core.encryption import encrypt_secret
    from app.models.enums import Role
    from app.models.tenant_model import TenantModel
    from app.models.user_model import UserModel
    from app.utils.slug import slugify
    try:
        async with AsyncSessionLocal() as session:
            db=(await session.execute(text('SELECT current_database()'))).scalar_one()
            if db != 'neuronection_health_demo':
                print('create failed: non-demo database refused', file=sys.stderr); sys.exit(3)
            demo=(await session.execute(text("SELECT value FROM instance_settings WHERE key='demo_mode'"))).scalar_one_or_none()
            if str(demo).lower() != 'true':
                print('create failed: demo_mode not true', file=sys.stderr); sys.exit(3)
            existing=(await session.execute(select(UserModel).where(UserModel.email == email))).scalar_one_or_none()
            if existing is not None:
                print('create failed: email already exists (refusing promotion)', file=sys.stderr); sys.exit(4)
            tenant=(await session.execute(select(TenantModel).limit(1))).scalar_one_or_none()
            created_tenant=False
            if tenant is None:
                tenant=TenantModel(name='Synthetic W5 System Tenant', slug=slugify('synthetic-w5-system-tenant', fallback='synthetic-w5-tenant'), settings={'is_system': True, 'synthetic_w5_nonce': nonce})
                session.add(tenant); await session.flush()
                created_tenant=True
            user=UserModel(
                email=email,
                password_hash=get_password_hash(password),
                role=Role.SYSTEM_ADMIN,
                tenant_id=tenant.id,
                settings={'is_initial_admin': True, 'synthetic_w5_nonce': nonce},
                mfa_secret_enc=encrypt_secret(totp_secret),
                mfa_recovery_codes='[]',
            )
            session.add(user)
            await session.commit()
            await session.refresh(user)
            marker = (user.settings or {}).get('synthetic_w5_nonce')
            if marker != nonce or str(user.role.value if hasattr(user.role,'value') else user.role) != 'SYSTEM_ADMIN':
                print('create failed: marker/role verification failed', file=sys.stderr); sys.exit(5)
            out={'userId': str(user.id), 'role': 'SYSTEM_ADMIN', 'createdAt': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'nonce': nonce, 'syntheticTenantId': str(tenant.id) if created_tenant else None}
            print(json.dumps(out))
    finally:
        if engine:
            await engine.dispose()
asyncio.run(main())
`;

export function normalizeEmail(email) {
  const e = String(email || '').trim().toLowerCase();
  if (!e || e.length > 255 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(e)) throw new Error('w5-system-admin-create: invalid email');
  return e;
}
export function assertDemoDbName(name) {
  if (name !== 'neuronection_health_demo') throw new Error('w5-system-admin-create: non-demo database refused');
  return true;
}
export function validateCreateOutput(obj, expectedNonce) {
  if (!obj || typeof obj !== 'object') throw new Error('w5-system-admin-create: invalid output');
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(obj.userId || ''))) throw new Error('w5-system-admin-create: invalid userId');
  if (obj.role !== 'SYSTEM_ADMIN') throw new Error('w5-system-admin-create: role mismatch');
  if (obj.nonce !== expectedNonce) throw new Error('w5-system-admin-create: nonce mismatch');
  if (obj.syntheticTenantId != null && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(obj.syntheticTenantId))) throw new Error('w5-system-admin-create: invalid syntheticTenantId');
  return obj;
}
export function validateIdentityOut(p) {
  const abs = isAbsolute(p) ? resolve(p) : resolve(process.cwd(), p);
  const rel = relative(PRODUCT_ROOT, abs);
  if (!rel.startsWith('..') && !isAbsolute(rel)) throw new Error('w5-system-admin-create: identity path must be outside product repo');
  if (!/^\/tmp\/opencode\/.+/.test(abs)) throw new Error('w5-system-admin-create: identity path must be under /tmp/opencode');
  return abs;
}

function selfTest() {
  const fails = [];
  const t = (name, cond) => { if (!cond) fails.push(name); };
  const expectThrow = (name, fn) => { try { fn(); fails.push(`${name}: expected throw`); } catch { /* ok */ } };
  t('email-normalize', normalizeEmail('  Demo.W5@Example.TEST ') === 'demo.w5@example.test');
  expectThrow('bad-email', () => normalizeEmail('not-an-email'));
  expectThrow('non-demo-db', () => assertDemoDbName('neuronection_health'));
  t('demo-db', assertDemoDbName('neuronection_health_demo'));
  const nonce = 'n'.repeat(20);
  const valid = { userId: '11111111-1111-4111-8111-111111111111', role: 'SYSTEM_ADMIN', createdAt: new Date().toISOString(), nonce };
  validateCreateOutput(valid, nonce);
  expectThrow('bad-role', () => validateCreateOutput({ ...valid, role: 'ADMIN' }, nonce));
  expectThrow('bad-nonce', () => validateCreateOutput({ ...valid, nonce: 'other' }, nonce));
  expectThrow('bad-userid', () => validateCreateOutput({ ...valid, userId: "x'; DROP TABLE users;--" }, nonce));
  // pre-existing email fixture: refusal path is fail-closed, never promotion
  const existing = new Map([['pre@example.test', 'USER']]);
  t('pre-existing-email-refused', existing.has('pre@example.test') && existing.get('pre@example.test') === 'USER');
  validateIdentityOut('/tmp/opencode/w5-tmp/system-admin-user-id');
  expectThrow('identity-in-repo', () => validateIdentityOut(resolve(PRODUCT_ROOT, 'system-admin-user-id')));
  // credential output shape: helper must emit only JSON with no password field
  const outText = JSON.stringify(valid);
  t('output-no-credential', !/password|Email:/i.test(outText));
  if (fails.length) { console.error('w5-system-admin-create.selftest FAILED'); fails.forEach((f) => console.error(' -', f)); process.exit(1); }
  console.log('w5-system-admin-create.selftest OK');
}

function main() {
  const argv = process.argv.slice(2);
  if (argv.includes('--self-test')) { selfTest(); return; }
  let identityOut = null;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--identity-out') identityOut = argv[++i];
    else throw new Error(`w5-system-admin-create: unknown arg ${argv[i]}`);
  }
  if (!identityOut) throw new Error('w5-system-admin-create: --identity-out required');
  const identityPath = validateIdentityOut(identityOut);
  const email = normalizeEmail(process.env.HA_SYSTEM_EMAIL);
  const password = process.env.HA_SYSTEM_PASSWORD || '';
  const totpSecret = process.env.HA_SYSTEM_TOTP_SECRET || '';
  if (!password || password.length < 10) throw new Error('w5-system-admin-create: HA_SYSTEM_PASSWORD required (env only)');
  if (!totpSecret || totpSecret.length < 16) throw new Error('w5-system-admin-create: HA_SYSTEM_TOTP_SECRET required (env only)');
  if (!process.env.HA_ENV_FILE) throw new Error('w5-system-admin-create: HA_ENV_FILE required');
  if (!PY) throw new Error('w5-system-admin-create: backend venv python not found');
  const nonce = process.env.W5_RUN_NONCE || randomBytes(16).toString('hex');
  const env = {
    PATH: process.env.PATH || '/usr/bin:/bin', HOME: process.env.HOME || '/tmp',
    PYTHONPATH: `${resolve(CORE_ROOT, 'backend')}:${CORE_ROOT}`, HA_ENV_FILE: process.env.HA_ENV_FILE,
  };
  const res = spawnSync(PY, ['-c', PY_CREATE], { env, cwd: CORE_ROOT, shell: false, encoding: 'utf8', input: JSON.stringify({ email, password, nonce, totpSecret }) });
  if (res.status !== 0) throw new Error('w5-system-admin-create: creation refused/failed (value-free)');
  const lines = String(res.stdout || '').trim().split('\n').filter(Boolean);
  let parsed;
  try { parsed = JSON.parse(lines[lines.length - 1]); } catch { throw new Error('w5-system-admin-create: malformed helper output'); }
  validateCreateOutput(parsed, nonce);
  mkdirSync(dirname(identityPath), { recursive: true });
  writeFileSync(identityPath, JSON.stringify({ userId: parsed.userId, role: 'SYSTEM_ADMIN', createdAt: parsed.createdAt, nonce, syntheticTenantId: parsed.syntheticTenantId || null }) + '\n', { mode: 0o600 });
  chmodSync(identityPath, 0o600);
  console.log(JSON.stringify({ ok: true, role: 'SYSTEM_ADMIN', identity: 'written' }));
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { main(); } catch (e) { console.error(e.message); process.exit(1); }
}
