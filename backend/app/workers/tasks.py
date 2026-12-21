# ruff: noqa: E501 -- long immutable strings; reflow when touched
import asyncio
import datetime
import functools
import logging
import threading
from uuid import UUID

from celery.utils.log import get_task_logger
from sqlalchemy import and_, delete, select, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core import tenant_context
from app.core.config import settings
from app.extensions.registry import integration_registry
from app.models.enums import IntegrationStatus
from app.models.user_integration import UserIntegration
from app.workers.celery_app import celery_app

logger = get_task_logger(__name__)


class _WorkerContextSession(Session):
    """Worker sessions' sync class — carries the RLS context hook."""


# ---------------------------------------------------------------------------
# Worker-scoped async DB engine.
#
# Each Celery worker process gets exactly one AsyncEngine, created lazily on
# first use and disposed when the worker process shuts down. Two reasons this
# is critical:
#
# 1. Per-task engines (the old pattern) produced asyncpg connections bound to
#    the task's event loop. When that loop closed (end of task) and the next
#    task reused a pooled connection via SQLAlchemy's pool, the connection's
#    asyncpg protocol transport was still tied to the closed loop →
#    ``RuntimeError: Event loop is closed`` / ``Future attached to a different
#    loop``. Celery periodic tasks (check_notification_triggers,
#    sync_active_integrations) crashed intermittently depending on which
#    connection the pool handed out.
#
# 2. ``poolclass=NullPool`` makes each session check out a fresh DB connection
#    and close it on session close, so no connection ever outlives the loop
#    that created it. This trades the small per-task connection-setup cost
#    for correctness. Celery prefork already limits concurrency to one task
#    per child process, so connection pooling inside the worker buys little.
# ---------------------------------------------------------------------------

_worker_engine: AsyncEngine | None = None
_worker_engine_lock = threading.Lock()


def get_async_engine() -> AsyncEngine:
    """Return the worker-scoped ``AsyncEngine`` (lazy singleton).

    Thread-safe; idempotent. The engine lives for the lifetime of the worker
    process and is disposed by ``dispose_worker_engine()`` wired to Celery's
    ``worker_process_shutdown`` signal.
    """
    global _worker_engine
    if _worker_engine is None:
        with _worker_engine_lock:
            if _worker_engine is None:
                _worker_engine = create_async_engine(
                    settings.HA_DATABASE_URL,
                    poolclass=NullPool,
                )
                logger.debug("Created worker-scoped AsyncEngine (NullPool)")
    return _worker_engine


async def dispose_worker_engine() -> None:
    """Dispose the worker-scoped engine. Called on worker process shutdown."""
    global _worker_engine
    if _worker_engine is not None:
        await _worker_engine.dispose()
        _worker_engine = None
        logger.debug("Disposed worker-scoped AsyncEngine")


def get_async_session() -> tuple[AsyncSession, AsyncEngine]:
    """Return ``(session, engine)`` for a new task.

    The session is fresh per call; the engine is the worker-scoped singleton.
    Callers must ``await db.close()`` in a ``finally`` block but must NOT
    dispose the engine (it is shared across tasks).
    """
    engine = get_async_engine()
    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        sync_session_class=_WorkerContextSession,
    )
    tenant_context.install_session_hook(session_factory)
    return session_factory(), engine


def async_task(func):
    """Decorator to run async functions in a thread and handle DB session cleanup.

    Each task gets its own event loop (closed in ``finally``). Because
    ``get_async_engine()`` uses ``NullPool``, no DB connection is ever reused
    across loops, so the historical "Future attached to a different loop"
    failure mode is impossible.

    Every task runs as the system actor (ADR 0054 Phase 5): the context is
    planted at the task boundary and restored on exit, so it never leaks
    into the next task of the same worker process. A task that needs a
    narrower context narrows inside its body (``tenant_scope``).
    """

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        loop = asyncio.new_event_loop()
        try:
            with tenant_context.system_scope(f"celery:{func.__name__}"):
                return loop.run_until_complete(func(*args, **kwargs))
        finally:
            loop.close()

    return wrapper


# Dispose the worker-scoped engine when the Celery worker process exits.
try:
    from celery.signals import worker_process_shutdown

    @worker_process_shutdown.connect
    def _on_worker_shutdown(**kwargs):
        """Best-effort engine disposal on worker shutdown.

        Runs in a fresh loop because the task loop has already closed by the
        time the signal fires.
        """
        global _worker_engine
        if _worker_engine is None:
            return
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_worker_engine.dispose())
        except Exception as exc:
            logger.warning("Engine disposal on shutdown failed: %s", exc)
        finally:
            loop.close()
            _worker_engine = None
except ImportError:
    # Celery not installed (e.g. minimal test env) — skip signal wiring.
    pass


