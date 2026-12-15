"""seed_sources.kind: add the image-backed ``default`` source kind

Revision ID: 0026_default_seed_source_kind
Revises: 0025_document_object_key
Create Date: 2026-12-03

ADR-0078 §1 / plan 80 P2.0+2.1: the image-baked catalog is a ``default``
source (system-only, image-backed) that a SYSTEM_ADMIN installs and then
approves/applies through the normal lane. ``bundled`` was the retired
trusted boot lane; its guards are not reused. The kind column is a
VARCHAR + mirrored CHECK (not a native enum), so this revision widens only
the CHECK.

Downgrade removes the new kind. A downgrade cannot keep ``default`` rows
because the old CHECK refuses the value: those sources (and their versions,
runs and provenance FKs, via the existing cascade) are deleted first.
"""

from __future__ import annotations

from alembic import op

revision = "0026_default_seed_source_kind"
down_revision = "0025_document_object_key"
branch_labels = None
depends_on = None

_OLD_KINDS = ("bundled", "file", "git", "integration", "registry")
_NEW_KINDS = ("default", *_OLD_KINDS)


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.drop_constraint("seed_source_kind", "seed_sources", type_="check")
    op.create_check_constraint("seed_source_kind", "seed_sources", f"kind IN ({_in(_NEW_KINDS)})")


def downgrade() -> None:
    op.execute("DELETE FROM seed_sources WHERE kind = 'default'")
    op.drop_constraint("seed_source_kind", "seed_sources", type_="check")
    op.create_check_constraint("seed_source_kind", "seed_sources", f"kind IN ({_in(_OLD_KINDS)})")
