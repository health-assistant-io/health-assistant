"""Origin-closure contract fixtures for the standalone gateway and deploy.

These tests pin the local, no-credential P0 code boundary: the standalone
gateway binds loopback by default, the installer persists HTTP_BIND and only
publishes on all interfaces through an explicit flag, and the deploy workflow
writes the loopback bind plus refuses to deploy without external outside-vantage
``origin_closed`` evidence. A fixture string exercises the closed evidence
contract; the real probe/credential remains external and is never fabricated.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_WORKFLOW = REPO_ROOT / ".gitea" / "workflows" / "deploy.yml"
COMPOSE = REPO_ROOT / "docker" / "docker-compose.standalone.yml"
INSTALL = REPO_ROOT / "scripts" / "install.sh"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
INSTALLER_JSON = REPO_ROOT / "installer.json"

# Synthetic contract fixture for the external outside-vantage probe result.
# The real value is supplied only by an operator/CI secret after a real probe.
ORIGIN_CLOSED_EVIDENCE_FIXTURE = "origin_closed=pass:outside-vantage:2026-12-19T00:00:00Z:probe-001"
ORIGIN_CLOSED_EVIDENCE_RE = re.compile(r"^origin_closed=pass:[A-Za-z0-9._~:/=+-]+$")


def test_compose_defaults_gateway_to_loopback():
    compose = COMPOSE.read_text(encoding="utf-8")
    assert '"${HTTP_BIND:-127.0.0.1}:${HTTP_PORT:-8090}:80"' in compose
    assert '"${HTTP_BIND:-0.0.0.0}' not in compose
    assert "127.0.0.1" in compose


def test_install_defaults_to_loopback_persists_and_has_explicit_public_flag():
    install = INSTALL.read_text(encoding="utf-8")
    assert "--public-bind" in install
    assert "PUBLIC_BIND=0" in install
    assert '[ -n "$HTTP_BIND" ] || HTTP_BIND="127.0.0.1"' in install
    assert '[ -n "$HTTP_BIND" ] || HTTP_BIND="0.0.0.0"' not in install
    assert 'if [ "$HTTP_BIND" != "$(env_value HTTP_BIND \'\')" ]; then' in install
    # Persistence is unconditional; the previous installer gated it on
    # explicit argument/env input.
    assert 'if [ -n "$BIND_ARG" ] || [ -n "${HEALTH_HTTP_BIND:-}" ]; then' not in install

    env_example = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "HTTP_BIND=127.0.0.1" in env_example
    assert "HTTP_BIND=0.0.0.0" not in env_example

    installer = json.loads(INSTALLER_JSON.read_text(encoding="utf-8"))
    assert "public-bind" in installer["installFlags"]
    assert "bind" in installer["installFlags"]


def test_install_env_only_behavior_persists_loopback_and_public_flag(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    scripts = bundle / "scripts"
    scripts.mkdir()
    (bundle / "docker").mkdir()
    for name in ("install.sh", "lib-docker.sh", "lib-family.sh", "lib-update.sh"):
        src = REPO_ROOT / "scripts" / name
        if src.is_file():
            shutil.copy2(src, scripts / name)
    shutil.copy2(INSTALLER_JSON, bundle / "installer.json")
    shutil.copy2(ENV_EXAMPLE, bundle / ".env.example")

    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    docker = fakebin / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'case " $* " in\n'
        "  *\" compose version \"*) echo 'Docker Compose version v2.31.0' ;;\n"
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{fakebin}:{env.get('PATH', '')}"
    env["HOME"] = str(tmp_path / "home")
    env["XDG_STATE_HOME"] = str(tmp_path / "state")

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "scripts/install.sh", *args],
            cwd=bundle,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def env_var(name: str) -> str:
        for line in (bundle / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1]
        return ""

    # Existing env without HTTP_BIND gets the loopback default persisted.
    (bundle / ".env").write_text("HTTP_PORT=8090\n", encoding="utf-8")
    result = run("--env-only", "--no-token")
    assert result.returncode == 0, result.stderr + result.stdout
    assert env_var("HTTP_BIND") == "127.0.0.1"

    # Explicit public opt-in persists 0.0.0.0; a later no-input run keeps it.
    result = run("--env-only", "--public-bind", "--no-token")
    assert result.returncode == 0, result.stderr + result.stdout
    assert env_var("HTTP_BIND") == "0.0.0.0"
    result = run("--env-only", "--no-token")
    assert result.returncode == 0, result.stderr + result.stdout
    assert env_var("HTTP_BIND") == "0.0.0.0"

    # Explicit loopback bind works; conflicting flags fail closed.
    result = run("--env-only", "--bind", "127.0.0.1", "--no-token")
    assert result.returncode == 0, result.stderr + result.stdout
    assert env_var("HTTP_BIND") == "127.0.0.1"
    result = run("--env-only", "--bind", "127.0.0.1", "--public-bind")
    assert result.returncode == 1
    assert "--public-bind conflict" in (result.stderr + result.stdout)
    assert env_var("HTTP_BIND") == "127.0.0.1"


def test_deploy_workflow_writes_loopback_and_fails_closed_without_origin_evidence():
    deploy = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    assert "ORIGIN_CLOSED_EVIDENCE: ${{ secrets.ORIGIN_CLOSED_EVIDENCE }}" in deploy
    assert "ORIGIN_CLOSED_EVIDENCE" in deploy
    assert "origin_closed=pass:" in deploy
    assert "Deployment Config Gate: ORIGIN_CLOSED_EVIDENCE is not set" in deploy
    assert "HTTP_BIND=127.0.0.1" in deploy
    assert "grep -qx 'HTTP_BIND=127.0.0.1' .env" in deploy
    # The writer must put the bind in the generated env, not rely on compose's
    # fallback or a one-time manual edit.
    assert "            HTTP_BIND=127.0.0.1\n" in deploy
    # The gate lives in deploy-config before build/SSH and uses a strict
    # contract rather than accepting any non-empty string.
    assert "grep -Eq '^origin_closed=pass:[A-Za-z0-9._~:/=+-]+$'" in deploy


def test_origin_closed_evidence_contract_fixture():
    """Valid/invalid fixtures for the external evidence contract only."""
    assert ORIGIN_CLOSED_EVIDENCE_RE.fullmatch(ORIGIN_CLOSED_EVIDENCE_FIXTURE)
    accepted = [
        "origin_closed=pass:outside-vantage",
        "origin_closed=pass:https://evidence.example/probe/123",
        "origin_closed=pass:2026-12-19T00:00:00Z:probe_001",
    ]
    for value in accepted:
        assert ORIGIN_CLOSED_EVIDENCE_RE.fullmatch(value), value
    rejected = [
        "",
        "origin_closed=fail:outside-vantage",
        "origin_closed=pass:",
        "origin_closed=pass",
        "pass:outside-vantage",
        " origin_closed=pass:outside-vantage",
        "origin_closed=pass:outside-vantage\n",
        "origin_closed=pass:outside vantage",
        "origin_closed=pass:$(touch /tmp/pwned)",
    ]
    for value in rejected:
        assert not ORIGIN_CLOSED_EVIDENCE_RE.fullmatch(value), value
