# BeeAI Phylogenetic Subtrees Example

This example is a bioinformatics case study for Anchor.

It uses BeeAI agents and MCP tools to run a phylogenetic workflow:

1. Validate protein FASTA files.
2. Correct invalid or duplicated sequences.
3. Run multiple sequence alignment with MAFFT.
4. Build phylogenetic trees with Biopython.
5. Identify frequent subtrees.

Anchor instruments the BeeAI execution and persists provenance data to
`.anchor/workflow_db.sqlite` (or the path selected by `ANCHOR_DB_PATH`).
The case study uses the multi-tool MCP server and writes its generated
alignment/tree artifacts under `examples/commons/complex_phylogenetic_subtree/data/output/`.
The MCP client/server adapters are installed once at workflow/server startup,
so the bioinformatics tool functions require no Anchor-specific changes.  The
server process reports task-local CPU, memory, and elapsed-time measurements
back to the existing BeeAI tool span.

## Run

From the repository root:

```bash
uv sync --extra beeai
brew install mafft
cp .env.example .env
uv run python -m examples.beeai.phylogenetic_subtrees.main
```

The workflow uses Groq by default (`GROQ_API_KEY` and `ANCHOR_LLM`). Set
`ANCHOR_SAILOR_ENABLED=true` after provenance exists if specialists should consult
Sailor before choosing among equivalent tools. Leave it false for a baseline run.

When running the MCP server in a cluster or cloud, pass placement metadata
(`POD_NAME`, `NODE_NAME`, `CLUSTER_NAME`, `POD_NAMESPACE`, `CLOUD_PROVIDER`,
and `CLOUD_REGION`) in its environment. Anchor records these values together
with task-local CPU, memory, elapsed time, and process ID.
