"""Run the AQ-Health ETL case study through six LiteAgents and an MCP server."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

from dotenv import load_dotenv
from mcp import StdioServerParameters, stdio_client

from beeai_framework.middleware.trajectory import GlobalTrajectoryMiddleware
from beeai_framework.tools import Tool
from examples.beeai.aq_health_etl.agents.analytics_agent import create_analytics_agent
from examples.beeai.aq_health_etl.agents.cleaning_agent import create_cleaning_agent
from examples.beeai.aq_health_etl.agents.delivery_agent import create_delivery_agent
from examples.beeai.aq_health_etl.agents.ingestion_agent import create_ingestion_agent
from examples.beeai.aq_health_etl.agents.integration_agent import create_integration_agent
from examples.beeai.aq_health_etl.agents.orchestrator_agent import create_orchestrator_agent
from examples.beeai.aq_health_etl.constants import CASE_ROOT
from examples.beeai.aq_health_etl.handoff import IsolatedHandoffTool
from examples.commons.aq_health_etl.data import generate_case


REPO_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(REPO_ROOT / ".env")


def _tool_names(tools, activity_names: set[str]) -> set[str]:
    return {
        tool.name
        for tool in tools
        if tool.name.split("__", 1)[0] in activity_names
    }


def _select_tools(tools, names: set[str]):
    selected = [tool for tool in tools if tool.name in names]
    missing = sorted(names - {tool.name for tool in selected})
    if missing:
        raise RuntimeError(f"MCP server did not expose expected tools: {missing}")
    return selected


def _server_parameters(
    case_root: Path,
    run_id: str,
    *,
    anchor_enabled: bool,
    runs_root: Path | None = None,
) -> StdioServerParameters:
    env = os.environ.copy()
    env["AQ_ETL_CASE_ROOT"] = str(case_root)
    env["AQ_ETL_RUNS_ROOT"] = str(runs_root or case_root / "runs")
    # The run identifier is workflow state, not an LLM-controlled argument.
    # The MCP adapter uses this value even if a model rewrites run_id in a tool
    # call while copying the handoff envelope.
    env["AQ_ETL_RUN_ID"] = run_id
    # The server must disable its FastMCP adapter for the no-Anchor control;
    # otherwise that condition would still pay the instrumentation overhead.
    env["AQ_ANCHOR_ENABLED"] = "true" if anchor_enabled else "false"
    # The server is launched from the repository checkout, so examples and src
    # remain importable even when the editable package was not installed.
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(REPO_ROOT / "src"), str(REPO_ROOT), existing_pythonpath) if value
    )
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "examples.commons.aq_health_etl.mcp.server"],
        cwd=str(REPO_ROOT),
        env=env,
    )


async def run_workflow(
    *,
    case_root: Path = CASE_ROOT,
    run_id: str | None = None,
    anchor_enabled: bool = True,
    runs_root: Path | None = None,
) -> str:
    case_root = Path(case_root)
    runs_root = Path(runs_root or case_root / "runs")
    input_root = case_root / "input"
    if not input_root.exists() or not any(input_root.iterdir()):
        generate_case(case_root)
    run_id = run_id or f"agent-{uuid.uuid4().hex[:8]}"
    output_dir = runs_root / run_id / "warehouse"
    output_dir.mkdir(parents=True, exist_ok=True)

    if anchor_enabled:
        # Import and configure capture only for the instrumented condition.
        # The no-Anchor condition keeps the same agents, MCP server, model and
        # prompts while omitting the OpenTelemetry collector entirely.
        from anchor.observability.beeai import setup_observability
        from anchor.telemetry import SpanCollector

        db_path = os.getenv("ANCHOR_DB_PATH")
        collector = SpanCollector(db_path=db_path) if db_path else SpanCollector()
        setup_observability(span_collector=collector)

    client = stdio_client(
        _server_parameters(
            case_root,
            run_id,
            anchor_enabled=anchor_enabled,
            runs_root=runs_root,
        )
    )
    if anchor_enabled:
        from anchor.adapters.mcp import AnchorMCPTool

        # Propagate the task id to the server-side telemetry adapter.
        mcp_tools = await AnchorMCPTool.from_client(client)
    else:
        # Keep the control condition on BeeAI's unmodified MCP path.
        from beeai_framework.tools.mcp import MCPTool

        mcp_tools = await MCPTool.from_client(client)
    activity_tool_names = {
        tool.name for tool in mcp_tools if "__" in tool.name
    }
    if len(activity_tool_names) != 53:
        raise RuntimeError(f"Expected 53 AQ-Health MCP tools, found {len(activity_tool_names)}")

    ingestion = create_ingestion_agent(
        _select_tools(mcp_tools, _tool_names(mcp_tools, {"extract_vendor_a", "extract_vendor_b", "extract_reference", "harmonize_schema", "normalize_units", "normalize_timestamps"}))
    )
    integration = create_integration_agent(
        _select_tools(mcp_tools, _tool_names(mcp_tools, {"resolve_stations", "assign_districts", "integrate_weather", "integrate_health"}))
    )
    cleaning = create_cleaning_agent(
        _select_tools(mcp_tools, _tool_names(mcp_tools, {"deduplicate", "detect_outliers", "resample_and_impute"}))
    )
    analytics = create_analytics_agent(
        _select_tools(mcp_tools, _tool_names(mcp_tools, {"aggregate_daily_district", "compute_aqi", "build_analysis_table", "estimate_effect"}))
    )
    delivery = create_delivery_agent(
        _select_tools(mcp_tools, _tool_names(mcp_tools, {"quality_gate", "load_outputs"}))
    )

    handoff_state = {
        "run_id": run_id,
        "runs_root": str(runs_root),
        "artifacts": {},
    }
    handoffs = [
        IsolatedHandoffTool(
            ingestion,
            name="ingestion_agent",
            description="Run the six extraction and schema/time normalization activities.",
            state=handoff_state,
        ),
        IsolatedHandoffTool(
            integration,
            name="integration_agent",
            description="Resolve stations, assign districts, and integrate weather and health feeds.",
            state=handoff_state,
        ),
        IsolatedHandoffTool(
            cleaning,
            name="cleaning_agent",
            description="Deduplicate, detect faulty readings, and resample/impute hourly data.",
            state=handoff_state,
        ),
        IsolatedHandoffTool(
            analytics,
            name="analytics_agent",
            description="Aggregate districts, compute AQI, build the analysis table, and estimate effects.",
            state=handoff_state,
        ),
        IsolatedHandoffTool(
            delivery,
            name="delivery_agent",
            description="Run quality checks and persist the final outputs to the requested warehouse.",
            state=handoff_state,
        ),
    ]
    orchestrator = create_orchestrator_agent(handoffs)
    envelope = {
        "source_dir": str(input_root),
        "run_id": run_id,
        "output_dir": str(output_dir),
        "artifacts": {},
    }
    response = await orchestrator.run(
        "Start the AQ-Health ETL workflow with this JSON task envelope. "
        "Use only the handoff tools and preserve every artifact reference:\n"
        + json.dumps(envelope, ensure_ascii=False),
        max_iterations=24,
        max_retries_per_step=1,
    ).middleware(GlobalTrajectoryMiddleware(included=[Tool]))
    print("\n---- AQ-Health ETL final response ----")
    print(response.last_message.text)
    return response.last_message.text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case-root", type=Path, default=CASE_ROOT)
    parser.add_argument("--run-id", default=None)
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=None,
        help="Directory where this execution's run artifacts are stored.",
    )
    parser.add_argument(
        "--without-anchor",
        action="store_true",
        help="Run the same agentic workflow without Anchor/OpenTelemetry capture.",
    )
    args = parser.parse_args()
    asyncio.run(
        run_workflow(
            case_root=args.case_root,
            run_id=args.run_id,
            anchor_enabled=not args.without_anchor,
            runs_root=args.runs_root,
        )
    )


if __name__ == "__main__":
    main()

