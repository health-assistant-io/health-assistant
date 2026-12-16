"""Celery beat ops tasks (C4.7 backup health, persona media orphan sweep)."""

from celery.utils.log import get_task_logger

from app.workers.celery_app import celery_app
from app.workers.tasks import async_task, get_async_session

logger = get_task_logger(__name__)


@celery_app.task
@async_task
async def check_backup_health():
    """Read ``backup_runs``, alert once per state transition, record the state."""
    from app.core.redis import redis_client
    from app.services.ops.backup_monitor import (
        STATE_KEY,
        backup_configured,
        load_backup_runs,
        run_backup_monitor,
        scheduler_installed,
    )

    db, _engine = get_async_session()
    try:
        runs = await load_backup_runs(db)
        try:
            previous_state = await redis_client.get(STATE_KEY)
        except Exception:
            logger.exception("Backup monitor could not read its previous state")
            previous_state = None

        result = await run_backup_monitor(
            ledger_rows=runs,
            configured=backup_configured(),
            scheduler_installed=scheduler_installed(),
            previous_state=previous_state,
            session=db,
        )
        try:
            await redis_client.set(STATE_KEY, result["health"]["status"])
        except Exception:
            logger.exception("Backup monitor could not persist its state")
        logger.info("Backup health: %s (alerted=%s)", result["health"], result["alerted"])
        return result
    finally:
        await db.close()


@celery_app.task
@async_task
async def sweep_orphan_persona_assets():
    """Reclaim unreferenced persona media uploads older than the TTL."""
    from app.ai.personas.media import sweep_orphan_assets

    result = await sweep_orphan_assets()
    if result["removed_assets"]:
        logger.info(
            "Persona media orphan sweep removed %d asset(s) / %d object(s) (scanned=%d)",
            result["removed_assets"],
            result["removed_objects"],
            result["scanned"],
        )
    return result
