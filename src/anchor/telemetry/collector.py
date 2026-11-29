"""OpenTelemetry collector that persists Anchor's provenance model."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, List, Optional

from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor

from anchor.telemetry.legacy_collector import SpanBuffer
from anchor.telemetry.persistence.provenance_sqlite import TracePersistence
from anchor.telemetry.translator import SpanTranslator, TraceSemanticBundle


class SpanCollector(SpanProcessor):
    """Buffer complete traces, translate them, and persist them to SQLite."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        inventory_path: Optional[str] = None,
    ) -> None:
        self.buffer = SpanBuffer()
        self.translator = SpanTranslator()
        self.persistence = TracePersistence(db_path)
        self.inventory_path = inventory_path or os.getenv("ANCHOR_SPAN_INVENTORY_PATH")
        self.bundles: List[TraceSemanticBundle] = []

    @property
    def spans(self) -> list[ReadableSpan]:
        return self.buffer.spans

    def on_start(self, span: ReadableSpan, parent_context: Optional[Any] = None) -> None:
        return None

    def on_end(self, span: ReadableSpan) -> None:
        self.buffer.add(span)
        if span.parent is None:
            self.process_trace(span.context.trace_id)

    def shutdown(self) -> None:
        for trace_id in self.buffer.trace_ids():
            self.process_trace(trace_id)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        for trace_id in self.buffer.trace_ids():
            self.process_trace(trace_id)
        return True

    def process_trace(self, trace_id: int) -> Optional[TraceSemanticBundle]:
        spans = self.buffer.pop_trace(trace_id)
        if not spans:
            return None

        if self.inventory_path:
            from anchor.telemetry.span_inventory import write_inventory

            write_inventory(spans, self.inventory_path)

        bundle = self.translator.translate_trace(spans)
        if bundle is None:
            return None
        self.persistence.persist(bundle)
        self.bundles.append(bundle)
        return bundle


__all__ = ["SpanCollector"]