@celery_app.task
@async_task
async def deliver_notification(notification_id: str):
    """Deliver a notification via its pending non-IN_APP channels.

    The fan-out model: one ``Notification`` event has N
    ``NotificationDelivery`` rows (per recipient x channel). IN_APP
    deliveries are marked DELIVERED at emit time; this task handles the
    rest (PUSH today, EMAIL/SMS later). Per-delivery status is updated so
    the delivery log answers "was this delivered via push?".
    """
    logger.info(f"Worker picking up delivery for notification {notification_id}")
    from app.models.notification import (
        Notification,
        NotificationChannel,
        NotificationDelivery,
        NotificationStatus,
        NotificationSubscription,
    )

    db, _engine = get_async_session()
    try:
        async with db:
            notif_uuid = UUID(notification_id)
            res = await db.execute(select(Notification).where(Notification.id == notif_uuid))
            notif = res.scalar_one_or_none()
            if not notif:
                logger.error(f"Notification {notification_id} not found.")
                return

            from app.services.notifications.push_payload import build_push_payload

            push_payload = build_push_payload(notif)

            # A revocation notice names the push targets that belonged to the
            # deleted integration (server-only ``source_ref``). They were
            # deactivated with the delete; passing the ids lets this one
            # notice still reach them.
            retire_target_ids: list[UUID] = []
            for raw_id in (notif.source_ref or {}).get("retire_push_target_ids") or []:
                try:
                    retire_target_ids.append(UUID(str(raw_id)))
                except (TypeError, ValueError):
                    logger.warning("Ignoring malformed retire_push_target_ids entry")

            # Pending PUSH deliveries only (IN_APP already delivered at emit).
            deliveries_res = await db.execute(
                select(NotificationDelivery).where(
                    and_(
                        NotificationDelivery.notification_id == notif_uuid,
                        NotificationDelivery.channel == NotificationChannel.PUSH,
                        NotificationDelivery.status == NotificationStatus.PENDING,
                    )
                )
            )
            deliveries = deliveries_res.scalars().all()
            if not deliveries:
                logger.info(f"No pending push deliveries for {notification_id}.")
                return

            # Lazy-imported so a missing httpx dep on a worker that doesn't
            # serve mobile push doesn't break Web Push delivery.
            from app.services.notifications.mobile_push_service import dispatch as dispatch_mobile
            from app.services.notifications.webpush_service import (
                SubscriptionExpired,
                send_web_push,
            )

            now = datetime.datetime.now(datetime.UTC)
            for delivery in deliveries:
                subs_res = await db.execute(
                    select(
                        NotificationSubscription.id,
                        NotificationSubscription.subscription_data,
                    ).where(
                        and_(
                            NotificationSubscription.user_id == delivery.user_id,
                            NotificationSubscription.is_active.is_(True),
                        )
                    )
                )
                subscriptions = subs_res.all()

                any_success = False
                errors: list[str] = []

                # 1) Web Push (the PWA subscriptions).
                for sub_id, sub_data in subscriptions:
                    try:
                        if send_web_push(sub_data, push_payload):
                            any_success = True
                            delivery.subscription_id = sub_id
                        else:
                            logger.warning(
                                f"Web Push failed for sub {sub_id}, notification {notification_id}"
                            )
                    except SubscriptionExpired as ex:
                        logger.info(
                            f"Deactivating dead subscription {sub_id} (HTTP {ex.status_code}): {ex}"
                        )
                        await db.execute(
                            update(NotificationSubscription)
                            .where(NotificationSubscription.id == sub_id)
                            .values(is_active=False)
                        )
                    except Exception as e:
                        logger.error(f"Error sending Web Push to sub {sub_id}: {e}")
                        errors.append(f"webpush:{sub_id}:{e}")

                # 2) Native mobile push (UnifiedPush / FCM — the companion app
                #    registrations). A user with NO Web Push subscription but
                #    an active mobile device must still get the delivery.
                try:
                    mobile_results = await dispatch_mobile(
                        db,
                        user_id=delivery.user_id,
                        payload=push_payload,
                        include_target_ids=retire_target_ids,
                    )
                    if any(r.get("status") == "sent" for r in mobile_results):
                        any_success = True
                    for r in mobile_results:
                        if r.get("status") == "failed":
                            errors.append(f"mobile:{r.get('device_id')}:{r.get('detail')}")
                except Exception as me:
                    logger.error(f"Mobile push dispatch failed for user {delivery.user_id}: {me}")
                    errors.append(f"mobile:{me}")

                if not subscriptions and not any_success:
                    # Truly unreachable — no Web Push AND no mobile device.
                    errors.insert(0, "no active push subscription")

                delivery.attempted_at = now
                if any_success:
                    delivery.status = NotificationStatus.DELIVERED
                    delivery.delivered_at = now
                    delivery.error = None
                else:
                    delivery.status = NotificationStatus.FAILED
                    delivery.error = "; ".join(errors) or "all push attempts failed"

            await db.commit()
            logger.info(f"Delivery pass complete for notification {notification_id}.")
    except Exception as e:
        logger.exception(f"Critical failure in deliver_notification for {notification_id}: {e}")
        raise
    finally:
        await db.close()


