# AQ-Health ETL case study

This directory contains the executable implementation of the AQ-Health ETL
case study.  The original notebook is not imported at runtime and is not part
of the application workflow.

There are two different workflows in this README:

1. **Direct use-case execution** runs one BeeAI workflow so that its artifacts
   and provenance can be inspected.
2. **Experiment execution** repeats fixed and agentic conditions and records
   timing, validation, telemetry, and provenance measurements.

## Start after cloning

From the repository root, install the dependencies and configure the model:

```bash
cp .env.example .env
uv sync --extra beeai --extra aq-health
```

Set `GROQ_API_KEY` in `.env` for the agentic workflow. The fixed `naive` and
`reference` controls do not call a language model. Never commit a real API key.

## Prepare the data

```bash
PYTHONPATH=src uv run --extra aq-health python -m examples.commons.aq_health_etl.prepare_data
```

By default, the generator creates 120 days. To choose another size, use
`--days` and, preferably, a separate directory for each case:

```bash
PYTHONPATH=src uv run --extra aq-health \
  python -m examples.commons.aq_health_etl.prepare_data \
  --root .anchor/experiments/aq_health_etl/case-3650 \
  --days 3650 \
  --seed 7
```

The `--seed` option is also optional and makes the dataset reproducible.

This creates public inputs under `data/input/` and evaluation-only truth under
`data/ground_truth_private/`.  The truth directory must not be exposed to the
MCP server or to agents.

## Optional: inspect the catalog

```bash
PYTHONPATH=src uv run --extra aq-health python -m examples.commons.aq_health_etl.runner \
  --root examples/commons/aq_health_etl/data --plan reference --run-id reference
```

The runner writes `metadata/catalog.json`, `metadata/tool_schemas.json`, and a
run summary under `runs/<run-id>/`.

This is a deterministic catalog check, not the agentic workflow and not the
paper experiment matrix. It can be skipped in a normal setup.

## Run the MCP server standalone (optional)

```bash
PYTHONPATH=src uv run --extra aq-health \
  python -m examples.commons.aq_health_etl.mcp.server
```

Each implementation is exposed as an MCP tool named
`<activity>__<implementation>`.  Tool outputs are persisted as artifact
references under `runs/<run-id>/artifacts/`; large tables are not passed through
agent messages. Detailed per-tool diagnostics are persisted separately under
`runs/<run-id>/diagnostics/`, while execution metadata (implementation, hashes,
parameters, and elapsed time) is stored under `runs/<run-id>/metadata/`. Neither
is included in the agent-facing response; the response contains only artifact
references.

This standalone command is only for inspecting or testing the MCP server with
an MCP client. It is not required for the BeeAI workflow. The BeeAI entrypoint
starts this server itself as a child process over STDIO and manages its
lifetime automatically.

The BeeAI agents and orchestrator are intentionally kept separate from the
pipeline catalog.  They can use the MCP server for adaptive execution, while
the fixed naive and reference plans remain available as experimental controls.

## Flow A: run one use case directly

The notebook is design/evaluation material only.  The executable workflow uses
the extracted Python catalog, generated input files, and the MCP adapter:

```bash
PYTHONPATH=src uv run --extra beeai --extra aq-health \
  python -m examples.beeai.aq_health_etl --run-id aq-agent-01
```

This starts five serial specialists below one orchestrator (ingestion,
integration, cleaning, analytics, and delivery).  The orchestrator delegates
compact artifact-reference envelopes; the specialists select concrete
implementations from their role-specific MCP tools.  Anchor's normal BeeAI
OpenTelemetry instrumentation captures the workflow in the configured SQLite
database (`ANCHOR_DB_PATH`, when set).

The same agentic workflow without provenance capture is available for the
control condition:

```bash
PYTHONPATH=src uv run --extra beeai --extra aq-health \
  python -m examples.beeai.aq_health_etl --run-id aq-agent-no-anchor-01 --without-anchor
```

The MCP server is instrumented once with Anchor's FastMCP adapter and the
BeeAI client uses the matching Anchor MCP tool wrapper.  This keeps the
activity implementations unchanged while recording CPU, memory, and elapsed
time from the process that executes each activity.  The server-side snapshot
is stored on the existing task span; no second task or extra agent-facing
payload is created.

The `--without-anchor` control uses BeeAI's original `MCPTool` and starts the
server with `AQ_ANCHOR_ENABLED=false`, so neither side installs the Anchor MCP
adapter.  The instrumented condition sets `AQ_ANCHOR_ENABLED=true` internally.
When starting the server manually, set this variable to `true` only when
Anchor capture is desired.

For execution on a managed node or in the cloud, set the runtime placement variables in the
environment inherited by the MCP server. The supported variables and aliases
are documented in the repository `.env.example` and the main README. At
minimum, set `POD_NAME`, `NODE_NAME`, `CLUSTER_NAME`, `POD_NAMESPACE`,
`CLOUD_PROVIDER`, and `CLOUD_REGION` when those values are not injected by the
platform.

