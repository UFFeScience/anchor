"""Summarize an AQ-Health experiment copied from a cluster.

The input is the experiment directory produced by ``run_experiment.py``.
The analyzer does not need the source dataset or the private ground truth: it
uses the compact attempt records and, when present, the condition's Anchor
SQLite database.  It writes portable CSV, JSON, and Markdown summaries for
local inspection and paper tables.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
import statistics
from collections import Counter
from pathlib import Path
from typing import Any, Iterable


CORE_METRICS = (
    "effect_pct",
    "effect_error_pp",
    "ci_covers_truth",
    "quality_gate_passed",
    "exposure_coverage",
    "station_district_accuracy",
    "admissions_rel_error",
)
PROV_TABLES = (
    "workflows",
    "workflow_executions",
    "participants",
    "capabilities",
    "intentions",
    "interactions",
    "tasks",
    "task_executions",
    "relations",
    "attributes",
    "attribute_values",
    "attribute_relations",
)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _mean(values: Iterable[Any]) -> float | None:
    numbers = [number for value in values if (number := _number(value)) is not None]
    return round(statistics.fmean(numbers), 6) if numbers else None


def _median(values: Iterable[Any]) -> float | None:
    numbers = [number for value in values if (number := _number(value)) is not None]
    return round(statistics.median(numbers), 6) if numbers else None


def _rate(values: Iterable[Any]) -> float | None:
    values = list(values)
    return round(sum(value is True for value in values) / len(values), 6) if values else None


def _read_records(condition_root: Path) -> list[dict[str, Any]]:
    path = condition_root / "attempts.jsonl"
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def _enrich_control_durations(condition_root: Path, records: list[dict[str, Any]]) -> None:
    """Backfill control executor time for records created by older runners."""
    for record in records:
        if record.get("pipeline_seconds") is not None:
            continue
        run_id = record.get("run_id")
        if not run_id:
            continue
        run_dir = condition_root / "runs" / str(run_id)
        # Current experiment runs write experiment_record.json. Keep the
        # summary.json fallback for records produced by the deterministic
        # runner before the experiment wrapper was introduced.
        for path in (run_dir / "experiment_record.json", run_dir / "summary.json"):
            if not path.exists():
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            seconds = payload.get("pipeline_seconds", payload.get("seconds"))
            if seconds is not None:
                record["pipeline_seconds"] = seconds
                break


def _provenance_summary(db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return {
            "db_present": False,
            "db_size_bytes": None,
            "counts": {},
            "task_telemetry": {},
            "runtime": {},
        }
    counts: dict[str, int] = {}
    task_cpu: list[float] = []
    task_wall: list[float] = []
    memory_peak: list[float] = []
    think_rows = 0
    runtime_hosts: set[str] = set()
    runtime_os: set[str] = set()
    runtime_arch: set[str] = set()
    runtime_modes: set[str] = set()
    telemetry_rows = 0
    with sqlite3.connect(db_path) as connection:
        for table in PROV_TABLES:
            counts[table] = int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        rows = connection.execute(
            "SELECT te.telemetry_json, te.runtime_environment_json, t.name "
            "FROM task_executions AS te JOIN tasks AS t ON t.task_id = te.task_id"
        ).fetchall()
    total_rows = len(rows)
    for telemetry_json, runtime_json, task_name in rows:
        if str(task_name).startswith("run_think"):
            think_rows += 1
            continue
        if telemetry_json:
            try:
                telemetry = json.loads(telemetry_json)
            except json.JSONDecodeError:
                telemetry = {}
            telemetry_rows += 1
            extra_metrics = telemetry.get("extra_metrics", {})
            for target, key, fallback in (
                (task_cpu, "cpu_time_ms", None),
                (task_wall, "wall_time_ms", extra_metrics.get("wall_time_ms")),
                (memory_peak, "memory_peak_mb", None),
            ):
                number = _number(telemetry.get(key))
                if number is None:
                    number = _number(fallback)
                if number is not None:
                    target.append(number)
        if runtime_json:
            try:
                runtime = json.loads(runtime_json)
            except json.JSONDecodeError:
                runtime = {}
            for target, key in (
                (runtime_hosts, "host_name"),
                (runtime_os, "os_type"),
                (runtime_arch, "architecture"),
                (runtime_modes, "execution_mode"),
            ):
                if runtime.get(key):
                    target.add(str(runtime[key]))
    return {
        "db_present": True,
        "db_size_bytes": db_path.stat().st_size,
        "counts": counts,
        "task_telemetry": {
            "rows": total_rows,
            "think_rows": think_rows,
            "activity_rows": telemetry_rows,
            "cpu_time_ms_sum": round(sum(task_cpu), 6),
            "wall_time_ms_sum": round(sum(task_wall), 6),
            "memory_peak_mb_max": round(max(memory_peak), 6) if memory_peak else None,
            "memory_peak_mb_mean": _mean(memory_peak),
        },
        "runtime": {
            "hosts": sorted(runtime_hosts),
            "os_types": sorted(runtime_os),
            "architectures": sorted(runtime_arch),
            "execution_modes": sorted(runtime_modes),
        },
    }


def _flatten_attempt(record: dict[str, Any]) -> dict[str, Any]:
    metrics = record.get("metrics", {})
    task = record.get("task_metadata", {})
    task_count = task.get("count") or 0
    task_elapsed = task.get("elapsed_seconds_sum") if task_count else None
    return {
        "condition": record.get("condition"),
        "attempt": record.get("attempt"),
        "run_id": record.get("run_id"),
        "valid": record.get("valid"),
        "status": record.get("status", "finished" if record.get("valid") else "failed"),
        "returncode": record.get("returncode"),
        "timed_out": record.get("timed_out", False),
        "timeout_seconds": record.get("timeout_seconds"),
        "wall_seconds": record.get("wall_seconds"),
        "invalid_reason": record.get("invalid_reason"),
        "validation_error": record.get("validation_error"),
        "pipeline_seconds": record.get("pipeline_seconds"),
        "task_count": task_count,
        "task_elapsed_seconds": task_elapsed,
        "non_task_wall_seconds": (
            round(float(record["wall_seconds"]) - float(task_elapsed), 6)
            if _number(record.get("wall_seconds")) is not None
            and _number(task_elapsed) is not None
            else None
        ),
        **{metric: metrics.get(metric) for metric in CORE_METRICS},
    }


def summarize_condition(condition_root: Path) -> dict[str, Any]:
    condition = condition_root.name
    records = _read_records(condition_root)
    _enrich_control_durations(condition_root, records)
    valid = [record for record in records if record.get("valid")]
    flattened = [_flatten_attempt(record) for record in records]
    prov = _provenance_summary(condition_root / "provenance.sqlite")
    prov_deltas = [
        (record.get("provenance_delta") or {}).get("counts", {})
        for record in valid
    ]
    delta_means = {
        table: _mean(delta.get(table) for delta in prov_deltas)
        for table in PROV_TABLES
        if any(table in delta for delta in prov_deltas)
    }
    summary: dict[str, Any] = {
        "condition": condition,
        "attempts": len(records),
        "valid_runs": len(valid),
        "invalid_runs": len(records) - len(valid),
        "timed_out_runs": sum(1 for record in records if record.get("timed_out")),
        "valid_rate": round(len(valid) / len(records), 6) if records else None,
        "wall_seconds_mean_valid": _mean(record.get("wall_seconds") for record in valid),
        "wall_seconds_median_valid": _median(record.get("wall_seconds") for record in valid),
        "task_elapsed_seconds_mean_valid": _mean(
            record.get("task_metadata", {}).get("elapsed_seconds_sum")
            if (record.get("task_metadata", {}).get("count") or 0)
            else None
            for record in valid
        ),
        "pipeline_seconds_mean_valid": _mean(record.get("pipeline_seconds") for record in valid),
        "non_task_wall_seconds_mean_valid": _mean(
            flattened_record.get("non_task_wall_seconds")
            for flattened_record, record in zip(flattened, records)
            if record.get("valid")
        ),
        "task_count_mean_valid": _mean(
            record.get("task_metadata", {}).get("count") for record in valid
        ),
        "failure_reasons": dict(
            Counter(
                record.get("invalid_reason") or "unknown"
                for record in records
                if not record.get("valid")
            )
        ),
        "metrics": {
            metric: (
                _rate(record.get("metrics", {}).get(metric) for record in valid)
                if metric in {"ci_covers_truth", "quality_gate_passed"}
                else _mean(record.get("metrics", {}).get(metric) for record in valid)
            )
            for metric in CORE_METRICS
        },
        "provenance": prov,
        "provenance_delta_mean_valid": delta_means,
        "attempt_rows": flattened,
    }
    return summary


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    keys = list(rows[0])
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def _report(summaries: list[dict[str, Any]]) -> str:
    lines = [
        "# AQ-Health ETL experiment report",
        "",
        "This report was generated from the copied experiment directory.",
        "The validity criterion is successful completion with the required output artifacts; quality metrics are reported separately.",
        "",
        "| Condition | Attempts | Valid | Invalid | Wall mean (s) | Task/pipeline mean (s) | Effect mean (%) | Quality pass rate |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for summary in summaries:
        metrics = summary["metrics"]
        values = [
            summary["condition"],
            summary["attempts"],
            summary["valid_runs"],
            summary["invalid_runs"],
            summary["wall_seconds_mean_valid"],
            summary["task_elapsed_seconds_mean_valid"]
            if summary["task_elapsed_seconds_mean_valid"] is not None
            else summary["pipeline_seconds_mean_valid"],
            metrics.get("effect_pct"),
            metrics.get("quality_gate_passed"),
        ]
        lines.append("| " + " | ".join("-" if value is None else str(value) for value in values) + " |")
    lines.extend(
        [
            "",
            "## Interpretation notes",
            "",
            "- `non_task_wall_seconds` is a proxy for orchestration, model, I/O, and capture overhead; it is not a pure Anchor collector time.",
            "- Only the Anchor condition has a provenance SQLite database. The no-Anchor condition still has pipeline outputs and task metadata, but no provenance graph.",
            "- Runtime and task telemetry are summarized from `task_executions` when the Anchor database is present.",
            "- Failure reasons are preserved per attempt so invalid model/tool calls can be analyzed separately.",
        ]
    )
    return "\n".join(lines) + "\n"


def analyze_experiment(experiment_root: Path, output_dir: Path | None = None) -> dict[str, Any]:
    experiment_root = Path(experiment_root).resolve()
    output_dir = Path(output_dir or experiment_root / "analysis")
    output_dir.mkdir(parents=True, exist_ok=True)
    summaries = [
        summarize_condition(path)
        for path in sorted(experiment_root.iterdir())
        if path.is_dir() and (path / "attempts.jsonl").exists()
    ]
    compact = [{key: value for key, value in summary.items() if key != "attempt_rows"} for summary in summaries]
    attempts = [row for summary in summaries for row in summary["attempt_rows"]]
    _write_csv(output_dir / "condition_summary.csv", [
        {
            "condition": summary["condition"],
            "attempts": summary["attempts"],
            "valid_runs": summary["valid_runs"],
            "invalid_runs": summary["invalid_runs"],
            "timed_out_runs": summary["timed_out_runs"],
            "valid_rate": summary["valid_rate"],
            "wall_seconds_mean_valid": summary["wall_seconds_mean_valid"],
            "wall_seconds_median_valid": summary["wall_seconds_median_valid"],
            "task_elapsed_seconds_mean_valid": summary["task_elapsed_seconds_mean_valid"],
            "pipeline_seconds_mean_valid": summary["pipeline_seconds_mean_valid"],
            "non_task_wall_seconds_mean_valid": summary["non_task_wall_seconds_mean_valid"],
            "task_count_mean_valid": summary["task_count_mean_valid"],
            "effect_pct_mean": summary["metrics"].get("effect_pct"),
            "effect_error_pp_mean": summary["metrics"].get("effect_error_pp"),
            "ci_covers_truth_rate": summary["metrics"].get("ci_covers_truth"),
            "quality_gate_pass_rate": summary["metrics"].get("quality_gate_passed"),
            "provenance_db_size_bytes": summary["provenance"].get("db_size_bytes"),
            "provenance_task_executions": summary["provenance"].get("counts", {}).get("task_executions"),
            "provenance_interactions": summary["provenance"].get("counts", {}).get("interactions"),
            "task_cpu_time_ms_sum": summary["provenance"].get("task_telemetry", {}).get("cpu_time_ms_sum"),
            "task_wall_time_ms_sum": summary["provenance"].get("task_telemetry", {}).get("wall_time_ms_sum"),
            "task_memory_peak_mb_max": summary["provenance"].get("task_telemetry", {}).get("memory_peak_mb_max"),
            "runtime_hosts": ";".join(summary["provenance"].get("runtime", {}).get("hosts", [])),
            "runtime_os": ";".join(summary["provenance"].get("runtime", {}).get("os_types", [])),
            "failure_reasons": json.dumps(summary["failure_reasons"], ensure_ascii=False),
        }
        for summary in summaries
    ])
    _write_csv(output_dir / "attempts.csv", attempts)
    (output_dir / "condition_summary.json").write_text(
        json.dumps(compact, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (output_dir / "report.md").write_text(_report(summaries), encoding="utf-8")
    return {
        "experiment_root": str(experiment_root),
        "output_dir": str(output_dir),
        "conditions": compact,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args()
    result = analyze_experiment(args.experiment_root, args.output_dir)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