@celery_app.task
@async_task
async def check_notification_triggers():
    """Periodic task to process scheduled and recurring triggers."""
    from app.services.notifications.notification_manager import NotificationManager

    db, _engine = get_async_session()
    try:
        async with db:
            # Inject the worker-scoped NullPool session so NotificationManager
            # never reaches for the global pooled engine (whose asyncpg
            # connections are bound to a different/closed event loop in a
            # prefork worker → "Future attached to a different loop").
            await NotificationManager.process_due_triggers(session=db)
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.check_missed_dose_escalations")
@async_task
async def check_missed_dose_escalations():
    """Escalate scheduled doses that have no event after the grace (W2.0c).

    Next-occurrence scheduling stays in ``check_notification_triggers``; this
    pass only reads a reminder trigger's ``last_triggered`` and asks the
    escalation service whether that occurrence is unanswered. The kill-switch
    is read inside the service, so an off flag makes this a no-op.
    """
    from app.services.notifications.escalation_service import check_missed_doses
    from app.services.notifications.notification_service import purge_expired_dedup_claims

    db, _engine = get_async_session()
    try:
        async with db:
            sent = await check_missed_doses(db)
            await purge_expired_dedup_claims(db)
            await db.commit()
            if sent:
                logger.info("Missed-dose escalation emitted %d notification(s).", len(sent))
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.run_weekly_digest")
@async_task
async def run_weekly_digest():
    """Build and emit the Sunday digest for every linked patient (W2.0c).

    The kill-switch (``NOTIFICATION_DIGEST_ENABLED``) is read inside the
    service so an off flag sends nothing.
    """
    from app.services.notifications.digest_service import run_weekly_digest as build_and_emit
    from app.services.notifications.notification_service import purge_expired_dedup_claims

    db, _engine = get_async_session()
    try:
        async with db:
            sent = await build_and_emit(db)
            await purge_expired_dedup_claims(db)
            await db.commit()
            if sent:
                logger.info("Weekly digest emitted %d notification(s).", len(sent))
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.expire_proposals")
@async_task
async def expire_proposals():
    """Resolve stale HITL proposals to ``expired`` (plan 5 W4).

    A pending proposal past its ``expires_at`` is no longer actionable: the
    sweep closes it through the same state machine every resolve uses (a typed
    transition + ``resolution_trace`` entry), so the audit trail is complete and
    a late approve answers 409 instead of applying a months-old draft.
    """
    from app.services.proposals.proposal_service import expire_stale_proposals

    db, _engine = get_async_session()
    try:
        async with db:
            expired = await expire_stale_proposals(db)
            await db.commit()
            if expired:
                logger.info("Expired %d stale HITL proposal(s).", expired)
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.expire_patient_access_grants")
@async_task
async def expire_patient_access_grants():
    """Flip due patient-access grants to ``expired`` (ADR 0054 Phase 2).

    Read paths already ignore expired grants by predicate; this sweep keeps
    the ledger honest — every flip goes through the grant state machine,
    which audits it (``grant_expire``) and notifies the grantee and grantor.
    """
    from app.services.auth.patient_grants import expire_due_grants

    db, _engine = get_async_session()
    try:
        async with db:
            expired = await expire_due_grants(db)
            if expired:
                logger.info("Expired %d patient access grant(s).", expired)
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.prune_visit_summary_cache")
@async_task
async def prune_visit_summary_cache():
    """Delete visit-summary cache rows older than 24 h (W3.0.13).

    Reads also prune the patient's rows before serving; this hourly sweep
    bounds rows for patients who never come back. The retention-policy row
    (1 day, ``cached_at``) is the daily backstop.
    """
    from app.services.clinical.visit_summary_service import (
        prune_expired_summary_cache_all,
    )

    db, _engine = get_async_session()
    try:
        async with db:
            removed = await prune_expired_summary_cache_all(db)
            await db.commit()
            if removed:
                logger.info("Pruned %d visit summary cache row(s).", removed)
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.prune_share_link_snapshots")
@async_task
async def prune_share_link_snapshots():
    """Erase PHI from expired share links; keep the metadata row (W3.4).

    Revocation clears the body in the same transaction. Expiry is time-based,
    so this hourly sweep is the backstop for links nobody revokes. The row
    survives so the owner's list still shows ``expired``.
    """
    from app.services.clinical.share_link_service import (
        clear_expired_share_link_snapshots,
    )

    db, _engine = get_async_session()
    try:
        async with db:
            cleared = await clear_expired_share_link_snapshots(db)
            await db.commit()
            if cleared:
                logger.info("Cleared %d expired share-link snapshot(s).", cleared)
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.expire_access_elevations")
@async_task
async def expire_access_elevations():
    """Flip due break-glass elevations to ``expired`` (ADR 0054 Phase 12A).

    The consultation predicate (``expires_at > now()`` in SQL) already
    ignores due rows, so this sweep keeps the ledger honest — every flip
    goes through the elevation state machine, which audits it
    (``elevation_expire``) and notifies the requester and approver.
    """
    from app.services.auth.elevations import expire_due_elevations

    db, _engine = get_async_session()
    try:
        async with db:
            expired = await expire_due_elevations(db)
            if expired:
                logger.info("Expired %d access elevation(s).", expired)
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.sync_active_integrations", bind=True, max_retries=1)
@async_task
async def sync_active_integrations(self):
    """Periodic task to sync data from all active user integrations.

    Audit item C4 (overlapping sync beats): the 60-second Celery beat
    can overlap when a sync takes >60 s. Two workers both read
    ``last_synced_at``, both pull, both persist Observations + telemetry
    — no dedup anywhere in the sync path → duplicate clinical rows.

    Per-integration guard: each integration's sync is wrapped in a
    Redis-backed lock keyed by ``sync_lock:{integration_id}``. The lock
    is acquired with ``NX`` (only one writer) and a TTL of 600 s (sync
    hard timeout; longer than the per-integration 5-min sync budget
    plus a safety margin). If the lock can't be acquired, this
    integration is SKIPPED for this beat cycle — another worker is
    already syncing it.
    """
    logger.info("Starting integration sync cycle.")

    db, _engine = get_async_session()
    try:
        async with db:
            # First ensure registry is initialized if not already (celery workers need this)
            await integration_registry.initialize(db)

            stmt = select(UserIntegration).where(UserIntegration.status == IntegrationStatus.ACTIVE)
            result = await db.execute(stmt)
            active_integrations = result.scalars().all()

            logger.info(f"Found {len(active_integrations)} active integrations to sync.")

            # Backoff is DATA (plan 8 W3): every stream row carries
            # ``next_retry_at``. One query tells the cycle which integrations
            # an upstream (or a failure streak) asked us to leave alone; no
            # Redis key, no code-embedded cooldown state. The circuit breaker
            # is derived from those same rows (no parallel state) so the skip
            # carries a typed reason and a half-open probe proceeds after the
            # cooldown has elapsed.
            from app.services.integration.integration_sync_state import (
                backoff_gate,
                circuit_statuses,
            )

            active_ids = [i.id for i in active_integrations]
            retry_gate = await backoff_gate(db, active_ids)
            circuit_by_id = await circuit_statuses(db, active_ids)

            # Snapshot the loop-decision fields before any sync runs:
            # ``run_sync``'s error paths roll the session back, and a
            # rollback expires EVERY object in the identity map
            # (``expire_on_commit=False`` only covers commits) — the next
            # iteration's plain attribute read then attempts sync IO on
            # the async session outside greenlet context (MissingGreenlet)
            # and killed the rest of the cycle. Decide on plain values.
            snapshots = [
                (i.id, i.provider, i.user_id, i.user_config, i.last_synced_at)
                for i in active_integrations
            ]

            for integration_id, provider_slug, user_id, user_config, last_synced_at in snapshots:
                start_time = datetime.datetime.now(datetime.UTC)

                retry_at = retry_gate.get(integration_id)
                circuit_state = circuit_by_id.get(integration_id)
                if retry_at is not None or circuit_state == "open":
                    logger.debug(
                        "Skipping sync for %s (user %s): reason=%s next_retry_at=%s",
                        provider_slug,
                        user_id,
                        "circuit_open" if circuit_state == "open" else "backoff",
                        retry_at.isoformat() if retry_at is not None else None,
                    )
                    continue

                # Check if it's time to sync based on user config interval (default to 15 if missing)
                sync_interval = 15
                if user_config and "sync_interval" in user_config:
                    sync_interval = int(user_config["sync_interval"])

                if last_synced_at:
                    next_sync = last_synced_at + datetime.timedelta(minutes=sync_interval)
                    # Add a small buffer (e.g. 10 seconds) to avoid missing cycles due to slight execution delays
                    if start_time < (next_sync - datetime.timedelta(seconds=10)):
                        logger.debug(
                            f"Skipping sync for {provider_slug} (user {user_id}). Next sync at {next_sync}"
                        )
                        continue

                provider = integration_registry.get_provider(provider_slug)
                if not provider:
                    logger.warning(f"Provider not found for integration {provider_slug}")
                    continue

                logger.info(f"Syncing integration {provider_slug} for user {user_id}")

                # Re-acquire the row through the async API: a previous
                # iteration's rollback may have expired it, and
                # ``Session.get`` refreshes expired identity-map entries
                # via the awaitable path instead of tripping MissingGreenlet.
                integration = await db.get(UserIntegration, integration_id)
                if integration is None:
                    logger.warning(
                        f"Integration {integration_id} ({provider_slug}) vanished mid-cycle; skipping."
                    )
                    continue

                # Delegate to the shared sync pipeline (acquires the Redis
                # dedup lock internally, handles the 3-tier error contract,
                # writes the IntegrationSyncLog + typed stream health).
                from app.services.integration_sync_service import run_sync

                result = await run_sync(db, integration, provider, source="background")
                if result.status == "skipped":
                    if result.error_type == "consent_required":
                        logger.warning(
                            "Sync skipped (consent required) for %s (user %s): %s",
                            integration.provider,
                            integration.user_id,
                            result.error,
                        )
                    else:
                        logger.debug(
                            "Sync skipped (lock held) for %s (user %s)",
                            integration.provider,
                            integration.user_id,
                        )
                elif result.status == "failed":
                    logger.warning(
                        "Sync failed for %s (user %s): %s",
                        integration.provider,
                        integration.user_id,
                        result.error,
                    )
                    # ``run_sync`` already persisted the retry gate on the
                    # stream rows (``next_retry_at``) — nothing to write here.
                else:
                    logger.info(
                        "Sync %s for %s: pulled=%d fhir=%d telemetry=%d dropped=%d",
                        result.status,
                        integration.provider,
                        result.pulled,
                        result.fhir_persisted,
                        result.telemetry_persisted,
                        result.dropped_invalid,
                    )

    except Exception as e:
        logger.error(f"Critical error during integration sync cycle: {e}")
    finally:
        await db.close()


