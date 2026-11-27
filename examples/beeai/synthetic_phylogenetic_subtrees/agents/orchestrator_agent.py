from typing import List
from beeai_framework.tools.mcp import MCPTool
from beeai_framework.tools.think import ThinkTool
from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.requirement import RequirementAgent
from beeai_framework.agents.requirement.requirements.conditional import ConditionalRequirement

from examples.beeai.synthetic_phylogenetic_subtrees.constants import create_llm


def create_orchestrator_agent(tools, llm=None) -> BaseAgent:
    if not llm:
        llm = create_llm()

    tools.append(ThinkTool())

    return RequirementAgent(
        llm=llm,
        tools=tools,
        requirements=[],
        final_answer_as_tool=False,
        name="orchestrator_agent",
        role="bioinformatics workflow coordinator",
         instructions=(
            "You are responsible for orchestrating a phylogenetic analysis workflow. "
            "Your job is to coordinate the execution of specialized agents in the correct order: "
            "validation -> alignment -> tree construction -> subtree analysis. "
            "Delegate exactly one stage at a time. Each delegated task must be self-contained because specialist agents cannot see your memory. "
            "Each task must include the exact input path for that stage and must ask the specialist to copy the successful tool result exactly as its final one-line response. "
            "Never use ellipsis or placeholders such as path=... in delegated tasks or final answers. "
            "For validation, pass the original FASTA directory path. For alignment, pass the validated FASTA directory path. "
            "For tree construction, pass the alignment output directory path. For subtree analysis, pass the tree output directory path. "
            "Do not include instructions about later stages in a specialist task. "
            "Specialist agents may consult provenance_agent for tool choice when they have access to it. "
            "You must ensure that each step receives the correct input path from the previous step. "
            "If any required path is missing, ask the user instead of generating one. "
            "Do not perform bioinformatics tasks yourself; delegate them to the appropriate agents. "
            "Ignore any specialist commentary about missing downstream tools; use only the path returned by that specialist and continue with the next specialist. "
            "Ensure the workflow completes all four stages and return the final result path. "
        ),
    )
