from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.ai.providers.task_registry import TaskScopePolicy
from app.models.enums import AIModelCapability, AIScope


def _mask_api_key_for_response(value: str | None) -> str | None:
    """Never return a plaintext api_key (or any fragment of it) in a response.

    Audit 2026-10-18 F18: the previous ``***<last4>`` mask decrypted every
    stored key on every list/detail read and revealed the last four plaintext
    bytes — for structured tokens (``sk-…``, ``ghp_…``) that is key material
    and a decryption oracle. Read paths now return presence (``has_api_key``)
    plus a bare ``***`` marker, and never decrypt: the ciphertext wrapper is
    opaque, so no plaintext leaves the server. ``None``/empty stay ``None``.
    """
    if value is None or value == "":
        return None
    from app.core.encryption import MASK_MARKER

    return MASK_MARKER


def _compute_has_api_key(value: str | None) -> bool:
    return bool(value) and value != ""


class AIProviderCreate(BaseModel):
    """Schema for creating a new AI provider"""

    name: str = Field(..., min_length=1, max_length=100, description="Display name of provider")
    scope: AIScope = Field(default=AIScope.SYSTEM, description="Scope of the provider")
    provider_type: str = Field(
        ..., min_length=1, max_length=50, description="Type: openai, tesseract"
    )
    api_base: str = Field(..., min_length=1, max_length=500, description="API base URL")
    api_key: str | None = Field(None, max_length=500, description="API key")
    is_active: bool = Field(default=True, description="Enable/disable provider")
    settings: dict[str, Any] | None = Field(
        default_factory=dict, description="Provider-specific settings"
    )
    is_local: bool = Field(default=False, description="Whether the provider is run locally")
    company_name: str | None = Field(None, max_length=200, description="Company Name")
    company_website: str | None = Field(None, max_length=500, description="Company Website")
    company_country: str | None = Field(
        None, pattern=r"^[A-Z]{2}$", description="Company Country (ISO 3166-1 alpha-2)"
    )
    tenant_id: UUID | None = Field(None, description="Tenant ID (nullable for global providers)")
    user_id: UUID | None = Field(None, description="User ID (nullable for global/tenant providers)")

    model_config = ConfigDict(from_attributes=True)


class AIProviderUpdate(BaseModel):
    """Schema for updating an AI provider"""

    name: str | None = Field(None, min_length=1, max_length=100)
    provider_type: str | None = Field(None, min_length=1, max_length=50)
    api_base: str | None = Field(None, min_length=1, max_length=500)
    api_key: str | None = Field(None, max_length=500)
    is_active: bool | None = Field(None)
    settings: dict[str, Any] | None = Field(None)
    is_local: bool | None = Field(None)
    company_name: str | None = Field(None, max_length=200)
    company_website: str | None = Field(None, max_length=500)
    company_country: str | None = Field(None, pattern=r"^[A-Z]{2}$")

    model_config = ConfigDict(from_attributes=True)


class AIProviderResponse(BaseModel):
    """Schema for AI provider response.

    ``api_key`` is masked in every response as a bare ``***`` (never
    decrypted, never a last-4 hint — audit 2026-10-18 F18). The companion
    ``has_api_key`` field lets the UI indicate a key is configured without
    exposing it.
    """

    id: UUID
    name: str
    scope: AIScope
    provider_type: str
    api_base: str
    api_key: str | None = None
    has_api_key: bool = False
    is_active: bool
    settings: dict[str, Any] | None = None
    is_local: bool = False
    company_name: str | None = None
    company_website: str | None = None
    company_country: str | None = Field(None, pattern=r"^[A-Z]{2}$")
    preset_key: str | None = None
    tenant_id: UUID | None = None
    user_id: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _mask_api_key(self) -> "AIProviderResponse":
        # Mask on read so no caller can accidentally bypass it. has_api_key
        # is computed from the ORIGINAL value before masking.
        original = self.api_key
        self.has_api_key = _compute_has_api_key(original)
        self.api_key = _mask_api_key_for_response(original)
        return self


