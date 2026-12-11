# Notification System

Health Assistant's unified notification platform is a multi-source, multi-recipient, multi-channel, role-aware system with real-time delivery. It is the single surface for every kind of notice the app produces — scheduled reminders, biomarker alerts, AI/HITL proposals, integration sync outcomes, clinical-event lifecycle, and admin broadcasts.

The system was unified in July 2026 (replacing the legacy single-table medication/exam reminder system). The legacy `alerts` module was removed; biomarker thresholds are now event-driven via `NotificationRule`s.

## Architecture — fan-out model

Canonical pattern (GitHub/Slack-style): separate **event** from **inbox state** from **channel delivery**.

```mermaid
flowchart TD
    E["emit(source, …)"] --> N["Notification<br/><i>1 immutable event row</i>"]
    N -- "resolve_targets() expands target specs → user_ids" --> R & D
    R["NotificationRecipient<br/>N rows, 1 per user (inbox state)"] --> P["Redis pub/sub + Celery push task<br/>per-user channel: user:{id}:notifications"]
    D["NotificationDelivery<br/>N rows per recipient × channel (channel log)"]
```

### Three tables (`backend/app/models/notification.py`)

| Table | Purpose | Key columns |
|---|---|---|
| `notifications` | Immutable event row (1 per emit) | `source`, `type`, `category`, `severity`, `title`, `body`, `payload`, `patient_id?`, `tenant_id?`, `trigger_id?`, `communication_id?`, `sender_user_id?`, `dedup_key?`, `dedup_expires_at?` |
| `notification_recipients` | Inbox state (N rows, 1 per resolved user) | `user_id`, `recipient_kind`, `recipient_ref`, `status` (`unread`/`read`/`dismissed`), `read_at`, `dismissed_at`. Indexed `(user_id, status)` |
| `notification_deliveries` | Per-channel delivery log (N rows per recipient) | `user_id`, `channel` (`IN_APP`/`PUSH`/`EMAIL`/`SMS` — note: only `IN_APP` and `PUSH` are wired today; `EMAIL`/`SMS` are reserved enum values for future channels), `status` (`pending`/`sent`/`delivered`/`failed`), `attempted_at`, `delivered_at`, `error`, `subscription_id?` |

Two supporting tables:
- `notification_triggers` — TIME/RECURRING schedule rules (medication reminders, exam reminders). Same as before.
- `notification_subscriptions` — Web Push (VAPID) credentials per user.
- `notification_rules` (separate file `notification_rule.py`) — replaces the old `alerts` table. Event-driven biomarker threshold rules evaluated on observation ingestion.

## Sources

| Source (`NotificationSource`) | What triggers it | Category | Hook |
|---|---|---|---|
| `SCHEDULED` | Medication / exam reminder (`NotificationTrigger` fires via Celery beat) | `reminder` | `NotificationManager.fire_notification` → `emit` |
| `RULE` | Biomarker threshold crossed on observation ingestion | `alert` | `notification_rule_service.evaluate_and_fire` ← `fhir_service.create_observation` |
| `AGENT` | HITL proposal created by the AI agent | `hitl` | `_notify_hitl_proposal` helper in `ai/tools/hitl_proposals.py` (called from all 6 propose tools) |
| `INTEGRATION` | Wearable/lab sync outcome (baseline) **+ provider-authored rich events** (threshold alerts, HITL prompts, daily summaries, etc.) | `integration` / `alert` / `hitl` / `agent` / `system` | `_notify_sync_outcome` (baseline) + `_emit_provider_notifications` (opt-in via the declared `notify` capability) — both called from `integration_sync_service.post_sync_notifications` after `run_sync` AND after webhook processing |
| `CLINICAL` | Clinical event created | `clinical_event` | `POST /clinical-events` → `emit` to the care team |
| `SYSTEM` | Admin broadcast (`POST /admin/notifications/broadcast`) **+ sign-in alerts** (`SECURITY_EVENT` when a login comes from a device/address the account has never used) | `system` / `security` | admin endpoint → `emit`; `services/auth/login_notifications.py` → `emit` after a successful sign-in |

## Integration-driven notifications (provider-opt-in)

Beyond the baseline "synced N records / sync failed" notification that fires for every integration, providers that declare the `notify` capability can emit rich, event-driven notifications by implementing SDK hooks on `BaseHealthProvider`. The pattern mirrors `chat-tools` / `get_tools` and `get_custom_actions` / `execute_custom_action` — declared capability, safe hook defaults, no per-domain code in any endpoint.

