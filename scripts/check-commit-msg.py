#!/usr/bin/env python3
"""Validate a conventional commit message with an optional `Plan: NNN` trailer.

Used as a pre-commit `commit-msg` hook (the hook passes the message file), and
as `--message TEXT` for tests. Merge/revert/fixup/squash messages are allowed.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SUBJECT = re.compile(
    r"^(feat|fix|docs|test|chore|refactor|perf|build|ci)(\([^)]+\))?: .+")
PLAN = re.compile(r"^Plan: \d+$")
ALLOWED = re.compile(r"^(Merge |Revert |fixup! |squash! )")


def check(text: str) -> str | None:
    lines = text.strip().splitlines()
    if not lines:
        return "empty commit message"
    subject = lines[0]
    if ALLOWED.match(subject):
        return None
    if not SUBJECT.match(subject):
        return ("subject must match `type(scope): text` with type in "
                "feat|fix|docs|test|chore|refactor|perf|build|ci")
    for line in lines[1:]:
        if line.startswith("Plan:") and not PLAN.match(line):
            return "Plan trailer must be `Plan: NNN`"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?")
    parser.add_argument("--message")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return _self_test()
    if args.message is not None:
        text = args.message
    elif args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    else:
        parser.error("pass a commit-message file or --message")
    problem = check(text)
    if problem:
        print(f"check-commit-msg: {problem}", file=sys.stderr)
        return 1
    return 0


def _self_test() -> int:
    good = [
        "feat(cv): export the one-page template\n\nPlan: 236\n",
        "fix: keep the pin when the source changes\n",
        "docs(dev): document the hooks\n",
        "Merge branch 'main' into feature\n",
    ]
    bad = [
        "",
        "bad message\n",
        "feature: lowercase type is required\n",
        "feat: x\n\nPlan: 236a\n",
    ]
    for text in good:
        if check(text):
            print(f"check-commit-msg self-test: rejected good {text!r}",
                  file=sys.stderr)
            return 1
    for text in bad:
        if not check(text):
            print(f"check-commit-msg self-test: accepted bad {text!r}",
                  file=sys.stderr)
            return 1
    print("check-commit-msg self-test: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
