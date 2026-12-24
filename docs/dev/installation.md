# Install Health Assistant on a server

Use Linux with a non-root account, Bash 4+, curl, tar, sha256sum or shasum, 8 GB RAM, Python 3 and OpenSSL. Run `docker info` and `docker compose version` without sudo before starting. Use Compose v2. Allow network access for release files and container images.

| Choose one method | What it does |
| --- | --- |
| [GitHub download](#release-installer) | Installs the stable release with pinned images |
| [Website download](#website-download) | Downloads the same script through Neuronection |
| [Git checkout](#git-checkout) | Lets you review the bootstrap before installing the release |
| [Manual Compose](#manual-compose) | Lets you manage credentials and containers yourself |

Start in a fresh directory. Stop if a command fails. For an existing installation, see [updates](#updating-a-bundle-install).

## Release installer

```bash
mkdir -p ~/.local/share/neuronection/installers
cd ~/.local/share/neuronection/installers
curl -fLO https://github.com/health-assistant-io/health-assistant/releases/latest/download/health-bootstrap.sh
```

Review the downloaded script. To customize your configuration before startup, use [the optional setup](#configuration-reference-env) instead of the next command.

```bash
bash health-bootstrap.sh -- --bind 127.0.0.1 --app-url http://127.0.0.1:8090
```

The installer verifies the release bundle, generates credentials and starts the app in `~/health-assistant`. Continue to [check the first start](#check-the-first-start).

## Website download

Replace the download in the release instructions with this command from the installers folder. Then review and run the saved script as above.

```bash
curl -fL https://neuronection.com/install/health.sh -o health-bootstrap.sh
```

## Git checkout

Run these commands where you want to keep the installer source. The shallow clone contains the latest snapshot. Review `scripts/bootstrap.sh` before running it.

```bash
git clone --depth 1 https://github.com/health-assistant-io/health-assistant.git health-setup
cd health-setup
```

```bash
chmod +x scripts/bootstrap.sh
./scripts/bootstrap.sh -- --bind 127.0.0.1 --app-url http://127.0.0.1:8090
```

This installs the latest stable release separately in `~/health-assistant`. Continue to [check the first start](#check-the-first-start).

## Configuration reference (.env)

From the installers folder, prepare the release without starting containers.

```bash
bash health-bootstrap.sh -- --bind 127.0.0.1 --app-url http://127.0.0.1:8090 --env-only
```

Edit `~/health-assistant/.env`. If you change `HTTP_PORT`, update `APP_URL` to match the URL you will open. Preserve the generated secrets and image pins. Then start the app.

```bash
cd ~/health-assistant
bash scripts/install.sh
```

## Manual Compose

Use a checkout matching the image release. The standalone file pulls prebuilt images. Do not overwrite an existing `.env` or reuse an existing installation directory.

```bash
git clone https://github.com/health-assistant-io/health-assistant.git health-source
cd health-source
```

Copy the server template from the checkout root and protect the file.

```bash
umask 077
cp .env.example .env
```

Set `APP_URL=http://127.0.0.1:8090`, `HTTP_BIND=127.0.0.1`, `HTTP_PORT=8090` and leave `SETUP_TOKEN_MODE=log` for the standalone stack. Set `IMAGE_TAG` to a matching published image tag, using the [registry instructions](../user/install.md#container-images--custom-registries). Leaving it empty can pull a moving image. Keep demo mode disabled and remove the sample demo credentials.

Set independent values for `HA_SESSION_KEY`, `HA_REFRESH_KEY`, `POSTGRES_PASSWORD`, `HA_DB_PASSWORD`, `REDIS_PASSWORD`, and `FLOWER_PASSWORD`. Generate the Web Push keys and configure `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` and `VAPID_ADMIN_EMAIL` using the [security checklist](../user/install.md#security-checklist). The database owner and application passwords must differ.

Run this once for each password, token and signing key. Keep the results private.

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Generate a separate Fernet key for `HA_DATA_KEY`.

```bash
python3 -c 'import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
```

Save `.env`, validate the stack and start it. The migration service must finish before the app can serve requests.

```bash
docker compose --env-file .env -f docker/docker-compose.standalone.yml config --quiet
docker compose --env-file .env -f docker/docker-compose.standalone.yml up -d
```

## Check the first start

On the server, expect HTTP 200 after migrations complete. Replace 8090 throughout if you chose a different port.

```bash
curl -fsS -i http://127.0.0.1:8090/ready
```

## Connect to the server

On the host, open <http://127.0.0.1:8090>. For remote access, run this on your computer with your SSH login and keep it open. Visit the same address locally.

```bash
ssh -N -L 8090:127.0.0.1:8090 user@server
```

## First administrator

Open <http://127.0.0.1:8090/setup> using your configured port. Create the first administrator and organization before sharing access. After the account is created you continue directly into the guided setup checklist, including the **Install the catalog** step.

**Standalone Compose in v0.18.0 and earlier** uses the backend's default log mode. The installer writes a token to `.env`, but the Compose file does not forward the two setup variables to the backend. The link printed by the installer can therefore contain a different token.

From the installation directory, privately check the latest backend startup log for **FIRST-RUN SETUP REQUIRED**. Enter the token from the current boot in the wizard. Never paste the output in an issue or support chat.

```bash
docker compose --env-file .env -f docker/docker-compose.standalone.yml logs backend
```

For deployments that explicitly forward both setup variables, follow the [setup-token modes](../user/install.md#setup-token-modes) for your configuration.

## Reverse proxy (bring your own)

For public access, terminate HTTPS at the proxy and set `APP_URL` to your public HTTPS address. On the same host, forward to `http://127.0.0.1:8090`. Recreate the containers after changing settings. Follow the [TLS checklist](../user/install.md#tls) before inviting users.

## Updating a bundle install

Back up first. Follow the [release updates](../user/install.md#updates) instructions for a release installation. For manual Compose, keep the same working directory, credentials and data volumes when updating the checkout and images.

## Backups

Store `.env` privately with the database and file backups. Follow the [backup and migration guide](../user/backup-and-migration.md) and test a restore before relying on it.

## Troubleshooting

If startup stalls, run these from the installation directory. Check migration status, credentials and port conflicts. Redact personal data and secrets before sharing logs.

```bash
docker compose --env-file .env -f docker/docker-compose.standalone.yml ps -a
docker compose --env-file .env -f docker/docker-compose.standalone.yml logs --tail=80 migrate
```

See [installation troubleshooting](../user/install.md#troubleshooting) for additional help.