| Hook | Default | When called |
|---|---|---|
| manifest `capabilities: ["notify"]` | — | Feature gate: the registry answers `has_capability(domain, "notify")`; no provider method is probed. |
| `get_notification_types() → list[NotificationTypeSpec]` | `[]` | Static declaration — called by the platform to enumerate the integration's addressable notification kinds (surfaced via `GET /notifications/preferences` and rendered in the IntegrationDetail "Notifications" tab + the `/notifications/settings` hub). |
| `get_notifications(integration, *, observations, context) → list[NotificationSpec]` | `[]` | After every successful pull sync (`run_sync`) AND after every successful webhook that persists ≥1 observation. |
| `handle_notification_action(integration, action_id, payload) → ActionResult` | `NotImplementedError` | When a user clicks an action button of `type="post"` on one of the provider's notifications. Routed via `POST /integrations/{domain}/notification-action/{iid}/{action_id}`. |

The platform:
- Auto-injects `source_ref.integration_id` + `source_ref.provider` so the admin center can group/filter by integration.
- Defaults `targets` to the integration owner (USER); providers can override per-spec via `spec.targets([{kind, id}])` to reach a care team or tenant.
- Applies the **three-layer preference filter** at `emit()` time (see below).

Author specs with the fluent `NotificationSpec.builder(...)`:

```python
spec = (
    NotificationSpec.builder(
        title="Elevated heart rate detected",
        body="120 bpm observed (reference 60–100).",
        category="alert",      # any NotificationCategory value
        severity="warning",
    )
    .patient_id(integration.patient_id)
    .digest_key(f"dev_dummy:elevated_heart_rate:patient/{integration.patient_id}")
    .add_link_action("View trend", f"/patients/{pid}/biomarkers/8867-4")
    .add_post_action(
        "Acknowledge",
        endpoint=f"/integrations/{domain}/notification-action/{iid}/ack",
        style="ghost",
    )
    .display_block(kv_block("Reading", {"value": 120, "range": "60–100"}))
    .build()
)
```

Action button contract: `{id, label, type: link|post, url|endpoint, method, style: primary|danger|ghost|default}`. The frontend `NotificationDetailModal` renders both `payload.actions[]` and `payload.display_blocks[]` (kv/list/table/json/text/code).

### Digest collapsing (`digest_key`)

Set `digest_key` on any spec that may fire repeatedly inside a TTL window — most commonly a threshold alert that fires on every sync. The platform collapses repeated emissions with the same key into a single Notification row instead of flooding the inbox. Recommended format: `"{domain}:{type_id}:{scope}"` (e.g. `"dev_dummy:elevated_heart_rate:patient/{uuid}"`).

- The TTL defaults to 6 hours, clamped to `[60s, 7d]`, tunable via `settings.NOTIFICATION_DEFAULT_DIGEST_TTL_SECONDS`.
- On a digest hit, `emit()` returns the existing row as-is — **no new row, no re-fan-out, no re-push**. After `dedup_expires_at` passes, the next emit creates a fresh row (so a daily summary can be emitted once per day, not once ever).
- **Durable claim** (W2.0c): a live key is also held by one `notification_dedup_claims` row, claimed with `INSERT … ON CONFLICT DO UPDATE … WHERE expires_at <= now()`. The historical row-per-window TTL semantics stay, but two **concurrent** passes can no longer both insert — exactly one writer wins, and the loser resolves to the winner's notification (or emits nothing if it cannot read it yet).

**Worked reference**: `backend/app/extensions/builtin/dev_dummy/provider.py` declares the `notify` capability, declares **4 NotificationTypeSpecs** (alert/warning, hitl/warning, system/info, agent/critical), tags every emitted spec with the matching `type_id`, tags the elevated-HR spec with `digest_key="dev_dummy:elevated_heart_rate:patient/{uuid}"` so consecutive syncs collapse, and implements `handle_notification_action` for the Acknowledge / Dismiss buttons. Read it as a copy-paste recipe for the full type-declaration + runtime-link + digest + action-handler round-trip.

### Missed-dose escalation, weekly digest and quiet hours (W2.0c)

