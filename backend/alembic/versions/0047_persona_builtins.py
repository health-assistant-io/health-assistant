"""Seed the health system personas and the system default (plan 87c §4.4).

Idempotent by ``seed_key``: an existing row (including one an admin edited)
is left untouched. A system default is inserted only when the system scope
has none yet. The data and the seeding function live in
``app.ai.personas.builtins`` so the test harness re-runs the same seed after
it truncates the test database.

Seeds: ``health-general`` ("General assistant"), ``health-clinical-study``
("Clinical study assistant") and ``health-ward-handoff`` ("Ward handoff",
which denies every ``propose_*`` HITL tool and keeps read tools plus the
always-on ``ask_user``). No PHI, no per-persona model/provider/secret.

Revision ID: 0043_persona_builtins
Revises: 0042_personas
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.ai.personas.builtins import BUILTIN_PERSONAS, seed_builtins

revision = "0047_persona_builtins"
down_revision = "0046_personas"
branch_labels = None
depends_on = None


def upgrade() -> None:
    seed_builtins(op.get_bind())


def downgrade() -> None:
    seed_keys = [spec["seed_key"] for spec in BUILTIN_PERSONAS]
    statement = sa.text("DELETE FROM ai_personas WHERE seed_key IN :seed_keys").bindparams(
        sa.bindparam("seed_keys", expanding=True)
    )
    op.get_bind().execute(statement, {"seed_keys": seed_keys})
