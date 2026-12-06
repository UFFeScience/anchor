from __future__ import annotations

import json
import csv
import difflib
import math
import os
import re
import sqlite3
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

try:
    import duckdb
except ImportError:  # optional engine used by selected implementations
    duckdb = None

try:
    import statsmodels.api as sm
except ImportError:  # optional estimator used by selected implementations
    sm = None

try:
    from sklearn.ensemble import IsolationForest
except ImportError:  # optional detector used by selected implementations
    IsolationForest = None

from .data import CITY_TZ, content_hash, haversine_km, norm_text, to_local_date

CASE_ROOT = Path(os.getenv("AQ_ETL_CASE_ROOT", str(Path(__file__).resolve().parent / "data")))
RAW_DIR = CASE_ROOT / "input"
TRUTH_DIR = CASE_ROOT / "ground_truth_private"
OUT_DIR = CASE_ROOT / "outputs"


def _require_optional(value: Any, package: str, extra: str = "aq-health") -> None:
    """Raise an actionable error when an optional implementation is selected."""
    if value is None:
        raise RuntimeError(
            f"This implementation requires {package!r}. Install the optional dependency group with "
            f"`uv sync --extra {extra}` (or install {package} directly)."
        )

def configure_case(root: Path) -> None:
    """Point the catalog's default artifact locations at one isolated run root."""
    global CASE_ROOT, RAW_DIR, TRUTH_DIR, OUT_DIR
    CASE_ROOT = Path(root)
    RAW_DIR = CASE_ROOT / "input"
    TRUTH_DIR = CASE_ROOT / "ground_truth_private"
    OUT_DIR = CASE_ROOT / "outputs"

@dataclass
class Implementation:
    activity: str
    name: str
    fn: Callable
    description: str
    assumptions: list
    cost: str                                  # "low" | "medium" | "high" (relative compute cost)
    params: dict = field(default_factory=dict) # name -> {"default", "type", "description", ["choices"]}
    equivalence_class: str | None = None
    library: str = "pandas"

    def spec(self) -> dict:
        d = {k: v for k, v in asdict(self).items() if k != "fn"}
        d["id"] = f"{self.activity}.{self.name}"
        return d


@dataclass
class Activity:
    name: str
    stage: str                     # extract | transform | integrate | analyze | load
    suggested_role: str            # hint for multi-agent decomposition
    description: str
    inputs: list
    outputs: list
    implementations: OrderedDict = field(default_factory=OrderedDict)

    def spec(self) -> dict:
        return {"name": self.name, "stage": self.stage, "suggested_role": self.suggested_role,
                "description": self.description, "inputs": self.inputs, "outputs": self.outputs,
                "depends_on": CATALOG.dependencies(self.name),
                "implementations": [i.spec() for i in self.implementations.values()]}


class Catalog:
    def __init__(self):
        self.activities: OrderedDict[str, Activity] = OrderedDict()
        self.source_artifacts = ["source_dir"]

    def activity(self, name, stage, role, description, inputs, outputs):
        self.activities[name] = Activity(name, stage, role, description, list(inputs), list(outputs))

    def implementation(self, activity, name, description, assumptions, cost="low", params=None,
                       equivalence_class=None, library="pandas"):
        def deco(fn):
            self.activities[activity].implementations[name] = Implementation(
                activity, name, fn, description, list(assumptions), cost, params or {}, equivalence_class, library)
            return fn
        return deco

    def producer(self, artifact):
        for a in self.activities.values():
            if artifact in a.outputs:
                return a.name
        return None

    def dependencies(self, activity):
        deps = []
        for art in self.activities[activity].inputs:
            p = self.producer(art)
            if p and p not in deps:
                deps.append(p)
        return deps

    def topological_order(self):
        order, done = [], set()
        pending = list(self.activities)
        while pending:
            progressed = False
            for a in list(pending):
                if all(d in done for d in self.dependencies(a)):
                    order.append(a); done.add(a); pending.remove(a); progressed = True
            if not progressed:
                raise ValueError(f"cycle among {pending}")
        return order

    def get(self, activity, impl) -> Implementation:
        try:
            return self.activities[activity].implementations[impl]
        except KeyError:
            raise KeyError(f"unknown implementation {activity}.{impl}; "
                           f"options: {list(self.activities[activity].implementations)}") from None

    def describe(self) -> dict:
        return {"pipeline": "aq_health_etl", "version": "1.0",
                "source_artifacts": self.source_artifacts,
                "activities": [a.spec() for a in self.activities.values()]}

    def table(self) -> pd.DataFrame:
        rows = []
        for a in self.activities.values():
            rows.append({"activity": a.name, "stage": a.stage, "suggested_role": a.suggested_role,
                         "n_impl": len(a.implementations), "implementations": ", ".join(a.implementations),
                         "depends_on": ", ".join(self.dependencies(a.name))})
        return pd.DataFrame(rows)

    def configuration_space_size(self) -> int:
        return int(np.prod([len(a.implementations) for a in self.activities.values()], dtype=object))


CATALOG = Catalog()
impl = CATALOG.implementation   # decorator shorthand

# ---------------------------------------------------------------------------------------------------------
# Activity declarations (the prospective workflow). Implementations follow in Section 4.
# ---------------------------------------------------------------------------------------------------------
CATALOG.activity("extract_vendor_a", "extract", "ingestion",
                 "Read Vendor A sensor readings (CSV, one row per reading) and assign stable record ids.",
                 ["source_dir"], ["raw_vendor_a"])
CATALOG.activity("extract_vendor_b", "extract", "ingestion",
                 "Read Vendor B sensor readings (nested JSON lines), flatten nested fields and assign record ids.",
                 ["source_dir"], ["raw_vendor_b"])
CATALOG.activity("extract_reference", "extract", "ingestion",
                 "Read reference data: station registry, district boundaries, weather, hospital admissions, vendor metadata.",
                 ["source_dir"], ["station_registry", "districts", "weather_hourly", "weather_stations",
                                  "hospital_admissions", "vendor_metadata"])
CATALOG.activity("harmonize_schema", "transform", "ingestion",
                 "Map both vendors' columns onto one canonical reading schema and record the column mapping.",
                 ["raw_vendor_a", "raw_vendor_b"], ["readings_harmonized", "schema_mapping"])
CATALOG.activity("normalize_units", "transform", "ingestion",
                 "Convert particulate matter to ug/m3 and NO2 to ug/m3.",
                 ["readings_harmonized", "schema_mapping", "vendor_metadata"], ["readings_units"])
CATALOG.activity("normalize_timestamps", "transform", "ingestion",
                 "Parse raw timestamps and convert every reading to UTC.",
                 ["readings_units", "vendor_metadata"], ["readings_timed"])
CATALOG.activity("resolve_stations", "integrate", "integration",
                 "Entity resolution: link each vendor-side station reference to a registry station_id; drop unresolved readings.",
                 ["readings_timed", "station_registry"], ["readings_resolved"])
CATALOG.activity("assign_districts", "integrate", "integration",
                 "Spatially assign every registry station to a district.",
                 ["station_registry", "districts"], ["station_districts"])
CATALOG.activity("deduplicate", "transform", "cleaning",
                 "Remove duplicate readings (retransmissions).",
                 ["readings_resolved"], ["readings_dedup"])
CATALOG.activity("detect_outliers", "transform", "cleaning",
                 "Detect and remove faulty PM2.5 readings (spikes, stuck sensors, unit glitches).",
                 ["readings_dedup"], ["readings_clean"])
CATALOG.activity("resample_and_impute", "transform", "cleaning",
                 "Resample readings to an hourly station grid and handle missing hours.",
                 ["readings_clean"], ["hourly_station"])
CATALOG.activity("aggregate_daily_district", "analyze", "analytics",
                 "Aggregate hourly station series to daily district means (local calendar days).",
                 ["hourly_station", "station_districts"], ["district_daily"])
CATALOG.activity("compute_aqi", "analyze", "analytics",
                 "Compute the daily air-quality index and category per district (bulletin output).",
                 ["district_daily"], ["aqi_daily"])
CATALOG.activity("integrate_weather", "integrate", "integration",
                 "Derive a daily mean temperature per district from the weather stations.",
                 ["weather_hourly", "weather_stations", "districts"], ["district_weather_daily"])
CATALOG.activity("integrate_health", "integrate", "integration",
                 "Map hospital feeds to study districts and total daily respiratory admissions per district.",
                 ["hospital_admissions", "districts"], ["district_admissions_daily"])
CATALOG.activity("build_analysis_table", "analyze", "analytics",
                 "Join exposure, weather and outcome per district-day and add lagged exposures.",
                 ["district_daily", "district_weather_daily", "district_admissions_daily"], ["analysis_table"])
CATALOG.activity("estimate_effect", "analyze", "analytics",
                 "Estimate the % change in admissions per +10 ug/m3 PM2.5 with a 95% CI (epidemiological output).",
                 ["analysis_table"], ["effect_estimate"])
CATALOG.activity("quality_gate", "analyze", "delivery",
                 "Run data-quality checks on the analysis outputs and report pass/fail (does not modify data).",
                 ["analysis_table", "district_daily", "districts"], ["quality_report"])
CATALOG.activity("load_outputs", "load", "delivery",
                 "Persist the bulletin, analysis table and estimate into a warehouse and emit a manifest.",
                 ["analysis_table", "district_daily", "aqi_daily", "effect_estimate", "quality_report"],
                 ["warehouse_manifest"])

A_COLS = ["sensor_code", "timestamp", "pm25_ugm3", "pm10_ugm3", "no2_ppb", "rh"]
B_COLS = ["device.name", "device.fw", "device.lat", "device.lon", "obs.ts_local", "obs.pm1_0", "obs.pm2_5_conc",
          "obs.pm10_conc", "obs.rh_pct"]
B_STRING_COLS = {"device.name", "device.fw", "obs.ts_local"}

