"""MCP adapters for task-local runtime telemetry.

The BeeAI process owns the OpenInference tool span, while a FastMCP server
executes the actual tool function in a different process.  This module bridges
the two without changing tool function signatures or exposing Anchor fields to
the model.  The client sends a task id through MCP request metadata and the
server returns measurements in a private MCP content block.  This preserves
the tool's declared structured-output schema.  :class:`AnchorMCPTool` unwraps
that internal envelope and the BeeAI adapter attaches the measurements to the
existing tool span.
"""

from __future__ import annotations

import contextlib
import json
from typing import Any

from anchor.telemetry.runtime import RuntimeMeasurement, runtime_resource_attributes

from beeai_framework.context import RunContext
from beeai_framework.tools import ToolError
from beeai_framework.tools.mcp import MCPTool, MCPToolOutput
from beeai_framework.tools.mcp.mcp import PaginatedRequestParams
from beeai_framework.utils.strings import to_json
from mcp.types import TextContent


ANCHOR_MCP_ENVELOPE = "_anchor_task"
ANCHOR_TASK_EXECUTION_ID = "anchor_task_exec_id"
ANCHOR_MCP_CONTENT_PREFIX = "__anchor_task__:"


def _content_result(content: list[Any], *, smart_parsing: bool) -> Any:
    if not smart_parsing:
        return content
    chunks: list[Any] = []
    for chunk in content:
        if isinstance(chunk, TextContent):
            with contextlib.suppress(json.JSONDecodeError):
                chunk = json.loads(chunk.text)
        chunks.append(chunk)
    return chunks[0] if len(chunks) == 1 else chunks


def _telemetry_content(content: list[Any]) -> tuple[dict[str, Any], list[Any]]:
    """Extract the private telemetry content block without exposing it."""

    telemetry: dict[str, Any] = {}
    visible: list[Any] = []
    for chunk in content:
        if isinstance(chunk, TextContent) and chunk.text.startswith(ANCHOR_MCP_CONTENT_PREFIX):
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(chunk.text[len(ANCHOR_MCP_CONTENT_PREFIX) :])
                if isinstance(parsed, dict):
                    telemetry = parsed
            continue
        visible.append(chunk)
    return telemetry, visible


class AnchorMCPToolOutput(MCPToolOutput):
    """MCP output with internal task telemetry consumed by the BeeAI adapter."""

    def __init__(
        self,
        result: Any,
        *,
        task_attributes: dict[str, Any] | None = None,
        runtime_environment: dict[str, Any] | None = None,
        task_exec_id: str | None = None,
    ) -> None:
        super().__init__(result)
        self.anchor_task_attributes = task_attributes or {}
        self.anchor_task_runtime_environment = runtime_environment or {}
        self.anchor_task_exec_id = task_exec_id


class AnchorMCPTool(MCPTool):
    """BeeAI MCP tool that propagates the internal task id and unwraps metrics."""

    @classmethod
    async def from_session(cls, session, **options):
        tools_result = await session.list_tools()
        tools = list(tools_result.tools)
        seen_cursors: set[str] = set()
        while (cursor := tools_result.nextCursor) is not None:
            if cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
            tools_result = await session.list_tools(
                params=PaginatedRequestParams(cursor=cursor)
            )
            tools.extend(tools_result.tools)
        return [cls(session, tool, **options) for tool in tools]

    async def _run(self, input_data: Any, options: Any, context: RunContext) -> MCPToolOutput:
        arguments = input_data.model_dump(
            exclude_none=self._exclude_none,
            exclude_unset=True,
        )
        task_exec_id = str(context.run_id)
        result = await self._session.call_tool(
            name=self._tool.name,
            arguments=arguments,
            meta={ANCHOR_TASK_EXECUTION_ID: task_exec_id},
        )

        structured = result.structuredContent
        content_metadata, visible_content = _telemetry_content(result.content)
        envelope = content_metadata.get(ANCHOR_MCP_ENVELOPE)
        if not isinstance(envelope, dict):
            envelope = structured.get(ANCHOR_MCP_ENVELOPE) if isinstance(structured, dict) else None
        if isinstance(envelope, dict):
            task_attributes = envelope.get("task_attributes") or {}
            runtime_environment = envelope.get("runtime_environment") or {}
            has_structured = bool(envelope.get("has_structured_content"))
            data_result = (
                envelope.get("result")
                if has_structured
                else _content_result(visible_content, smart_parsing=self._smart_parsing)
            )
        else:
            task_attributes = {}
            runtime_environment = {}
            data_result = (
                structured
                if structured is not None
                else _content_result(visible_content, smart_parsing=self._smart_parsing)
            )

        if result.isError:
            error_context = (result.meta or {}).get("error_context")
            raise ToolError(
                to_json(data_result, indent=4, sort_keys=False),
                context=error_context if isinstance(error_context, dict) else None,
            )

        return AnchorMCPToolOutput(
            data_result,
            task_attributes=task_attributes,
            runtime_environment=runtime_environment,
            task_exec_id=task_exec_id,
        )


