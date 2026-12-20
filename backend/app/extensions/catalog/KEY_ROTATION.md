# Catalog signing guide — why, architecture, key custody, signing and rotation

Complete operational guide for the official integration catalog signing key:
why the catalog is signed, how verification works on every server, how to
create and store keys, how to sign a release, and how to rotate or revoke
keys and catalog entries.

Implementation map: `signing.py`, `parse_catalog.py`, `canonical.py`,
`baseline.py`, `device_catalog.py`, `curated.json`, `devices.json`,
`trust-anchor.json`, `catalog.json`, `baseline.snapshot.json`,
`backend/scripts/generate_integration_catalog.py`.

Private keys never enter the repository, the image, logs, the database or a
backup inside a repository checkout. Only the release owner's secret store /
release signing environment holds a private key; every server only carries
the public trust anchor.

## Contents

1. [Why the catalog is signed](#1-why-the-catalog-is-signed)
2. [Current architecture and trust model](#2-current-architecture-and-trust-model)
3. [Current key state](#3-current-key-state)
4. [Creating a signing key](#4-creating-a-signing-key)
5. [Storing and handling the private key](#5-storing-and-handling-the-private-key)
6. [Signing the catalog](#6-signing-the-catalog)
7. [Verification on a server](#7-verification-on-a-server)
8. [Rotation with overlap (dual-sign)](#8-rotation-with-overlap-dual-sign)
9. [Emergency compromised-key revocation](#9-emergency-compromised-key-revocation)
10. [Revoking an integration entry](#10-revoking-an-integration-entry)
11. [Baseline snapshot must stay frozen](#11-baseline-snapshot-must-stay-frozen)
12. [Development, tests and CI gates](#12-development-tests-and-ci-gates)
13. [Troubleshooting](#13-troubleshooting)
14. [Release checklist](#14-release-checklist)

---

## 1. Why the catalog is signed

The official integration catalog is **metadata that can change independently
of the application binary** (remote refresh or offline import): integration
display copy, curated links/docs references, icon/screenshot asset ids, the
device catalog (vendor/model/routes/statuses/notes), revocations, and the
baseline snapshot digest. Without a signature, whoever controls the configured
catalog URL, an imported file, or the transport could rewrite that metadata.

Signing with an Ed25519 key held only in the release environment gives every
server:

- **Authenticity and integrity** — a valid catalog can only be produced by the
  holder of the production private key. A compromised web server, database,
  mirror, admin-supplied URL or network path cannot forge or alter it.
- **Offline verification** — every instance verifies locally with the public
  trust anchor shipped in its image; no online signing service or shared
  secret is needed.
- **Safe air-gapped imports** — an offline imported signed envelope is
  verified exactly like a remote fetch, without trusting the transport.
- **Trust tier from proof** — an entry is "Official" because a trusted key
  signed it, not because of a folder path or manifest string.
- **Rollback resistance** — signed `(generatedAt, catalogVersion)` ordering
  rejects older documents (`catalog_stale`) and conflicting same-version
  documents (`catalog_conflict`); revocations are monotone.
- **Bounded blast radius** — even a validly signed catalog can only influence
  metadata: plain-text display copy, allowlisted typed links, bundled asset
  ids, device catalog entries, and revocations. It can never ship code,
  config flows, credentials, or change permission definitions (permissions,
  capabilities, data classes, version and compatibility authority always come
  from the bundled manifest matching `manifestDigest`). A catalog entry whose
  digest does not match the bundled manifest is refused fail-closed.

Design choices: Ed25519 (RFC 8032) — deterministic signatures, small keys and
signatures, no nonce-reuse failure mode, ~128-bit classical security, already
provided by the `cryptography` dependency. HMAC was rejected because every
verifier would then hold the signing secret; ECDSA/RSA were rejected as larger
and more error-prone with no security gain for this use.

## 2. Current architecture and trust model

### Artifacts (`backend/app/extensions/catalog/`)

| File | Role | Signed? |
|---|---|---|
| `curated.json` | Single curated source: integration display metadata, categories, links, revocations, `catalogVersion`, `generatedAt` | Input to generator (never shipped as authority) |
| `devices.json` | Curated device catalog (schema v1, ≤200 devices, ≤8 routes/device) | Input to generator; embedded in signed catalog |
| each bundled `manifest.json` | Extension identity/capabilities/data classes | Source of `manifestDigest` binding; authority for permissions |
| `baseline.snapshot.json` | Frozen pre-ledger manifests for one-time baseline reconciliation | Bytes pinned by `baselineSnapshotDigest` inside the signed catalog |
| `catalog.json` | Generated, signed catalog envelope | **Yes** |
| `trust-anchor.json` | Read-only public trust anchor shipped in the image | Read-only trust root (no runtime/env override) |

### Signed envelope

```json
{
  "signed": {
    "schemaVersion": 1,
    "catalogSchemaVersion": 1,
    "catalogVersion": "2026-12-19.1",
    "generatedAt": "2026-12-19T00:00:00Z",
    "baselineSnapshotDigest": "<sha256 hex of baseline.snapshot.json bytes>",
    "integrations": [
      {
        "id": "withings", "version": "1.1.0", "tier": "Official",
        "availability": "bundled", "manifestDigest": "<sha256>",
        "checksum": "<sha256>", "apiVersion": "extension/v1",
        "kindVersion": 1, "kind": "connector", "categories": ["..."],
        "capabilities": ["..."], "dataClasses": ["..."],
        "display": {"title": "...", "summary": "...", "description": "...", "changelog": "...", "locales": {}},
        "icon": "...", "screenshots": [], "docs": "...",
        "links": [{"kind": "...", "url": "..."}],
        "updateMode": "bundled-with-core", "revoked": false
      }
    ],
    "devices": {"schemaVersion": 1, "devices": []},
    "revocations": []
  },
  "signatures": [{"keyId": "catalog-2026-12-20-a", "alg": "Ed25519", "signature": "<base64url>"}]
}
```

- The signature is detached Ed25519 over `canonical_bytes(signed)` —
  deterministic canonical JSON (rejects floats, NaN, duplicate keys, lone
  surrogates, out-of-safe-range integers). The signature covers **all** fields
  above, including `baselineSnapshotDigest`, every integration entry, the full
  device catalog and all revocations.
- `signatures` has 1–2 entries, each `{keyId, alg: "Ed25519", signature}` with
  unique `keyId` and unpadded base64url values (43 chars public key, 86 chars
  signature). `keyId` matches `^[a-z0-9][a-z0-9._-]{2,63}$`.
- Generation is deterministic: `generate_integration_catalog.py --check`
  rebuilds the payload from manifests + `curated.json` + `devices.json` +
  `baseline.snapshot.json`, verifies committed signature(s) against
  `trust-anchor.json`, checks the frozen baseline digest and every bundled
  manifest digest/version/capability binding, and fails on any drift.

### Trust anchor (`trust-anchor.json`)

Shipped read-only in the image; **not** in `system_settings` and **no**
runtime or environment override. Shape:

```json
{
  "schemaVersion": 1,
  "keys": [
    {
      "keyId": "catalog-2026-12-20-a",
      "alg": "Ed25519",
      "publicKey": "<raw 32-byte key, unpadded base64url, 43 chars>",
      "status": "active",
      "notBefore": "2026-12-20T00:00:00Z",
      "notAfter": null
    }
  ]
}
```

- `status`: `active | verify-only | revoked`. `active` and `verify-only` keys
  can verify; `revoked` keys never validate anything again. `notBefore` /
  `notAfter` are RFC 3339 UTC timestamps (`notAfter: null` = no expiry).
- Loader fails closed on: missing/empty/unknown-schema anchor, non-Ed25519
  keys, any private-key material (`d`, `privateKey`, `private_key`, `seed`,
  PEM/`PRIVATE KEY`), duplicate `keyId`, malformed/non-canonical/wrong-length
  or all-zero keys, more than 32 keys, anchor over 64 KiB.
- Anchor changes arrive only through a reviewed core release.

### Verification points and order

1. **Verify before parse:** every catalog document (bundled, cached last-good,
   remote fetch, offline import) is signature-verified over
   `canonical_bytes(signed)` *before* schema validation, model construction or
   persistence. No signature → no parsing.
2. A document verifies when **at least one** signature verifies with a
   trusted key whose status is `active`/`verify-only` and whose validity window
   contains the verification time. Unknown/expired/revoked-key signatures are
   ignored; if none verifies the refusal is typed (`catalog_signature_invalid`,
   `catalog_key_unknown`, `catalog_key_expired`, `catalog_key_revoked`) and
   never falls through.
3. **Startup / bundled load:** bundled `catalog.json` + `baseline.snapshot.json`
   are verified against the shipped anchor. A bundled signature/schema/baseline
   failure is logged CRITICAL, catalog endpoints answer typed
   `503 catalog_unavailable`, and catalog-driven install/enable/consent is
   refused — while already-registered providers keep serving.
4. **Cached last-good:** re-verified against the *current* anchor on every
   load; a cached document whose only valid signature is from a revoked/expired
   key is discarded and the bundled catalog is used.
5. **Remote fetch / offline import:** verified before parsing and before
   ordering/caps/revocation-merge; only after verification are schema,
   compatibility, ordering `(UTC generatedAt, catalogVersion)` and state caps
   applied. Ordering: strictly newer replaces; equal key + same digest is a
   no-op (`lastCheckedAt` only; an identical offline import also switches
   `source.mode` to `offline`); equal key + different digest → `catalog_conflict`;
   older → `catalog_stale`; only explicit admin offline import with
   `force=true` may install an older/conflicting document, and revocations
   still merge monotonically.
6. **Effective catalog resolution:** verified last-good cache when source mode
   is `remote` or `offline` → verified bundled catalog → typed unavailable.
7. **Revocations:** effective set is the union of bundled revocations, the
   active verified catalog and the persisted monotone `knownRevocations`
   high-water set (≤2000 entries; ≤1000 per document). Newer/older documents,
   forced imports and `reset` can only add, never remove. `reset` keeps
   `knownRevocations` and the `baseline` marker.

### Trust boundaries

- **Protected:** catalog metadata at rest and in transit, catalog identity and
  ordering, revocation list integrity, asset-id/link/text policy enforcement,
  permission authority (always bundled manifest), release anchor integrity
  (ships in image, not runtime configurable).
- **Not protected by this key:** the core release itself (a malicious core
  release controls the anchor), local DB/admin-account compromise (auth, RLS,
  audit), seed packs/demo data/user data (separate artifacts and manifests),
  extension code/manifests (in the image), or confidentiality of the catalog
  (the catalog is public data, not encrypted).

## 3. Current key state

`trust-anchor.json` as of 2026-12-20:

| keyId | status | validity | publicKey (unpadded base64url) |
|---|---|---|---|
| `catalog-2026-12-20-a` | `active` | from `2026-12-20T00:00:00Z`, no expiry | `wz-IwEyJZKfHwk6c_pvSP0X-Jg_5LA86QsNKhDwHg2Y` |
| `catalog-2026-12-19-a` | `revoked` | from `2026-12-19T00:00:00Z` | `CeDLFV7NWGmFM8uLYDYFN4zFL8sd8t91AAI-NMGFAN0` |

- SHA-256 fingerprint of the production public key raw bytes:
  `a8edcf914f24f0fe499d71fb592dc0bae24cc325d717f89a1a2f2ceaaf8bb564`.
- The bundled `catalog.json` is signed by `catalog-2026-12-20-a`
  (`generate_integration_catalog.py --check` prints verified key
  `catalog-2026-12-20-a`).
- The provisional development key `catalog-2026-12-19-a` is revoked and must
  never sign a release artifact. Its test key file was never committed.
- The production private key is held in the release owner's secret store
  outside the repository; no copy exists in the repo, image, database, logs or
  a repository working tree.

## 4. Creating a signing key

Do this only in the release owner's approved offline/release environment.

1. **Generate an Ed25519 key pair** (PEM PKCS#8):

   ```bash
   umask 077
   openssl genpkey -algorithm ED25519 -out catalog-signing-key.pem
   ```

   The file is an **unencrypted** PEM (the signer loads with `password=None`);
   protect it at rest via your secret store / encrypted archive (see §5).

2. **Extract the public key** as raw 32-byte unpadded base64url (43 chars):

   ```bash
   python3 - <<'PY'
   import base64
   from cryptography.hazmat.primitives import serialization

   key = serialization.load_pem_private_key(open("catalog-signing-key.pem", "rb").read(), password=None)
   pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
   print(base64.urlsafe_b64encode(pub).rstrip(b"=").decode())
   PY
   ```

   The public key is safe to share and commit; the private key is not.

3. **Choose a `keyId`** matching `^[a-z0-9][a-z0-9._-]{2,63}$`, conventionally
   `catalog-YYYY-MM-DD-<letter>` (for example `catalog-2026-12-20-a`).

4. **Add the public key to `trust-anchor.json`** in a reviewed core change:

   ```json
   {
     "alg": "Ed25519",
     "keyId": "catalog-2026-12-20-a",
     "notAfter": null,
     "notBefore": "2026-12-20T00:00:00Z",
     "publicKey": "<43-char unpadded base64url>",
     "status": "active"
   }
   ```

   Keep the file as compact JSON (`json.dumps(doc, sort_keys=True, separators=(",", ":"))`).
   Do not put any private-key field in the anchor — the loader rejects it.

5. **Verify the key matches the anchor** by signing once (§6): the generator
   matches each `--sign-key-file` to the anchor key with the same public key
   and fails with `signing key does not match a trust-anchor key` otherwise.
   It accepts either a PEM file or a raw 32-byte key file.

The signer accepts **one or two** key files per `--write` (max 2 signatures);
a key with no anchor entry, a duplicate key, or more than two fails the build.

## 5. Storing and handling the private key

- **Primary store:** a password manager entry (secure note/attachment) or an
  encrypted secret store outside the repository — never a plaintext file in a
  repo working tree, home directory sync folder, cloud note, or chat.
- **Backup:** one encrypted backup in a separate location (e.g. an `age`/GPG
  encrypted archive on offline media). Losing the key is recoverable by
  provisioning a new key in a core release; a leaked key is the worse failure.
- **Never:** commit, stage, attach to an issue, paste into chat/logs, put in a
  Docker build context/image, `.env`, database, CI artifact, unencrypted
  laptop backup, Gitea deploy mirror, or release notes.
- **At-rest encryption:** the signer loads unencrypted PEM or a raw 32-byte
  file (`password=None`), so the file itself has no passphrase protection.
  Keep it encrypted in the password manager/archive; materialize a temporary
  copy only for the signing run:

  ```bash
  umask 077
  install -m 600 /path/to/decrypted-key.pem /run/user/$UID/catalog-signing-key.pem
  # sign (see §6), then:
  shred -u /run/user/$UID/catalog-signing-key.pem
  ```

  (`shred -u` is best-effort on some filesystems; never leave the temp file
  behind. Do not use shell history/echo for key material.)
- **Rotation/custody:** keep the private key out of CI unless you deliberately
  choose automated signing — then use a protected GitHub Environment secret
  (restricted to release tags, required reviewer) or an external secret
  manager/KMS, never a repo-level Actions secret available to pull-request or
  main-branch workflows. The simplest current release flow is offline signing
  in the release PR (§6), which needs no CI secret at all.

## 6. Signing the catalog

Run commands from the repository's `backend/` directory (`cd backend` when at
the repository root; in a worktree use that worktree's `backend/`).

### When to re-sign

Re-sign whenever anything in the signed payload changes: a bundled
`manifest.json` (version/digest/capabilities), `curated.json` (display,
links, docs, categories, revocations), `devices.json`, or an anchor key
change. When catalog content changes, also bump `catalogVersion` and
`generatedAt` in `curated.json` (the ordering key is `(UTC generatedAt,
catalogVersion)`); a pure re-sign for key rotation keeps them unchanged.

Never hand-edit `catalog.json`; always regenerate with the generator. Never
edit `baseline.snapshot.json` (see §11).

### Sign

```bash
cd backend

# Put the key in a 0600 temp file first (decrypt from your secret store)
umask 077
install -m 600 /path/to/catalog-signing-key.pem /run/user/$UID/catalog-signing-key.pem

# Write the signed catalog
HA_ENV_FILE=.env.test uv run python scripts/generate_integration_catalog.py --write \
  --sign-key-file /run/user/$UID/catalog-signing-key.pem

# Verify: must report the expected production keyId
HA_ENV_FILE=.env.test uv run python scripts/generate_integration_catalog.py --check

# Remove the temp key
shred -u /run/user/$UID/catalog-signing-key.pem
```

Expected `--check` output (example):

```
integration catalog: OK (12 integrations, 32 devices, catalogVersion 2026-12-19.1, verified key(s) catalog-2026-12-20-a)
```

Then commit the regenerated `catalog.json` (and `curated.json`/`devices.json`/
anchor if changed) in the release PR. The Docker images build from the
committed `catalog.json`, so a signed catalog in the tagged commit ships in the
image; `test.yml` runs `--check` in CI.

### Overlap dual-sign (rotation only)

```bash
cd backend
HA_ENV_FILE=.env.test uv run python scripts/generate_integration_catalog.py --write \
  --sign-key-file /run/user/$UID/old-key.pem \
  --sign-key-file /run/user/$UID/new-key.pem
HA_ENV_FILE=.env.test uv run python scripts/generate_integration_catalog.py --check
```

Both keys must be in `trust-anchor.json` and map by matching public key.
`verified_key_id` prefers an `active` key over `verify-only`.

### Automated signing (optional later)

If you move to CI signing, add a dedicated job on tag events (`v*.*.*`) with
a protected GitHub Environment (`release-signing`, required reviewer,
deployment restricted to release tags) or an external secret manager. The
job must write the key to `$RUNNER_TEMP` with `chmod 600` + cleanup trap,
run `--write` then `--check` before building/pushing images, and never expose
the key to PR/main-branch workflows, build args, logs or artifacts. Do not
store it as a repository-level Actions secret.

## 7. Verification on a server

- Every instance ships `trust-anchor.json` read-only; no admin action can
  override it. Startup verifies the bundled catalog; every catalog load
  re-verifies the cached last-good envelope against the current anchor.
- Admin status: `GET /api/v1/admin/integrations/catalog/source` returns
  `source` and derived `status` (`available`, `unavailableCode`, `source`,
  `sourceUrl`, `catalogVersion`, `catalogDigest`, `verifiedKeyId`,
  `generatedAt`, `fetchedAt`, `lastCheckedAt`, `lastSuccessAt`, `lastError`).
  `verifiedKeyId` tells an operator which trusted key signed the effective
  catalog.
- Audit events (`audit_events`): `integration_catalog.source_updated`,
  `refreshed`, `refresh_failed`, `imported`, `import_forced`, `reset`,
  `state_cap_refused` — carrying key ids/digests, never secrets or full remote
  text.
- Effective behavior on failures: remote/import failure → last-good verified
  cache → bundled; bad bundled catalog → typed `503 catalog_unavailable` on
  catalog endpoints while existing providers keep serving; cached document
  signed only by a revoked/expired key → discarded, bundled used; revoked
  integrations refused for install/enable/consent and existing active
  instances disabled as `ERROR` with audit `integration.revoked_disable`
  (stored data preserved).
- Offline import uses the exact same verify-before-parse, caps, ordering and
  revocation rules with no network call; a successful import switches
  `source.mode` to `offline` so it serves immediately.
- The web catalog API, web UI, bridge `GET /catalog` and Android client all
  consume the verified effective catalog; none of them re-implement signature
  verification or trust remote text for permissions.

## 8. Rotation with overlap (dual-sign)

1. Generate the new key pair (§4) and add its public key as `active` beside
   the old key in `trust-anchor.json` in a reviewed core release.
2. Dual-sign `catalog.json` with old + new keys (§6).
3. After the release carrying the new anchor is the supported upgrade path
   (and at least the longest cache lifetime has passed so every server has
   re-verified against the new anchor), set the old key to `verify-only` in a
   core release; old signatures still verify during the overlap, new
   signatures prefer the active key.
4. Later set the old key to `revoked` (preferred for an explicit audit record)
   or remove it. A document signed only by a revoked/untrusted key is refused
   at load; cached documents are re-verified and discarded when no
   active/verify-only signature remains.
5. Confirm with `generate_integration_catalog.py --check` and the catalog test
   suites. Never un-revoke or re-issue a compromised key.

## 9. Emergency compromised-key revocation

If a signing private key is suspected or confirmed compromised:

1. **Contain and rotate:** immediately create a replacement Ed25519 key pair
   in the offline/release environment and add its public key as `active` in an
   emergency reviewed core release. Rotate release-environment credentials and
   preserve audit/log evidence.
2. **Revoke the compromised key in the anchor:** set it to `revoked` (never
   `verify-only`, never un-revoke) in the same or next emergency release.
   Removing the trust entry also stops trust, but explicit `revoked` is the
   auditable record.
3. **Fails closed until re-signed:** with the compromised key revoked, any
   cached/bundled catalog signed only by it fails verification at load; cached
   last-good is discarded, a broken bundled catalog answers `503
   catalog_unavailable` while existing providers serve. Re-sign `catalog.json`
   with the replacement key (`--write --sign-key-file new-key.pem`), confirm
   `--check`, deploy the re-signed image.
4. **Inspect and revoke abused entries:** review catalog content and audit
   trail; apply entry revocations (§10) or a signed remote correction if
   needed. Blast radius is bounded: the remote catalog cannot ship code/config,
   change permission definitions or bypass link/asset allowlists; permissions
   always come from the bundled manifest digest.
5. **Check status:** admin source status shows `verifiedKeyId`,
   `catalogVersion`, `catalogDigest`, `lastError`; audit actions record keyIds
   and digests (never secrets).
6. **Monotone revocations hazard:** revocations signed by a compromised key
   that were merged into `state.knownRevocations` persist across newer
   documents, forced imports and `reset` (deliberately monotone). Treat
   persisted revocations from a compromised signer as an incident-cleanup item;
   never silently edit the table outside audited DB controls.

## 10. Revoking an integration entry

A revocation selector is `{id, version?, manifestDigest?, reasonKey,
revokedAt}`:

- `id` required (`^[a-z][a-z0-9-]{2,39}$`) and covers all versions;
- optionally **one** of `manifestDigest` (64-hex) **or** `version` (semver)
  narrows it to one content version — supplying both is refused
  (`catalog_revocation_invalid`);
- `reasonKey` required (`^[a-z][a-z0-9_]{0,63}$`), a host i18n key with generic
  English fallback; `revokedAt` required RFC 3339 UTC; duplicate selectors are
  refused.

To revoke a bundled integration:

1. Add the revocation object to the `revocations` array in
   `backend/app/extensions/catalog/curated.json` (the single curated source;
   never hand-edit generated `catalog.json`).
2. Re-sign and verify:

   ```bash
   cd backend
   HA_ENV_FILE=.env.test uv run python scripts/generate_integration_catalog.py --write \
     --sign-key-file /run/user/$UID/catalog-signing-key.pem
   HA_ENV_FILE=.env.test uv run python scripts/generate_integration_catalog.py --check
   HA_ENV_FILE=.env.test uv run python scripts/check_integration_conformance.py --check
   ```

3. Ship as a normal core upgrade. A bundled revocation requires the core
   release because the bundled catalog is signed in the image. A remote or
   offline signed catalog can add revocations without a core upgrade using the
   same reviewed signing process.

Effects: revoked entries are marked `revoked` with `reasonKey` and refused for
install/enable/consent (`409 integration_revoked`); revoked bundled providers
are not registered at boot; a cached post-load guard in every process refuses
custom actions, notification actions, manual sync and machine routes (audited,
DB status `ERROR`); existing ACTIVE instances are disabled as `ERROR` with
audit `integration.revoked_disable`, stored data preserved; revocation takes
effect at startup, next refresh/import or manual refresh (bundled changes wait
for the core upgrade).

## 11. Baseline snapshot must stay frozen

`baseline.snapshot.json` freezes the previous release's pre-ledger bundled
manifests for the one-time pre-ledger consent/credential reconciliation. It
embeds each extension's `extension_id`, `manifest_digest` (raw pre-ledger
bytes), `version`, `contract_version`, `envelope`, `capabilities` and
`secret_declaration_digest`. Its raw-bytes SHA-256 is recorded in the signed
catalog as `baselineSnapshotDigest` and checked at verification
(`catalog_baseline_invalid` on mismatch).

Rules:

- Do not edit or regenerate `baseline.snapshot.json` in later releases,
  including when bumping a bundled manifest (for example Withings 1.0.0 →
  1.1.0). Pre-ledger instances reconcile against the frozen snapshot; a newer
  manifest is a normal upgrade from that baseline (unchanged capabilities carry
  over; newly added capabilities require explicit consent).
- `generate_integration_catalog.py --check` fails on baseline-snapshot digest
  drift or mismatch with the committed catalog.
- Key rotation and catalog re-signing do not re-freeze the baseline: snapshot
  content stays byte-identical; only the signature and the signed envelope
  (carrying the same `baselineSnapshotDigest`) change.

## 12. Development, tests and CI gates

- Tests use synthetic fixture keys/anchors only (`tests/_catalog_testing.py`);
  fixture keys never appear in the production anchor. Never use a production
  private key in tests or local fixtures.
- The provisional key `catalog-2026-12-19-a` was development-only and is now
  revoked; the production key `catalog-2026-12-20-a` is the only active key.
- CI (`.github/workflows/test.yml`) runs the drift/signature gate:
  `uv run python scripts/generate_integration_catalog.py --check`.
- Local gates (run from `backend/`):

  ```bash
  HA_ENV_FILE=.env.test uv run python scripts/generate_integration_catalog.py --check
  HA_ENV_FILE=.env.test uv run python scripts/check_integration_conformance.py --check
  bash ../scripts/check-extensions-structure.sh --strict
  bash ../scripts/check-data-model.sh --self
  HA_ENV_FILE=.env.test uv run pytest tests/test_catalog_signing.py \
    tests/test_catalog_canonical.py tests/test_catalog_parser.py \
    tests/test_catalog_service.py tests/test_catalog_api.py \
    tests/test_catalog_install_api.py tests/test_device_catalog.py \
    tests/test_bridge_catalog_route.py -q
  ```

- `--check` regenerates the deterministic payload, verifies the committed
  signature(s) against `trust-anchor.json`, checks the frozen baseline digest,
  every bundled manifest digest/version/capability binding and detects drift;
  it fails loudly on any mismatch. The signing test barriers cover tampered
  payload/metadata, wrong key, unknown/expired/revoked key, duplicate/dual
  signatures, trust-anchor private-key material, canonicalization vectors and
  verify-before-parse ordering.

## 13. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `catalog_signing_key_invalid: signing key could not be read` | Wrong/missing key path or permissions | Put the key in a 0600 temp file at the exact path passed to `--sign-key-file` |
| `catalog_signing_key_invalid: PEM signing key is not readable` / `must be Ed25519` | Encrypted PEM (passphrase unsupported) or non-Ed25519 key | Decrypt the PEM before signing; use an Ed25519 key |
| `signing key does not match a trust-anchor key` | Public key not in `trust-anchor.json` (or wrong key pair) | Add the matching public key entry to the anchor first |
| `--write requires at least one --sign-key-file` | Missing key argument | Pass one or two `--sign-key-file` paths |
| `--check` fails with `catalog_signature_invalid` / `catalog_key_revoked` / `catalog_key_expired` / `catalog_key_unknown` | Catalog not signed by a currently trusted key, or anchor status/validity wrong | Re-sign with an `active` key; inspect anchor status/windows |
| `catalog_baseline_invalid` | `baseline.snapshot.json` changed vs `baselineSnapshotDigest` | Restore the frozen snapshot; never regenerate it; re-sign if needed |
| `--check` reports drift | Manifests/curated/devices changed without regenerating `catalog.json` | Re-run `--write` with the production key and commit `catalog.json` |
| `catalog_stale` / `catalog_conflict` on a remote/imported document | Older ordering key or same version/different digest | Bump `catalogVersion`/`generatedAt`; use explicit `force=true` import only for deliberate rollback |
| `503 catalog_unavailable` on catalog endpoints | Bundled catalog/anchor/baseline failed verification (CRITICAL log) | Check deployed `trust-anchor.json` + `catalog.json` signatures; re-sign/re-release |
| Catalog works but shows `verifiedKeyId` of old key | Catalog still signed only by old key | Re-sign with the current `active` key |

## 14. Release checklist

Before tagging a release that changes catalog content or keys:

- [ ] Catalog content changes (`manifest.json`/`curated.json`/`devices.json`/revocations) reflected and `catalogVersion`/`generatedAt` bumped in `curated.json`.
- [ ] Production key used for `--write` (private key from secret store, temp file 0600, deleted after).
- [ ] `generate_integration_catalog.py --check` reports the expected production `keyId`.
- [ ] `catalog.json` (and anchor/curated/devices changes) committed; CI drift gate green.
- [ ] `check_integration_conformance.py --check`, structure/data-model gates, catalog/device/bridge tests green.
- [ ] Trust anchor contains only intended keys (`active` production; old/compromised keys `revoked` or `verify-only` per rotation stage); no private-key material.
- [ ] No private key in the repo, working tree, image, logs, or release artifacts.
- [ ] Post-deploy: admin source status shows the expected `verifiedKeyId` and `catalogDigest`; audit events recorded.
