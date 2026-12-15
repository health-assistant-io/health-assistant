"""The retired in-repo catalog copy cannot come back (plan 80 P2.3).

The published seeds repository is the catalog's one authoring home; the app
keeps only the lock and the image-baked bundle. Two guards:

* the directory must not exist (a recreated temporary/working copy fails here);
* tracked files must not reference it (the changelog keeps its history; this
  checker and the fixture README describe the retirement without naming the
  retired path as a location).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent

# Assembled so this checker's own pattern literal is not a reference to scan.
_FORBIDDEN = "data" + "/" + "seeds"

# The changelog keeps historical release notes; this checker is the rule.
_ALLOWED = {
    "CHANGELOG.md",
    "backend/tests/test_no_seed_authoring_copy.py",
}

# The frozen fixture is the only in-repo catalog copy, and it is a test asset
# (not the retired authoring tree).
_FIXTURE_PREFIX = "backend/tests/fixtures/seed_catalog/"


def _tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.splitlines()


def test_retired_seed_directory_does_not_exist():
    assert not (BACKEND_ROOT / "data" / "seeds").exists(), (
        "backend/data/seeds exists again — the catalog's one authoring home is "
        "the seeds repository; delete the copy (see plan 80 P2.3)"
    )


def test_no_tracked_file_references_the_retired_path():
    offenders: list[str] = []
    for rel in _tracked_files():
        if rel in _ALLOWED or rel.startswith(_FIXTURE_PREFIX):
            continue
        path = REPO_ROOT / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _FORBIDDEN in text:
            offenders.append(rel)
    assert not offenders, (
        "tracked files still reference the retired in-repo catalog path "
        f"({_FORBIDDEN}): {offenders} — resolve through seed_content_home instead"
    )
