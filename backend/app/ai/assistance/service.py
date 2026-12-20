"""AIAssistanceService — interactive AI facade.

This module is the public entry point for the interactive-AI subsystem. The
agentic-chat reasoning loop, HITL helpers, and chat prompts live in
:mod:`app.ai.agents` (extracted in Phase 2); the structured-output
(form-fill / definition / icon) handlers live in sibling modules under
:mod:`app.ai.assistance` (Phase 6c).

The HITL helpers and the service class are re-exported here for backward
compatibility with callers and tests.
"""

import json
import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from langchain_core.messages import HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.agents.chat_agent import (
    build_chat_tools,
    filter_chat_tools,
    reconstruct_history,
    stream_events_as_sse,
)
from app.ai.agents.hitl import (
    _append_assistant_turn_to_history,
    _hitl_llm_feedback,
    _hitl_resolution_summary,
    _hitl_resolved_brief,
    _parse_hitl_proposal,
)
from app.ai.agents.hitl import (
    resume_after_hitl as _resume_after_hitl,
)
from app.ai.agents.prompts import (
    build_chat_system_prompt,
    build_general_chat_system_prompt,
    session_title_prompt,
)
from app.ai.assistance.attachments import (
    build_multimodal_content,
    validate_chat_images,
)
from app.ai.assistance.definitions import (
    define_anatomy_graph,
    define_biomarker,
    define_medication,
)
from app.ai.assistance.form_fillers import (
    fill_biomarker_form,
    fill_medication_form,
    magic_fill_examination,
)
from app.ai.assistance.icons import generate_category_icon, suggest_category_icon
from app.ai.flow_events_payload import session_event
from app.ai.graphs.chat_agent import chat_engine_iter
from app.ai.personas.compose import compose_system_prompt, prompt_hash
from app.ai.personas.resolve import (
    PersonaSnapshot,
    personas_enabled,
    rehydrate_snapshot,
    resolve_turn_persona,
)
from app.ai.personas.service import PersonaService
from app.ai.providers.service import AIProviderService
from app.ai.providers.task_registry import TaskScopePolicy, get_task_def
from app.core.config import settings
from app.models.system_setting import SystemSetting
from app.models.tenant_model import TenantModel
from app.models.user_model import UserModel
from app.services.chat.chat_branching import (
    branch_thread_key,
    regenerate_thread_key,
)
from app.services.chat.chat_session_service import ChatSessionService
from app.utils.prompt_guard import check_user_input_safety

# Re-exported for backward compatibility — tests import the HITL helpers from
# ``app.ai.assistance.service``.
__all__ = [
    "AIAssistanceService",
    "_append_assistant_turn_to_history",
    "_hitl_llm_feedback",
    "_hitl_resolution_summary",
    "_hitl_resolved_brief",
    "_parse_hitl_proposal",
]

logger = logging.getLogger(__name__)

#: The task types this service has an execution handler for. Registry
#: validation + scope policy are enforced before resolution; unknown ids never
#: reach the gateway.
ASSIST_TASK_IDS: frozenset[str] = frozenset(
    {
        "fill_biomarker_form",
        "fill_medication_form",
        "magic_fill_examination",
        "define_biomarker",
        "define_medication",
        "define_anatomy_graph",
        "suggest_category_icon",
        "generate_category_icon",
        "chat",
    }
)


