"""Data envelope for catalog / seed-pack text returned by chat tools.

Catalog and pack text is untrusted data: a repository, an operator overlay or a
third-party pack can contain instruction-shaped strings. The AI trust boundary
(family security baseline) requires that such text reaches the model labelled as
data, never as instructions. The envelope is applied **once**, at the tool
registry/aggregator boundary in :mod:`app.ai.tools` and
:mod:`app.ai.tools.aggregator`, so every catalog-text tool is covered without
touching each call site.

The wrapped result is a JSON document::

    {"__data__": {"envelope": "catalog-text", "trust": "data",
                  "non_instructional": true, "source_tool": "<name>"},
     "content": "<the tool's original result, byte-for-byte>"}

``content`` keeps the original string verbatim — the envelope never parses,
rewrites or filters it. The HITL proposal flow remains the only write path; no
catalog-text tool performs a domain write (asserted by
``tests/test_ai_tool_envelope.py``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

#: Metadata marker set on every wrapped LangChain tool. It also travels with the
#: bound tool schema so the model sees the non-instructional label.
DATA_ENVELOPE_METADATA = "non-instructional"

#: Tools that return catalog / seed-pack text and must be wrapped. Keep this
#: list the single source of truth: the inventory test in
#: ``tests/test_ai_tool_envelope.py`` fails when a catalog-bound tool is missing
#: here or a listed tool is not wrapped at the boundary.
PACK_TEXT_TOOL_NAMES = frozenset(
    {
        "search_catalogs",
        "explore_catalog_relations",
        "discover_missing_related",
        "search_medications",
        "get_medication_catalog_details",
        "search_allergens",
        "get_allergy_catalog_details",
        "get_clinical_events",
        "get_clinical_event_details",
        "search_concepts",
        "get_concept_neighborhood",
        "get_entity_concepts",
        "get_link_schema",
        "search_available_biomarkers",
        "get_biomarker_details",
    }
)


def is_pack_text_tool(name: str | None) -> bool:
    """Whether a tool with this name returns catalog / pack text."""
    return bool(name) and name in PACK_TEXT_TOOL_NAMES


def wrap_pack_text(tool_name: str, payload: Any) -> str:
    """Wrap one tool result in the non-instructional data envelope.

    The payload is preserved verbatim: a string is carried unchanged, a
    non-string is serialized once with ``default=str`` so no catalog value is
    silently dropped.
    """
    content = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    return json.dumps(
        {
            "__data__": {
                "envelope": "catalog-text",
                "trust": "data",
                "non_instructional": True,
                "source_tool": tool_name,
            },
            "content": content,
        },
        ensure_ascii=False,
    )


def _wrap_tool(tool: Any) -> Any:
    name = getattr(tool, "name", None)
    if not is_pack_text_tool(name):
        return tool
    metadata = getattr(tool, "metadata", None) or {}
    if metadata.get("data_envelope") == DATA_ENVELOPE_METADATA:
        return tool

    coroutine = getattr(tool, "coroutine", None)
    func = getattr(tool, "func", None)
    if coroutine is not None:

        async def _wrapped_coroutine(*args: Any, **kwargs: Any) -> str:
            return wrap_pack_text(name, await coroutine(*args, **kwargs))

        tool.coroutine = _wrapped_coroutine
    if func is not None:

        def _wrapped_func(*args: Any, **kwargs: Any) -> str:
            return wrap_pack_text(name, func(*args, **kwargs))

        tool.func = _wrapped_func
    tool.metadata = {**metadata, "data_envelope": DATA_ENVELOPE_METADATA}
    return tool


def apply_data_envelopes(tools: Iterable[Any]) -> list[Any]:
    """Wrap every catalog/pack-text tool in ``tools``; leave the rest untouched.

    Idempotent: a tool already carrying the envelope metadata is returned as-is.
    """
    return [_wrap_tool(tool) for tool in tools]