def _canon_raw(df: pd.DataFrame, cols: list, str_cols: set, prefix: str) -> pd.DataFrame:
    df = df.reindex(columns=cols).reset_index(drop=True)
    out = pd.DataFrame({"_rid": [f"{prefix}{i:07d}" for i in range(len(df))]})
    for c in cols:
        if c in str_cols:
            out[c] = df[c].astype(object).where(df[c].notna(), None).map(lambda v: None if v is None else str(v))
        else:
            out[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    return out

def _sql_path(p) -> str:
    return str(p).replace("'", "''")

# ---- extract_vendor_a -----------------------------------------------------------------------------------
@impl("extract_vendor_a", "pandas_csv", "Bulk-load the CSV with pandas.read_csv.",
      ["File fits in memory."], cost="low", equivalence_class="extract_vendor_a/identity")
def _(inp):
    df = pd.read_csv(Path(inp["source_dir"]) / "vendor_a_readings.csv",
                     dtype={"sensor_code": str, "timestamp": str})
    return {"raw_vendor_a": _canon_raw(df, A_COLS, {"sensor_code", "timestamp"}, "A")}

@impl("extract_vendor_a", "duckdb_csv", "Scan the CSV with DuckDB's vectorized reader (insertion order preserved).",
      ["DuckDB available; insertion order preserved."], cost="low", equivalence_class="extract_vendor_a/identity",
      library="duckdb")
def _(inp):
    _require_optional(duckdb, "duckdb")
    p = _sql_path(Path(inp["source_dir"]) / "vendor_a_readings.csv")
    con = duckdb.connect()
    df = con.execute(f"SELECT * FROM read_csv('{p}', header=true, "
                     f"types={{'sensor_code':'VARCHAR','timestamp':'VARCHAR','rh':'DOUBLE'}})").df()
    con.close()
    return {"raw_vendor_a": _canon_raw(df, A_COLS, {"sensor_code", "timestamp"}, "A")}

@impl("extract_vendor_a", "stdlib_csv_stream", "Stream rows with the csv module (constant memory per row).",
      ["Rows are well-formed; empty strings mean missing."], cost="medium",
      equivalence_class="extract_vendor_a/identity", library="stdlib")
def _(inp):
    cols = {c: [] for c in A_COLS}
    with open(Path(inp["source_dir"]) / "vendor_a_readings.csv", newline="", encoding="utf-8") as f:
        r = csv.DictReader(f)
        for row in r:
            for c in A_COLS:
                v = row.get(c, "")
                if c in ("sensor_code", "timestamp"):
                    cols[c].append(v)
                else:
                    cols[c].append(float(v) if v not in ("", None) else np.nan)
    return {"raw_vendor_a": _canon_raw(pd.DataFrame(cols), A_COLS, {"sensor_code", "timestamp"}, "A")}

# ---- extract_vendor_b -----------------------------------------------------------------------------------
def _flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out

@impl("extract_vendor_b", "json_normalize", "Parse all lines, then flatten with pandas.json_normalize.",
      ["File fits in memory."], cost="low", equivalence_class="extract_vendor_b/identity")
def _(inp):
    with open(Path(inp["source_dir"]) / "vendor_b_readings.jsonl", encoding="utf-8") as f:
        recs = [json.loads(line) for line in f if line.strip()]
    df = pd.json_normalize(recs, sep=".")
    return {"raw_vendor_b": _canon_raw(df, B_COLS, B_STRING_COLS, "B")}

@impl("extract_vendor_b", "stream_flatten", "Stream line by line and flatten nested objects recursively.",
      ["Each line is one JSON object."], cost="medium", equivalence_class="extract_vendor_b/identity", library="stdlib")
def _(inp):
    cols: dict = {}
    n = 0
    with open(Path(inp["source_dir"]) / "vendor_b_readings.jsonl", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            flat = _flatten(json.loads(line))
            for k in set(cols) | set(flat):
                cols.setdefault(k, [None] * n).append(flat.get(k))
            n += 1
    return {"raw_vendor_b": _canon_raw(pd.DataFrame(cols), B_COLS, B_STRING_COLS, "B")}

@impl("extract_vendor_b", "duckdb_read_json", "Use DuckDB read_json with schema inference, then unnest STRUCT fields.",
      ["DuckDB infers a consistent schema; insertion order preserved."], cost="low",
      equivalence_class="extract_vendor_b/identity", library="duckdb")
def _(inp):
    _require_optional(duckdb, "duckdb")
    p = _sql_path(Path(inp["source_dir"]) / "vendor_b_readings.jsonl")
    con = duckdb.connect()
    desc = con.execute(f"DESCRIBE SELECT * FROM read_json('{p}', format='newline_delimited')").df()
    sel = []
    for _, r in desc.iterrows():
        col, typ = r["column_name"], r["column_type"]
        m = re.match(r"STRUCT\((.*)\)$", typ)
        fields = re.findall(r'"?(\w+)"?\s+([A-Z]+[A-Z0-9_]*)', m.group(1)) if m else []
        for fname, ftyp in fields:
            expr = f'"{col}"."{fname}"'
            if ftyp in ("TIMESTAMP", "DATE", "TIME", "VARCHAR", "JSON"):
                expr = f"CAST({expr} AS VARCHAR)"
            sel.append(f'{expr} AS "{col}.{fname}"')
    df = con.execute(f"SELECT {', '.join(sel)} FROM read_json('{p}', format='newline_delimited')").df()
    con.close()
    return {"raw_vendor_b": _canon_raw(df, B_COLS, B_STRING_COLS, "B")}

# ---- extract_reference ----------------------------------------------------------------------------------
def _canon_reference(reg, wx, wst, adm):
    reg = reg[["station_id", "name", "vendor", "lat", "lon", "commissioned"]].copy()
    for c in ["station_id", "name", "vendor", "commissioned"]:
        reg[c] = reg[c].astype(str)
    reg[["lat", "lon"]] = reg[["lat", "lon"]].astype(float)
    reg.insert(0, "_rid", "R:" + reg["station_id"])
    wx = wx[["station", "timestamp_utc", "temp_c", "rh"]].copy().reset_index(drop=True)
    wx["station"] = wx["station"].astype(str); wx["timestamp_utc"] = wx["timestamp_utc"].astype(str)
    wx[["temp_c", "rh"]] = wx[["temp_c", "rh"]].astype(float)
    wx.insert(0, "_rid", [f"WX{i:07d}" for i in range(len(wx))])
    wst = wst[["station", "lat", "lon"]].copy(); wst["station"] = wst["station"].astype(str)
    wst[["lat", "lon"]] = wst[["lat", "lon"]].astype(float)
    adm = adm[["date", "hospital_id", "district_name", "respiratory_admissions"]].copy().reset_index(drop=True)
    for c in ["date", "hospital_id", "district_name"]:
        adm[c] = adm[c].astype(str)
    adm["respiratory_admissions"] = adm["respiratory_admissions"].astype(int)
    adm.insert(0, "_rid", [f"HA{i:06d}" for i in range(len(adm))])
    return reg, wx, wst, adm

def _read_json_files(src):
    districts = json.loads((src / "districts.geojson").read_text(encoding="utf-8"))
    meta = json.loads((src / "vendor_metadata.json").read_text(encoding="utf-8"))
    return districts, meta

@impl("extract_reference", "pandas_readers", "pandas.read_csv for tables, json module for GeoJSON/metadata.",
      ["Files fit in memory."], cost="low", equivalence_class="extract_reference/identity")
def _(inp):
    src = Path(inp["source_dir"])
    reg = pd.read_csv(src / "station_registry.csv", dtype=str, keep_default_na=False)
    wx = pd.read_csv(src / "weather_hourly.csv", dtype={"station": str, "timestamp_utc": str})
    wst = pd.read_csv(src / "weather_stations.csv")
    adm = pd.read_csv(src / "hospital_admissions.csv", dtype={"date": str, "hospital_id": str, "district_name": str},
                      keep_default_na=False)
    reg, wx, wst, adm = _canon_reference(reg, wx, wst, adm)
    districts, meta = _read_json_files(src)
    return {"station_registry": reg, "districts": districts, "weather_hourly": wx, "weather_stations": wst,
            "hospital_admissions": adm, "vendor_metadata": meta}

@impl("extract_reference", "duckdb_readers", "DuckDB read_csv for tables, json module for GeoJSON/metadata.",
      ["DuckDB available; CSV values are not trimmed."], cost="low", equivalence_class="extract_reference/identity",
      library="duckdb")
def _(inp):
    _require_optional(duckdb, "duckdb")
    src = Path(inp["source_dir"])
    con = duckdb.connect()
    q = lambda f, types: con.execute(f"SELECT * FROM read_csv('{_sql_path(src / f)}', header=true, types={types})").df()
    reg = q("station_registry.csv", "{'station_id':'VARCHAR','name':'VARCHAR','vendor':'VARCHAR','commissioned':'VARCHAR'}")
    wx = q("weather_hourly.csv", "{'station':'VARCHAR','timestamp_utc':'VARCHAR','temp_c':'DOUBLE','rh':'DOUBLE'}")
    wst = q("weather_stations.csv", "{'station':'VARCHAR'}")
    adm = q("hospital_admissions.csv", "{'date':'VARCHAR','hospital_id':'VARCHAR','district_name':'VARCHAR'}")
    con.close()
    reg, wx, wst, adm = _canon_reference(reg, wx, wst, adm)
    districts, meta = _read_json_files(src)
    return {"station_registry": reg, "districts": districts, "weather_hourly": wx, "weather_stations": wst,
            "hospital_admissions": adm, "vendor_metadata": meta}

CANON_COLS = ["station_ref", "ts_raw", "pm25", "pm10", "no2", "rh", "device_fw", "device_lat", "device_lon"]
CANON_STR = {"station_ref", "ts_raw", "device_fw"}
CURATED_MAPPING = {
    "vendor_a": {"station_ref": "sensor_code", "ts_raw": "timestamp", "pm25": "pm25_ugm3", "pm10": "pm10_ugm3",
                 "no2": "no2_ppb", "rh": "rh"},
    "vendor_b": {"station_ref": "device.name", "ts_raw": "obs.ts_local", "pm25": "obs.pm2_5_conc",
                 "pm10": "obs.pm10_conc", "rh": "obs.rh_pct", "device_fw": "device.fw", "device_lat": "device.lat",
                 "device_lon": "device.lon"},
}
CANON_SYNONYMS = {
    "station_ref": ["station", "sensor", "device", "site", "name", "code"],
    "ts_raw": ["timestamp", "ts", "time", "datetime"],
    "pm25": ["pm25", "pm2_5", "pm_2_5", "fine_particulate"],
    "pm10": ["pm10", "pm_10", "coarse_particulate"],
    "no2": ["no2", "nitrogen_dioxide"],
    "rh": ["rh", "humidity", "relative_humidity"],
    "device_fw": ["fw", "firmware", "firmware_version"],
    "device_lat": ["lat", "latitude"],
    "device_lon": ["lon", "lng", "longitude"],
}
_QUALIFIER_TOKENS = {"ugm3", "mgm3", "conc", "ppb", "pct", "local", "utc", "value", "avg", "raw"}

def _norm_colname(c: str) -> str:
    last = c.split(".")[-1].lower()
    toks = [t for t in re.split(r"[^a-z0-9]+", last) if t and t not in _QUALIFIER_TOKENS]
    return "".join(toks)

def _apply_mapping(df: pd.DataFrame, mapping: dict, source: str) -> pd.DataFrame:
    out = pd.DataFrame({"_rid": df["_rid"].values, "source": source})
    for c in CANON_COLS:
        src = mapping.get(c)
        if src is not None and src in df.columns:
            out[c] = df[src].values
        else:
            out[c] = None if c in CANON_STR else np.nan
    for c in CANON_COLS:
        if c in CANON_STR:
            out[c] = out[c].astype(object).where(pd.notna(out[c]), None)
        else:
            out[c] = pd.to_numeric(out[c], errors="coerce").astype(float)
    return out

@impl("harmonize_schema", "curated_mapping", "Apply a hand-curated column mapping for each known vendor.",
      ["Vendors and their schemas are known in advance; mapping is up to date."], cost="low")
def _(inp):
    a = _apply_mapping(inp["raw_vendor_a"], CURATED_MAPPING["vendor_a"], "vendor_a")
    b = _apply_mapping(inp["raw_vendor_b"], CURATED_MAPPING["vendor_b"], "vendor_b")
    return {"readings_harmonized": pd.concat([a, b], ignore_index=True), "schema_mapping": CURATED_MAPPING,
            "_diagnostics": {"unmapped_columns": {
                "vendor_a": sorted(set(A_COLS) - set(CURATED_MAPPING["vendor_a"].values())),
                "vendor_b": sorted(set(B_COLS) - set(CURATED_MAPPING["vendor_b"].values()))}}}

@impl("harmonize_schema", "similarity_mapping",
      "Automatically match source columns to canonical fields by normalized-name string similarity "
      "(greedy, best score first; unit/qualifier suffixes are stripped).",
      ["Column names are descriptive.", "No two source columns normalize to the same token."], cost="low",
      params={"min_score": {"default": 0.7, "type": "float", "description": "Minimum similarity to accept a match."}})
def _(inp, min_score=0.7):
    mapping, scores = {}, {}
    for source, df in (("vendor_a", inp["raw_vendor_a"]), ("vendor_b", inp["raw_vendor_b"])):
        cand = [c for c in df.columns if not c.startswith("_")]
        normed = {c: _norm_colname(c) for c in cand}
        used, m, sc = set(), {}, {}
        for canon in CANON_COLS:
            syns = [s.replace("_", "") for s in CANON_SYNONYMS[canon]]
            best, best_s = None, 0.0
            for c in cand:                                      # ties resolved by source column order
                if c in used:
                    continue
                s = max(difflib.SequenceMatcher(None, normed[c], syn).ratio() for syn in syns)
                if s > best_s:
                    best, best_s = c, s
            if best is not None and best_s >= min_score:
                m[canon] = best; sc[canon] = round(best_s, 3); used.add(best)
        mapping[source], scores[source] = m, sc
    a = _apply_mapping(inp["raw_vendor_a"], mapping["vendor_a"], "vendor_a")
    b = _apply_mapping(inp["raw_vendor_b"], mapping["vendor_b"], "vendor_b")
    return {"readings_harmonized": pd.concat([a, b], ignore_index=True), "schema_mapping": mapping,
            "_diagnostics": {"match_scores": scores}}

# ---- normalize_units ------------------------------------------------------------------------------------
UNIT_TO_UGM3 = {"ug/m3": 1.0, "µg/m3": 1.0, "mg/m3": 1000.0, "ng/m3": 0.001}
NO2_PPB_TO_UGM3 = 1.88          # at 25 °C, 1 atm

def _declared_factor(meta, mapping, source, canon):
    src_col = mapping.get(source, {}).get(canon)
    units = meta.get(source, {}).get("units", {})
    # metadata keys may be the flattened name ("obs.pm2_5_conc") or the leaf name ("pm2_5_conc")
    unit = (units.get(src_col) or units.get(src_col.split(".")[-1])) if src_col else None
    if canon == "no2":
        return {"ppb": NO2_PPB_TO_UGM3, "ug/m3": 1.0}.get(unit, 1.0)
    return UNIT_TO_UGM3.get(unit, 1.0)

def _apply_pm_factor(df, factor):
    df = df.copy()
    df["pm_unit_factor"] = factor.astype(float)
    df["pm25"] = df["pm25"] * df["pm_unit_factor"]
    df["pm10"] = df["pm10"] * df["pm_unit_factor"]
    return df

def _apply_gas_factor(df, meta, mapping):
    df = df.copy()
    f = df["source"].map(lambda s: _declared_factor(meta, mapping, s, "no2")).astype(float)
    df["no2"] = df["no2"] * f
    return df

@impl("normalize_units", "metadata_declared", "Convert using the units declared in each vendor's metadata file.",
      ["Vendor metadata is accurate and current for every device."], cost="low")
def _(inp):
    df, meta, mapping = inp["readings_harmonized"], inp["vendor_metadata"], inp["schema_mapping"]
    factor = df["source"].map(lambda s: _declared_factor(meta, mapping, s, "pm25"))
    df = _apply_gas_factor(_apply_pm_factor(df, factor), meta, mapping)
    return {"readings_units": df,
            "_diagnostics": {"pm_factor_by_source": df.groupby("source")["pm_unit_factor"].first().to_dict()}}

@impl("normalize_units", "magnitude_inference",
      "Infer the PM unit per station-day from value magnitudes (median below threshold -> mg/m3); gases from metadata.",
      ["Ambient PM2.5 in ug/m3 is rarely below the threshold for a full day.",
       "Units are constant within a station-day."], cost="low",
      params={"threshold": {"default": 1.0, "type": "float", "description": "Daily median below this is treated as mg/m3."}})
def _(inp, threshold=1.0):
    df, meta, mapping = inp["readings_harmonized"], inp["vendor_metadata"], inp["schema_mapping"]
    day = df["ts_raw"].astype(str).str[:10]
    med = df.groupby([df["source"], df["station_ref"], day])["pm25"].transform("median")
    factor = pd.Series(np.where(med < threshold, 1000.0, 1.0), index=df.index)
    df = _apply_gas_factor(_apply_pm_factor(df, factor), meta, mapping)
    conv = df[df["pm_unit_factor"] > 1].groupby("station_ref").size().to_dict()
    return {"readings_units": df, "_diagnostics": {"rows_converted_mg_to_ug_by_station": conv}}

@impl("normalize_units", "changelog_aware",
      "Use declared units, but override them per firmware version when the vendor changelog announces a unit change.",
      ["Changelog notes follow the pattern 'reported in <unit>'.", "Device firmware is present in the data."],
      cost="low")
def _(inp):
    df, meta, mapping = inp["readings_harmonized"], inp["vendor_metadata"], inp["schema_mapping"]
    factor = df["source"].map(lambda s: _declared_factor(meta, mapping, s, "pm25")).astype(float)
    overrides = {}
    for source, m in meta.items():
        for entry in m.get("changelog", []):
            hit = re.search(r"reported in\s+([a-zµ]+/m3)", entry.get("note", ""), flags=re.I)
            if hit:
                overrides[(source, str(entry["fw"]))] = UNIT_TO_UGM3.get(hit.group(1).lower(), 1.0)
    for (source, fw), f in overrides.items():
        fw_num = pd.to_numeric(df["device_fw"], errors="coerce")
        sel = (df["source"] == source) & (fw_num >= float(fw))
        factor[sel] = f
    df = _apply_gas_factor(_apply_pm_factor(df, factor), meta, mapping)
    return {"readings_units": df, "_diagnostics": {"firmware_overrides": {f"{s}@fw>={fw}": f for (s, fw), f in overrides.items()}}}

# ---- normalize_timestamps ---------------------------------------------------------------------------------
_TZ_SUFFIX = re.compile(r"(?:Z|[+-]\d{2}:?\d{2})$")

def _parse_ts(df, naive_offsets_h: dict, naive_tz: dict):
    """Return UTC-naive timestamps. naive strings use either a fixed hour offset or an IANA tz per source."""
    out = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns]")
    for source, idx in df.groupby("source").groups.items():
        s = df.loc[idx, "ts_raw"].astype(str)
        aware = s.str.contains(_TZ_SUFFIX)
        if aware.any():
            parsed = pd.to_datetime(s[aware], utc=True, format="ISO8601", errors="coerce")
            out.loc[parsed.index] = parsed.dt.tz_localize(None).astype("datetime64[ns]")
        naive = s[~aware]
        if len(naive):
            parsed = pd.to_datetime(naive, errors="coerce")
            if source in naive_tz:
                parsed = parsed.dt.tz_localize(naive_tz[source], ambiguous="NaT", nonexistent="NaT") \
                               .dt.tz_convert("UTC").dt.tz_localize(None)
            else:
                parsed = parsed - pd.Timedelta(hours=naive_offsets_h.get(source, 0))
            out.loc[parsed.index] = parsed.astype("datetime64[ns]")
    return out

def _finish_time(df, ts):
    df = df.copy()
    df["ts_utc"] = ts
    bad = df["ts_utc"].isna()
    return df.loc[~bad].reset_index(drop=True), {"unparseable_rows": int(bad.sum()),
                                                 "dropped_rids": df.loc[bad, "_rid"].tolist()}

@impl("normalize_timestamps", "assume_utc", "Parse timestamps; strings without an offset are taken as UTC.",
      ["All sources report UTC unless they carry an explicit offset."], cost="low")
def _(inp):
    df = inp["readings_units"]
    out, diag = _finish_time(df, _parse_ts(df, {}, {}))
    return {"readings_timed": out, "_diagnostics": diag}

@impl("normalize_timestamps", "metadata_timezone",
      "Localize offset-less timestamps with the IANA time zone declared in vendor metadata, then convert to UTC.",
      ["Vendor metadata declares the correct time zone for offset-less timestamps."], cost="low")
def _(inp):
    df, meta = inp["readings_units"], inp["vendor_metadata"]
    tzs = {s: m["timezone"] for s, m in meta.items() if m.get("timezone") and m["timezone"] != "UTC"}
    out, diag = _finish_time(df, _parse_ts(df, {}, tzs))
    diag["timezones_applied"] = tzs
    return {"readings_timed": out, "_diagnostics": diag}

@impl("normalize_timestamps", "diurnal_alignment",
      "Infer each offset-less source's UTC offset by aligning its hour-of-day PM2.5 profile with sources that carry "
      "explicit offsets (max cross-correlation).",
      ["Sources share the same diurnal pollution cycle.", "At least one source has explicit offsets."], cost="medium",
      params={"max_shift_h": {"default": 12, "type": "int", "description": "Search window for the offset (hours)."}})
def _(inp, max_shift_h=12):
    df = inp["readings_units"]
    s = df["ts_raw"].astype(str)
    aware = s.str.contains(_TZ_SUFFIX)
    ref_ts = pd.to_datetime(s[aware], utc=True, format="ISO8601", errors="coerce").dt.tz_localize(None)
    ref_prof = df.loc[aware, "pm25"].groupby(ref_ts.dt.hour.values).median().reindex(range(24))
    offsets, corr = {}, {}
    for source in df.loc[~aware, "source"].unique():
        sel = (~aware) & (df["source"] == source)
        ts = pd.to_datetime(s[sel], errors="coerce")
        vals = df.loc[sel, "pm25"]
        prof = vals.groupby(ts.dt.hour.values).median().reindex(range(24))
        best_k, best_r = 0, -np.inf
        for k in range(-max_shift_h, max_shift_h + 1):        # local = utc - k  ->  utc = local + k
            shifted = prof.reindex([(h - k) % 24 for h in range(24)]).values
            r = np.corrcoef(shifted, ref_prof.values)[0, 1]
            if r > best_r:
                best_k, best_r = k, r
        offsets[source] = -best_k          # stored as hours to subtract (utc = local - offset)
        corr[source] = round(float(best_r), 3)
    out, diag = _finish_time(df, _parse_ts(df, offsets, {}))
    diag.update({"inferred_utc_offset_h": {k: v for k, v in offsets.items()}, "alignment_corr": corr})
    return {"readings_timed": out, "_diagnostics": diag}

_GENERIC_TOKENS = {"estacao", "est", "station", "estacion", "sensor"}

def _clean_name(s):
    return " ".join(t for t in norm_text(s).split() if t not in _GENERIC_TOKENS)

def _ref_table(df):
    g = df.groupby(["source", "station_ref"], dropna=False)
    return g.agg(n=("_rid", "size"), lat=("device_lat", "median"), lon=("device_lon", "median")).reset_index()

def _finish_resolution(df, ref_map: dict, method: str):
    df = df.copy()
    key = list(zip(df["source"], df["station_ref"]))
    df["station_id"] = [ref_map.get(k) for k in key]
    unresolved = df["station_id"].isna()
    diag = {"method": method,
            "mapping": {f"{s}|{r}": v for (s, r), v in ref_map.items()},
            "unresolved_refs": df.loc[unresolved].groupby("station_ref").size().to_dict(),
            "dropped_rows": int(unresolved.sum()), "dropped_rids": df.loc[unresolved, "_rid"].tolist()}
    return {"readings_resolved": df.loc[~unresolved].reset_index(drop=True), "_diagnostics": diag}

@impl("resolve_stations", "normalized_key_match",
      "Exact match after conservative normalization (accents, case, punctuation) against registry ids and names.",
      ["Vendor references equal a registry id or name up to formatting."], cost="low")
def _(inp):
    df, reg = inp["readings_timed"], inp["station_registry"]
    keys = {}
    for _, r in reg.iterrows():
        keys[norm_text(r["station_id"])] = r["station_id"]
        keys[norm_text(r["name"])] = r["station_id"]
    ref_map = {}
    for _, r in _ref_table(df).iterrows():
        sid = keys.get(norm_text(r["station_ref"]))
        if sid:
            ref_map[(r["source"], r["station_ref"])] = sid
    return _finish_resolution(df, ref_map, "normalized_key_match")

@impl("resolve_stations", "fuzzy_name_match",
      "Best string-similarity match (difflib) against registry ids and names after removing generic tokens.",
      ["The most similar registry entry is the right one.", "No near-duplicate names in the registry."], cost="low",
      params={"min_score": {"default": 0.6, "type": "float", "description": "Minimum similarity to accept."}})
def _(inp, min_score=0.6):
    df, reg = inp["readings_timed"], inp["station_registry"]
    cands = [(r["station_id"], _clean_name(r["station_id"])) for _, r in reg.iterrows()] + \
            [(r["station_id"], _clean_name(r["name"])) for _, r in reg.iterrows()]
    ref_map, scores = {}, {}
    for _, r in _ref_table(df).iterrows():
        q = _clean_name(r["station_ref"])
        best, best_s = None, 0.0
        for sid, c in cands:
            s = difflib.SequenceMatcher(None, q, c).ratio()
            if s > best_s:
                best, best_s = sid, s
        if best_s >= min_score:
            ref_map[(r["source"], r["station_ref"])] = best
        scores[r["station_ref"]] = round(best_s, 3)
    out = _finish_resolution(df, ref_map, "fuzzy_name_match")
    out["_diagnostics"]["scores"] = scores
    return out

@impl("resolve_stations", "name_and_geo_match",
      "Shortlist registry entries by name similarity, then pick the closest by device GPS (when available).",
      ["Device GPS is accurate to a few hundred metres.", "Registry coordinates are correct."], cost="medium",
      params={"min_score": {"default": 0.5, "type": "float", "description": "Name similarity for shortlisting."},
              "max_km": {"default": 1.0, "type": "float", "description": "Maximum GPS distance to accept."}})
def _(inp, min_score=0.5, max_km=1.0):
    df, reg = inp["readings_timed"], inp["station_registry"]
    ref_map, dist = {}, {}
    for _, r in _ref_table(df).iterrows():
        q = _clean_name(r["station_ref"])
        scored = []
        for _, s in reg.iterrows():
            sc = max(difflib.SequenceMatcher(None, q, _clean_name(s["name"])).ratio(),
                     difflib.SequenceMatcher(None, q, _clean_name(s["station_id"])).ratio())
            if sc >= min_score:
                scored.append((sc, s["station_id"], s["lat"], s["lon"]))
        if not scored:
            continue
        if pd.notna(r["lat"]) and pd.notna(r["lon"]):
            d = [(haversine_km(r["lat"], r["lon"], la, lo), sid) for _, sid, la, lo in scored]
            dk, sid = min(d)
            if dk <= max_km:
                ref_map[(r["source"], r["station_ref"])] = sid
                dist[r["station_ref"]] = round(float(dk), 3)
        else:
            ref_map[(r["source"], r["station_ref"])] = max(scored)[1]
    out = _finish_resolution(df, ref_map, "name_and_geo_match")
    out["_diagnostics"]["gps_distance_km"] = dist
    return out

# ---- assign_districts -----------------------------------------------------------------------------------
def _polygons(districts):
    return {f["properties"]["district"]: np.array(f["geometry"]["coordinates"][0]) for f in districts["features"]}

def _point_in_polygon(lon, lat, poly):
    inside, n = False, len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]; xj, yj = poly[j]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / (yj - yi + 1e-15) + xi):
            inside = not inside
        j = i
    return inside