@celery_app.task(name="app.workers.tasks.refresh_integration_catalog", bind=True, max_retries=0)
@async_task
async def refresh_integration_catalog(self):
    """Guarded beat refresh of the signed official catalog (remote + autoRefresh only).

    Single-flight via the Redis ``integration_catalog:refresh`` lock (compare-
    and-delete release of the worker's own token). Lock held means another
    worker is already refreshing — this tick is skipped, never an error.
    Failures persist typed ``lastError``/last-good untouched and audit
    ``integration_catalog.refresh_failed`` inside the service transaction.
    """
    from app.services.integration import catalog_service

    acquired, token = await catalog_service.acquire_catalog_refresh_lock()
    if not acquired:
        logger.debug("Integration catalog refresh skipped (lock held by another worker)")
        return
    db = None
    try:
        db, _engine = get_async_session()
        async with db:
            result = await catalog_service.refresh_catalog(
                db,
                trigger="worker",
                respect_auto_refresh=True,
                commit=True,
            )
            if result["status"] == "failed":
                logger.warning("Integration catalog refresh failed: %s", result.get("code"))
            elif result["status"] == "skipped":
                logger.debug("Integration catalog refresh skipped: %s", result.get("reason"))
            elif result["status"] == "refreshed":
                logger.info(
                    "Integration catalog refreshed: version=%s",
                    result.get("catalogVersion"),
                )
    except Exception as e:
        logger.error("Integration catalog refresh task failed: %s", e)
    finally:
        if db is not None:
            await db.close()
        await catalog_service.release_catalog_refresh_lock(token)


