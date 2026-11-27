import os
import sys
import asyncio
from pathlib import Path
from dotenv import load_dotenv
from mcp import StdioServerParameters, stdio_client

# Keep this example runnable directly from a checkout, even when uv uses an
# active virtualenv where the editable package has not been installed yet.
REPO_ROOT = Path(__file__).resolve().parents[3]
SRC_PATH = REPO_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))

from beeai_framework.middleware.trajectory import GlobalTrajectoryMiddleware
from beeai_framework.tools import Tool
from beeai_framework.tools.mcp import MCPTool

from examples.beeai.phylogenetic_subtrees.agents.msa_agent import create_msa_agent
from examples.beeai.phylogenetic_subtrees.agents.orchestrator_agent import create_orchestrator_agent
from examples.beeai.phylogenetic_subtrees.agents.subtree_agent import create_subtree_agent
from examples.beeai.phylogenetic_subtrees.agents.tree_agent import create_tree_agent
from examples.beeai.phylogenetic_subtrees.agents.validation_agent import create_validation_agent
from examples.beeai.synthetic_phylogenetic_subtrees.isolated_handoff import IsolatedHandoffTool
from anchor.telemetry.collector import InMemorySpanCollector
from anchor.observability.beeai import setup_observability


load_dotenv()


SERVER_PARAMS = StdioServerParameters(
    command=sys.executable, args=["-m", "examples.commons.complex_phylogenetic_subtree.mcp.server"]
)


SPAN_COLLECTOR = InMemorySpanCollector()
setup_observability(span_collector=SPAN_COLLECTOR)


def tool_specs(tools):
    return {
        t.name: {
            "name": t.name,
            "description": t.description,
            "input_schema": t.input_schema
        }
        for t in tools
    }

async def main():
    client = stdio_client(SERVER_PARAMS)
    mcp_tools = await MCPTool.from_client(client)
    validation_agent = create_validation_agent(
        [t for t in mcp_tools if t.name in {"sequence_validator", "invalid_sequence_corrector"}]
    )
    msa_agent = create_msa_agent(
        [t for t in mcp_tools if t.name in {"mafft_sequence_alignment", "muscle_sequence_alignment", "clustalw_sequence_alignment"}]
    )
    tree_agent = create_tree_agent(
        [t for t in mcp_tools if t.name in {"fasttree_constructor", "iqtree_constructor", "raxml_constructor"}]
    )
    subtree_agent = create_subtree_agent(
        [t for t in mcp_tools if t.name in {"dendropy_identify_frequent_subtrees", "ete_identify_frequent_subtrees", "treepattern_identify_frequent_subtrees"}]
    )

    tools = [
        IsolatedHandoffTool(
            validation_agent,
            name="validation_agent",
            description="Validate the input FASTA directory and return only path=<validated directory>.",
        ),
        IsolatedHandoffTool(
            msa_agent,
            name="msa_agent",
            description="Align the validated FASTA directory and return only path=<alignment directory>.",
        ),
        IsolatedHandoffTool(
            tree_agent,
            name="tree_agent",
            description="Build trees from the alignment directory and return only path=<tree directory>.",
        ),
        IsolatedHandoffTool(
            subtree_agent,
            name="subtree_agent",
            description="Mine subtrees from the tree directory and return only path=<result path>.",
        ),
    ]
    orchestrator_agent = create_orchestrator_agent(tools)


    example_dir = Path(__file__).resolve().parent
    input_path = os.getenv("INPUT_PATH") or str(
        example_dir.parents[2]
        / "examples"
        / "commons"
        / "phylogenetic_subtrees"
        / "data"
        / "input"
        / "testset"
    )
    included_list = [
        Tool, 
        # BaseAgent, 
        # Requirement, 
        # ChatModel
    ]

    response = await orchestrator_agent.run(
        (
            "You are the workflow coordinator. Coordinate exactly four handoffs in this order: "
            "validation_agent, msa_agent, tree_agent, subtree_agent. Delegate one stage at a time, "
            "pass each returned path to the next stage, and do not perform bioinformatics yourself. "
            "If validation returns {\"result\": true}, reuse the original input directory and continue. "
            f"Find the phylogenetic subtrees in the FASTA files available in the '{input_path}'. "
            "After subtree_agent succeeds, return only its result path."
        )  
    ).middleware(GlobalTrajectoryMiddleware(included=included_list))

    print('\n\n ----> Final Response')
    print(response.last_message.text)

if __name__ == "__main__":
    asyncio.run(main())
