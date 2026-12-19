"""Origin-closure contract fixtures for the standalone gateway and deploy.

These tests pin the local, no-credential P0 code boundary: the standalone
gateway binds loopback by default, the installer persists HTTP_BIND and
publishes on all interfaces only through an explicit non-loopback bind, and
the deploy workflow writes the loopback bind plus refuses to deploy without a
single-line external ``origin_closed`` attestation. The deploy gate validates
presence/format only; the real outside-vantage probe and its freshness remain
external and are never fabricated by these tests.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import textwrap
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


def test_compose_defaults_gateway_to_loopback():
    compose = COMPOSE.read_text(encoding="utf-8")
    assert '"${HTTP_BIND:-127.0.0.1}:${HTTP_PORT:-8090}:80"' in compose
    assert '"${HTTP_BIND:-0.0.0.0}' not in compose
    assert "127.0.0.1" in compose


def test_docker_compose_render_keeps_every_published_port_on_loopback():
    if shutil.which("docker") is None:
        return
    env = os.environ.copy()
    for key in ("HTTP_BIND", "COMPOSE_FILE", "COMPOSE_PROFILES"):
        env.pop(key, None)
    version = subprocess.run(
        ["docker", "compose", "version"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if version.returncode != 0:
        return
    env.update(
        {
            "HA_SESSION_KEY": "x",
            "HA_REFRESH_KEY": "x",
            "HA_DATA_KEY": "x",
            "HA_DB_PASSWORD": "x",
            "POSTGRES_PASSWORD": "x",
            "REDIS_PASSWORD": "x",
            "FLOWER_PASSWORD": "x",
            "VAPID_PUBLIC_KEY": "x",
            "VAPID_PRIVATE_KEY": "x",
        }
    )
    rendered = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "config", "--format", "json"],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert rendered.returncode == 0, rendered.stderr
    model = json.loads(rendered.stdout)
    publishes = [
        port
        for service in model.get("services", {}).values()
        for port in service.get("ports", [])
        if port.get("published")
    ]
    assert publishes
    assert {port.get("host_ip") for port in publishes} == {"127.0.0.1"}


def test_install_defaults_to_loopback_persists_and_supports_explicit_bind():
    install = INSTALL.read_text(encoding="utf-8")
    assert "--bind 0.0.0.0" in install
    assert '[ -n "$HTTP_BIND" ] || HTTP_BIND="127.0.0.1"' in install
    assert '[ -n "$HTTP_BIND" ] || HTTP_BIND="0.0.0.0"' not in install
    assert 'if [ "$HTTP_BIND" != "$(env_value HTTP_BIND \'\')" ]; then' in install
    # Persistence is unconditional; the previous installer gated it on
    # explicit argument/env input.
    assert 'if [ -n "$BIND_ARG" ] || [ -n "${HEALTH_HTTP_BIND:-}" ]; then' not in install

    env_example = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "HTTP_BIND=127.0.0.1" in env_example
    assert "HTTP_BIND=0.0.0.0" not in env_example

    # installer.json stays the canonical generated projection (no hand edits);
    # the explicit public opt-in is the existing --bind flag exercised below.
    installer = json.loads(INSTALLER_JSON.read_text(encoding="utf-8"))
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
    if os.geteuid() == 0:
        env["ALLOW_ROOT"] = "1"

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
    result = run("--env-only", "--bind", "0.0.0.0", "--no-token")
    assert result.returncode == 0, result.stderr + result.stdout
    assert env_var("HTTP_BIND") == "0.0.0.0"
    result = run("--env-only", "--no-token")
    assert result.returncode == 0, result.stderr + result.stdout
    assert env_var("HTTP_BIND") == "0.0.0.0"

    # Explicit loopback bind works.
    result = run("--env-only", "--bind", "127.0.0.1", "--no-token")
    assert result.returncode == 0, result.stderr + result.stdout
    assert env_var("HTTP_BIND") == "127.0.0.1"


def _deploy_config_run_block() -> str:
    """Extract the executable deploy-config gate step from the real workflow."""
    lines = DEPLOY_WORKFLOW.read_text(encoding="utf-8").splitlines()
    in_step = False
    in_run = False
    raw: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped == "- name: Check which secrets are configured":
            in_step = True
            continue
        if in_step and not in_run and stripped == "run: |":
            in_run = True
            continue
        if in_run:
            if line.startswith("          "):
                raw.append(line[10:])
            elif stripped:
                break
    assert raw, "deploy-config gate run block not found"
    return textwrap.dedent("\n".join(raw))


def _run_deploy_config_gate(
    tmp_path: Path,
    *,
    registry_host: str = "registry.example",
    registry_token: str = "token",
    vm_host: str = "deploy.example",
    ssh_key: str = "key",
    ha_db_password: str = "app-secret",
    evidence: str = ORIGIN_CLOSED_EVIDENCE_FIXTURE,
) -> tuple[subprocess.CompletedProcess[str], str]:
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "GITHUB_OUTPUT": str(output),
            "REGISTRY_HOST": registry_host,
            "REGISTRY_TOKEN": registry_token,
            "VM_HOST": vm_host,
            "SSH_PRIVATE_KEY": ssh_key,
            "HA_DB_PASSWORD": ha_db_password,
            "ORIGIN_CLOSED_EVIDENCE": evidence,
        }
    )
    result = subprocess.run(
        ["bash", "-c", _deploy_config_run_block()],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    return result, output.read_text(encoding="utf-8")


def test_deploy_workflow_writes_loopback_and_fails_closed_without_origin_evidence(tmp_path):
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
    assert "export HTTP_BIND=127.0.0.1" in deploy
    assert "docker compose -f docker-compose.standalone.yml config --format json" in deploy
    assert ".deploy-env-written" in deploy

    # Execute the actual deploy-config gate block with contract fixtures.
    ok, output = _run_deploy_config_gate(tmp_path)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "registry=true" in output
    assert "deploy=true" in output

    # No deploy credentials => deploy=false, no external evidence required.
    skipped, output = _run_deploy_config_gate(tmp_path, vm_host="", ssh_key="", evidence="")
    assert skipped.returncode == 0, skipped.stdout + skipped.stderr
    assert "deploy=false" in output

    # A deploy-capable repo fails closed before build/SSH on missing DB
    # password or missing/malformed origin evidence.
    missing_db, output = _run_deploy_config_gate(tmp_path, ha_db_password="")
    assert missing_db.returncode != 0
    assert "deploy=true" not in output

    missing_evidence, output = _run_deploy_config_gate(tmp_path, evidence="")
    assert missing_evidence.returncode != 0
    assert "ORIGIN_CLOSED_EVIDENCE is not set" in (
        missing_evidence.stdout + missing_evidence.stderr
    )
    assert "deploy=true" not in output

    invalid_values = [
        "origin_closed=fail:outside-vantage",
        "origin_closed=pass:",
        "origin_closed=pass",
        "pass:outside-vantage",
        " origin_closed=pass:outside-vantage",
        "origin_closed=pass:outside-vantage\n",
        "origin_closed=pass:a\norigin_closed=pass:b",
        "origin_closed=pass:a\r\n",
        "origin_closed=pass:outside vantage",
        "origin_closed=pass:$(touch /tmp/pwned)",
    ]
    for value in invalid_values:
        result, output = _run_deploy_config_gate(tmp_path, evidence=value)
        assert result.returncode != 0, f"gate accepted invalid value {value!r}"
        assert "deploy=true" not in output, value

    accepted_values = [
        ORIGIN_CLOSED_EVIDENCE_FIXTURE,
        "origin_closed=pass:outside-vantage",
        "origin_closed=pass:https://evidence.example/probe/123",
        "origin_closed=pass:2026-12-19T00:00:00Z:probe_001",
    ]
    for value in accepted_values:
        result, output = _run_deploy_config_gate(tmp_path, evidence=value)
        assert result.returncode == 0, f"{value!r}: {result.stdout}{result.stderr}"
        assert "deploy=true" in output
