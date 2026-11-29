from typing import List
from beeai_framework.tools.mcp import MCPTool
from beeai_framework.tools.think import ThinkTool
from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.lite import LiteAgent

from examples.beeai.phylogenetic_subtrees.constants import LLM


def create_tree_agent(mcp_tools: List[MCPTool], llm=None) -> BaseAgent:
    if not llm:
        llm = LLM

    mcp_tools.append(ThinkTool(extra_instructions="Call once before selecting the tree constructor."))

    return LiteAgent(
        llm=llm,
        tools=mcp_tools,
        name="tree_agent",
        description=(
            "You are a phylogenetic inference specialist. "
            "If provenance_agent is available, consult it once before choosing a tool. "
            "Pass exactly: fasttree_constructor, iqtree_constructor, raxml_constructor. "
            "The tree constructor tools take an empty JSON object {}; never invent path arguments. "
            "Build phylogenetic trees from the supplied alignment path. Call fasttree_constructor first; "
            "if it fails, call iqtree_constructor or raxml_constructor. "
            "try another only if it fails. After success, respond exactly: path=<absolute tree path>."
        ),
    )
