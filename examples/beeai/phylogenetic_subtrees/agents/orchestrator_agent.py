from typing import List
from beeai_framework.tools.mcp import MCPTool
from beeai_framework.tools.think import ThinkTool
from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.lite import LiteAgent

from examples.beeai.phylogenetic_subtrees.constants import LLM


def create_orchestrator_agent(tools, llm=None) -> BaseAgent:
    if not llm:
        llm = LLM

    tools.append(
        ThinkTool(
            extra_instructions=(
                "Call this exactly once before the first handoff to state the next stage and the path "
                "you will pass to it. Do not call it again unless recovery is required."
            )
        )
    )

    return LiteAgent(
        llm=llm,
        tools=tools,
        name="orchestrator_agent",
        description=(
            "You are a bioinformatics workflow coordinator. "
            "Before the first handoff, call the think tool exactly once to state the planned next stage "
            "and the input path. "
            "Coordinate exactly four handoffs in this order: validation_agent, msa_agent, tree_agent, "
            "subtree_agent. Delegate one stage at a time. Pass the exact path returned by each stage to "
            "the next stage. Validation may return {\"result\": true}; in that case reuse the original "
            "input directory as the validated path and continue without calling validation again. "
            "Do not perform bioinformatics yourself. Do not finish after validation. "
            "After subtree_agent succeeds, return only its result path."
        ),
    )
