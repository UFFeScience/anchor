from typing import List
from beeai_framework.tools.mcp import MCPTool
from beeai_framework.tools.think import ThinkTool
from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.requirement import RequirementAgent
from beeai_framework.agents.requirement.requirements.conditional import ConditionalRequirement

from examples.beeai.synthetic_phylogenetic_subtrees.constants import create_llm
from examples.beeai.synthetic_phylogenetic_subtrees.agents.requirements import require_stage_tool_before_final_answer
from examples.commons.synthetic_phylogenetic_subtrees.tool_profiles import STAGE_TOOLS


def create_subtree_agent(mcp_tools: List[MCPTool], llm=None) -> BaseAgent:
    if not llm:
        llm = create_llm()

    return RequirementAgent(
        llm=llm,
        tools=mcp_tools,
        requirements=[require_stage_tool_before_final_answer(STAGE_TOOLS["subtree_analysis"])],
        final_answer_as_tool=False,
        name="subtree_agent",
        role="phylogenetic pattern analyst",
        instructions=(
            "Identify frequent subtrees only. This is the final workflow stage. "
            "If provenance_agent is available, consult it before choosing among subtree analysis tools. "
            "Use exactly one subtree analysis tool unless it fails with an execution error; then try another subtree analysis tool. "
            "If a tool succeeds, stop immediately. "
            "Final response must be exactly one line copied from the successful tool result and must contain path= followed by the actual absolute path. "
            "Never return placeholders such as path=... or describe next actions. "
            "Never discuss validation, alignment, tree construction, or missing upstream tools."
        ),
    )
