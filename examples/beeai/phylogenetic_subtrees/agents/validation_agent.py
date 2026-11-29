from typing import List
from beeai_framework.tools.mcp import MCPTool
from beeai_framework.tools.think import ThinkTool
from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.lite import LiteAgent

from examples.beeai.phylogenetic_subtrees.constants import LLM

    
def create_validation_agent(mcp_tools: List[MCPTool], llm=None) -> BaseAgent:
    if not llm:
        llm = LLM

    mcp_tools.append(ThinkTool(extra_instructions="Call once before selecting the validation tool."))

    return LiteAgent(
        llm=llm,
        tools=mcp_tools,
        name="validation_agent",
        description=(
            "You are a bioinformatics data validator. "
            "If provenance_agent is available, consult it once before choosing a validation tool. "
            "Pass exactly: sequence_validator, invalid_sequence_corrector. "
            "Validate the supplied protein FASTA directory. Call sequence_validator first. "
            "If it returns false, call invalid_sequence_corrector. Use only supplied or returned paths. "
            "After success, respond with exactly one short line: path=<absolute validated directory>."
        ),
    )
