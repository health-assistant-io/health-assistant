"""W2.0.11 — push payloads are PHI-free by construction.

The notification row keeps the full in-app copy, but the push transport gets
a fixed non-identifying template per kind and navigation-only payload values.
"""

from __future__ import annotations

import inspect
import json
import uuid

from app.models.enums import NotificationType
from app.models.notification import Notification
from app.services.notifications.push_payload import (
    DEFAULT_PUSH_BODY,
    DEFAULT_PUSH_TITLE,
    PUSH_COPY,
    build_push_payload,
)


def _notification(
    *,
    title: str,
    body: str,
    payload: dict,
    notification_type: NotificationType = NotificationType.MEDICATION_REMINDER,
) -> Notification:
    return Notification(
        id=uuid.uuid4(),
        source="SCHEDULED",
        type=notification_type,
        category="REMINDER",
        severity="INFO",
        title=title,
        body=body,
        payload=payload,
    )


def test_every_notification_kind_has_a_fixed_template() -> None:
    """A new kind cannot ship without a non-identifying push template."""
    assert set(PUSH_COPY) == set(NotificationType)
    for title, body in PUSH_COPY.values():
        assert title
        assert body
        assert "{" not in title and "{" not in body


def test_medication_name_and_lab_value_never_reach_the_push_payload() -> None:
    notif = _notification(
        title="Time to take your Zorblax XR 500 mg",
        body="Please take your scheduled dose of Zorblax XR 500 mg.",
        payload={
            "reference_id": "11111111-1111-1111-1111-111111111111",
            "trigger_config": {
                "at": "08:00",
                "medication_name": "Zorblax XR 500 mg",
                "patient_name": "Ada Lovelace",
            },
            "value": 7.3,
            "threshold": 5.5,
            "actions": [
                {
                    "id": "view",
                    "label": "View Zorblax XR 500 mg",
                    "type": "link",
                    "url": "/patients/1/medications/2",
                }
            ],
        },
    )

    envelope = build_push_payload(notif)
    encoded = json.dumps(envelope).lower()

    assert envelope["title"] == "Medication reminder"
    assert envelope["body"] == "Time for a scheduled dose."
    assert "zorblax" not in encoded
    assert "ada lovelace" not in encoded
    assert "7.3" not in encoded
    assert "5.5" not in encoded


def test_push_envelope_keeps_the_deep_link_keys_only() -> None:
    notif = _notification(
        title="High glucose",
        body="Your glucose is 7.3 mmol/L.",
        payload={
            "value": 7.3,
            "observation_id": "obs-1",
            "biomarker_id": "bio-1",
            "actions": [
                {
                    "id": "view",
                    "label": "View biomarker",
                    "type": "link",
                    "url": "/patients/1/biomarkers/bio-1",
                }
            ],
        },
        notification_type=NotificationType.BIOMARKER_THRESHOLD,
    )

    envelope = build_push_payload(notif)
    assert set(envelope) == {"id", "type", "title", "body", "payload"}
    assert envelope["payload"] == {
        "observation_id": "obs-1",
        "biomarker_id": "bio-1",
        "actions": [{"id": "view", "type": "link", "url": "/patients/1/biomarkers/bio-1"}],
    }
    assert envelope["title"] == "Health alert"
    assert envelope["body"] == "New results are available."


def test_non_clinical_kind_uses_its_non_identifying_template() -> None:
    notif = _notification(
        title="Zorblax result 7.3",
        body="Zorblax result 7.3",
        payload={"medication_name": "Zorblax", "value": 7.3},
        notification_type=NotificationType.AGENT_RESULT,
    )
    envelope = build_push_payload(notif)
    assert envelope["title"] == PUSH_COPY[NotificationType.AGENT_RESULT][0]
    assert envelope["body"] == PUSH_COPY[NotificationType.AGENT_RESULT][1]
    assert envelope["payload"] == {}
    assert "Zorblax" not in json.dumps(envelope)


def test_default_copy_is_not_identifying() -> None:
    assert "{" not in DEFAULT_PUSH_TITLE
    assert "{" not in DEFAULT_PUSH_BODY


def test_deliver_notification_builds_the_payload_through_the_policy() -> None:
    """The worker must never copy the inbox title/body straight into a push."""
    from app.workers import tasks

    source = inspect.getsource(tasks.deliver_notification)
    assert "build_push_payload" in source
    assert '"title": notif.title' not in source
    assert '"body": notif.body' not in source