@celery_app.task(
    name="app.workers.tasks.sync_seed_sources",
    bind=True,
    max_retries=0,
    soft_time_limit=1500,
    time_limit=1800,
)
@async_task
async def sync_seed_sources(self):
    """Periodic seed-source sync (ADR 0056 Phase 3 — startup never fetches).

    Every enabled ``git``/``registry`` source fetches its pinned ref and
    registers a new digest as a **pending** version (approval still gates
    any apply); ``file`` sources are upload-driven and ``bundled`` applies
    at boot, so neither is visited. Per-source failures record
    ``last_error`` (pins stand) and the cycle continues. The per-task
    time-limit override (soft 25 min / hard 30 min) covers large packs —
    the default 15-minute task cap would kill a slow fetch mid-sync. Logs
    carry ids/kinds/counts only — no pack content, no PHI, no
    high-cardinality labels.
    """
    from app.models.enums import SeedSourceKind
    from app.models.seed_source_model import SeedSource
    from app.services.seed.sources_service import sync_source

    logger.info("Starting seed source sync cycle.")
    db, _engine = get_async_session()
    try:
        async with db:
            sources = (
                (
                    await db.execute(
                        select(SeedSource).where(
                            SeedSource.enabled.is_(True),
                            SeedSource.kind.in_([SeedSourceKind.GIT, SeedSourceKind.REGISTRY]),
                        )
                    )
                )
                .scalars()
                .all()
            )
            logger.info("Found %d enabled seed sources to sync.", len(sources))
            for source in sources:
                try:
                    result = await sync_source(db, source)
                    logger.info(
                        "Seed source %s (%s): %s (%d version(s) in result)",
                        source.id,
                        source.kind.value,
                        result.get("status"),
                        len(result.get("versions") or []),
                    )
                except Exception as exc:
                    await db.commit()
                    logger.warning(
                        "Seed source %s (%s) sync failed: %s",
                        source.id,
                        source.kind.value,
                        getattr(exc, "code", type(exc).__name__),
                    )
            await db.commit()
    except Exception as e:
        logger.error(f"Critical error during seed source sync cycle: {e}")
    finally:
        await db.close()


