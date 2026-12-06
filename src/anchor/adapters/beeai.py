"""Anchor integration for BeeAI's OpenInference instrumentation.

BeeAI's OpenInference instrumentor buffers framework events in a
``SpanWrapper`` and materializes the OpenTelemetry span when the root run
finishes.  This adapter enriches that wrapper at the tool boundary so the
resulting ``TOOL`` span carries Anchor's task-execution identity without
creating a second span or coupling the provenance translator to BeeAI.

The imports are intentionally lazy: BeeAI is an optional dependency of Anchor
and importing the base package must continue to work without the ``beeai``
extra installed.
"""

import json
from typing import Any, TYPE_CHECKING

from anchor.telemetry.runtime import RuntimeMeasurement, TASK_EXECUTION_ID_ATTRIBUTE

if TYPE_CHECKING:
    from beeai_framework.emitter import EventMeta
    from beeai_framework.context import RunContextStartEvent


def is_handoff_tool(tool: Any) -> bool:
    """Return whether a BeeAI tool represents agent delegation.

    Handoffs are interactions in Anchor's model, not task executions.  The
    check deliberately uses the schema/class names so it also covers custom
    handoff implementations such as ``IsolatedHandoffTool``.
    """

    schema = getattr(tool, "input_schema", None)
    schema_name = getattr(schema, "__name__", "")
    if schema_name == "HandoffSchema":
        return True
    return type(tool).__name__.endswith("HandoffTool")


def install_beeai_adapter() -> None:
    """Install Anchor's BeeAI tool processor.

    This only changes the BeeAI/OpenInference processor registry.  The
    OpenTelemetry provider and the instrumentor remain configured by
    :func:`anchor.observability.beeai.setup_observability`.
    """

    from beeai_framework.tools.tool import Tool
    from openinference.instrumentation.beeai.processors.locator import ProcessorLocator

    # ``locate`` normally performs this lazy load.  Load it explicitly before
    # replacing the Tool entry, otherwise the first event could overwrite our
    # adapter with the stock ToolProcessor.
    ProcessorLocator._load()
    ProcessorLocator.entries[Tool] = AnchorToolProcessor

    # Agent/workflow processors are wrapped as well, but only root runs are
    # measured.  This gives WorkflowExecution its own runtime interval while
    # preserving the framework's processor behavior for child runs.
    for target_cls, processor_cls in list(ProcessorLocator.entries.items()):
        if target_cls is Tool or getattr(processor_cls, "_anchor_root_wrapper", False):
            continue
        ProcessorLocator.entries[target_cls] = _build_root_processor_class(processor_cls)


def _task_execution_id(run_id: Any) -> str:
    """Normalize BeeAI's run id for use as Anchor's task execution id."""

    return str(run_id)


class AnchorToolProcessor:
    """BeeAI ToolProcessor that annotates non-handoff tool spans.

    The base class is imported lazily in ``__init__`` so importing this module
    remains safe when BeeAI is not installed.  The concrete subclass is built
    once at import time below when the adapter is installed.
    """

    # Replaced by ``_build_processor_class`` below.  This declaration keeps
    # static type checkers and documentation useful without importing BeeAI.
    def __new__(cls, *args: Any, **kwargs: Any):  # pragma: no cover - guard only
        raise RuntimeError("install_beeai_adapter() must initialize this class")


