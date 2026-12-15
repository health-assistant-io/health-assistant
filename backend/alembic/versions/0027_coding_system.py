"""Widen the three coding-system enum columns to String(50)

Revision ID: 0027_coding_system
Revises: 0026_default_seed_source_kind
Create Date: 2026-12-03

Plan 80 §5.15 / P2.7: coding systems become app-owned registry data.  The
three columns that still carried the ``codingsystem`` Postgres enum
(``anatomy_structures.standard_system``, ``biomarker_definitions.coding_system``
and ``clinical_events.coding_system``) are widened to ``String(50)`` so any
registered id is storable.  Existing values are **unchanged**: the legacy
uppercase enum names stay in place and the model's ``CodingSystemType`` maps
them back to lowercase registry ids on read.

The enum type is dropped after the last column stops using it.  The downgrade
recreates it and casts the columns back; it fails if the table holds a
system the three-value enum cannot represent, which is the honest boundary of
a widening migration (delete or remap those rows before downgrading).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0027_coding_system"
down_revision = "0026_default_seed_source_kind"
branch_labels = None
depends_on = None

_ENUM = sa.Enum("LOINC", "SNOMED", "CUSTOM", name="codingsystem")

# (table, column, nullable) — the three columns that shared the enum type.
_COLUMNS = (
    ("anatomy_structures", "standard_system", True),
    ("biomarker_definitions", "coding_system", False),
    ("clinical_events", "coding_system", True),
)


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    for table, column, nullable in _COLUMNS:
        if is_postgres:
            op.alter_column(
                table,
                column,
                existing_type=_ENUM,
                type_=sa.String(length=50),
                existing_nullable=nullable,
                postgresql_using=f"{column}::text",
            )
        else:
            with op.batch_alter_table(table) as batch:
                batch.alter_column(
                    column,
                    existing_type=_ENUM,
                    type_=sa.String(length=50),
                    existing_nullable=nullable,
                )
    if is_postgres:
        _ENUM.drop(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    if is_postgres:
        _ENUM.create(bind, checkfirst=True)
    for table, column, nullable in _COLUMNS:
        if is_postgres:
            op.alter_column(
                table,
                column,
                existing_type=sa.String(length=50),
                type_=_ENUM,
                existing_nullable=nullable,
                postgresql_using=f"{column}::codingsystem",
            )
        else:
            with op.batch_alter_table(table) as batch:
                batch.alter_column(
                    column,
                    existing_type=sa.String(length=50),
                    type_=_ENUM,
                    existing_nullable=nullable,
                )
