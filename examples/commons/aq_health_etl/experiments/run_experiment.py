"""Run and record AQ-Health ETL experimental conditions.

The runner keeps every attempt, including failed or incomplete attempts.  For
agentic conditions it continues until the requested number of *valid* runs is
reached.  A valid run is one that exits successfully, produces all required
artifacts, and writes a usable warehouse; its quality metrics remain part of
the record rather than being used to hide an outcome.

Examples::

    PYTHONPATH=src uv run --extra beeai --extra aq-health \
      python -m examples.commons.aq_health_etl.experiments.run_experiment \
      --condition agentic-anchor --valid-target 30

    PYTHONPATH=src uv run --extra aq-health \
      python -m examples.commons.aq_health_etl.experiments.run_experiment \
      --condition all --valid-target 30 --control-repetitions 3
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from dotenv import load_dotenv

from examples.commons.aq_health_etl.data import generate_case
from examples.commons.aq_health_etl.validate_run import validate_run


REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_CASE_ROOT = REPO_ROOT / "examples/commons/aq_health_etl/data"
DEFAULT_OUTPUT_ROOT = REPO_ROOT / ".anchor/experiments/aq_health_etl"
AGENTIC_CONDITIONS = ("agentic-no-anchor", "agentic-anchor")
ALL_CONDITIONS = ("naive", "reference", *AGENTIC_CONDITIONS)
ATTEMPT_SUFFIX = re.compile(r"-(\d{3})-[0-9a-f]{6}$")


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_default(value: Any) -> str:
    return str(value)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=_json_default),
        encoding="utf-8",
    )


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, default=_json_default) + "\n")


def _task_metadata(run_root: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    metadata_dir = run_root / "metadata"
    for path in sorted(metadata_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rows.append(payload)
    elapsed = [float(row["elapsed_seconds"]) for row in rows if row.get("elapsed_seconds") is not None]
    return {
        "count": len(rows),
        "elapsed_seconds_sum": round(sum(elapsed), 6) if elapsed else None,
        "elapsed_seconds_mean": round(sum(elapsed) / len(elapsed), 6) if elapsed else None,
        "activities": sorted({row.get("activity") for row in rows if row.get("activity")}),
    }


def _provenance_stats(db_path: Path) -> dict[str, Any] | None:
    if not db_path.exists():
        return None
    tables = (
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
    try:
        with sqlite3.connect(db_path) as connection:
            counts = {
                table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in tables
            }
    except sqlite3.Error as exc:
        return {"error": str(exc), "db_size_bytes": db_path.stat().st_size}
    return {
        "db_size_bytes": db_path.stat().st_size,
        "counts": counts,
    }


def _provenance_delta(
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if after is None:
        return None
    if before is None:
        before = {"db_size_bytes": 0, "counts": {}}
    return {
        "db_size_bytes": after.get("db_size_bytes", 0) - before.get("db_size_bytes", 0),
        "counts": {
            table: count - int(before.get("counts", {}).get(table, 0))
            for table, count in after.get("counts", {}).items()
        },
    }


def _cleanup_run_payload(run_root: Path) -> str | None:
    """Remove bulky tool payloads after validation while keeping run metadata."""

    try:
        for directory_name in ("artifacts", "diagnostics"):
            try:
                shutil.rmtree(run_root / directory_name)
            except FileNotFoundError:
                pass
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def _validity(
    validation: dict[str, Any] | None,
    returncode: int,
    *,
    agentic: bool,
) -> tuple[bool, str | None]:
    if returncode != 0:
        return False, f"process_exit_{returncode}"
    if validation is None:
        return False, "validation_failed"
    # Fixed controls write a compact summary/trace rather than the agentic
    # artifact envelope.  A successful summary is therefore their validity
    # contract; its quality metrics are retained for comparison.
    if not agentic:
        return True, None
    warehouse = validation.get("warehouse", {})
    if not warehouse.get("location_exists"):
        return False, "warehouse_missing"
    return True, None


def _condition_root(output_root: Path, experiment_id: str, condition: str) -> Path:
    return output_root / experiment_id / condition


def _attempt_number(run_id: str, *, experiment_id: str, condition: str) -> int | None:
    prefix = f"{experiment_id}-{condition}-"
    if not run_id.startswith(prefix):
        return None
    match = ATTEMPT_SUFFIX.search(run_id)
    return int(match.group(1)) if match else None


def _recover_interrupted_attempts(
    condition_root: Path,
    records_path: Path,
    existing: list[dict[str, Any]],
    *,
    experiment_id: str,
    condition: str,
    timeout_seconds: float | None,
    cleanup_artifacts: bool,
) -> list[dict[str, Any]]:
    """Recover completed records and orphaned attempts before resuming.

    A machine shutdown or OOM can happen after the child process creates its
    run directory but before the parent appends to ``attempts.jsonl``. Those
    directories must count as attempts, otherwise ``--resume`` would reuse the
    same attempt number and hide the interruption.
    """

    runs_root = condition_root / "runs"
    if not runs_root.exists():
        return existing
    known = {str(record.get("run_id")) for record in existing if record.get("run_id")}
    recovered: list[dict[str, Any]] = []
    db_path = condition_root / "provenance.sqlite"
    for run_root in sorted(path for path in runs_root.iterdir() if path.is_dir()):
        run_id = run_root.name
        attempt = _attempt_number(run_id, experiment_id=experiment_id, condition=condition)
        if attempt is None or run_id in known:
            continue
        record_path = run_root / "experiment_record.json"
        record: dict[str, Any] | None = None
        if record_path.exists():
            try:
                record = json.loads(record_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                record = None
        if record is None:
            recovered_at = datetime.fromtimestamp(
                run_root.stat().st_mtime, tz=timezone.utc
            ).isoformat()
            log_root = condition_root / "logs"
            record = {
                "experiment_id": experiment_id,
                "condition": condition,
                "attempt": attempt,
                "run_id": run_id,
                "started_at": recovered_at,
                "ended_at": _timestamp(),
                "wall_seconds": None,
                "returncode": None,
                "timed_out": False,
                "timeout_seconds": timeout_seconds,
                "valid": False,
                "status": "failed",
                "invalid_reason": "interrupted_before_recording",
                "validation_error": (
                    "The parent experiment process stopped before it wrote "
                    "experiment_record.json."
                ),
                "stdout_log": str(log_root / f"{run_id}.stdout.log"),
                "stderr_log": str(log_root / f"{run_id}.stderr.log"),
                "run_root": str(run_root),
                "metrics": {},
                "pipeline_seconds": None,
                "warehouse": {},
                "task_metadata": _task_metadata(run_root),
                "provenance": _provenance_stats(db_path) if condition == "agentic-anchor" else None,
                "provenance_delta": None,
            }
        else:
            record.setdefault("experiment_id", experiment_id)
            record.setdefault("condition", condition)
            record.setdefault("attempt", attempt)
            record.setdefault("status", "finished" if record.get("valid") else "failed")
            record.setdefault("timed_out", False)
            record.setdefault("timeout_seconds", timeout_seconds)
        if cleanup_artifacts:
            cleanup_error = _cleanup_run_payload(run_root)
            record["artifacts_cleaned"] = cleanup_error is None
            record["cleanup_error"] = cleanup_error
        _write_json(record_path, record)
        _append_jsonl(records_path, record)
        recovered.append(record)
        known.add(run_id)
    return existing + recovered


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    """Terminate a workflow and its MCP child process, when possible."""

    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
    else:
        process.kill()
    process.wait()


def _run_attempt_process(
    command: list[str],
    *,
    env: dict[str, str],
    stdout: Any,
    stderr: Any,
    timeout_seconds: float | None,
) -> tuple[int, bool]:
    """Run one workflow process and enforce an optional wall-clock timeout."""

    process = subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        env=env,
        stdout=stdout,
        stderr=stderr,
        stdin=subprocess.DEVNULL,
        start_new_session=(os.name == "posix"),
    )
    try:
        process.wait(timeout=timeout_seconds)
        return process.returncode, False
    except subprocess.TimeoutExpired:
        _terminate_process(process)
        return process.returncode if process.returncode is not None else 124, True


def _base_environment() -> dict[str, str]:
    load_dotenv(REPO_ROOT / ".env")
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(REPO_ROOT / "src"), str(REPO_ROOT), existing) if value
    )
    return env


def _command(
    condition: str,
    *,
    case_root: Path,
    run_id: str,
    runs_root: Path,
) -> list[str]:
    if condition in AGENTIC_CONDITIONS:
        command = [
            sys.executable,
            "-m",
            "examples.beeai.aq_health_etl",
            "--case-root",
            str(case_root),
            "--run-id",
            run_id,
            "--runs-root",
            str(runs_root),
        ]
        if condition == "agentic-no-anchor":
            command.append("--without-anchor")
        return command
    return [
        sys.executable,
        "-m",
        "examples.commons.aq_health_etl.runner",
        "--root",
        str(case_root),
        "--plan",
        condition,
        "--run-id",
        run_id,
        "--runs-root",
        str(runs_root),
    ]


def _run_attempt(
    condition: str,
    *,
    case_root: Path,
    condition_root: Path,
    attempt: int,
    experiment_id: str,
    timeout_seconds: float | None,
    cleanup_artifacts: bool,
) -> dict[str, Any]:
    run_id = f"{experiment_id}-{condition}-{attempt:03d}-{uuid4().hex[:6]}"
    runs_root = condition_root / "runs"
    run_root = runs_root / run_id
    log_root = condition_root / "logs"
    stdout_path = log_root / f"{run_id}.stdout.log"
    stderr_path = log_root / f"{run_id}.stderr.log"
    db_path = condition_root / "provenance.sqlite"
    provenance_before = _provenance_stats(db_path) if condition == "agentic-anchor" else None

    env = _base_environment()
    env["AQ_ETL_RUNS_ROOT"] = str(runs_root)
    if condition == "agentic-anchor":
        env["ANCHOR_DB_PATH"] = str(db_path)
        env["ANCHOR_OUTPUT_PATH"] = str(condition_root)
    else:
        # Avoid accidentally inheriting a developer's local Anchor database in
        # controls.  The no-Anchor condition also disables the server adapter.
        env.pop("ANCHOR_DB_PATH", None)
        env.pop("ANCHOR_OUTPUT_PATH", None)

    command = _command(
        condition,
        case_root=case_root,
        run_id=run_id,
        runs_root=runs_root,
    )
    started = time.perf_counter()
    started_at = _timestamp()
    print(
        f"[{started_at}] [{condition}] starting attempt={attempt} "
        f"run_id={run_id}",
        flush=True,
    )
    log_root.mkdir(parents=True, exist_ok=True)
    try:
        with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open(
            "w", encoding="utf-8"
        ) as stderr:
            returncode, timed_out = _run_attempt_process(
                command,
                env=env,
                stdout=stdout,
                stderr=stderr,
                timeout_seconds=timeout_seconds,
            )
            if timed_out:
                stderr.write(
                    f"\n[anchor] attempt timed out after {timeout_seconds}s; "
                    "workflow process group terminated.\n"
                )
    except OSError as exc:
        stdout_path.write_text("", encoding="utf-8")
        stderr_path.write_text(str(exc), encoding="utf-8")
        returncode = 127
        timed_out = False
    wall_seconds = round(time.perf_counter() - started, 6)

    validation: dict[str, Any] | None = None
    validation_error: str | None = None
    if condition in AGENTIC_CONDITIONS:
        try:
            validation = validate_run(
                data_root=case_root,
                run_id=run_id,
                runs_root=runs_root,
            )
        except Exception as exc:  # validation is recorded, never hides an attempt
            validation_error = f"{type(exc).__name__}: {exc}"
    else:
        summary_path = run_root / "summary.json"
        if summary_path.exists():
            try:
                validation = json.loads(summary_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                validation_error = str(exc)
        else:
            validation_error = "summary_missing"

    valid, invalid_reason = _validity(
        validation,
        returncode,
        agentic=condition in AGENTIC_CONDITIONS,
    )
    if timed_out:
        invalid_reason = f"timeout_after_{timeout_seconds:g}s"
    provenance_after = _provenance_stats(db_path) if condition == "agentic-anchor" else None
    run_stats = {
        "task_metadata": _task_metadata(run_root),
        "provenance": provenance_after,
        "provenance_delta": _provenance_delta(provenance_before, provenance_after),
    }
    record = {
        "experiment_id": experiment_id,
        "condition": condition,
        "attempt": attempt,
        "run_id": run_id,
        "started_at": started_at,
        "ended_at": _timestamp(),
        "wall_seconds": wall_seconds,
        "returncode": returncode,
        "timed_out": timed_out,
        "timeout_seconds": timeout_seconds,
        "valid": valid,
        "status": "finished" if valid else "failed",
        "invalid_reason": invalid_reason,
        "validation_error": validation_error,
        "stdout_log": str(stdout_path),
        "stderr_log": str(stderr_path),
        "run_root": str(run_root),
        "metrics": (validation or {}).get("metrics", {}),
        # Deterministic controls expose the executor duration in summary.json;
        # agentic runs instead expose per-activity timings under metadata/.
        "pipeline_seconds": (
            validation.get("seconds")
            if condition not in AGENTIC_CONDITIONS and validation
            else None
        ),
        "warehouse": (validation or {}).get("warehouse", {}),
        "task_metadata": run_stats["task_metadata"],
        "provenance": run_stats["provenance"],
        "provenance_delta": run_stats["provenance_delta"],
    }
    cleanup_error = _cleanup_run_payload(run_root) if cleanup_artifacts else None
    record["artifacts_cleaned"] = cleanup_artifacts and cleanup_error is None
    record["cleanup_error"] = cleanup_error
    _write_json(run_root / "experiment_record.json", record)
    print(
        f"[{record['ended_at']}] [{condition}] finished attempt={attempt} "
        f"run_id={run_id} status={record['status']} wall={wall_seconds}s",
        flush=True,
    )
    return record


def run_condition(
    condition: str,
    *,
    experiment_id: str,
    case_root: Path,
    output_root: Path,
    valid_target: int,
    control_repetitions: int,
    max_attempts: int | None,
    timeout_seconds: float | None,
    cleanup_artifacts: bool,
    resume: bool,
) -> dict[str, Any]:
    condition_root = _condition_root(output_root, experiment_id, condition)
    records_path = condition_root / "attempts.jsonl"
    existing: list[dict[str, Any]] = []
    if records_path.exists() and not resume:
        raise RuntimeError(
            f"Experiment condition already has attempts: {records_path}. "
            "Use --resume to continue it or choose another --experiment-id."
        )
    if resume and records_path.exists():
        for line in records_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                existing.append(json.loads(line))
    records_before_recovery = len(existing)
    if resume:
        existing = _recover_interrupted_attempts(
            condition_root,
            records_path,
            existing,
            experiment_id=experiment_id,
            condition=condition,
            timeout_seconds=timeout_seconds,
            cleanup_artifacts=cleanup_artifacts,
        )
        recovered_count = len(existing) - records_before_recovery
        if recovered_count:
            print(
                f"[{condition}] recovered {recovered_count} interrupted attempt(s) "
                f"from the run directories",
                flush=True,
            )

    target = valid_target if condition in AGENTIC_CONDITIONS else control_repetitions
    valid_count = sum(1 for record in existing if record.get("valid"))
    attempts = max(
        (int(record.get("attempt", 0)) for record in existing),
        default=0,
    )
    while valid_count < target and (max_attempts is None or attempts < max_attempts):
        attempts += 1
        record = _run_attempt(
            condition,
            case_root=case_root,
            condition_root=condition_root,
            attempt=attempts,
            experiment_id=experiment_id,
            timeout_seconds=timeout_seconds,
            cleanup_artifacts=cleanup_artifacts,
        )
        _append_jsonl(records_path, record)
        if record["valid"]:
            valid_count += 1
        print(
            f"[{condition}] attempt={attempts} valid={record['valid']} "
            f"valid_total={valid_count}/{target} wall={record['wall_seconds']}s",
            flush=True,
        )

    summary = {
        "experiment_id": experiment_id,
        "condition": condition,
        "target_valid_runs": target,
        "valid_runs": valid_count,
        "attempts": attempts,
        "max_attempts": max_attempts,
        "attempt_timeout_seconds": timeout_seconds,
        "complete": valid_count >= target,
        "records": str(records_path),
        "updated_at": _timestamp(),
    }
    _write_json(condition_root / "summary.json", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--condition", choices=(*ALL_CONDITIONS, "all"), default="all")
    parser.add_argument("--experiment-id", default="aq-health-etl")
    parser.add_argument("--case-root", type=Path, default=DEFAULT_CASE_ROOT)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help=(
            "Number of synthetic days in the generated case. The option is "
            "used only when --case-root has no input; an existing case must "
            "already have the requested size."
        ),
    )
    parser.add_argument("--seed", type=int, default=7, help="Seed for a generated synthetic case.")
    parser.add_argument("--valid-target", type=int, default=30)
    parser.add_argument("--control-repetitions", type=int, default=3)
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=None,
        help="Optional safety cap per condition; without it, agentic runs continue until target.",
    )
    parser.add_argument(
        "--attempt-timeout-seconds",
        type=float,
        default=900.0,
        help=(
            "Maximum wall-clock time for one attempt. The workflow and its MCP "
            "child process are terminated when this limit is reached (default: 900)."
        ),
    )
    parser.add_argument(
        "--keep-artifacts",
        action="store_true",
        help="Keep per-run artifacts and diagnostics instead of deleting them after validation.",
    )
    parser.add_argument("--resume", action="store_true", help="Continue from attempts.jsonl.")
    args = parser.parse_args()
    if args.valid_target < 0 or args.control_repetitions < 0 or (
        args.max_attempts is not None and args.max_attempts < 0
    ):
        parser.error("targets and max-attempts must be non-negative")
    if args.attempt_timeout_seconds <= 0:
        parser.error("--attempt-timeout-seconds must be positive")
    if args.days is not None and args.days < 16:
        parser.error("--days must be at least 16 for the synthetic anomaly windows")
    case_root = args.case_root.resolve()
    if not (case_root / "input").exists():
        generated_days = args.days if args.days is not None else 120
        print(
            json.dumps(
                {
                    "case_root": str(case_root),
                    "days": generated_days,
                    "seed": args.seed,
                    "generated": generate_case(
                        case_root,
                        seed=args.seed,
                        n_days=generated_days,
                    ),
                },
                indent=2,
                ensure_ascii=False,
            ),
            flush=True,
        )
    elif args.days is not None:
        truth_path = case_root / "ground_truth_private" / "truth.json"
        if truth_path.exists():
            truth = json.loads(truth_path.read_text(encoding="utf-8"))
            actual_days = truth.get("n_days")
            if actual_days != args.days:
                parser.error(
                    f"--case-root already contains {actual_days} days, "
                    f"but --days={args.days} was requested; use a new case root."
                )
    output_root = args.output_root.resolve()
    conditions = ALL_CONDITIONS if args.condition == "all" else (args.condition,)
    summaries = []
    for condition in conditions:
        summaries.append(
            run_condition(
                condition,
                experiment_id=args.experiment_id,
                case_root=case_root,
                output_root=output_root,
                valid_target=args.valid_target,
                control_repetitions=args.control_repetitions,
                max_attempts=args.max_attempts,
                timeout_seconds=args.attempt_timeout_seconds,
                cleanup_artifacts=not args.keep_artifacts,
                resume=args.resume,
            )
        )
    _write_json(
        output_root / args.experiment_id / "experiment_summary.json",
        {"experiment_id": args.experiment_id, "conditions": summaries, "updated_at": _timestamp()},
    )
    print(json.dumps(summaries, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
