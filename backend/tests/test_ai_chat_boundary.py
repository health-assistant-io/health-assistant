"""W2.0.12 — the chat/extraction PHI provider gate.

``get_llm`` resolves every PHI-class task (registry ``phi_class == PHI``)
through an assignment that explicitly opted in with ``phi_allowed``. A
non-approved provider — or the environment fallback — is refused with the
typed :class:`PHIProviderNotAllowedError`; a non-PHI task is not gated.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from langchain_core.language_models.chat_models import BaseChatModel
from sqlalchemy import delete

from app.ai.providers.service import AIProviderService, PHIProviderNotAllowedError
from app.ai.providers.task_defs import task_def_id
from app.core.database import AsyncSessionLocal
from app.models.ai_provider_model import (
    AIModel,
    AIProviderModel,
    AIScope,
    AITaskAssignment,
)
from app.models.tenant_model import TenantModel


@pytest_asyncio.fixture
async def phi_ctx():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    async with AsyncSessionLocal() as session:
        session.add(TenantModel(id=tenant_id, name="PHI gate tenant", slug=f"phi-{tenant_id}"))
        await session.commit()
    try:
        yield {"tenant_id": tenant_id, "user_id": user_id}
    finally:
        async with AsyncSessionLocal() as session:
            await session.execute(
                delete(AITaskAssignment).where(AITaskAssignment.tenant_id == tenant_id)
            )
            await session.execute(
                delete(AIProviderModel).where(AIProviderModel.tenant_id == tenant_id)
            )
            await session.execute(delete(TenantModel).where(TenantModel.id == tenant_id))
            await session.commit()


async def _seed_assignment(
    ctx, *, task_type: str, phi_allowed: bool, scope: AIScope = AIScope.USER
):
    async with AsyncSessionLocal() as session:
        provider = AIProviderModel(
            name=f"Provider {uuid.uuid4().hex[:6]}",
            scope=scope,
            tenant_id=ctx["tenant_id"] if scope != AIScope.SYSTEM else None,
            user_id=ctx["user_id"] if scope == AIScope.USER else None,
            provider_type="openai",
            api_base="https://api.openai.com/v1",
            api_key="test-key",
            is_active=True,
            settings={},
        )
        session.add(provider)
        await session.flush()
        model = AIModel(
            provider_id=provider.id,
            name="gpt-test",
            model_name="gpt-test",
            capabilities=["text"],
            is_active=True,
            settings={},
        )
        session.add(model)
        await session.flush()
        assignment = AITaskAssignment(
            task_type_id=task_def_id(task_type),
            scope=scope,
            tenant_id=ctx["tenant_id"] if scope != AIScope.SYSTEM else None,
            user_id=ctx["user_id"] if scope == AIScope.USER else None,
            provider_id=provider.id,
            model_id=model.id,
            phi_allowed=phi_allowed,
        )
        session.add(assignment)
        await session.commit()
        await session.refresh(model)
        return model


async def _get_llm(ctx, task_type: str):
    async with AsyncSessionLocal() as session:
        service = AIProviderService(session)
        return await service.get_llm(
            task_type,
            tenant_id=ctx["tenant_id"],
            user_id=ctx["user_id"],
        )


@pytest.mark.asyncio
async def test_chat_refuses_a_provider_not_approved_for_phi(phi_ctx) -> None:
    # "chat" is a PHI-class task. The default is phi_allowed=False.
    await _seed_assignment(phi_ctx, task_type="chat", phi_allowed=False)

    with pytest.raises(PHIProviderNotAllowedError) as exc_info:
        await _get_llm(phi_ctx, "chat")

    assert exc_info.value.code == "phi-excluded"
    assert isinstance(exc_info.value, ValueError)


@pytest.mark.asyncio
async def test_chat_proceeds_for_an_explicitly_approved_provider(phi_ctx) -> None:
    await _seed_assignment(phi_ctx, task_type="chat", phi_allowed=True)

    llm = await _get_llm(phi_ctx, "chat")
    assert isinstance(llm, BaseChatModel)


@pytest.mark.asyncio
async def test_extraction_task_refuses_a_provider_not_approved_for_phi(phi_ctx) -> None:
    # The gate covers every PHI-class task, not only chat.
    await _seed_assignment(phi_ctx, task_type="fill_biomarker_form", phi_allowed=False)

    with pytest.raises(PHIProviderNotAllowedError):
        await _get_llm(phi_ctx, "fill_biomarker_form")


@pytest.mark.asyncio
async def test_phi_task_without_assignment_does_not_fall_back_to_env(phi_ctx) -> None:
    with pytest.raises(PHIProviderNotAllowedError):
        await _get_llm(phi_ctx, "chat")


@pytest.mark.asyncio
async def test_non_phi_task_is_not_gated(phi_ctx) -> None:
    # The icon-suggestion task has no clinical prompt and is system-only; it
    # resolves from the SYSTEM row without the opt-in even when a user/tenant
    # context is supplied for the call.
    await _seed_assignment(
        phi_ctx, task_type="suggest_category_icon", phi_allowed=False, scope=AIScope.SYSTEM
    )

    llm = await _get_llm(phi_ctx, "suggest_category_icon")
    assert isinstance(llm, BaseChatModel)
