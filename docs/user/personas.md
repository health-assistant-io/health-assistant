# Personas & Scoped Behavior Presets

Personas are versioned behavior presets layered over the code-owned health base
prompt. A persona can narrow the tools you already have, choose a reply language,
and localize its name/description/language notes — it can never grant a tool,
change safety/citation rules, or override PHI approval gates.

## Where they live

- **Your personas** — `Settings → Personas` (`/settings/personas`). A user owns
  their own rows; published tenant/system rows are visible read-only and can be
  duplicated and selected as your default.
- **Tenant administration** — `/admin/tenant/personas` for tenant admins.
- **System administration** — `/admin/system/personas` for system admins.

Settings and admin surfaces use the focused settings navigation (one menu at a
time, with a history-aware **Back to app**); the primary application sidebar is
not rendered there.

## Cards and filters

The list is a card grid over `PersonaCardGrid` showing avatar/icon, name,
description, scope, status, tags and the default/locked markers. Search matches
name, description, reply language and tags; scope/status filters use the shared
combobox and tags are filter chips. Long lists page with a result count.

Actions respect scope and ownership:

- **Edit/View** — opens the full-page editor.
- **Duplicate** — calls the scoped duplicate endpoint; admin drafts without a
  published version are not duplicated, and hidden/archived rows never are.
- **Make default / Lock / Unlock** — set the effective default chain (user →
  tenant → system); a locked default is shown as managed by your organization.
- **Publish / Archive / Delete** — admin lifecycle actions. Delete is only
  offered for owned user rows or admin rows that can actually be deleted;
  destructive actions require typing the persona name.
- **Version history** — opens the editor history section.

## Editor

The editor is one focused persona page inside the settings shell (no internal
multi-tab workspace), keeping the **Persona** terminology: a persona is a
behavior preset, never a model.

- **Identity block:** avatar upload tile with icon/initials/accent fallback,
  large editable name (≤ 40), immutable read-only key/ID subtitle on edit (the
  key is auto-generated on create), description (≤ 120) with a live character
  counter and Source / Custom / Reset-to-source indicator, inline tag chips
  (up to 8, label ≤ 32, optional icon/logo), contract icon palette, accent,
  reply language and language notes (≤ 500). The description provenance
  indicator uses the server-provided inherited source description (seed or
  duplicate source): `Source` when unchanged, `Custom` when edited, and
  `Reset to source` when that source exists; a hand-authored persona has no
  source and shows `Custom` (including an empty description) without a reset
  action. Avatar upload supports file
  picker, drag/drop, paste and a square crop/zoom dialog with progress and
  typed errors (PNG/JPEG/WebP, 5 MiB raw cap; server re-encodes/strips metadata
  and stores a content-addressed per-tenant asset + thumbnail; ≤ 512 px /
  ≤ 96 KiB). Tag logos use the same upload path at ≤ 128 px / ≤ 32 KiB.
  Removing clears the asset references; list/bootstrap render thumbnail URLs
  and detail/editor the full URL through the authenticated
  `/api/v1/personas/media/{asset_id}` and `/thumb` routes (immutable cache
  headers, no remote URLs). GET authorization is per asset: the uploader and
  callers who can see a referencing persona may read it (own private persona,
  published tenant persona or admin-visible tenant draft, published global
  system persona or system-admin draft); peer users cannot read another
  user's private persona media, and unreferenced foreign asset ids answer 404.
  Data URLs remain the portable/import/export and offline fallback. Only an
  explicitly unavailable/disabled upload endpoint (`404`/`405`/`501`, network
  failure, or `503` with `media_upload_disabled`/`media_disabled`/
  `media_storage_unavailable`) falls back to the client data-URL encode path;
  validation, auth, rate-limit and other server errors surface as typed
  errors. The `ai.personas_media_upload_enabled` and `ai.personas_media_enabled`
  flags are `system_settings` DB keys (`ai.personas_media_upload_enabled`
  disables new uploads while existing refs remain readable; `ai.personas_media_enabled`
  disables persona media end-to-end); they are not environment variables or
  tiered `/settings/system` keys and are changed by operator/admin DB
  maintenance. Contract `{asset_id, url}` avatar refs and tag `asset_id`/`url`
  travel through create/update/draft/publish/duplicate/restore/list/detail.
  Duplicating a published system persona into a user/tenant scope re-homes its
  media rows/blobs into the destination tenant (deduped by sha + kind), so the
  copy stays tenant-isolated while the original system media remains global.
  Unsaved/failed uploads are reclaimed by a daily reference-aware orphan sweep
  after a 24 h TTL.
- **Context row:** read-only model/runtime information — "Uses your configured
  chat model / task assignment" with a link to AI settings (personas never
  choose an LLM; providers, models and task assignments live in AI settings) —
  plus scope/access/default/lock/status badges and permitted quick actions in
  the page header.
- **Prompt:** prominent instructions editor using the restricted
  `{{variable}}` allowlist with a synthetic preview (patient data is never used
  in previews), a clear **Unsaved changes** state, and a **View changes** link
  that opens the `TextDiffView` between the unsaved draft and the current
  published version (version-history compare remains separate).
