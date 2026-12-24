# ruff: noqa: SIM102 -- long immutable strings; reflow when touched
import os
import secrets
from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.ai.providers.presets_data import PRESETS as _CANONICAL_PRESETS


def _resolve_env_file() -> str | None:
    """Locate the .env file for Pydantic Settings.

    Precedence:
      1. HA_ENV_FILE env var — explicit path from the launcher (best practice,
         Twelve-Factor: the orchestrator tells the app where its config lives).
      2. Walk up from this file's location to find the nearest .env — robust
         against CWD changes and directory restructuring (no magic depth).
      3. None — fall back to real env vars only (production-correct; docker
         and k8s inject env vars directly, no .env file needed).

    Set HA_ENV_FILE in run-dev.sh, docker-compose, systemd, or your IDE to
    point at a non-default location.
    """
    explicit = os.getenv("HA_ENV_FILE")
    if explicit:
        return explicit

    # Audit 2026-08 C-5: outside development the tree walk-up is disabled —
    # a baked-in .env inside a container (or a stray file above the app dir)
    # would otherwise be silently loaded and could downgrade every boot
    # guard. Production must set HA_ENV_FILE explicitly or use real env vars.
    app_env = os.getenv("HA_APP_ENV", "development")
    if app_env not in ("development", "test", "testing"):
        return None

    here = Path(__file__).resolve().parent
    for parent in [here, *here.parents]:
        candidate = parent / ".env"
        if candidate.is_file():
            return str(candidate)

    return None


# --- Env-name typo telemetry (audit follow-up a) ---------------------------
# ``Settings(extra="ignore")`` silently drops unknown env vars, so an
# operator's typo'd ``APP_ENV=production`` boots in development with zero
# signal — the exact class that made the ``HA_APP_ENV`` rename's tests
# vacuous (plan 20 F1). The ``_warn_unknown_env_names`` validator below is
# the loud counterpart: warning-only telemetry. The separate
# ``_refuse_stale_app_env`` guard refuses the one rename that silently
# downgrades a production install (``APP_ENV=production`` -> development
# defaults), because a warning is not enough there.
#
# Highest-value hint: names that WERE read once. A stale ``APP_ENV`` /
# ``SECRET_KEY`` in a .env or compose environment keeps "working" silently
# after a rename, so each retired name maps to its replacement.
RENAMED_ENV_HINTS: dict[str, str] = {
    "APP_ENV": "HA_APP_ENV",
    "SECRET_KEY": "HA_SESSION_KEY / HA_REFRESH_KEY / HA_DATA_KEY (identity-auth §8)",
    # Audit item e (plan 20 D2 prefixed-only): the last unprefixed infra
    # names the config owned; prefixed-only, no compat aliases.
    "DATABASE_URL": "HA_DATABASE_URL",
    "UPLOAD_DIR": "HA_UPLOAD_DIR",
    # The remaining v0.8.0 field names retired by v0.9.0 — a stale .env or
    # systemd unit otherwise keeps "working" as a silently ignored value.
    "INTEGRATION_SECRET_KEY": "HA_DATA_KEY (same Fernet value; sealed rows keep decrypting)",
    "INTEGRATION_SECRET_KEY_PREVIOUS": "HA_DATA_KEY_PREVIOUS",
    "DEMO_MODE": "HA_DEMO_MODE",
    "DEMO_USER_EMAIL": "HA_DEMO_EMAIL",
    "DEMO_USER_PASSWORD": "HA_DEMO_PASSWORD",
    "TRUSTED_PROXY_COUNT": "HA_TRUSTED_PROXY_COUNT",
    "JWT_EXPIRATION_HOURS": "HA_AUTH_ACCESS_TTL_MINUTES (minutes, not hours)",
    "OAUTH_ISSUER": "retired — iss is the product slug 'health'",
    "AI_CHECKPOINT_RETENTION_DAYS": "retired (no replacement)",
}

# HA_-namespace names owned by launcher/tooling, not Settings — read via
# os.getenv outside the model (logging_setup, run-dev.sh, backup/restore,
# ui-capture seeding). Deliberately exempt from the unknown-name warning.
TOOLING_ENV_NAMES: frozenset[str] = frozenset(
    {
        "HA_ENV_FILE",  # launcher: explicit .env path (_resolve_env_file)
        "HA_LOG_NAME",  # logging_setup: per-process log file name
        "HA_LOG_TO_CONSOLE",  # logging_setup: console handler on/off
        "HA_COMPOSE_FILE",  # backup.sh / restore.sh: compose file override
        "HA_COMPOSE_PROJECT",  # backup.sh / restore.sh: compose project override
        "HA_DEMO_DATABASE_URL",  # ui-capture/seed_demo.sh: demo DB override
        "HA_DEMO_INIT",  # ui-capture/seed_demo.sh: --init-demo flag
    }
)


def is_loopback_host(host: str) -> bool:
    """Whether ``host`` is a loopback name/address (``localhost``, ``127/8``, ``::1``)."""
    candidate = (host or "").strip().strip("[]").lower()
    if not candidate:
        return True
    if candidate == "localhost" or candidate.endswith(".localhost"):
        return True
    try:
        return ip_address(candidate).is_loopback
    except ValueError:
        return False