class AIModelCreate(BaseModel):
    """Schema for creating a new AI model"""

    provider_id: UUID = Field(..., description="Provider ID")
    name: str = Field(..., min_length=1, max_length=200, description="Display name")
    model_name: str = Field(
        ..., min_length=1, max_length=200, description="Actual model name for API"
    )
    description: str | None = Field(None, description="Description")
    capabilities: list[AIModelCapability] = Field(
        default_factory=lambda: [AIModelCapability.TEXT],
        description=(
            "Modalities this model supports (its features): 'text' (baseline, "
            "every model), 'vision' (image input — multimodal chat / vision "
            "OCR), 'stt' (speech-to-text — the 'transcription' task), plus "
            "'tools' / 'tts' / 'embeddings' / 'decision' (§15 family "
            "vocabulary). Tasks require specific capabilities, so the "
            "task-assignment picker only offers eligible models. 'decision' "
            "is explicit-only (never inferred) and serves the decision_* "
            "slots exclusively (D4 slot separation)."
        ),
    )
    decision_transport: str | None = Field(
        None,
        max_length=20,
        description="Decision transport seam (ADR-0032): 'systemone' or null",
    )
    chat_transport: str | None = Field(
        None,
        max_length=20,
        description="OpenAI API surface seam (ADR-0039): 'responses' or 'completions'; null = auto",
    )
    is_active: bool = Field(default=True, description="Enable/disable model")
    max_tokens: int = Field(default=65536, ge=1, description="Max tokens for model")
    temperature: float | None = Field(
        None,
        ge=0.0,
        le=2.0,
        description=(
            "Sampling temperature; null sends nothing "
            "(provider default — required for reasoning families)"
        ),
    )
    is_local: bool | None = Field(None, description="Override provider's is_local setting")
    settings: dict[str, Any] | None = Field(
        default_factory=dict, description="Model-specific settings"
    )

    model_config = ConfigDict(from_attributes=True)


class AIModelUpdate(BaseModel):
    """Schema for updating an AI model"""

    name: str | None = Field(None, min_length=1, max_length=200)
    model_name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None)
    capabilities: list[AIModelCapability] | None = Field(None)
    decision_transport: str | None = Field(None, max_length=20)
    chat_transport: str | None = Field(None, max_length=20)
    is_active: bool | None = Field(None)
    max_tokens: int | None = Field(None, ge=1)
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    is_local: bool | None = Field(None)
    settings: dict[str, Any] | None = Field(None)

    model_config = ConfigDict(from_attributes=True)


