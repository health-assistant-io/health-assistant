"""seed_sources.operator_import: per-source licence-allowlist waiver

Revision ID: 0028_seed_operator_import
Revises: 0027_coding_system
Create Date: 2026-12-06

Plan 80 §9.1: an operator may import their own catalogue (an affiliate or
proprietary formulary) whose licence is outside the public pack allowlist.
The waiver is a fact of one source, not a global mode: only a SYSTEM_ADMIN
may set it, and only for a system-scope ``file`` or ``git`` source — never
for the ``default`` lane and never for a tenant overlay. The validator keeps
every other law (path safety, digests, caps) and still requires
``notices[]``/``third_party[]`` whenever the waiver is used.

The CHECK mirrors the service rule at the table boundary. Existing rows keep
``false`` (the server default), so nothing is reclassified by the upgrade.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0028_seed_operator_import"
down_revision = "0027_coding_system"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "seed_sources",
        sa.Column(
            "operator_import",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_check_constraint(
        "operator_import_scope_kind",
        "seed_sources",
        "NOT operator_import OR (scope = 'system' AND (kind = 'file' OR kind = 'git'))",
    )


def downgrade() -> None:
    op.drop_constraint("operator_import_scope_kind", "seed_sources", type_="check")
    op.drop_column("seed_sources", "operator_import")