- **Escalation.** A recurring `MEDICATION_REMINDER` trigger that fired for a scheduled occurrence with no dose event after **60 minutes** emits one escalation to the patient's own account. The scheduled occurrence is recomputed from the trigger's wall clock (`config.at` + days + resolved zone), so a late fire stamp neither moves the deadline nor the key. The dedupe key is `medication:<medication_id>:<YYYYMMDDTHHMMSSZ>` (<= 64 chars, `notifications.dedup_key` width). A synced `snoozed_until` restarts the window; a taken or skipped row answers the dose (matched on `scheduled_at` **or** the action timestamps, so a row recorded late still counts). **PRN** (`as_needed`) is stored beside the FHIR `repeat` block, creates **no trigger**, and never escalates. The **prescription window** bounds every occurrence: a trigger is not created for a non-ACTIVE medication or one whose `end_date` is already past, the window is stored on the trigger config, and both the fire loop and the escalation pass skip any occurrence outside `[start_date, end_date]`; editing `status`, `start_date` or `end_date` resyncs the triggers immediately.
- **Weekly digest.** `app.workers.tasks.run_weekly_digest` runs Sundays 09:00 UTC. It is **opt-in, default off**: only a user whose settings contain `notifications.kinds.DIGEST = true` gets one, and the kind (`digest:weekly`, label "Weekly health summary") is separate from `source:SCHEDULED`, so muting the digest never mutates medication reminders (or the reverse). One digest per linked patient per ISO week (`digest:<patient_id>:YYYY-Www`), carrying **counts only** — new results, out-of-range items, upcoming doses/appointments, expiring grants. The notification type is the dedicated `DIGEST` (the app maps it to its own channel, not security). Title/body/payload are non-identifying because the push task copies them verbatim; the detail stays in the app. Email is separately opt-in (`notifications.channels.EMAIL`, default off) and notice-only.
- **Quiet hours.** `users.settings["notifications.quiet_hours"] = {"start": "22:00", "end": "07:00", "timezone": "Europe/Athens", "allow": ["source:SCHEDULED"]}`. Off by default; malformed or `start == end` means off. Inside the window PUSH and EMAIL are dropped, the **in-app record always exists**, and the suppression is audited (`notification.quiet_hours.suppressed`, with the kind). `SYSTEM`/`CLINICAL` alerts are **never** suppressed; `allow` is the per-kind override (H37).
- **Kill-switch.** `NOTIFICATION_ESCALATION_ENABLED` / `NOTIFICATION_DIGEST_ENABLED` (default `true`) make their scheduled pass a no-op when false — the second, independent gate next to the app flag.
- **PHI-free logs.** The emission path logs the notification type, id and recipient count only — never the title, body, payload or exception text (which may name a medication or carry a clinical value) — on both the no-recipient and failure paths.

### Three-layer preference filter

A notification fires only if it passes **all three** layers. All enforced server-side at `emit()` / `_emit_provider_notifications` time:

| Layer | Granularity | Example toggle | Storage |
|---|---|---|---|
| **Per-source** | Global (all integrations + the platform) | "Mute all INTEGRATION notifications" | `notifications.sources.INTEGRATION = false` (USER > TENANT > SYSTEM) |
| **Per-channel** | Global (every source on this channel) | "No PUSH, only IN_APP" | `notifications.channels.PUSH = false` (USER > TENANT > SYSTEM) |
| **Per-integration-instance-type** | Specific (one kind from one integration instance) | "Mute dev_dummy instance A's daily summaries" | `notifications.integration.{integration_id}.{type_id} = false` (USER only) |

**Per-integration-instance-type** is the only provider-specific layer. It activates only when a provider declares `NotificationTypeSpec`s AND tags runtime `NotificationSpec`s with the matching `type_id`. Specs without a `type_id` always pass through. Prefs are keyed by `(integration_id, type_id)` — **per instance**, not per provider domain, so two integrations of the same provider can be muted independently.

### The unified kind model (single source of truth)

All three layers are exposed through one abstraction — the **notification kind** — owned by `backend/app/services/notifications/notification_kind_registry.py`. Every kind carries `kind_id` / `label` / `manage_url` / `mutable` / `default_enabled`:

- `source:{SOURCE}` — the 6 per-source toggles.
- `digest:weekly` — the weekly digest, a dedicated preference default **off** (stored as `notifications.kinds.DIGEST` in user settings).
- `channel:{CHANNEL}` — the per-channel toggles (EMAIL is `mutable=false` until SMTP lands).
- `integration:{integration_id}:{type_id}` — one per declared type per enabled integration instance.

`emit()` stamps the resolved kind into `payload.preferences` automatically (best-effort, non-blocking) so the frontend can render an inline "Turn off this kind" button + "Notification settings" link on each notification without deriving semantics itself.

**Immutable kinds** (safety-critical): the `SYSTEM_ERROR` and `SECURITY_EVENT`
types, and `severity=critical` for `SYSTEM`/`CLINICAL` sources. The mute
button is hidden; the manage link remains. For a type-level immutable kind
`emit` also **ignores the source-level mute** — muting the whole `SYSTEM`
source cannot blind a user to a failure or a new-device sign-in — while
channel preferences (e.g. push off) still apply.

**Sign-in alerts** (`SECURITY_EVENT`, category `security`, severity
`warning`): a successful sign-in — password, MFA completion or SSO — whose
`(ip, user agent)` matches **no live `auth_sessions` family** of the account
emits one event to that user (in-app + push, never email) carrying the
device label, the address and the method; a per-device 24-hour dedup key
stops a crash-looping client from flooding the inbox. "Known device" is the
authoritative family record, so a family stored before migration
`0019_session_metadata` (NULL device facts) counts as unknown — re-alerting
beats missing a compromise.

