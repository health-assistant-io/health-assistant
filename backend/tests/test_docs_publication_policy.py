"""Docs publication policy gate — public surfaces stay publication-clean.

2026-10-08 policy: ``docs/`` + ``README.md`` + ``AGENTS.md`` are published
(repo + website nav via ``docs-tree.json``). They carry product/developer
documentation only — no internal-workspace paths, family-governance
citations, internal plan/audit references, or machine/personal identifiers.
Plans, decisions, and maintainer instructions live in the local development
workspace, never in this repository.

Enforced invariants:
- banned-pattern scan over every public surface and the unreleased
  CHANGELOG slice (historical changelog entries are append-only and exempt)
- moved-out docs never reappear under docs/
- docs-tree.json is the family audiences form (user/dev) with unique ids,
  unique confined file paths that exist, audience directories matching the
  audience, and no root README or internal repo-only files listed
- every public page under ``docs/user/`` and ``docs/dev/`` is listed in the
  nav exactly once, nested audience READMEs included; every other docs markdown
  file is an explicit relative-path internal allowlist entry — nothing
  accumulates silently
"""

import json
import re
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
DOCS_DIR = REPO_ROOT / "docs"
DOCS_TREE = DOCS_DIR / "docs-tree.json"

BANNED_PATTERNS: tuple[str, ...] = (
    r"dev/(plans|projects|audits|guidelines|decisions)",
    r"ADR-\d{4}",
    r"\(plan \d+",
    r"plan \d{1,2} [A-Z]\d",
    r"frozen \d{4}-\d{2}-\d{2}",
    r"identity-auth",
    r"ai-features",
    r"family-uniform|family-wide|family dev repo|family convergence",
    r"family-standard|family chat slot|family vocabulary|family min-10",
    r"`(?:backend|frontend|ai-pipeline|clinical-data|integrations|mobile|documentation"
    r"|versioning|seeding|hitl-task-codes?|hitl-task-cards)` §",
    r"home\.arpa|/home/ilias",
)

MOVED_OUT_DOCS = (
    "RELEASE_PROCESS.md",
    "DEVELOPMENT_PLAN.md",
    "STATUS.md",
    "PROJECT_STRUCTURE.md",
    "TASK_DEBUGGING.md",
)

# Repo-only/internal docs under docs/, as explicit paths relative to docs/.
# These are excluded from the public surface scan and from the nav; every
# other markdown file under docs/user/ and docs/dev/ is public and listed once.
INTERNAL_DOCS: frozenset[str] = frozenset(
    {
        "README.md",
        "UI_CAPTURE_PIPELINE.md",
        "dev/security.md",
        "dev/AUTHZ_MATRIX.md",
        "dev/AUTHZ_ROUTE_POLICIES.md",
        "dev/SEED_SOURCES_INTERNAL.md",
    }
)


def _public_surfaces() -> list[Path]:
    surfaces = [
        path
        for path in sorted(DOCS_DIR.rglob("*.md"))
        if path.relative_to(DOCS_DIR).as_posix() not in INTERNAL_DOCS
    ]
    surfaces += [REPO_ROOT / "README.md", REPO_ROOT / "AGENTS.md"]
    return [p for p in surfaces if p.is_file()]


def _load_tree() -> dict:
    return json.loads(DOCS_TREE.read_text(encoding="utf-8"))


def _tree_items(tree: dict) -> list[tuple[dict, dict, dict]]:
    """Every ``(audience, category, item)`` entry in nav order."""
    entries: list[tuple[dict, dict, dict]] = []
    for audience in tree.get("audiences", []):
        for category in audience.get("categories", []):
            for item in category.get("items", []):
                entries.append((audience, category, item))
    return entries


def _nav_files() -> list[str]:
    return [item.get("file") for _, _, item in _tree_items(_load_tree())]


