"""PHI-free push payload construction (plan W2.0.11).

A push notification is rendered on a lock screen, outside the authenticated
app. The notification row keeps the full, human-readable content for the
in-app inbox, but the push transport receives a fixed, non-identifying
template per notification kind plus only navigation-safe payload values.

The envelope keys (``id`` / ``type`` / ``title`` / ``body`` / ``payload``) are
the existing transport contract consumed by the Android receiver and the web
service worker; they are preserved. The values behind them never carry a
medication name, a patient name, or a clinical value.
"""

from __future__ import annotations

from typing import Any

from app.models.enums import NotificationType

DEFAULT_PUSH_TITLE = "New notification"
DEFAULT_PUSH_BODY = "Open the app to view it."

PUSH_COPY: dict[NotificationType, tuple[str, str]] = {
    NotificationType.MEDICATION_REMINDER: (
        "Medication reminder",
        "Time for a scheduled dose.",
    ),
    NotificationType.EXAMINATION_REMINDER: (
        "Appointment reminder",
        "You have a scheduled appointment.",
    ),
    NotificationType.BIOMARKER_ALERT: (
        "Health alert",
        "New results are available.",
    ),
    NotificationType.BIOMARKER_THRESHOLD: (
        "Health alert",
        "New results are available.",
    ),
    NotificationType.OUT_OF_RANGE: (
        "Health alert",
        "New results are available.",
    ),
    NotificationType.CALENDAR_EVENT: (
        "Calendar reminder",
        "You have a scheduled event.",
    ),
    NotificationType.AI_SUGGESTION: (
        "Assistant suggestion",
        "Open the app to review it.",
    ),
    NotificationType.HITL_TASK: (
        "Action needed",
        "Open the app to review a request.",
    ),
    NotificationType.AGENT_RESULT: (
        "Assistant update",
        "Open the app to see the result.",
    ),
    NotificationType.INTEGRATION_EVENT: (
        "Integration update",
        "Open the app to review it.",
    ),
    NotificationType.SYNC_FAILURE: (
        "Sync problem",
        "Open the app to reconnect.",
    ),
    NotificationType.SYSTEM_UPDATE: (
        "System notice",
        "Open the app for details.",
    ),
    NotificationType.SYSTEM_BROADCAST: (
        "System notice",
        "Open the app for details.",
    ),
    NotificationType.SYSTEM_ERROR: (
        "System notice",
        "Open the app for details.",
    ),
    NotificationType.CLINICAL_EVENT: (
        "Clinical update",
        "New information is available.",
    ),
    NotificationType.SECURITY_EVENT: (
        "Security notice",
        "Open the app to review it.",
    ),
    NotificationType.DIGEST: (
        "Weekly health summary",
        "Open the app to see what changed.",
    ),
    NotificationType.CUSTOM: (
        DEFAULT_PUSH_TITLE,
        DEFAULT_PUSH_BODY,
    ),
}

#: Navigation-only payload keys. Every key here is an id or a routing hint,
#: never free text: a symptom note, medication name or value has no key to
#: ride on.
_SAFE_ID_KEYS: tuple[str, ...] = (
    "reference_id",
    "link",
    "event_id",
    "rule_id",
    "observation_id",
    "biomarker_id",
    "proposal_id",
    "grant_id",
    "connection_id",
    "elevation_id",
)
_SAFE_STATUS_KEYS: tuple[str, ...] = (
    "action",
    "grant_status",
    "status",
    "task_type",
    "code",
    "subject",
    "purge",
)
_ACTION_KEYS: tuple[str, ...] = ("id", "type", "url", "endpoint", "method", "style")


def _safe_payload(payload: Any) -> dict[str, Any]:
    """Project a notification payload onto navigation-safe values only."""
    if not isinstance(payload, dict):
        return {}

    safe: dict[str, Any] = {}
    for key in (*_SAFE_ID_KEYS, *_SAFE_STATUS_KEYS):
        value = payload.get(key)
        if isinstance(value, (str, int, float, bool)):
            safe[key] = value

    actions = payload.get("actions")
    if isinstance(actions, list):
        safe_actions = []
        for action in actions:
            if not isinstance(action, dict):
                continue
            safe_actions.append(
                {
                    key: action.get(key)
                    for key in _ACTION_KEYS
                    if isinstance(action.get(key), (str, int, float, bool))
                }
            )
        if safe_actions:
            safe["actions"] = safe_actions
    return safe


def build_push_payload(notification) -> dict[str, Any]:
    """Build the non-identifying push envelope for a notification row.

    ``notification`` is a :class:`app.models.notification.Notification`; only
    its id, type and navigation payload are read. The in-app ``title`` and
    ``body`` columns are deliberately ignored — they may name a medication or
    carry a result.
    """
    title, body = PUSH_COPY.get(notification.type, (DEFAULT_PUSH_TITLE, DEFAULT_PUSH_BODY))
    return {
        "id": str(notification.id),
        "type": notification.type.value,
        "title": title,
        "body": body,
        "payload": _safe_payload(notification.payload),
    }
