"""Document free-text search: trigram GIN on filename + extracted_text.

W3.0.5 — document search matches ``or_(filename ILIKE, extracted_text ILIKE)``.
A trigram index (``pg_trgm``, already installed by the baseline) serves the
``%term%`` predicate for both columns at the bridge's 3-character minimum.
Reversible: downgrade drops both indexes; no data change.

Revision ID: 0041_document_search_trgm
Revises: 0040_w2_exit_escalation
Create Date: 2026-12-11
"""

from __future__ import annotations

from alembic import op

revision = "0041_document_search_trgm"
down_revision = "0040_w2_exit_escalation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_documents_filename_trgm "
        "ON documents USING GIN (filename gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_documents_extracted_text_trgm "
        "ON documents USING GIN (extracted_text gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_documents_extracted_text_trgm")
    op.execute("DROP INDEX IF EXISTS ix_documents_filename_trgm")
