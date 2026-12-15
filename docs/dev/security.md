# Security (internal)

Deployment-facing security guidance lives in the repository `SECURITY.md`.
This page records the internal admin-surface contract and the authorization
route inventory that the code gates consume.

## Admin surface contract

- The family admin-surface contract (`contracts/admin-surface.json`)
  is vendored byte-identically from `dev`; the canonical copy and the family
  gate live there, not here. `contracts/admin-routes.source.json` enumerates
  health's real admin routes and `contracts/admin-routes.json` is generated from
  it (method + path + name + class + permission/scope + resource or
  `manual_review`). Never hand-edit the generated manifest.
- Admin classification comes from the central route policy, handler-level
  admin checks (`RoleChecker`/role checks) and the admin nav in
  `frontend/src/App.tsx`; it is never inferred from an `/admin` path prefix.
  This is why `/api/v1/ai-config/*`, `/api/v1/users/*`, `/api/v1/settings/system`
  and `/api/v1/settings/tenant` are in the manifest even though their paths do
  not start with `/admin`.
- Health's contract-mapped resources are `app.users`, `ai.tasks`, `app.audit`,
  `app.storage`, `app.data`, `tools.agent`, `app.anatomy_atlas` and
  `tools.personas`. All eight are `aligned`; each row declares the shipped homes
  and the real permission surface: `app.data` homes
  `/admin/system/data-cost` + `/admin/tenant/data-cost` over `ai:config_read`,
  `app.storage` over `settings:read`, `tools.agent` tenant+system over
  `ai:config_*`, `ai.tasks`/`tools.agent`/`app.data` handler-authoritative over
  their own route floor, and `app.anatomy_atlas` over `catalog:read`. Remaining
  `manual_review` rows are the product-specific API routes owned by health
  (target phase 3, expiry `2027-01-15`): tenant/seed-source/SSO administration,
  elevations, integrations, catalog import, data lifecycle, extension sources,
  OAuth clients, settings, AI provider/model configuration, data-cost pricing
  and anatomy reads. The review reason records the exact mismatch; a route is
  never dropped silently.
- `tools.personas` homes are `/admin/system/personas`,
  `/admin/tenant/personas` and `/settings/personas`; the persona routes are in
  the manifest and the family gate reports the resource as `aligned`. Do not
  fabricate persona routes.
- `frontend/src/tests/adminSurface.test.ts` is the conformance wall. It proves
  route ↔ resource coverage, rejects an undeclared resource, a missing
  non-pending home, a downgraded permission/scope, an incomplete review and
  source ↔ manifest drift. The negative cases run the same audit function as
  the real manifest.
- Regenerate and gate with the family dev tooling (canonical contract, this
  checkout as `--repo-root`):

```bash
python3 "$DEV/scripts/generate-admin-routes.py" --repo-root . \
  --product health-assistant/core --check --strict
python3 "$DEV/scripts/check-admin-surface.py" --workspace "$WORKSPACE" --strict
```

## Step-up, admin audit and secrets

- **Step-up is handler-enforced where the contract claims it.** The
  `app/services/auth/step_up.py` action vocabulary is `role_change`,
  `reset_credential`, `force_logout`, `delete`, `export`, `tenant_switch`,
  `bulk`, `break_glass`, `grant_admin`, `mfa_change`, `persona_admin` and
  `ai_config`. The handlers for user update/reset/force-logout/delete/bulk,
  tenant user update/MFA, tenant switch/hard-delete, audit export, persona
  admin mutations and SYSTEM/TENANT AI-config mutations call
  `step_up.enforce(...)` before mutating; a UI confirmation alone is never
  authorization. The admin-surface declaration mirrors that wiring:
  `app.users`, `app.audit`, `tools.personas` and `ai.tasks` are `mechanism`.
- **AI-config step-up is admin-scope only.** Provider, model, task-assignment
  and settings mutations at the SYSTEM and TENANT layers demand a fresh
  `ai_config` proof. USER-scope rows are the caller's own personal
  configuration (personal API key, personal task preferences) and stay
  un-gated: step-up protects admin authority, not a user's own data. The
  authorization/scope check (and any hidden 404) runs before the proof, so a
  non-admin sees the ordinary scope refusal and never a step-up challenge.
- **Admin mutations are transactional with audit.** User create/update/reset
  and the tenant-user update write the required `audit_events` row on the
  request session before commit, so an audit failure rolls the change back.
  Health erasure commits in several steps (durable `erasure_requests` + the
  owned-record walk) and therefore writes a required **pre-write** audit row
  first. The `/ai-config/*` service writes required rows inside its own
  transaction (provider/model/task/default/settings/setup).
- **Last-admin guard.** Demoting/deactivating the last active tenant `ADMIN`
  (or the last `SYSTEM_ADMIN`) is refused; the guard locks the active admin
  rows with `SELECT … FOR UPDATE` in the same transaction, so concurrent
  mutual demotions still leave one admin. Self-role changes are refused.
  `SYSTEM_ADMIN` lists all tenants and may narrow with `tenant_id`; a tenant
  caller cannot widen the list and a foreign id is a hidden 404.
- **Audit read/export.** `GET /admin/audit` writes one debounced
  `admin.audit_view` row per actor/surface/tenant window (best-effort and
  alarmed — an audit-lane outage must not lock operators out of the outage
  surface). Export enforces step-up, streams newest-first, caps at 10 000 rows
  and labels truncation with `X-Audit-Export-Truncated`/`X-Audit-Export-Total`.
  CSV cells are formula-neutralized.
- **Secrets.** The audit redaction map covers `api_key`, `apikey`, `token`,
  `access_token`, `refresh_token`, `password`, `password_hash`, `secret`,
  `client_secret`, `authorization`, `cookie`/`set-cookie`. Provider `api_base`
  rejects `user:pass@` userinfo and credential-bearing query parameters;
  provider DTOs keep the constant `***` mask + `has_api_key` and never return
  plaintext/ciphertext key material. Provider create/update audit rows, list/
  detail responses and exports are key-free.

## Catalog provenance residual hardening (future, not implemented)

- The `seed_item_provenance` `PACK_ANCHOR` branch still trusts any visible
  `seed_source_versions` row, not ownership of the target catalog entity. A
  tenant admin who can see a pack version could therefore attach provenance
  metadata to an unprovenanced shared entity (pre-existing; metadata-only blast
  radius). Migration `0051_seed_provenance_user_rows` intentionally leaves the
  pack-anchored branch unchanged; tightening its anchor is a separate future
  security follow-up pending an owner decision.

## Route inventory

The generated authorization artifacts remain
[`AUTHZ_MATRIX.md`](AUTHZ_MATRIX.md) and
[`AUTHZ_ROUTE_POLICIES.md`](AUTHZ_ROUTE_POLICIES.md). They are the source used
to classify the manifest; regenerate them with
`cd backend && HA_ENV_FILE=.env.test uv run python scripts/authz_inventory.py
matrix` / `policies` and never edit them by hand.
