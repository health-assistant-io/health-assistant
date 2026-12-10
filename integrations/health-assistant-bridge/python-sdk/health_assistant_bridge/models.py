from typing import Any, Optional, List, Dict, Literal
from pydantic import BaseModel, Field

class BridgeStatus(BaseModel):
    status: str
    server_time: Optional[int] = None
    integration_id: Optional[str] = None
    last_synced_at: Optional[str] = None
    cursor: Optional[str] = None
    latest_sdks: Optional[Dict[str, str]] = None
    frontend_base_url: Optional[str] = None
    server_version: Optional[str] = None
    bridge_features: List[str] = Field(default_factory=list)

class MetricMappingRequest(BaseModel):
    name: str
    code: Optional[str] = None

class MapRequestPayload(BaseModel):
    unmapped_metrics: List[MetricMappingRequest]

class MappedMetric(BaseModel):
    original_name: str
    action: Literal["map_to_existing", "create_new"]
    existing_biomarker_id: Optional[str] = None
    new_biomarker_name: Optional[str] = None
    new_biomarker_code: Optional[str] = None
    new_biomarker_coding_system: Optional[str] = None

class MapResponsePayload(BaseModel):
    mappings: List[MappedMetric]

class ClientRecord(BaseModel):
    type: Literal["quantitative", "categorical"]
    biomarker_id: Optional[str] = None
    code: Optional[str] = None
    coding_system: str = "custom"
    name: str
    value: Optional[float] = None
    value_string: Optional[str] = None
    value_codeable_concept: Optional[Dict[str, Any]] = None
    unit: Optional[str] = None
    timestamp: Optional[str] = None
    reference_range: Optional[Dict[str, float]] = None
    interpretation: Optional[str] = None
    performer: Optional[str] = None
    external_id: Optional[str] = None

class ClientExaminationRecord(BaseModel):
    id: Optional[str] = None
    date: Optional[str] = None
    lab_name: Optional[str] = None
    notes: Optional[str] = None
    patient_notes: Optional[str] = None
    category: Optional[str] = None
    diagnoses: Optional[List[str]] = Field(default_factory=list)
    impressions: Optional[str] = None
    records: Optional[List[ClientRecord]] = None

class SyncPayload(BaseModel):
    client_version: str
    source_system: str
    cursor: Optional[str] = None
    records: Optional[List[ClientRecord]] = None
    examinations: Optional[List[ClientExaminationRecord]] = None

class SyncOutcomeCount(BaseModel):
    code: Optional[str] = None
    count: int = 0

class SyncResponse(BaseModel):
    success: bool
    metrics_synced: Optional[int] = None
    message: Optional[str] = None
    error: Optional[str] = None
    rejected: List[SyncOutcomeCount] = Field(default_factory=list)
    mapping_gaps: List[SyncOutcomeCount] = Field(default_factory=list)
    possible_duplicates: List[SyncOutcomeCount] = Field(default_factory=list)