def _district_centroids(districts):
    return {k: (p[:-1, 1].mean(), p[:-1, 0].mean()) for k, p in _polygons(districts).items()}   # (lat, lon)

@impl("assign_districts", "nearest_centroid", "Assign each station to the district with the nearest centroid.",
      ["Districts are compact and similar in size."], cost="low")
def _(inp):
    reg, cents = inp["station_registry"], _district_centroids(inp["districts"])
    rows = []
    for _, r in reg.iterrows():
        d = min(cents, key=lambda k: haversine_km(r["lat"], r["lon"], *cents[k]))
        rows.append({"station_id": r["station_id"], "district": d})
    return {"station_districts": pd.DataFrame(rows)}

@impl("assign_districts", "point_in_polygon", "Ray-casting point-in-polygon test against district boundaries.",
      ["Boundaries are valid simple polygons; stations lie inside the study area."], cost="low",
      params={"fallback_nearest": {"default": True, "type": "bool",
                                   "description": "Use the nearest centroid for stations outside all polygons."}})
def _(inp, fallback_nearest=True):
    reg, polys = inp["station_registry"], _polygons(inp["districts"])
    cents = _district_centroids(inp["districts"])
    rows, outside = [], []
    for _, r in reg.iterrows():
        hit = [k for k, p in polys.items() if _point_in_polygon(r["lon"], r["lat"], p)]
        if hit:
            d = hit[0]
        elif fallback_nearest:
            d = min(cents, key=lambda k: haversine_km(r["lat"], r["lon"], *cents[k])); outside.append(r["station_id"])
        else:
            d = None; outside.append(r["station_id"])
        rows.append({"station_id": r["station_id"], "district": d})
    return {"station_districts": pd.DataFrame(rows), "_diagnostics": {"outside_all_polygons": outside}}

