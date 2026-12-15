"""
Simple integration tests for AI Config endpoints
Tests the basic CRUD operations without complex fixtures
"""

import json
import time
from datetime import datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.ai.schemas.config import (
    AIModelResponse,
    AIProviderResponse,
)
from app.core.security import get_current_user
from app.main import app
from app.models.enums import AIScope
from app.schemas.user import TokenData
from tests.test_step_up import FakeRedis

#: The fake principal's session family; this suite covers CRUD wiring, so a
#: live ``ai_config`` proof is seeded rather than re-testing the gate.
FID = "ai-config-simple-suite"


@pytest.fixture(autouse=True)
def ai_config_proof(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr("app.core.token_store.redis_client", fake)
    monkeypatch.setattr("app.core.rate_limit.redis_client", fake)
    fake.store[f"stepup:{FID}:ai_config"] = json.dumps(
        {"issued_at": int(time.time()), "methods": ["password"]}
    )
    return fake


def mock_user():
    """Create mock user for testing"""
    uid = uuid4()
    return TokenData(
        user_id=uid,
        sub="test@example.com",
        role="SYSTEM_ADMIN",
        tenant_id=uuid4(),
        fid=FID,
    )


@pytest.mark.asyncio
async def test_create_provider(async_client):
    """Test creating a provider"""
    app.dependency_overrides[get_current_user] = mock_user

    provider_id = uuid4()

    # Mock the service methods
    with patch("app.api.v1.endpoints.ai_config.AIProviderService") as mock_service_class:
        mock_instance = MagicMock()

        async def mock_create_provider(provider_data):
            return AIProviderResponse(
                id=provider_id,
                name=provider_data.name,
                scope=provider_data.scope,
                provider_type=provider_data.provider_type,
                api_base=provider_data.api_base,
                api_key=provider_data.api_key if hasattr(provider_data, "api_key") else None,
                is_default=getattr(provider_data, "is_default", False),
                is_active=True,
                settings={},
                tenant_id=None,
                user_id=provider_data.user_id,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )

        async def mock_get_providers(*args, **kwargs):
            return []

        mock_instance.create_provider = mock_create_provider
        mock_instance.get_providers = mock_get_providers
        mock_service_class.return_value = mock_instance

        response = await async_client.post(
            "/api/v1/ai-config/providers",
            json={
                "name": "Test Provider",
                "provider_type": "openai",
                "api_base": "https://api.test.com/v1",
                "is_default": True,
            },
        )

        assert response.status_code == 201
        assert response.json()["name"] == "Test Provider"

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_get_providers(async_client):
    """Test listing providers"""
    app.dependency_overrides[get_current_user] = mock_user

    provider_id = uuid4()

    # Mock the service methods
    with patch("app.api.v1.endpoints.ai_config.AIProviderService") as mock_service_class:
        mock_instance = MagicMock()

        async def mock_get_providers(*args, **kwargs):
            return [
                AIProviderResponse(
                    id=provider_id,
                    name="OpenAI",
                    scope=AIScope.SYSTEM,
                    provider_type="openai",
                    api_base="https://api.openai.com/v1",
                    api_key=None,
                    is_default=True,
                    is_active=True,
                    settings={},
                    tenant_id=None,
                    user_id=None,
                    created_at=datetime.now(),
                    updated_at=datetime.now(),
                )
            ]

        mock_instance.get_providers = mock_get_providers
        mock_service_class.return_value = mock_instance

        response = await async_client.get("/api/v1/ai-config/providers")

        assert response.status_code == 200
        assert isinstance(response.json(), list)
        assert len(response.json()) == 1
        assert response.json()[0]["name"] == "OpenAI"

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_model(async_client):
    """Test creating a model"""
    app.dependency_overrides[get_current_user] = mock_user

    provider_id = uuid4()
    model_id = uuid4()

    # Mock the service methods
    with patch("app.api.v1.endpoints.ai_config.AIProviderService") as mock_service_class:
        mock_instance = MagicMock()

        async def mock_get_provider(provider_id):
            return AIProviderResponse(
                id=provider_id,
                name="Test Provider",
                scope=AIScope.SYSTEM,
                provider_type="openai",
                api_base="https://api.test.com/v1",
                api_key=None,
                is_default=False,
                is_active=True,
                settings={},
                tenant_id=None,
                user_id=None,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )

        async def mock_create_model(model_data):
            return AIModelResponse(
                id=model_id,
                name=model_data.name,
                model_name=model_data.model_name,
                description=model_data.description if hasattr(model_data, "description") else None,
                is_default=False,
                is_active=True,
                max_tokens=model_data.max_tokens,
                temperature=model_data.temperature,
                settings={},
                provider_id=model_data.provider_id,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )

        mock_instance.get_provider = mock_get_provider
        mock_instance.create_model = mock_create_model
        mock_service_class.return_value = mock_instance

        response = await async_client.post(
            f"/api/v1/ai-config/providers/{provider_id}/models",
            json={
                "name": "GPT-4",
                "model_name": "gpt-4",
                "max_tokens": 4096,
                "temperature": 0.7,
                "is_active": True,
                "provider_id": str(provider_id),
            },
        )

        assert response.status_code == 201

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_get_config_summary(async_client):
    """Test getting AI config summary"""
    app.dependency_overrides[get_current_user] = mock_user

    # Mock the service methods
    with patch("app.api.v1.endpoints.ai_config.AIProviderService") as mock_service_class:
        mock_instance = MagicMock()

        async def mock_get_config_summary(*args, **kwargs):
            # AIConfigSummary is registry-keyed (plan 4): no per-task fields.
            return {
                "providers": [],
                "models": [],
                "task_assignments": [],
                "tasks": {},
                "workflows": {},
                "ai_agent_max_iterations": 20,
            }

        mock_instance.get_config_summary = mock_get_config_summary
        mock_service_class.return_value = mock_instance

        response = await async_client.get("/api/v1/ai-config/summary")

        assert response.status_code == 200
        assert "providers" in response.json()
        assert response.json()["tasks"] == {}

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ai_config_routes_registered():
    """Canonical provider/model/assignment paths live on the split routers."""
    from app.api.v1.endpoints.ai_config import (
        assignments_router,
        providers_router,
        router,
    )

    provider_paths = [route.path for route in providers_router.routes]
    assignment_paths = [route.path for route in assignments_router.routes]
    product_paths = [route.path for route in router.routes]

    assert "/providers" in provider_paths
    assert "/models/{model_id}" in provider_paths
    assert "/tasks" in assignment_paths
    assert "/tasks/active/{task_type}" in assignment_paths
    assert "/ai-config/summary" in product_paths


def test_models_import():
    """Test that AI models can be imported"""
    from app.models.ai_provider_model import AIModel, AIProviderModel, AITaskAssignment

    assert AIProviderModel.__tablename__ == "ai_providers"
    assert AIModel.__tablename__ == "ai_models"
    assert AITaskAssignment.__tablename__ == "ai_task_assignments"


def test_schemas_import():
    """Test that AI schemas can be imported"""
    from app.ai.schemas.config import (
        AIProviderCreate,
    )

    # Test schema creation
    provider = AIProviderCreate(
        name="Test", provider_type="openai", api_base="https://api.test.com/v1"
    )
    assert provider.name == "Test"
    assert provider.provider_type == "openai"


def test_processor_import():
    """Test that AI processor functions can be imported"""
    from app.ai.processors.nlp import get_nlp_extractor
    from app.ai.processors.ocr import get_ocr_processor

    # Test basic OCR processor creation
    ocr = get_ocr_processor(
        provider="openai",
        api_key="test-key",
        api_base="https://api.openai.com/v1",
        model="gpt-4",
    )
    assert ocr is not None

    # Test basic NLP extractor creation
    nlp = get_nlp_extractor(
        provider="openai",
        api_key="test-key",
        api_base="https://api.openai.com/v1",
        model="gpt-4",
    )
    assert nlp is not None
