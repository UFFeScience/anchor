"""Expose the extracted AQ-Health ETL implementations as MCP tools.

Each implementation is registered as ``<activity>__<implementation>``.  Tool
calls exchange file references rather than large tables, so an agent can pass
artifacts between serial specialists without putting the data in an LLM
message. Full per-tool diagnostics are persisted under the run directory and
are not returned to the agent. The ground-truth directory is never exposed by
this server.
"""

from __future__ import annotations

import json
import os
import pickle
import time
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from examples.commons.aq_health_etl.catalog import CATALOG, RAW_DIR, tool_specs
from examples.commons.aq_health_etl.data import content_hash
from examples.commons.aq_health_etl.executor import run_activity


mcp = FastMCP(name="AQ-Health ETL")

# Short, evidence-based selection notes make alternatives distinguishable to
# the specialist without prescribing one fixed plan. They are deliberately
# kept out of the artifact payload so they only affect tool choice.
_SELECTION_GUIDANCE: dict[tuple[str, str], str] = {
    ("normalize_units", "metadata_declared"): "Use only when the vendor metadata is current for every device.",
    ("normalize_units", "magnitude_inference"): "Use when metadata is unreliable but daily value magnitudes provide a defensible unit signal.",
    ("normalize_units", "changelog_aware"): "Use when firmware or version-specific unit changes are present in the metadata.",
    ("normalize_timestamps", "assume_utc"): "Use only when every offset-less source is known to report UTC.",
    ("normalize_timestamps", "metadata_timezone"): "Use when vendor metadata declares the timezone for offset-less timestamps.",
    ("normalize_timestamps", "diurnal_alignment"): "Use when timezone metadata is uncertain but another source has reliable timezone offsets and shared daily cycles.",
    ("resolve_stations", "normalized_key_match"): "Use only when vendor station references exactly match registry IDs or names after formatting normalization.",
    ("resolve_stations", "fuzzy_name_match"): "Use for spelling variants when GPS is unavailable and the closest name is unambiguous.",
    ("resolve_stations", "name_and_geo_match"): "Use for aliases or near-duplicate names when reliable device GPS is available.",
    ("deduplicate", "exact_key"): "Use only when retransmissions repeat the exact station and timestamp.",
    ("deduplicate", "time_window"): "Use when retransmissions may shift timestamps but genuine readings are not that close together.",
    ("deduplicate", "time_value_window"): "Use when nearby timestamps are duplicates only if their measured values also agree.",
    ("detect_outliers", "global_zscore"): "Use for rare, globally extreme values when station distributions are comparable.",
    ("detect_outliers", "iqr_per_station"): "Use when each station has a stable local distribution and cross-station comparison is not reliable.",
    ("detect_outliers", "hampel_rolling"): "Use for short-lived spikes or stuck sensors while preserving slower local changes.",
    ("detect_outliers", "isolation_forest"): "Use when multivariate anomalies and a defensible contamination rate are available.",
    ("detect_outliers", "spatial_consensus"): "Use when stations share regional episodes and network agreement can distinguish faults from city-wide events.",
    ("resample_and_impute", "no_imputation"): "Use when missingness must remain explicit and downstream methods tolerate gaps.",
    ("resample_and_impute", "linear_interpolation"): "Use for short gaps where concentrations change smoothly.",
    ("resample_and_impute", "forward_fill"): "Use only when readings persist over short outages.",
    ("resample_and_impute", "seasonal_profile"): "Use when a stable repeated daily profile is a better proxy than local interpolation.",
    ("aggregate_daily_district", "pooled_mean_pandas"): "Use when station reporting frequency should weight the district mean.",
    ("aggregate_daily_district", "pooled_mean_duckdb"): "Use for the same pooled semantics when SQL execution and a fixed UTC-3 local clock are appropriate.",
    ("aggregate_daily_district", "station_balanced_mean"): "Use when each station should contribute equally and a minimum hourly completeness rule matters.",
    ("compute_aqi", "us_epa_2024"): "Use when the requested bulletin follows the US EPA scale.",
    ("compute_aqi", "br_conama_491"): "Use when the requested bulletin follows the Brazilian CONAMA/CETESB scale.",
    ("integrate_weather", "nearest_station"): "Use when one nearby weather station is representative and complete.",
    ("integrate_weather", "inverse_distance_weighting"): "Use when temperature varies spatially and several stations report.",
    ("integrate_weather", "city_mean"): "Use only when intra-city temperature differences are negligible.",
    ("integrate_health", "exact_name_join"): "Use only when hospital district spelling is officially identical.",
    ("integrate_health", "normalized_name_join"): "Use for differences in accents, case, punctuation, or whitespace only.",
    ("integrate_health", "fuzzy_name_join"): "Use when abbreviations or more substantial spelling drift require similarity matching.",
    ("build_analysis_table", "pandas_calendar_lags"): "Use when lag semantics must follow a complete calendar and preserve missing days.",
    ("build_analysis_table", "duckdb_window_lags"): "Use when the district series has one row per calendar day and SQL window semantics are desired.",
    ("estimate_effect", "poisson_glm"): "Use for count-valued admissions when a log-rate model is appropriate.",
    ("estimate_effect", "ols_log_linear"): "Use only when log(admissions + 1) is an acceptable approximation for the outcome.",
    ("quality_gate", "rule_based_checks"): "Use for hard range, consistency, uniqueness, and completeness checks.",
    ("quality_gate", "statistical_checks"): "Use for plausibility checks on correlations, ratios, dispersion, and temporal stability.",
}


