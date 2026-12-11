# Security (internal)

Deployment-facing security guidance lives in the repository `SECURITY.md`.
This page records the internal admin-surface contract and the authorization
route inventory that the code gates consume.

## Admin surface contract

- The family admin-surface contract (`contracts/admin-surface.json`, ADR-0082)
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
  `app.storage`, `app.data`, `tools.agent` and `app.anatomy_atlas`. Every other
  real admin route in the manifest carries an explicit `manual_review` owned by
  health (target phase 3, expiry `2027-01-15`): tenant/seed-source/SSO
  administration, elevations, integrations, catalog import, data lifecycle,
  extension sources, OAuth clients, settings, AI provider/model configuration,
  data-cost pricing and anatomy reads. The review reason records the exact
  mismatch; a route is never dropped silently.
- `tools.personas` is declared `pending` by plan 87 with homes
  `/admin/system/personas`, `/admin/tenant/personas` and `/settings/personas`.
  Those homes are allowed to be absent from the route manifest until the
  persona slice ships; the family gate reports them as pending warnings, not
  findings. Do not fabricate persona routes.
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

## Route inventory

The generated authorization artifacts remain
[`AUTHZ_MATRIX.md`](AUTHZ_MATRIX.md) and
[`AUTHZ_ROUTE_POLICIES.md`](AUTHZ_ROUTE_POLICIES.md). They are the source used
to classify the manifest; regenerate them with
`cd backend && HA_ENV_FILE=.env.test uv run python scripts/authz_inventory.py
matrix` / `policies` and never edit them by hand.
