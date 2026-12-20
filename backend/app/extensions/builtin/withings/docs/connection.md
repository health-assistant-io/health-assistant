# Connection & Authorization

## What you need

- A **Withings partner app** of your own (free at
  [partner.withings.com](https://partner.withings.com)): its **client id**
  and **client secret**, with your deployment's callback URL registered.
  Withings' free partner tier is limited to about **10 linked users** —
  each administrator uses their own app.
- **Your deployment's redirect URI** — register this exact URL in the Withings
  partner console:
  `{APP_URL}/api/v1/integrations/withings/oauth/callback`.
  `APP_URL` is the server's configured public base URL (for example
  `https://health.example.org` gives
  `https://health.example.org/api/v1/integrations/withings/oauth/callback`).
  Each self-hosted instance uses its own URL; Withings requires an exact
  match. Set `APP_URL` to your canonical public URL (when unset the server
  falls back to the request's base URL, which can vary behind proxies).
- A Withings account with at least one device that has synced data.

## Connecting

1. **Settings → Integrations → Withings → Connect**.
2. Fill the form: instance name, the partner app's **client id** and
   **client secret**, and the initial pull window. The secret is sealed
   into the encrypted credential store immediately — the instance
   configuration shown in the UI never contains it.
3. Save. The instance sits in *pending* with an **Authorize** banner.
4. Click **Authorize**. Health Assistant redirects you to Withings'
   consent page; grant access and you are returned to the instance
   landing. The request asks for `user.metrics` (measurements) and
   `user.activity` (activity summaries + sleep) — shipped as the
   comma-delimited scope `user.metrics,user.activity` (see
   [Pull → Unverified vendor assumptions](pull.md#unverified-vendor-assumptions-follow-up-verification-item)
   for the verification item). The authorization code is
   exchanged server-side, the access/refresh token pair joins the sealed
   credential slot, and the Withings user binding is recorded.
5. **Sync now** — the first pull covers the configured window.

## Upgrading an existing instance

An instance added on connector 1.0.0 (only `user.metrics` granted) keeps
its configuration and sealed credential after the 1.1.0 update — it keeps
pulling measures with no re-prompt and no credential rotation. To opt into
sleep and activity, click **Authorize** again and approve the wider scope;
the existing slot is resealed in place with the refreshed token pair.

## The account binding

The Withings user id returned by the authorization is stored with the
instance as non-secret metadata. One instance follows one Withings
account; a household with two scales creates one instance each.

## Check Connection

The instance's **Check Connection** action validates the layers in order
and stops at the first broken one:

1. **Config** — a client id is present.
2. **Credential** — the sealed slot decrypts, is not revoked, and the
   access token is live (a due refresh runs as part of the check).
3. **Withings** — the measure endpoint answers a bounded probe call.

## Rotating the client secret

Submit the config form again with the new secret (leave the field blank
to keep the current one). The sealed credential is rotated in place under
the current encryption key; the previous ciphertext becomes unreadable.
If you revoke the app's access on Withings' side, the next refresh fails
closed — the instance flips to an error state and asks you to reconnect
(see [Security](security.md)).

## Related

- [Overview](overview.md) — what the connector pulls and how it is
  structured.
- [Pull](pull.md) — streams, cursors, canonical units, dedup and the
  unverified vendor assumptions to confirm before rollout.
- [Security](security.md) — sealed credential storage, fail-closed refresh
  and tenant isolation.
- [Troubleshooting](troubleshooting.md) — reconnect prompts, pending
  instances, callback mismatches, empty pulls and rate limits.
