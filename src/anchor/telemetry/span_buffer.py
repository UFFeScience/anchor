"""Trace buffering shared by OpenTelemetry span processors."""

from __future__ import annotations

from collections import defaultdict
from typing import Dict, List

from opentelemetry.sdk.trace import ReadableSpan


class SpanBuffer:
    """Keep ended spans grouped by trace until the root span closes."""

    def __init__(self) -> None:
        self.traces: Dict[int, List[ReadableSpan]] = defaultdict(list)
        self.spans: List[ReadableSpan] = []

    def add(self, span: ReadableSpan) -> None:
        self.traces[span.context.trace_id].append(span)
        self.spans.append(span)

    def pop_trace(self, trace_id: int) -> List[ReadableSpan]:
        return self.traces.pop(trace_id, [])

    def trace_ids(self) -> List[int]:
        return list(self.traces.keys())


__all__ = ["SpanBuffer"]
