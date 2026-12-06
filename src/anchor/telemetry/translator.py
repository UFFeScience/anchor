"""Translate OpenInference spans into Anchor's participant-oriented model."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional
from uuid import NAMESPACE_OID, UUID, uuid5

from opentelemetry.sdk.trace import ReadableSpan

from anchor.model.provenance import (
    Attribute,
    AttributeRelation,
    AttributeValue,
    Capability,
    CapabilityType,
    Interaction,
    InteractionPayload,
    InteractionType,
    Intention,
    IntentionConfidence,
    ModelCallData,
    ModelCallConfiguration,
    ModelCallMetrics,
    ModelConfig,
    Participant,
    ParticipantType,
    Relation,
    RuntimeEnvironment,
    Task,
    TaskExecution,
    TaskStatus,
    TaskTelemetry,
    ToolSchema,
    Workflow,
    WorkflowExecution,
    WorkflowModelMetrics,
    WorkflowStatus,
)
from anchor.telemetry.span_helpers import (
    _extract_declared_capability_specs,
    _extract_input,
    _extract_output,
    _extract_tool_schema,
    _is_handoff_tool_span,
    _is_internal_beeai_agent_lifecycle_span,
    _jsonable,
    _ns_to_datetime,
    _parse_json_string,
    _resource_attr,
    _span_attr,
    _status_ok,
    _to_compact_text,
)


def _kind(span: ReadableSpan) -> str:
    return str(_span_attr(span, "openinference.span.kind", "")).upper()


def _parent_span_id(span: ReadableSpan) -> Optional[int]:
    return getattr(getattr(span, "parent", None), "span_id", None)


def _span_id(span: ReadableSpan) -> int:
    return span.context.span_id


def _span_model_config(span: ReadableSpan) -> Optional[ModelConfig]:
    invocation_params = _parse_json_string(_span_attr(span, "llm.invocation_parameters"))
    if not isinstance(invocation_params, Mapping):
        invocation_params = {}

    provider = _span_attr(span, "llm.provider")
    model_name = _span_attr(span, "llm.model_name")
    temperature = _span_attr(span, "llm.temperature")
    if temperature is None:
        temperature = invocation_params.get("temperature")
    max_tokens = _span_attr(span, "llm.max_tokens")
    tool_choice = invocation_params.get("tool_choice")
    additional_params = {"tool_choice": tool_choice} if tool_choice is not None else None
    if all(value is None for value in (provider, model_name, temperature, max_tokens, additional_params)):
        return None
    return ModelConfig(
        provider=provider,
        model_name=model_name,
        temperature=temperature,
        max_tokens=max_tokens,
        additional_params=additional_params,
    )


def _span_tool_schema(span: ReadableSpan) -> Optional[ToolSchema]:
    schema = _extract_tool_schema(span)
    if schema is None:
        return None
    return ToolSchema.model_validate(schema.model_dump(mode="python"))


def _unwrap_tool_payload(value: Any) -> Any:
    """Remove BeeAI's transport envelope while preserving ordinary mappings."""

    if isinstance(value, Mapping):
        if "input" in value and set(value).issubset({"input", "options"}):
            return value["input"]
        if "result" in value and set(value).issubset({"result"}):
            return value["result"]
    return value


def _content_text(value: Any) -> Optional[str]:
    """Extract human-readable text from OpenAI/BeeAI content parts."""

    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, Mapping):
        for key in ("text", "content", "output_text", "input_text"):
            text = _content_text(value.get(key))
            if text:
                return text
        return None
    if isinstance(value, list):
        parts = [_content_text(item) for item in value]
        parts = [part for part in parts if part]
        return "\n".join(parts) if parts else None
    return str(value)


