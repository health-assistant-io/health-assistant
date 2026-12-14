"""Optional persona avatar and tags (plan 87c media/tags extension).

Adds two nullable/defaulted JSON columns to ``ai_personas``:

* ``avatar`` — optional custom image descriptor ``{"data_url": ...}`` or NULL;
* ``tags`` — optional authored label list, default ``[]``.

The columns are bounded and validated by ``app.ai.personas.service``. RLS
inherits from the existing ``ai_personas`` policies, so no policy change is
needed. The migration is SQLite + Postgres compatible: Postgres uses JSONB
with a ``'[]'::jsonb`` default; SQLite uses JSON with ``'[]'``.

Revision ID: 0048_persona_media_tags
Revises: 0047_persona_builtins
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0048_persona_media_tags"
down_revision = "0047_persona_builtins"
branch_labels = None
depends_on = None


def _json_type(bind) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.JSONB(astext_type=sa.Text())
    return sa.JSON()


def upgrade() -> None:
    bind = op.get_bind()
    json_type = _json_type(bind)
    tags_default = sa.text("'[]'::jsonb" if bind.dialect.name == "postgresql" else "'[]'")
    op.add_column("ai_personas", sa.Column("avatar", json_type, nullable=True))
    op.add_column(
        "ai_personas",
        sa.Column("tags", json_type, nullable=False, server_default=tags_default),
    )


def downgrade() -> None:
    op.drop_column("ai_personas", "tags")
    op.drop_column("ai_personas", "avatar")
