"""Ops alert channel (C4.6): one SYSTEM notification plus the optional email.

The in-app notification is the named fallback: it is always emitted to every
SYSTEM_ADMIN. Email is additive and only when the C2.6 SMTP channel is
configured. Callers pass a PHI-free title/body; this module adds nothing
clinical.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.models.enums import (
    NotificationCategory,
    NotificationSeverity,
    NotificationSource,
    NotificationType,
    RecipientKind,
    Role,
)
from app.models.notification import Notification
from app.models.user_model import UserModel
from app.services.notifications.email_channel import EmailChannel, EmailError

logger = logging.getLogger(__name__)


async def alert_ops(
    *,
    title: str,
    body: str,
    severity: NotificationSeverity | str = NotificationSeverity.WARNING,
    source_ref: dict | None = None,
    dedup_key: str | None = None,
    email: bool = False,
    email_recipients: Sequence[str] | None = None,
    session: AsyncSession | None = None,
) -> Notification | None:
    """Emit the SYSTEM notification and, when configured, the ops email.

    The notification targets every SYSTEM_ADMIN via ``RecipientKind.SYSTEM``.
    ``email_recipients`` overrides the admin-email lookup (tests/local use);
    otherwise the active SYSTEM_ADMIN addresses are used.
    """
    from app.services.notifications.notification_service import emit

    resolved_severity = (
        severity if isinstance(severity, NotificationSeverity) else NotificationSeverity(severity)
    )
    notification = await emit(
        source=NotificationSource.SYSTEM,
        type=NotificationType.SYSTEM_ERROR,
        category=NotificationCategory.SYSTEM,
        severity=resolved_severity,
        title=title,
        body=body,
        targets=[{"kind": RecipientKind.SYSTEM.value}],
        payload={"ops_alert": source_ref or {}},
        source_ref=source_ref or {},
        dedup_key=dedup_key,
        session=session,
    )

    if email:
        await _send_alert_email(
            title=title,
            body=body,
            recipients=email_recipients,
            session=session,
        )
    return notification


async def _send_alert_email(
    *,
    title: str,
    body: str,
    recipients: Sequence[str] | None,
    session: AsyncSession | None,
) -> None:
    """Best-effort email: the in-app notification already landed."""
    channel = EmailChannel.from_settings()
    if not channel.configured:
        logger.info("Ops email skipped: SMTP is not configured (in-app alert remains)")
        return

    addresses = list(recipients or [])
    if not addresses:
        addresses = await _system_admin_emails(session)
    if not addresses:
        logger.info("Ops email skipped: no SYSTEM_ADMIN email address")
        return

    for recipient in addresses:
        try:
            await channel.send_ops_alert(recipient=recipient, subject=title, message=body)
        except EmailError as exc:
            logger.warning("Ops email to %s failed: %s", recipient, type(exc).__name__)


async def _system_admin_emails(session: AsyncSession | None) -> list[str]:
    owns_session = session is None
    if owns_session:
        async with AsyncSessionLocal() as own_session:
            return await _query_admin_emails(own_session)
    assert session is not None
    return await _query_admin_emails(session)


async def _query_admin_emails(session: AsyncSession) -> list[str]:
    rows = (
        await session.execute(
            select(UserModel.email).where(
                UserModel.role == Role.SYSTEM_ADMIN.value,
                UserModel.is_active.is_(True),
                UserModel.email.is_not(None),
            )
        )
    ).all()
    return [row[0] for row in rows if row[0]]


__all__ = ["alert_ops"]
