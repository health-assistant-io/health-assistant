"""Anatomy-import payload accepts registered coding systems (plan 80 P2.7).

The JSON import mirrors the write schemas: ``standard_system`` is an open
registry id, not the legacy 3-value enum, so MONDO/RXNORM imports work and a
value that names no registered system is refused rather than stored blind.
"""

import pytest
from pydantic import ValidationError

from app.schemas.anatomy_import import AnatomyImportNode, AnatomyImportPayload


def _payload(system: str) -> dict:
    return {
        "nodes": [
            {
                "slug": "heart",
                "name": "Heart",
                "class_concept_slug": "organ",
                "standard_system": system,
            }
        ],
        "edges": [],
    }


def test_import_accepts_a_registered_system():
    payload = AnatomyImportPayload.model_validate(_payload("mondo"))
    assert payload.nodes[0].standard_system == "mondo"


def test_import_normalizes_a_system_uri_to_its_id():
    payload = AnatomyImportPayload.model_validate(_payload("http://purl.obolibrary.org/obo/mondo"))
    assert payload.nodes[0].standard_system == "mondo"


def test_import_refuses_an_unknown_system():
    with pytest.raises(ValidationError):
        AnatomyImportPayload.model_validate(_payload("not-a-system"))


def test_import_accepts_a_null_system():
    assert AnatomyImportNode(slug="heart", name="Heart").standard_system is None