class Settings(BaseSettings):
    # Application
    APP_NAME: str = "Health Assistant"
    VERSION: str = "0.18.2"
    HA_APP_ENV: str = "development"
    DEBUG: bool = False

    # --- Identity & auth (identity-auth §16 `HA_*` names) ----------------
    # Init-only instance facts (§4/§13): HA_AUTH_MODE / HA_DEMO_MODE are
    # consumed ONLY when initializing an empty database (they seed
    # `instance_settings.auth_mode` / `demo_mode`); post-init they are
    # ignored with a loud warning — the DB is authoritative. Reads fail
    # closed: unknown/missing auth_mode ⇒ `authenticated`, demo_mode ⇒ false.
    # Never configured? Defaults: authenticated, no demo.
    HA_AUTH_MODE: str = "authenticated"
    # HA_DEMO_MODE — when true (at init), the instance is a demo instance:
    # `instance_settings.demo_mode=true`, the app auto-seeds a demo tenant +
    # user (scripts/seed_demo.py on boot) and POST /auth/demo-login admits
    # the credential-free `demo` principal (tokens carry auth_mode="demo").
    # Intended for public/screenshot demos behind a firewall; NEVER enable on
    # an instance that holds real data — it bypasses authentication entirely.
    # Orthogonal to HA_APP_ENV so it composes with the production boot-guards
    # (a hardened demo deployment runs HA_APP_ENV=production + HA_DEMO_MODE=true).
    HA_DEMO_MODE: bool = False
    # The demo credentials (single source of truth; the capture tooling and
    # deployment tooling read these names).
    HA_DEMO_EMAIL: str = "demo@healthassistant.local"
    HA_DEMO_PASSWORD: str = "Demo1234!"

    @model_validator(mode="after")
    def _warn_unknown_env_names(self) -> "Settings":
        """Boot-time typo telemetry for env names (warning-only, never refuses).

        Two loud-but-harmless hints at construction:

        1. a KNOWN-RENAMED name is set (``RENAMED_ENV_HINTS``) -> point at
           its replacement — a stale ``APP_ENV=production`` would otherwise
           boot in development with zero signal;
        2. an ``HA_*`` name that matches no Settings field (and no tooling
           name in ``TOOLING_ENV_NAMES``) is set -> likely typo; the value
           is silently ignored by ``extra="ignore"``.

        Scans ``os.environ`` — the surface every real launcher materializes
        (docker-compose interpolation, systemd units, CI, run-dev.sh's
        exported .env, pytest env_files). Names only, never values (secrets
        must not land in logs). Deliberately positioned FIRST among the
        validators so the hint prints even when a later boot guard refuses.
        """
        import logging

        known = Settings.model_fields.keys() | TOOLING_ENV_NAMES
        for name in sorted(os.environ):
            replacement = RENAMED_ENV_HINTS.get(name)
            if replacement:
                logging.warning(
                    "Renamed env var %s is set but no longer read — use %s "
                    "instead. The old value is silently ignored "
                    "(Settings extra='ignore').",
                    name,
                    replacement,
                )
            elif name.startswith("HA_") and name not in known:
                logging.warning(
                    "Unknown env var %s is set but Settings has no such field "
                    "— possible typo; the value is silently ignored "
                    "(Settings extra='ignore').",
                    name,
                )
        return self

    @model_validator(mode="after")
    def _refuse_stale_app_env(self) -> "Settings":
        """Refuse a production ``APP_ENV`` that would boot development.

        ``APP_ENV`` -> ``HA_APP_ENV`` is silently ignored by
        ``extra="ignore"``. A bare-metal/systemd install that still sets
        ``APP_ENV=production`` would then boot the development defaults:
        ephemeral signing/data keys, the plaintext-secret fallback and no
        production boot guards. The instance looks alive, but sealed
        integration credentials and MFA enrolments stop decrypting on the
        next restart. Fires only when the effective environment is
        development and ``HA_APP_ENV`` was not set explicitly, so dev
        shells/tests that pin either are unaffected.
        """
        stale = os.environ.get("APP_ENV", "").strip().lower()  # gate-allow: APP_ENV
        if (
            self.HA_APP_ENV in ("development", "test", "testing")
            and "HA_APP_ENV" not in os.environ
            and stale in ("production", "prod", "staging")
        ):
            raise ValueError(
                "APP_ENV is set to a non-development value but HA_APP_ENV is "
                "unset. v0.9.0 renamed APP_ENV to HA_APP_ENV, so this would "
                "boot development defaults (ephemeral keys, no production "
                "guards) and sealed credentials would stop decrypting. Rename "
                "APP_ENV to HA_APP_ENV (same value) and restart — see "
                "docs/user/install.md -> Updates -> 'Upgrading from v0.8.0'."
            )
        return self

    # Database
    POSTGRES_USER: str = "admin"
    # No insecure default password — must be supplied via env. The production
    # validator below refuses to boot with empty/known-weak credentials outside
    # development environments.
    POSTGRES_PASSWORD: str = ""
    # The runtime role's secret (ADR-0064 split): distinct from
    # POSTGRES_PASSWORD (the owner credential). The db service forwards it to
    # init-roles.sh / the migrate provisioning seam so the app role can be
    # (re)created; serving containers never receive it — their DSN embeds it.
    POSTGRES_APP_PASSWORD: str = ""
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    # deployment.md / ADR-0022 naming: neuronection_<product>. Demo/test flavors use
    # neuronection_health_demo / neuronection_health_test[_gwN] via env.
    POSTGRES_DB: str = "neuronection_health"
    # Full URL override — wins over the POSTGRES_* parts above (audit item
    # e: renamed DATABASE_URL -> HA_DATABASE_URL, plan 20 D2 prefixed-only).
    HA_DATABASE_URL: str | None = None
    # The OWNER DSN (ADR-0064): injected only into the one-shot `migrate`
    # service (alembic, provisioning, checkpoint setup prefer it over
    # HA_DATABASE_URL). Serving containers must never receive it. When unset,
    # DDL entrypoints fall back to HA_DATABASE_URL (previous single-DSN dev
    # setups); `HA_DB_SPLIT=1` without it refuses to run (the ADR's "broken"
    # state — fail closed, no silent fallback).
    HA_MIGRATIONS_DATABASE_URL: str | None = None
    # The split marker (ADR-0064 tri-state): `1` declares the install uses
    # the owner/app split. The compose migrate service always sets it; with
    # it set but no migrations URL, the DDL entrypoints refuse to run.
    HA_DB_SPLIT: str | None = None

    @model_validator(mode="after")
    def assemble_db_connection(self) -> "Settings":
        if not self.HA_DATABASE_URL:
            self.HA_DATABASE_URL = (
                f"postgresql+asyncpg://{self.POSTGRES_USER}:"
                f"{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:"
                f"{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )
        return self

    @model_validator(mode="after")
    def _validate_db_credentials(self) -> "Settings":
        """Refuse to boot in non-dev environments with insecure database
        credentials. Catches common weak values so a misconfigured production
        instance fails fast instead of silently running exploitable creds.
        """
        weak_passwords = {"", "admin123", "password", "postgres", "secret", "changeme"}

        # We know HA_DATABASE_URL is constructed by the time this runs.
        # Extract the actual password being used.
        import urllib.parse

        parsed_url = urllib.parse.urlparse(self.HA_DATABASE_URL)
        active_password = parsed_url.password or ""

        if self.HA_APP_ENV not in ("development", "test", "testing"):
            if active_password in weak_passwords or active_password == "secure_password_here":
                raise ValueError(
                    "A strong database password must be provided in the HA_DATABASE_URL "
                    f"for HA_APP_ENV={self.HA_APP_ENV!r}. Refusing to boot with insecure "
                    "database credentials."
                )
        return self

    DATABASE_POOL_SIZE: int = 10

    #: The audit lane's own pool (ADR 0054 D3 — sized + test-pinned: PHI
    #: reads fail closed through this lane, so it must not starve behind
    #: the request pool, nor exhaust the database for it).
    AUDIT_DB_POOL_SIZE: int = 4

    # Redis
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_URL: str | None = None

    @model_validator(mode="after")
    def assemble_redis_connection(self) -> "Settings":
        if not self.REDIS_URL:
            self.REDIS_URL = f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}"
        return self

    @model_validator(mode="after")
    def _validate_debug_flag(self) -> "Settings":
        """Audit 2026-08 CFG-M4: DEBUG=true outside dev/test refuses to boot.

        DEBUG enables SQLAlchemy ``echo`` (every SQL statement WITH bound
        parameters — PHI — lands in logs) and verbose 500 details; a
        ``production`` + ``DEBUG=true`` misconfiguration previously booted
        fine and silently logged patient data.
        """
        if self.DEBUG and self.HA_APP_ENV not in ("development", "test", "testing"):
            raise ValueError(
                f"DEBUG=true is not allowed with HA_APP_ENV={self.HA_APP_ENV!r} — it "
                "logs SQL bound parameters (PHI) and leaks error internals. "
                "Set DEBUG=false or HA_APP_ENV=development."
            )
        return self

    # --- Per-purpose key family (identity-auth §8; plan 16 H4) ---------------
    # Three independent per-instance secrets, each 32+ random bytes:
    # HA_SESSION_KEY signs session JWTs (and the api/invite/download product
    # kinds — see app.core.keys for the map), HA_REFRESH_KEY signs refresh
    # JWTs only, HA_DATA_KEY is the Fernet at-rest key and never signs
    # anything. No key is derived from another and no two purposes share
    # key material — the former single all-purpose SECRET_KEY is retired
    # from all signing (every pre-H4 JWT dies at deploy; users re-login),
    # and the pre-H4 INTEGRATION_SECRET_KEY env names are gone with it
    # (rename them in .env — same values, the sealed ring keeps
    # decrypting; the boot guards below refuse missing/weak/placeholder/
    # cross-purpose values, so a stale pre-rename .env fails loudly, not
    # silently). Dev/test fall back to per-process ephemeral keys
    # (logins do not survive a restart).
    HA_SESSION_KEY: str | None = None
    HA_REFRESH_KEY: str | None = None
    # Fernet key material (base64 32 bytes). The padded ``Fernet.generate_key()``
    # form is the canonical shape; the kit's unpadded token form is accepted
    # too (app.core.encryption normalizes the padding).
    HA_DATA_KEY: str | None = None
    # Prior Fernet keys (comma-separated) accepted for DECRYPTION only so
    # ciphertext sealed before a rotation keeps decrypting; the primary
    # HA_DATA_KEY always encrypts (the rotation ring — see
    # integrations/sdk/secrets.py and app/core/encryption.py).
    HA_DATA_KEY_PREVIOUS: str = ""

    # First-run setup-token guard — see the family audit notes/setup-token-modes.md.
    # ``log``     (default) — print one-time token to container logs; required
    #                          for non-localhost, non-dev requests.
    # ``env``     — seed the token from SETUP_BOOTSTRAP_TOKEN (no random mint);
    #                the launcher URL is then composed with ?token=<value> so
    #                storefronts get a one-click flow with no log-grep.
    # ``time``    — tokenless for SETUP_TOKEN_GRACE_MINUTES after first boot,
    #                then required (lazy-falls-back to ``log`` if no env token).
    # ``disabled`` — never require; only safe behind a firewall / VPN / 127.0.0.1
    #                bind. Logs a security warning on every fresh boot.
    SETUP_TOKEN_MODE: str = "log"
    SETUP_BOOTSTRAP_TOKEN: str | None = None
    SETUP_TOKEN_GRACE_MINUTES: int = 30

    @model_validator(mode="after")
    def _validate_setup_token_mode(self) -> "Settings":
        """Resolve + sanity-check the first-run setup-token mode.

        - Rejects unknown mode names early so a typo doesn't silently fall
          through to a dangerous default.
        - ``env`` with an empty SETUP_BOOTSTRAP_TOKEN falls back to ``log``
          with a warning (instead of refusing to boot — keeps stores safe
          against launcher-side misconfiguration).
        """
        import logging

        allowed = {"log", "env", "time", "disabled"}
        if self.SETUP_TOKEN_MODE not in allowed:
            raise ValueError(
                f"SETUP_TOKEN_MODE must be one of {sorted(allowed)}; got {self.SETUP_TOKEN_MODE!r}."
            )
        if self.SETUP_TOKEN_MODE == "env" and not self.SETUP_BOOTSTRAP_TOKEN:
            logging.warning(
                "SETUP_TOKEN_MODE=env but SETUP_BOOTSTRAP_TOKEN is empty — "
                "falling back to 'log' mode. Set SETUP_BOOTSTRAP_TOKEN or "
                "choose another mode."
            )
            self.SETUP_TOKEN_MODE = "log"
        if self.SETUP_TOKEN_GRACE_MINUTES < 1:
            raise ValueError("SETUP_TOKEN_GRACE_MINUTES must be >= 1 minute.")
        return self

    @model_validator(mode="after")
    def _warn_demo_mode(self) -> "Settings":
        """Loud warning + explicit opt-in gate when HA_DEMO_MODE is on.

        Demo mode exposes /auth/demo-login (credential-free login as the
        demo user) — an authentication bypass by design. In any non-dev
        HA_APP_ENV it additionally requires
        ``DEMO_MODE_ACCEPT_UNAUTHENTICATED=true`` so a single flipped env
        var (or a baked-in .env) cannot silently open a real instance
        (audit 2026-08 CFG-H6). This boot guard is env-level on purpose:
        the runtime admission of demo tokens is state-derived from the DB
        fact (identity-auth §4/§13 — see app/core/instance_state.py).
        """
        if self.HA_DEMO_MODE:
            import logging

            if self.HA_APP_ENV not in ("development", "test", "testing"):
                accept = os.getenv("DEMO_MODE_ACCEPT_UNAUTHENTICATED", "").strip().lower()
                if accept not in ("1", "true", "yes"):
                    raise ValueError(
                        "DEMO_MODE=true in HA_APP_ENV="
                        f"{self.HA_APP_ENV!r} refuses to boot: demo-login is a "
                        "credential-free authentication bypass. If this is a "
                        "throwaway public demo, set "
                        "DEMO_MODE_ACCEPT_UNAUTHENTICATED=true explicitly."
                    )
            logging.warning(
                "\n══════════════════════════════════════════════════════\n"
                " ⚠️  DEMO MODE IS ENABLED\n"
                " The app will auto-login anyone as the demo user (%s)\n"
                " with NO credentials. Authentication is effectively off.\n"
                " NEVER use this for an instance that holds real health data.\n"
                "══════════════════════════════════════════════════════",
                self.HA_DEMO_EMAIL,
            )
        return self

    # Known placeholder values that must never boot as real secrets in
    # production (audit 2026-08 CFG-H1) — the .env.example literals plus a
    # few obvious defaults.
    _PLACEHOLDER_SECRETS: ClassVar[frozenset] = frozenset(
        {
            "change_this_to_a_secure_random_string",
            "changeme",
            "change_me",
            "change-this",
            "placeholder",
            "replace_me",
            "replace-me",
            "todo",
            "insecure",
            "secure_password_here",
            "your_secret_key_here",
            "your-secret-key",
            "secret",
            "password",
            "admin123",
        }
    )

    @staticmethod
    def _is_acceptable_secret(value: str) -> bool:
        """A production secret must not be a known placeholder and must
        carry meaningful entropy (>=32 chars, not a simple repeated/short
        pattern)."""
        import re as _re

        v = (value or "").strip()
        if len(v) < 32:
            return False
        if v.lower() in Settings._PLACEHOLDER_SECRETS:
            return False
        # Reject trivially weak compositions (all same char, all digits).
        if len(set(v.lower())) <= 4:
            return False
        if v.isdigit():
            return False
        return not _re.fullmatch(r"[a-z]+", v.lower())

    @staticmethod
    def _is_valid_fernet_material(value: str) -> bool:
        """True when ``value`` is 32 bytes of urlsafe-base64 key material.

        Accepts both the padded ``Fernet.generate_key()`` form and the
        auth-kit's unpadded token form — the same two shapes
        ``app.core.encryption.fernet_from_data_key`` normalizes. Kept here
        (stdlib-only) so the boot guard never imports the crypto stack.
        """
        import base64 as _b64

        v = (value or "").strip()
        if not v:
            return False
        try:
            raw = _b64.urlsafe_b64decode(v + "=" * (-len(v) % 4))
        except (ValueError, TypeError):
            return False
        return len(raw) == 32

    @model_validator(mode="after")
    def _validate_signing_keys(self) -> "Settings":
        """Identity-auth §8 (plan 16 H4): per-purpose signing keys.

        - ``HA_SESSION_KEY`` / ``HA_REFRESH_KEY`` are REQUIRED on servers
          (non-dev HA_APP_ENV): missing, placeholder or weak (<32 chars /
          trivial entropy) values refuse to boot.
        - A partial pin (exactly one of the two set) fails closed in every
          environment — session and refresh must never be minted from an
          accidentally half-migrated key ring.
        - dev/test with neither set: per-process ephemeral keys (logins do
          not survive a restart), matching the retired SECRET_KEY fallback.
        """
        keys = {"HA_SESSION_KEY": self.HA_SESSION_KEY, "HA_REFRESH_KEY": self.HA_REFRESH_KEY}
        pinned = [name for name, value in keys.items() if value]
        if len(pinned) == 1:
            missing = [name for name in keys if name not in pinned]
            raise ValueError(
                f"partial signing-key pin: {', '.join(missing)} is missing — "
                "provide both HA_SESSION_KEY and HA_REFRESH_KEY or neither "
                "(identity-auth §8: session and refresh sign with separate, "
                "independently pinned keys)."
            )
        for name, value in keys.items():
            if not value:
                if self.HA_APP_ENV in ("development", "test", "testing"):
                    import logging

                    logging.warning(
                        "No %s provided; generating an ephemeral one for "
                        "development. Logins will not survive restarts.",
                        name,
                    )
                    setattr(self, name, secrets.token_urlsafe(32))
                else:
                    raise ValueError(
                        f"A strong {name} must be provided via environment "
                        f"variables for HA_APP_ENV={self.HA_APP_ENV!r} (identity-auth "
                        "§8: signing keys are per-purpose and env-pinned on "
                        "servers). Refusing to boot without one."
                    )
            elif self.HA_APP_ENV not in ("development", "test", "testing") and (
                value.strip().lower() in self._PLACEHOLDER_SECRETS
                or not self._is_acceptable_secret(value)
            ):
                raise ValueError(
                    f"{name} looks like a placeholder or is too weak (need >= 32 "
                    "chars with real entropy). Generate one with: python -c "
                    '"from secrets import token_urlsafe; print(token_urlsafe(48))". '
                    "Refusing to boot with a publicly-known signing key."
                )
        return self

    JWT_ALGORITHM: str = "HS256"
    # §16 lifetimes (identity-auth §8): 60-min session access tokens
    # (24h hard cap — a stolen session token is revocable via the jti
    # store + `ver`, but defense in depth keeps the unrevocable window
    # small; 24h was far too long for PHI), 7-day rolling refresh with a
    # 30-day absolute cap enforced via `auth_sessions`.
    HA_AUTH_ACCESS_TTL_MINUTES: int = 60
    HA_AUTH_REFRESH_TTL_DAYS: int = 7
    HA_AUTH_REFRESH_ABSOLUTE_DAYS: int = 30
    # §7 lockout: 5 consecutive failures ⇒ 423 for 15 minutes.
    HA_AUTH_LOCKOUT_THRESHOLD: int = 5
    HA_AUTH_LOCKOUT_MINUTES: int = 15
    # §12/§16: gates POST /auth/register (health is invite-only by
    # construction — the flag additionally disables the register route).
    HA_REGISTRATION_ENABLED: bool = True
    # §10 cookie sessions (plan 16 H3): browsers authenticate with the
    # HttpOnly ``ha_access`` / ``ha_refresh`` cookies plus the JS-readable
    # ``ha_csrf`` double-submit cookie; user clients keep Bearer (§9 —
    # the Android/integrations HMAC bridge is unchanged). ``HA_COOKIE_SECURE``
    # also switches the access cookie to the ``__Host-`` prefix (TLS
    # deployments — the prefix demands Secure + Path=/).
    #
    # Plan 64 §1.6: Secure is DERIVED, never a static default. Leave the env
    # unset (or empty — the compose files render ``${HA_COOKIE_SECURE:-}``)
    # and the validator below derives it from the public scheme: APP_URL
    # served over https, or the explicit ``HA_TLS`` flag for BYO TLS proxies
    # that terminate elsewhere. LAN/VPN deployments on plain HTTP derive
    # ``false`` so login keeps working. An explicit ``HA_COOKIE_SECURE``
    # value always wins over the derivation.
    HA_COOKIE_SECURE: bool | None = None
    # Explicit TLS flag for deployments whose APP_URL lags the public scheme
    # (e.g. a BYO TLS proxy in front of an http:// APP_URL): ``HA_TLS=true``
    # derives Secure without hard-coding ``HA_COOKIE_SECURE=true``.
    HA_TLS: bool = False

    @field_validator("HA_COOKIE_SECURE", mode="before")
    @classmethod
    def _cookie_secure_unset_means_derive(cls, value: object) -> object:
        """Empty-string env (compose ``${HA_COOKIE_SECURE:-}``) = derive."""
        if value is None or (isinstance(value, str) and value.strip() == ""):
            return None
        return value

    @model_validator(mode="after")
    def _derive_cookie_secure_from_public_scheme(self) -> "Settings":
        if self.HA_COOKIE_SECURE is None:
            parsed = urlparse(self.APP_URL or "")
            self.HA_COOKIE_SECURE = bool(parsed.scheme == "https") or bool(self.HA_TLS)
        return self

    # SameSite knob (§10 default Lax). ``none`` requires Secure — browsers
    # reject SameSite=None without it.
    HA_COOKIE_SAMESITE: str = "lax"
    # §10 WS Origin gate: comma-separated origin allow-list for the
    # WebSocket handshake. Empty/None = same-origin (request Host) +
    # APP_URL/FRONTEND_URL (the CORS list; the dev LAN regex applies in
    # development).
    HA_WS_ALLOWED_ORIGINS: str | None = None
    # Per-tenant OIDC SSO (Phase 12B): the absolute base the IdP is told to
    # redirect back to — ``{HA_SSO_REDIRECT_BASE}/api/v1/auth/sso/callback``.
    # Must be an externally reachable URL (behind a proxy, the public one);
    # when unset the callback base derives from the incoming request, which
    # is correct on loopback/dev and wrong behind TLS-terminating proxies.
    HA_SSO_REDIRECT_BASE: str | None = None

    # --- WebAuthn/passkeys (program 12C2) --------------------------------
    # The relying party the browser ceremony is bound to. ``HA_WEBAUTHN_RP_ID``
    # is the registrable domain (no scheme/port/path); ``HA_WEBAUTHN_ORIGIN``
    # is a comma-separated list of the exact page origins allowed to run the
    # ceremony (the SPA origin, plus the API origin when they differ). Unset
    # in development/test defaults to the FRONTEND_URL/APP_URL origins with
    # ``localhost`` as the RP id; in any other environment WebAuthn stays
    # disabled (503 typed refusal) until both are configured deliberately.
    HA_WEBAUTHN_RP_ID: str | None = None
    HA_WEBAUTHN_RP_NAME: str = "Health Assistant"
    HA_WEBAUTHN_ORIGIN: str | None = None

    def webauthn_origins(self) -> list[str]:
        """The configured ceremony origins, defaults folded in for dev/test."""
        raw = (self.HA_WEBAUTHN_ORIGIN or "").strip()
        if raw:
            return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]
        defaults = []
        for url in (self.FRONTEND_URL, self.APP_URL):
            parsed = urlparse(url or "")
            if parsed.scheme and parsed.netloc:
                origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
                if origin not in defaults:
                    defaults.append(origin)
        return defaults

    def webauthn_rp_id(self) -> str:
        """The relying-party id: explicit, else the first origin's hostname."""
        if self.HA_WEBAUTHN_RP_ID:
            return self.HA_WEBAUTHN_RP_ID.strip()
        origins = self.webauthn_origins()
        if origins:
            return urlparse(origins[0]).hostname or "localhost"
        return "localhost"

    def webauthn_configured(self) -> bool:
        """Whether the ceremony is deliberately configured for this instance.

        Development/test instances default to localhost so the feature works
        out of the box; everywhere else an operator must pin the RP id and
        origin (a localhost default in production would silently accept the
        wrong audience).
        """
        if self.HA_APP_ENV in ("development", "test", "testing"):
            return True
        return bool(self.HA_WEBAUTHN_RP_ID and self.HA_WEBAUTHN_ORIGIN)

    @model_validator(mode="after")
    def _validate_webauthn_config(self) -> "Settings":
        """Fail fast on an RP id/origin pair the browser would reject."""
        rp_id = (self.HA_WEBAUTHN_RP_ID or "").strip()
        if rp_id and ("://" in rp_id or "/" in rp_id or ":" in rp_id or " " in rp_id):
            raise ValueError(
                "HA_WEBAUTHN_RP_ID must be a bare registrable domain (no scheme, port or path)."
            )
        raw_origins = self.HA_WEBAUTHN_ORIGIN
        if raw_origins:
            secure_context = self.HA_APP_ENV not in ("development", "test", "testing")
            for raw in (item.strip() for item in raw_origins.split(",")):
                if not raw:
                    continue
                parsed = urlparse(raw)
                if parsed.scheme not in ("http", "https") or not parsed.hostname:
                    raise ValueError(f"HA_WEBAUTHN_ORIGIN entry {raw!r} is not an http(s) origin.")
                if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
                    raise ValueError(
                        f"HA_WEBAUTHN_ORIGIN entry {raw!r} must be an origin (no path/query)."
                    )
                local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
                if secure_context and not local and parsed.scheme != "https":
                    raise ValueError(
                        "HA_WEBAUTHN_ORIGIN requires https outside development/test "
                        "(WebAuthn is a secure-context API)."
                    )
                if rp_id and not (
                    parsed.hostname == rp_id or parsed.hostname.endswith(f".{rp_id}")
                ):
                    raise ValueError(
                        f"HA_WEBAUTHN_ORIGIN host {parsed.hostname!r} is not the RP id "
                        f"{rp_id!r} or a subdomain of it."
                    )
        return self

    @model_validator(mode="after")
    def _validate_auth_lifetimes(self) -> "Settings":
        """§8 lifetime invariants — fail fast on impossible configurations."""
        if not 1 <= self.HA_AUTH_ACCESS_TTL_MINUTES <= 24 * 60:
            raise ValueError("HA_AUTH_ACCESS_TTL_MINUTES must be 1..1440 (24h hard cap per §8).")
        if self.HA_AUTH_REFRESH_TTL_DAYS < 1:
            raise ValueError("HA_AUTH_REFRESH_TTL_DAYS must be >= 1.")
        if self.HA_AUTH_REFRESH_ABSOLUTE_DAYS < self.HA_AUTH_REFRESH_TTL_DAYS:
            raise ValueError(
                "HA_AUTH_REFRESH_ABSOLUTE_DAYS must be >= HA_AUTH_REFRESH_TTL_DAYS "
                "(rolling window inside the absolute cap)."
            )
        if self.HA_AUTH_LOCKOUT_THRESHOLD < 1 or self.HA_AUTH_LOCKOUT_MINUTES < 1:
            raise ValueError("HA_AUTH_LOCKOUT_THRESHOLD / HA_AUTH_LOCKOUT_MINUTES must be >= 1.")
        if self.HA_COOKIE_SAMESITE.lower() not in ("lax", "strict", "none"):
            raise ValueError("HA_COOKIE_SAMESITE must be one of lax|strict|none (§10 default Lax).")
        if self.HA_COOKIE_SAMESITE.lower() == "none" and not self.HA_COOKIE_SECURE:
            raise ValueError(
                "HA_COOKIE_SAMESITE=none requires HA_COOKIE_SECURE=true "
                "(browsers reject SameSite=None without Secure)."
            )
        return self

    # OAuth2 / SMART-on-FHIR — the FHIR R4 facade is the public interop
    # surface; external systems authenticate via the client-credentials grant
    # (RFC 6749 §4.4) with SMART scopes. See docs/dev/api-layers.md.
    OAUTH_ACCESS_TOKEN_TTL_MINUTES: int = 60
    # Audience api tokens must carry. Session JWTs (frontend) have no ``aud``
    # and are rejected on the facade; api tokens without this audience are
    # rejected everywhere. (The ``iss`` claim is the product slug "health" on
    # every token kind per identity-auth §8 — the old OAUTH_ISSUER override
    # is retired.)
    OAUTH_AUDIENCE: str = "health-assistant-api"

    # URLs
    # The frontend/PWA origin (dev default matches the Vite dev port 3000 — the
    # same default as integrations.py `_frontend_origin()`). Separate from
    # APP_URL (the OAuth issuer / backend URL); used by /config/public for the
    # mobile app's frontend-origin deep links.
    FRONTEND_URL: str = "http://localhost:3000"
    APP_URL: str = "http://localhost:8000"

    # Calendar connector OAuth client ids (ADR-0052 §3 / plan 52 P2): a JSON
    # object mapping provider id → registered public client id.
    # CALENDAR_OAUTH_CLIENT_SECRETS is its twin for providers registered as a
    # confidential *web application* (Google, whose server-side callback
    # redirect forces that client type). The secret is sent only to the token
    # endpoint and is never persisted in a binding slot. A provider with a
    # public client (Microsoft "Mobile and desktop") needs no secret entry and
    # keeps a pure-PKCE exchange. Deployment configuration, never catalog data;
    # a missing id for a provider is a typed needs-config refusal, never a crash.
    CALENDAR_OAUTH_CLIENT_IDS: str = ""
    CALENDAR_OAUTH_CLIENT_SECRETS: str = ""

    # Audit 2026-08 API-L1: API docs (Swagger/Redoc) are dev-only unless an
    # operator explicitly enables them (e.g. behind an authenticated gateway).
    ENABLE_API_DOCS: bool = False

    # --- Ops baseline (C4.6): Prometheus scrape surface --------------------
    # ``/metrics`` is loopback-only by default. A remote scraper must present
    # this env-pinned bearer token (never a DB setting — rotation is an env
    # change + restart). Unset means remote scrapes are refused.
    HA_METRICS_TOKEN: str = ""
    # The 5xx alert threshold is evaluated in-process over a short rolling
    # window; these are deliberately conservative so a spike alerts once.
    HA_5XX_ALERT_RATE: float = 0.05
    HA_5XX_ALERT_MIN_REQUESTS: int = 20

    # --- Ops baseline (C4.7): backup scheduler marker ---------------------
    # The opt-in user-level scheduler installer writes this JSON marker
    # (``{"installed": true, "configured": true, ...}``). The backup monitor
    # reads it to distinguish "no scheduler" from "stale/failed". Empty means
    # the per-user XDG state path (``~/.local/state/neuronection/health``).
    HA_BACKUP_SCHEDULER_STATE: str = ""

    # Audit 2026-08 AUTH-H1 + §16: number of TRUSTED reverse-proxy hops that
    # append to X-Forwarded-For (nginx/traefik + their LB). 0 = direct
    # exposure (the header is ignored; the socket peer is the rate-limit
    # identity). Set to 1 when exactly one trusted proxy fronts the app.
    HA_TRUSTED_PROXY_COUNT: int = 0

    # §16 rate-limit ceilings (career reference): per-bucket, requests per
    # minute. When set (non-null) a bucket ceiling overrides the per-route
    # code defaults; ``0`` disables the bucket. Unset ⇒ route defaults only
    # (the pre-§16 behavior — see app/core/rate_limit.py). A blank env
    # value (compose forwards unset optionals as empty strings) means
    # unset — see the validator below.
    HA_RATELIMIT_ENABLED: bool = True
    HA_RATELIMIT_AUTH: int | None = None
    HA_RATELIMIT_AUTH_EMAIL: int | None = None
    HA_RATELIMIT_AI: int | None = None
    HA_RATELIMIT_MCP: int | None = None
    HA_RATELIMIT_DEFAULT: int | None = None
    # Bridge/integration API proxy budget (unset ⇒ the route defaults in
    # app/core/rate_limit.py: 300 sustained/min, 120 burst/10 s, 600/IP/min).
    # A device cold start reads ~20 distinct endpoints plus retries; the old
    # 60/min per-integration budget refused it and never recovered. The
    # dedicated knobs win over HA_RATELIMIT_DEFAULT (bucket precedence).
    HA_INTEGRATION_PROXY_RATE_LIMIT: int | None = None
    HA_INTEGRATION_PROXY_RATE_BURST: int | None = None
    HA_INTEGRATION_PROXY_RATE_IP: int | None = None

    # AI/OCR - OpenAI Compatible API (used as fallback if no database configuration exists)
    OCR_PROVIDER: str = "openai"
    OPENAI_API_KEY: str | None = None
    OPENAI_API_BASE: str = "https://api.openai.com/v1"
    OPENAI_MODEL: str = "gpt-4-vision-preview"
    OPENAI_MAX_TOKENS: int = 65536
    OPENAI_TIMEOUT: int = 30

    # AI Agent
    AI_AGENT_MAX_ITERATIONS: int = 20

    # AI Chat — multimodal image attachments (vision models). Limits protect
    # against oversized payloads (base64 in JSON) and token blowups.
    AI_CHAT_MAX_IMAGES: int = 4
    AI_CHAT_MAX_IMAGE_BYTES: int = 8 * 1024 * 1024  # 8 MiB per image (decoded)

    # AI Chat — speech-to-text (voice input). Audio is transcribed server-side
    # then discarded (never persisted); these limits guard the upload size +
    # the transcription call timeout.
    AI_STT_MAX_AUDIO_BYTES: int = 20 * 1024 * 1024  # 20 MiB compressed audio
    AI_STT_TIMEOUT_SECONDS: int = 60
    # Default STT model when no DB assignment exists (OpenAI-compatible
    # API). §15 single-source: the default derives from the synced
    # canonical preset data (openai.stt_model), never a code literal —
    # env still overrides for deployments that need it.
    OPENAI_STT_MODEL: str = str(_CANONICAL_PRESETS.get("openai", {}).get("stt_model") or "")

    # AI Chat — embeddings (the ``embed`` task). Batch text-embedding calls
    # against the assigned provider; the timeout guards the whole batch.
    AI_EMBED_TIMEOUT_SECONDS: int = 30

    @model_validator(mode="after")
    def _validate_data_key(self) -> "Settings":
        """Identity-auth §8 (plan 16 H4): the DATA_KEY family (Fernet at rest).

        ``HA_DATA_KEY`` is required on servers
        and must be valid 32-byte key material in every environment; dev/test
        fall back to an ephemeral key. It never signs anything (see
        ``_validate_key_separation``) and ``HA_DATA_KEY_PREVIOUS`` carries
        prior keys for decrypt-only rotation.
        """
        if not self.HA_DATA_KEY:
            if self.HA_APP_ENV in ("development", "test", "testing"):
                import logging

                from cryptography.fernet import Fernet

                logging.warning(
                    "No HA_DATA_KEY provided; generating an ephemeral one for "
                    "development. Connected integrations will break on restart."
                )
                self.HA_DATA_KEY = Fernet.generate_key().decode()
            else:
                raise ValueError(
                    f"A valid HA_DATA_KEY (Fernet key) must be provided via environment "
                    f"variables for HA_APP_ENV={self.HA_APP_ENV!r}. Refusing to boot "
                    "without one."
                )
        elif not self._is_valid_fernet_material(self.HA_DATA_KEY):
            raise ValueError(
                "HA_DATA_KEY must be 32 bytes of urlsafe-base64 key material "
                '(a Fernet key). Generate with: python -c "from '
                "cryptography.fernet import Fernet; "
                'print(Fernet.generate_key().decode())"'
            )
        for prev in filter(None, (k.strip() for k in self.HA_DATA_KEY_PREVIOUS.split(","))):
            if not self._is_valid_fernet_material(prev):
                raise ValueError(
                    "HA_DATA_KEY_PREVIOUS contains invalid Fernet "
                    "key material — every entry must be 32-byte urlsafe base64."
                )
        return self

    @model_validator(mode="after")
    def _validate_key_separation(self) -> "Settings":
        """Identity-auth §8: no key material is shared across purposes.

        Runs after the dev fallbacks above, so it sees the effective ring:
        session, refresh and data keys must be pairwise distinct — a value
        reused across purposes would couple the compromise of one to all
        (the single-SECRET_KEY status quo H4 retires).
        """
        keys = (self.HA_SESSION_KEY, self.HA_REFRESH_KEY, self.HA_DATA_KEY)
        names = ("HA_SESSION_KEY", "HA_REFRESH_KEY", "HA_DATA_KEY")
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                if keys[i] and keys[j] and keys[i] == keys[j]:
                    raise ValueError(
                        f"{names[i]} and {names[j]} must be distinct values "
                        "(identity-auth §8: keys are separated per purpose — "
                        "no value may serve two purposes)."
                    )
        return self

    # Audit 2026-08 C-4: STDIO spawn = local code execution. Disabled by
    # default — operators must consciously enable it AND (recommended) run
    # the workers in an isolated container. Even when enabled, interpreters
    # that trivially execute arbitrary strings (python/python3/node -c/-e)
    # are rejected at the arg level (see mcp_client/security.py).
    MCP_STDIO_ALLOWED_COMMANDS: str = ""
    MCP_MAX_SERVERS_PER_USER: int = 5
    MCP_MAX_TOTAL_STDIO: int = 20
    MCP_REQUEST_TIMEOUT: float = 30.0
    MCP_TOOL_RESULT_MAX_BYTES: int = 65536
    INTEGRATION_MAX_TOOLS_PER_SESSION: int = 20
    # Extension source lane (plan 7): the local dev/test source kind is
    # fail-closed — resolved paths must sit under one of these roots AND the
    # boot must be non-production. Empty (the default) disables the kind.
    HA_EXTENSION_LOCAL_SOURCE_ROOTS: str = ""
    # Polite-runtime escape hatches (the historical env names, now routed
    # through Settings into the vendored guard's injectable config — the
    # runtime module itself reads no environment; D5):
    # trusted self-hosted hostnames exempt from the private-range block,
    # the wholesale private-range hatch, and the trusted-flow bypass.
    INTEGRATION_ALLOWED_HOSTS: str = ""
    INTEGRATION_BLOCK_PRIVATE_RANGES: bool = True
    INTEGRATION_ALLOW_PRIVATE: bool = False
    # Seed source lane (ADR 0056 Phase 3) — the shared fetch transport's
    # policy, routed through Settings into the vendored guard's injectable
    # config (the transport module reads these; polite_http itself reads no
    # environment). Trusted self-hosted hostnames exempt from the
    # private-range block, the wholesale private-range hatch, and the
    # per-fetch budget. Startup never fetches; these only bound admin/
    # worker syncs.
    HA_SEED_SOURCE_ALLOWED_HOSTS: str = ""
    HA_SEED_SOURCE_BLOCK_PRIVATE_RANGES: bool = True
    HA_SEED_SOURCE_ALLOW_PRIVATE: bool = False
    HA_SEED_FETCH_TIMEOUT_SECONDS: int = 300
    HA_SEED_FETCH_MAX_BYTES: int = 64 * 1024 * 1024
    # Overlay-lane guardrails: the most enabled tenant-scope sources one tenant
    # may register, and the minimum seconds between two syncs of the same
    # tenant-scope source (0 disables either bound).
    HA_SEED_TENANT_SOURCE_LIMIT: int = 20
    HA_SEED_SYNC_MIN_INTERVAL_SECONDS: int = 60
    # Where the image bakes the verified default catalog pack. The loader
    # also honours a live environment value so a CLI invocation can point at
    # a fixture bundle after Settings was constructed.
    HA_SEED_BUNDLE_DIR: str = ""
    # The dev-authoring catalog home (ADR-0078): a pack directory
    # (``manifest.json`` + ``items/``) or a loose directory of
    # ``*.json`` seed files. Development-only — a production boot refuses it;
    # the image-baked ``HA_SEED_BUNDLE_DIR`` is the production catalog. The
    # one resolver (``app.core.seed_pack.bundled.seed_content_home``) reads
    # this before the baked bundle and the dev sibling checkout.
    HA_SEEDS_DIR: str = ""
    MCP_CONNECTION_IDLE_TIMEOUT: int = 900
    MCP_PER_INSTANCE_CONCURRENCY: int = 4
    MCP_ALLOW_INSECURE_HTTP: bool = False

    # File Storage (audit item e: UPLOAD_DIR -> HA_UPLOAD_DIR, prefixed-only)
    HA_UPLOAD_DIR: str = "/var/healthassistant/uploads"
    MAX_UPLOAD_SIZE: int = 50  # MB

    # --- Family object storage (optional in web mode; cloud requires it) ---
    # The contract resolves one backend at boot: ``local`` (default, the
    # HA_UPLOAD_DIR volume), ``s3`` (AWS or any S3-compatible endpoint) or
    # ``azure_blob``. A declared cloud profile forbids ``local`` and requires
    # provider-side SSE. Health is a server-only product, so the contract
    # entrypoint is always ``server``. Keep every knob prefixed (ADR-0028).
    HA_CLOUD_PROFILE: str = ""
    HA_OBJECT_STORAGE_BACKEND: str = ""
    HA_OBJECT_STORAGE_REQUIRED: bool | None = None
    # Empty means "HA_UPLOAD_DIR" — the same durable volume as before.
    HA_OBJECT_STORAGE_LOCAL_ROOT: str = ""
    # Unset binds to MAX_UPLOAD_SIZE (the host's effective upload ceiling).
    HA_OBJECT_STORAGE_MAX_MB: int | None = None
    HA_OBJECT_STORAGE_PRESIGN_TTL: int | None = None
    HA_S3_BUCKET: str = ""
    HA_S3_REGION: str = ""
    HA_S3_ENDPOINT_URL: str = ""
    HA_S3_ACCESS_KEY_ID: str = ""
    HA_S3_SECRET_ACCESS_KEY: str = ""
    HA_S3_SESSION_TOKEN: str = ""
    HA_S3_PATH_STYLE: bool | None = None
    HA_S3_SSE: str = ""
    HA_S3_KMS_KEY_ID: str = ""
    HA_S3_PREFIX: str = ""
    HA_S3_VERIFY_TLS: bool | None = None
    HA_S3_CONNECT_TIMEOUT: float | None = None
    HA_S3_READ_TIMEOUT: float | None = None
    HA_S3_MAX_ATTEMPTS: int | None = None
    HA_AZURE_STORAGE_CONTAINER: str = ""
    HA_AZURE_STORAGE_CONNECTION_STRING: str = ""
    HA_AZURE_STORAGE_ACCOUNT_URL: str = ""
    HA_AZURE_STORAGE_ACCOUNT_NAME: str = ""
    HA_AZURE_STORAGE_CREDENTIAL: str = ""
    HA_AZURE_STORAGE_PREFIX: str = ""
    HA_AZURE_CONNECT_TIMEOUT: float | None = None
    HA_AZURE_READ_TIMEOUT: float | None = None
    HA_AZURE_MAX_ATTEMPTS: int | None = None
    # The export archive is its own object class (a full backup is much
    # larger than one upload). It is bounded independently of the 50 MB
    # upload ceiling; the contract hard maximum is 1024 MB.
    HA_EXPORT_MAX_MB: int = Field(default=1024, ge=1, le=1024)

    # Email
    # ``SMTP_PASSWORD`` is an environment-only secret (never a DB setting,
    # never logged). ``SMTP_TLS_MODE=none`` is refused for a non-loopback
    # host — plaintext auth over the network is never acceptable.
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: SecretStr = SecretStr("")
    SMTP_FROM: str = "noreply@healthassistant.local"
    SMTP_TLS_MODE: str = "starttls"  # starttls | ssl | none (loopback only)
    SMTP_CA_FILE: str = ""  # pin a private CA bundle; empty = system trust

    # Web Push (VAPID)
    # Generate using: vapid --gen
    # Declared as plain Optional[str] so pydantic-settings can pick up the
    # VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY env vars the standard way. The
    # previous ``os.getenv(...)`` defaults bypassed pydantic and made the
    # prod-guard validator below ineffective (the os.getenv value was baked
    # in at class-definition time, before any test could monkeypatch env).
    VAPID_PUBLIC_KEY: str | None = None
    VAPID_PRIVATE_KEY: str | None = None
    VAPID_ADMIN_EMAIL: str = "admin@healthassistant.local"

    # Default TTL window for notification digest collapsing (emit with the
    # same digest_key inside this window reuses one row). Clamped to
    # [60s, 7d] at read time by notification_service.
    NOTIFICATION_DEFAULT_DIGEST_TTL_SECONDS: int = 21600

    # W2.0.10 — server kill-switch for the two new scheduled surfaces. OFF
    # means the worker pass sends nothing (no escalation row, no digest
    # row, no push/email); already-written dose events stay valid. This is
    # the second, independent gate next to the app flag (plan §8).
    NOTIFICATION_ESCALATION_ENABLED: bool = True
    NOTIFICATION_DIGEST_ENABLED: bool = True

    # W3.0.11 — named kill-switches for the bridge's new write/search
    # surfaces. Off means that route answers 404 ``feature_disabled``; every
    # pre-existing bridge route (document reads, exam read/create/delete)
    # stays live. Defaults are **off** so an unset flag means the new surface
    # does not ship; an operator opts in explicitly.
    BRIDGE_EXAM_UPDATE_ENABLED: bool = False
    BRIDGE_DOCUMENT_WRITES_ENABLED: bool = False
    BRIDGE_SEARCH_ENABLED: bool = False
    BRIDGE_TIMELINE_ENABLED: bool = False
    BRIDGE_GRANTS_ENABLED: bool = False
    # W3.4 — visit summary and the share-link surface are independent
    # kill-switches (both default off, as every new bridge surface).
    BRIDGE_SUMMARY_ENABLED: bool = False
    BRIDGE_SHARE_ENABLED: bool = False
    # ADR-0089 §6 — signed GET /catalog (official + device catalog) rollout
    # switch; default off like every new bridge surface.
    BRIDGE_CATALOG_ENABLED: bool = False
    # Signed bridge GET /analytics/cgm (stored glucose summary analytics)
    # rollout switch; default off like every new bridge surface.
    BRIDGE_CGM_ANALYTICS_ENABLED: bool = False

    # Channel ownership (W2.0.7): when the companion app has a confirmed
    # push endpoint registered through a bridge integration, the device owns
    # that patient's medication reminders and the server suppresses its
    # scheduled MEDICATION_REMINDER fan-out. Result, security and system
    # kinds are never suppressed, and patients with no bound app keep server
    # reminders. Set false to keep server reminders for app-bound patients
    # too (rollback / operator override).
    NOTIFICATION_SUPPRESS_APP_BOUND_MEDICATION_REMINDERS: bool = True

    # An app binding is only trusted while the endpoint has checked in
    # recently. A target whose last_seen_at is older than this window no
    # longer owns the patient's reminders, so server reminders resume (and
    # the dispatch failure path prunes it). Kept short because an uninstalled
    # app must not silence reminders indefinitely.
    NOTIFICATION_APP_BOUND_FRESHNESS_DAYS: int = Field(default=7, ge=1, le=90)

    @model_validator(mode="after")
    def _validate_vapid_keys(self) -> "Settings":
        """VAPID keys are required in production for Web Push delivery.

        In development / test, missing keys are tolerated — Web Push is
        silently skipped (``send_web_push`` returns False with a warning).
        In production, refusing to boot surfaces operator misconfiguration
        early instead of letting push notifications silently fail forever.
        """
        if self.HA_APP_ENV in ("development", "test", "testing"):
            return self
        if not self.VAPID_PUBLIC_KEY or not self.VAPID_PRIVATE_KEY:
            raise ValueError(
                f"VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY must be provided via "
                f"environment variables for HA_APP_ENV={self.HA_APP_ENV!r}. Generate "
                "with `vapid --gen` or `npx web-push generate-vapid-keys`. "
                "Refusing to boot without them."
            )
        return self

    @model_validator(mode="after")
    def _validate_smtp_tls(self) -> "Settings":
        """Bound ``SMTP_TLS_MODE`` to its vocabulary + the loopback-only plaintext rule.

        STARTTLS with certificate verification is the default. ``none`` is
        accepted only when the SMTP host is loopback (a local sink for
        development/tests); refusing it elsewhere keeps credentials and mail
        off a plaintext network path even when an operator mistypes the mode.
        """
        mode = (self.SMTP_TLS_MODE or "starttls").strip().lower()
        if mode not in {"starttls", "ssl", "none"}:
            raise ValueError(
                f"SMTP_TLS_MODE must be one of starttls/ssl/none, got {self.SMTP_TLS_MODE!r}"
            )
        if mode == "none" and self.SMTP_HOST and not is_loopback_host(self.SMTP_HOST):
            raise ValueError(
                "SMTP_TLS_MODE='none' is only permitted for a loopback SMTP host; "
                "use 'starttls' or 'ssl' for a remote server."
            )
        return self

    # Ports (for docker)
    BACKEND_PORT: int = 8000
    FRONTEND_PORT: int = 3000
    FLOWER_PORT: int = 5555

    model_config = SettingsConfigDict(
        env_file=_resolve_env_file(),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator(
        "HA_RATELIMIT_AUTH",
        "HA_RATELIMIT_AUTH_EMAIL",
        "HA_RATELIMIT_AI",
        "HA_RATELIMIT_MCP",
        "HA_RATELIMIT_DEFAULT",
        "HA_INTEGRATION_PROXY_RATE_LIMIT",
        "HA_INTEGRATION_PROXY_RATE_BURST",
        "HA_INTEGRATION_PROXY_RATE_IP",
        mode="before",
    )
    @classmethod
    def _blank_ratelimit_knob_is_unset(cls, value: object) -> object:
        """Blank §16 ceiling = unset (route default applies).

        The standalone/prod compose files forward unset optional knobs as
        empty strings (``${HA_RATELIMIT_AUTH:-}``); without this the
        default deployment would die at boot on ``int('')`` instead of
        keeping the route defaults. The integration-proxy knobs follow the
        same compose contract.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance"""
    return Settings()


settings = get_settings()


# Dev-only CORS / WS-Origin pattern: any local or LAN origin (localhost,
# 127.0.0.1, RFC1918 ranges). Shared by the CORS middleware and the §10
# WebSocket Origin gate (app.api.v1.endpoints.websockets) so the two
# surfaces never drift.
DEV_LAN_ORIGIN_REGEX = (
    r"^https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+"
    r"|172\.(1[6-9]|2\d|3[0-1])\.\d+\.\d+)(:\d+)?$"
)
