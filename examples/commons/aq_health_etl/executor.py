from __future__ import annotations

import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import numpy as np

from .catalog import CATALOG, RAW_DIR, TRUTH_DIR
from .data import content_hash, summarize_artifact

@dataclass
class RunResult:
    plan: dict
    artifacts: dict
    trace: list
    diagnostics: dict
    seconds: float

    def trace_table(self) -> pd.DataFrame:
        return pd.DataFrame(self.trace)

    def __getitem__(self, artifact):
        return self.artifacts[artifact]


def normalize_plan(plan: dict | None) -> dict:
    plan = dict(plan or {})
    unknown = set(plan) - set(CATALOG.activities)
    if unknown:
        raise KeyError(f"unknown activities in plan: {sorted(unknown)}")
    full = {}
    for a, act in CATALOG.activities.items():
        step = plan.get(a, next(iter(act.implementations)))
        if isinstance(step, str):
            step = {"impl": step, "params": {}}
        im = CATALOG.get(a, step["impl"])
        bad = set(step.get("params", {})) - set(im.params)
        if bad:
            raise KeyError(f"{a}.{im.name} has no parameter(s) {sorted(bad)}; valid: {sorted(im.params)}")
        params = {k: spec["default"] for k, spec in im.params.items()}
        params.update(step.get("params", {}))
        full[a] = {"impl": im.name, "params": params}
    return full


def _copy_artifact(x):
    if isinstance(x, pd.DataFrame):
        return x.copy(deep=True)
    if isinstance(x, (dict, list)):
        return json.loads(json.dumps(x, default=str)) if not _contains_frame(x) else x
    return x

def _contains_frame(x):
    return isinstance(x, dict) and any(isinstance(v, pd.DataFrame) for v in x.values())


def run_activity(activity: str, implementation: str, artifacts: dict, **params) -> dict:
    """Step-wise API: execute one activity on the given artifacts and return its outputs (+ '_diagnostics')."""
    act = CATALOG.activities[activity]
    im = CATALOG.get(activity, implementation)
    missing = [x for x in act.inputs if x not in artifacts]
    if missing:
        raise KeyError(f"{activity} needs inputs {missing}")
    outs = im.fn({x: _copy_artifact(artifacts[x]) for x in act.inputs}, **params)
    absent = [o for o in act.outputs if o not in outs]
    if absent:
        raise RuntimeError(f"{activity}.{implementation} did not produce {absent}")
    return outs


class Executor:
    def __init__(self, source_dir: Path = RAW_DIR, cache_size: int = 256):
        self.source_dir = Path(source_dir)
        self.cache: OrderedDict = OrderedDict()
        self.cache_size = cache_size

    def _source_key(self):
        listing = sorted((p.name, p.stat().st_size, int(p.stat().st_mtime)) for p in self.source_dir.iterdir())
        return content_hash({"dir": str(self.source_dir), "files": listing})

    def run(self, plan: dict | None = None, until: str | None = None, hash_outputs: bool = True,
            verbose: bool = False) -> RunResult:
        plan = normalize_plan(plan)
        artifacts = {"source_dir": str(self.source_dir)}
        keys = {"source_dir": self._source_key()}
        trace, diagnostics, t_run = [], {}, time.perf_counter()
        for a in CATALOG.topological_order():
            act, step = CATALOG.activities[a], plan[a]
            key = content_hash([a, step["impl"], step["params"], [keys[x] for x in act.inputs]])
            cached = key in self.cache
            t0 = time.perf_counter()
            if cached:
                outs = self.cache[key]; self.cache.move_to_end(key)
            else:
                outs = run_activity(a, step["impl"], artifacts, **step["params"])
                self.cache[key] = outs
                if len(self.cache) > self.cache_size:
                    self.cache.popitem(last=False)
            dt = time.perf_counter() - t0
            for o in act.outputs:
                artifacts[o] = outs[o]; keys[o] = f"{key}:{o}"
            diagnostics[a] = outs.get("_diagnostics", {})
            rec = {"activity": a, "implementation": step["impl"], "params": step["params"], "seconds": round(dt, 4),
                   "cached": cached}
            for o in act.outputs:
                s = summarize_artifact(outs[o]) if hash_outputs else {"rows": len(outs[o]) if isinstance(outs[o], pd.DataFrame) else None}
                rec[f"out:{o}"] = s
            trace.append(rec)
            if verbose:
                print(f"{a:<26} {step['impl']:<28} {dt:6.2f}s {'(cached)' if cached else ''}")
            if until == a:
                break
        return RunResult(plan, artifacts, trace, diagnostics, time.perf_counter() - t_run)


