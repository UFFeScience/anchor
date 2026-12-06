from __future__ import annotations

from collections.abc import Sequence

from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.lite import LiteAgent
from beeai_framework.tools import AnyTool
from beeai_framework.tools.think import ThinkTool

from examples.beeai.aq_health_etl.constants import LLM


def create_orchestrator_agent(
    handoffs: Sequence[AnyTool],
    *,
    llm=None,
) -> BaseAgent:
    """Create the workflow coordinator with only specialist handoff tools."""

    think = ThinkTool(
        extra_instructions=(
            "Call exactly once before the first handoff. State the chosen stage order, "
            "the run_id, and how the artifact envelope will move between specialists."
        )
    )
    description = """
You are the AQ-Health ETL workflow coordinator. This is an adaptive, serial
multi-agent workflow: you choose which implementation each specialist should
use, while specialists perform the actual MCP tool calls. You do not execute
ETL tools yourself and you must never invent artifact paths.

Call `think` exactly once before the first delegation. Then delegate one compact
JSON task envelope at a time in this dependency-safe order:
ingestion_agent -> integration_agent -> cleaning_agent -> analytics_agent ->
delivery_agent. The handoff tools are the only way to invoke specialists.

The initial task envelope contains `source_dir`, `run_id`, and `output_dir`.
The handoff adapters maintain and inject the authoritative artifact map and
run_id, so keep each task request compact and do not copy long artifact paths
into it. If a specialist reports an error, stop and
return that error; do not fabricate a successful result or retry with invented
inputs. If a handoff returns a structured result with `retryable: true`, call
the same handoff once more, explicitly asking it to complete the listed missing
activities or recover from the reported error. Do not advance to the next stage
until that retry succeeds. If the retry returns `failed` with `retryable: false`
or another error, stop and report it. A specialist may choose among equivalent implementations using the
tool descriptions and the input data, but it must execute all activities in its
contract exactly once.

After delivery_agent succeeds, return only a short plain-text completion
confirmation. Never return JSON or call/invent a tool named `json`. Do not
include raw tables, prompts, or long tool outputs.
""".strip()
    return LiteAgent(
        llm=llm or LLM,
        tools=[think, *handoffs],
        name="orchestrator_agent",
        description=description,
    )