@celery_app.task(bind=True)
@async_task
async def migrate_biomarker_data(
    self, biomarker_id_str: str, tenant_id_str: str, to_telemetry: bool
):
    from uuid import UUID

    from sqlalchemy import func, select
    from sqlalchemy.orm.attributes import flag_modified

    from app.models.biomarker_model import BiomarkerDefinition, Unit
    from app.models.fhir.patient import Observation, Patient
    from app.models.telemetry_model import TelemetryDataModel

    logger = logging.getLogger(__name__)
    biomarker_id = UUID(biomarker_id_str)
    tenant_id = UUID(tenant_id_str)

    logger.info(
        f"Starting async migration for biomarker {biomarker_id} to_telemetry={to_telemetry}"
    )

    db, _engine = get_async_session()
    try:
        async with db:
            # 1. Fetch Biomarker
            res = await db.execute(
                select(BiomarkerDefinition).where(BiomarkerDefinition.id == biomarker_id)
            )
            db_biomarker = res.scalar_one_or_none()
            if not db_biomarker:
                logger.error(f"Biomarker {biomarker_id} not found during migration.")
                return {"status": "failed", "error": "Biomarker not found"}

            # Hard-block (plan state-biomarkers Step 11): STATE biomarkers
            # cannot migrate to telemetry. ``telemetry_data.value`` is Float
            # NOT NULL — categorical values have nowhere to go. The DB CHECK
            # constraint + the endpoint guard already prevent the toggle from
            # being queued; this defensive backstop keeps the task honest if
            # it's ever invoked directly (e.g. by a future script).
            if getattr(db_biomarker, "value_type", None) == "state" and to_telemetry:
                logger.error(
                    "Refusing to migrate STATE biomarker %s to telemetry — "
                    "telemetry_data.value is Float NOT NULL.",
                    db_biomarker.slug,
                )
                meta = dict(db_biomarker.meta_data or {})
                meta["migration_status"] = "failed"
                meta["migration_error"] = (
                    "STATE biomarkers cannot be telemetry (Float NOT NULL hypertable)"
                )
                db_biomarker.meta_data = meta
                flag_modified(db_biomarker, "meta_data")
                await db.commit()
                return {
                    "status": "failed",
                    "error": "STATE biomarkers cannot be telemetry",
                }

            # CGM storage backstop: CGM-family definitions stay in the durable
            # fhir_observations clinical store. Refuse the observations ->
            # telemetry conversion (which would hard-delete the observations)
            # and keep the row's meta honest if ever invoked directly.
            from app.services.analytics.cgm_family import is_cgm_family

            if to_telemetry and is_cgm_family(
                getattr(db_biomarker, "code", None), getattr(db_biomarker, "slug", None)
            ):
                logger.error(
                    "Refusing to migrate CGM-family biomarker %s to telemetry — "
                    "canonical CGM store is fhir_observations.",
                    db_biomarker.slug,
                )
                meta = dict(db_biomarker.meta_data or {})
                meta["migration_status"] = "failed"
                meta["migration_error"] = (
                    "CGM-family biomarkers cannot be telemetry "
                    "(canonical store is fhir_observations)"
                )
                db_biomarker.meta_data = meta
                flag_modified(db_biomarker, "meta_data")
                await db.commit()
                return {
                    "status": "failed",
                    "error": "CGM-family biomarkers cannot be telemetry",
                }

            # Update status to in_progress
            meta = dict(db_biomarker.meta_data or {})
            meta["migration_status"] = "in_progress"
            meta["migration_progress"] = 0
            if "migration_error" in meta:
                del meta["migration_error"]
            db_biomarker.meta_data = meta
            flag_modified(db_biomarker, "meta_data")
            await db.commit()

            slug = db_biomarker.slug.lower() if db_biomarker.slug else ""
            batch_size = 5000

            if to_telemetry:
                # Migrate FHIR -> Telemetry
                count_res = await db.execute(
                    select(func.count(Observation.id)).where(
                        Observation.biomarker_id == biomarker_id
                    )
                )
                total_records = count_res.scalar_one() or 0
                logger.info(f"Total FHIR records to migrate to telemetry: {total_records}")

                if total_records > 0:
                    processed = 0
                    while processed < total_records:
                        obs_res = await db.execute(
                            select(Observation)
                            .where(Observation.biomarker_id == biomarker_id)
                            .limit(batch_size)
                        )
                        observations = obs_res.scalars().all()

                        if not observations:
                            break

                        telemetry_records = []
                        obs_ids_to_delete = []
                        from app.services.telemetry.telemetry_ingest import (
                            build_telemetry_row,
                            resolve_telemetry_device,
                        )

                        device_cache = {}

                        for obs in observations:
                            val = (
                                getattr(obs, "normalized_value", None)
                                or getattr(obs, "raw_value", None)
                                or (
                                    obs.value_quantity.get("value")
                                    if getattr(obs, "value_quantity", None)
                                    else None
                                )
                            )
                            if (
                                val is None
                                or getattr(obs, "patient_id", None) is None
                                or obs.tenant_id is None
                            ):
                                # Long-format hypertable requires NOT NULL
                                # value + patient attribution; skip rows that
                                # cannot fill both.
                                continue

                            unit = None
                            if getattr(obs, "value_quantity", None):
                                unit = obs.value_quantity.get("unit")

                            device_uuid = device_cache.get(obs.patient_id)
                            if device_uuid is None:
                                device_uuid = await resolve_telemetry_device(
                                    db,
                                    tenant_id=obs.tenant_id,
                                    patient_id=obs.patient_id,
                                    source="fhir_migration",
                                    external_ref="fhir_migration",
                                )
                                device_cache[obs.patient_id] = device_uuid

                            # Long-format: one row per measurement, slug on
                            # the row. ``patient_id`` is carried over from
                            # the source observation.
                            telemetry_records.append(
                                TelemetryDataModel(
                                    **build_telemetry_row(
                                        tenant_id=obs.tenant_id,
                                        patient_id=obs.patient_id,
                                        device_id=device_uuid,
                                        timestamp=obs.effective_datetime,
                                        definition=db_biomarker,
                                        value=float(val),
                                        unit=unit,
                                    )
                                )
                            )
                            obs_ids_to_delete.append(obs.id)

                        db.add_all(telemetry_records)
                        await db.execute(
                            delete(Observation).where(Observation.id.in_(obs_ids_to_delete))
                        )

                        processed += len(observations)

                        # Update progress
                        progress = int((processed / total_records) * 100)
                        meta = dict(db_biomarker.meta_data or {})
                        meta["migration_status"] = "in_progress"
                        meta["migration_progress"] = progress
                        db_biomarker.meta_data = meta
                        flag_modified(db_biomarker, "meta_data")
                        await db.commit()

            else:
                # Migrate Telemetry -> FHIR.
                # Long-format hypertable: the query is a uniform
                # ``WHERE slug = :slug`` (no per-column branching), and
                # ``patient_id`` is persisted on each row at insert time —
                # so the fragile ``device_id → UserIntegration → user_id →
                # Patient`` attribution chain (audit C1) is no longer needed.
                # Rows lacking ``patient_id`` fall back to the single-patient
                # tenant default; if that's ambiguous they are skipped and
                # counted in ``meta["migration_skipped_no_patient"]``.
                stmt = select(TelemetryDataModel).where(
                    TelemetryDataModel.tenant_id == tenant_id,
                    TelemetryDataModel.slug == slug,
                )

                count_stmt = select(func.count(TelemetryDataModel.id)).where(stmt.whereclause)
                count_res = await db.execute(count_stmt)
                total_records = count_res.scalar_one() or 0
                logger.info(f"Total Telemetry records to migrate to FHIR: {total_records}")

                if total_records > 0:
                    u_res = await db.execute(
                        select(Unit.symbol).where(Unit.id == db_biomarker.preferred_unit_id)
                    )
                    symbol = u_res.scalar_one_or_none() or ""

                    # Single-patient-tenant fallback for rows that lack a
                    # persisted patient_id (e.g. older mobile uploads that
                    # didn't send one). Only safe when the tenant has exactly
                    # one patient.
                    single_patient_res = await db.execute(
                        select(Patient.id).where(Patient.tenant_id == tenant_id)
                    )
                    all_tenant_patients = single_patient_res.scalars().all()
                    default_patient_id = (
                        all_tenant_patients[0] if len(all_tenant_patients) == 1 else None
                    )

                    processed = 0
                    skipped_no_patient = 0
                    while processed < total_records:
                        tel_res = await db.execute(stmt.limit(batch_size).offset(processed))
                        telemetry_records = tel_res.scalars().all()

                        if not telemetry_records:
                            break

                        fhir_records = []
                        for tr in telemetry_records:
                            # Long-format: value + unit live directly on
                            # the row.
                            val = tr.value

                            resolved_patient_id = tr.patient_id or default_patient_id

                            if resolved_patient_id is None:
                                # Skip — we cannot attribute this row
                                # without risking cross-patient corruption.
                                skipped_no_patient += 1
                                logger.debug(
                                    "Skipping telemetry row %s: no patient_id "
                                    "and tenant %s is multi-patient",
                                    tr.id,
                                    tenant_id,
                                )
                                # Still delete the row so it doesn't
                                # reappear on the next toggle.
                                await db.delete(tr)
                                continue

                            unit = tr.unit or symbol
                            obs = Observation(
                                tenant_id=tr.tenant_id,
                                patient_id=resolved_patient_id,
                                subject={"reference": f"Patient/{resolved_patient_id}"},
                                status="final",
                                code={
                                    "coding": [
                                        {
                                            "system": db_biomarker.coding_system.fhir_system
                                            if db_biomarker.coding_system
                                            else "http://loinc.org",
                                            "code": db_biomarker.code or db_biomarker.slug,
                                            "display": db_biomarker.name,
                                        }
                                    ],
                                    "text": db_biomarker.name,
                                },
                                effective_datetime=tr.timestamp,
                                value_quantity={
                                    "value": float(val),
                                    "unit": unit,
                                },
                                raw_value=float(val),
                                normalized_value=float(val),
                                biomarker_id=db_biomarker.id,
                            )
                            fhir_records.append(obs)
                            # Long-format: one slug per row, so the row is
                            # fully consumed — delete it.
                            await db.delete(tr)

                        if fhir_records:
                            db.add_all(fhir_records)

                        processed += len(telemetry_records)

                        # Update progress
                        progress = int((processed / total_records) * 100)
                        meta = dict(db_biomarker.meta_data or {})
                        meta["migration_status"] = "in_progress"
                        meta["migration_progress"] = progress
                        if skipped_no_patient:
                            meta["migration_skipped_no_patient"] = skipped_no_patient
                        db_biomarker.meta_data = meta
                        flag_modified(db_biomarker, "meta_data")
                        await db.commit()

                    if skipped_no_patient:
                        logger.warning(
                            "Telemetry->FHIR migration for biomarker %s: "
                            "%d of %d rows skipped (could not attribute to a patient)",
                            biomarker_id,
                            skipped_no_patient,
                            total_records,
                        )

            # Mark as completed
            meta = dict(db_biomarker.meta_data or {})
            meta["migration_status"] = "completed"
            meta["migration_progress"] = 100
            if "migration_error" in meta:
                del meta["migration_error"]
            db_biomarker.meta_data = meta
            flag_modified(db_biomarker, "meta_data")
            await db.commit()
            logger.info(f"Migration completed successfully for biomarker {biomarker_id}")

            return {"status": "success", "biomarker_id": str(biomarker_id)}

    except Exception as e:
        logger.exception(f"Error during async migration for biomarker {biomarker_id}: {e}")
        async with db:
            # Try to mark as failed
            res = await db.execute(
                select(BiomarkerDefinition).where(BiomarkerDefinition.id == biomarker_id)
            )
            b_err = res.scalar_one_or_none()
            if b_err:
                meta = dict(b_err.meta_data or {})
                meta["migration_status"] = "failed"
                meta["migration_error"] = str(e)
                meta["migration_progress"] = 0
                b_err.meta_data = meta
                flag_modified(b_err, "meta_data")
                await db.commit()
        raise
    finally:
        await db.close()


