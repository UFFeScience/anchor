"""Sanitized inventory of OpenTelemetry spans for model/collector validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from opentelemetry.sdk.trace import ReadableSpan

from anchor.telemetry.legacy_collector import (
    _extract_declared_capability_specs,
    _jsonable,
    _span_attr,
)


_SENSITIVE_KEY_PARTS = (
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "password",
    "secret",
    "access_token",
    "refresh_token",
    "bearer_token",
    "api_token",
)


def _is_sensitive_key(key: Any) -> bool:
    normalized = str(key).lower().replace("-", "_")
    return any(part in normalized for part in _SENSITIVE_KEY_PARTS)


def _sanitize(value: Any, key: Any = "") -> Any:
    if _is_sensitive_key(key):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {str(child_key): _sanitize(child_value, child_key) for child_key, child_value in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_sanitize(item, key) for item in value]
    if isinstance(value, bytes):
        return f"[bytes:{len(value)}]"
    return _jsonable(value)


def _resource_attributes(span: ReadableSpan) -> Mapping[str, Any]:
    return getattr(getattr(span, "resource", None), "attributes", {}) or {}


def inventory_record(span: ReadableSpan) -> dict[str, Any]:
    """Return a JSON-safe, secret-redacted summary of one span."""

    attributes = getattr(span, "attributes", {}) or {}
    resource = _resource_attributes(span)
    kind = str(_span_attr(span, "openinference.span.kind", "")).upper()
    capability_candidates: list[dict[str, Any]] = []
    delegation_candidates: list[dict[str, Any]] = []
    if kind in {"AGENT", "LLM"}:
        try:
            for spec in _extract_declared_capability_specs(span):
                capability_type = getattr(spec.get("capability_type"), "value", spec.get("capability_type"))
                candidate = {
                    "name": spec.get("name"),
                    "capability_type": capability_type,
                    "description": spec.get("description"),
                    "has_tool_schema": spec.get("tool_schema") is not None,
                }
                if capability_type == "agent_access":
                    delegation_candidates.append(candidate)
                else:
                    capability_candidates.append(candidate)
        except (AttributeError, TypeError, ValueError):
            # Inventory should never prevent a workflow from completing if a
            # provider emits an unusual invocation_parameters shape.
            capability_candidates.append({"error": "capability extraction failed"})

    return {
        "trace_id": str(getattr(getattr(span, "context", None), "trace_id", "")),
        "span_id": str(getattr(getattr(span, "context", None), "span_id", "")),
        "parent_span_id": str(getattr(getattr(span, "parent", None), "span_id", ""))
        if getattr(span, "parent", None) is not None
        else None,
        "name": span.name,
        "kind": kind,
        "start_time": getattr(span, "start_time", None),
        "end_time": getattr(span, "end_time", None),
        "attribute_keys": sorted(str(key) for key in attributes),
        "resource_attribute_keys": sorted(str(key) for key in resource),
        "attributes": _sanitize(dict(attributes)),
        "resource_attributes": _sanitize(dict(resource)),
        "capability_candidates": capability_candidates,
        "delegation_candidates": delegation_candidates,
    }


def build_inventory(spans: Iterable[ReadableSpan]) -> dict[str, Any]:
    records = [inventory_record(span) for span in spans]
    trace_ids = sorted({record["trace_id"] for record in records})
    return {
        "format": "anchor.span-inventory.v1",
        "trace_ids": trace_ids,
        "span_count": len(records),
        "spans": records,
    }


def write_inventory(
    spans: Iterable[ReadableSpan],
    path: str | Path,
    *,
    append: bool = True,
) -> Path:
    """Write a sanitized inventory as one JSON document per trace."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with destination.open(mode, encoding="utf-8") as file:
        json.dump(build_inventory(spans), file, ensure_ascii=False, default=str)
        file.write("\n")
    return destination


__all__ = ["build_inventory", "inventory_record", "write_inventory"]
