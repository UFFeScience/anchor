# AQ-Health provenance query pack

This directory contains the five provenance queries used in the paper
evaluation. They are standard read-only SQLite queries over the canonical
Anchor schema.

`manifest.json` describes each query, its parameters, and its supported
scopes. The explorer distinguishes one execution, all executions belonging to
the selected workflow definition, and the complete provenance database. The
common parameters are `:workflow_exec_id` and `:workflow_id`; Q3 also accepts
`:failed_task_exec_id`.

`workflow_metadata.json` provides the optional context shown by the provenance
explorer. It contains a short description of the workflow, highlighted facts,
links, and the query identifiers that should be featured for that workflow.

The queries are:

- `Q1_causal_chain.sql` traces the causal interaction chain for
  `detect_outliers`.
- `Q2_tool_selection.sql` compares declared tool capabilities with observed
  implementation selections.
- `Q3_escalation_alternatives.sql` traverses the supervisor hierarchy for
  failed tasks and lists alternative capabilities.
- `Q4_effect_lineage.sql` traces upstream task executions and attributes that
  contribute to `estimate_effect`.
- `Q5_llm_metrics.sql` reports direct and subordinate-agent token use and
  model-call latency.

All queries are intended to run through a read-only SQLite connection with a
row limit enforced by the caller. Example:

```python
connection.execute("PRAGMA query_only = ON")
connection.execute(
    query_text,
    {"workflow_exec_id": workflow_exec_id, "failed_task_exec_id": None},
)
```

Q2 and Q5 default to all executions of the selected workflow definition,
which is the experiment-level summary used in the paper. Q1 and Q4 default to
one execution, while Q3 defaults to the selected workflow so that failed
attempts can be compared without mixing unrelated workflows. Every query can
explicitly opt into the complete database when that comparison is meaningful.
