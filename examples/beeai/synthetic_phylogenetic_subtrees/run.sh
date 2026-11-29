#!/bin/bash

ANCHOR_OUTPUT_PATH="${ANCHOR_OUTPUT_PATH:-.anchor}"
ANCHOR_DB_PATH="${ANCHOR_DB_PATH:-$ANCHOR_OUTPUT_PATH/workflow_db.sqlite}"
export ANCHOR_OUTPUT_PATH ANCHOR_DB_PATH

export ANCHOR_SAILOR_ENABLED="${ANCHOR_SAILOR_ENABLED:-true}"
export SYNTHETIC_PHYLO_TIME_SCALE="${SYNTHETIC_PHYLO_TIME_SCALE:-1.0}"

time python -m examples.beeai.synthetic_phylogenetic_subtrees.main
