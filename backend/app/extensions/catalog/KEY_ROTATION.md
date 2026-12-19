# Catalog signing key rotation runbook (ADR-0089 §1.5)

Concise operational runbook for the official integration catalog signing key.
Private keys never enter the repository, the image, logs or the database; only
the release job holds them (HITL-1).

## 1. Provisional key to production key

1. The shipped `trust-anchor.json` may carry a provisional key during
   development; the owner provisions the real offline/release Ed25519 keypair
   before a release (`HITL-1`). Store the private key in the org release
   secret store and never on a laptop or in the tree.
2. Add the production public key to `trust-anchor.json` as `status: "active"`
   with `notBefore` (and optional `notAfter`) in a reviewed core release
   (`keyId` grammar `^[a-z0-9][a-z0-9._-]{2,63}$`, base64url 32-byte raw
   public key without padding).
3. Re-sign the catalog with the production private key:

   ```bash
   cd backend
   uv run python scripts/generate_integration_catalog.py --write \
     --sign-key-file /path/to/production-key.pem
   uv run python scripts/generate_integration_catalog.py --check
   ```

4. Verify the released image with `load_bundled_catalog()` / startup checks;
   cached/last-good catalogs are re-verified against the new anchor.

## 2. Rotation with overlap (dual-sign)

While the old key is still trusted, ship the new public key `active` beside
it and dual-sign the catalog (the generator accepts up to two
`--sign-key-file` arguments and maps each key to its `keyId` in the anchor):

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

## 3. Retire the old key

1. Set the old anchor key to `status: "verify-only"` in a core release
   (old catalog signatures still verify during the overlap).
2. After at least the longest cache lifetime, set it to `status: "revoked"`
   or remove it. A document signed only by a revoked key is refused at load;
   cached documents are re-verified against the current anchor and discarded
   when no active/verify-only signature remains.
3. Confirm with `generate_integration_catalog.py --check` and the full
   catalog tests. Never un-revoke or re-issue a compromised key.

Full operational details (secret-store custody, release job wiring, audit)
remain with the W7 ops documentation.