EXECUTOR = Executor()

_TRUTH_CACHE: dict = {}

def load_truth(truth_dir: Path = TRUTH_DIR):
    key = (str(truth_dir), (Path(truth_dir) / "truth.json").stat().st_mtime)
    if key not in _TRUTH_CACHE:
        t = pd.read_csv(truth_dir / "district_daily_truth.csv", parse_dates=["date_local"])
        g = json.loads((truth_dir / "truth.json").read_text(encoding="utf-8"))
        _TRUTH_CACHE.clear(); _TRUTH_CACHE[key] = (t, g)
    t, g = _TRUTH_CACHE[key]
    return t.copy(), g

def evaluate(result: RunResult, truth_dir: Path = TRUTH_DIR) -> dict:
    truth, gt = load_truth(truth_dir)
    A, m = result.artifacts, {}
    eff = A.get("effect_estimate")
    if eff:
        m["effect_pct"] = eff["pct_change_per_10ugm3"]
        m["effect_error_pp"] = round(eff["pct_change_per_10ugm3"] - gt["pct_change_per_10ugm3"], 3)
        m["ci_covers_truth"] = bool(eff["ci95_low"] <= gt["pct_change_per_10ugm3"] <= eff["ci95_high"])
        m["lag_days"] = eff["lag_days"]
        m["n_obs"] = eff["n_obs"]
    if "district_daily" in A:
        dd = truth.merge(A["district_daily"][["district", "date_local", "pm25", "pm10"]],
                         on=["district", "date_local"], how="left")
        m["pm25_mae"] = round(float((dd["pm25"] - dd["pm25_true"]).abs().mean()), 3)
        m["pm10_mae"] = round(float((dd["pm10"] - dd["pm10_true"]).abs().mean()), 3)
        m["exposure_coverage"] = round(float(dd["pm25"].notna().mean()), 3)
    if "district_admissions_daily" in A:
        ad = truth.merge(A["district_admissions_daily"][["district", "date_local", "admissions"]],
                         on=["district", "date_local"], how="left")
        m["admissions_rel_error"] = round(float((ad["admissions"].fillna(0).sum() - ad["admissions_true"].sum())
                                                / ad["admissions_true"].sum()), 4)
        m["admissions_day_mae"] = round(float((ad["admissions"].fillna(0) - ad["admissions_true"]).abs().mean()), 3)
    if "aqi_daily" in A and len(A["aqi_daily"]):
        std = A["aqi_daily"]["standard"].iloc[0]
        impl_name = "us_epa_2024" if "EPA" in std else "br_conama_491"
        tr = truth.rename(columns={"pm25_true": "pm25", "pm10_true": "pm10"})
        tr["_rid"] = "D:" + tr["district"] + ":" + tr["date_local"].dt.strftime("%Y%m%d")
        true_aqi = CATALOG.get("compute_aqi", impl_name).fn({"district_daily": tr})["aqi_daily"]
        cmp_ = true_aqi[["district", "date_local", "category"]].merge(
            A["aqi_daily"][["district", "date_local", "category"]], on=["district", "date_local"],
            how="left", suffixes=("_true", ""))
        m["aqi_category_agreement"] = round(float((cmp_["category"] == cmp_["category_true"]).mean()), 3)
    if "station_districts" in A:
        sd = A["station_districts"].set_index("station_id")["district"].to_dict()
        m["station_district_accuracy"] = round(float(np.mean([sd.get(s) == d for s, d in gt["station_district"].items()])), 3)
    if "resolve_stations" in result.diagnostics:
        mp = result.diagnostics["resolve_stations"].get("mapping", {})
        m["vendor_b_er_accuracy"] = round(float(np.mean([mp.get(f"vendor_b|{ref}") == sid
                                                   for ref, sid in gt["vendor_b_name_to_station"].items()])), 3)
    if "quality_report" in A:
        m["quality_gate_passed"] = A["quality_report"]["passed"]
    return m

def clear_caches() -> None:
    """Clear executor and truth caches between independent benchmark runs."""
    EXECUTOR.cache.clear()
    _TRUTH_CACHE.clear()

