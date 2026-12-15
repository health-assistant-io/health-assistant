"""The current Alembic head, derived from the migration files.

Migration tests used to pin the head by hand (``"0030_reminder_timezone"``),
so every new migration turned a green suite red purely by drift. Read the
chain here instead; a test that asserts "the database is at head" then keeps
following the lane.
"""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parents[1]


def current_head() -> str:
    """Return the single head revision of the Alembic lane."""
    cfg = Config()
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert len(heads) == 1, f"migration lane has {len(heads)} heads: {sorted(heads)}"
    return heads[0]