def _dedup_finish(df, keep_mask, cluster_first_rid):
    dropped = df.loc[~keep_mask]
    dup_map = dict(zip(dropped["_rid"], cluster_first_rid[~keep_mask]))
    return {"readings_dedup": df.loc[keep_mask].reset_index(drop=True),
            "_diagnostics": {"dropped_rows": int((~keep_mask).sum()), "duplicate_of": dup_map}}

@impl("deduplicate", "exact_key", "Drop readings with identical (station_id, ts_utc), keeping the first.",
      ["Retransmissions repeat the exact timestamp."], cost="low")
def _(inp):
    df = inp["readings_resolved"].sort_values(["station_id", "ts_utc", "_rid"]).reset_index(drop=True)
    first = df.groupby(["station_id", "ts_utc"])["_rid"].transform("first")
    keep = ~df.duplicated(["station_id", "ts_utc"], keep="first")
    return _dedup_finish(df, keep.values, first.values)

@impl("deduplicate", "time_window",
      "Readings of the same station within a tolerance window form one cluster; keep the earliest.",
      ["A station never produces two genuine readings within the window."], cost="low",
      params={"tolerance_s": {"default": 120, "type": "int", "description": "Cluster window in seconds."}})
def _(inp, tolerance_s=120):
    df = inp["readings_resolved"].sort_values(["station_id", "ts_utc", "_rid"]).reset_index(drop=True)
    gap = df.groupby("station_id")["ts_utc"].diff().dt.total_seconds()
    new_cluster = gap.isna() | (gap > tolerance_s)
    cid = new_cluster.cumsum()
    first = df.groupby(cid)["_rid"].transform("first")
    keep = new_cluster.values
    return _dedup_finish(df, keep, first.values)

@impl("deduplicate", "time_value_window",
      "Like time_window, but readings are duplicates only if their PM2.5 values also agree within a tolerance.",
      ["Retransmissions keep (approximately) the same value."], cost="medium",
      params={"tolerance_s": {"default": 120, "type": "int", "description": "Cluster window in seconds."},
              "value_tol": {"default": 1.0, "type": "float", "description": "Max |delta PM2.5| (ug/m3)."}})
def _(inp, tolerance_s=120, value_tol=1.0):
    df = inp["readings_resolved"].sort_values(["station_id", "ts_utc", "_rid"]).reset_index(drop=True)
    st, ts, pm, rid = df["station_id"].values, df["ts_utc"].values, df["pm25"].values, df["_rid"].values
    keep = np.ones(len(df), dtype=bool)
    first = rid.copy()
    last_kept = {}
    for i in range(len(df)):
        j = last_kept.get(st[i])
        if j is not None and (ts[i] - ts[j]) / np.timedelta64(1, "s") <= tolerance_s and \
                (np.isnan(pm[i]) or np.isnan(pm[j]) or abs(pm[i] - pm[j]) <= value_tol):
            keep[i] = False
            first[i] = rid[j]
        else:
            last_kept[st[i]] = i
    return _dedup_finish(df, keep, first)

# ---- detect_outliers ------------------------------------------------------------------------------------
def _flatline_mask(df, min_len):
    d = df.sort_values(["station_id", "ts_utc"])
    same = d["pm25"].eq(d.groupby("station_id")["pm25"].shift())
    run_id = (~same).cumsum()
    run_len = d.groupby(run_id)["pm25"].transform("size")
    return (run_len >= min_len).reindex(df.index).fillna(False).values

