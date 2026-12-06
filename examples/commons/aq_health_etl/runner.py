"""Deterministic runners used to prepare and validate the AQ-Health case study.

The fixed plans are controls for evaluation.  The agentic runner will make the
same activity calls step by step through the MCP adapter.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .catalog import catalog_spec, tool_specs
from .data import generate_case
from .executor import Executor, evaluate


NAIVE_PLAN: dict[str, Any] = {}

REFERENCE_PLAN: dict[str, Any] = {
    "extract_vendor_a": "pandas_csv",
    "extract_vendor_b": "json_normalize",
    "extract_reference": "pandas_readers",
    "harmonize_schema": "curated_mapping",
    "normalize_units": "changelog_aware",
    "normalize_timestamps": "metadata_timezone",
    "resolve_stations": "name_and_geo_match",
    "assign_districts": "point_in_polygon",
    "deduplicate": "time_window",
    "detect_outliers": "spatial_consensus",
    "resample_and_impute": "linear_interpolation",
    "aggregate_daily_district": "station_balanced_mean",
    "compute_aqi": "br_conama_491",
    "integrate_weather": "inverse_distance_weighting",
    "integrate_health": {"impl": "fuzzy_name_join", "params": {"min_score": 0.7}},
    "build_analysis_table": "pandas_calendar_lags",
    "estimate_effect": {"impl": "poisson_glm", "params": {"lag": "auto"}},
    "quality_gate": "rule_based_checks",
    "load_outputs": "parquet_files",
}


def export_catalog(root: Path) -> None:
    metadata = Path(root) / "metadata"
    metadata.mkdir(parents=True, exist_ok=True)
    (metadata / "catalog.json").write_text(
        json.dumps(catalog_spec(), indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    (metadata / "tool_schemas.json").write_text(
        json.dumps(tool_specs(), indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )


def run_plan(
    root: Path,
    plan: dict[str, Any],
    run_id: str,
    runs_root: Path | None = None,
) -> dict[str, Any]:
    root = Path(root)
    run_root = Path(runs_root or root / "runs") / run_id
    run_root.mkdir(parents=True, exist_ok=True)
    chosen = dict(plan)
    chosen["load_outputs"] = {
        "impl": chosen.get("load_outputs", "parquet_files")
        if isinstance(chosen.get("load_outputs", "parquet_files"), str)
        else chosen["load_outputs"]["impl"],
        "params": {"target_dir": str(run_root / "warehouse")},
    }
    executor = Executor(root / "input")
    result = executor.run(chosen, verbose=True)
    metrics = evaluate(result, root / "ground_truth_private")
    payload = {
        "run_id": run_id,
        "seconds": result.seconds,
        "metrics": metrics,
        "trace": result.trace,
        "diagnostics": result.diagnostics,
    }
    (run_root / "summary.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    result.trace_table().to_csv(run_root / "trace.csv", index=False)
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent / "data")
    parser.add_argument("--plan", choices=["naive", "reference"], default="reference")
    parser.add_argument("--run-id", default="local")
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=None,
        help="Directory where this execution's run artifacts are stored.",
    )
    parser.add_argument("--generate", action="store_true", help="Regenerate public inputs and private truth.")
    args = parser.parse_args()
    if args.generate or not (args.root / "input").exists():
        print(generate_case(args.root))
    export_catalog(args.root)
    plan = NAIVE_PLAN if args.plan == "naive" else REFERENCE_PLAN
    print(
        json.dumps(
            run_plan(args.root, plan, args.run_id, runs_root=args.runs_root),
            indent=2,
            ensure_ascii=False,
            default=str,
        )
    )


if __name__ == "__main__":
    main()
