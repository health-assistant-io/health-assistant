#!/usr/bin/env python3
"""Validate a seed-repository index and write/check the app-shipped snapshot.

The data repository (``health-assistant-io/health-assistant-seeds``) publishes a root
``seed-repo.json``; the app ships a small snapshot under
``backend/data/seed_repo/official-snapshot.json`` so the Sources page can offer
the official pack with **no boot fetch**. This writer is the only tool that
creates that snapshot from an index.

Usage (from ``backend/``)::

    python scripts/sync_official_index.py \
        --index ../health-assistant-seeds \
        --repository https://github.com/health-assistant-io/health-assistant-seeds \
        --tag v2026.12.03 \
        --commit <40-hex sha>

    # Release/CI: fail when the committed snapshot drifted from the index.
    python scripts/sync_official_index.py --check ... --index ... --repository ... \
        --tag ... --commit ...

It never fetches: the operator/release job checks the tag out first (the image
build already does this for the lock), then runs this script. A malformed
index, a duplicate pack, a wrong digest shape or a provisional snapshot in
``--check`` mode exits non-zero; nothing is written on a failure.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.seed import official_index


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--index",
        required=True,
        help="checked-out seed repository root (or its seed-repo.json)",
    )
    parser.add_argument("--repository", help="https repository URL (required to write)")
    parser.add_argument("--tag", help="release tag vYYYY.MM.DD[.N] (required to write)")
    parser.add_argument("--commit", help="resolved 40-hex commit (required to write)")
    parser.add_argument(
        "--out",
        type=Path,
        default=official_index.snapshot_path(),
        help="snapshot path (default: backend/data/seed_repo/official-snapshot.json)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed snapshot equals the index + pins; never writes",
    )
    parser.add_argument(
        "--provisional",
        action="store_true",
        help="mark a write provisional (refused by --check unless --allow-provisional)",
    )
    parser.add_argument(
        "--allow-provisional",
        action="store_true",
        help="accept a provisional snapshot in --check mode (local/dev only)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the snapshot, write nothing")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    return parser


def build(
    index_path: Path,
    *,
    repository: str,
    tag: str,
    commit: str,
    provisional: bool = False,
) -> dict:
    """Load + validate the index and build the deterministic snapshot."""
    index = official_index.load_repo_index(index_path)
    return official_index.build_snapshot(
        index,
        repository=repository,
        tag=tag,
        commit=commit,
        provisional=provisional,
    )


def _canonical(snapshot: dict) -> str:
    return json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.check:
            if not args.repository or not args.tag or not args.commit:
                raise official_index.SeedIndexError(
                    "SNAPSHOT_INVALID", "--check needs --repository, --tag and --commit"
                )
            committed = official_index.load_official_snapshot(args.out)
            if committed is None:
                print(f"snapshot: MISSING — {args.out}", file=sys.stderr)
                return 1
            if committed.get("provisional") and not args.allow_provisional:
                print(
                    "snapshot: PROVISIONAL — the release/CI check refuses a provisional snapshot",
                    file=sys.stderr,
                )
                return 1
            expected = build(
                args.index,
                repository=args.repository,
                tag=args.tag,
                commit=args.commit,
                provisional=bool(committed.get("provisional")),
            )
            if _canonical(committed) != _canonical(expected):
                print(
                    "snapshot: DRIFT — the committed snapshot does not match the index + pins",
                    file=sys.stderr,
                )
                return 1
            print(f"snapshot: OK — {args.out}")
            return 0

        if not args.repository or not args.tag or not args.commit:
            raise official_index.SeedIndexError(
                "SNAPSHOT_INVALID", "writing a snapshot needs --repository, --tag and --commit"
            )
        snapshot = build(
            args.index,
            repository=args.repository,
            tag=args.tag,
            commit=args.commit,
            provisional=args.provisional,
        )
        official_index.validate_snapshot(snapshot)
        text = json.dumps(snapshot, indent=2, sort_keys=False, ensure_ascii=False) + "\n"
        if args.json:
            print(json.dumps(snapshot, indent=2, sort_keys=False, ensure_ascii=False))
        if args.dry_run:
            if not args.json:
                print(text)
            print(f"snapshot: DRY RUN — would write {args.out}", file=sys.stderr)
            return 0
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"snapshot: WROTE — {args.out} ({len(snapshot['packs'])} pack(s))", file=sys.stderr)
        return 0
    except (official_index.SeedIndexError, OSError, json.JSONDecodeError) as exc:
        print(f"snapshot: FAIL — {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