def _outlier_finish(df, flag, reason):
    flagged = df.loc[flag]
    reasons = dict(zip(flagged["_rid"], np.asarray(reason, dtype=object)[flag]))
    return {"readings_clean": df.loc[~flag].reset_index(drop=True),
            "_diagnostics": {"flagged_rows": int(flag.sum()), "flagged": reasons,
                             "flagged_by_station": flagged.groupby("station_id").size().to_dict()}}

@impl("detect_outliers", "global_zscore", "Flag readings whose global z-score of PM2.5 exceeds a threshold.",
      ["Valid readings are approximately normal; anomalies are rare and extreme."], cost="low",
      params={"z": {"default": 3.0, "type": "float", "description": "z-score threshold."}})
def _(inp, z=3.0):
    df = inp["readings_dedup"].reset_index(drop=True)
    zs = (df["pm25"] - df["pm25"].mean()) / df["pm25"].std()
    flag = (zs.abs() > z).values | df["pm25"].isna().values | (df["pm25"] < 0).values
    return _outlier_finish(df, flag, np.where(flag, "global_z", ""))

@impl("detect_outliers", "iqr_per_station", "Tukey fences on each station's PM2.5 distribution.",
      ["Each station's valid readings share one distribution."], cost="low",
      params={"k": {"default": 1.5, "type": "float", "description": "IQR multiplier."}})
def _(inp, k=1.5):
    df = inp["readings_dedup"].reset_index(drop=True)
    g = df.groupby("station_id")["pm25"]
    q1, q3 = g.transform(lambda s: s.quantile(0.25)), g.transform(lambda s: s.quantile(0.75))
    iqr = q3 - q1
    flag = ((df["pm25"] < q1 - k * iqr) | (df["pm25"] > q3 + k * iqr) | df["pm25"].isna()).values
    return _outlier_finish(df, flag, np.where(flag, "iqr", ""))

@impl("detect_outliers", "hampel_rolling",
      "Per-station Hampel filter (rolling median +- n*MAD) plus stuck-sensor (flatline) detection.",
      ["Faults are short relative to the window; genuine changes are gradual."], cost="medium",
      params={"window": {"default": 7, "type": "int", "description": "Rolling window (readings)."},
              "n_sigmas": {"default": 3.0, "type": "float", "description": "Threshold in robust sigmas."},
              "min_abs": {"default": 3.0, "type": "float", "description": "Minimum absolute deviation (ug/m3)."},
              "flatline_len": {"default": 6, "type": "int", "description": "Identical consecutive values to flag."}})
def _(inp, window=7, n_sigmas=3.0, min_abs=3.0, flatline_len=6):
    df = inp["readings_dedup"].sort_values(["station_id", "ts_utc"]).reset_index(drop=True)
    g = df.groupby("station_id")["pm25"]
    med = g.transform(lambda s: s.rolling(window, center=True, min_periods=3).median())
    dev = (df["pm25"] - med).abs()
    mad = dev.groupby(df["station_id"]).transform(lambda s: s.rolling(window, center=True, min_periods=3).median())
    spike = (dev > np.maximum(n_sigmas * 1.4826 * mad, min_abs)).values
    flat = _flatline_mask(df, flatline_len)
    flag = spike | flat | df["pm25"].isna().values
    reason = np.where(spike, "hampel_spike", np.where(flat, "flatline", np.where(flag, "missing", "")))
    return _outlier_finish(df, flag, reason)

@impl("detect_outliers", "isolation_forest",
      "Multivariate Isolation Forest on (PM2.5, PM10, hour of day).",
      ["Anomalies are few and different; the contamination rate is known."], cost="high", library="scikit-learn",
      params={"contamination": {"default": 0.01, "type": "float", "description": "Expected anomaly fraction."},
              "random_state": {"default": 0, "type": "int", "description": "Seed."}})
def _(inp, contamination=0.01, random_state=0):
    _require_optional(IsolationForest, "scikit-learn")
    df = inp["readings_dedup"].reset_index(drop=True)
    X = np.column_stack([df["pm25"].fillna(df["pm25"].median()),
                         df["pm10"].fillna(df["pm25"] * 1.7).fillna(df["pm25"].median() * 1.7),
                         df["ts_utc"].dt.hour])
    pred = IsolationForest(n_estimators=100, contamination=contamination, random_state=random_state).fit_predict(X)
    flag = (pred == -1) | df["pm25"].isna().values
    return _outlier_finish(df, flag, np.where(flag, "isolation_forest", ""))

@impl("detect_outliers", "spatial_consensus",
      "Compare each reading with the cross-station median of the same hour; flag only readings that disagree with "
      "the network (city-wide episodes are kept). Also flags flatlines.",
      ["Stations observe a shared regional signal.", "At least min_stations report in each hour."], cost="medium",
      params={"k": {"default": 4.0, "type": "float", "description": "Threshold in robust sigmas across stations."},
              "min_abs": {"default": 10.0, "type": "float", "description": "Minimum absolute deviation (ug/m3)."},
              "min_stations": {"default": 4, "type": "int", "description": "Minimum reporting stations per hour."},
              "flatline_len": {"default": 6, "type": "int", "description": "Identical consecutive values to flag."}})
def _(inp, k=4.0, min_abs=10.0, min_stations=4, flatline_len=6):
    df = inp["readings_dedup"].reset_index(drop=True)
    hour = df["ts_utc"].dt.floor("h")
    st_hour = df.groupby([hour, df["station_id"]])["pm25"].mean().rename("v").reset_index()
    st_hour.columns = ["hour", "station_id", "v"]
    agg = st_hour.groupby("hour")["v"].agg(med="median", n="size")
    st_hour = st_hour.join(agg, on="hour")
    st_hour["absdev"] = (st_hour["v"] - st_hour["med"]).abs()
    mad = st_hour.groupby("hour")["absdev"].median().rename("mad")
    agg = agg.join(mad)
    joined = pd.DataFrame({"hour": hour}).join(agg, on="hour")
    dev = (df["pm25"] - joined["med"]).abs()
    thr = np.maximum(k * 1.4826 * joined["mad"], min_abs)
    spike = ((dev > thr) & (joined["n"] >= min_stations)).values
    flat = _flatline_mask(df, flatline_len)
    flag = spike | flat | df["pm25"].isna().values
    reason = np.where(spike, "disagrees_with_network", np.where(flat, "flatline", np.where(flag, "missing", "")))
    return _outlier_finish(df, flag, reason)

# ---- resample_and_impute --------------------------------------------------------------------------------
def _hour_tag(ts: pd.Series) -> pd.Series:
    """Fast 'YYYYmmddHH' formatting of hourly timestamps."""
    return pd.Series(ts.values.astype("datetime64[h]").astype(str), index=ts.index).str.replace(r"[-T]", "", regex=True)

def _hourly_observed(df):
    d = df[["station_id", "ts_utc", "_rid", "pm25", "pm10", "no2"]].copy()
    d["hour_utc"] = d["ts_utc"].dt.floor("h")
    d = d.sort_values(["station_id", "hour_utc", "_rid"], kind="mergesort").reset_index(drop=True)
    starts = np.flatnonzero((d["station_id"].ne(d["station_id"].shift()) | d["hour_utc"].ne(d["hour_utc"].shift())).values)
    src = [";".join(x) for x in np.split(d["_rid"].to_numpy(dtype=object), starts[1:])]
    out = d.groupby(["station_id", "hour_utc"], sort=True).agg(
        pm25=("pm25", "mean"), pm10=("pm10", "mean"), no2=("no2", "mean"), n_readings=("_rid", "size")).reset_index()
    out["_src"] = src
    out["imputed"] = False
    out["_rid"] = "H:" + out["station_id"] + ":" + _hour_tag(out["hour_utc"])
    return out

def _full_grid(obs):
    hours = pd.date_range(obs["hour_utc"].min(), obs["hour_utc"].max(), freq="h")
    grid = pd.MultiIndex.from_product([sorted(obs["station_id"].unique()), hours], names=["station_id", "hour_utc"])
    return obs.set_index(["station_id", "hour_utc"]).reindex(grid).reset_index()

def _gap_lengths(isna: pd.Series, station: pd.Series) -> pd.Series:
    run = (isna != isna.groupby(station).shift()).cumsum()
    return isna.groupby(run).transform("size").where(isna, 0)

def _finish_hourly(full, method):
    full = full.copy()
    miss = full["_rid"].isna()
    full.loc[miss, "imputed"] = True
    full.loc[miss, "n_readings"] = 0
    full.loc[miss, "_rid"] = "I:" + full.loc[miss, "station_id"] + ":" + _hour_tag(full.loc[miss, "hour_utc"])
    full = full[full["pm25"].notna()].reset_index(drop=True)
    full["imputed"] = full["imputed"].astype(bool)
    full["n_readings"] = full["n_readings"].astype(int)
    cols = ["_rid", "station_id", "hour_utc", "pm25", "pm10", "no2", "n_readings", "imputed", "_src"]
    return {"hourly_station": full[cols],
            "_diagnostics": {"method": method, "imputed_hours": int(full["imputed"].sum()),
                             "imputed_by_station": full[full["imputed"]].groupby("station_id").size().to_dict()}}

def _neighbor_src(full, miss, prev=True, nxt=True):
    rid = full["_rid"].where(~miss)
    p = rid.groupby(full["station_id"]).ffill() if prev else None
    n = rid.groupby(full["station_id"]).bfill() if nxt else None
    if prev and nxt:
        return p.fillna("") + ";" + n.fillna("")
    return p if prev else n

@impl("resample_and_impute", "no_imputation", "Hourly means of observed readings only; missing hours stay missing.",
      ["Downstream aggregation tolerates gaps."], cost="low")
def _(inp):
    return _finish_hourly(_hourly_observed(inp["readings_clean"]), "no_imputation")

@impl("resample_and_impute", "linear_interpolation",
      "Hourly grid; linearly interpolate gaps up to max_gap_h hours (longer gaps stay missing).",
      ["Pollution varies smoothly over short gaps."], cost="low",
      params={"max_gap_h": {"default": 6, "type": "int", "description": "Longest gap to fill (hours)."}})
def _(inp, max_gap_h=6):
    full = _full_grid(_hourly_observed(inp["readings_clean"]))
    miss = full["pm25"].isna()
    gl = _gap_lengths(miss, full["station_id"])
    src = _neighbor_src(full, miss)
    for c in ["pm25", "pm10", "no2"]:
        interp = full.groupby("station_id")[c].transform(lambda s: s.interpolate(limit_area="inside"))
        full[c] = full[c].where(~miss | (gl > max_gap_h), interp)
        full.loc[miss & (gl > max_gap_h), c] = np.nan
    full.loc[miss, "_src"] = src[miss]
    return _finish_hourly(full, "linear_interpolation")