@celery_app.task(bind=True, max_retries=0)
@async_task
async def export_backup(self, job_id_str: str):
    """Run an export/backup job (FHIR-only, full ZIP, or catalog-only)."""
    from uuid import UUID

    from app.services.export.export_service import ExportService

    job_id = UUID(job_id_str)
    db, _engine = get_async_session()
    try:
        async with db:
            svc = ExportService(db)
            await svc.run_export(job_id)
        return {"job_id": job_id_str, "status": "completed"}
    except Exception as e:
        logger.exception(f"export_backup {job_id_str} failed: {e}")
        return {"job_id": job_id_str, "status": "failed", "error": str(e)}
    finally:
        await db.close()


@celery_app.task(bind=True, max_retries=0)
@async_task
async def import_backup(
    self, job_id_str: str, object_key: str, owner_id_str: str, config_json: str = "{}"
):
    """Run a backup/restore import job from a ZIP or bare JSON object.

    The caller dispatches the tenant-scoped **object key**; this worker is a
    separate process and materializes it into a private temp file for the
    duration of the import. A pre-contract message may still carry an
    absolute path (rolling upgrade), which is read as-is and removed at the
    end, exactly as before.
    """
    import json
    from pathlib import Path
    from uuid import UUID

    from app.schemas.import_data import FHIRImportConfig
    from app.services.imports.service import ImportService
    from app.storage.artifacts import ArtifactStorage

    job_id = UUID(job_id_str)
    owner_id = UUID(owner_id_str)

    config_dict = json.loads(config_json)
    config = FHIRImportConfig(**config_dict) if config_dict else None

    fallback_path = Path(object_key) if object_key.startswith("/") else None
    storage = ArtifactStorage()
    key = object_key if fallback_path is None else None

    db, _engine = get_async_session()
    try:
        async with db:
            with storage.materialize_with_fallback(key, fallback_path) as archive_path:
                svc = ImportService(db)
                result = await svc.run_import(job_id, str(archive_path), owner_id, config=config)
        return {
            "job_id": job_id_str,
            "status": result.status.value,
            "processed": result.processed_records,
            "failed": result.failed_records,
        }
    except Exception as e:
        logger.exception(f"import_backup {job_id_str} failed: {e}")
        return {"job_id": job_id_str, "status": "failed", "error": str(e)}
    finally:
        await db.close()
        try:
            # The import is a one-shot artefact: remove the object on both
            # success and failure. Pre-contract path messages keep deleting the
            # local file as before.
            if fallback_path is not None:
                fallback_path.unlink(missing_ok=True)
            else:
                storage.delete(object_key)
        except Exception:
            pass
