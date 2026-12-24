# Health Assistant - Docker Utilities & Cheat Sheet

This directory contains the Docker configuration for Health Assistant — the
family's reference full stack (deployment.md). Docker Compose is
the **production supervisor** (honcho is dev-only): every `Procfile.dev`
process maps to a service (uvicorn → `backend`; celery worker/beat/flower →
own services; vite → served by the `frontend` image).

For full installation instructions see [docs/user/install.md](../docs/user/install.md)
and [docs/dev/development.md](../docs/dev/development.md); for host-based
development use `../scripts/run-dev.sh` with the dev-db stack below.

### Source-free deploy bundle (release assets)

Every tagged release publishes `health-compose-v<version>.tar.gz` — a
source-free deployment bundle built from exactly this directory's deployment
surface: both compose flavors, the nginx configs, the postgres init scripts,
the env template (`docker/.env.example`), this README, and the bundle-owned
installer surface under `scripts/` (`install.sh`, `update.sh`,
`upgrade-check.sh`, `backup.sh`/`restore.sh` and the `lib-docker.sh` +
`lib-family.sh` they source) plus `installer.json` (the product's
installer-contract config, contract version 2).
Extract it anywhere and run `bash scripts/install.sh` from the extracted
root — no source checkout, no build. The release also attaches
`manifest.json` (the two image **digest refs** the release published — what
the installer pins, never `:latest`), `SHA256SUMS`, and the one-line
bootstrap (`health-bootstrap-v<version>.sh` + the version-free
`health-bootstrap.sh` alias) served from
`https://neuronection.com/install/health.sh`. Verify everything you
download against `SHA256SUMS`; `scripts/bootstrap.sh` (repo) is the
readable copy of the bootstrap the release attaches.

## File map

| File | Purpose |
|---|---|
| `docker-compose.dev-db.yml` | Dev infrastructure only (Postgres + Redis) for host-based `scripts/run-dev.sh`. Creates `neuronection_health` + `neuronection_health_test` + the family roles. |
| `docker-compose.dev.yml` | Full stack built from source (hot reload, debug logging) — local testing and small staging. |
| `docker-compose.standalone.yml` | Canonical single-host self-host stack: postgres + redis + app services + **bundled nginx**, TLS-ready, `backup` sidecar behind `--profile backup`. |
| `docker-compose.prod.yml` | Production services; proxy handled externally; app ports bound to `127.0.0.1`; honors `REGISTRY`/`REPOSITORY`/`IMAGE_TAG`, or the immutable `HA_BACKEND_IMAGE`/`HA_FRONTEND_IMAGE` overrides (and `STACK_NAME` to run a second stack side-by-side). |
| `Dockerfile` / `Dockerfile.worker` / `Dockerfile.frontend` | Backend (API + migrate + flower), worker, and SPA images. |
| `init-db.sql` | First-boot extensions bootstrap (timescaledb, pgcrypto, pg_trgm). |
| `init-roles.sh` | First-boot role bootstrap: `neuronection_health_app` runtime role + grants (+ optional `POSTGRES_TEST_DB`). |
| `nginx.conf` | HTTP-only reverse proxy (loopback / VPN use). |
| `nginx-TLS.conf` | TLS-terminating variant (certbot webroot ACME, HSTS, TLSv1.2/1.3). |
| `fhir-test-server/` | Local HAPI FHIR R4 server for offline FHIR-path testing. |
| `recreate-dev-db.sh` | Nuke + recreate the dev-db Postgres volume. |

