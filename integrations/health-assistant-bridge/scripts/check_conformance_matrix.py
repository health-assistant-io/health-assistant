#!/usr/bin/env python3
"""Conformance matrix gate (bridge B1.4).

``schema/conformance-matrix.json`` is the generated component x SDK coverage
record. This gate fails when:

* the matrix count no longer equals ``len(schema["components"])``;
* a component or SDK key disappears;
* any SDK level drops relative to a base revision (``--base``), so coverage
  cannot shrink silently.

The base revision is read read-only with ``git show``; the working tree is
never modified. Without ``--base`` the gate proves structure against the
schema and says so.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

LEVELS = {"L0": 0, "L1": 1, "L2": 2, "L3": 3}
SDKS = ("kotlin", "python", "ts")
SCHEMA_REL = "backend/app/extensions/builtin/health_assistant_bridge/schema"
ROOT = Path(__file__).resolve().parents[3]


def _load(path: Path) -> dict:
    return json.loads(path.read_text())


def _base_matrix(ref: str) -> dict | None:
    rel = f"{SCHEMA_REL}/conformance-matrix.json"
    shown = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{ref}:{rel}"],
        capture_output=True,
        text=True,
    )
    if shown.returncode != 0:
        # A base that predates the artifact (or a hand-run ref) is not a
        # regression threshold; the current structure checks still run.
        return None
    return json.loads(shown.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base",
        help="git revision to compare against (e.g. a pull request base SHA)",
    )
    args = parser.parse_args(argv)

    schema = _load(ROOT / SCHEMA_REL / "bridge-api.schema.json")
    matrix = _load(ROOT / SCHEMA_REL / "conformance-matrix.json")

    components = set(schema["components"])
    failures: list[str] = []

    if matrix.get("componentCount") != len(components):
        failures.append(
            f"matrix componentCount {matrix.get('componentCount')} != "
            f"len(components) {len(components)}"
        )

    rows = matrix.get("components", {})
    missing = sorted(components - set(rows))
    extra = sorted(set(rows) - components)
    if missing:
        failures.append(f"components missing from the matrix: {missing}")
    if extra:
        failures.append(f"matrix rows with no schema component: {extra}")

    for name, levels in rows.items():
        for sdk in SDKS:
            if sdk not in levels:
                failures.append(f"{name}: no {sdk} level")
            elif levels[sdk] not in LEVELS:
                failures.append(f"{name}: unknown {sdk} level {levels[sdk]!r}")

    compared = False
    if args.base:
        previous = _base_matrix(args.base)
        if previous is None:
            print(f"matrix: no base artifact at {args.base} — structure only")
        else:
            compared = True
            for name, old_levels in previous.get("components", {}).items():
                if name not in rows:
                    failures.append(f"{name}: component dropped since {args.base}")
                    continue
                for sdk in SDKS:
                    old = LEVELS.get(old_levels.get(sdk))
                    new = LEVELS.get(rows[name].get(sdk))
                    if old is None or new is None:
                        continue
                    if new < old:
                        failures.append(
                            f"{name}: {sdk} level regressed {old_levels[sdk]} -> "
                            f"{rows[name][sdk]} since {args.base}"
                        )

    if failures:
        print("conformance matrix gate FAILED", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1

    suffix = f", no level regressions vs {args.base}" if compared else ""
    print(
        f"conformance matrix OK: {len(components)} components x {len(SDKS)} SDKs"
        f"{suffix}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
