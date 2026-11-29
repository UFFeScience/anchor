"""Pydantic models for the participant-oriented provenance model.

This module is the canonical model surface used by telemetry, persistence,
Sailor, visualization, and the optional PROV export.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ProvenanceModel(BaseModel):
    """Strict base model used by the new provenance objects."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class ParticipantType(str, Enum):
    agent = "agent"
    tool = "tool"
    user = "user"
    system = "system"


class ModelConfig(ProvenanceModel):
    provider: Optional[str] = None
    model_name: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    additional_params: Optional[Dict[str, Any]] = None


class ToolSchema(ProvenanceModel):
    input_schema: Optional[Dict[str, Any]] = None
    output_schema: Optional[Dict[str, Any]] = None


class Participant(ProvenanceModel):
    participant_id: UUID = Field(default_factory=uuid4)
    type: ParticipantType
    name: str
    description: Optional[str] = None
    supervisor_id: Optional[UUID] = None
    model_config_data: Optional[ModelConfig] = Field(
        default=None,
        alias="model_config",
        serialization_alias="model_config",
    )
    tool_schema: Optional[ToolSchema] = None


class CapabilityType(str, Enum):
    tool_access = "tool_access"
    agent_access = "agent_access"


class Capability(ProvenanceModel):
    capability_id: UUID = Field(default_factory=uuid4)
    owner_participant_id: UUID
    target_participant_id: UUID
    type: CapabilityType
    granted_at: Optional[datetime] = None
    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    constraints: Optional[Dict[str, Any]] = None
    evidence: Optional[Dict[str, Any]] = None


class IntentionConfidence(str, Enum):
    explicit = "explicit"
    inferred = "inferred"
    assumed = "assumed"
    unknown = "unknown"


class Intention(ProvenanceModel):
    intention_id: UUID = Field(default_factory=uuid4)
    created_by_participant_id: UUID
    created_by_interaction_id: Optional[UUID] = None
    goal: Optional[str] = None
    reasoning: Optional[str] = None
    confidence: IntentionConfidence = IntentionConfidence.unknown
    evidence: Optional[Dict[str, Any]] = None
    timestamp: datetime = Field(default_factory=_utc_now)


class WorkflowStatus(str, Enum):
    created = "created"
    running = "running"
    failed = "failed"
    finished = "finished"


class Workflow(ProvenanceModel):
    workflow_id: UUID = Field(default_factory=uuid4)
    name: str
    description: Optional[str] = None


class WorkflowModelMetrics(ProvenanceModel):
    llm_call_count: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    prompt_cost_usd: Optional[float] = None
    completion_cost_usd: Optional[float] = None
    total_cost_usd: Optional[float] = None
    models: Optional[Dict[str, int]] = None
    providers: Optional[Dict[str, int]] = None


class TaskTelemetry(ProvenanceModel):
    """Execution measurements captured around a task or workflow run."""

    cpu_time_ms: Optional[float] = None
    cpu_usage_percent: Optional[float] = None
    memory_rss_start_mb: Optional[float] = None
    memory_rss_end_mb: Optional[float] = None
    memory_peak_mb: Optional[float] = None
    extra_metrics: Optional[Dict[str, Any]] = None


class ExecutionMode(str, Enum):
    local = "local"
    container = "container"
    kubernetes = "kubernetes"
    cluster = "cluster"
    cloud = "cloud"
    remote = "remote"
    unknown = "unknown"


class RuntimeEnvironment(ProvenanceModel):
    """Runtime and placement information captured from OTel resources."""

    execution_mode: ExecutionMode = ExecutionMode.unknown
    host_name: Optional[str] = None
    os_type: Optional[str] = None
    os_version: Optional[str] = None
    architecture: Optional[str] = None
    cpu_count: Optional[int] = None
    process_id: Optional[int] = None
    python_version: Optional[str] = None
    service_name: Optional[str] = None
    service_instance_id: Optional[str] = None
    container_id: Optional[str] = None
    pod_name: Optional[str] = None
    node_name: Optional[str] = None
    cluster_name: Optional[str] = None
    namespace: Optional[str] = None
    cloud_provider: Optional[str] = None
    cloud_region: Optional[str] = None
    cloud_availability_zone: Optional[str] = None
    extra_attributes: Optional[Dict[str, Any]] = None


class WorkflowExecution(ProvenanceModel):
    workflow_exec_id: UUID = Field(default_factory=uuid4)
    workflow_id: UUID
    root_interaction_id: Optional[UUID] = None
    goal: Optional[str] = None
    final_output: Optional[Any] = None
    status: WorkflowStatus = WorkflowStatus.created
    started_at: datetime = Field(default_factory=_utc_now)
    ended_at: Optional[datetime] = None
    error_message: Optional[str] = None
    aggregated_model_metrics: Optional[WorkflowModelMetrics] = None
    telemetry: Optional[TaskTelemetry] = None
    runtime_environment: Optional[RuntimeEnvironment] = None