Ops scripts (repo `scripts/`): `run-docker.sh` (dev stack),
`install.sh` / `update.sh` (standalone first deploy / release update —
bundle-owned; `update-docker.sh` is a compatibility alias forwarding to
`update.sh`), `upgrade-check.sh` (update pre-flight), `lib-docker.sh`
(product helpers) and `lib-family.sh` (shared installer primitives, vendored
from the family template), `reset-dev-db.sh` (dev volume reset), `backup.sh` /
`restore.sh` (instance backup + restore — see the
[restore drill](#backup--restore-drill) below).

## Compose project name & volumes

Every compose file pins an explicit top-level `name:` — the Compose project
name — so volume and network prefixes are deterministic no matter which
directory `docker compose` runs from. Before the pin, the project defaulted
to the compose file's directory, which scattered volumes across the
accidental `docker_*` prefix (e.g. `docker_postgres_data-dev1`).

| Compose file | Project (`name:`) | Volume prefix |
|---|---|---|
| `docker-compose.dev.yml` | `health-assistant` | `health-assistant_*` |
| `docker-compose.dev-db.yml` | `health-assistant-dev` | `health-assistant-dev_*` |
| `docker-compose.standalone.yml` | `health-assistant` | `health-assistant_*` |
| `docker-compose.prod.yml` | `${STACK_NAME:-health-assistant}` | `<stack name>_*` |
| `fhir-test-server/docker-compose.yml` | `health-assistant-fhir-test` | `health-assistant-fhir-test_*` |

`STACK_NAME` therefore isolates a whole second prod/test stack — containers,
named volumes and the network — not just container names.

**One-time migration of legacy `docker_*` volumes:** Docker has no
`docker volume rename`, so adoption stops the legacy project (volumes are
preserved by `down`) and **copies** each volume into a correctly-labeled one
under the new prefix, using the stack's own Postgres image; the legacy copy
is removed only after a successful copy (a failed copy aborts loudly and
rolls the empty target back, so data is never silently stranded).

- **Standalone** (`install.sh` / `update.sh`): automatic on the next
  run — stops the legacy stack once (only when legacy volumes exist), copies
  `docker_postgres_data` / `docker_redis_data` / `docker_uploads`, continues.
- **Prod / test CI**: automatic in `.gitea/workflows/deploy.yml` on the next
  deploy (legacy project = deploy-dir basename, e.g. `health_assistant`).
- **Demo CI**: automatic in `demo/.gitea/workflows/deploy.yml` — legacy
  volumes are *removed* instead (demo data is synthetic and re-seeded).
- **Dev workstations**: nothing runs automatically. Either wipe
  (`./scripts/reset-dev-db.sh` — dev DBs are disposable) or copy manually
  with the stack down (leave the final `docker volume rm` until you have
  verified the copy):

```bash
# dev-db volumes (docker_* → health-assistant-dev_*)
for v in postgres_data-dev1 redis_data-dev1; do
  docker volume create --label com.docker.compose.project=health-assistant-dev \
    --label com.docker.compose.volume="$v" "health-assistant-dev_$v"
  docker run --rm --entrypoint sh -v "docker_$v":/from:ro -v "health-assistant-dev_$v":/to \
    timescale/timescaledb:2.32.0-pg16 -c 'cp -a /from/. /to/'
  docker volume rm "docker_$v"
done
# all-in-one dev stack uploads (docker_uploads → health-assistant_uploads)
docker volume create --label com.docker.compose.project=health-assistant \
  --label com.docker.compose.volume=uploads health-assistant_uploads
docker run --rm --entrypoint sh -v docker_uploads:/from:ro -v health-assistant_uploads:/to \
  timescale/timescaledb:2.32.0-pg16 -c 'cp -a /from/. /to/'
docker volume rm docker_uploads
```

## Databases & roles

Web mode runs **PostgreSQL 16** — health keeps its TimescaleDB-optional
image (`timescale/timescaledb:2.32.0-pg16` — pinned in both compose
flavors; the migrations degrade
gracefully when TimescaleDB features are unavailable). Naming follows
deployment.md:

| Item | Value |
|---|---|
| Database | `neuronection_health` (test: `neuronection_health_test`; a demo-mode instance uses its own `*_demo` database — never a production one) |
| Roles | `neuronection_health_owner` (owns schema, runs migrations/DDL) + `neuronection_health_app` (runtime: CONNECT + DML only — never DDL) |
| Env vars | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` (**owner** secret), `HA_DB_PASSWORD` (**app** secret — distinct per the credential policy), `HA_DATABASE_URL` (URL wins when set). The `POSTGRES_*` parts are the infra container names shared with the compose files; the assembled/pinned URL carries the `HA_` prefix. |

**Two-role split — what exactly happens here:** `docker/init-roles.sh`
runs once, on first boot of an empty data volume, and grants the app role
DML-only privileges (plus `ALTER DEFAULT PRIVILEGES` so tables the owner
creates during migrations are covered automatically). The two roles hold
**distinct secrets** (the credential policy): the owner's is `POSTGRES_PASSWORD`
(the image bootstrap password; used only by the db service, the one-shot
`migrate`, and host-side backup/restore), the app role's is `HA_DB_PASSWORD`.
The compose stacks wire **two URLs** accordingly: the shared `x-backend-env`
anchor connects backend/worker/beat as `neuronection_health_app` (least
privilege — its DSN embeds `HA_DB_PASSWORD`), while the one-shot `migrate`
service overrides `HA_DATABASE_URL` with the owner DSN
(`HA_MIGRATIONS_DATABASE_URL`) and also provisions
(`scripts/provision_db.py`: extensions, app role, grants, `backup_runs`
ledger table) before `alembic upgrade head`, re-granting and verifying the
app role's DML-only posture afterwards. A shared secret refuses to init;
the conformance gate fails any stack whose serving env carries the owner
credential.

**Upgrade order (row-level security — SECURITY.md "Deploy constraint").**
Since `0016_rls` the database enforces tenant isolation a second time,
reading session contexts only the current code plants. The order is
one-directional: **new images first, then migrate** (or stop-then-migrate).
A new process against a not-yet-migrated database is fine — the planted
contexts are inert until policies exist. An old process against an
already-migrated database fails closed on everything (reads answer zero
rows, writes are refused outright) — a short availability gap bounded by
compose recreating the app services after `migrate`. The compose `migrate`
service already gates every app service via
`service_completed_successfully`, so a normal `docker compose up` keeps the
order automatically — never run `migrate` while old-version containers are
still running, and never migrate before pulling the new images.

**Migrating an existing checkout (pre-2026-09 layout):** databases were
`health_assistant`/`health_assistant_test` with a single `admin` user, on
the `timescale/timescaledb:latest-pg14` image. To move an existing
instance:

1. Take a backup: `scripts/backup.sh` (works against the old stack — point
   `HA_COMPOSE_FILE` at the previous compose file if it moved).
2. Update `.env`: `POSTGRES_DB=neuronection_health` (drop any `POSTGRES_USER`
   override so the new owner role is used).
3. Recreate the volume: `docker compose --env-file .env -f docker/docker-compose.standalone.yml down -v`
   (dev: `./scripts/reset-dev-db.sh`, which also wants
   `POSTGRES_USER=neuronection_health_owner` in the root `.env`).
4. Bring the stack back up and restore into a throwaway target
   (`scripts/restore.sh` refuses the live database), then cut over by
   pointing `.env` at the restored database:
   `scripts/restore.sh backups/health-assistant-<stamp>.tar.gz --target
   neuronection_health_restored --yes`. The restore re-applies the
   runtime-role grants, so an `admin`-era dump comes back owned by
   `neuronection_health_owner` with `neuronection_health_app` DML intact.

### Renaming `neuro_*` → `neuronection_*` (2026-09-30)

The family datastore prefix was spelled out:
databases `neuronection_health` (+ `neuronection_health_test` /
`neuronection_health_demo`), roles `neuronection_health_owner` /
`neuronection_health_app`. **Existing installations migrate automatically**
(guarded, one-time, no-op when the names already match):

- `scripts/install.sh` / `scripts/update.sh` run
  `migrate_legacy_db_names()` before the stack boots: start postgres,
  rename a `neuro_health` (or older `health_assistant`) database and the
  `neuro_health_*` roles.
- The prod/test and demo deploy workflows do the same mid-deploy.
- PostgreSQL refuses to rename the session's own user, so the owner role is
  renamed through a throwaway `ha_db_migrator` superuser (dropped in the
  same step) — you'll see it in the log.
- **Dev databases** are disposable: `./scripts/reset-dev-db.sh` recreates
  `neuronection_health` + `neuronection_health_test` fresh.
- An `admin`-era volume (pre role-split) has no `neuro_health_*` roles to
  rename — use the "Migrating an existing checkout" steps above.

Manual equivalent:

```bash
docker compose --env-file .env -f docker/docker-compose.standalone.yml up -d postgres
C="docker compose --env-file .env -f docker/docker-compose.standalone.yml exec -T postgres psql -d postgres -v ON_ERROR_STOP=1"
$C -U neuro_health_owner -c 'ALTER DATABASE neuro_health RENAME TO neuronection_health;'
$C -U neuro_health_owner -c 'ALTER DATABASE neuro_health_test RENAME TO neuronection_health_test;'   # if present
$C -U neuro_health_owner -c 'ALTER ROLE neuro_health_app RENAME TO neuronection_health_app;'
$C -U neuro_health_owner -c 'CREATE ROLE ha_db_migrator LOGIN SUPERUSER;'
$C -U ha_db_migrator -c 'ALTER ROLE neuro_health_owner RENAME TO neuronection_health_owner;'
$C -U neuronection_health_owner -c 'DROP ROLE ha_db_migrator;'
```

### Upgrading from pg14

PostgreSQL data directories are **not** compatible across major versions —
pointing the existing volume at a pg16 image refuses to start. The
supported path is dump → fresh volume → restore (the exact steps above);
`pg_dump` from a v14 client and `pg_restore` into v16 is a supported
upgrade route. The extension set (timescaledb, pgcrypto, pg_trgm) is
available on the pinned pg16 tag, so nothing else changes.

A v0.8.0 database also predates the v0.9.0 migration squash, so restoring it
as-is is not enough: `alembic upgrade head` refuses it by design. Recreate the
volume and follow [INSTALL.md → Upgrading from v0.8.0](../docs/user/install.md#upgrading-from-v080)
for the supported data routes; `scripts/upgrade-check.sh` reports both the
pg14 volume and the old revision before anything is pulled.

## Dev infrastructure (host-based development)

```bash
docker compose --env-file .env -f docker/docker-compose.dev-db.yml up -d
# → Postgres (TimescaleDB, pg16) on 127.0.0.1:${POSTGRES_PORT:-5432}
#   Redis on 127.0.0.1:${REDIS_PORT:-6379}
./scripts/run-dev.sh
```

- Ports come from the root `.env` (`POSTGRES_PORT` / `REDIS_PORT`; this
  machine's family slot is 5435/6382 — see the family dev-port bands).
  Both bind **loopback only** (audit 2026-08 CFG-M2).
- The init scripts create the `neuronection_health` database, the family roles,
  and the companion `neuronection_health_test` database (pytest refuses any DB
  not ending in `_test`; per-xdist-worker DBs follow
  `neuronection_health_test_gwN`).
- Host-based dev connects as the owner role: set
  `POSTGRES_USER=neuronection_health_owner` in the root `.env` (the runtime app
  role `neuronection_health_app` exists for the containerized flavors and for
  DML-only tooling).
- Existing volume from the `admin`/`health_assistant` era? Run
  `./scripts/reset-dev-db.sh` after updating `.env` — the old volume keeps
  its original bootstrap user.
- If you already run Redis on the host, start Postgres only:
  `docker compose --env-file .env -f docker/docker-compose.dev-db.yml up -d postgres-dev1`.
- For an existing volume missing the test DB:

  ```bash
  docker compose --env-file .env -f docker/docker-compose.dev-db.yml exec -T postgres-dev1 \
    psql -U neuronection_health_owner -d neuronection_health <<'SQL'
  SELECT 'CREATE DATABASE neuronection_health_test OWNER neuronection_health_owner'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'neuronection_health_test')\gexec
  SQL
  ```

### Local FHIR server (Stage 2 testing) — `fhir-test-server/docker-compose.yml`

```bash
docker compose -f fhir-test-server/docker-compose.yml up -d
```

A local **HAPI FHIR R4** server for offline testing of the FHIR pull path
(`fhir_search` + `fhir_observation_to_create`) against real FHIR search,
pagination, and `OperationOutcome`.

Verify it's up: `curl http://localhost:${HAPI_PORT:-8080}/fhir/metadata | head`

## Self-hosting (standalone flavor)

```bash
# 1. Secrets: generate .env (see .env.example) — at minimum
#    POSTGRES_PASSWORD (DB OWNER) + HA_DB_PASSWORD (app; DISTINCT per
#    the credential policy), REDIS_PASSWORD, FLOWER_PASSWORD (with --profile flower),
#    HA_SESSION_KEY, HA_REFRESH_KEY, HA_DATA_KEY.
python3 scripts/setup_env.py          # or copy .env.example → .env and edit
# 2. Images: standalone deploys pre-built images from REGISTRY/REPOSITORY/
#    IMAGE_TAG (defaults follow the release workflow's publish target).
#    For a from-source full stack use docker-compose.dev.yml instead.
#    Published images are one multi-arch manifest (linux/amd64 + linux/arm64):
#    a digest pin resolves to the host's architecture, so arm64 hosts pull the
#    native image without a --platform override.
# 3. Bring it up (+ scheduled same-host backups — a convenience copy, NOT
#    disaster recovery; T1 off-host backups run scripts/backup.sh from a
#    host timer):
docker compose --env-file .env -f docker/docker-compose.standalone.yml --profile backup up -d
# → http://localhost  (nginx routes / → SPA, /api/ → backend, /flower/ →
#    Flower — opt-in via --profile flower; the route 502s while disabled)
```

- **`IMAGE_TAG` must match the tree.** The publish workflow tags release
  builds `X.Y.Z` and tags `latest` only from the default branch (`main`), so a
  release checkout running `:latest` gets main's images against its own
  env/compose contract — the migrate step then fails with a renamed-env
  warning and `no password supplied`. The release installer pins the **exact
  digest refs** from the release `manifest.json` into `.env`
  (`HA_BACKEND_IMAGE` / `HA_FRONTEND_IMAGE`; `IMAGE_TAG` records the release
  tag), refuses a mutable `latest`/`main` pin, and asserts the rendered
  compose model agrees before pulling. `scripts/update.sh` moves the pins
  to a new release's manifest, keeping the previous pins in `.env` comments
  for rollback (`update-docker.sh` is a compatibility alias).
- **Published host ports are pre-flighted**: `install.sh` renders the compose
  model and aborts, naming the `.env` variable, when a port is held by
  something that is not this stack (`--auto-ports` picks free ones instead).

- Migrations run automatically: the one-shot `migrate` service (owner role)
  gates every app service via `service_completed_successfully` — never a
  manual step for a normal upgrade.
- Required secrets are `:?`-guarded (`POSTGRES_PASSWORD`, `REDIS_PASSWORD`,
  `HA_SESSION_KEY`, `HA_REFRESH_KEY`, `FLOWER_PASSWORD`) so `up` fails loud
  and early.
- Update an existing install: `scripts/update.sh` (pins from the new
  release's `manifest.json`; `--image backend=<ref> --image frontend=<ref>`,
  `--image-tag X.Y.Z`, `--no-pull`, `--no-wait`, `-h`; the previous pins are
  kept for rollback). First deploy helper: `scripts/install.sh`.
- Second stack on the same host (prod flavor): set `STACK_NAME` — it
  isolates the whole compose project (container names, named volumes, the
  bridge network), not just container names.

### Production flavor (`docker-compose.prod.yml`)

Same services, no bundled nginx (terminate TLS with your own proxy or use
standalone), app ports bound to `127.0.0.1` (`BACKEND_BIND`/`FLOWER_BIND`
to override — know what you are doing), resource limits on backend/worker.

## TLS

The default `nginx.conf` is HTTP-only — use it only behind a VPN or on
loopback. Health data, login credentials and bearer tokens must never cross
the network in cleartext (audit 2026-08 CFG-H2). For internet-facing
deployments:

1. Copy `docker/docker-compose.override.example.yml` to
   `docker/docker-compose.override.yml`, uncomment the TLS volume + 443 lines
   there, and mount `nginx-TLS.conf` over `nginx.conf`. Provide certs at
   `docker/certs/fullchain.pem` + `privkey.pem` (certbot webroot renewals
   answer on port 80 via `/.well-known/acme-challenge/`). The scripts merge the
   override automatically; do not edit the bundled compose (an upgrade replaces
   it).
2. Set `SERVER_NAME` in the conf to your domain.
3. HSTS, TLSv1.2/1.3 and a 60 MB body cap are preconfigured.

## Backup & restore drill

**Backup is a service, not a ritual** (deployment.md), and per the backup policy:

- **Off-host first (T1).** Run `scripts/backup.sh` from a host timer with
  `BACKUP_ENCRYPTION_KEY` (or `BACKUP_AGE_RECIPIENT` + `age`) and
  `BACKUP_DESTINATION` (`s3://bucket/prefix`, `azure://container/prefix`,
  or a configured rclone `remote:path`). Health backups are
  **`encrypted: required`** — the script refuses to produce a plaintext
  archive unless `BACKUP_ALLOW_UNENCRYPTED=1` is set explicitly for a
  local convenience run. Every run writes a **`backup_runs` ledger row**
  (started/finished/status/bytes/destination/checksum/error_class); a stale
  row (> 2× the interval) must raise your external alert.
- **The compose `backup` sidecar** (`--profile backup`) writes timestamped
  `db-*.dump` + `uploads-*.tar.gz` archives into `docker/backups/` — the
  SAME host as the database. That is a local convenience copy, labelled
  `non-DR`: a host disk failure loses both. T1 deployments use
  `scripts/backup.sh` off-host instead.

**Drill — run it before you rely on it:** the restore is a
**throwaway-target** procedure (the restore design / the backup policy §4): `scripts/restore.sh`
refuses to write into the live database, restores into a new empty target
database with the TimescaleDB hooks, verifies it, and only then do you cut
over. The scratch-container version of the drill runs in CI and locally:

```bash
scripts/test-restore-scratch.sh   # pinned Timescale container: migrate + seed +
                                  # dump + restore into a second empty container +
                                  # row-count / RLS / CAGG / audit-chain assertions
```

```bash
# 1. Seed data — start the stack and create something you can recognize.
docker compose --env-file .env -f docker/docker-compose.standalone.yml up -d
docker compose --env-file .env -f docker/docker-compose.standalone.yml run --rm backend \
  python scripts/create_system_admin.py \
  --email drill@healthassistant.local --password 'correct-horse-battery'
docker compose --env-file .env -f docker/docker-compose.standalone.yml exec -T postgres \
  psql -U neuronection_health_owner -d neuronection_health -c 'SELECT count(*) FROM users;'

# 2. Back up (encrypted; the default is plaintext-refusing).
BACKUP_ENCRYPTION_KEY='<operator-key-ring-secret>' scripts/backup.sh
# → backups/health-assistant-<stamp>.tar.gz.enc (+ a backup_runs ledger row)

# 3. Decrypt (restore.sh consumes a plain .tar.gz; backups are encrypted).
BACKUP_ENCRYPTION_KEY='<operator-key-ring-secret>' openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
  -in backups/health-assistant-<stamp>.tar.gz.enc -out /tmp/health-restore.tar.gz -pass env:BACKUP_ENCRYPTION_KEY

# 4. Restore into a throwaway target (never the live DB — the script refuses
#    it). Nothing runs without the explicit --target; a non-empty target needs
#    --drop-existing as the disposable confirmation.
scripts/restore.sh /tmp/health-restore.tar.gz \
  --target neuronection_health_restored --refresh-caggs --yes

# 5. Read the verification the restore prints (row counts vs the live DB, an
#    RLS fail-closed + tenant-context probe, a trend query, RLS policies,
#    CAGG/retention/compression jobs, audit-chain integrity, erasure-ledger
#    replay, backend readiness probe against the target). Only then cut over:
#    stop the writers, set POSTGRES_DB=neuronection_health_restored in .env,
#    docker compose up -d (the migrate gate re-runs alembic), log in and
#    spot-check. Rollback is the reverse .env edit — the previous database is
#    never deleted by the script; keep it (and the archive) until the new
#    target has survived its first backup cycle.
```

`scripts/restore.sh` (the restore design) replaces the retired `pg_restore --clean` into
the live DB:

- **Safety first:** `--target` is required, the live database
  (`POSTGRES_DB` / `HA_DATABASE_URL`), `postgres`/`template*` and the test
  database are refused, and a pre-existing target needs `--drop-existing`.
  The live uploads volume and the object store are never written.
- **Timescale-aware:** extensions are created explicitly
  (`timescaledb` + `pgcrypto` + `pg_trgm`), then
  `timescaledb_pre_restore()` → `pg_restore -Fc --no-owner`
  (single-threaded — Timescale does not support `-j`) →
  `timescaledb_post_restore()`, then `ANALYZE`.
- **CAGGs are rebuilt, not restored:** the refresh policies for
  `telemetry_hourly`/`telemetry_daily`/`telemetry_monthly`, the retention
  policy (2 years) and the compression policy are re-asserted with
  `if_not_exists => true` after the restore (a dump taken while a policy was
  missing cannot survive); `--refresh-caggs` forces an immediate full
  rebuild of the materialized buckets.
- **Roles and grants:** both roles (owner + app, the credential policy) are ensured before
  the restore, and the app role's DML grants + default privileges +
  scoped-view surface are re-applied after it (heals `admin`-era dumps).
- **Erasure ledger:** replayed into the *target* before it can serve traffic,
  so a pre-erasure backup cannot resurrect a subject even at cutover.
- **Verification:** row counts on named tables (compared read-only against
  the live DB), fail-closed app-role reads, one known record under a tenant
  context, `telemetry_hourly_scoped` trend query, `pg_policies`, Timescale
  jobs, audit-chain integrity (SQL contiguity tier + full hash walk through
  the backend image), and a backend readiness probe pointed at the target.
- **Cloud profiles:** no refusal — the DB restore works the same way; objects
  stay provider-side (versioning) and the manifest in the archive tells you
  what the backup carried. Point `HA_COMPOSE_FILE` / `HA_COMPOSE_PROJECT` at
  another flavor when needed; `--pg-container`/`--pg-network` restore into a
  standalone Timescale container (that is what the scratch drill uses).

**RPO / RTO (the backup policy §1):**

| Deployment shape | Mechanism | RPO target | RTO target |
|---|---|---|---|
| T2 local (standalone, `non-DR`) | backup sidecar / `backup.sh` → same host | 24 h | 1–2 h |
| T2 + object storage | dump **to object storage** + provider versioning | 24 h (DB) | 1–2 h |
| T1 cloud VM | provider disk snapshot **and** off-host dump | 24 h | 1–2 h |
| T1 managed PG / Timescale Cloud | provider PITR + daily backup + object versioning | 5–15 min | 1 h |

The restore is the RTO-critical path: `test-restore-scratch.sh` records dump
and restore wall-times per run, and the quarterly drill (the restore drill
approves the first one) records real-shaped-dataset timings. PITR needs WAL
archiving on a VM — without it the snapshot + dump pair above is the
mechanism; on Timescale Cloud use the provider's PITR and run the logical
drill as the verification.

**Encryption at rest (the backup policy §3 — health/PHI: required, key not stored
with the backup):** encrypt the archive before it leaves the host with
`age` (one archive-key recipient, e.g.
`age -R <recipient.pub> -o archive.tar.gz.age`; decrypt with the operator
key ring / a secrets manager, never a file beside the backups).
`openssl enc -aes-256-cbc -pbkdf2` is the accepted fallback; on cloud, the
provider's KMS envelope (S3 SSE-KMS / Blob encryption + bucket policy) with
the key in Key Vault/Secrets Manager. Backup-side wiring lands with the
ledger writer (the restore design backup step); until then keep archives on
encrypted-at-rest storage and off-host.

**Sizing the backup window:** `pg_dump -Fc` of a small-institute database
(single-digit GB with documents in the uploads volume rather than the DB)
takes seconds-to-minutes; run the sidecar at `BACKUP_INTERVAL_HOURS=24`
(off-peak) and ship `backups/*.tar.gz` off-machine — the sidecar keeps
`BACKUP_KEEP` copies locally and does **not** guard against losing the
host.

## Sizing & exposure guidance

Defaults are tuned for a small self-hosted instance (family/institute,
≤ a few dozen users):

| Knob | Default | Guidance |
|---|---|---|
| `BACKEND_MEMORY` / `BACKEND_CPUS` | 1G / 1.0 | Raise for many concurrent users; the API is mostly I/O-bound. |
| `WORKER_MEMORY` / `WORKER_CPUS` | 2G / 2.0 | The hungry one: OCR + document extraction. Raise before raising `CELERY_WORKER_CONCURRENCY` (default 2; recycle via `CELERY_MAX_TASKS_PER_CHILD=100`). |
| Redis | 256 MB, allkeys-lru | Broker + cache + OAuth state; enough for small instances. |
| Postgres | unbounded | Shares host memory; a few GB of shared_buffers goes a long way at this scale. Documents live in the `uploads` volume, not the DB. |
| `LOG_MAX_SIZE` / `LOG_MAX_FILE` | 10m / 3 | Per-container json-file rotation — total ≈ 3×10 MB × ~8 containers. |

Exposure rules (already wired, keep them when editing):

- Postgres and Redis publish **loopback-only** in every flavor. Never bind
  them to a public interface; peering happens inside the compose network.
- The standalone nginx is the only service that should publish 80/443.
  The prod flavor binds backend/frontend/flower to `127.0.0.1` — put your
  own TLS proxy in front (`BACKEND_BIND`/`FLOWER_BIND` overrides exist
  but assume you know what you are doing).
- **Flower requires basic auth in every flavor** (audit H6):
  `FLOWER_USER`/`FLOWER_PASSWORD` gate the UI itself (`--basic-auth`), and
  the standalone nginx routes `/flower/` to it. Flower shows task payloads
  and arguments — treat it as staff-only surface; on internet-facing
  deployments consider dropping the `/flower/` location entirely.
- A demo-mode instance (`HA_DEMO_MODE=true`) must run its own `*_demo`
  database, ideally on an isolated, zero-egress network — never restore
  demo data into a production instance and vice versa.

## Docker CLI cheat sheet

```bash
docker compose --env-file .env -f docker/docker-compose.standalone.yml ps                 # stack status
docker compose --env-file .env -f docker/docker-compose.standalone.yml logs -f backend    # follow logs
docker compose --env-file .env -f docker/docker-compose.standalone.yml logs -f worker
docker compose --env-file .env -f docker/docker-compose.standalone.yml exec backend bash  # app shell
docker compose --env-file .env -f docker/docker-compose.standalone.yml exec -T postgres \
    psql -U neuronection_health_owner -d neuronection_health                            # DB shell
docker compose --env-file .env -f docker/docker-compose.standalone.yml exec -T postgres \
    pg_isready -U neuronection_health_owner -d neuronection_health                      # DB health
docker compose --env-file .env -f docker/docker-compose.standalone.yml run --rm migrate   # manual migration (owner role)
docker compose --env-file .env -f docker/docker-compose.standalone.yml up -d --profile backup   # enable scheduled backups
docker compose --env-file .env -f docker/docker-compose.dev-db.yml up -d                  # dev infra only
docker compose --env-file .env -f docker/docker-compose.dev.yml up --build                # from-source full stack
docker compose --env-file .env -f docker/docker-compose.standalone.yml down               # stop (volumes preserved)
docker compose --env-file .env -f docker/docker-compose.standalone.yml down -v            # DESTRUCTIVE: wipe volumes
```
