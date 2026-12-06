"""Validate one AQ-Health ETL run against the local evaluation truth.

This is an evaluation helper, not an agent tool. It loads the compact pickle
artifacts written by the MCP server, computes the same metrics used by the
deterministic runner, and inspects the final warehouse manifest.
"""

from __future__ import annotations

import argparse
import json
import pickle
from pathlib import Path
from typing import Any

from .executor import RunResult, evaluate


REQUIRED_ARTIFACTS = {
    "district_daily",
    "aqi_daily",
    "analysis_table",
    "effect_estimate",
    "quality_report",
    "warehouse_manifest",
}


def _load_artifacts(run_root: Path, quality_implementation: str) -> dict[str, Any]:
    artifact_root = run_root / "artifacts"
    if not artifact_root.exists():
        raise FileNotFoundError(f"Artifact directory not found: {artifact_root}")

    artifacts: dict[str, Any] = {}
    quality_match = f"quality_gate__{quality_implementation}"
    quality_dirs = sorted(
        path for path in artifact_root.glob("quality_gate__*")
        if list(path.glob("quality_report.pkl"))
    )
    if not (artifact_root / quality_match / "quality_report.pkl").exists() and len(quality_dirs) == 1:
        quality_match = quality_dirs[0].name
    for path in sorted(artifact_root.glob("*/*.pkl")):
        name = path.stem
        if name == "quality_report" and path.parent.name != quality_match:
            continue
        artifacts[name] = pickle.loads(path.read_bytes())
    return artifacts


def _load_diagnostics(run_root: Path) -> dict[str, Any]:
    diagnostics: dict[str, Any] = {}
    for path in sorted((run_root / "diagnostics").glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        diagnostics[payload["activity"]] = payload.get("diagnostics", {})
    return diagnostics


def _warehouse_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    location = Path(manifest["location"])
    files = sorted(str(path) for path in location.glob("*") if path.is_file()) if location.exists() else []
    return {
        "format": manifest.get("format"),
        "location": str(location),
        "location_exists": location.exists(),
        "files": files,
        "tables": manifest.get("tables", {}),
    }


def validate_run(
    *,
    data_root: Path,
    run_id: str,
    quality_implementation: str = "statistical_checks",
    runs_root: Path | None = None,
) -> dict[str, Any]:
    run_root = Path(runs_root or data_root / "runs") / run_id
    artifacts = _load_artifacts(run_root, quality_implementation)
    missing = sorted(REQUIRED_ARTIFACTS - set(artifacts))
    if missing:
        raise RuntimeError(f"Missing artifacts for {run_id}: {', '.join(missing)}")

    diagnostics = _load_diagnostics(run_root)
    metrics = evaluate(
        RunResult({}, artifacts, [], diagnostics, 0.0),
        data_root / "ground_truth_private",
    )
    manifest = _warehouse_summary(artifacts["warehouse_manifest"])
    return {
        "run_id": run_id,
        "metrics": metrics,
        "warehouse": manifest,
        "artifact_keys": sorted(artifacts),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root",
        type=Path,
        default=Path(__file__).resolve().parent / "data",
        help="AQ-Health data directory containing runs/ and ground_truth_private/.",
    )
    parser.add_argument("--run-id", required=True)
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=None,
        help="Directory containing the requested run, instead of data-root/runs.",
    )
    parser.add_argument(
        "--quality-implementation",
        choices=("rule_based_checks", "statistical_checks"),
        default="statistical_checks",
        help="Which quality report to treat as the final report when both ran.",
    )
    args = parser.parse_args()
    print(json.dumps(validate_run(**vars(args)), indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