def _normalize_tool_call(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return _jsonable(value)
    function = value.get("function")
    if isinstance(function, Mapping):
        normalized: dict[str, Any] = {
            key: _jsonable(value[key])
            for key in ("id", "type")
            if value.get(key) is not None
        }
        if function.get("name") is not None:
            normalized["name"] = str(function["name"])
        if function.get("arguments") is not None:
            normalized["arguments"] = _parse_json_string(function["arguments"])
        return normalized
    return {
        key: _jsonable(value[key])
        for key in ("id", "type", "name", "arguments")
        if value.get(key) is not None
    }


def _normalize_message(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {"content": _content_text(value)}
    message: dict[str, Any] = {}
    if value.get("role") is not None:
        message["role"] = str(value["role"])
    content = _content_text(value.get("content"))
    if content:
        message["content"] = content
    for key in ("name", "tool_call_id"):
        if value.get(key) is not None:
            message[key] = str(value[key])
    tool_calls = value.get("tool_calls")
    if isinstance(tool_calls, list):
        message["tool_calls"] = [_normalize_tool_call(call) for call in tool_calls]
    return message


def _normalize_model_input(value: Any) -> Any:
    """Turn provider/framework request envelopes into a compact model input."""

    if isinstance(value, Mapping):
        messages = value.get("messages")
        if messages is None:
            messages = value.get("input")
        result: dict[str, Any] = {}
        if isinstance(messages, list):
            result["messages"] = [_normalize_message(message) for message in messages]
        elif messages is not None:
            result["text"] = _content_text(messages) or _jsonable(messages)
        tools = value.get("tools")
        if isinstance(tools, list):
            normalized_tools = []
            for tool in tools:
                if not isinstance(tool, Mapping):
                    continue
                compact_tool = {
                    key: _jsonable(tool[key])
                    for key in ("name", "description")
                    if tool.get(key) is not None
                }
                schema = tool.get("input_schema") or tool.get("parameters")
                if schema is not None:
                    compact_tool["input_schema"] = _jsonable(_parse_json_string(schema))
                normalized_tools.append(compact_tool)
            if normalized_tools:
                result["tools"] = normalized_tools
        return result or _jsonable(value)
    if isinstance(value, list):
        return {"messages": [_normalize_message(message) for message in value]}
    if isinstance(value, str):
        return {"text": value}
    return _jsonable(value)


def _normalize_model_output(value: Any) -> Any:
    """Represent a model response as text/messages/tool calls, not raw JSON."""

    if value is None:
        return None
    if isinstance(value, str):
        return {"text": value} if value.strip() else None
    if isinstance(value, list):
        return {"messages": [_normalize_message(message) for message in value]}
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        text = _content_text(value.get("text") or value.get("content") or value.get("output_text"))
        if text:
            result["text"] = text
        if isinstance(value.get("tool_calls"), list):
            result["tool_calls"] = [_normalize_tool_call(call) for call in value["tool_calls"]]
        if result:
            return result
        return {"value": _jsonable(value)}
    return {"value": _jsonable(value)}


def _workflow_final_output(value: Any) -> Any:
    """Keep the final assistant response instead of the framework transcript."""

    if value is None:
        return None
    if isinstance(value, Mapping):
        for key in ("output", "result", "final_output"):
            if key in value:
                extracted = _workflow_final_output(value[key])
                if extracted is not None:
                    return extracted
        text = _content_text(value.get("text") or value.get("content"))
        return text or _to_compact_text(value)
    if isinstance(value, list):
        fallback = None
        for item in reversed(value):
            text = _content_text(item.get("content") if isinstance(item, Mapping) else item)
            if not text:
                continue
            fallback = fallback or text
            if not isinstance(item, Mapping) or item.get("role") in (None, "assistant"):
                return text
        return fallback
    if isinstance(value, str):
        return value.strip() or None
    return _to_compact_text(value)


def _attribute_data_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int) and not isinstance(value, bool):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


def _flatten_attribute_values(value: Any, prefix: str = "") -> list[tuple[str, Any, str]]:
    """Flatten JSON-like task data into deterministic attribute paths."""

    if isinstance(value, Mapping):
        if not value:
            return [(prefix or "value", {}, "object")]
        flattened: list[tuple[str, Any, str]] = []
        for key in sorted(value, key=str):
            child_prefix = f"{prefix}.{key}" if prefix else str(key)
            flattened.extend(_flatten_attribute_values(value[key], child_prefix))
        return flattened
    if isinstance(value, list):
        if not value:
            return [(prefix or "value", [], "array")]
        flattened = []
        for index, item in enumerate(value):
            flattened.extend(_flatten_attribute_values(item, f"{prefix}[{index}]"))
        return flattened
    return [(prefix or "value", value, _attribute_data_type(value))]


def _latency_ms(span: ReadableSpan) -> Optional[int]:
    start_time = getattr(span, "start_time", None)
    end_time = getattr(span, "end_time", None)
    if start_time is None or end_time is None:
        return None
    return int((end_time - start_time) / 1_000_000)


def _model_call_data(span: ReadableSpan) -> ModelCallData:
    invocation_parameters = _parse_json_string(_span_attr(span, "llm.invocation_parameters"))
    if not isinstance(invocation_parameters, Mapping):
        invocation_parameters = None

    return ModelCallData(
        input=_normalize_model_input(_extract_input(span)),
        output=_normalize_model_output(_extract_output(span)),
        model=ModelCallConfiguration(
            provider=_span_attr(span, "llm.provider"),
            model_name=_span_attr(span, "llm.model_name"),
            invocation_parameters=_jsonable(invocation_parameters),
        ),
        metrics=ModelCallMetrics(
            prompt_tokens=_as_int(_span_attr(span, "llm.token_count.prompt")),
            completion_tokens=_as_int(_span_attr(span, "llm.token_count.completion")),
            total_tokens=_as_int(_span_attr(span, "llm.token_count.total")),
            latency_ms=_latency_ms(span),
            cost={
                key: _jsonable(_span_attr(span, key))
                for key in (
                    "llm.cost.prompt",
                    "llm.cost.completion",
                    "llm.cost.total",
                )
                if _span_attr(span, key) is not None
            } or None,
        ),
    )


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _runtime_environment(span: ReadableSpan) -> RuntimeEnvironment:
    # MCP task adapters return the runtime resource snapshot from the process
    # that actually executed the tool.  Prefer it over the OpenTelemetry
    # resource attached to the BeeAI client span, which describes only the
    # parent process.
    server_environment = _parse_json_string(
        _span_attr(span, "anchor.task.runtime_environment_json")
    )
    if not isinstance(server_environment, Mapping):
        server_environment = {}

    def resource(key: str) -> Any:
        return server_environment.get(key, _resource_attr(span, key))

    container_id = resource("container.id")
    pod_name = resource("k8s.pod.name")
    node_name = resource("k8s.node.name")
    cloud_provider = resource("cloud.provider")
    explicit_mode = resource("anchor.execution.mode") or _span_attr(span, "anchor.execution.mode")

    if explicit_mode:
        mode = str(explicit_mode)
    elif pod_name or node_name:
        mode = "kubernetes"
    elif container_id:
        mode = "container"
    elif cloud_provider:
        mode = "cloud"
    elif resource("host.name"):
        mode = "local"
    else:
        mode = "unknown"

    known_keys = {
        "container.id",
        "k8s.pod.name",
        "k8s.node.name",
        "cloud.provider",
        "anchor.execution.mode",
        "host.name",
        "host.arch",
        "host.cpu.count",
        "os.type",
        "os.version",
        "process.pid",
        "process.runtime.name",
        "process.runtime.version",
        "service.name",
        "service.instance.id",
        "k8s.cluster.name",
        "k8s.namespace.name",
        "cloud.region",
        "cloud.availability_zone",
    }
    resource_attrs = getattr(getattr(span, "resource", None), "attributes", {}) or {}
    extra = {str(key): _jsonable(value) for key, value in resource_attrs.items() if key not in known_keys}

    return RuntimeEnvironment(
        execution_mode=mode,
        host_name=resource("host.name"),
        os_type=resource("os.type"),
        os_version=resource("os.version"),
        architecture=resource("host.arch"),
        cpu_count=_as_int(resource("host.cpu.count") or resource("process.cpu.count")),
        process_id=_as_int(resource("process.pid")),
        python_version=resource("process.runtime.version"),
        service_name=resource("service.name"),
        service_instance_id=resource("service.instance.id"),
        container_id=container_id,
        pod_name=pod_name,
        node_name=node_name,
        cluster_name=resource("k8s.cluster.name"),
        namespace=resource("k8s.namespace.name"),
        cloud_provider=cloud_provider,
        cloud_region=resource("cloud.region"),
        cloud_availability_zone=resource("cloud.availability_zone"),
        extra_attributes=extra or None,
    )


def _task_telemetry(span: ReadableSpan) -> TaskTelemetry:
    return _execution_telemetry(span, "task")


def _execution_telemetry(span: ReadableSpan, scope: str) -> TaskTelemetry:
    prefix = f"anchor.{scope}."
    metric_names = (
        "cpu_time_ms",
        "cpu_usage_percent",
        "memory_rss_start_mb",
        "memory_rss_end_mb",
        "memory_peak_mb",
    )
    values = {
        name: _as_float(_span_attr(span, f"{prefix}{name}"))
        for name in metric_names
    }
    extra_metrics = {
        "source_span_id": str(_span_id(span)),
        "span_name": span.name,
        "span_kind": _span_attr(span, "openinference.span.kind"),
    }
    wall_time = _span_attr(span, f"{prefix}wall_time_ms")
    if wall_time is not None:
        extra_metrics["wall_time_ms"] = _as_float(wall_time)
    # For MCP calls the BeeAI process still records useful client-side
    # overhead, but it must not replace the server-side task measurements.
    # Preserve it under a separate namespace for analysis.
    call_prefix = "anchor.call."
    call_metrics = {
        name: _as_float(_span_attr(span, f"{call_prefix}{name}"))
        for name in (
            "cpu_time_ms",
            "cpu_usage_percent",
            "memory_rss_start_mb",
            "memory_rss_end_mb",
            "memory_peak_mb",
            "wall_time_ms",
        )
        if _span_attr(span, f"{call_prefix}{name}") is not None
    }
    if call_metrics:
        extra_metrics["call_telemetry"] = call_metrics
    return TaskTelemetry(
        **values,
        extra_metrics=extra_metrics,
    )


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _task_execution_id(span: ReadableSpan, workflow_exec_id: UUID) -> UUID:
    """Use the adapter-provided execution id when available.

    The BeeAI adapter annotates the existing TOOL span with the framework's
    ``RunContext`` id.  A deterministic span-based fallback keeps translation
    correct for traces produced by other OpenTelemetry instrumentations.
    """

    raw_id = _span_attr(span, "anchor.task_exec_id")
    if raw_id is not None:
        try:
            return UUID(str(raw_id))
        except (TypeError, ValueError):
            return uuid5(NAMESPACE_OID, f"task-exec:{workflow_exec_id}:{raw_id}")
    return uuid5(NAMESPACE_OID, f"task-exec:{workflow_exec_id}:{_span_id(span)}")


def _aggregate_model_metrics(spans: Iterable[ReadableSpan]) -> Optional[WorkflowModelMetrics]:
    llm_spans = [span for span in spans if _kind(span) == "LLM"]
    if not llm_spans:
        return None

    models: Dict[str, int] = defaultdict(int)
    providers: Dict[str, int] = defaultdict(int)
    prompt_tokens = completion_tokens = total_tokens = 0
    for span in llm_spans:
        model = _span_attr(span, "llm.model_name")
        provider = _span_attr(span, "llm.provider")
        if model:
            models[str(model)] += 1
        if provider:
            providers[str(provider)] += 1
        prompt_tokens += _as_int(_span_attr(span, "llm.token_count.prompt")) or 0
        completion_tokens += _as_int(_span_attr(span, "llm.token_count.completion")) or 0
        total_tokens += _as_int(_span_attr(span, "llm.token_count.total")) or 0

    return WorkflowModelMetrics(
        llm_call_count=len(llm_spans),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        models=dict(models) or None,
        providers=dict(providers) or None,
    )


@dataclass
class TraceSemanticBundle:
    workflow: Workflow
    workflow_execution: WorkflowExecution
    participants: List[Participant] = field(default_factory=list)
    capabilities: List[Capability] = field(default_factory=list)
    intentions: List[Intention] = field(default_factory=list)
    tasks: List[Task] = field(default_factory=list)
    task_executions: List[TaskExecution] = field(default_factory=list)
    interactions: List[Interaction] = field(default_factory=list)
    relations: List[Relation] = field(default_factory=list)
    attributes: List[Attribute] = field(default_factory=list)
    attribute_values: List[AttributeValue] = field(default_factory=list)
    attribute_relations: List[AttributeRelation] = field(default_factory=list)


class SpanTranslator:
    """Translate a trace without treating every agent span as a task."""

    def translate_trace(self, spans: Iterable[ReadableSpan]) -> Optional[TraceSemanticBundle]:
        ordered = sorted(spans, key=lambda span: (span.start_time or 0, span.end_time or 0))
        if not ordered:
            return None

        root = next((span for span in ordered if getattr(span, "parent", None) is None), ordered[0])
        trace_id = root.context.trace_id
        workflow_exec_id = uuid5(NAMESPACE_OID, f"workflow-execution:{trace_id}")
        service_name = _resource_attr(root, "service.name") or _span_attr(root, "session.name") or "openinference-trace"
        workflow = Workflow(
            workflow_id=uuid5(NAMESPACE_OID, f"workflow:{service_name}"),
            name=str(service_name),
            description="Workflow inferred from OpenInference spans.",
        )
        workflow_execution = WorkflowExecution(
            workflow_exec_id=workflow_exec_id,
            workflow_id=workflow.workflow_id,
            goal=_to_compact_text(_extract_input(root)),
            final_output=_workflow_final_output(_extract_output(root)),
            status=WorkflowStatus.finished if _status_ok(root) else WorkflowStatus.failed,
            started_at=_ns_to_datetime(root.start_time) or datetime.now(timezone.utc),
            ended_at=_ns_to_datetime(root.end_time),
            error_message=None if _status_ok(root) else getattr(root.status, "description", None),
            aggregated_model_metrics=_aggregate_model_metrics(ordered),
            telemetry=_execution_telemetry(root, "workflow"),
            runtime_environment=_runtime_environment(root),
        )

        bundle = TraceSemanticBundle(workflow=workflow, workflow_execution=workflow_execution)
        children_by_parent: Dict[Optional[int], List[ReadableSpan]] = defaultdict(list)
        span_by_id: Dict[int, ReadableSpan] = {}
        for span in ordered:
            children_by_parent[_parent_span_id(span)].append(span)
            span_by_id[_span_id(span)] = span

        participant_by_key: Dict[str, Participant] = {}
        participant_by_span: Dict[int, Participant] = {}
        capability_ids: set[UUID] = set()

        system = self._participant(
            participant_by_key,
            ParticipantType.system,
            "OpenInference System",
            "Synthetic orchestration participant derived from OpenInference spans.",
        )
        bundle.participants.append(system)

        def agent_for_span(span: Optional[ReadableSpan]) -> Optional[Participant]:
            agent_span = self._resolve_agent_span(span, span_by_id) if span is not None else None
            if agent_span is None:
                return None
            key = str(_span_attr(agent_span, "agent.name") or _span_attr(agent_span, "session.name"))
            if not key:
                return None
            participant = self._participant(
                participant_by_key,
                ParticipantType.agent,
                key,
                _span_attr(agent_span, "metadata.agent_description") or _span_attr(agent_span, "agent.description"),
                model_config=_span_model_config(agent_span) or _span_model_config(span),
            )
            participant_by_span[_span_id(span)] = participant
            if participant not in bundle.participants:
                bundle.participants.append(participant)
            return participant

        def register_capabilities(span: ReadableSpan, owner: Optional[Participant]) -> None:
            if owner is None or _kind(span) not in {"AGENT", "LLM"}:
                return
            try:
                declared_specs = _extract_declared_capability_specs(span)
            except (AttributeError, TypeError, ValueError):
                # A provider can emit a non-object invocation_parameters value.
                # That should not prevent the rest of the trace from being
                # translated; the inventory records the malformed shape.
                declared_specs = []
            for spec in declared_specs:
                target_name = str(spec["name"])
                old_type = getattr(spec["capability_type"], "value", str(spec["capability_type"]))
                participant_type = ParticipantType.agent if old_type == "agent_access" else ParticipantType.tool
                target = self._participant(
                    participant_by_key,
                    participant_type,
                    target_name,
                    spec.get("description"),
                    tool_schema=(
                        ToolSchema.model_validate(spec["tool_schema"].model_dump(mode="python"))
                        if spec.get("tool_schema") is not None
                        else None
                    ),
                )
                if target not in bundle.participants:
                    bundle.participants.append(target)
                capability_type = CapabilityType.agent_access if old_type == "agent_access" else CapabilityType.tool_access
                capability_id = uuid5(
                    NAMESPACE_OID,
                    f"capability:{workflow_exec_id}:{owner.participant_id}:{target.participant_id}:{capability_type.value}",
                )
                if capability_id in capability_ids:
                    continue
                capability_ids.add(capability_id)
                bundle.capabilities.append(
                    Capability(
                        capability_id=capability_id,
                        owner_participant_id=owner.participant_id,
                        target_participant_id=target.participant_id,
                        type=capability_type,
                        granted_at=_ns_to_datetime(span.start_time),
                        evidence={
                            "source_span_id": str(_span_id(span)),
                            "source_span_kind": _kind(span),
                            "source": "declared_capability",
                        },
                    )
                )
                if capability_type == CapabilityType.agent_access and target.supervisor_id is None:
                    target.supervisor_id = owner.participant_id

        # First pass: discover all agent participants and only declared capabilities.
        for span in ordered:
            owner = agent_for_span(span)
            register_capabilities(span, owner)

        root_input = _extract_input(root)
        root_agent = agent_for_span(root)
        if root_agent is None:
            root_agent = next(
                (
                    agent_for_span(span)
                    for span in ordered
                    if _kind(span) == "AGENT" and not _is_internal_beeai_agent_lifecycle_span(span)
                ),
                None,
            )

        if root_input is not None:
            user = self._participant(
                participant_by_key,
                ParticipantType.user,
                "Workflow User",
                "Synthetic workflow owner inferred from the root input.",
            )
            if user not in bundle.participants:
                bundle.participants.append(user)
            root_message = Interaction(
                workflow_exec_id=workflow_exec_id,
                source_participant_id=user.participant_id,
                target_participant_id=(root_agent or system).participant_id,
                type=InteractionType.message,
                payload=InteractionPayload(content=_to_compact_text(root_input) or str(root_input)),
                timestamp=_ns_to_datetime(root.start_time) or datetime.now(timezone.utc),
            )
            bundle.interactions.append(root_message)
            workflow_execution.root_interaction_id = root_message.interaction_id

        span_to_interaction: Dict[int, UUID] = {}
        span_to_task_execution: Dict[int, UUID] = {}
        # AGENT spans are containers, not interactions. Track the latest event
        # per participant so model calls, delegations and tools preserve their
        # actual causal sequence even when they share an AGENT parent span.
        last_interaction_by_participant: Dict[UUID, UUID] = {}
        pending_intention_by_participant: Dict[UUID, UUID] = {}
        if workflow_execution.root_interaction_id is not None:
            last_interaction_by_participant[(root_agent or system).participant_id] = workflow_execution.root_interaction_id
        relation_by_key: Dict[tuple[UUID, str], Relation] = {}
        attribute_by_key: Dict[tuple[str, str], Attribute] = {}
        attribute_value_by_key: Dict[tuple[UUID, str, str], AttributeValue] = {}

        def relation_for_task(task: Task, direction: str) -> Relation:
            key = (task.task_id, direction)
            relation = relation_by_key.get(key)
            if relation is None:
                relation = Relation(
                    relation_id=uuid5(
                        NAMESPACE_OID,
                        f"relation:{workflow.workflow_id}:{task.task_id}:{direction}",
                    ),
                    name=f"{task.name}.{direction}",
                    description=f"{direction.capitalize()} attributes for {task.name}.",
                )
                relation_by_key[key] = relation
                bundle.relations.append(relation)
            return relation

        def materialize_relation(
            *,
            relation: Relation,
            task_exec_id: UUID,
            direction: str,
            value: Any,
        ) -> None:
            if value is None:
                return
            for path, item, data_type in _flatten_attribute_values(value):
                attribute_key = (path, data_type)
                attribute = attribute_by_key.get(attribute_key)
                if attribute is None:
                    attribute = Attribute(
                        attribute_id=uuid5(
                            NAMESPACE_OID,
                            f"attribute:{workflow.workflow_id}:{path}:{data_type}",
                        ),
                        name=path,
                        data_type=data_type,
                    )
                    attribute_by_key[attribute_key] = attribute
                    bundle.attributes.append(attribute)

                value_key = (task_exec_id, direction, path)
                attribute_value = attribute_value_by_key.get(value_key)
                if attribute_value is None:
                    attribute_value = AttributeValue(
                        attribute_value_id=uuid5(
                            NAMESPACE_OID,
                            f"attribute-value:{task_exec_id}:{direction}:{path}",
                        ),
                        attribute_id=attribute.attribute_id,
                        value=_jsonable(item),
                        mime_type="application/json",
                        source_task_exec_id=task_exec_id,
                    )
                    attribute_value_by_key[value_key] = attribute_value
                    bundle.attribute_values.append(attribute_value)

                association_id = uuid5(
                    NAMESPACE_OID,
                    f"attribute-relation:{relation.relation_id}:{attribute_value.attribute_value_id}",
                )
                bundle.attribute_relations.append(
                    AttributeRelation(
                        attribute_relation_id=association_id,
                        relation_id=relation.relation_id,
                        attribute_id=attribute.attribute_id,
                        attribute_value_id=attribute_value.attribute_value_id,
                    )
                )

        for span in ordered:
            if _is_internal_beeai_agent_lifecycle_span(span):
                continue
            kind = _kind(span)
            if kind == "AGENT":
                continue

            owner = agent_for_span(span)
            parent_task_exec_id = self._nearest_task_execution(span, span_to_task_execution, span_by_id)
            caused_by = self._causal_parent_interaction(span, span_to_interaction, span_by_id)
            if owner is not None:
                # Prefer the participant's latest event over a structural
                # ancestor (for example, every sibling under one child AGENT
                # span also has the handoff as an ancestor). This preserves
                # model → tool → model order within that agent.
                caused_by = last_interaction_by_participant.get(owner.participant_id) or caused_by
            if caused_by is None:
                caused_by = workflow_execution.root_interaction_id

            if kind == "TOOL" and _is_handoff_tool_span(span):
                child_agent = next(
                    (
                        agent_for_span(child)
                        for child in children_by_parent.get(_span_id(span), [])
                        if _kind(child) == "AGENT"
                    ),
                    None,
                )
                if owner is None or child_agent is None:
                    continue
                handoff_input = _unwrap_tool_payload(_extract_input(span))
                based_on_intention_id = pending_intention_by_participant.pop(owner.participant_id, None)
                payload = InteractionPayload(
                    goal=_to_compact_text(handoff_input),
                    metadata={
                        "handoff_tool_name": _span_attr(span, "tool.name") or span.name,
                        "handoff_arguments": _jsonable(
                            _parse_json_string(_span_attr(span, "metadata.context.tool_call_msg.args"))
                        ),
                    },
                )
                interaction = Interaction(
                    workflow_exec_id=workflow_exec_id,
                    source_participant_id=owner.participant_id,
                    target_participant_id=child_agent.participant_id,
                    type=InteractionType.delegation,
                    related_task_exec_id=parent_task_exec_id,
                    based_on_intention_id=based_on_intention_id,
                    caused_by_interaction_id=caused_by,
                    payload=payload,
                    timestamp=_ns_to_datetime(span.start_time) or datetime.now(timezone.utc),
                )
                bundle.interactions.append(interaction)
                span_to_interaction[_span_id(span)] = interaction.interaction_id
                last_interaction_by_participant[owner.participant_id] = interaction.interaction_id
                # The delegated agent's next interaction is caused by this
                # handoff. Its AGENT container is intentionally not persisted.
                last_interaction_by_participant[child_agent.participant_id] = interaction.interaction_id
                continue

            if kind == "TOOL":
                tool_name = str(_span_attr(span, "tool.name") or span.name)
                raw_input = _extract_input(span)
                raw_output = _extract_output(span)
                tool_input = _unwrap_tool_payload(raw_input)
                tool_output = _unwrap_tool_payload(raw_output)
                tool = self._participant(
                    participant_by_key,
                    ParticipantType.tool,
                    tool_name,
                    _span_attr(span, "tool.description"),
                    tool_schema=_span_tool_schema(span),
                )
                if tool not in bundle.participants:
                    bundle.participants.append(tool)
                intention = self._intention_for_think(span, owner, workflow_exec_id)
                task = self._tool_task(workflow.workflow_id, tool_name, tool.description)
                input_relation = relation_for_task(task, "input")
                output_relation = relation_for_task(task, "output")
                task.input_relation_id = input_relation.relation_id
                task.output_relation_id = output_relation.relation_id
                if not any(item.task_id == task.task_id for item in bundle.tasks):
                    bundle.tasks.append(task)
                task_exec_id = _task_execution_id(span, workflow_exec_id)
                is_think = intention is not None
                based_on_intention_id = (
                    None
                    if is_think or owner is None
                    else pending_intention_by_participant.pop(owner.participant_id, None)
                )
                interaction = Interaction(
                    workflow_exec_id=workflow_exec_id,
                    source_participant_id=(owner or system).participant_id,
                    target_participant_id=tool.participant_id,
                    type=InteractionType.tool_invocation,
                    related_task_exec_id=task_exec_id,
                    based_on_intention_id=based_on_intention_id,
                    caused_by_interaction_id=caused_by,
                    payload=InteractionPayload(
                        input=tool_input,
                        output=tool_output,
                        tool_name=tool_name,
                        tool_arguments=tool_input,
                        tool_result=tool_output,
                    ),
                    timestamp=_ns_to_datetime(span.start_time) or datetime.now(timezone.utc),
                )
                bundle.interactions.append(interaction)
                if intention is not None:
                    intention.created_by_interaction_id = interaction.interaction_id
                    bundle.intentions.append(intention)
                    pending_intention_by_participant[(owner or system).participant_id] = intention.intention_id

                execution = TaskExecution(
                    task_exec_id=task_exec_id,
                    task_id=task.task_id,
                    workflow_exec_id=workflow_exec_id,
                    parent_task_exec_id=parent_task_exec_id,
                    created_by_interaction_id=interaction.interaction_id,
                    assigned_to_participant_id=tool.participant_id,
                    status=TaskStatus.completed if _status_ok(span) else TaskStatus.failed,
                    input=tool_input,
                    output=tool_output,
                    input_relation_id=input_relation.relation_id,
                    output_relation_id=output_relation.relation_id,
                    started_at=_ns_to_datetime(span.start_time),
                    ended_at=_ns_to_datetime(span.end_time),
                    telemetry=_task_telemetry(span),
                    runtime_environment=_runtime_environment(span),
                )
                bundle.task_executions.append(execution)
                materialize_relation(
                    relation=input_relation,
                    task_exec_id=execution.task_exec_id,
                    direction="input",
                    value=tool_input,
                )
                materialize_relation(
                    relation=output_relation,
                    task_exec_id=execution.task_exec_id,
                    direction="output",
                    value=tool_output,
                )
                span_to_task_execution[_span_id(span)] = execution.task_exec_id
                span_to_interaction[_span_id(span)] = interaction.interaction_id
                last_interaction_by_participant[(owner or system).participant_id] = interaction.interaction_id
                continue

            if kind == "LLM":
                based_on_intention_id = (
                    pending_intention_by_participant.pop(owner.participant_id, None)
                    if owner is not None
                    else None
                )
                interaction = Interaction(
                    workflow_exec_id=workflow_exec_id,
                    source_participant_id=(owner or system).participant_id,
                    type=InteractionType.model_invocation,
                    related_task_exec_id=parent_task_exec_id,
                    based_on_intention_id=based_on_intention_id,
                    caused_by_interaction_id=caused_by,
                    payload=InteractionPayload(model_call=_model_call_data(span)),
                    timestamp=_ns_to_datetime(span.start_time) or datetime.now(timezone.utc),
                )
                bundle.interactions.append(interaction)
                span_to_interaction[_span_id(span)] = interaction.interaction_id
                last_interaction_by_participant[(owner or system).participant_id] = interaction.interaction_id

        bundle.participants = list({participant.participant_id: participant for participant in bundle.participants}.values())
        return bundle

    def _participant(
        self,
        registry: Dict[str, Participant],
        participant_type: ParticipantType,
        name: str,
        description: Optional[str] = None,
        model_config: Optional[ModelConfig] = None,
        tool_schema: Optional[ToolSchema] = None,
    ) -> Participant:
        key = f"{participant_type.value}:{name}"
        existing = registry.get(key)
        if existing is not None:
            if existing.description is None and description is not None:
                existing.description = description
            if existing.model_config_data is None and model_config is not None:
                existing.model_config_data = model_config
            if existing.tool_schema is None and tool_schema is not None:
                existing.tool_schema = tool_schema
            return existing
        participant = Participant(
            participant_id=uuid5(NAMESPACE_OID, f"participant:{key}"),
            type=participant_type,
            name=name,
            description=description,
            model_config_data=model_config,
            tool_schema=tool_schema,
        )
        registry[key] = participant
        return participant

    def _resolve_agent_span(
        self,
        span: Optional[ReadableSpan],
        span_by_id: Mapping[int, ReadableSpan],
    ) -> Optional[ReadableSpan]:
        current = span
        while current is not None:
            if _kind(current) == "AGENT" and not _is_internal_beeai_agent_lifecycle_span(current):
                if _span_attr(current, "agent.name") or _span_attr(current, "session.name"):
                    return current
            current = span_by_id.get(_parent_span_id(current))
        return None

    def _nearest_task_execution(
        self,
        span: ReadableSpan,
        task_by_span: Mapping[int, UUID],
        span_by_id: Mapping[int, ReadableSpan],
    ) -> Optional[UUID]:
        current = span_by_id.get(_parent_span_id(span))
        while current is not None:
            task_id = task_by_span.get(_span_id(current))
            if task_id is not None:
                return task_id
            current = span_by_id.get(_parent_span_id(current))
        return None

    def _causal_parent_interaction(
        self,
        span: ReadableSpan,
        interaction_by_span: Mapping[int, UUID],
        span_by_id: Mapping[int, ReadableSpan],
    ) -> Optional[UUID]:
        current = span_by_id.get(_parent_span_id(span))
        while current is not None:
            interaction_id = interaction_by_span.get(_span_id(current))
            if interaction_id is not None:
                return interaction_id
            current = span_by_id.get(_parent_span_id(current))
        return None

    def _tool_task(self, workflow_id: UUID, tool_name: str, description: Optional[str]) -> Task:
        return Task(
            task_id=uuid5(NAMESPACE_OID, f"task:tool:{workflow_id}:{tool_name}"),
            workflow_id=workflow_id,
            name=f"run_{tool_name}",
            description=description or f"Execute tool {tool_name}.",
        )

    def _intention_for_think(
        self,
        span: ReadableSpan,
        owner: Optional[Participant],
        workflow_exec_id: UUID,
    ) -> Optional[Intention]:
        if owner is None or _span_attr(span, "tool.name") != "think":
            return None
        reasoning = _to_compact_text(_extract_input(span))
        if not reasoning:
            return None
        return Intention(
            intention_id=uuid5(NAMESPACE_OID, f"intention:{workflow_exec_id}:{_span_id(span)}"),
            created_by_participant_id=owner.participant_id,
            goal=reasoning,
            reasoning=reasoning,
            confidence=IntentionConfidence.explicit,
            evidence={"source_span_id": str(_span_id(span)), "source": "think_tool"},
            timestamp=_ns_to_datetime(span.start_time) or datetime.now(timezone.utc),
        )


__all__ = ["SpanTranslator", "TraceSemanticBundle"]