class AIAssistanceService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.ai_provider_service = AIProviderService(db)
        self.chat_session_service = ChatSessionService(db)

    # ------------------------------------------------------------------
    # Config
    # ------------------------------------------------------------------

    async def _get_max_iterations(self, tenant_id: UUID) -> int:
        """Get the maximum iterations for the AI reasoning loop"""
        # 1. Check Tenant-specific setting
        if tenant_id:
            result = await self.db.execute(
                select(TenantModel.settings).where(TenantModel.id == tenant_id)
            )
            tenant_settings = result.scalar_one_or_none()
            if tenant_settings and "ai_agent_max_iterations" in tenant_settings:
                try:
                    return int(tenant_settings["ai_agent_max_iterations"])
                except (ValueError, TypeError):
                    pass

        # 2. Check System-wide DB setting
        system_max = await SystemSetting.get_value(self.db, "ai_agent_max_iterations")
        if system_max is not None:
            try:
                return int(system_max)
            except (ValueError, TypeError):
                pass

        # 3. Fallback to ENV setting
        return settings.AI_AGENT_MAX_ITERATIONS

    # ------------------------------------------------------------------
    # Dispatcher
    # ------------------------------------------------------------------

    async def assist(
        self,
        task_type: str,
        user_input: str,
        reference_image: str | None = None,
        context: dict[str, Any] | None = None,
        tenant_id: UUID | None = None,
        user_id: UUID | None = None,
        stream: bool = False,
        images: list[str] | None = None,
        branch: dict[str, Any] | None = None,
        persona_id: UUID | None = None,
    ):
        """Main entry point for AI assistance.

        Every task_type passes user_input through the prompt-injection guard
        before it reaches the LLM. ``high``-risk input (2+ injection patterns)
        is rejected by default (audit 2026-09-11 S-5); the threshold is
        configurable via ``PROMPT_GUARD_BLOCK_HIGH=false``. The HITL wall
        remains the structural protection for clinical writes regardless.

        ``images`` (chat only) are validated for MIME type / size / count at
        the trust boundary; image bytes bypass the text guard (the HITL wall
        remains the structural defence for any clinical write they motivate).
        """
        task_definition = get_task_def(task_type)
        if task_definition is None or task_type not in ASSIST_TASK_IDS:
            raise ValueError(f"Unknown task type: {task_type}")

        if user_input:
            guard_result = check_user_input_safety(user_input, context=f"assist:{task_type}")
            if guard_result.get("blocked"):
                raise ValueError(
                    "This request was blocked by the prompt-injection guard. "
                    "Rephrase your request and try again."
                )

        validated_images = validate_chat_images(images) if task_type == "chat" else []

        if task_definition.scope_policy is TaskScopePolicy.SYSTEM_ONLY:
            tenant_id = None
            user_id = None

        llm = await self.ai_provider_service.get_llm(task_type, tenant_id, user_id)

        if task_type == "fill_biomarker_form":
            return await self._fill_biomarker_form(llm, user_input, context)
        elif task_type == "fill_medication_form":
            return await self._fill_medication_form(llm, user_input, context)
        elif task_type == "magic_fill_examination":
            return await self._magic_fill_examination(llm, user_input, context)
        elif task_type == "define_biomarker":
            return await self._define_biomarker(llm, user_input, context)
        elif task_type == "define_medication":
            return await self._define_medication(llm, user_input, context)
        elif task_type == "define_anatomy_graph":
            return await self._define_anatomy_graph(llm, user_input, context)
        elif task_type == "suggest_category_icon":
            return await self._suggest_category_icon(llm, user_input, context)
        elif task_type == "generate_category_icon":
            return await self._generate_category_icon(llm, user_input, reference_image, context)
        elif task_type == "chat":
            if stream:
                return self._chat_stream(
                    llm,
                    user_input,
                    context,
                    tenant_id,
                    user_id,
                    validated_images,
                    branch=branch,
                    persona_id=persona_id,
                )
            return await self._general_chat(
                llm,
                user_input,
                context,
                tenant_id,
                user_id,
                validated_images,
                persona_id=persona_id,
            )
        else:
            raise ValueError(f"Unknown task type: {task_type}")

    # ------------------------------------------------------------------
    # Chat — delegates to the shared reasoning loop (Phase 2)
    # ------------------------------------------------------------------

    async def _generate_session_title(self, llm, user_input: str) -> str:
        """Generate a short title for a chat session"""
        prompt = session_title_prompt(user_input)
        try:
            response = await llm.ainvoke([HumanMessage(content=prompt)])
            return response.content.strip().strip('"')
        except Exception:
            return "New Chat"

    async def _resolve_persona(
        self,
        *,
        session: Any | None,
        tenant_id: UUID | None,
        user_id: UUID | None,
        context: Mapping[str, Any] | None,
        metadata_json: Mapping[str, Any] | None = None,
    ) -> PersonaSnapshot | None:
        """Resolve the persona snapshot when ``ai.personas_enabled`` is on.

        Regenerate passes the original turn's recorded ``metadata_json`` so
        the re-roll keeps that turn's persona/version/locale/snapshot rather
        than the session's current pin.
        """
        if not tenant_id or not user_id:
            return None
        if not await personas_enabled(self.db):
            return None
        user = await self.db.get(UserModel, user_id)
        tenant = await self.db.get(TenantModel, tenant_id)
        context = context or {}
        locale = context.get("locale") or context.get("ui_locale")
        if metadata_json:
            snapshot = await rehydrate_snapshot(
                self.db,
                metadata_json,
                session=session,
                tenant_id=tenant_id,
                user_id=user_id,
                request_locale=locale,
                user_name=user.full_name if user is not None else None,
                tenant_name=tenant.name if tenant is not None else None,
                user_timezone=user.timezone if user is not None else None,
                tenant_timezone=tenant.timezone if tenant is not None else None,
            )
            if snapshot is not None:
                return snapshot
        return await resolve_turn_persona(
            self.db,
            session=session,
            tenant_id=tenant_id,
            user_id=user_id,
            request_locale=locale,
            user_name=user.full_name if user is not None else None,
            tenant_name=tenant.name if tenant is not None else None,
            user_timezone=user.timezone if user is not None else None,
            tenant_timezone=tenant.timezone if tenant is not None else None,
        )

    async def _bind_persona_tools(
        self,
        *,
        snapshot: PersonaSnapshot | None,
        tenant_id: UUID,
        all_tools: list[Any],
    ) -> tuple[list[Any], list[str] | None]:
        """Resolve and apply the turn's effective tool set."""
        if snapshot is None or not snapshot.enabled:
            return all_tools, None
        tool_names = [tool.name for tool in all_tools]
        binding = await PersonaService(self.db).resolve_tools(
            snapshot, tenant_id=tenant_id, tool_names=tool_names
        )
        snapshot.bound_tool_keys = tuple(binding["bound"])
        snapshot.tool_policy_hash = binding["tool_policy_hash"]
        return filter_chat_tools(all_tools, binding["bound"]), list(binding["bound"])

    async def _chat_stream(
        self,
        llm,
        user_input: str,
        context: dict[str, Any],
        tenant_id: UUID,
        user_id: UUID,
        images: list[str] | None = None,
        branch: dict[str, Any] | None = None,
        persona_id: UUID | None = None,
    ):
        """Stream a chat response (SSE, family vocabulary). Body lives in the
        LangGraph engine.

        ``branch`` routes the turn onto a branch (plan 13 H2):
        ``{"kind": "edit", "message_id": ...}`` re-sends edited text as a new
        user sibling, ``{"kind": "regenerate", "message_id": ...}`` re-rolls
        the reply under an existing user message. ``None`` is a plain send.

        Thread selection (plan 11 §6 health ruling): every turn computes its
        branch thread key BEFORE running; a fresh turn never submits input
        onto a thread paused at an ask_user interrupt — LangGraph would
        apply the input as a state update and re-pause the stale task,
        swallowing the turn. Instead the abandoned pause is superseded: the
        thread is deleted and the turn runs clean (the still-visible card
        degrades to the fresh-continuation resume path).
        """
        patient_id = context.get("patient_id")
        examination_id = context.get("examination_id")
        chat_svc = self.chat_session_service
        session_obj: Any | None = None
        turn_parent_id: UUID | None = None
        stop_before_id: UUID | None = None
        anchor = None
        snapshot_message = None

        if branch is not None and branch.get("kind") == "edit":
            session, anchor = await chat_svc.edit_message(
                UUID(str(branch["message_id"])),
                user_id,
                tenant_id,
                self._edited_content(branch, user_input),
            )
            session_id = session.id
            session_obj = session
            images = (anchor.content or {}).get("images") or None
        elif branch is not None and branch.get("kind") == "regenerate":
            session, anchor = await chat_svc.prepare_regenerate(
                UUID(str(branch["message_id"])), user_id, tenant_id
            )
            session_id = session.id
            session_obj = session
            turn_parent_id = anchor.id
            stop_before_id = anchor.id
            target_content = anchor.content if isinstance(anchor.content, dict) else {}
            user_input = target_content.get("text", "")
            images = target_content.get("images") or None
            # Regenerate keeps the turn's recorded persona/version/locale and
            # frozen variable snapshot (plan 87c §4.5.3), not the live pin.
            snapshot_message = await chat_svc.turn_snapshot_message(anchor)
        else:
            session_id_str = context.get("session_id")
            session_id = UUID(session_id_str) if session_id_str else None

            # Audit 2026-09-11 S-1: a client-supplied session_id must belong to
            # the caller before any write or checkpointer attach against it.
            if session_id:
                owned = await chat_svc.get_owned_session(session_id, user_id, tenant_id)
                if owned is None:
                    raise ValueError("Chat session not found.")
                session_obj = owned

            # Auto-create session if not provided.
            if not session_id and user_id and tenant_id:
                title = await self._generate_session_title(llm, user_input)
                p_id = UUID(patient_id) if patient_id else None
                session = await chat_svc.create_session(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    patient_id=p_id,
                    title=title,
                    persona_id=persona_id,
                )
                session_id = session.id
                session_obj = session
                yield f"data: {json.dumps(session_event(str(session_id)))}\n\n"

        # Save user message (plain sends only — edit/regenerate manage their
        # own rows). Persist image attachments inside the content JSONB so a
        # reloaded session reconstructs them in the UI AND so the reasoning
        # loop can re-feed them as vision context on the next turn.
        if branch is None and session_id:
            anchor = await chat_svc.save_message(
                session_id=session_id,
                role="user",
                content={
                    "text": user_input,
                    **({"images": images} if images else {}),
                },
                owner_user_id=user_id,
            )

        # Branch thread key (plan 11 §6): the bare session id on the
        # un-branched spine, ``{session_id}:{branch_tip_id}`` otherwise.
        thread_key_value: str | None = None
        if session_id:
            all_messages = await chat_svc.get_session_messages(session_id, user_id, tenant_id)
            if branch is not None and branch.get("kind") == "regenerate":
                thread_key_value = regenerate_thread_key(session_id, all_messages, anchor)
            elif anchor is not None:
                thread_key_value = branch_thread_key(session_id, all_messages, anchor)
            else:
                thread_key_value = str(session_id)
            await self._supersede_abandoned_pause(thread_key_value)

        all_tools = await build_chat_tools(
            self.db,
            tenant_id,
            patient_id,
            user_id,
            examination_id=examination_id,
            label="chat",
        )
        snapshot = await self._resolve_persona(
            session=session_obj,
            tenant_id=tenant_id,
            user_id=user_id,
            context=context,
            metadata_json=(
                snapshot_message.metadata_json if snapshot_message is not None else None
            ),
        )
        tools, bound_keys = await self._bind_persona_tools(
            snapshot=snapshot, tenant_id=tenant_id, all_tools=all_tools
        )
        llm_with_tools = llm.bind_tools(tools) if tools else llm

        if snapshot is not None and snapshot.enabled:
            system_prompt = compose_system_prompt(
                task="chat",
                snapshot=snapshot,
                context=context,
                bound_tool_keys=bound_keys,
                full_tool_keys=[tool.name for tool in all_tools],
            )
        else:
            system_prompt = build_chat_system_prompt(context)
        driving_input = build_multimodal_content(user_input, images)
        if snapshot is not None and snapshot.enabled:
            snapshot = snapshot.with_prompt_hash(prompt_hash(system_prompt, driving_input))
        history = await reconstruct_history(
            chat_svc,
            session_id,
            user_id,
            tenant_id,
            system_prompt,
            driving_input,
            stop_before_id=stop_before_id,
        )

        max_iterations = await self._get_max_iterations(tenant_id)
        loop = chat_engine_iter(
            llm_with_tools,
            tools,
            history,
            max_iterations,
            streaming=True,
            chat_session_service=chat_svc,
            session_id=session_id,
            log_label="AI Assistance",
            user_id=user_id,
            tenant_id=tenant_id,
            thread_id=thread_key_value,
            turn_parent_id=turn_parent_id,
            bound_tool_keys=bound_keys,
            persona_snapshot=snapshot,
        )
        async for frame in stream_events_as_sse(loop):
            yield frame

    @staticmethod
    def _edited_content(branch: dict[str, Any], user_input: str) -> dict[str, Any]:
        """Content JSONB for an edited message: the edited text; images ride
        along when the caller re-sent them."""
        images = branch.get("images")
        return {"text": user_input, **({"images": images} if images else {})}

    async def _supersede_abandoned_pause(self, thread_key_value: str) -> None:
        """Delete a paused ask_user interrupt on the thread a fresh turn is
        about to run on (the turn supersedes the abandoned pause — the card
        stays answerable through the fresh-continuation resume fallback)."""
        from app.ai.graphs.chat_agent import has_pending_interrupt
        from app.ai.graphs.checkpointer import get_runtime_saver

        saver = get_runtime_saver()
        if saver is None:
            return
        try:
            if await has_pending_interrupt(thread_key_value):
                await saver.adelete_thread(thread_key_value)
                logger.info(
                    "Branch turn supersedes abandoned ask_user pause on thread %s",
                    thread_key_value,
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Pause supersede check failed (continuing): %s", exc)

    async def resume_after_hitl(
        self,
        session_id: UUID,
        tenant_id: UUID,
        user_id: UUID,
        message_id: UUID | None = None,
    ):
        """Stream a HITL continuation turn. Delegates to
        :func:`app.ai.agents.hitl.resume_after_hitl`."""
        max_iterations = await self._get_max_iterations(tenant_id)
        async for frame in _resume_after_hitl(
            self.db,
            self.chat_session_service,
            self.ai_provider_service,
            max_iterations,
            session_id,
            tenant_id,
            user_id,
            message_id,
        ):
            yield frame

    async def _general_chat(
        self,
        llm,
        user_input: str,
        context: dict[str, Any],
        tenant_id: UUID,
        user_id: UUID,
        images: list[str] | None = None,
        persona_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Non-streaming chat with tool support. Collects content events from
        the chat engine (streaming=False) into the response dict."""
        patient_id = context.get("patient_id")
        examination_id = context.get("examination_id")
        session_id_str = context.get("session_id")
        session_id = UUID(session_id_str) if session_id_str else None
        session_obj: Any | None = None

        # Audit 2026-09-11 S-1: mirror of the streaming-path ownership check.
        if session_id:
            owned = await self.chat_session_service.get_owned_session(
                session_id, user_id, tenant_id
            )
            if owned is None:
                raise ValueError("Chat session not found.")
            session_obj = owned

        # Auto-create session if not provided.
        if not session_id and user_id and tenant_id:
            title = await self._generate_session_title(llm, user_input)
            p_id = UUID(patient_id) if patient_id else None
            session = await self.chat_session_service.create_session(
                user_id=user_id,
                tenant_id=tenant_id,
                patient_id=p_id,
                title=title,
                persona_id=persona_id,
            )
            session_id = session.id
            session_obj = session

        # Save user message (with persisted image attachments).
        if session_id:
            await self.chat_session_service.save_message(
                session_id=session_id,
                role="user",
                content={
                    "text": user_input,
                    **({"images": images} if images else {}),
                },
                owner_user_id=user_id,
            )

        all_tools = await build_chat_tools(
            self.db,
            tenant_id,
            patient_id,
            user_id,
            examination_id=examination_id,
            label="chat",
        )
        snapshot = await self._resolve_persona(
            session=session_obj, tenant_id=tenant_id, user_id=user_id, context=context
        )
        tools, bound_keys = await self._bind_persona_tools(
            snapshot=snapshot, tenant_id=tenant_id, all_tools=all_tools
        )
        llm_with_tools = llm.bind_tools(tools) if tools else llm

        if snapshot is not None and snapshot.enabled:
            system_prompt = compose_system_prompt(
                task="general",
                snapshot=snapshot,
                context=context,
                bound_tool_keys=bound_keys,
                full_tool_keys=[tool.name for tool in all_tools],
            )
        else:
            system_prompt = build_general_chat_system_prompt(context)
        driving_input = build_multimodal_content(user_input, images)
        if snapshot is not None and snapshot.enabled:
            snapshot = snapshot.with_prompt_hash(prompt_hash(system_prompt, driving_input))
        history = await reconstruct_history(
            self.chat_session_service,
            session_id,
            user_id,
            tenant_id,
            system_prompt,
            driving_input,
        )

        max_iterations = await self._get_max_iterations(tenant_id)
        full_message = ""
        reached_max = False
        async for event in chat_engine_iter(
            llm_with_tools,
            tools,
            history,
            max_iterations,
            streaming=False,
            chat_session_service=self.chat_session_service,
            session_id=session_id,
            log_label="AI Assistance",
            user_id=user_id,
            tenant_id=tenant_id,
            bound_tool_keys=bound_keys,
            persona_snapshot=snapshot,
        ):
            if event["event"] == "delta":
                full_message += event["text"]
            elif event["event"] == "done":
                reached_max = event["reached_max"]

        if reached_max:
            return {
                "message": "I'm sorry, I reached my maximum reasoning limit.",
                "success": False,
            }
        return {
            "message": full_message,
            "session_id": session_id,
            "success": True,
        }

    # ------------------------------------------------------------------
    # Structured-output task handlers (Phase 6c delegates).
    #
    # The implementations live in form_fillers.py / definitions.py / icons.py.
    # These stay as thin methods so the dispatcher (``self._define_biomarker``
    # etc.) and direct test calls (``svc._magic_fill_examination(...)``) keep
    # working unchanged.
    #
    # NOTE: ``_define_biomarker`` / ``_define_medication`` /
    # ``_suggest_category_icon`` / ``_generate_category_icon`` do not query the
    # DB, so they intentionally do NOT pass ``self.db`` — this preserves the
    # ``AIAssistanceService.__new__(...)`` call shape used by tests (an instance
    # built without running ``__init__`` has no ``db``).
    # ------------------------------------------------------------------

    async def _define_biomarker(
        self, llm, user_input: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        return await define_biomarker(llm, user_input, context)

    async def _define_medication(
        self, llm, user_input: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        return await define_medication(llm, user_input, context)

    async def _define_anatomy_graph(
        self, llm, user_input: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        return await define_anatomy_graph(llm, user_input, context)

    async def _magic_fill_examination(
        self, llm, user_input: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        return await magic_fill_examination(self.db, llm, user_input, context)

    async def _fill_biomarker_form(
        self, llm, user_input: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        return await fill_biomarker_form(self.db, llm, user_input, context)

    async def _fill_medication_form(
        self, llm, user_input: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        return await fill_medication_form(self.db, llm, user_input, context)

    async def _suggest_category_icon(
        self, llm, user_input: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        return await suggest_category_icon(llm, user_input, context)

    async def _generate_category_icon(
        self,
        llm,
        user_input: str,
        reference_image: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await generate_category_icon(llm, user_input, reference_image, context)
