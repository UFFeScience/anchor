from __future__ import annotations

from typing import Any, Self

from beeai_framework.agents.base import BaseAgent
from beeai_framework.context import RunContext
from beeai_framework.emitter import Emitter
from beeai_framework.runnable import Runnable
from beeai_framework.tools import StringToolOutput, Tool, ToolRunOptions
from beeai_framework.tools.handoff import HandoffSchema
from beeai_framework.utils.cloneable import Cloneable
from beeai_framework.utils.strings import to_safe_word


IGNORED_RETURN_TOOL_NAMES = {"final_answer", "think", "provenance_agent"}


class IsolatedHandoffTool(Tool[HandoffSchema, ToolRunOptions, StringToolOutput]):
    """Delegate a task to an agent without propagating the caller memory."""

    def __init__(
        self,
        target: Runnable[Any],
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> None:
        super().__init__()
        self._target = target
        if isinstance(target, BaseAgent):
            self._name = name or target.meta.name
            self._description = description or target.meta.description
        else:
            self._name = name or target.__class__.__name__
            self._description = description or (target.__class__.__doc__ or "")

        self._name = to_safe_word(self._name)

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def input_schema(self) -> type[HandoffSchema]:
        return HandoffSchema

    async def _run(self, input: HandoffSchema, options: ToolRunOptions | None, context: RunContext) -> StringToolOutput:
        target: Runnable[Any] = await self._target.clone() if isinstance(self._target, Cloneable) else self._target
        if isinstance(target, BaseAgent):
            target.memory.reset()

        task = input.task
        if isinstance(target, BaseAgent):
            # LiteAgent intentionally has no hidden system prompt. Inject the
            # specialist's explicit contract into each isolated invocation.
            description = target.meta.description.strip()
            if description:
                task = f"SPECIALIST INSTRUCTIONS:\n{description}\n\nTASK:\n{task}"
        response = await target.run(task)
        tool_output = _last_domain_tool_output(response)
        return StringToolOutput(tool_output or response.last_message.text)

    def _create_emitter(self) -> Emitter:
        return Emitter.root().child(namespace=["tool", "isolated_handoff"], creator=self)

    async def clone(self) -> Self:
        tool = self.__class__(
            target=self._target,
            name=self._name,
            description=self._description,
        )
        tool._cache = await self._cache.clone()
        tool.middlewares.extend(self.middlewares)
        return tool


def _last_domain_tool_output(response: Any) -> str | None:
    state = getattr(response, "state", None)
    for step in reversed(getattr(state, "steps", [])):
        tool = getattr(step, "tool", None)
        if tool is None or getattr(step, "error", None):
            continue
        tool_name = getattr(tool, "name", "")
        if tool_name in IGNORED_RETURN_TOOL_NAMES:
            continue
        output = getattr(step, "output", None)
        if output is None:
            continue
        text = output.get_text_content()
        if text:
            return text

    # LiteAgent returns a plain AgentOutput rather than RequirementAgent's
    # state/steps structure. Its output contains ToolMessage instances.
    for message in reversed(getattr(response, "output", [])):
        get_results = getattr(message, "get_tool_results", None)
        if not get_results:
            continue
        for result in reversed(get_results()):
            if getattr(result, "tool_name", "") in IGNORED_RETURN_TOOL_NAMES:
                continue
            text = getattr(result, "result", None)
            if text:
                return text
    return None
