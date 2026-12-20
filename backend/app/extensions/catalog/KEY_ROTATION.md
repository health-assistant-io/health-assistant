# Catalog signing key rotation and revocation runbook

Operational runbook for the official integration catalog signing key, the
trust anchor, catalog entry revocations and the frozen baseline snapshot
(implementation: `signing.py`, `parse_catalog.py`, `canonical.py`,
`curated.json`, `trust-anchor.json`, `generate_integration_catalog.py`).

Private keys never enter the repository, the image, logs, the database or a
laptop: only the org's release signing environment holds them.

## 1. Key model and trust anchor

- **Algorithm:** Ed25519 (RFC 8032) detached signature over
  `canonical_bytes(signed)` (deterministic canonical JSON; floats, NaN,
  duplicate keys, lone surrogates and out-of-safe-range integers are
  rejected). There is no custom crypto and no symmetric/HMAC signing.
- **Envelope:** `{signed, signatures}`. `signed` holds
  `schemaVersion`, `catalogSchemaVersion`, `catalogVersion`, `generatedAt`,
  `baselineSnapshotDigest`, `integrations[]`, `devices` and `revocations[]`;
  the signature covers all of it. `signatures` has 1–2 entries, each
  `{keyId, alg: "Ed25519", signature}` with a unique `keyId` and the
  base64url **unpadded** encoding (43 chars for a 32-byte public key, 86 chars
  for a 64-byte signature).
- **`keyId` grammar:** `^[a-z0-9][a-z0-9._-]{2,63}$`.
- **Trust anchor:** `trust-anchor.json` ships read-only in the image (not in
  `system_settings`, no runtime/env override). Shape: `{schemaVersion: 1,
  keys: [{keyId, alg: "Ed25519", publicKey, status, notBefore, notAfter}]}`.
  `publicKey` is the raw 32-byte key in unpadded base64url; `status` is
  `active | verify-only | revoked`; `notBefore`/`notAfter` are RFC 3339 UTC
  timestamps (`notAfter: null` means no expiry). The loader fails closed on a
  missing/empty/unknown-schema anchor, non-Ed25519 keys, any private-key
  material (`d`, `privateKey`, `private_key`, `seed`, PEM/`PRIVATE KEY`),
  duplicate `keyId`, malformed/non-canonical/wrong-length/weak (all-zero)
  keys, more than 32 keys or an anchor over 64 KiB.
- **Verification rule:** a document verifies when **at least one** signature
  verifies over `canonical_bytes(signed)` with a trusted key whose status is
  `active` or `verify-only` and whose validity window contains the
  verification time. Unknown, expired and revoked-key signatures are ignored;
  if none verifies the refusal is typed (`catalog_signature_invalid`,
  `catalog_key_unknown`, `catalog_key_expired`, `catalog_key_revoked`) and
  **never falls through to parsing the payload**. Verification happens before
  payload schema validation, model construction or persistence.
- **Re-verification:** the bundled catalog and baseline snapshot are verified
  at load; the last-good cached envelope is re-verified against the current
  anchor on every load (no cross-request cache bypasses key expiry/rotation).
  A cached document whose only valid signature is from a revoked key is
  discarded and the bundled catalog is used. A bundled signature/schema/
  baseline failure is logged CRITICAL, answers typed `503
  catalog_unavailable` on catalog endpoints and refuses catalog-driven
  install/enable/consent, while already-registered providers keep serving.
- **Anchor changes** arrive only through a reviewed core release (the anchor
  is read-only in the image). Tests use synthetic fixture keys/anchors only;
  fixture keys never appear in the production anchor.

## 2. Production key provisioning (HITL-1 — completed 2026-12-20)

The production Ed25519 key pair for the release owner was provisioned and
recorded in `trust-anchor.json`:

- `catalog-2026-12-20-a` — `status: "active"`, `notBefore:
  2026-12-20T00:00:00Z`, `notAfter: null`, public key
  `wz-IwEyJZKfHwk6c_pvSP0X-Jg_5LA86QsNKhDwHg2Y`; the bundled catalog is signed
  with this key (private key held in the release owner's secret store, never
  in the repository/image/logs/database).
- `catalog-2026-12-19-a` — the provisional development key, now
  `status: "revoked"`; it must never sign a release artifact.

**Any future key provisioning or replacement follows the same procedure
(HITL-1 re-run):**

1. Generate the production Ed25519 key pair in the org's approved offline /
   release environment. Store the private key in the release secret store
   (the signer accepts a PEM file or a raw 32-byte Ed25519 key; each is passed
   as `--sign-key-file`). Never commit it, bake it into the image, mail it, or
   keep it in the database/logs.