The coordinator calls BeeAI's `ThinkTool` once before its first delegation;
specialists do not receive it so that their tool-selection context stays small.
Each handoff also checks the specialist's required artifact contract internally.
An incomplete handoff is marked as an error on the existing delegation span and
is retried once by the coordinator before the workflow is considered failed.

## Validate a direct run

After an agentic run, compare its outputs with the evaluation-only ground truth
using the local validator:

```bash
PYTHONPATH=src .venv/bin/python -m examples.commons.aq_health_etl.validate_run \
  --run-id test-agent-anchor-paid-02
```

The report includes effect and exposure metrics, quality-gate status, the final
warehouse location, and the persisted artifact keys. The validator is for local
evaluation only; `ground_truth_private/` is never exposed to the MCP server or
to agents.

## Flow B: run the experiment script

This is separate from the direct workflow command above. The experiment
runner launches the BeeAI entrypoint once per attempt, executes conditions
serially, and records every attempt, including failed or incomplete attempts.

The experiment runner keeps every attempt in a separate condition directory.
It records wall-clock time, task metadata timing, validation metrics, logs, and
the Anchor SQLite entity counts when provenance capture is enabled. Agentic
conditions continue until the requested number of valid artifact-producing
runs is reached; failed or incomplete attempts remain in `attempts.jsonl`.

The available conditions are `naive`, `reference`, `agentic-no-anchor`, and
`agentic-anchor`. `--valid-target` applies to agentic conditions, while
`--control-repetitions` applies to the fixed controls.

```bash
PYTHONPATH=src uv run --extra beeai --extra aq-health \
  python -m examples.commons.aq_health_etl.experiments.run_experiment \
  --experiment-id aq-health-desktop-01 \
  --condition agentic-anchor \
  --valid-target 30
```

The synthetic case size can be selected when the case directory is generated.
For example, `--days 365` creates one year of hourly source data and
`--days 3650` creates approximately ten years. Use a new `--case-root` for
each size so that an existing case is never silently reused:

```bash
PYTHONPATH=src uv run --extra beeai --extra aq-health \
  python -m examples.commons.aq_health_etl.experiments.run_experiment \
  --experiment-id aq-health-desktop-3650 \
  --case-root .anchor/experiments/aq_health_etl/case-3650 \
  --days 3650 \
  --condition agentic-anchor \
  --valid-target 1
```

The runner prints an ISO-8601 UTC timestamp when each attempt starts and
finishes, together with its condition, attempt number, and `run_id`. Detailed
child-process output remains in that attempt's stdout and stderr log files.
Each attempt has a 900-second wall-clock timeout by default. A timed-out
attempt is terminated, recorded as invalid with `timed_out=true`, and the
runner proceeds to the next attempt. Change the limit with
`--attempt-timeout-seconds`.

After validation, the runner removes each run's bulky `artifacts/` and
`diagnostics/` directories by default. It keeps `experiment_record.json`,
metadata, logs, the warehouse, and the Anchor SQLite database. Use
`--keep-artifacts` when you need to revalidate or inspect the full tool
outputs.

To run the complete matrix:

```bash
PYTHONPATH=src uv run --extra aq-health \
  python -m examples.commons.aq_health_etl.experiments.run_experiment \
  --experiment-id aq-health-desktop-01 \
  --condition all --valid-target 30 --control-repetitions 30
```

Use `--resume` to continue an interrupted condition. The runner reads the
existing `attempts.jsonl`, recovers completed `experiment_record.json` files,
and marks orphaned run directories as failed before continuing with the next
attempt number. It also rewrites the condition summaries. The output layout is
`.anchor/experiments/aq_health_etl/<experiment-id>/<condition>/`, with
`attempts.jsonl`, `summary.json`, per-attempt logs and run metadata. The
Anchor condition additionally writes `provenance.sqlite`; the no-Anchor and
fixed-plan controls do not create a provenance database. Per-tool artifacts
and diagnostics are retained only when `--keep-artifacts` is used.

## Analyze a copied experiment

After copying one experiment directory to the local machine,
generate compact tables and a Markdown report with:

```bash
PYTHONPATH=src uv run --extra aq-health \
  python -m examples.commons.aq_health_etl.experiments.analyze_experiment \
  --experiment-root /path/to/aq-health-desktop-01
```

The analyzer writes `analysis/condition_summary.csv`, `analysis/attempts.csv`,
`analysis/condition_summary.json`, and `analysis/report.md`. It summarizes
workflow time, task time, output quality, provenance entity counts, task CPU and
memory telemetry, and runtime placement when an Anchor SQLite database is
present. The difference between total workflow time and task time is reported
as an orchestration/capture proxy, not as a pure collector measurement.
