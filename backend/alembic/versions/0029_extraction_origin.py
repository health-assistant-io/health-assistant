"""Add the extraction-origin marker to observations and medications (BUG-007)

Revision ID: 0029_extraction_origin
Revises: 0028_seed_operator_import
Create Date: 2026-12-09

Re-extraction used to delete every observation and medication attached to an
examination, so a user's manual correction was lost on the next pass. Each row
now carries an ``origin`` vocabulary: ``ai`` rows are extraction output and may
be replaced, while ``manual`` / ``verified`` / ``rejected`` rows are user
decisions and are preserved.

Existing rows are classified ``ai`` (the pre-fix behaviour treated every row as
extraction output). ``origin`` is ``NOT NULL`` with a server default so no row
is left ambiguous between upgrade steps.

The vocabulary is the ``ExtractionOrigin`` StrEnum, mirrored as a VARCHAR plus
a CHECK constraint (the shipped non-native-enum shape). The downgrade restores
the previous shape by dropping both columns and constraints.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.models.enums import EXTRACTION_ORIGIN_VALUES, ExtractionOrigin

revision = "0029_extraction_origin"
down_revision = "0028_seed_operator_import"
branch_labels = None
depends_on = None

_TABLES = ("fhir_observations", "fhir_medications")
_ENUM = sa.Enum(
    ExtractionOrigin,
    native_enum=False,
    values_callable=lambda obj: [member.value for member in obj],
)
_ORIGIN_IN = ", ".join(f"'{value}'" for value in EXTRACTION_ORIGIN_VALUES)


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column("origin", _ENUM, nullable=False, server_default=sa.text("'ai'")),
        )
        op.create_check_constraint("origin_vocabulary", table, f"origin IN ({_ORIGIN_IN})")


def downgrade() -> None:
    for table in _TABLES:
        op.drop_constraint("origin_vocabulary", table, type_="check")
        op.drop_column(table, "origin")
