import logging
import os

from celery import Celery
from celery.schedules import crontab
from celery.signals import worker_process_init

from app.core.config import settings
from app.core.logging_setup import setup_logging

# Configure logging for worker. HA_LOG_NAME lets each celery process (worker /
# beat / flower) write to its own file via Procfile.dev; falls back to "celery".
setup_logging(log_name=os.getenv("HA_LOG_NAME", "celery"), debug=settings.DEBUG)
logger = logging.getLogger(__name__)


@worker_process_init.connect
def _init_worker_object_storage(**_: object) -> None:
    """Probe and register the object store in every worker process.

    A Celery worker is a separate process/image: there is no ``app.state``.
    The same ``HA_*`` env resolves the same backend, and a missing bucket,
    container or credential fails the worker start loudly instead of failing
    the first OCR/export task. ``current_store`` is a process-local singleton.
    """
    from app.storage.bootstrap import current_store

    current_store(settings)
    logger.info("Worker object storage initialised (backend=%s)", current_store().backend)


celery_app = Celery(
    "health_assistant_workers",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
    include=[
        "app.workers.tasks",
        "app.workers.ai_tasks",
        "app.workers.lifecycle",
        "app.workers.ops_tasks",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_time_limit=900,  # 15 minutes max per task
    task_soft_time_limit=840,  # Warning at 14 minutes
    beat_schedule={
        "cleanup-stuck-extractions-every-5-minutes": {
            "task": "app.workers.ai_tasks.cleanup_stuck_extractions",
            "schedule": 300.0,  # 5 minutes
        },
        "check-notification-triggers-every-minute": {
            "task": "app.workers.tasks.check_notification_triggers",
            "schedule": 60.0,  # 1 minute
        },
        "check-missed-dose-escalations-every-5-minutes": {
            "task": "app.workers.tasks.check_missed_dose_escalations",
            "schedule": 300.0,  # 5 minutes — 60-min grace, one row per dose
        },
        "weekly-digest-sundays": {
            "task": "app.workers.tasks.run_weekly_digest",
            # Sunday 09:00 UTC — one digest per linked patient per ISO week;
            # the dedup key makes a manual re-run idempotent.
            "schedule": crontab(hour=9, minute=0, day_of_week="sun"),
        },
        "sync-active-integrations-every-minute": {
            "task": "app.workers.tasks.sync_active_integrations",
            "schedule": 60.0,  # 1 minute
        },
        "expire-proposals-every-15-minutes": {
            "task": "app.workers.tasks.expire_proposals",
            "schedule": 900.0,  # 15 minutes
        },
        "expire-patient-access-grants-every-15-minutes": {
            "task": "app.workers.tasks.expire_patient_access_grants",
            "schedule": 900.0,  # 15 minutes — read paths are safe regardless
        },
        "prune-visit-summary-cache-hourly": {
            "task": "app.workers.tasks.prune_visit_summary_cache",
            "schedule": 3600.0,  # hourly — 24 h TTL, on-read prune is the fast path
        },
        "prune-share-link-snapshots-hourly": {
            "task": "app.workers.tasks.prune_share_link_snapshots",
            "schedule": 3600.0,  # hourly — expiry erases the frozen PHI body
        },
        "expire-access-elevations-every-15-minutes": {
            "task": "app.workers.tasks.expire_access_elevations",
            "schedule": 900.0,  # 15 minutes — the consultation predicate is safe regardless
        },
        "prune-checkpoints-daily": {
            "task": "app.workers.ai_tasks.prune_checkpoint_threads",
            "schedule": 86400.0,  # daily — checkpoint rows grow unboundedly
        },
        "apply-retention-policies-daily": {
            "task": "app.workers.lifecycle.apply_retention_policies",
            "schedule": 86400.0,  # daily — policy rows own every cutoff
        },
        "purge-orphaned-lifecycle-rows-daily": {
            "task": "app.workers.lifecycle.purge_orphaned_lifecycle_rows",
            "schedule": 86400.0,  # daily — hypertable/push orphan cleanup
        },
        "sync-seed-sources-every-6h": {
            "task": "app.workers.tasks.sync_seed_sources",
            "schedule": 21600.0,  # 6 hours — remote packs are digest-pinned
            #   and approval-gated; startup never fetches (ADR 0056 Phase 3)
        },
        "refresh-integration-catalog-hourly": {
            "task": "app.workers.tasks.refresh_integration_catalog",
            "schedule": 3600.0,  # hourly beat; refreshIntervalMinutes gates
            #   cadence (>= 60 min floor; 120s tolerance avoids skipped ticks),
            #   remote signed catalog only, last-good fallback and caps apply
        },
        "check-backup-health-hourly": {
            "task": "app.workers.ops_tasks.check_backup_health",
            "schedule": 3600.0,  # hourly — stale is >48h, alert once per transition
        },
        "sweep-orphan-persona-assets-daily": {
            "task": "app.workers.ops_tasks.sweep_orphan_persona_assets",
            "schedule": 86400.0,  # daily — 24 h TTL for unsaved editor uploads
        },
    },
)
