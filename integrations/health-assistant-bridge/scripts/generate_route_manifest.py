#!/usr/bin/env python3
"""Generate the route → client-method manifest for the bridge SDKs.

Every route the bridge schema publishes gets exactly one public method in the
Python and TypeScript clients (writes included). The mapping is explicit —
method names are part of the SDK contract, not derivable from a path — and this
script pins it to ``bridge-api.schema.json`` so a missing or dangling entry
fails generation instead of shrinking a surface silently.

  python3 scripts/generate_route_manifest.py            # regenerate
  python3 scripts/generate_route_manifest.py --check    # CI drift gate
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
SCHEMA = (
    REPO_ROOT
    / "backend"
    / "app"
    / "extensions"
    / "builtin"
    / "health_assistant_bridge"
    / "schema"
    / "bridge-api.schema.json"
)
OUT = HERE.parent / "route-methods.json"

# (HTTP method + path) → (python snake_case, ts camelCase).
ROUTE_METHODS = {
    # Discovery
    ("GET", "status"): ("get_status", "getStatus"),
    ("GET", "catalog"): ("get_catalog", "getCatalog"),
    # Ingest
    ("POST", "sync"): ("sync_data", "syncData"),
    ("POST", "map"): ("request_mapping", "requestMapping"),
    ("GET", "changes"): ("get_changes", "getChanges"),
    # Observations / biomarkers
    ("GET", "observations"): ("read_observations", "readObservations"),
    ("GET", "observations/latest"): (
        "read_observations_latest",
        "readObservationsLatest",
    ),
    ("GET", "biomarkers"): ("read_biomarkers", "readBiomarkers"),
    ("GET", "analytics/cgm"): ("get_cgm_analytics", "getCgmAnalytics"),
    # Cross-entity search (W3.0.4) — POST body, never a URL query
    ("POST", "search"): ("search_records", "searchRecords"),
    # Timeline + outbound grants (W3.0.6 / W3.0.7)
    ("POST", "timeline"): ("read_timeline", "readTimeline"),
    ("GET", "grants"): ("list_grants", "listGrants"),
    ("DELETE", "grants/{grant_id}"): ("revoke_grant", "revokeGrant"),
    # Visit summary + share links (W3.4)
    ("POST", "summary"): ("read_summary", "readSummary"),
    ("GET", "share-links"): ("list_share_links", "listShareLinks"),
    ("POST", "share-links"): ("create_share_link", "createShareLink"),
    ("DELETE", "share-links/{link_id}"): ("revoke_share_link", "revokeShareLink"),
    # Clinical reads
    ("GET", "medications"): ("read_medications", "readMedications"),
    ("GET", "allergies"): ("read_allergies", "readAllergies"),
    ("GET", "vaccines"): ("read_vaccines", "readVaccines"),
    ("GET", "clinical-events"): ("read_clinical_events", "readClinicalEvents"),
    ("GET", "clinical-events/{event_id}"): (
        "read_clinical_event",
        "readClinicalEvent",
    ),
    ("GET", "doctors"): ("read_doctors", "readDoctors"),
    # Clinical writes
    ("POST", "medications"): ("create_medication", "createMedication"),
    ("PUT", "medications/{medication_id}"): (
        "update_medication",
        "updateMedication",
    ),
    ("DELETE", "medications/{medication_id}"): (
        "delete_medication",
        "deleteMedication",
    ),
    ("POST", "allergies"): ("create_allergy", "createAllergy"),
    ("PUT", "allergies/{allergy_id}"): ("update_allergy", "updateAllergy"),
    ("DELETE", "allergies/{allergy_id}"): ("delete_allergy", "deleteAllergy"),
    ("POST", "vaccines"): ("create_vaccine", "createVaccine"),
    ("PUT", "vaccines/{vaccine_id}"): ("update_vaccine", "updateVaccine"),
    ("DELETE", "vaccines/{vaccine_id}"): ("delete_vaccine", "deleteVaccine"),
    ("POST", "clinical-events"): (
        "create_clinical_event",
        "createClinicalEvent",
    ),
    ("PUT", "clinical-events/{event_id}"): (
        "update_clinical_event",
        "updateClinicalEvent",
    ),
    ("DELETE", "clinical-events/{event_id}"): (
        "delete_clinical_event",
        "deleteClinicalEvent",
    ),
    ("POST", "clinical-events/{event_id}/occurrences"): (
        "add_clinical_event_occurrence",
        "addClinicalEventOccurrence",
    ),
    ("POST", "doctors"): ("create_doctor", "createDoctor"),
    ("PUT", "doctors/{doctor_id}"): ("update_doctor", "updateDoctor"),
    ("DELETE", "doctors/{doctor_id}"): ("delete_doctor", "deleteDoctor"),
    # Examinations
    ("GET", "examinations"): ("list_examinations", "listExaminations"),
    ("POST", "examinations"): ("create_examination", "createExamination"),
    ("GET", "examinations/{exam_id}"): ("read_examination", "readExamination"),
    ("PUT", "examinations/{exam_id}"): (
        "update_examination",
        "updateExamination",
    ),
    ("DELETE", "examinations/{exam_id}"): (
        "delete_examination",
        "deleteExamination",
    ),
    ("POST", "examinations/{exam_id}/documents"): (
        "upload_examination_document",
        "uploadExaminationDocument",
    ),
    ("GET", "examinations/{exam_id}/documents"): (
        "list_examination_documents",
        "listExaminationDocuments",
    ),
    ("GET", "examinations/{exam_id}/logs"): (
        "list_examination_logs",
        "listExaminationLogs",
    ),
    ("GET", "examinations/{exam_id}/status"): (
        "get_examination_status",
        "getExaminationStatus",
    ),
    # Documents
    ("GET", "documents"): ("list_documents", "listDocuments"),
    ("POST", "documents"): ("create_document", "createDocument"),
    ("PATCH", "documents/{doc_id}"): ("update_document", "updateDocument"),
    ("GET", "documents/{doc_id}"): ("read_document", "readDocument"),
    ("GET", "documents/{doc_id}/content"): (
        "get_document_content",
        "getDocumentContent",
    ),
    ("GET", "documents/{doc_id}/preview"): (
        "get_document_preview",
        "getDocumentPreview",
    ),
    ("GET", "documents/{doc_id}/text"): ("get_document_text", "getDocumentText"),
    ("GET", "documents/{doc_id}/extract/status"): (
        "get_extraction_status",
        "getExtractionStatus",
    ),
    ("POST", "documents/{doc_id}/extract"): (
        "trigger_extraction",
        "triggerExtraction",
    ),
    ("DELETE", "documents/{doc_id}"): ("delete_document", "deleteDocument"),
    # Doses (W2.0)
    ("GET", "doses"): ("read_doses", "readDoses"),
    ("POST", "dose-events"): ("create_dose_event", "createDoseEvent"),
    # AI
    ("GET", "ai/sessions"): ("list_sessions", "listSessions"),
    ("GET", "ai/sessions/{session_id}/messages"): ("get_messages", "getMessages"),
    ("PATCH", "ai/sessions/{session_id}"): ("rename_session", "renameSession"),
    ("DELETE", "ai/sessions/{session_id}"): ("delete_session", "deleteSession"),
    ("POST", "ai/chat"): ("chat", "chat"),
    ("POST", "ai/chat/stream"): ("chat_stream", "chatStream"),
    ("POST", "ai/transcribe"): ("transcribe", "transcribe"),
    ("POST", "ai/sessions/{session_id}/tasks/{proposal_id}/resolve"): (
        "resolve_task",
        "resolveTask",
    ),
    ("POST", "ai/sessions/{session_id}/resume"): (
        "resume_stream",
        "resumeStream",
    ),
    # Notifications
    ("GET", "notifications/inbox"): ("get_inbox", "getInbox"),
    ("GET", "notifications/unread-count"): ("get_unread_count", "getUnreadCount"),
    ("POST", "notifications/read-all"): ("mark_all_read", "markAllRead"),
    ("PATCH", "notifications/{recipient_id}/{action}"): (
        "mark_notification",
        "markNotification",
    ),
    ("GET", "notifications/preferences"): ("get_preferences", "getPreferences"),
    ("PUT", "notifications/preferences/{kind_id}"): (
        "set_preference",
        "setPreference",
    ),
    ("GET", "notifications/triggers"): ("list_triggers", "listTriggers"),
    ("POST", "notifications/triggers"): ("create_trigger", "createTrigger"),
    ("DELETE", "notifications/triggers/{trigger_id}"): (
        "delete_trigger",
        "deleteTrigger",
    ),
    # Devices
    ("GET", "devices"): ("list_devices", "listDevices"),
    ("POST", "notifications/register-device"): (
        "register_device",
        "registerDevice",
    ),
    ("POST", "notifications/confirm-device"): (
        "confirm_device",
        "confirmDevice",
    ),
    ("DELETE", "notifications/register-device/{device_id}"): (
        "unregister_device",
        "unregisterDevice",
    ),
}


def build(schema: dict) -> dict:
    routes = {f"{r['method']} {r['path']}": r for r in schema["routes"]}
    missing = sorted(set(routes) - set(f"{m} {p}" for m, p in ROUTE_METHODS))
    extra = sorted(set(f"{m} {p}" for m, p in ROUTE_METHODS) - set(routes))
    if missing or extra:
        raise AssertionError(
            f"route manifest out of sync — unmapped: {missing or 'none'}; "
            f"stale: {extra or 'none'}"
        )

    entries = {
        f"{method} {path}": {"python": python, "ts": ts}
        for (method, path), (python, ts) in ROUTE_METHODS.items()
    }
    assert len(entries) == len(schema["routes"]), (
        f"manifest covers {len(entries)} routes, schema publishes "
        f"{len(schema['routes'])}"
    )
    for key, names in entries.items():
        assert names["python"], key
        assert names["ts"], key
    return {
        "generatedFrom": "bridge-api.schema.json",
        "routeCount": len(schema["routes"]),
        "routes": dict(sorted(entries.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="fail on drift")
    group.add_argument("--update", action="store_true", help="rewrite the manifest")
    args = parser.parse_args()

    manifest = build(json.loads(SCHEMA.read_text()))
    rendered = json.dumps(manifest, indent=2, sort_keys=True) + "\n"

    if args.update or not OUT.is_file():
        OUT.write_text(rendered, encoding="utf-8")
        print(f"generated {OUT.relative_to(HERE.parent)} ({len(manifest['routes'])} routes)")
        return 0
    if OUT.read_text(encoding="utf-8") == rendered:
        print(f"route manifest OK ({len(manifest['routes'])} routes)")
        return 0
    print(
        "route manifest DRIFT — run `python3 scripts/generate_route_manifest.py` "
        "and commit the output",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
