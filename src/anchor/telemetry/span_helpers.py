"""Small OpenTelemetry extraction helpers shared by Anchor adapters.

The helpers intentionally know nothing about a persistence backend or a
framework-specific collector.  They are the common boundary between raw OTel
spans and the semantic translator.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import json
from typing import Any, Dict, Iterable, List, Mapping, Optional
from uuid import UUID

from opentelemetry.sdk.trace import ReadableSpan

from anchor.model.provenance import CapabilityType, ToolSchema


def _ns_to_datetime(timestamp_ns: Optional[int]) -> Optional[datetime]:
    if timestamp_ns is None:
        return None
    return datetime.fromtimestamp(timestamp_ns / 1e9, tz=timezone.utc)


def _status_ok(span: ReadableSpan) -> bool:
    status = getattr(span, "status", None)
    code = getattr(status, "status_code", status)
    if code is None:
        return True
    return str(code).upper().endswith("OK")


def _span_attributes(span: ReadableSpan) -> Mapping[str, Any]:
    return getattr(span, "attributes", None) or {}


def _attr_from_mapping(attrs: Mapping[str, Any], key: str) -> Any:
    if key in attrs:
        return attrs[key]
    current: Any = attrs
    for part in key.split("."):
        if isinstance(current, Mapping):
            if part not in current:
                return None
            current = current[part]
        else:
            current = getattr(current, part, None)
        if current is None:
            return None
    return current


def _span_attr(span: ReadableSpan, key: str, default: Any = None) -> Any:
    value = _attr_from_mapping(_span_attributes(span), key)
    return default if value is None else value


def _resource_attr(span: ReadableSpan, key: str, default: Any = None) -> Any:
    attrs = getattr(getattr(span, "resource", None), "attributes", None) or {}
    value = _attr_from_mapping(attrs, key)
    return default if value is None else value


def _parse_json_string(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    candidate = value.strip()
    if not candidate or candidate[0] not in "{[":
        return value
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    return value


def _extract_typed_value(span: ReadableSpan, value_key: str, mime_key: Optional[str] = None) -> Any:
    value = _span_attr(span, value_key)
    if value is None:
        return None
    return _jsonable(_parse_json_string(value))


def _extract_input(span: ReadableSpan) -> Any:
    for key, mime_key in (
        ("input.value", "input.mime_type"),
        ("input", None),
        ("llm.input_messages", None),
        ("message.input", None),
    ):
        value = _extract_typed_value(span, key, mime_key)
        if value is not None:
            return value
    return None


def _extract_output(span: ReadableSpan) -> Any:
    for key, mime_key in (
        ("output.value", "output.mime_type"),
        ("output", None),
        ("llm.output_messages", None),
        ("message.output", None),
    ):
        value = _extract_typed_value(span, key, mime_key)
        if value is not None:
            return value
    return None


def _to_compact_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, Mapping):
        for key in ("input", "task", "thoughts", "response", "output", "goal", "content", "text", "delta"):
            compact = _to_compact_text(value.get(key))
            if compact:
                return compact
        return json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True)
    if isinstance(value, list):
        texts = [text for item in value if (text := _to_compact_text(item))]
        return "\n".join(texts) if texts else None
    return str(value)


def _extract_tool_schema(span: ReadableSpan) -> Optional[ToolSchema]:
    input_schema = _parse_json_string(_span_attr(span, "tool.parameters"))
    if input_schema is None:
        input_schema = _parse_json_string(_span_attr(span, "tool.json_schema"))
    output_schema = _parse_json_string(_span_attr(span, "tool.output_schema"))
    if input_schema is None and output_schema is None:
        return None
    return ToolSchema(input_schema=_jsonable(input_schema), output_schema=_jsonable(output_schema))


def _iter_tools_in_value(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        tools = value.get("tools")
        if isinstance(tools, list):
            yield from (tool for tool in tools if isinstance(tool, Mapping))
        for child in value.values():
            yield from _iter_tools_in_value(child)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_tools_in_value(item)


def _capability_spec(name: Any, input_schema: Any, description: Any) -> dict[str, Any]:
    schema_title = input_schema.get("title") if isinstance(input_schema, Mapping) else None
    capability_type = CapabilityType.agent_access if schema_title == "HandoffSchema" else CapabilityType.tool_access
    return {
        "name": str(name),
        "capability_type": capability_type,
        "description": description,
        "tool_schema": (
            ToolSchema(input_schema=_jsonable(input_schema), output_schema=None)
            if input_schema is not None and capability_type == CapabilityType.tool_access
            else None
        ),
    }


def _extract_declared_capability_specs(span: ReadableSpan) -> List[Dict[str, Any]]:
    specs: List[Dict[str, Any]] = []
    for tool in _iter_tools_in_value(_extract_input(span)):
        if tool.get("name"):
            specs.append(_capability_spec(tool["name"], tool.get("input_schema") or tool.get("parameters"), tool.get("description")))

    invocation_params = _parse_json_string(_span_attr(span, "llm.invocation_parameters"))
    if not isinstance(invocation_params, Mapping):
        return specs
    any_of = (
        invocation_params.get("response_format", {})
        .get("json_schema", {})
        .get("schema", {})
        .get("anyOf", [])
    )
    if not isinstance(any_of, list):
        return specs
    for item in any_of:
        if not isinstance(item, Mapping) or not isinstance(item.get("properties"), Mapping):
            continue
        properties = item["properties"]
        name_prop = properties.get("name")
        parameters_prop = properties.get("parameters")
        if not isinstance(name_prop, Mapping):
            continue
        name = name_prop.get("const") or item.get("title")
        if not name:
            continue
        description = item.get("description") or name_prop.get("description")
        if isinstance(parameters_prop, Mapping):
            description = description or parameters_prop.get("description")
        specs.append(_capability_spec(name, parameters_prop, description))
    return specs


def _is_handoff_tool_span(span: ReadableSpan) -> bool:
    if str(_span_attr(span, "openinference.span.kind", "")).upper() != "TOOL":
        return False
    class_name = str(_span_attr(span, "metadata.class_name", ""))
    if class_name == "HandoffTool" or class_name.endswith("HandoffTool"):
        return True
    schema = _parse_json_string(_span_attr(span, "tool.json_schema"))
    return isinstance(schema, Mapping) and schema.get("title") == "HandoffSchema"


def _is_internal_beeai_agent_lifecycle_span(span: ReadableSpan) -> bool:
    if str(_span_attr(span, "openinference.span.kind", "")).upper() != "AGENT":
        return False
    if _span_attr(span, "agent.name"):
        return False
    return _span_attr(span, "metadata.path") in {
        "agent.requirement.requirement.init",
        "agent.requirement.final_answer",
    }


__all__ = [
    "_extract_declared_capability_specs",
    "_extract_input",
    "_extract_output",
    "_extract_tool_schema",
    "_is_handoff_tool_span",
    "_is_internal_beeai_agent_lifecycle_span",
    "_jsonable",
    "_ns_to_datetime",
    "_parse_json_string",
    "_resource_attr",
    "_span_attr",
    "_status_ok",
    "_to_compact_text",
]