- **Compact summary rows:** Languages & locales, Tools, Tool rules and
  Generation present a current-value summary with `+N` overflow and trailing
  chevron, expand inline with `aria-expanded` and Enter/Space keyboard support,
  and are deep-linkable via stable `#persona-section-<key>` hashes (the target
  row opens and scrolls into view on load, hash change and toggle). Version
  history has a stable `#persona-section-history` id in addition to the list's
  `?history=1` deep link. The Tools matrix can only narrow
  existing tools; always-on and managed rows are shown but not editable.
  Localized metadata keeps the locale dropdown with provenance/status badges,
  inline fields (name ≤ 40, description ≤ 120, notes ≤ 500), add/remove locale
  and the **source language** selector (`default_locale`); admin drafts expose
  the server-controlled locale review transition and clients never set review
  fields. When the default-off `ai.personas_localize_enabled` flag is on **and**
  the `persona_localize` task has a PHI-approved assignment, a **Generate from
  &lt;source language&gt;** action opens an accessible target-language multi-select
  (max 5, source excluded, active locale preselected, existing non-empty rows
  require overwrite confirmation and explicit provider consent; a separate
  attestation checkbox covers PHI). It calls the stateless endpoint once per
  target locale, shows per-locale progress/errors/retry (localized typed
  errors), and populates only unsaved draft rows tagged `source: "machine"` +
  **AI-generated — review**. The source row is untouched, nothing auto-saves or
  auto-publishes, and the save payload preserves `source: "machine"`. The
  action is disabled with a localized explanation when the flag is off or the
  task is unassigned. Publishing is never hard-blocked by unreviewed machine
  rows, but the publish dialog shows a warning and requires an explicit
  acknowledgement checkbox. Generation is metadata-only (`name`, `description`,
  `language_notes` — never prompts, policies, skills or tags); health runs the
  save-policy PHI scan/attestation on the source before any provider call and
  scans generated output, rejecting offending output with typed 422 codes;
  `persona.localize` audit rows and `ai_call_logs` carry no raw source/generated
  text. Rollback is disabling the flag or unassigning the task.
- **Preview JSON:** a collapsed row with Show/Hide and Copy (with a live copy
  announcement) showing the contract-only persona-pack payload for the current
  draft (no secrets or internal fields), validated against the persona
  contract in tests. Identity, prompt, tags, tool rules and locale variants
  follow the live draft; `variables_schema` is projected from the draft prompt
  with the backend allowlist extractor and intersected with the health variable
  allowlist, so non-allowlisted tokens such as `{{patient.name}}` are omitted
  (and rejected on save); `content_hash` is computed with the backend canonical
  algorithm, and the create key matches backend `slugify_key` (including
  non-ASCII names). Server-owned fields the editor cannot author (`status`,
  `created_by`, `generation`, `skill_defaults`, `template_engine`, locale
  provenance/review and timestamps) reflect the current saved draft/version.
- **Sticky footer:** **Save & Create** on create, **Save** / **Save changes** on
  edit, **Publish** for admin draft flows; the primary action is disabled with a
  visible explanation while invalid, submitting or in conflict; Ctrl/Cmd+S,
  reset/discard confirmation, saved/error/retry/conflict feedback and existing
  dirty guards stay intact.
- **Draft/publish (admin):** edits stage a draft; discard draft reverts to the
  published values; publish shows the prompt diff, requires a change note, is
  blocked while the form is dirty, with an actionable stale-hash error, and
  requires acknowledging any unreviewed machine-generated locale rows in the
  publish dialog.
- **Version history:** compare any version with the current one (`TextDiffView`)
  and restore a stored version after confirmation (restore appends a new
  published version, discards any pending draft and reclaims draft-only
  assets).
- **Skills:** hidden in health v1 because there is no runtime skill consumer.

**Automated UI coverage note:** the persona editor/media polish is covered by
Vitest DOM/model tests and backend integration tests; no Playwright/visual
capture scene is registered for the persona editor in `scripts/ui-capture`, so
this surface does not currently have generated screenshot/visual-regression
baselines.

The layout is token-driven for light/dark themes, responsive down to narrow
viewports, keeps 44 px touch targets, reduced-motion-safe transitions,
keyboard/axe-clean controls and copy in all seven shipped locales. Persona name,
description and language-notes inputs use `dir="auto"`, and the library persona
cards/switcher wrap persona names in `<bdi>`; authored tag labels are plain
inline data without extra bidi isolation.

## Picker and pending identity

The chat header switcher is the library `PersonaSwitcher`: avatars/tags, tag
filters, search, a header **Manage personas** action, and per-row
unavailable/tool state calculated from bootstrap data. Library 0.99.1 removes
the picker footer "New persona" button and the per-row duplicate/copy button;
creating personas happens on the manage/personas page and duplicating happens on
the persona cards/editor. While a switch is pending, the trigger and picker row
show the pending persona identity with a **Pending** badge; the effective persona
flips on the next message. No separate pending message strip is shown — only
actionable blocked/archived/error notices appear.