def _build_processor_class() -> type:
    from openinference.instrumentation.beeai.processors.tool import ToolProcessor

    class _AnchorToolProcessor(ToolProcessor):
        def __init__(self, event: "RunContextStartEvent", meta: "EventMeta") -> None:
            super().__init__(event, meta)

            tool = meta.creator.instance
            self._anchor_is_handoff = is_handoff_tool(tool)
            # MCP tools execute in a separate server process.  The local
            # measurement below is therefore call overhead; the MCP adapter
            # replaces the task metrics with measurements returned by the
            # server process after the tool function has completed.
            from beeai_framework.tools.mcp import MCPTool

            self._anchor_is_mcp = isinstance(tool, MCPTool)
            self._anchor_task_measurement = (
                None if self._anchor_is_handoff else RuntimeMeasurement.start()
            )
            trace = getattr(meta, "trace", None)
            self._anchor_workflow_measurement = (
                RuntimeMeasurement.start()
                if trace is not None
                and getattr(trace, "parent_run_id", None) is None
                and not self._anchor_is_handoff
                else None
            )
            if self._anchor_is_handoff:
                return

            # ``self.run_id`` is the BeeAI RunContext id for this tool
            # invocation.  It is stable across the deferred SpanWrapper -> OTel
            # materialization and therefore is the natural task_exec_id.
            self.span.set_attribute(
                TASK_EXECUTION_ID_ATTRIBUTE,
                _task_execution_id(self.run_id),
            )

        async def end(self, event: Any, meta: "EventMeta") -> None:
            if self._anchor_task_measurement is not None:
                scope = "call" if self._anchor_is_mcp else "task"
                self.span.set_attributes(
                    self._anchor_task_measurement.finish().as_attributes(scope)
                )
            if self._anchor_workflow_measurement is not None:
                self.span.set_attributes(
                    self._anchor_workflow_measurement.finish().as_attributes("workflow")
                )
            await super().end(event, meta)
            # AnchorMCPTool keeps the server-side envelope off the model
            # context and exposes it only on the output object.  Attach it to
            # the existing BeeAI TOOL span so translation creates one
            # TaskExecution with the actual server metrics.
            if self._anchor_is_mcp:
                output = getattr(event, "output", None)
                task_attributes = getattr(output, "anchor_task_attributes", None) or {}
                if task_attributes:
                    self.span.set_attributes(task_attributes)
                runtime_environment = getattr(output, "anchor_task_runtime_environment", None) or {}
                if runtime_environment:
                    self.span.set_attribute(
                        "anchor.task.runtime_environment_json",
                        json.dumps(runtime_environment, sort_keys=True, default=str),
                    )
                task_exec_id = getattr(output, "anchor_task_exec_id", None)
                if task_exec_id:
                    self.span.set_attribute(TASK_EXECUTION_ID_ATTRIBUTE, str(task_exec_id))
            # Handoff completion is validated inside the AQ-Health adapter. A
            # structured incomplete result must remain visible as an error on
            # the existing delegation/tool span, even though returning a
            # normal tool output lets the orchestrator perform recovery.
            if self._anchor_is_handoff:
                failure = getattr(event.output, "anchor_failure", None)
                if failure:
                    from opentelemetry.trace import StatusCode

                    reason = str(failure.get("error") or failure.get("status") or "handoff incomplete")
                    try:
                        # OTel spans accept an optional description, while
                        # BeeAI's deferred SpanWrapper accepts only the code.
                        self.span.set_status(StatusCode.ERROR, reason)
                    except TypeError:
                        self.span.set_status(StatusCode.ERROR)
                        self.span.set_attribute("anchor.handoff.error", reason)
                    self.span.set_attribute("anchor.handoff.status", str(failure.get("status", "failed")))
                    self.span.set_attribute("anchor.handoff.retryable", bool(failure.get("retryable", False)))
                    self.span.set_attribute("anchor.handoff.retry_count", int(failure.get("retry_count", 0)))
                    missing = failure.get("missing_artifacts", [])
                    if missing:
                        self.span.set_attribute("anchor.handoff.missing_artifacts", ",".join(map(str, missing)))

    _AnchorToolProcessor.__name__ = "AnchorToolProcessor"
    _AnchorToolProcessor.__qualname__ = "AnchorToolProcessor"
    return _AnchorToolProcessor


def _build_root_processor_class(processor_cls: type) -> type:
    """Add workflow metrics to a BeeAI processor without changing its logic."""

    class _AnchorRootProcessor(processor_cls):
        _anchor_root_wrapper = True

        def __init__(self, event: "RunContextStartEvent", meta: "EventMeta") -> None:
            super().__init__(event, meta)
            trace = getattr(meta, "trace", None)
            self._anchor_workflow_measurement = (
                RuntimeMeasurement.start()
                if trace is not None and getattr(trace, "parent_run_id", None) is None
                else None
            )

        async def end(self, event: Any, meta: "EventMeta") -> None:
            if self._anchor_workflow_measurement is not None:
                self.span.set_attributes(
                    self._anchor_workflow_measurement.finish().as_attributes("workflow")
                )
            await super().end(event, meta)

    _AnchorRootProcessor.__name__ = f"Anchor{processor_cls.__name__}"
    _AnchorRootProcessor.__qualname__ = _AnchorRootProcessor.__name__
    return _AnchorRootProcessor


# Resolve the subclass only when BeeAI is present.  ``install_beeai_adapter``
# is the public entry point and replaces this placeholder on first use.
try:  # pragma: no cover - exercised in BeeAI integration tests
    AnchorToolProcessor = _build_processor_class()
except ImportError:  # pragma: no cover - base Anchor install without extras
    pass


__all__ = [
    "AnchorToolProcessor",
    "TASK_EXECUTION_ID_ATTRIBUTE",
    "install_beeai_adapter",
    "is_handoff_tool",
]
