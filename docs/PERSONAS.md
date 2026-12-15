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

- **Identity:** name (≤ 40), description (≤ 120), avatar upload (PNG/JPEG/WebP,
  5 MiB raw cap, server re-encodes/strips metadata and stores a content-addressed
  per-tenant asset + thumbnail; ≤ 512 px / ≤ 96 KiB; data URLs remain the
  portable/import fallback), tags (up to 8, label ≤ 32, optional icon or logo
  ≤ 128 px / ≤ 32 KiB), contract icon palette, accent, reply language, language
  notes (≤ 500). Media is served only through the authenticated tenant-scoped
  `/api/v1/personas/media/{asset_id}` and `/thumb` routes with immutable cache
  headers; list/bootstrap use the thumbnail URL and detail/editor the full URL.
  `ai.personas_media_upload_enabled` rolls back new uploads; `ai.personas_media_enabled`
  disables persona media end-to-end.
- **Instructions:** the restricted `{{variable}}` allowlist with a synthetic
  preview. Patient data is never used in previews.
- **Tools:** the matrix can only narrow your existing tools; always-on and
  managed rows are shown but not editable.
- **Localized metadata:** a locale dropdown with provenance/status badges, inline
  fields (name ≤ 40, description ≤ 120, notes ≤ 500), add/remove locale, and a
  **source language** selector (`default_locale`). Admin drafts expose the
  server-controlled locale review transition; clients never set review fields.
- **Version history:** compare any version with the current one (`TextDiffView`)
  and restore a stored version after confirmation (restore appends a new
  published version and discards any pending draft).
- **Draft/publish (admin):** edits stage a draft; discard draft reverts to the
  published values; publish shows the prompt diff, requires a change note and is
  blocked while the form is dirty, with an actionable stale-hash error.
- **Skills:** hidden in health v1 because there is no runtime skill consumer.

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
