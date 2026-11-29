from typing import List
from beeai_framework.tools.mcp import MCPTool
from beeai_framework.tools.think import ThinkTool
from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.lite import LiteAgent

from examples.beeai.phylogenetic_subtrees.constants import LLM


def create_msa_agent(mcp_tools: List[MCPTool], llm=None) -> BaseAgent:
    if not llm:
        llm = LLM
    
    mcp_tools.append(ThinkTool(extra_instructions="Call once before selecting the alignment tool."))

    return LiteAgent(
        llm=llm,
        tools=mcp_tools,
        name="msa_agent",
        description=(
            "You are a multiple sequence alignment specialist. "
            "If provenance_agent is available, consult it once before choosing a tool. "
            "Pass exactly: mafft_sequence_alignment, muscle_sequence_alignment, clustalw_sequence_alignment. "
            "The alignment tools take an empty JSON object {}; never invent input_dir or output_dir arguments. "
            "Run MSA on the supplied validated FASTA directory. Call mafft_sequence_alignment first; "
            "if it fails, call muscle_sequence_alignment or clustalw_sequence_alignment. "
            "try another only if the first fails. After success, respond exactly: path=<absolute alignment path>."
        ),
    )