@impl("resample_and_impute", "forward_fill", "Hourly grid; carry the last observation forward for up to limit_h hours.",
      ["Values persist over short periods."], cost="low",
      params={"limit_h": {"default": 24, "type": "int", "description": "Max consecutive hours to fill."}})
def _(inp, limit_h=24):
    full = _full_grid(_hourly_observed(inp["readings_clean"]))
    miss = full["pm25"].isna()
    src = _neighbor_src(full, miss, prev=True, nxt=False)
    for c in ["pm25", "pm10", "no2"]:
        full[c] = full.groupby("station_id")[c].ffill(limit=limit_h)
    full.loc[miss, "_src"] = src[miss]
    return _finish_hourly(full, "forward_fill")

@impl("resample_and_impute", "seasonal_profile",
      "Hourly grid; fill every gap with the station's median for that local hour of day.",
      ["The diurnal profile is stable over the period."], cost="low")
def _(inp):
    full = _full_grid(_hourly_observed(inp["readings_clean"]))
    miss = full["pm25"].isna()
    hod = (full["hour_utc"] - pd.Timedelta(hours=3)).dt.hour
    for c in ["pm25", "pm10", "no2"]:
        prof = full.groupby([full["station_id"], hod])[c].transform("median")
        full[c] = full[c].fillna(prof)
    full.loc[miss, "_src"] = "profile:" + full.loc[miss, "station_id"] + ":" + hod[miss].astype(str)
    return _finish_hourly(full, "seasonal_profile")

def _weather_station_daily(wx, min_hours):
    ts = pd.to_datetime(wx["timestamp_utc"], utc=True, format="ISO8601").dt.tz_localize(None)
    d = wx.assign(date_local=to_local_date(ts)).sort_values("_rid")
    daily = d.groupby(["station", "date_local"]).agg(temp=("temp_c", "mean"), n=("temp_c", "count"),
                                                    _src=("_rid", ";".join)).reset_index()
    return daily[daily["n"] >= min_hours].reset_index(drop=True)

def _weather_finish(rows, method):
    out = pd.DataFrame(rows, columns=["district", "date_local", "temp_mean", "n_stations", "_src"])
    out["date_local"] = pd.to_datetime(out["date_local"])
    out = out.sort_values(["district", "date_local"]).reset_index(drop=True)
    out.insert(0, "_rid", "W:" + out["district"] + ":" + out["date_local"].dt.strftime("%Y%m%d"))
    return {"district_weather_daily": out, "_diagnostics": {"method": method, "rows": len(out),
            "days_by_district": out.groupby("district").size().to_dict()}}

def _station_distances(wst, districts):
    cents = _district_centroids(districts)
    return {k: {r["station"]: float(haversine_km(c[0], c[1], r["lat"], r["lon"])) for _, r in wst.iterrows()}
            for k, c in cents.items()}

@impl("integrate_weather", "nearest_station", "Each district takes the daily mean of its nearest weather station.",
      ["The nearest station has complete records."], cost="low",
      params={"min_hours": {"default": 18, "type": "int", "description": "Min hourly records per station-day."}})
def _(inp, min_hours=18):
    daily = _weather_station_daily(inp["weather_hourly"], min_hours)
    dist = _station_distances(inp["weather_stations"], inp["districts"])
    rows = []
    for k, dd in dist.items():
        st = min(dd, key=dd.get)
        for _, r in daily[daily["station"] == st].iterrows():
            rows.append((k, r["date_local"], r["temp"], 1, r["_src"]))
    return _weather_finish(rows, "nearest_station")

@impl("integrate_weather", "inverse_distance_weighting",
      "Inverse-distance-weighted mean of all stations reporting that day.",
      ["Temperature varies smoothly in space."], cost="low",
      params={"power": {"default": 2.0, "type": "float", "description": "IDW exponent."},
              "min_hours": {"default": 18, "type": "int", "description": "Min hourly records per station-day."}})
def _(inp, power=2.0, min_hours=18):
    daily = _weather_station_daily(inp["weather_hourly"], min_hours)
    dist = _station_distances(inp["weather_stations"], inp["districts"])
    rows = []
    for date, g in daily.groupby("date_local"):
        for k, dd in dist.items():
            w = np.array([1.0 / max(dd[s], 0.05) ** power for s in g["station"]])
            rows.append((k, date, float(np.sum(w * g["temp"].values) / w.sum()), len(g), ";".join(g["_src"])))
    return _weather_finish(rows, "inverse_distance_weighting")

@impl("integrate_weather", "city_mean", "Unweighted mean of all stations reporting that day, same for every district.",
      ["Intra-city temperature differences are negligible."], cost="low",
      params={"min_hours": {"default": 18, "type": "int", "description": "Min hourly records per station-day."}})
def _(inp, min_hours=18):
    daily = _weather_station_daily(inp["weather_hourly"], min_hours)
    names = list(_district_centroids(inp["districts"]))
    rows = []
    for date, g in daily.groupby("date_local"):
        for k in names:
            rows.append((k, date, float(g["temp"].mean()), len(g), ";".join(g["_src"])))
    return _weather_finish(rows, "city_mean")

# ---- integrate_health -----------------------------------------------------------------------------------
def _district_names(districts):
    return [f["properties"]["district"] for f in districts["features"]]

def _health_finish(adm, mapping, method):
    a = adm.assign(district=adm["district_name"].map(mapping))
    unmatched = a["district"].isna()
    m = a[~unmatched].sort_values("_rid")
    out = m.groupby(["district", "date"]).agg(admissions=("respiratory_admissions", "sum"),
                                              n_hospitals=("hospital_id", "nunique"),
                                              _src=("_rid", ";".join)).reset_index()
    out["date_local"] = pd.to_datetime(out["date"])
    out = out.drop(columns="date")
    out.insert(0, "_rid", "O:" + out["district"] + ":" + out["date_local"].dt.strftime("%Y%m%d"))
    out = out[["_rid", "district", "date_local", "admissions", "n_hospitals", "_src"]]
    diag = {"method": method, "name_mapping": {k: v for k, v in mapping.items()},
            "unmatched_names": a[unmatched].groupby("district_name")["respiratory_admissions"].agg(["size", "sum"])
                                           .rename(columns={"size": "rows", "sum": "admissions"}).to_dict("index"),
            "dropped_rids": a.loc[unmatched, "_rid"].tolist()}
    return {"district_admissions_daily": out, "_diagnostics": diag}

@impl("integrate_health", "exact_name_join", "Join hospital district names to the district list by exact string equality.",
      ["Hospital feeds use the official district spelling."], cost="low")
def _(inp):
    names = set(_district_names(inp["districts"]))
    mapping = {n: (n if n in names else None) for n in inp["hospital_admissions"]["district_name"].unique()}
    return _health_finish(inp["hospital_admissions"], mapping, "exact_name_join")

@impl("integrate_health", "normalized_name_join",
      "Join after normalizing accents, case, punctuation and whitespace.",
      ["Spelling variants differ only in formatting (not abbreviations)."], cost="low")
def _(inp):
    names = {norm_text(n): n for n in _district_names(inp["districts"])}
    mapping = {n: names.get(norm_text(n)) for n in inp["hospital_admissions"]["district_name"].unique()}
    return _health_finish(inp["hospital_admissions"], mapping, "normalized_name_join")

@impl("integrate_health", "fuzzy_name_join",
      "Map each hospital district name to the most similar district name (difflib on normalized text).",
      ["Every hospital belongs to a study district.", "The most similar name is the right district."], cost="low",
      params={"min_score": {"default": 0.6, "type": "float", "description": "Minimum similarity to accept."}})
def _(inp, min_score=0.6):
    names = _district_names(inp["districts"])
    mapping = {}
    for n in inp["hospital_admissions"]["district_name"].unique():
        sc = [(difflib.SequenceMatcher(None, norm_text(n), norm_text(d)).ratio(), d) for d in names]
        s, d = max(sc)
        mapping[n] = d if s >= min_score else None
    return _health_finish(inp["hospital_admissions"], mapping, "fuzzy_name_join")

def _daily_finish(out, method):
    out = out.sort_values(["district", "date_local"]).reset_index(drop=True)
    out["date_local"] = pd.to_datetime(out["date_local"]).astype("datetime64[ns]")
    out.insert(0, "_rid", "D:" + out["district"] + ":" + out["date_local"].dt.strftime("%Y%m%d"))
    cols = ["_rid", "district", "date_local", "pm25", "pm10", "no2", "n_station_hours", "n_stations",
            "frac_imputed", "_src"]
    out["n_station_hours"] = out["n_station_hours"].astype(int)
    out["n_stations"] = out["n_stations"].astype(int)
    return {"district_daily": out[cols], "_diagnostics": {"method": method, "rows": len(out),
            "days_by_district": out.groupby("district").size().to_dict()}}

def _with_district(hs, sd):
    d = hs.merge(sd, on="station_id", how="inner").sort_values("_rid")
    d["date_local"] = to_local_date(d["hour_utc"])
    return d

@impl("aggregate_daily_district", "pooled_mean_pandas",
      "Mean of all station-hours in the district and local day (pandas, IANA time zone).",
      ["Stations are interchangeable within a district."], cost="low",
      equivalence_class="aggregate_daily_district/pooled_mean")
def _(inp):
    d = _with_district(inp["hourly_station"], inp["station_districts"])
    out = d.groupby(["district", "date_local"]).agg(
        pm25=("pm25", "mean"), pm10=("pm10", "mean"), no2=("no2", "mean"), n_station_hours=("_rid", "size"),
        n_stations=("station_id", "nunique"), frac_imputed=("imputed", "mean"),
        _src=("_rid", ";".join)).reset_index()
    return _daily_finish(out, "pooled_mean_pandas")

@impl("aggregate_daily_district", "pooled_mean_duckdb",
      "Mean of all station-hours in the district and local day (DuckDB SQL, fixed UTC-3 offset).",
      ["Stations are interchangeable within a district.", "Local time is UTC-3 all year (true since 2019)."],
      cost="low", equivalence_class="aggregate_daily_district/pooled_mean", library="duckdb")
def _(inp):
    _require_optional(duckdb, "duckdb")
    hs, sd = inp["hourly_station"], inp["station_districts"]
    con = duckdb.connect()
    con.register("hs", hs); con.register("sd", sd)
    out = con.execute("""
        SELECT sd.district,
               CAST(CAST(hs.hour_utc - INTERVAL 3 HOUR AS DATE) AS TIMESTAMP) AS date_local,
               avg(hs.pm25) AS pm25, avg(hs.pm10) AS pm10, avg(hs.no2) AS no2,
               count(*) AS n_station_hours, count(DISTINCT hs.station_id) AS n_stations,
               avg(CAST(hs.imputed AS DOUBLE)) AS frac_imputed,
               string_agg(hs._rid, ';' ORDER BY hs._rid) AS _src
        FROM hs JOIN sd USING (station_id)
        GROUP BY 1, 2""").df()
    con.close()
    return _daily_finish(out, "pooled_mean_duckdb")

