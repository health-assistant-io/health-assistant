from typing import Any

from pydantic import BaseModel, field_validator

from app.core.coding_systems import get_coding_system
from app.models.enums import ConceptRelationType


def _registered_or_none(value: str | None) -> str | None:
    """Normalize a coding-system reference to its registry id (or ``None``).

    The value may be a registry id (``mondo``) or a FHIR ``system`` URI; a
    value that names no registered system is refused rather than stored blind.
    """
    if value is None:
        return value
    system = get_coding_system(value)
    if system is None:
        raise ValueError(f"{value!r} is not a registered coding system")
    return system.id


class AnatomyImportNode(BaseModel):
    slug: str
    name: str
    # Accepts either a concept slug (the pre-concepts ``category`` enum value mapped to
    # lowercase: ``organ``, ``system``, ``region``, ``organ-part``, ``tissue``,
    # ``joint``, ``other-anatomy``) or None. The import service resolves it to
    # a ``class_concept_id``.
    class_concept_slug: str | None = None
    standard_system: str | None = None
    standard_code: str | None = None
    description: str | None = None
    display: dict[str, Any] | None = None

    @field_validator("standard_system")
    @classmethod
    def _validate_standard_system(cls, value: str | None) -> str | None:
        return _registered_or_none(value)


class AnatomyImportEdge(BaseModel):
    source_slug: str
    target_slug: str
    relation_type: ConceptRelationType


class AnatomyImportPayload(BaseModel):
    nodes: list[AnatomyImportNode] = []
    edges: list[AnatomyImportEdge] = []