def _unreleased_slice(changelog: str | None = None) -> tuple[str, int]:
    """The unreleased CHANGELOG slice (text, char offset of its heading).

    Anchored to a real ``## [Unreleased]`` heading line — never to the
    backticked mention in the preamble workflow note (a plain ``str.find``
    used to match that mention, so the scanned "slice" was the preamble
    and the actual unreleased section was never scanned).
    """
    if changelog is None:
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(r"^## \[Unreleased\][ \t]*$", changelog, re.MULTILINE)
    if match is None:
        return "", 0
    start = match.start()
    rest = changelog[start:]
    nxt = rest.find("\n## [", 1)
    return (rest if nxt == -1 else rest[:nxt]), start


def test_public_surfaces_contain_no_internal_references():
    failures: list[str] = []
    for path in _public_surfaces():
        text = path.read_text(encoding="utf-8")
        for pattern in BANNED_PATTERNS:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                line = text[: match.start()].count("\n") + 1
                failures.append(f"{path.relative_to(REPO_ROOT)}:{line}: /{pattern}/")
    slice_, start = _unreleased_slice()
    for pattern in BANNED_PATTERNS:
        for match in re.finditer(pattern, slice_, re.IGNORECASE):
            line = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")[
                : start + match.start()
            ].count("\n") + 1
            failures.append(f"CHANGELOG.md:{line}: /{pattern}/ (unreleased)")
    assert not failures, "publication-policy violations:\n" + "\n".join(failures)


def test_moved_out_docs_stay_out():
    for name in MOVED_OUT_DOCS:
        assert not (DOCS_DIR / name).is_file(), f"{name} must not return to docs/"


def test_docs_tree_is_the_audiences_form():
    tree = _load_tree()
    assert tree.get("version") == 1
    assert tree.get("project") == "health-assistant"
    assert isinstance(tree.get("title"), str) and tree["title"].strip()
    assert isinstance(tree.get("description"), str) and tree["description"].strip()
    audiences = tree.get("audiences")
    assert isinstance(audiences, list) and audiences, "docs-tree has no audiences"
    audience_ids = [a.get("id") for a in audiences]
    assert audience_ids == ["user", "dev"]
    assert len(audience_ids) == len(set(audience_ids))
    for audience in audiences:
        assert isinstance(audience.get("title"), str) and audience["title"].strip()
        categories = audience.get("categories")
        assert isinstance(categories, list) and categories, "audience has no categories"
        category_ids = [c.get("id") for c in categories]
        assert len(category_ids) == len(set(category_ids))
        for category in categories:
            assert isinstance(category.get("id"), str) and category["id"].strip()
            assert isinstance(category.get("title"), str) and category["title"].strip()
            assert isinstance(category.get("icon"), str) and category["icon"].strip()
            assert isinstance(category.get("items"), list) and category["items"]


def test_docs_tree_items_are_unique_confined_and_exist():
    tree = _load_tree()
    entries = _tree_items(tree)
    assert entries, "docs-tree exposes no items"
    ids = [item.get("id") for _, _, item in entries]
    dup_ids = sorted({i for i in ids if ids.count(i) > 1})
    assert len(ids) == len(set(ids)), f"duplicate item ids: {dup_ids}"
    files = [item.get("file") for _, _, item in entries]
    dup_files = sorted({f for f in files if files.count(f) > 1})
    assert len(files) == len(set(files)), f"duplicate item files: {dup_files}"

    for audience, _category, item in entries:
        assert isinstance(item.get("title"), str) and item["title"].strip()
        assert isinstance(item.get("description"), str) and item["description"].strip()
        file_ref = item.get("file")
        assert isinstance(file_ref, str) and file_ref, f"item {item.get('id')!r} has no file"
        assert not file_ref.startswith("/"), f"{file_ref} must be relative to docs/"
        assert "\\" not in file_ref, f"{file_ref} must use posix separators"
        assert ".." not in Path(file_ref).parts, f"{file_ref} escapes docs/"
        relative = Path(file_ref)
        assert relative.suffix == ".md", f"{file_ref} is not a markdown file"
        assert relative.as_posix() not in INTERNAL_DOCS, f"{file_ref} is repo-only/internal"
        assert file_ref != "../README.md", "root README is not a docs tree item"
        assert relative.parts[0] == audience["id"], (
            f"item {item['id']!r} in audience {audience['id']!r} lives under {file_ref}"
        )
        resolved = (DOCS_DIR / relative).resolve()
        assert resolved.is_file(), f"docs-tree references missing {file_ref}"
        assert DOCS_DIR.resolve() in resolved.parents, f"{file_ref} escapes docs/"