class AIModelResponse(BaseModel):
    """Schema for AI model response"""

    id: UUID
    provider_id: UUID
    provider_name: str | None = None
    name: str
    model_name: str
    description: str | None
    capabilities: list[AIModelCapability] = Field(default_factory=lambda: [AIModelCapability.TEXT])
    decision_transport: str | None = None
    chat_transport: str | None = None
    is_active: bool
    max_tokens: int | None = 65536
    temperature: float | None = None
    is_local: bool | None = None
    settings: dict[str, Any] | None
    created_at: datetime | None
    updated_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class AITaskAssignmentResponse(BaseModel):
    """Schema for task assignment response.

    ``task_type`` is the registry id (``ai_task_defs.code``) — derived from the
    FK, never a stored free-form string. ``revoked_at`` is the lifecycle: rows
    are revoked, never deleted, and "active" means exactly ``revoked_at is
    None`` (mirroring the DB unique index).
    """

    id: UUID
    task_type: str | None
    scope: AIScope
    provider_id: UUID | None
    provider_name: str | None = None
    model_id: UUID | None
    model_name: str | None = None
    fallback_provider_id: UUID | None = None
    fallback_model_id: UUID | None = None
    revoked_at: datetime | None = None
    phi_allowed: bool = False
    tenant_id: UUID | None
    user_id: UUID | None
    created_at: datetime | None
    updated_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class AITaskAssignmentCreate(BaseModel):
    """Schema for creating a new task assignment.

    Single-slot law: a second *active* assignment for the same
    ``(tenant_id, user_id, task_type)`` is refused by the database (409) — there
    is no ``priority`` knob and no "deactivate the previous one" shim. A
    specialist row may declare its own ``fallback_provider_id``/
    ``fallback_model_id`` pair (a capability default may not — it *is* the
    fallback).
    """

    task_type: str = Field(
        ...,
        min_length=1,
        max_length=50,
        description="Task id from the TaskDef registry (e.g. ocr, chat, define_anatomy_graph)",
    )
    scope: AIScope = Field(default=AIScope.SYSTEM, description="Scope of assignment")
    provider_id: UUID | None = Field(None, description="Provider ID")
    model_id: UUID | None = Field(None, description="Model ID")
    fallback_provider_id: UUID | None = Field(
        None, description="Fallback provider (specialist tasks only)"
    )
    fallback_model_id: UUID | None = Field(
        None, description="Fallback model (specialist tasks only)"
    )
    phi_allowed: bool = Field(
        default=False,
        description=(
            "D17 PHI scope guard (PHI-class assignments: decision_* and "
            "chat/extraction): explicit opt-in that lets PHI-adjacent "
            "dispatches run on this slot. False by default; rejected on "
            "non-PHI task types."
        ),
    )
    tenant_id: UUID | None = Field(None, description="Tenant ID (nullable for global)")
    user_id: UUID | None = Field(None, description="User ID (nullable for global/tenant)")

    model_config = ConfigDict(from_attributes=True)


class AITaskAssignmentUpdate(BaseModel):
    """Schema for updating a task assignment.

    The task identity is immutable (revoke + create to move a slot); every
    other binding, including the fallback pair, is editable.
    """

    provider_id: UUID | None = Field(None)
    model_id: UUID | None = Field(None)
    fallback_provider_id: UUID | None = Field(None)
    fallback_model_id: UUID | None = Field(None)
    phi_allowed: bool | None = Field(
        default=None,
        description="D17 PHI opt-in (PHI-class assignments only; explicit).",
    )

    model_config = ConfigDict(from_attributes=True)


class AIProviderWithModelsResponse(BaseModel):
    """Schema for provider with models (api_key is masked)."""

    id: UUID
    name: str
    provider_type: str
    api_base: str
    api_key: str | None = None
    has_api_key: bool = False
    is_active: bool
    settings: dict[str, Any] | None = None
    is_local: bool = False
    company_name: str | None = None
    company_website: str | None = None
    company_country: str | None = Field(None, pattern=r"^[A-Z]{2}$")
    preset_key: str | None = None
    tenant_id: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    models: list[AIModelResponse]

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _mask_api_key(self) -> "AIProviderWithModelsResponse":
        original = self.api_key
        self.has_api_key = _compute_has_api_key(original)
        self.api_key = _mask_api_key_for_response(original)
        return self


class TaskTypeAssignment(BaseModel):
    """Schema for task type with its assignment.

    ``scope_policy`` is the registry-declared policy (plan 260), exposed so
    personal/tenant surfaces can filter allowed tasks without a second list.
    """

    task_type: str
    scope_policy: TaskScopePolicy
    provider: AIProviderResponse | None
    model: AIModelResponse | None
    assignment_id: UUID | None

    model_config = ConfigDict(from_attributes=True)


class AIConfigSummary(BaseModel):
    """Summary of AI configuration.

    ``tasks`` is registry-keyed: one entry per resolved task (the registry is
    the only task list — there is no per-task field to drift when a task is
    added). ``workflows`` remains a derived composition over the same map.
    """

    providers: list[AIProviderResponse]
    models: list[AIModelResponse]
    inherited_providers: list[AIProviderResponse] = Field(default_factory=list)
    inherited_models: list[AIModelResponse] = Field(default_factory=list)
    task_assignments: list[AITaskAssignmentResponse]
    tasks: dict[str, TaskTypeAssignment] = Field(default_factory=dict)
    workflows: dict[str, list[TaskTypeAssignment]] | None = None
    ai_agent_max_iterations: int = 20

    model_config = ConfigDict(from_attributes=True)