2. Add the production **public** key to `trust-anchor.json` as
   `status: "active"` with a `notBefore` (and optional `notAfter`) in a
   reviewed core release. The public key must be the raw 32-byte value encoded
   as unpadded base64url. Keep the `keyId` in the grammar above.
3. Re-sign the catalog in the release job with the production private key:

   ```bash
   cd backend
   uv run python scripts/generate_integration_catalog.py --write \
     --sign-key-file /path/to/production-key.pem
   uv run python scripts/generate_integration_catalog.py --check
   ```

4. Verify the release image with `load_bundled_catalog()` / startup checks.
   Cached/last-good catalogs are re-verified against the new anchor.
5. Until the production key and its public anchor entry are in place, the
   release signing gate is blocked; do not promote a development-signed
   `catalog.json`. The private key is never part of the catalog artifact.

## 3. Rotation with overlap (dual-sign)

While the old key is still trusted, ship the new public key `active` beside
it in a reviewed core release and dual-sign the catalog. The generator accepts
up to two `--sign-key-file` arguments and maps each key to the `keyId` whose
public key matches it in the anchor (a key with no anchor entry, or the same
key twice, fails the build):

```bash
cd backend
uv run python scripts/generate_integration_catalog.py --write \
  --sign-key-file /path/to/old-key.pem \
  --sign-key-file /path/to/new-key.pem
uv run python scripts/generate_integration_catalog.py --check
```

`Catalog.verified_key_ids` lists every verified signature; `verified_key_id`
prefers an `active` key when both an active and a verify-only signature are
present.

Retire the old key in this order:

1. Set the old anchor key to `status: "verify-only"` in a core release (old
   catalog signatures still verify during the overlap; new signatures
   prefer the active key).
2. Wait at least the longest cache lifetime and until the release carrying
   the new anchor is the supported upgrade path, so every server has
   re-verified its last-good cache against the new anchor.
3. Set the old key to `status: "revoked"` (preferred for an explicit audit
   record) or remove it. A document signed only by a revoked/untrusted key is
   refused at load; cached documents are re-verified against the current
   anchor and discarded when no active/verify-only signature remains.
4. Confirm with `generate_integration_catalog.py --check` and the catalog test
   suites. Never un-revoke or re-issue a compromised key.

## 4. Emergency compromised-key revocation

If a signing private key is suspected or confirmed compromised:

1. **Contain and rotate the key:** immediately create the replacement
   Ed25519 key pair in the offline/release environment and add its public key
   as `status: "active"` in an emergency reviewed core release. Rotate any
   release-environment credentials and preserve audit/log evidence.
2. **Revoke the compromised key in the anchor:** set its status to
   `status: "revoked"` (never `verify-only`, never un-revoke) in the same or
   the next emergency core release. Removing the trust entry also stops trust,
   but explicit `revoked` is the auditable record.
3. **Fails closed until re-signed:** deploying an image whose anchor has the
   compromised key revoked makes any cached or bundled catalog signed only by
   that key fail verification at load. Cached last-good catalogs are discarded
   on re-verify; if the bundled catalog is affected, catalog endpoints answer
   typed `503 catalog_unavailable` and catalog-driven install/enable/consent
   is refused, while already-registered providers keep serving. Re-sign
   `catalog.json` with the replacement key (`--write --sign-key-file
   new-key.pem`) and confirm `--check`; then deploy the re-signed image.
4. **Inspect and revoke any abused entries:** if the compromised signer could
   have published a malicious signed document (misleading display text/device
   statuses, allowlisted links, or bogus revocations), review the catalog and
   audit trail and apply entry revocations (section 5) / an emergency core
   release or signed remote correction. Remember the blast radius: the
   remote catalog cannot ship code/config, change permission definitions or
   bypass link/asset allowlists; permissions always come from the bundled
   manifest digest.
5. **Check status:** `GET /api/v1/admin/integrations/catalog/source` shows
   `available`, `verifiedKeyId`, `catalogVersion`, `catalogDigest` and
   `lastError`; audit actions `integration_catalog.refreshed` /
   `refresh_failed` / `source_updated` / `imported` record keyIds and digests
   (never secrets). A revoked key never validates a document again.
6. **Monotone revocations hazard:** revocations signed by a compromised key
   that were merged into `state.knownRevocations` persist across newer
   documents, forced imports and `reset` (the set is deliberately monotone);
   clearing it requires a dedicated audited admin action that is not exposed
   in this release. Treat persisted revocations from a compromised signer as
   an incident cleanup item; never silently edit the table outside the
   audited DB controls.

## 5. Revoking an integration entry (catalog revocation)

