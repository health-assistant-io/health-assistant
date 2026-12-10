"""fhir_patients.sex_at_birth: clinical sex for range stratification

Revision ID: 0034_patient_sex_at_birth
Revises: 0033_observation_source_identity
Create Date: 2026-12-09

BUG-015: reference ranges were stratified on the administrative FHIR gender.
Clinical ranges are sex-at-birth scoped, so patients carry a nullable
``sex_at_birth`` (same closed vocabulary as ``gender``). The resolver prefers
it and falls back to ``gender`` only while it is unset.

Additive and nullable: existing rows keep NULL, so nothing is rewritten and the
fallback preserves current behaviour. Downgrade drops the column only.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0034_patient_sex_at_birth"
down_revision = "0033_observation_source_identity"
branch_labels = None
depends_on = None

_GENDER = postgresql.ENUM(
    "MALE",
    "FEMALE",
    "OTHER",
    "UNKNOWN",
    name="gender",
    create_type=False,
)


def upgrade() -> None:
    op.add_column("fhir_patients", sa.Column("sex_at_birth", _GENDER, nullable=True))


def downgrade() -> None:
    op.drop_column("fhir_patients", "sex_at_birth")