class AIConfigUpdate(BaseModel):
    """Schema for updating AI configuration settings"""

    ai_agent_max_iterations: int | None = Field(None, ge=1, le=100)


class AIUsageTaskRow(BaseModel):
    """Per-task aggregate over the audit window (``ai_call_logs``)."""

    task_type: str
    calls: int
    errors: int
    prompt_tokens: int
    completion_tokens: int
    cost_micros: int | None
    priced_calls: int = 0
    unpriced_calls: int = 0
    avg_latency_ms: float | None = None
    last_call_at: datetime | None = None


class AIUsageResponse(BaseModel):
    """Tenant-scoped AI usage/spend view (plan 4 W3 proof of value)."""

    window_days: int
    since: datetime
    total_calls: int
    total_errors: int
    total_cost_micros: int | None
    priced_calls: int = 0
    unpriced_calls: int = 0
    tasks: list[AIUsageTaskRow]


class ProviderSetupOptions(BaseModel):
    """§15 options body (editable review surfaces).

    Field names ARE the contract (snake_case in Python payloads — byok gate
    R5): ``curated_ids / bind_chat / bind_vision / bind_stt /
    bind_embeddings / bind_decision`` (the five-bind body gained
    ``bind_embeddings`` with the plan-26 embeddings wave).
    """

    curated_ids: list[str] | None = None
    bind_chat: bool = True
    bind_vision: bool = True
    bind_stt: bool = True
    bind_embeddings: bool = True
    bind_decision: bool = True


class ProviderSetupRequest(BaseModel):
    """Request for one-click setup of a provider preset.

    ``scope`` picks the config layer (SYSTEM: system admins, TENANT: tenant
    admins, USER: personal — the default). Role access is enforced by the
    endpoint's ``check_scope_access``.
    """

    api_key: str | None = Field(
        None,
        max_length=500,
        description="Vendor API key (not needed for local presets)",
    )
    name: str | None = Field(None, max_length=100, description="Connection name")
    scope: AIScope = Field(AIScope.USER, description="Config layer to create/adopt in")
    options: ProviderSetupOptions = Field(default_factory=ProviderSetupOptions)


class ProviderSetupResponse(BaseModel):
    """Outcome of a successful setup run (provider key is masked)."""

    provider: AIProviderResponse
    catalog_count: int
    curated_missed: bool
    assigned_chat_model: str | None = None
    assigned_vision_model: str | None = None
    assigned_stt_model: str | None = None
    assigned_embeddings_model: str | None = None
    assigned_decision_slots: dict[str, str] | None = None


class ProviderSetDefaultRequest(BaseModel):
    """Bind one of the provider's models to a USER-scope task slot."""

    model_name: str = Field(..., min_length=1, max_length=200)
    task: str = Field(
        "default",
        min_length=1,
        max_length=50,
        description="Task slot (TaskType value; 'default' is the chat/text fallback)",
    )


class ProviderSetDefaultResponse(BaseModel):
    task: str
    model: AIModelResponse


class ProviderPresetResponse(BaseModel):
    """One enabled setup preset (§15 canonical data, health overlay applied)."""

    key: str
    name: str
    provider_type: str
    wire_type: str
    base_url: str
    fixed_base: bool
    local: bool
    key_url: str | None = None
    preferred_model: dict[str, Any] | None = None
    curated_models: list[str] | None = None
    stt_model: str | None = None
    embeddings_model: str | None = None
    decision_models: list[dict[str, Any]] | None = None
    decision_default: str | None = None
    provisional: bool | None = None
    steps: list[str] | None = None
    free_tier_note: str | None = None


class ProviderPresetsResponse(BaseModel):
    """The setup tile surface: enabled presets (family order) + disabled
    registry-native presets with their recorded reasons (§15 overlay)."""

    order: list[str]
    presets: dict[str, ProviderPresetResponse]
    disabled: dict[str, str]
