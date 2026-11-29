#!/bin/bash

ANCHOR_OUTPUT_PATH="${ANCHOR_OUTPUT_PATH:-.anchor}"
ANCHOR_DB_PATH="${ANCHOR_DB_PATH:-$ANCHOR_OUTPUT_PATH/workflow_db.sqlite}"
export ANCHOR_OUTPUT_PATH ANCHOR_DB_PATH

# Remove previous example output.
rm -rf examples/commons/phylogenetic_subtrees/data/output/align
rm -rf examples/commons/phylogenetic_subtrees/data/output/validated-files
rm -f examples/commons/phylogenetic_subtrees/data/output/frequent-subtrees.json
# The BeeAI case study currently points at the multi-tool MCP server in
# ``complex_phylogenetic_subtree``. Clear that server's generated outputs too,
# otherwise a rerun can accidentally consume artifacts from a previous run.
rm -rf examples/commons/complex_phylogenetic_subtree/data/output/align
rm -rf examples/commons/complex_phylogenetic_subtree/data/output/validated-files
rm -f examples/commons/complex_phylogenetic_subtree/data/output/frequent-subtrees.json
rm -f "$ANCHOR_DB_PATH"

# Run the case study.
time python -m examples.beeai.phylogenetic_subtrees.main
