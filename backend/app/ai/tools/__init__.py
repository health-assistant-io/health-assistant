"""Agentic-chat tools package.

Public entry point: :func:`get_tools`. Importing this package registers every
domain tool factory via the ``@register_chat_tool`` decorator (the domain
modules are imported below for their registration side effect).
"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

# Importing the domain modules registers their factories as a side effect.
# Kept as explicit re-imports (no re-exports) — callers use ``get_tools``.
from app.ai.tools import (  # noqa: F401
    allergies,
    ask_user,
    biomarkers,
    catalogs,
    clinical_events,
    documents,
    examinations,
    hitl_proposals,
    medications,
    patient,
    system,
    taxonomy,
)
from app.ai.tools.envelope import apply_data_envelopes
from app.ai.tools.registry import ToolContext, get_factories


def get_tools(
    db: AsyncSession,
    tenant_id: UUID,
    patient_id: UUID,
    examination_id: UUID | None = None,
    user_id: UUID | None = None,
) -> list[Any]:
    """Return the full set of built-in chatbot tools bound to the given context.

    Each registered domain factory is invoked with a :class:`ToolContext` and
    its closure-bound tools are concatenated. Replaces the old
    ``ChatbotTools(db, tenant_id, patient_id, examination_id).get_tools()``.

    Catalog/pack-text tools are returned wrapped in the non-instructional data
    envelope at this boundary (see :mod:`app.ai.tools.envelope`), so every
    catalog result reaches the model labelled as data.
    """
    ctx = ToolContext(
        db=db,
        tenant_id=tenant_id,
        patient_id=patient_id,
        examination_id=examination_id,
        user_id=user_id,
    )
    tools: list[Any] = []
    for factory in get_factories().values():
        tools.extend(factory(ctx))
    return apply_data_envelopes(tools)


__all__ = ["ToolContext", "get_tools"]