**App revocation signals** (`SECURITY_EVENT`, category `security`, severity
`warning`): the patient's **owner** — joined on `(UserModel.id,
UserModel.tenant_id)` so a cross-tenant `Patient.user_id` resolves to nobody —
receives one fixed, PHI-free event when an integration is disabled/deleted, a
grant is revoked, or a grant expires. Body is always `Access to your record
changed`. The payload contract is intent-explicit and event-class specific:

| Event class | `subject` | `purge` | id field | dedupe key |
|---|---|---|---|---|
| Integration disabled/deleted | `connection` | `true` | `connection_id` | `access_revoked:connection:<id>` |
| Grant revoked/expired | `grant` | `false` | `grant_id` | `access_revoked:grant:<id>` |

A grant-scoped event **never** carries `connection_id`: a share for someone
else changing must not make the owner's own app wipe itself. The companion
destroys local state only when `purge == true` **and** a signed probe of the
named connection is answered with the typed `integration_revoked` refusal
(HTTP 404 for a deleted instance, 403 for a disabled one). A plain `401
Unauthorized` is **non-destructive**: HMAC/timestamp/replay failures mean the
probe itself was rejected, not that the connection was revoked. The app keeps
the credential and shows a visible reconnect instead. An emission with neither
id is rejected, because the dedupe key would otherwise collapse two different
revocations.

**Retiring the device registration.** Deleting an integration clears the
device's `integration_id` (migration `0042`, `ON DELETE SET NULL`) so the
`access_revoked` notice can still reach the phone. The target is not left live
for the 365-day retention window: the delete passes the bound target ids on
the notice's server-only `source_ref`, deactivates the rows with the delete,
and the push worker still delivers the one notice to those ids. Retirement is
skipped when the row has meanwhile re-bound to a new integration (a reconnect),
so a live connection keeps its target.

**Operational note — multi-replica disable.** `integration_registry.unload`
is in-process. Disabling a connector evicts it from the replica that served
the admin call and reloads that replica's registry; another uvicorn worker
keeps answering that domain until it reloads (a restart, or its own next
`initialize`). The typed `integration_revoked` refusal is still authoritative
where the provider is absent, but a stale replica can serve the connector
briefly. A per-request `is_domain_disabled` check on the machine surfaces is
the follow-up if that window is unacceptable.

**Unified endpoints** (`backend/app/api/v1/endpoints/notifications.py`):
- `GET /notifications/preferences[?integration_id=X]` — all addressable kinds + their current `enabled` state. Optional `integration_id` scopes to one instance (the per-instance tab).
- `PUT /notifications/preferences/{kind_id}` — enable/disable any kind. Routes the write to the right store (tiered settings or per-instance JSONB). 404 unknown kind; 400 on disabling an immutable kind.

These replace the former `GET /integrations/notification-types` + `PUT /integrations/{domain}/notification-types/{type_id}` endpoints (removed).

**UI surfaces**:
1. Each notification (modal + bell) carries an inline "Turn off this kind" button + "Notification settings" link — driven by `payload.preferences`.
2. `/notifications/settings` (a Settings tab in the Notification Center) — the single preferences hub: master toggle, push setup, every source/channel kind, and every integration instance's types grouped per-instance with deep-links to `/settings/integrations/:id?tab=notifications`.
3. Each `IntegrationDetail` page's "Notifications" tab — reads `/notifications/preferences?integration_id=...` (scoped view of the same data); see [notifications](dev/sdk/authoring-and-configuration.md#notifications-event-driven-rich-actionable)).

## The unified emit API (`notification_service.emit`)

**Single entry point every source calls.** Lives in `backend/app/services/notifications/notification_service.py`.

```python
from app.services.notifications.notification_service import emit
from app.models.enums import (
    NotificationSource, NotificationType, NotificationCategory,
    NotificationSeverity, RecipientKind, NotificationChannel,
)