def test_every_public_page_is_listed_once_and_internal_docs_are_explicit():
    nav = _nav_files()
    assert all(isinstance(f, str) and f for f in nav)
    nav_set = set(nav)

    docs_files = {
        path.relative_to(DOCS_DIR).as_posix(): path for path in sorted(DOCS_DIR.rglob("*.md"))
    }
    public_audience_files = {
        rel for rel in docs_files if rel.startswith("user/") or rel.startswith("dev/")
    }
    # Internal files live under docs/dev/; they are excluded explicitly.
    public_audience_files -= INTERNAL_DOCS
    assert public_audience_files, "no public audience pages found"

    missing = sorted(public_audience_files - nav_set)
    assert not missing, f"public docs missing from docs-tree.json: {missing}"
    extra = sorted(nav_set - public_audience_files)
    assert not extra, f"docs-tree lists non-public or missing pages: {extra}"

    for rel in sorted(docs_files):
        assert rel in nav_set or rel in INTERNAL_DOCS, (
            f"docs/{rel} is neither in docs-tree.json nor on the repo-only allowlist"
        )
    for rel in INTERNAL_DOCS:
        assert not rel.startswith("/") and ".." not in Path(rel).parts
        assert not rel.startswith("user/"), f"user pages are public, not internal: {rel}"


CHANGELOG_WITH_PREAMBLE_MENTION = (
    "# Changelog\n\n"
    "All notable changes are documented here.\n\n"
    "> **Workflow:** every user-facing change adds a line under `## [Unreleased]` at\n"
    "> commit time. At release time, `## [Unreleased]` is renamed to\n"
    "> `## [vX.Y.Z] - YYYY-MM-DD`.\n\n"
    "## [Unreleased]\n\n"
    "### Fixed\n"
    "- repaired the widget\n\n"
    "## [1.2.3] - 2026-10-17\n\n"
    "- historical entry mentioning dev/plans/9 (append-only, exempt)\n"
)


def test_unreleased_slice_anchors_to_heading_not_preamble():
    """A violating unreleased entry must be caught even when the preamble
    prose mentions ``## [Unreleased]`` in backticks before the heading —
    the pre-fix ``str.find`` anchor matched the mention and the scan only
    ever covered the preamble."""
    violating = CHANGELOG_WITH_PREAMBLE_MENTION.replace(
        "- repaired the widget", "- repaired the widget (ADR-0099 follow-up)"
    )
    slice_, start = _unreleased_slice(violating)
    assert slice_.startswith("## [Unreleased]\n")
    assert violating.index("## [Unreleased]\n") == start
    caught = [pattern for pattern in BANNED_PATTERNS if re.search(pattern, slice_, re.IGNORECASE)]
    assert caught, "the violating unreleased entry must be inside the scanned slice"


def test_unreleased_slice_clean_section_passes():
    slice_, _ = _unreleased_slice(CHANGELOG_WITH_PREAMBLE_MENTION)
    for pattern in BANNED_PATTERNS:
        assert not re.search(pattern, slice_, re.IGNORECASE)


def test_unreleased_slice_excludes_released_sections():
    slice_ = _unreleased_slice(CHANGELOG_WITH_PREAMBLE_MENTION)[0]
    assert "1.2.3" not in slice_
    assert "dev/plans/9" not in slice_, "released history is append-only and exempt"


def test_unreleased_slice_without_heading_returns_empty():
    prose_only = "# Changelog\n\n> mentions `## [Unreleased]` in prose only\n"
    assert _unreleased_slice(prose_only) == ("", 0)
