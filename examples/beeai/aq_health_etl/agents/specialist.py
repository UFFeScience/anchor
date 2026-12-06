from __future__ import annotations

from collections.abc import Sequence

from beeai_framework.agents.base import BaseAgent
from beeai_framework.agents.lite import LiteAgent
from beeai_framework.tools import AnyTool

from examples.beeai.aq_health_etl.constants import LLM, ROLE_ACTIVITIES


ROLE_GUIDANCE = {
    "ingestion_agent": (
        "Execute the six ingestion activities in this order: extract_vendor_a, "
        "extract_vendor_b, extract_reference, harmonize_schema, normalize_units, "
        "normalize_timestamps. The first three use source_dir and no prior artifact "
        "references; subsequent calls use the artifact paths returned by earlier calls."
    ),
    "integration_agent": (
        "Execute resolve_stations and assign_districts first (in either order when their "
        "inputs are available), then integrate_weather and integrate_health. Preserve every "
        "artifact reference in the returned envelope."
    ),
    "cleaning_agent": (
        "Execute deduplicate, detect_outliers, and resample_and_impute in that order. "
        "Use the artifact returned by the previous activity as the next input."
    ),
    "analytics_agent": (
        "Execute aggregate_daily_district and compute_aqi after hourly_station and "
        "station_districts are available; then build_analysis_table and estimate_effect. "
        "Preserve the analysis and bulletin artifacts."
    ),
    "delivery_agent": (
        "Execute quality_gate before load_outputs. Select exactly one quality_gate "
        "implementation, then call load_outputs exactly once. load_outputs must receive all "
        "required artifacts and should use parquet_files unless the task explicitly requests "
        "another implementation. The server assigns the run-specific output directory."
    ),
}


def create_specialist_agent(
    role: str,
    tools: Sequence[AnyTool],
    *,
    llm=None,
) -> BaseAgent:
    activities = ", ".join(ROLE_ACTIVITIES[role])
    description = f"""
You are the {role.replace('_', ' ')} for the AQ-Health ETL workflow.
You have no hidden system prompt: this description is an explicit contract.
You are responsible only for these activities: {activities}.
Use only the MCP tools supplied to you for this role. Never invent tool names.
{ROLE_GUIDANCE[role]}

For every implementation call:
* use the exact name of one of the supplied MCP tools;
* select exactly one implementation for each activity; never call a second implementation
  of an activity after one implementation has succeeded;
* compare each implementation's selection guidance and assumptions with the actual input
  data; do not always choose the first, cheapest, or most familiar option;
* when the task requests recovery for missing activities, execute only those pending
  activities and reuse the existing artifact envelope;
* pass the shared run_id from the task envelope;
* pass source_dir only to extraction tools;
* pass an `artifacts` object mapping canonical input names to the exact artifact paths
  returned by earlier tools;
* pass implementation parameters in `params` (do not invent parameters).

The MCP server stores tables as local artifact references. Never copy table contents into
your response. After the final implementation call, return only a short plain-text
confirmation such as `DONE`; never return JSON or call/invent a tool named `json`.
If a tool fails, report only the failed tool and a short error message rather than
fabricating a path.
""".strip()
    return LiteAgent(
        llm=llm or LLM,
        tools=list(tools),
        name=role,
        description=description,
    )


def create_ingestion_agent(tools, llm=None):
    return create_specialist_agent("ingestion_agent", tools, llm=llm)


def create_integration_agent(tools, llm=None):
    return create_specialist_agent("integration_agent", tools, llm=llm)


def create_cleaning_agent(tools, llm=None):
    return create_specialist_agent("cleaning_agent", tools, llm=llm)


def create_analytics_agent(tools, llm=None):
    return create_specialist_agent("analytics_agent", tools, llm=llm)


def create_delivery_agent(tools, llm=None):
    return create_specialist_agent("delivery_agent", tools, llm=llm)