class TaskStatus(str, Enum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"


class Relation(ProvenanceModel):
    """A reusable bundle of attributes flowing between task executions."""

    relation_id: UUID = Field(default_factory=uuid4)
    name: str
    description: Optional[str] = None


class Task(ProvenanceModel):
    """A task definition and its input/output relation contract."""

    task_id: UUID = Field(default_factory=uuid4)
    workflow_id: Optional[UUID] = None
    name: str
    description: Optional[str] = None
    input_relation_id: Optional[UUID] = None
    output_relation_id: Optional[UUID] = None


class TaskExecution(ProvenanceModel):
    task_exec_id: UUID = Field(default_factory=uuid4)
    task_id: UUID
    workflow_exec_id: UUID
    parent_task_exec_id: Optional[UUID] = None
    created_by_interaction_id: Optional[UUID] = None
    assigned_to_participant_id: Optional[UUID] = None
    status: TaskStatus = TaskStatus.pending
    input: Optional[Any] = None
    output: Optional[Any] = None
    input_relation_id: Optional[UUID] = None
    output_relation_id: Optional[UUID] = None
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    telemetry: Optional[TaskTelemetry] = None
    runtime_environment: Optional[RuntimeEnvironment] = None


class ModelCallMetrics(ProvenanceModel):
    """Measurements produced by one model invocation."""

    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    latency_ms: Optional[int] = None
    cost: Optional[Dict[str, Any]] = None


class ModelCallConfiguration(ProvenanceModel):
    """Provider and request configuration for one model invocation."""

    provider: Optional[str] = None
    model_name: Optional[str] = None
    invocation_parameters: Optional[Dict[str, Any]] = None


class ModelCallData(ProvenanceModel):
    """Structured model invocation content, configuration and measurements."""

    input: Optional[Any] = None
    output: Optional[Any] = None
    model: Optional[ModelCallConfiguration] = None
    metrics: Optional[ModelCallMetrics] = None


class InteractionPayload(ProvenanceModel):
    content: Optional[str] = None
    goal: Optional[str] = None
    input: Optional[Any] = None
    output: Optional[Any] = None
    tool_name: Optional[str] = None
    tool_arguments: Optional[Any] = None
    tool_result: Optional[Any] = None
    model_call: Optional[ModelCallData] = None
    metadata: Optional[Dict[str, Any]] = None


class InteractionType(str, Enum):
    delegation = "delegation"
    tool_invocation = "tool_invocation"
    model_invocation = "model_invocation"
    message = "message"
    negotiation = "negotiation"
    reflection = "reflection"
    observation = "observation"


class Interaction(ProvenanceModel):
    interaction_id: UUID = Field(default_factory=uuid4)
    workflow_exec_id: UUID
    source_participant_id: UUID
    target_participant_id: Optional[UUID] = None
    type: InteractionType
    related_task_exec_id: Optional[UUID] = None
    based_on_intention_id: Optional[UUID] = None
    caused_by_interaction_id: Optional[UUID] = None
    payload: Optional[InteractionPayload] = None
    timestamp: datetime = Field(default_factory=_utc_now)


class Attribute(ProvenanceModel):
    attribute_id: UUID = Field(default_factory=uuid4)
    name: str
    data_type: Optional[str] = None
    description: Optional[str] = None


class AttributeValue(ProvenanceModel):
    attribute_value_id: UUID = Field(default_factory=uuid4)
    attribute_id: UUID
    value: Any
    mime_type: Optional[str] = None
    source_task_exec_id: Optional[UUID] = None


class AttributeRelation(ProvenanceModel):
    attribute_relation_id: UUID = Field(default_factory=uuid4)
    relation_id: UUID
    attribute_id: UUID
    attribute_value_id: Optional[UUID] = None


__all__ = [
    "Attribute",
    "AttributeRelation",
    "AttributeValue",
    "Capability",
    "CapabilityType",
    "ExecutionMode",
    "Interaction",
    "InteractionPayload",
    "InteractionType",
    "Intention",
    "IntentionConfidence",
    "ModelCallData",
    "ModelConfig",
    "Participant",
    "ParticipantType",
    "Relation",
    "RuntimeEnvironment",
    "Task",
    "TaskExecution",
    "TaskStatus",
    "TaskTelemetry",
    "ToolSchema",
    "Workflow",
    "WorkflowExecution",
    "WorkflowModelMetrics",
    "WorkflowStatus",
]
