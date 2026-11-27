from typing import List
from beeai_framework.tools.mcp import MCPTool
from beeai_framework.tools.think import ThinkTool
from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.requirement import RequirementAgent
from beeai_framework.agents.requirement.requirements.conditional import ConditionalRequirement

from examples.beeai.synthetic_phylogenetic_subtrees.constants import create_llm
from examples.beeai.synthetic_phylogenetic_subtrees.agents.requirements import require_stage_tool_before_final_answer
from examples.commons.synthetic_phylogenetic_subtrees.tool_profiles import STAGE_TOOLS

    
def create_validation_agent(mcp_tools: List[MCPTool], llm=None) -> BaseAgent:
    if not llm:
        llm = create_llm()

    return RequirementAgent(
        llm=llm,
        tools=mcp_tools,
        requirements=[require_stage_tool_before_final_answer(STAGE_TOOLS["validation"])],
        final_answer_as_tool=False,
        name="validation_agent",
        role="bioinformatics data validator",
        instructions=(
            "Validate or prepare protein FASTA files only. Do not coordinate later workflow stages. "
            "If provenance_agent is available, consult it before choosing among validation tools. "
            "Use exactly one validation tool unless it fails with an execution error; then try another validation tool. "
            "If a tool succeeds, stop immediately. "
            "Final response must be exactly one line copied from the successful tool result and must contain path= followed by the actual absolute path. "
            "Never return placeholders such as path=... or describe next actions. "
            "Never discuss alignment, tree construction, subtree analysis, next steps, or missing downstream tools."
        ),
    )
