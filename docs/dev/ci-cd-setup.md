# Health Assistant — CI/CD Pipeline Setup

How the project's continuous integration and delivery work: what runs on the public GitHub mirror, and the reference self-hosted Gitea pipeline that deploys a real instance.

---

## 1. GitHub workflows (public mirror)

Every push to `main` on GitHub runs the workflows in `.github/workflows/`:

| Workflow | What it does |
|---|---|
| **Test suite** (`test.yml`, reusable) | Backend pytest (Python 3.12, Postgres + Redis service containers) + frontend vitest, lint & build. |
| **Docker Build and Publish** (`docker-publish.yml`) | Builds backend + frontend images and publishes them to `ghcr.io` on `main` and semver tags. The two publish jobs expose their pushed digests as the `image-digests` artifact. |
| **Create GitHub Release** (`release.yml`) | On `vX.Y.Z` tags: creates a GitHub Release with notes extracted from the matching `CHANGELOG.md` section, gated on the tag's own image publish pipeline (`CI gate (same SHA)` — a 60-minute robust wait inside a 75-minute job ceiling, so slow-but-green backend/contract runs can never fail a release spuriously), then attaches the source-free deploy bundle (`health-compose-v<version>.tar.gz` from `scripts/build-deploy-bundle.sh`), `manifest.json` (product/version/commit + both image digests + bundle SHA + SHA256SUMS) and `SHA256SUMS`. |
| **Security Scan** (`security-scan.yml`) | Dependency vulnerability scanning on `main` and PRs. |
| **BYOK setup contract** / **AI architecture alignment** / **Cross-repo conventions** | Contract gates (`byok-contract.yml`, `ai-alignment.yml`, `family-convergence.yml`): the one-click AI provider setup contract, AI architecture rules, and shared conventions. `family-convergence.yml` also runs the repo-specific no-legacy gate (`scripts/check-no-legacy.sh` + its self-test): zero-importer components, one pnpm lockfile, documented counts, retired shapes, deleted surfaces, one service-worker registration and a real 404, and the retired `supports_*` probe vocabulary. |

Releases are cut with `scripts/version_manager.py` — see the changelog-first flow in `CHANGELOG.md`; images and GitHub Releases publish only when a release is explicitly pushed.

### Action pinning policy

Every external action reference is pinned to a **full 40-character commit SHA** with the intended version in a trailing comment:

```yaml
uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
```

Tags are mutable: a compromised or retargeted `v4` would run different code inside CI with the repository token, secrets, and checkout. A commit SHA cannot be moved. Local composite actions (`uses: ./.github/actions/...`) stay path references because they are part of the checked-out commit.

- **Who updates what:** Dependabot already watches the `github-actions` ecosystem (`.github/dependabot.yml`, weekly) and opens PRs that bump both the SHA and the version comment. Review the diff as you would a dependency bump; do not auto-merge action updates.
- **Gitea:** `.gitea/workflows/deploy.yml` is outside GitHub Dependabot, so its pins are bumped manually — especially `appleboy/ssh-action` / `appleboy/scp-action`, which receive `SSH_PRIVATE_KEY`.
- **Do not "simplify" these back to tags.** The history is a supply-chain fix (audit 2026-11); `actionlint` / `zizmor` are the recommended workflow linters if the workflow set grows.

---

## 2. The self-hosted Gitea deploy pipeline (reference topology)

The same repository is mirrored to a self-hosted Gitea instance, where `.gitea/workflows/deploy.yml` builds and deploys a real instance on every push to `main` (a separate `test` branch deploys a fully isolated stack on the same host). Five stages:

```mermaid
flowchart TD
    A[test-backend] --> C[build-and-push]
    B[test-frontend] --> C
    C --> D[deploy]
```