await emit(
    source=NotificationSource.CLINICAL,
    type=NotificationType.CLINICAL_EVENT,
    category=NotificationCategory.CLINICAL_EVENT,
    severity=NotificationSeverity.INFO,
    title="New clinical event",
    body="Dr. Smith created 'Pregnancy' for Jane Doe",
    patient_id=patient_uuid,
    tenant_id=tenant_uuid,
    targets=[
        {"kind": RecipientKind.PATIENT.value, "id": str(patient_uuid)},
        # and/or DOCTOR / USER / TENANT / SYSTEM
    ],
    payload={"actions": [...]},        # optional
    channels=(NotificationChannel.IN_APP, NotificationChannel.PUSH),  # default
    sender_user_id=current_user.user_id,
    link_communication=True,           # write a FHIR Communication for clinical sources
    dedup_key=None,                    # optional — collapse repeated emissions inside the TTL window
    dedup_ttl_seconds=None,            # optional — overrides the default 6h (clamped [60s, 7d])
)
```

`emit` does:
0. **(If `dedup_key` is set)** Looks up an existing `Notification` with the same `(tenant_id, dedup_key)` whose `dedup_expires_at` is in the future. On hit, returns the existing row as-is — **no new row, no fan-out, no push**. The TTL defaults to 6h (`settings.NOTIFICATION_DEFAULT_DIGEST_TTL_SECONDS`), clamped to `[60s, 7d]`.
1. Creates one immutable `Notification` row (with `dedup_key` + `dedup_expires_at` populated when set).
2. Calls `resolve_targets()` to expand target specs into concrete `user_id`s.
3. Fans out one `NotificationRecipient` (inbox state) per user.
4. Creates `NotificationDelivery` rows for each channel (skips PUSH if the user has no active subscription).
5. Optionally writes a linked FHIR `Communication` resource (clinical sources only: `RULE`/`CLINICAL`/`AGENT` with a `patient_id`).
6. Publishes a real-time message to each recipient's Redis channel (`user:{id}:notifications`).
7. Enqueues a Celery `deliver_notification` task for non-IN_APP channels.

Session handling: by default opens its own `AsyncSessionLocal()`. The Celery beat task injects its worker-scoped `NullPool` session via `session=` to avoid the asyncpg loop-affinity crash.

## Target resolution (`notification_targets.py`)

A target spec is a dict `{"kind": "...", "id": "<uuid>"}`. Resolution rules:

| Kind | Resolves to |
|---|---|
| `USER <id>` | That user only |
| `PATIENT <id>` | The patient's linked `user_id` **plus** every doctor who has examined them (via `examination_doctors`) |
| `DOCTOR <id>` | The doctor's linked `user_id` |
| `TENANT <id>` | Every user in that tenant |
| `SYSTEM` | Every `SYSTEM_ADMIN` user (cross-tenant broadcast) |

Tenant-scoped: a PATIENT/DOCTOR id from another tenant resolves to nothing. Unlinked records (`user_id IS NULL`) are silently dropped.

## Real-time delivery (`/ws/notifications`)

Per-user WebSocket at `GET /api/v1/ws/notifications` (auth via `["bearer", <jwt>]` Sec-WebSocket-Protocol subprotocol — the token stays out of URL logs).

- Subscribes to Redis channel `user:{user_id}:notifications`.
- Server-side keepalive ping every 30s.
- Bounded Redis poll (`timeout=1.0`) with explicit event-loop yields.
- Connection hygiene mirrors `/ws/tasks`: errors logged before `close(1011)`, token rejected before `accept` with `close(1008)`.

Frontend: `useNotificationStream` hook (mounted by `NotificationBell`) opens the socket, auto-reconnects with 5s backoff, and falls back to a 30s unread-count poll if the socket can't open.

## Push delivery (Web Push / VAPID)

IN_APP deliveries are marked `DELIVERED` at emit time. The Celery `deliver_notification` task handles the rest:

1. Selects pending PUSH deliveries for the notification.
2. For each, looks up the user's active `NotificationSubscription`s.
3. Calls `send_web_push(sub_data, payload)` (uses `pywebpush`).
4. On success → marks `DELIVERED`.
5. On `SubscriptionExpired` (HTTP 410/404) → marks the subscription `is_active=False` (dead-endpoint self-pruning per RFC 8030).
6. On transient failure → marks `FAILED` with the error message.

### VAPID setup

Required in production; optional in dev (silently skipped when missing). Generate keys:

```bash
npx web-push generate-vapid-keys
# or: python scripts/setup_env.py   (interactive wizard)
```

Add to `.env`:

```env
VAPID_PUBLIC_KEY=...
VAPID_PRIVATE_KEY=...
VAPID_ADMIN_EMAIL=you@example.com   # becomes the VAPID JWT `sub` claim — push services use it to contact you
```

The browser subscribes against `GET /notifications/vapid-public-key`, registers via `POST /notifications/subscribe` (body = `SubscribeRequest` Pydantic schema with `subscription`/`device_id`/`user_agent` — the **whole request body** is parsed, not just a bare dict).

### Subscribe request shape

```json
{
  "subscription": {
    "endpoint": "https://updates.push.services.mozilla.com/wpush/v2/...",
    "keys": { "p256dh": "...", "auth": "..." }
  },
  "device_id": "optional-uuid",
  "user_agent": "Mozilla/5.0 ..."
}
```

The Pydantic schema (`SubscribeRequest`) is required — older code accepted a bare `dict` body with query-param metadata, which silently stored the wrapped envelope as `subscription_data` and broke every push attempt.

## Admin center

Accessible via the **Notification Center → Admin tab** (visible to `ADMIN`/`MANAGER`/`SYSTEM_ADMIN` only). Provides:

- **Stat cards**: total notifications, unique recipients, sources, delivered push count.
- **Broadcast composer**: `ADMIN` broadcast tenant-wide; `SYSTEM_ADMIN` can broadcast system-wide (all tenants) or target a specific tenant. (`MANAGER` is **not** permitted to broadcast — the `/admin/notifications/broadcast` endpoint allows `ADMIN` + `SYSTEM_ADMIN` only.) Calls `POST /admin/notifications/broadcast`.
- **System / tenant feed**: clickable list of every notification. Clicking an item opens a modal showing:
  - Sender (email resolved from `sender_user_id`)
  - Per-recipient inbox status (`unread`/`read`/`dismissed`)
  - Per-channel delivery state with colored status pills (`PUSH`/`IN_APP` + `DELIVERED`/`PENDING`/`FAILED` + error tooltip)

Stats endpoint **serializes enum values via `.value`** (e.g. `"DELIVERED"`, `"PUSH"`), not via `str(enum_member)` which includes the class prefix. If you see prefixed keys like `"NotificationStatus.DELIVERED"` in the response, the frontend's matching breaks and "Delivered (push)" shows 0.

## Biomarker rules engine (`notification_rule_service`)

Replaces the dead `AlertModel`/`get_alert_history` APIs. Event-driven, not polled.

- A `NotificationRule` defines: `biomarker_id`, `operator` (`>`/`<`/`>=`/etc.) + `value` (or "out of normal range"), `severity`, `cooldown_minutes`, multi-recipient `targets`, optional title/body template.
- **Seeded default (W2.0.6):** a patient with a linked owner gets exactly one wildcard `OUT_OF_NORMAL_RANGE` rule — `biomarker_id` null (applies to every biomarker with a reference range), targets the owner (`USER`), cooldown `0`, enabled — seeded lazily the first time an observation is evaluated. Disabling it is the supported opt-out; deleting it is not permanent (the next ingest re-seeds it). The partial unique index `uq_notification_rule_default_out_of_range` makes the seed idempotent under a concurrent first ingest.
- `evaluate_and_fire(observation, ...)` is called from `fhir_service.create_observation` on every new observation; it ensures the default rule first, then evaluates every enabled rule (wildcard or biomarker-scoped).
- Cooldown enforced: a rule won't re-fire for the same biomarker+patient within `cooldown_minutes`.
- `POST /notification-rules/{id}/test` forces a fire for testing.

UI: `NotificationRules` component (searchable biomarker picker with normal-range display, condition builder, multi-recipient picker). Wired as the "Biomarker Rules" tab in the Notification Center.

## Endpoints

### Inbox (per-user, no patient context required)

| Method | Path | Notes |
|---|---|---|
| `GET` | `/notifications/inbox` | Personal inbox. Filters: `status`, `category`, `source`, `patient_id`, `limit`, `offset`. |
| `GET` | `/notifications/unread-count` | Bell badge count. |
| `PATCH` | `/notifications/{recipient_id}/read` | Mark one inbox row read. |
| `PATCH` | `/notifications/{recipient_id}/dismiss` | Dismiss one inbox row. |
| `POST` | `/notifications/read-all` | Mark every unread row read for the caller. |

### Admin / tenant-wide (role-gated to `ADMIN`/`MANAGER`/`SYSTEM_ADMIN`)

| Method | Path | Notes |
|---|---|---|
| `GET` | `/notifications/admin` | Tenant-wide feed (`SYSTEM_ADMIN` cross-tenant; pass `tenant_id` to target another). |
| `GET` | `/notifications/admin/stats` | Counts by source/category/channel-delivery-status + unique recipient total. |
| `GET` | `/notifications/admin/{notification_id}/delivery` | Per-recipient delivery breakdown for one notification (sender email, inbox status, per-channel status + error). Used by the admin center's click-to-detail modal. |
| `POST` | `/admin/notifications/broadcast` | `ADMIN` tenant-scoped; `SYSTEM_ADMIN` can `scope=system` (all tenants) or target a specific `tenant_id`. **`MANAGER` is not permitted** (endpoint allows `ADMIN` + `SYSTEM_ADMIN` only). Query params: `title`, `body`, `severity`, `scope`, `tenant_id`. |

### Triggers (scheduled reminders — retained, simplified)

Medication reminders are derived from the prescription's stored FHIR timing
(`repeat.period` / `periodUnit` / `dayOfWeek`), not from `timeOfDay` alone: a
`1 per N days` or `1 per week` prescription fires at that interval, an explicit
`dayOfWeek` list is the schedule, and a cadence the scheduler cannot express
(`2 per week` without days, hourly/monthly periods) creates **no** reminder.
PRN (`as_needed`) medications never get a reminder trigger.

| Method | Path | Notes |
|---|---|---|
| `POST` | `/notifications/triggers` | Create TIME/RECURRING trigger. Optional `patient_id` (access-checked). |
| `GET` | `/notifications/triggers` | List triggers. `patient_id` optional — without it, lists tenant-wide (used by the global Notification Center "Reminders" tab). |
| `DELETE` | `/notifications/triggers/{id}` | Tenant-scoped (cross-tenant = no-op). |
| `POST` | `/notifications/triggers/{id}/test` | Fire immediately (skips schedule). |

`TriggerType.EVENT` and the legacy `biomarker_update` event hook were **removed** — use the biomarker rules engine instead.

#### Channel ownership (medication reminders)

A patient is **app-bound** when a confirmed push endpoint is registered
through a bridge integration **bound to that patient**, still fresh, and the
app reports that it schedules reminders: a `mobile_push_targets` row with
`integration_id` set, `is_active = true`, no pending `challenge_id`,
`reminders_enabled = true`, and `last_seen_at` within
`NOTIFICATION_APP_BOUND_FRESHNESS_DAYS`; the joined `user_integrations` row
must be `ACTIVE` and its `patient_id` must equal the patient. Matching only
the user would over-suppress when one account owns two patients. The app
sends `reminders_enabled` on every `POST /notifications/register-device`
(heartbeat); absent means `false`, so an older app keeps server reminders.
The same registration is the app's heartbeat: re-registering an
**already-confirmed** device with the same device id and the same
`endpoint_url` refreshes `last_seen_at` / `reminders_enabled` / `timezone` and
answers `200 {confirmed: true}` without a new challenge; a changed endpoint
URL or a pending target is still challenged. It also accepts an optional
**`timezone`** (IANA name, validated against the tz database; unknown →
`400 validation`) stored on the target.
Occurrence and escalation resolution reads that device zone first for a
patient with a confirmed, patient-bound target, then falls back to the user →
tenant → UTC chain; this keeps the server's 09:00 occurrence (and the
60-minute grace measured from it) identical to the device's local schedule.
For an app-bound patient the companion app owns medication reminders: the
scheduled trigger still fires and advances its schedule, but the server
skips the `MEDICATION_REMINDER` fan-out and writes one PHI-free
`audit_events` row (`action = notification.suppress_medication_reminder`,
kind + patient id + reason code only). Result, security and system
notification kinds are never suppressed. Suppression is opt-in per emitter:
`emit(..., app_bound_suppressible=True)` is passed only by the scheduled
medication-reminder path. Every other emitter (the missed-dose escalation,
future signals) inherits the safe default of emitting. If the ownership
check itself fails, the fence fails open: the exception class is logged (no
exception text) and the notification is emitted. Because ownership is
re-read on every pass, signing the app out, turning its reminders off,
deactivating its endpoint, or letting it age past the window restores server
reminders on the next pass. The operator flag
`NOTIFICATION_SUPPRESS_APP_BOUND_MEDICATION_REMINDERS` (default `true`)
disables the rule.

**Accepted risk:** before the freshness window expires, an uninstalled app
can still suppress the patient's server reminders; the window bounds that
exposure. The dispatch failure path deactivates a target that has not
checked in inside the window.

The operator knobs are documented in `.env.example`; the web/PWA path is
unaffected when no app is bound.

### Biomarker rules

| Method | Path | Notes |
|---|---|---|
| `GET` | `/notification-rules` | List (filter by `biomarker_id`/`patient_id`/`enabled`). |
| `POST` | `/notification-rules` | Create (`NotificationRuleCreate`). |
| `PUT` | `/notification-rules/{id}` | Update (`NotificationRuleUpdate`). |
| `DELETE` | `/notification-rules/{id}` | Delete. |
| `POST` | `/notification-rules/{id}/test` | Force-fire for testing. |

### Push subscription & VAPID

| Method | Path | Notes |
|---|---|---|
| `GET` | `/notifications/vapid-public-key` | Returns the public key (no auth). |
| `POST` | `/notifications/subscribe` | Register a Web Push subscription. Body = `SubscribeRequest` (`subscription` + optional `device_id`/`user_agent`). |

The legacy `/notifications/{id}/delivered` PATCH endpoint is **removed** — delivery status is now tracked server-side by the push worker (no SW callback needed).

## Real-time WebSocket

| Method | Path | Notes |
|---|---|---|
| `GET` (WS) | `/ws/notifications` | Per-user live stream. Auth via `["bearer", <jwt>]` subprotocol. Falls back to 30s unread-count poll client-side if the socket can't open. |

## Auth & tenant isolation

All `/notifications/*` endpoints require authentication (Bearer JWT) and are **tenant-scoped** via `current_user.tenant_id`. Cross-tenant calls return `404` (no leak that the row exists elsewhere). Patient-scoped routes additionally call `check_patient_access` so a `USER`-role caller can only touch patients assigned to them; `ADMIN`/`MANAGER` see any patient in their tenant.

At the service layer, inbox + admin helpers take `tenant_id` as a parameter and constrain every SELECT/UPDATE with it. Mark-status methods return `rowcount > 0` so the endpoint can distinguish a successful update from a no-op cross-tenant call (which surfaces as `404`).

`SYSTEM_ADMIN` bypasses tenant scoping on admin/stats/delivery-detail routes (cross-tenant visibility).

## Delivery states

| State | Meaning |
|---|---|
| `pending` | Delivery row created; worker hasn't attempted yet. |
| `sent` | Handed off to the channel (reserved for future use; not currently set). |
| `delivered` | Channel accepted the message (IN_APP at emit time; PUSH after Mozilla/Google/Firebase returns 2xx). |
| `failed` | Attempt failed (e.g. `no active push subscription`, `all push attempts failed`, malformed payload). |

Recipient inbox state is independent: `unread` → `read` (user clicked it) or `dismissed` (user dismissed it).

## Configuration checklist (operators)

1. **VAPID keys** — generate via `scripts/setup_env.py` or `npx web-push generate-vapid-keys`; set in `.env` (`VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_ADMIN_EMAIL`). Required in production; the app refuses to boot without them when `HA_APP_ENV != "development"`.
2. **Celery worker + beat running** — `deliver_notification` (push) and `check_notification_triggers` (scheduled) are Celery tasks. If the worker isn't running, push deliveries queue in Redis forever and scheduled triggers never fire. Use `scripts/run-dev.sh` (honcho) in dev; separate Compose services in prod.
3. **Redis reachable** — needed for the WebSocket fan-out AND the Celery broker. If down, the WS endpoint can't subscribe and emits can't enqueue delivery tasks.
4. **Browser permissions** — the user must grant notification permission in their browser. The first subscription attempt prompts; subsequent attempts use the saved choice (URL bar → Permissions → Notifications → Allow).
5. **`NOTIFICATION_DEFAULT_DIGEST_TTL_SECONDS`** (optional, default `21600` = 6h) — the TTL window for `emit(dedup_key=...)` collapsing. Tune longer for low-urgency summaries (daily digests) or shorter for fast-moving alerts. Clamped to `[60s, 7d]` regardless.
6. **`NOTIFICATION_SUPPRESS_APP_BOUND_MEDICATION_REMINDERS`** (optional, default `true`) — server-side medication reminders are suppressed for a patient whose companion app has a confirmed push endpoint registered through a bridge integration bound to that patient. Set `false` to keep server reminders for app-bound patients too.
7. **`NOTIFICATION_APP_BOUND_FRESHNESS_DAYS`** (optional, default `7`, range `1–90`) — how recently a mobile push endpoint must have checked in (`last_seen_at`) to keep owning the patient's medication reminders. An older target stops suppressing server reminders and is deactivated on its next failed dispatch.

## Debugging

| Symptom | Look at |
|---|---|
| Bell badge empty but row exists | `notification_recipients` for the user — is there a row? Was it auto-resolved to the right `user_id`? |
| Push never arrives | Check `notification_deliveries` row: was a `PUSH` row created? If missing → user has no active `notification_subscriptions` row. If `failed` → `error` field tells you why (`no active push subscription`, `all push attempts failed`, etc.). |
| Push marked DELIVERED but browser silent | Mozilla/Google accepted the push but the SW didn't display it. Check `about:debugging` → Service Workers; check OS-level Do-Not-Disturb; check `Notification.permission === 'granted'`; test `new Notification('x')` from the console. |
| Admin "Delivered (push)" shows 0 despite deliveries | Backend must serialize enum keys via `.value` (e.g. `"DELIVERED"`), not `str(enum)` (which yields `"NotificationStatus.DELIVERED"` and breaks the frontend's status match). |
| Recipients counter inflates per notification | That's by design — `notification_recipients` rows are cumulative inbox entries. Display **`unique_recipients`** (`COUNT(DISTINCT user_id)`) for "how many users", not `recipients` (total inbox rows). |
| WebSocket "can't establish connection" in Firefox | Often a React StrictMode dev artifact — the cleanup aborts the in-flight WS handshake before the remount's socket opens. The second connection succeeds. Production (no StrictMode double-mount) doesn't have this. |
| Trigger fires but no notification appears | Check the worker log for `deliver_notification` errors; verify the trigger's `tenant_id` and the resolved targets — PATIENT specs with no linked `user_id` resolve to nobody. For a `MEDICATION_REMINDER`, check whether the patient is app-bound: `mobile_push_targets` has an active, confirmed row with `integration_id`, so the device owns the reminder (see Channel ownership above). |
