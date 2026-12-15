"""Persona tool policy: catalog, intersection, bind and executor re-check."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from app.ai.agents.chat_agent import filter_chat_tools
from app.ai.graphs.chat_agent import build_chat_graph
from app.ai.personas.builtins import PROPOSE_TOOL_KEYS
from app.ai.personas.catalog import (
    DEFAULT_CHAT_TOOL_KEYS,
    TOOL_CATALOG,
    resolve_bound_tools,
)
from app.ai.personas.service import PersonaError, PersonaService
from app.ai.tools import get_tools
from app.core import tenant_context
from app.core.database import AsyncSessionLocal


def _fake_tool(name: str):
    tool = MagicMock()
    tool.name = name
    tool.ainvoke = AsyncMock(return_value="unexpected")
    return tool


def test_catalog_covers_every_default_chat_tool():
    tenant_id = uuid.uuid4()
    tools = get_tools(MagicMock(), tenant_id, uuid.uuid4())
    names = {tool.name for tool in tools}
    assert names == set(DEFAULT_CHAT_TOOL_KEYS)
    assert "ask_user" in names
    assert "load_skill" not in names
    assert "tool_search" not in names
    assert "load_skill" not in TOOL_CATALOG
    assert "tool_search" not in TOOL_CATALOG


@pytest.mark.asyncio
async def test_persona_narrows_bound_set_and_keeps_ask_user():
    names = ["ask_user", "get_patient_summary", "search_catalogs"]
    resolved = await resolve_bound_tools(
        MagicMock(),
        tenant_id=uuid.uuid4(),
        tool_names=names,
        persona_rules=[{"tool_key": "get_patient_summary", "mode": "deny"}],
        scope_policies=[],
    )
    assert "ask_user" in resolved["bound"]
    assert "search_catalogs" in resolved["bound"]
    assert "get_patient_summary" not in resolved["bound"]
    assert {"tool_key": "get_patient_summary", "reason": "persona_deny"} in resolved["dropped"]


@pytest.mark.asyncio
async def test_persona_allow_closes_the_set_to_allow_plus_always_on():
    names = ["ask_user", "get_patient_summary", "search_catalogs"]
    resolved = await resolve_bound_tools(
        MagicMock(),
        tenant_id=uuid.uuid4(),
        tool_names=names,
        persona_rules=[{"tool_key": "search_catalogs", "mode": "allow"}],
        scope_policies=[],
    )
    assert resolved["bound"] == ["ask_user", "search_catalogs"]


@pytest.mark.asyncio
async def test_zero_optional_tools_still_binds_ask_user():
    resolved = await resolve_bound_tools(
        MagicMock(), tenant_id=uuid.uuid4(), tool_names=["ask_user"], scope_policies=[]
    )
    assert resolved["bound"] == ["ask_user"]


@pytest.mark.asyncio
async def test_ward_handoff_hides_proposals_but_keeps_reads():
    rules = [{"tool_key": key, "mode": "deny"} for key in PROPOSE_TOOL_KEYS]
    names = ["ask_user", "get_patient_summary", *PROPOSE_TOOL_KEYS]
    resolved = await resolve_bound_tools(
        MagicMock(),
        tenant_id=uuid.uuid4(),
        tool_names=names,
        persona_rules=rules,
        scope_policies=[],
    )
    assert "get_patient_summary" in resolved["bound"]
    assert all(key not in resolved["bound"] for key in PROPOSE_TOOL_KEYS)


def test_build_time_filter_never_binds_a_hidden_tool():
    tools = [_fake_tool("get_patient_summary"), _fake_tool("search_catalogs")]
    filtered = filter_chat_tools(tools, ["search_catalogs", "ask_user"])
    assert [tool.name for tool in filtered] == ["search_catalogs"]


@pytest.mark.asyncio
async def test_tool_exec_denies_a_hidden_tool_without_invoking_it():
    tool = _fake_tool("get_patient_summary")
    graph = build_chat_graph()
    state = {
        "streaming": False,
        "session_id": str(uuid.uuid4()),
        "max_iterations": 5,
        "history": [HumanMessage("hi")],
        "iteration": 1,
        "total_content": "",
        "all_tool_calls": [],
        "all_citations": [],
        "all_tasks": [],
        "pending_tool_calls": [
            {"name": "get_patient_summary", "args": {}, "id": "c1", "type": "tool_call"}
        ],
        "pending_interrupt": None,
    }
    config = {
        "configurable": {
            "runtime": {
                "llm_with_tools": None,
                "tools": [tool],
                "chat_session_service": None,
                "log_label": "test",
                "proactive_message": None,
                "user_id": None,
                "tenant_id": None,
                "bound_tool_keys": [],
                "persona_snapshot": None,
            }
        }
    }
    updates = await graph.nodes["tool_exec"].ainvoke(state, config)
    tool.ainvoke.assert_not_awaited()
    assert isinstance(updates["history"][-1], ToolMessage)
    assert "not available" in updates["history"][-1].content


@pytest.mark.asyncio
async def test_unavailable_tool_save_is_422(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            with pytest.raises(PersonaError) as exc:
                await svc.create(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                    name="Bad tools",
                    tool_rules={"removed_tool": "allow"},
                    available_tool_keys={"get_patient_summary"},
                )
            assert exc.value.code == "tool_unavailable"
            assert exc.value.status_code == 422