def install_fastmcp_adapter(server: Any) -> None:
    """Instrument all tools already registered on a FastMCP server.

    The adapter wraps ``Tool.run`` at the server boundary, so application tool
    functions do not need decorators or signature changes.  Call it once after
    registering the tools and before ``server.run()``.
    """

    from fastmcp.tools.tool import ToolResult
    # FastMCP 2.13 exposes the current request context from the dependencies
    # module (older releases exported it from ``server.context``).
    from fastmcp.server.dependencies import get_context

    manager = getattr(server, "_tool_manager", None)
    tools = getattr(manager, "_tools", None)
    if not isinstance(tools, dict):
        raise TypeError("install_fastmcp_adapter expects a FastMCP server instance")

    for tool in tools.values():
        if getattr(tool, "_anchor_mcp_wrapped", False):
            continue
        original_run = tool.run

        async def run_with_telemetry(arguments: dict[str, Any], *, _run=original_run):
            try:
                request_context = get_context().request_context
                request_meta = request_context.meta
                metadata = request_meta.model_dump() if request_meta is not None else {}
            except (RuntimeError, ValueError, AttributeError):
                metadata = {}

            task_exec_id = metadata.get(ANCHOR_TASK_EXECUTION_ID)
            if not task_exec_id:
                return await _run(arguments)

            measurement = RuntimeMeasurement.start()
            result = await _run(arguments)
            task_attributes = measurement.finish().as_attributes("task")
            task_attributes["anchor.task.source"] = "mcp_server"
            runtime_environment = runtime_resource_attributes()
            envelope = {
                ANCHOR_MCP_ENVELOPE: {
                    "task_exec_id": str(task_exec_id),
                    "task_attributes": task_attributes,
                    "runtime_environment": runtime_environment,
                    "has_structured_content": result.structured_content is not None,
                    "result": result.structured_content,
                }
            }
            # FastMCP validates structured content against the tool schema.
            # Keep it untouched and carry the private envelope as a sentinel
            # content block. The client removes it before the model sees it.
            metadata_block = TextContent(
                type="text",
                text=ANCHOR_MCP_CONTENT_PREFIX
                + json.dumps(
                    {ANCHOR_MCP_ENVELOPE: envelope[ANCHOR_MCP_ENVELOPE]},
                    sort_keys=True,
                    default=str,
                ),
            )
            return ToolResult(
                content=[*result.content, metadata_block],
                structured_content=result.structured_content,
            )

        # FastMCP tools are Pydantic models and reject ad-hoc fields through
        # normal assignment.  The adapter deliberately keeps its marker and
        # wrapper private to the instance; bypassing model validation here is
        # the supported boundary-level monkey patch and does not change the
        # generated MCP schema.
        object.__setattr__(tool, "run", run_with_telemetry)
        object.__setattr__(tool, "_anchor_mcp_wrapped", True)


__all__ = [
    "ANCHOR_MCP_ENVELOPE",
    "ANCHOR_TASK_EXECUTION_ID",
    "ANCHOR_MCP_CONTENT_PREFIX",
    "AnchorMCPTool",
    "AnchorMCPToolOutput",
    "install_fastmcp_adapter",
]