def _run_root(run_id: str) -> Path:
    root = Path(os.getenv("AQ_ETL_RUNS_ROOT", str(RAW_DIR.parent / "runs"))) / run_id
    (root / "artifacts").mkdir(parents=True, exist_ok=True)
    return root


def _resolve_artifact_path(path: str, run_id: str) -> Path:
    candidate = Path(path)
    if candidate.exists():
        return candidate
    run_root = _run_root(run_id)
    run_candidate = run_root / candidate
    if run_candidate.exists():
        return run_candidate
    # Agents may return the canonical artifact key instead of the full path.
    key = candidate.name.removesuffix(".pkl")
    matches = sorted((run_root / "artifacts").glob(f"*/{key}.pkl"))
    if len(matches) == 1:
        return matches[0]
    raise FileNotFoundError(f"artifact {path!r} was not found for run {run_id!r}")


def _save_artifact(path: Path, value: Any) -> None:
    with path.open("wb") as handle:
        pickle.dump(value, handle, protocol=pickle.HIGHEST_PROTOCOL)


def _existing_activity_artifacts(run_root: Path, activity: str) -> dict[str, str] | None:
    """Return an already-produced activity output, if this run has one.

    An activity has several implementation tools, but one workflow execution
    must select only one implementation for each activity.  This guard is a
    server-side fallback for an LLM that tries a second implementation after a
    successful call; it prevents the second result from overwriting the first
    logical artifact (notably ``quality_report``).
    """
    matches = []
    for directory in sorted((run_root / "artifacts").glob(f"{activity}__*")):
        paths = sorted(directory.glob("*.pkl"))
        if paths:
            matches.append((directory, paths))
    if not matches:
        return None
    # Fresh runs have at most one directory. If an old run was resumed after a
    # partial duplicate, use the first deterministic directory and keep the
    # run immutable rather than executing another implementation.
    _directory, paths = matches[0]
    return {path.stem: str(path.relative_to(run_root)) for path in paths}