A revocation selector is `{id, version?, manifestDigest?, reasonKey,
revokedAt}`: `id` is required (`^[a-z][a-z0-9-]{2,39}$`) and covers all
versions; optionally **one** of `manifestDigest` (64-hex) **or** `version`
(semver) narrows it to one content version — supplying both selectors
together is refused (`catalog_revocation_invalid`); `reasonKey` is required
(`^[a-z][a-z0-9_]{0,63}$`) and is a host i18n key with a generic English
fallback; `revokedAt` is required RFC 3339 UTC. Duplicate selectors are
refused.

To revoke a bundled integration:

1. Add the revocation object to the `revocations` array in
   `backend/app/extensions/catalog/curated.json` (the single curated source;
   never hand-edit generated `catalog.json`).
2. Re-sign the catalog in the release job and verify:

   ```bash
   cd backend
   uv run python scripts/generate_integration_catalog.py --write \
     --sign-key-file /path/to/production-key.pem
   uv run python scripts/generate_integration_catalog.py --check
   uv run python scripts/check_integration_conformance.py --check
   ```

3. Ship as a normal core upgrade. A **bundled** revocation requires the core
   release because the bundled catalog is signed in the image. A **remote** or
   **offline** signed catalog can add revocations without a core upgrade
   (using the same reviewed signing process; see the catalog operations
   runbook in `docs/INTEGRATIONS_FRAMEWORK.md`).

Effects:

- Revoked entries are marked `revoked` with a `reasonKey` and refused for
  install/enable/consent (`409 integration_revoked` with `reasonKey`).
- Revoked bundled providers are not registered at boot; a cached post-load
  guard in every process refuses custom actions, notification actions,
  manual sync and machine routes for a revoked provider (audited + DB status
  `ERROR`).
- Existing ACTIVE instances are disabled as `ERROR` with audit
  `integration.revoked_disable`; stored data is preserved — uninstall stays
  the user's choice.
- Revocations are **monotone**: the effective set is the union of bundled
  revocations, the active verified catalog and the persisted
  `knownRevocations` high-water set (≤2000 entries; ≤1000 revocations per
  document). Newer/older documents, a forced import and `reset` can only add,
  never un-revoke a bundled-revoked entry or drop a known revocation (and
  ordering refuses `catalog_stale`/`catalog_conflict`). Revocation takes
  effect at startup, the next refresh/import or a manual refresh (eventual;
  bundled changes wait for the core upgrade).

## 6. Baseline snapshot must stay frozen

`backend/app/extensions/catalog/baseline.snapshot.json` (loaded by
`baseline.py`) freezes the **previous release's pre-ledger** bundled manifests
for the one-time pre-ledger consent/credential reconciliation. It embeds each
extension's `extension_id`, `manifest_digest` (raw pre-ledger bytes),
`version`, `contract_version`, `envelope`, `capabilities` and
`secret_declaration_digest`. The raw snapshot bytes' SHA-256 hex is recorded
in the signed catalog as `baselineSnapshotDigest` and is checked at verification
(`catalog_baseline_invalid` on mismatch).

Rules:

- **Do not edit or regenerate `baseline.snapshot.json` in later releases**,
  including when bumping a bundled manifest (for example Withings 1.0.0 →
  1.1.0). Pre-ledger instances reconcile against the frozen snapshot; a newer
  manifest is a normal upgrade from that baseline (unchanged capabilities
  carry over, newly added capabilities require explicit consent).
- `generate_integration_catalog.py --check` fails on baseline-snapshot digest
  drift or a mismatch with the committed catalog.
- Key rotation and catalog re-signing do not re-freeze the baseline: the
  snapshot content stays byte-identical; only the signature and the signed
  envelope (which carries the same `baselineSnapshotDigest`) change.

## 7. Gates and verification

Run from `backend/`:

```bash
uv run python scripts/generate_integration_catalog.py --check
uv run python scripts/check_integration_conformance.py --check
bash ../scripts/check-extensions-structure.sh --strict
uv run pytest tests/test_catalog_signing.py tests/test_catalog_canonical.py \
  tests/test_catalog_parser.py tests/test_catalog_service.py \
  tests/test_device_catalog.py -q
```

`--check` regenerates the deterministic payload, verifies the committed
signature(s) against `trust-anchor.json`, checks the frozen baseline digest,
every bundled manifest digest/version/capability binding and detects drift; it
fails loudly on any mismatch. The signing test barriers cover tampered
payload/metadata, wrong key, unknown/expired/revoked key, duplicate/dual
signatures, trust-anchor private-key material, canonicalization vectors and
verify-before-parse ordering.
