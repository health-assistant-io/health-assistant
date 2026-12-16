# Backup, restore & migration — Health Assistant (self-host)

Conforms to the family backup-migration doc template.
Cross-VM mechanics live in the canonical runbook:
[`neuronection/self-host` → docs/migration.md](https://github.com/neuronection/self-host/blob/main/docs/migration.md).

> **Operations:** install, update, roll back and restore with the [operations guide](user/operations.md).

## What one backup contains

`bash scripts/backup.sh [output-dir]` produces an **encrypted**
`health-assistant-<timestamp>.tar.gz`:

- `database.dump` — `pg_dump` custom format of the Postgres database
- `uploads.tar.gz` — the uploads volume when local storage is active (documents, OCR artifacts, persona media blobs/thumbnails under `tenants/<tenant>/persona-media/`); cloud object-store profiles skip this tarball and keep objects provider-durable in the configured bucket.
- `manifest.json` — contents + versions (ledger row in the `backup_runs` table)

Archives contain the root `.env` (mode 600) and are secret material: encrypt them whenever they leave the host, and never share one unencrypted.

## Off-host destination (set in the root `.env` or the shell)

`BACKUP_DESTINATION` receives every archive — a local path is
local-only (non-DR: label it as such); off-host destinations
(S3/Azure/rclone-style) make any VM replaceable. Schedule with cron —
nightly is a sane default for health data.

## Scheduling (opt-in, user-level)

The installer never enables the same-host compose `backup` profile: it is a
convenience copy, not disaster recovery. Instead install the per-user
scheduler (no root):

```bash
scripts/install-backup-scheduler.sh            # systemd --user if available, else crontab
scripts/install-backup-scheduler.sh --dry-run  # print the selected mode
scripts/install-backup-scheduler.sh --uninstall
```

It reads `BACKUP_ENCRYPTION_KEY` (or `BACKUP_AGE_RECIPIENT`) and
`BACKUP_DESTINATION` from the root `.env`, refuses to install without them,
and writes a JSON marker the backup monitor reads. Point the app at the same
marker with `HA_BACKUP_SCHEDULER_STATE` when it is not the default
(`${XDG_STATE_HOME:-~/.local/state}/neuronection/health/backup-scheduler.json`).
With no marker and no successful run, the monitor reports `no_scheduler`
instead of a silent success.

## Retention

`BACKUP_KEEP=N` prunes older **local** archives after a successful run; the
newest N are kept and remote copies are never pruned. The compose sidecar
defaults to 14; choose a window that covers your restore-drill cadence.

## Backup health monitor

A Celery beat task (`app.workers.ops_tasks.check_backup_health`, hourly) reads
`backup_runs` and reports `ok`, `stale` (last success > 48 h), `failed`,
`unconfigured`, or `no_scheduler` on the SYSTEM_ADMIN status surface. Each
transition into a problem state emits one SYSTEM notification (and the
configured SMTP email, when present); repeated polls of the same state stay quiet.


## Restore

```bash
bash scripts/restore.sh <archive.tar.gz> --target health_restored --yes [--with-env]
```

Restores the database dump into a **throwaway** database and never writes the
live database or the uploads/object store. The archived `uploads.tar.gz`
(including persona media blobs/thumbnails) is not extracted by `restore.sh`,
and cloud object-store bytes are not restored by it either: restore or
re-point the uploads volume/object store separately before cutover, or
affected persona media will be missing. The switchover is a deliberate,
separate step (see `docker/README.md`). `--with-env` writes the archived env beside the live one
as `.env.restored` (mode 600, key-level diff, never over the live file).
Encrypted archives (`.enc`) decrypt with `BACKUP_ENCRYPTION_KEY` (OpenSSL) or
an age identity (`AGE_IDENTITY`, default `~/.config/age/keys.txt`).

## The data-key rule

`HA_DATA_KEY` in the root `.env` encrypts columns at rest. It **is** in the
archive (mode 600) — restore it with `--with-env`, or copy the root `.env`
(0600) to the new install **before** restoring. Either way, fix host-specific
values
(`APP_URL` — drives Host validation, the setup link and CORS — plus
ports and `HA_TRUSTED_PROXY_COUNT` when behind a proxy). Full runbook:
[self-host migration guide](https://github.com/neuronection/self-host/blob/main/docs/migration.md).

## Restore drill

Once a month (and after any version change): restore the latest archive
into a scratch install (`--env-only` + old `.env` + `restore.sh`), log
in, open one real document, then delete the scratch. If the drill
fails, the backup is not a backup — health data is exactly the data you
do not want to discover that with.
