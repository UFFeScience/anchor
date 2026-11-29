from typing import List
from beeai_framework.tools.mcp import MCPTool
from beeai_framework.tools.think import ThinkTool
from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.lite import LiteAgent

from examples.beeai.phylogenetic_subtrees.constants import LLM


def create_subtree_agent(mcp_tools: List[MCPTool], llm=None) -> BaseAgent:
    if not llm:
        llm = LLM

    mcp_tools.append(ThinkTool(extra_instructions="Call once before selecting the subtree analysis tool."))

    return LiteAgent(
        llm=llm,
        tools=mcp_tools,
        name="subtree_agent",
        description=(
            "You are a phylogenetic pattern analyst. "
            "If provenance_agent is available, consult it once before choosing a tool. "
            "Pass exactly: dendropy_identify_frequent_subtrees, ete_identify_frequent_subtrees, treepattern_identify_frequent_subtrees. "
            "The subtree tools take an empty JSON object {}; never invent path arguments. "
            "Analyze the supplied tree directory and extract frequent subtrees. Call dendropy_identify_frequent_subtrees first; "
            "if it fails, call ete_identify_frequent_subtrees or treepattern_identify_frequent_subtrees. "
            "try another only if it fails. After success, respond exactly: path=<absolute result path>."
        ),
    )