@impl("aggregate_daily_district", "station_balanced_mean",
      "Average of station daily means, counting only station-days with at least min_hours hours (completeness rule).",
      ["Each station should weigh equally regardless of reporting frequency."], cost="low",
      params={"min_hours": {"default": 18, "type": "int", "description": "Completeness threshold per station-day."}})
def _(inp, min_hours=18):
    d = _with_district(inp["hourly_station"], inp["station_districts"])
    sdm = d.groupby(["district", "station_id", "date_local"]).agg(
        pm25=("pm25", "mean"), pm10=("pm10", "mean"), no2=("no2", "mean"), n=("_rid", "size"),
        imp=("imputed", "mean"), _src=("_rid", ";".join)).reset_index()
    sdm = sdm[sdm["n"] >= min_hours]
    out = sdm.groupby(["district", "date_local"]).agg(
        pm25=("pm25", "mean"), pm10=("pm10", "mean"), no2=("no2", "mean"), n_station_hours=("n", "sum"),
        n_stations=("station_id", "nunique"), frac_imputed=("imp", "mean"),
        _src=("_src", lambda s: ";".join(sorted(s)))).reset_index()
    return _daily_finish(out, "station_balanced_mean")

# ---- compute_aqi ----------------------------------------------------------------------------------------
EPA_2024 = {"pm25": [(0.0, 9.0, 0, 50), (9.1, 35.4, 51, 100), (35.5, 55.4, 101, 150), (55.5, 125.4, 151, 200),
                     (125.5, 225.4, 201, 300), (225.5, 325.4, 301, 500)],
            "pm10": [(0, 54, 0, 50), (55, 154, 51, 100), (155, 254, 101, 150), (255, 354, 151, 200),
                     (355, 424, 201, 300), (425, 604, 301, 500)]}
EPA_CATS = [(50, "Good"), (100, "Moderate"), (150, "Unhealthy for Sensitive Groups"), (200, "Unhealthy"),
            (300, "Very Unhealthy"), (10**9, "Hazardous")]
CONAMA_491 = {"pm25": [(0, 25, 0, 40), (25, 50, 41, 80), (50, 75, 81, 120), (75, 125, 121, 200), (125, 300, 201, 400)],
              "pm10": [(0, 50, 0, 40), (50, 100, 41, 80), (100, 150, 81, 120), (150, 250, 121, 200), (250, 600, 201, 400)]}
CONAMA_CATS = [(40, "N1 Boa"), (80, "N2 Moderada"), (120, "N3 Ruim"), (200, "N4 Muito Ruim"), (10**9, "N5 Péssima")]

def _subindex(c, bands, top):
    if pd.isna(c):
        return np.nan
    for clo, chi, ilo, ihi in bands:
        if c <= chi:
            return ilo + (ihi - ilo) / (chi - clo) * (max(c, clo) - clo)
    return float(top)

def _category(i, cats):
    if pd.isna(i):
        return None
    return next(name for thr, name in cats if i <= thr)

def _aqi_finish(dd, sub25, sub10, cats, standard):
    out = pd.DataFrame({"district": dd["district"].values, "date_local": dd["date_local"].values})
    out["aqi_pm25"], out["aqi_pm10"] = sub25, sub10
    out["aqi"] = np.fmax(out["aqi_pm25"], out["aqi_pm10"]).round()
    out["dominant"] = np.where(out["aqi_pm10"].fillna(-1) > out["aqi_pm25"].fillna(-1), "pm10", "pm25")
    out["category"] = out["aqi"].map(lambda i: _category(i, cats))
    out["standard"] = standard
    out.insert(0, "_rid", "Q:" + dd["_rid"].str[2:].values)
    out["_src"] = dd["_rid"].values
    return {"aqi_daily": out, "_diagnostics": {"standard": standard,
                                               "category_counts": out["category"].value_counts().to_dict()}}

@impl("compute_aqi", "us_epa_2024",
      "US EPA AQI with the 2024 PM2.5 breakpoints (PM2.5 truncated to 0.1, PM10 to integer); AQI = max sub-index.",
      ["The bulletin follows the US EPA scale."], cost="low")
def _(inp):
    dd = inp["district_daily"]
    s25 = [_subindex(math.floor(v * 10) / 10 if pd.notna(v) else v, EPA_2024["pm25"], 500) for v in dd["pm25"]]
    s10 = [_subindex(math.floor(v) if pd.notna(v) else v, EPA_2024["pm10"], 500) for v in dd["pm10"]]
    return _aqi_finish(dd, s25, s10, EPA_CATS, "US EPA AQI (2024)")

@impl("compute_aqi", "br_conama_491",
      "Brazilian IQAr with CONAMA 491/2018 breakpoints as published by CETESB; IQAr = max sub-index.",
      ["The bulletin follows the Brazilian scale.",
       "CONAMA 506/2024 revised the IQAr calculation; these 491/2018 breakpoints may be outdated."], cost="low")
def _(inp):
    dd = inp["district_daily"]
    s25 = [_subindex(v, CONAMA_491["pm25"], 400) for v in dd["pm25"]]
    s10 = [_subindex(v, CONAMA_491["pm10"], 400) for v in dd["pm10"]]
    return _aqi_finish(dd, s25, s10, CONAMA_CATS, "IQAr CONAMA 491/2018")

# ---- build_analysis_table -------------------------------------------------------------------------------
def _analysis_finish(t, method, max_lag):
    t = t.sort_values(["district", "date_local"]).reset_index(drop=True)
    t["date_local"] = pd.to_datetime(t["date_local"]).astype("datetime64[ns]")
    t["dow"] = t["date_local"].dt.dayofweek.astype(int)
    t["admissions"] = t["admissions"].astype(int)
    t.insert(0, "_rid", "X:" + t["district"] + ":" + t["date_local"].dt.strftime("%Y%m%d"))
    t["_src"] = [";".join(x for x in parts if isinstance(x, str)) for parts in
                 zip(t["adm_rid"], t["pm_rid"], t["wx_rid"])]
    cols = ["_rid", "district", "date_local", "dow", "admissions", "pm25", "pm10"] + \
           [f"pm25_lag{k}" for k in range(1, max_lag + 1)] + ["temp_mean", "_src"]
    for c in cols:
        if c.startswith("pm") or c == "temp_mean":
            t[c] = t[c].astype(float)
    return {"analysis_table": t[cols], "_diagnostics": {"method": method, "rows": len(t),
            "rows_missing_pm25": int(t["pm25"].isna().sum()), "rows_missing_temp": int(t["temp_mean"].isna().sum())}}

@impl("build_analysis_table", "pandas_calendar_lags",
      "pandas joins; lags are computed on a complete calendar (a missing day yields a missing lag).",
      ["Outcome rows define the analysis sample (left joins for exposure and weather)."], cost="low",
      equivalence_class="build_analysis_table/join_and_lag",
      params={"max_lag": {"default": 3, "type": "int", "description": "Number of lagged exposure columns."}})
def _(inp, max_lag=3):
    dd, wx, adm = inp["district_daily"], inp["district_weather_daily"], inp["district_admissions_daily"]
    pm = dd[["district", "date_local", "pm25", "pm10", "_rid"]].rename(columns={"_rid": "pm_rid"})
    days = pd.date_range(pm["date_local"].min(), pm["date_local"].max(), freq="D")
    grid = pd.MultiIndex.from_product([sorted(pm["district"].unique()), days], names=["district", "date_local"])
    cal = pm.set_index(["district", "date_local"]).reindex(grid).reset_index()
    for k in range(1, max_lag + 1):
        cal[f"pm25_lag{k}"] = cal.groupby("district")["pm25"].shift(k)
    base = adm[["district", "date_local", "admissions", "_rid"]].rename(columns={"_rid": "adm_rid"})
    t = base.merge(cal, on=["district", "date_local"], how="left") \
            .merge(wx[["district", "date_local", "temp_mean", "_rid"]].rename(columns={"_rid": "wx_rid"}),
                   on=["district", "date_local"], how="left")
    return _analysis_finish(t, "pandas_calendar_lags", max_lag)

@impl("build_analysis_table", "duckdb_window_lags",
      "DuckDB joins; lags computed with LAG() window functions over each district's rows ordered by date.",
      ["Outcome rows define the analysis sample (left joins for exposure and weather).",
       "district_daily has exactly one row per calendar day (no gaps)."], cost="low",
      equivalence_class="build_analysis_table/join_and_lag", library="duckdb",
      params={"max_lag": {"default": 3, "type": "int", "description": "Number of lagged exposure columns."}})
def _(inp, max_lag=3):
    _require_optional(duckdb, "duckdb")
    con = duckdb.connect()
    con.register("dd", inp["district_daily"]); con.register("wx", inp["district_weather_daily"])
    con.register("adm", inp["district_admissions_daily"])
    lags = ", ".join(f"LAG(pm25, {k}) OVER (PARTITION BY district ORDER BY date_local) AS pm25_lag{k}"
                     for k in range(1, max_lag + 1))
    t = con.execute(f"""
        WITH pm AS (SELECT district, date_local, pm25, pm10, _rid AS pm_rid, {lags} FROM dd)
        SELECT a.district, a.date_local, a.admissions, a._rid AS adm_rid, pm.* EXCLUDE (district, date_local),
               w.temp_mean, w._rid AS wx_rid
        FROM adm a
        LEFT JOIN pm ON a.district = pm.district AND a.date_local = pm.date_local
        LEFT JOIN wx w ON a.district = w.district AND a.date_local = w.date_local""").df()
    con.close()
    return _analysis_finish(t, "duckdb_window_lags", max_lag)

# ---- estimate_effect ------------------------------------------------------------------------------------
def _design(t, lag, adjust_temperature, adjust_dow, district_fixed_effects):
    col = "pm25" if lag == 0 else f"pm25_lag{lag}"
    need = [col, "admissions"] + (["temp_mean"] if adjust_temperature else [])
    d = t.dropna(subset=need)
    X = pd.DataFrame({"pm": d[col].astype(float)}, index=d.index)
    adjusted = []
    if adjust_temperature:
        X["temp"] = d["temp_mean"]; X["temp2"] = (d["temp_mean"] - 20) ** 2; adjusted.append("temperature")
    if adjust_dow:
        X = X.join(pd.get_dummies(d["dow"], prefix="dow", drop_first=True, dtype=float)); adjusted.append("day_of_week")
    if district_fixed_effects:
        X = X.join(pd.get_dummies(d["district"], prefix="d", drop_first=True, dtype=float)); adjusted.append("district")
    return sm.add_constant(X.astype(float), has_constant="add"), d["admissions"].astype(float), adjusted

