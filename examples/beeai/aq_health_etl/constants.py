from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from anchor.llm import create_resilient_llm


REPO_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(REPO_ROOT / ".env")

DEFAULT_LLM = "groq:openai/gpt-oss-120b"
LLM = create_resilient_llm(os.getenv("ANCHOR_LLM") or DEFAULT_LLM)

CASE_ROOT = Path(
    os.getenv(
        "AQ_ETL_CASE_ROOT",
        str(REPO_ROOT / "examples" / "commons" / "aq_health_etl" / "data"),
    )
)
INPUT_ROOT = CASE_ROOT / "input"
RUNS_ROOT = CASE_ROOT / "runs"

ROLE_ACTIVITIES = {
    "ingestion_agent": (
        "extract_vendor_a",
        "extract_vendor_b",
        "extract_reference",
        "harmonize_schema",
        "normalize_units",
        "normalize_timestamps",
    ),
    "integration_agent": (
        "resolve_stations",
        "assign_districts",
        "integrate_weather",
        "integrate_health",
    ),
    "cleaning_agent": (
        "deduplicate",
        "detect_outliers",
        "resample_and_impute",
    ),
    "analytics_agent": (
        "aggregate_daily_district",
        "compute_aqi",
        "build_analysis_table",
        "estimate_effect",
    ),
    "delivery_agent": ("quality_gate", "load_outputs"),
}

