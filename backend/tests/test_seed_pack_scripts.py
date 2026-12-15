"""The seed scripts resolve one authoring home (plan 80 P2.3).

Pins that ``scripts/check-seed-pack.sh`` runs the format/determinism/round-trip
gate against the committed fixture pack offline, and fails on a tampered copy.
The fixture is the source (``SEED_PACK_SOURCE``); the published catalog is
covered by the lock and snapshot gates, not this offline script.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND.parent
FIXTURE = BACKEND / "tests" / "fixtures" / "seed_catalog"
SCRIPT = REPO_ROOT / "scripts" / "check-seed-pack.sh"


def _run(source: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "SEED_PACK_SOURCE": str(source)}
    return subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_check_seed_pack_passes_on_the_fixture():
    result = _run(FIXTURE)
    assert result.returncode == 0, result.stderr
    assert "seed-pack gate: OK" in result.stdout


def test_check_seed_pack_fails_on_a_tampered_copy(tmp_path):
    tampered = tmp_path / "catalog"
    shutil.copytree(FIXTURE, tampered)
    # An unregistered JSON file is refused by the coverage matrix.
    (tampered / "glossary.json").write_text('{"metadata": {}, "items": []}', encoding="utf-8")
    result = _run(tampered)
    assert result.returncode == 1
    assert "FAIL P1" in result.stderr