def _estimate(t, fit_fn, method, lag, adjust_temperature, adjust_dow, district_fixed_effects, max_lag=3):
    selection = "fixed"
    if lag == "auto":
        selection = "min AIC over lags 0..%d" % max_lag
        common = t.dropna(subset=["pm25"] + [f"pm25_lag{k}" for k in range(1, max_lag + 1)])
        aics = {}
        for k in range(0, max_lag + 1):
            X, y, _ = _design(common, k, adjust_temperature, adjust_dow, district_fixed_effects)
            aics[k] = fit_fn(y, X).aic
        lag = min(aics, key=aics.get)
    X, y, adjusted = _design(t, int(lag), adjust_temperature, adjust_dow, district_fixed_effects)
    res = fit_fn(y, X)
    b, se = float(res.params["pm"]), float(res.bse["pm"])
    pct = lambda v: round(100 * (math.exp(10 * v) - 1), 3)
    return {"effect_estimate": {"method": method, "lag_days": int(lag), "lag_selection": selection,
                                "pct_change_per_10ugm3": pct(b), "ci95_low": pct(b - 1.96 * se),
                                "ci95_high": pct(b + 1.96 * se), "n_obs": int(len(y)),
                                "adjusted_for": adjusted, "aic": round(float(res.aic), 2)}}

_EFFECT_PARAMS = {
    "lag": {"default": 0, "type": "int|'auto'", "description": "Exposure lag in days, or 'auto' (min AIC).",
            "choices": [0, 1, 2, 3, "auto"]},
    "adjust_temperature": {"default": True, "type": "bool", "description": "Include temperature (+ quadratic term)."},
    "adjust_dow": {"default": True, "type": "bool", "description": "Include day-of-week indicators."},
    "district_fixed_effects": {"default": True, "type": "bool", "description": "Include district indicators."},
}

@impl("estimate_effect", "poisson_glm", "Poisson GLM (log link) of daily admissions on PM2.5 and covariates.",
      ["Counts are Poisson (no strong overdispersion).", "Covariates capture confounding."], cost="medium",
      library="statsmodels", params=_EFFECT_PARAMS)
def _(inp, lag=0, adjust_temperature=True, adjust_dow=True, district_fixed_effects=True):
    _require_optional(sm, "statsmodels")
    fit = lambda y, X: sm.GLM(y, X, family=sm.families.Poisson()).fit()
    return _estimate(inp["analysis_table"], fit, "poisson_glm", lag, adjust_temperature, adjust_dow,
                     district_fixed_effects)

@impl("estimate_effect", "ols_log_linear", "OLS of log(admissions + 1) on PM2.5 and covariates.",
      ["log(y+1) is approximately linear in exposure; counts are large."], cost="low",
      library="statsmodels", params=_EFFECT_PARAMS)
def _(inp, lag=0, adjust_temperature=True, adjust_dow=True, district_fixed_effects=True):
    _require_optional(sm, "statsmodels")
    t = inp["analysis_table"].copy()
    fit = lambda y, X: sm.OLS(np.log1p(y), X).fit()
    return _estimate(t, fit, "ols_log_linear", lag, adjust_temperature, adjust_dow, district_fixed_effects)

def _check(name, observed, threshold, passed):
    return {"check": name, "observed": None if observed is None else round(float(observed), 4),
            "threshold": threshold, "passed": bool(passed)}

def _share_level_drop(t, window=14):
    """Largest drop of a district's share of city admissions between consecutive windows.
    Seasonal and city-wide effects cancel out in the share; a hospital silently dropping out does not."""
    piv = t.pivot_table(index="date_local", columns="district", values="admissions", aggfunc="sum").sort_index()
    if len(piv) < 2 * window or piv.shape[1] < 2:
        return 0.0
    share = piv.div(piv.sum(axis=1), axis=0)
    m = share.rolling(window).mean()
    drop = 1 - m.shift(-window) / m
    v = drop.max(skipna=True).max(skipna=True)
    return float(v) if pd.notna(v) else 0.0

@impl("quality_gate", "rule_based_checks",
      "Declarative checks: value ranges, physical consistency (PM10 >= PM2.5), key uniqueness and completeness.",
      ["Thresholds reflect fitness for use."], cost="low",
      params={"min_completeness": {"default": 0.9, "type": "float", "description": "Required completeness."}})
def _(inp, min_completeness=0.9):
    t, dd = inp["analysis_table"], inp["district_daily"]
    n_d, n_exp = t["district"].nunique(), len(inp["districts"]["features"])
    checks = [
        _check("pm25_in_range_0_500", (dd["pm25"].between(0, 500)).mean(), ">= 0.999", (dd["pm25"].between(0, 500)).mean() >= 0.999),
        _check("pm10_ge_pm25", (dd["pm10"] >= dd["pm25"]).mean(), ">= 0.95", (dd["pm10"] >= dd["pm25"]).mean() >= 0.95),
        _check("unique_district_day", t.duplicated(["district", "date_local"]).sum(), "== 0",
               t.duplicated(["district", "date_local"]).sum() == 0),
        _check("exposure_completeness", t["pm25"].notna().mean(), f">= {min_completeness}",
               t["pm25"].notna().mean() >= min_completeness),
        _check("temperature_completeness", t["temp_mean"].notna().mean(), f">= {min_completeness}",
               t["temp_mean"].notna().mean() >= min_completeness),
        _check("districts_with_outcomes", n_d, f"== {n_exp}", n_d == n_exp),
    ]
    return {"quality_report": {"method": "rule_based_checks", "passed": all(c["passed"] for c in checks), "checks": checks}}

@impl("quality_gate", "statistical_checks",
      "Statistical plausibility: PM2.5/PM10 correlation and ratio, district exposure dispersion, "
      "abrupt drops in a district's share of city admissions (14-day windows).",
      ["District shares of admissions are stable; districts share a regional pollution signal."], cost="low",
      params={"max_level_drop": {"default": 0.3, "type": "float", "description": "Max relative drop between windows."}})
def _(inp, max_level_drop=0.3):
    t, dd = inp["analysis_table"], inp["district_daily"]
    ok = dd.dropna(subset=["pm25", "pm10"])
    r = ok["pm25"].corr(ok["pm10"]) if len(ok) > 2 else np.nan
    ratio = (ok["pm10"] / ok["pm25"]).median() if len(ok) else np.nan
    dmeans = dd.groupby("district")["pm25"].mean()
    disp = dmeans.max() / dmeans.median() if len(dmeans) else np.nan
    shift = _share_level_drop(t)
    checks = [
        _check("pm25_pm10_correlation", r, ">= 0.8", r >= 0.8),
        _check("pm10_to_pm25_ratio_median", ratio, "in [1.2, 3.5]", 1.2 <= ratio <= 3.5),
        _check("district_mean_dispersion", disp, "<= 3", disp <= 3),
        _check("admissions_share_max_drop", shift, f"<= {max_level_drop}", shift <= max_level_drop),
    ]
    return {"quality_report": {"method": "statistical_checks", "passed": all(c["passed"] for c in checks), "checks": checks}}

# ---- load_outputs ---------------------------------------------------------------------------------------
def _tables_for_load(inp):
    eff = pd.DataFrame([{k: (json.dumps(v) if isinstance(v, list) else v) for k, v in inp["effect_estimate"].items()}])
    qr = pd.DataFrame([{"method": inp["quality_report"]["method"], "passed": inp["quality_report"]["passed"],
                        "checks_json": json.dumps(inp["quality_report"]["checks"])}])
    return {"district_daily": inp["district_daily"], "aqi_daily": inp["aqi_daily"],
            "analysis_table": inp["analysis_table"], "effect_estimate": eff, "quality_report": qr}

def _manifest(fmt, location, tables, files):
    return {"warehouse_manifest": {"format": fmt, "location": str(location),
            "tables": {k: {"rows": int(len(v)), "content_hash": content_hash(v)} for k, v in tables.items()},
            "bytes_on_disk": int(sum(Path(f).stat().st_size for f in files))}}

_LOAD_PARAMS = {"target_dir": {"default": str(OUT_DIR / "warehouse"), "type": "str", "description": "Output folder."}}

@impl("load_outputs", "parquet_files", "One Parquet file per table.", ["Consumers read Parquet."], cost="low",
      equivalence_class="load_outputs/persist", library="pyarrow", params=_LOAD_PARAMS)
def _(inp, target_dir=str(OUT_DIR / "warehouse")):
    loc = Path(target_dir) / "parquet"; loc.mkdir(parents=True, exist_ok=True)
    tables, files = _tables_for_load(inp), []
    for k, v in tables.items():
        f = loc / f"{k}.parquet"; v.to_parquet(f, index=False); files.append(f)
    return _manifest("parquet", loc, tables, files)

@impl("load_outputs", "duckdb_warehouse", "Single DuckDB database file with one table per output.",
      ["Consumers query with SQL."], cost="low", equivalence_class="load_outputs/persist", library="duckdb",
      params=_LOAD_PARAMS)
def _(inp, target_dir=str(OUT_DIR / "warehouse")):
    _require_optional(duckdb, "duckdb")
    loc = Path(target_dir); loc.mkdir(parents=True, exist_ok=True)
    f = loc / "aq_health.duckdb"
    if f.exists():
        f.unlink()
    tables = _tables_for_load(inp)
    con = duckdb.connect(str(f))
    for k, v in tables.items():
        con.register("tmp_df", v); con.execute(f"CREATE TABLE {k} AS SELECT * FROM tmp_df"); con.unregister("tmp_df")
    con.close()
    return _manifest("duckdb", f, tables, [f])

@impl("load_outputs", "sqlite_warehouse", "Single SQLite database file (timestamps stored as ISO text).",
      ["Consumers need a zero-dependency format."], cost="low", equivalence_class="load_outputs/persist",
      library="sqlite3", params=_LOAD_PARAMS)
def _(inp, target_dir=str(OUT_DIR / "warehouse")):
    loc = Path(target_dir); loc.mkdir(parents=True, exist_ok=True)
    f = loc / "aq_health.sqlite"
    if f.exists():
        f.unlink()
    tables = _tables_for_load(inp)
    with sqlite3.connect(f) as con:
        for k, v in tables.items():
            v.to_sql(k, con, index=False)
    return _manifest("sqlite", f, tables, [f])



def catalog_spec() -> dict[str, Any]:
    return CATALOG.describe()


def tool_specs() -> list[dict[str, Any]]:
    """Return JSON-serializable specs for all 53 implementation tools."""
    result = []
    for activity in CATALOG.activities.values():
        for implementation in activity.implementations.values():
            result.append(implementation.spec())
    return result


def validate_catalog() -> tuple[int, int]:
    activities = len(CATALOG.activities)
    implementations = sum(len(a.implementations) for a in CATALOG.activities.values())
    if any(len(a.implementations) < 2 for a in CATALOG.activities.values()):
        raise RuntimeError("Every activity must expose at least two implementations")
    return activities, implementations