1. **`test-backend`** — starts Postgres (TimescaleDB) and Redis via `docker run` on the job's own network (the runner's `services:` DNS aliases are unreliable, so siblings are started explicitly with `--network-alias`), installs dependencies with **uv** (`uv sync --frozen`), and runs the pytest suite. The locked workspace includes the shared [`neuronection-auth-kit`](https://github.com/neuronection/auth-kit) as a git-SHA-pinned dependency, so install steps (CI and Docker image builds) need network access to `github.com`.
2. **`test-frontend`** — `pnpm install --frozen-lockfile` (the one lockfile is `frontend/pnpm-lock.yaml`), the vitest suite (`pnpm exec vitest run`), lint, and a production build check. The `test-backend` job additionally runs the repo-specific no-legacy gate.
3. **`build-and-push`** — builds both images with the host's Docker daemon and pushes them to the Gitea container registry (floating tag `latest`/`test` + the commit SHA).
4. **`deploy`** — SSHes to the target server, writes `.env` from repo secrets (0600 under `umask 077`, previous file kept as `.env.prev` for the failure rollback and manual restore), copies `docker-compose.standalone.yml` + DB init scripts, pre-flights the app DB credential (`HA_DB_PASSWORD`: non-empty, distinct from `POSTGRES_PASSWORD`, URL-safe) and the PG major on the existing data volume **before** the stack is touched, brings the stack up, and runs `alembic upgrade head`. A failure restores `.env.prev` and the previous image digests. The job cannot be cancelled mid-deploy (`cancel-in-progress: false`) and is bounded by `timeout-minutes`. The `deploy-config` gate also fails closed when `ORIGIN_CLOSED_EVIDENCE` is missing or malformed, and the generated `.env` writes `HTTP_BIND=127.0.0.1`; the public edge is the tunnel/reverse proxy, not a direct origin port.
5. The standalone stack exposes a single published port — the bundled nginx gateway (`${HTTP_PORT:-8090}` in compose; the deploy derives the host port from `APP_URL`), published on loopback (`HTTP_BIND=127.0.0.1` by default) — which also routes Flower at `/flower/` behind basic auth. Backend/frontend/Flower ports are bound to loopback only.

### Required Gitea repository secrets

| Secret | Description |
| :--- | :--- |
| **`REGISTRY_HOST`** | Registry domain without protocol or trailing slash. |
| **`REGISTRY_TOKEN`** | PAT with `write:packages` / `read:packages`. |
| **`VM_HOST`** / **`VM_PORT`** | Deploy target host + SSH port. |
| **`SSH_PRIVATE_KEY`** | SSH key authorized for the `deploy` user. |
| **`APP_URL`** | Canonical public origin (drives CORS, TrustedHost, OAuth issuer). Optional: `FRONTEND_URL`, `HTTP_PORT` for front-proxy topologies. |
| **`ORIGIN_CLOSED_EVIDENCE`** | **Required for deploy:** external outside-vantage origin-closure attestation in the closed single-line form `origin_closed=pass:<reference>` (for example `origin_closed=pass:outside-vantage:2026-12-19T00:00:00Z:probe-001`). Missing, multiline or malformed evidence fails the deploy-config gate before any build or SSH. The gate checks presence/format only; an operator must run the real outside-vantage probe and keep freshness/evidence review external. A local 4xx check is not sufficient. |
| **`HA_SESSION_KEY`** / **`HA_REFRESH_KEY`** / **`HA_DATA_KEY`** | Per-purpose signing + at-rest keys (independent values; see the install security checklist). Optional `HA_DATA_KEY_PREVIOUS` for rotation. |
| **`POSTGRES_DB`** / **`POSTGRES_USER`** / **`POSTGRES_PASSWORD`** | Database name, owner role (DDL) and its password. |
| **`HA_DB_PASSWORD`** | App (DML) role password for the two-role split (owner vs app) — **required** (compose refuses to start without it). Choose a strong, distinct, URL-safe value: `[A-Za-z0-9._~-]` only, because it is interpolated unencoded into `HA_DATABASE_URL`; it must differ from `POSTGRES_PASSWORD`. It does **not** have to match the role's current password: `provision_db pre` re-syncs the app role to this value on every deploy, and on a fresh volume the role is created from it (`POSTGRES_APP_PASSWORD`). Rotate by changing the secret and re-running the deploy. |
| **`REDIS_PASSWORD`** | Required — Redis runs with `requirepass`. |
| **`FLOWER_USER`** / **`FLOWER_PASSWORD`** | Flower basic auth. |
| **`VAPID_PUBLIC_KEY`** / **`VAPID_PRIVATE_KEY`** / **`VAPID_ADMIN_EMAIL`** | Web Push (required in production). |
| **`HA_TRUSTED_PROXY_COUNT`** | Reverse-proxy hops for rate-limit identity (default `1`). |
| **`OPENAI_API_KEY`** *(optional)* + `OPENAI_API_BASE` / `OPENAI_MODEL` / `OCR_PROVIDER` | Default AI provider for OCR/extraction. |
| **`SMTP_*`** *(optional)* | Outbound mail. |
| **`TEST_*`** *(optional)* | Per-branch overrides for the isolated test stack (deploy path, ports). |

---

## 3. Self-hosted runner configuration (`config.yaml`)

### A. Pin the runner image to Docker Hub & enable concurrency

By default the runner pulls job containers from `docker.gitea.com/runner-images`, which times out from some networks. Map the `runs-on` labels to the identical image mirrored on Docker Hub and set job capacity:

```yaml
runner:
  capacity: 2  # lets test-backend and test-frontend run at the same time
  labels:
    - "ubuntu-latest:docker://gitea/runner-images:ubuntu-latest"
    - "ubuntu-22.04:docker://gitea/runner-images:ubuntu-latest"
    - "ubuntu-24.04:docker://gitea/runner-images:ubuntu-latest"
```

Edit the `config.yaml` mounted into your runner container, restart it, and pre-pull once so the first job isn't gated on the registry. The deploy workflow also pins the image per-job via `container:` blocks, so it keeps working even before this runner-side change (defense in depth).

### B. Network & sibling container DNS resolution

So spawned job containers resolve your local domain names without timeout errors:

```yaml
container:
  network: "gitea-runner_default"  # the Docker network of your runner container
  options: "--add-host=gitea.example.com:host-gateway"  # your Gitea domain
```

### C. Enable actions caching (setup steps drop from minutes to seconds)

```yaml
cache:
  enabled: true
  host: "runner"  # matches the service name in the runner's docker-compose
```

---

## 4. Reverse proxy (nginx) requirements for large image pushes

If Gitea runs behind nginx, disable request buffering and raise timeouts, or large Docker layers fail to push:

```nginx
location / {
    client_max_body_size 512M;
    proxy_request_buffering off;
    proxy_buffering off;
    proxy_read_timeout 600s;
    proxy_connect_timeout 600s;
    proxy_send_timeout 600s;
}
```

Reload nginx after saving: `docker compose exec nginx nginx -s reload`.

---

## See also

- [Installation Guide](../user/install.md) — deployment flavors (standalone vs. bring-your-own-proxy), the security checklist, first-run seeding, and updates.
- [Development Guide](development.md) — running the test suite locally.