def _json_safe(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except TypeError:
        return json.loads(json.dumps(value, default=str))


def _invoke(
    activity: str,
    implementation: str,
    *,
    source_dir: str | None,
    artifacts: dict[str, str] | None,
    params: dict[str, Any] | None,
    run_id: str,
) -> dict[str, Any]:
    started = time.perf_counter()
    # The parent workflow sets AQ_ETL_RUN_ID when it launches this MCP server.
    # Prefer that authoritative value over the model-provided field so a
    # paraphrased run_id cannot orphan artifacts in another run directory.
    run_id = os.getenv("AQ_ETL_RUN_ID") or run_id
    run_root = _run_root(run_id)

    existing = _existing_activity_artifacts(run_root, activity)
    if existing is not None:
        # Do not execute or overwrite a second implementation for this
        # activity. The agent receives the authoritative first result and can
        # continue with the same logical artifact keys.
        return {"artifacts": existing}

    if activity.startswith("extract_"):
        requested_source = Path(source_dir) if source_dir else RAW_DIR
        # The MCP server is scoped to one case root.  If an LLM rewrites the
        # absolute path while copying the envelope, use the server's canonical
        # input directory rather than failing with a misleading missing-file
        # error.  A caller that wants another dataset starts another server
        # process with AQ_ETL_CASE_ROOT pointing at that dataset.
        expected_files = {
            "extract_vendor_a": {"vendor_a_readings.csv"},
            "extract_vendor_b": {"vendor_b_readings.jsonl"},
            "extract_reference": {
                "station_registry.csv",
                "districts.geojson",
                "weather_hourly.csv",
                "weather_stations.csv",
                "hospital_admissions.csv",
                "vendor_metadata.json",
            },
        }.get(activity, set())
        if not requested_source.is_dir() or not all(
            (requested_source / filename).exists() for filename in expected_files
        ):
            requested_source = RAW_DIR
        inputs = {"source_dir": requested_source}
    else:
        inputs = {}
        for name, path in (artifacts or {}).items():
            resolved_path = _resolve_artifact_path(path, run_id)
            with resolved_path.open("rb") as handle:
                value = pickle.load(handle)
            # The persisted artifact filename is authoritative. In the normal
            # case the supplied key already equals this stem, so this is a
            # no-op. It is a defensive workaround for an LLM paraphrasing a
            # logical key (for example, ``raw_vendor_a`` as ``raw_aq``); it
            # never changes the canonical key written by the producing tool.
            canonical_name = (
                resolved_path.stem if resolved_path.suffix == ".pkl" else name
            )
            inputs[canonical_name] = value

    effective_params = dict(params or {})
    if activity == "load_outputs":
        # Output isolation is a workflow invariant, not an LLM choice. This
        # prevents repeated experiments from overwriting one another even if
        # the model omits or invents params.target_dir.
        effective_params["target_dir"] = str(run_root / "warehouse")

    result = run_activity(activity, implementation, inputs, **effective_params)
    diagnostics = result.pop("_diagnostics", {})
    diagnostics_dir = run_root / "diagnostics"
    diagnostics_dir.mkdir(parents=True, exist_ok=True)
    diagnostics_path = diagnostics_dir / f"{activity}__{implementation}.json"
    diagnostics_path.write_text(
        json.dumps(
            {
                "activity": activity,
                "implementation": implementation,
                "parameters": effective_params,
                "diagnostics": _json_safe(diagnostics),
            },
            indent=2,
            ensure_ascii=False,
            default=str,
        ),
        encoding="utf-8",
    )
    artifact_paths: dict[str, str] = {}
    output_dir = run_root / "artifacts" / f"{activity}__{implementation}"
    output_dir.mkdir(parents=True, exist_ok=True)
    hashes: dict[str, str] = {}
    for name, value in result.items():
        path = output_dir / f"{name}.pkl"
        _save_artifact(path, value)
        # Keep references compact in model messages; the server resolves them
        # relative to the current run when a later tool is called.
        artifact_paths[name] = str(path.relative_to(run_root))
        try:
            hashes[name] = content_hash(value)
        except Exception:
            hashes[name] = "unavailable"

    elapsed_seconds = round(time.perf_counter() - started, 6)
    metadata_dir = run_root / "metadata"
    metadata_dir.mkdir(parents=True, exist_ok=True)
    metadata_path = metadata_dir / f"{activity}__{implementation}.json"
    metadata_path.write_text(
        json.dumps(
            {
                "activity": activity,
                "implementation": implementation,
                "parameters": effective_params,
                "content_hashes": hashes,
                "elapsed_seconds": elapsed_seconds,
            },
            indent=2,
            ensure_ascii=False,
            default=str,
        ),
        encoding="utf-8",
    )

    # The model only needs artifact references to continue the workflow.  The
    # remaining execution metadata is persisted under the run directory.
    return {
        "artifacts": artifact_paths,
    }


def _register_tools() -> None:
    for spec in tool_specs():
        activity = spec["activity"]
        implementation = spec["name"]
        tool_name = f"{activity}__{implementation}"
        activity_inputs = CATALOG.activities[activity].inputs
        consumed_label = "Source: source_dir" if activity.startswith("extract_") else (
            "Artifacts consumed: "
            + (", ".join(activity_inputs) or "none")
        )
        assumptions = "; ".join(spec["assumptions"]) or "none listed"
        assumptions = assumptions.rstrip(".")
        description = (
            f"{spec['description']} {consumed_label}. "
            f"Artifacts produced: {', '.join(CATALOG.activities[activity].outputs)}. "
            f"Assumptions: {assumptions}."
        )
        selection_note = _SELECTION_GUIDANCE.get((activity, implementation))
        if selection_note:
            description += f" Selection guidance: {selection_note}"

        # Bind the loop variables in a factory instead of hidden default
        # parameters.  FastMCP derives the JSON schema from the callable
        # signature; underscore-prefixed defaults would become invalid MCP
        # input fields and BeeAI could not materialize the tool schema.
        def make_handler(bound_activity: str, bound_implementation: str):
            def handler(
                source_dir: str | None = None,
                artifacts: dict[str, str] | None = None,
                params: dict[str, Any] | None = None,
                run_id: str = "default",
            ) -> dict[str, Any]:
                return _invoke(
                    bound_activity,
                    bound_implementation,
                    source_dir=source_dir,
                    artifacts=artifacts,
                    params=params,
                    run_id=run_id,
                )

            handler.__name__ = f"{bound_activity}__{bound_implementation}"
            return handler

        handler = make_handler(activity, implementation)

        handler.__name__ = tool_name
        handler.__doc__ = description
        mcp.tool(name=tool_name, description=description)(handler)


_register_tools()

# Measure the process that executes the MCP function only in the instrumented
# condition. The no-Anchor control must use the unmodified MCP path so its
# timing and resource overhead are not affected by Anchor's adapter.
if os.getenv("AQ_ANCHOR_ENABLED", "false").lower() in {"1", "true", "yes", "on"}:
    from anchor.adapters.mcp import install_fastmcp_adapter

    install_fastmcp_adapter(mcp)


if __name__ == "__main__":
    mcp.run()
