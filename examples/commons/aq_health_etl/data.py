from __future__ import annotations

import hashlib
import csv
import json
import math
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

WORKDIR = Path("aq_etl_case")
RAW_DIR = WORKDIR / "raw"
TRUTH_DIR = WORKDIR / "_ground_truth"
OUT_DIR = WORKDIR / "outputs"
CITY_TZ = "America/Sao_Paulo"

EPOCH = pd.Timestamp("1970-01-01")

def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))

def norm_text(s: Any) -> str:
    """Conservative normalization: accents, case, punctuation, whitespace."""
    if s is None or (isinstance(s, float) and math.isnan(s)):
        return ""
    s = strip_accents(str(s)).lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def haversine_km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(a))

def to_local_date(ts_utc: pd.Series) -> pd.Series:
    """UTC-naive timestamps -> local calendar date (as datetime64 at midnight)."""
    local = pd.to_datetime(ts_utc).dt.tz_localize("UTC").dt.tz_convert(CITY_TZ).dt.tz_localize(None)
    return local.dt.normalize()

def _canon_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = {}
    for c in sorted(df.columns):
        s = df[c].reset_index(drop=True)
        if pd.api.types.is_datetime64_any_dtype(s):
            if getattr(s.dt, "tz", None) is not None:
                s = s.dt.tz_convert("UTC").dt.tz_localize(None)
            out[c] = ((s - EPOCH) // pd.Timedelta("1s")).astype("float64")
        elif pd.api.types.is_bool_dtype(s) or pd.api.types.is_numeric_dtype(s):
            out[c] = s.astype("float64").round(6) + 0.0          # +0.0 folds -0.0 into 0.0
        else:
            out[c] = s.map(lambda v: "<NA>" if v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NA
                           else str(v)).astype(object)
    return pd.DataFrame(out)

def content_hash(obj: Any) -> str:
    """Order-insensitive content hash of a DataFrame / dict / list / scalar."""
    h = hashlib.sha256()
    if isinstance(obj, pd.DataFrame):
        canon = _canon_frame(obj)
        if len(canon):
            sort_cols = ["_rid"] if "_rid" in canon.columns else list(canon.columns)
            canon = canon.sort_values(sort_cols, kind="mergesort").reset_index(drop=True)
        h.update(("|".join(canon.columns)).encode())
        h.update(pd.util.hash_pandas_object(canon, index=False).values.tobytes())
    else:
        h.update(json.dumps(obj, sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]

def summarize_artifact(obj: Any) -> dict:
    if isinstance(obj, pd.DataFrame):
        return {"type": "table", "rows": int(len(obj)), "cols": int(obj.shape[1]), "hash": content_hash(obj)}
    if isinstance(obj, dict):
        return {"type": "dict", "keys": len(obj), "hash": content_hash(obj)}
    return {"type": type(obj).__name__, "hash": content_hash(obj)}

DISTRICT_LAYOUT_KM = {           # x0, x1, y0, y1 in a local km frame
    "Centro":        (0.0, 2.5, 5.0, 10.0),
    "São Domingos":  (2.5, 4.5, 5.0, 10.0),
    "Ingá":          (4.5, 6.0, 5.0, 10.0),
    "Icaraí":        (6.0, 10.0, 5.0, 10.0),
    "Santa Rosa":    (10.0, 12.0, 5.0, 10.0),
    "Barreto":       (0.0, 4.0, 0.0, 5.0),
    "Fonseca":       (4.0, 8.0, 0.0, 5.0),
    "São Francisco": (8.0, 12.0, 0.0, 5.0),
}
DISTRICT_BASE_ADMISSIONS = {"Centro": 22, "São Domingos": 9, "Ingá": 10, "Icaraí": 30, "Santa Rosa": 14,
                            "Barreto": 16, "Fonseca": 24, "São Francisco": 11}
DISTRICT_PM_OFFSET = {"Centro": 6, "São Domingos": 3, "Ingá": 0, "Icaraí": 1, "Santa Rosa": -1,
                      "Barreto": 4, "Fonseca": 5, "São Francisco": -3}
LAT0, LON0 = -22.955, -43.140

def km_to_latlon(x, y):
    return LAT0 + y / 111.0, LON0 + x / (111.0 * math.cos(math.radians(LAT0)))

# station_id, registry name, vendor, vendor-side identifier, x_km, y_km, true district
STATIONS = [
    ("NIT_001", "Centro",            "A", "nit-001", 1.2, 7.5, "Centro"),
    ("NIT_002", "São Domingos",      "A", "nit-002", 3.5, 7.0, "São Domingos"),
    ("NIT_003", "Ingá",              "A", "nit-003", 5.3, 8.6, "Ingá"),
    ("NIT_004", "Icaraí Praia",      "A", "nit-004", 6.3, 5.6, "Icaraí"),        # near border (T6)
    ("NIT_005", "Santa Rosa",        "A", "nit-005", 11.0, 8.0, "Santa Rosa"),
    ("NIT_006", "Barreto",           "A", "nit-006", 2.0, 2.0, "Barreto"),
    ("NIT_007", "Fonseca",           "A", "nit-007", 6.0, 2.5, "Fonseca"),
    ("NIT_008", "São Francisco",     "A", "nit-008", 10.0, 2.0, "São Francisco"),
    ("NIT_009", "Icaraí 1",          "B", "Estação Icaraí I", 7.5, 8.5, "Icaraí"),
    ("NIT_010", "Icaraí 2",          "B", "Estação Icaraí II", 8.8, 6.2, "Icaraí"),
    ("NIT_011", "Fonseca Norte",     "B", "Fonseca N.", 4.2, 4.8, "Fonseca"),     # near border (T6)
    ("NIT_012", "Fonseca Sul",       "B", "Fonseca S.", 6.5, 1.0, "Fonseca"),
    ("NIT_013", "Centro Norte",      "B", "Centro-Norte", 2.3, 5.4, "Centro"),
    ("NIT_014", "São Francisco 2",   "B", "Est. São Francisco II", 9.5, 3.5, "São Francisco"),
]
FIRMWARE_SWITCH = {"NIT_010": 61, "NIT_012": 61}          # T2: day index when fw 3.0 starts reporting µg/m³
STATION_OUTAGES = {"NIT_006": (40, 47), "NIT_002": (85, 89), "NIT_011": (20, 28)}   # T9 [start, end) day
EPISODES = [(18, 3, 45), (47, 4, 60), (76, 3, 40), (101, 4, 55)]   # T8 (start day, duration days, amplitude µg/m³)
WEATHER_STATIONS = [("WX_NORTE", 2.0, 9.0, +0.5), ("WX_SUL", 10.0, 1.0, -0.5)]
WEATHER_GAP = ("WX_SUL", 30, 36)

# hospital_id, true district, spelling before switch, spelling after switch, switch day, share of district admissions
HOSPITALS = [
    ("H01", "Centro",        "Centro",        None,        None, 1.00),
    ("H02", "São Domingos",  "S. Domingos",   None,        None, 1.00),
    ("H03", "Ingá",          "Inga",          None,        None, 1.00),
    ("H04", "Icaraí",        "Icaraí",        None,        None, 0.55),
    ("H05", "Icaraí",        "Icaraí",        "ICARAI",    50,   0.45),   # T10 drift
    ("H06", "Santa Rosa",    "Sta. Rosa",     None,        None, 1.00),
    ("H07", "Barreto",       "Barreto",       None,        None, 1.00),
    ("H08", "Fonseca",       "Fonseca",       None,        None, 0.60),
    ("H09", "Fonseca",       "Fonseca",       "fonseca ",  70,   0.40),   # T10 drift
    ("H10", "São Francisco", "São Francisco", None,        None, 1.00),
    ("H11", None,            "São Lourenço",  None,        None, None),   # T11 outside study area
]
TRUE_PCT_PER_10 = 7.0
TRUE_LAG = 1
TEMP_COEF = -0.03      # log-rate per °C (colder -> more admissions)
DOW_EFFECT = {0: 0.10, 1: 0.05, 2: 0.0, 3: 0.0, 4: -0.02, 5: -0.15, 6: -0.18}


def generate_sources(seed: int = 7, n_days: int = 120, start_local: str = "2026-03-01",
                     raw_dir: Path = RAW_DIR, truth_dir: Path = TRUTH_DIR) -> dict:
    """Generate all raw sources (files) plus hidden ground truth. Deterministic for a given seed."""
    rng = np.random.default_rng(seed)
    for d in (raw_dir, truth_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)

    hours_local = pd.date_range(start_local, periods=n_days * 24, freq="h")
    hours_utc = hours_local + pd.Timedelta(hours=3)
    day_idx = np.arange(n_days * 24) // 24
    hod = hours_local.hour.values

    # --- weather (true city temperature) -------------------------------------------------------------
    trend = 27.0 - 9.0 * (np.arange(n_days) / n_days)
    synoptic = np.zeros(n_days)
    for d in range(1, n_days):
        synoptic[d] = 0.75 * synoptic[d - 1] + rng.normal(0, 1.4)
    for front in rng.choice(np.arange(5, n_days - 5), size=6, replace=False):      # cold fronts
        synoptic[front:front + 3] -= rng.uniform(3, 5)
    temp_daily = trend + synoptic
    temp_hourly = temp_daily[day_idx] + 4.0 * np.sin(2 * np.pi * (hod - 9) / 24) + rng.normal(0, 0.4, len(hod))

    # --- regional PM2.5 latent -------------------------------------------------------------------------
    ar = np.zeros(n_days)
    for d in range(1, n_days):
        ar[d] = 0.6 * ar[d - 1] + rng.normal(0, 3.0)
    regional_daily = 9.0 + 1.1 * np.clip(25.0 - temp_daily, 0, None) + ar
    episode_h = np.zeros(len(hod))
    t = np.arange(len(hod))
    for (sd, dur, amp) in EPISODES:
        a, b = sd * 24, (sd + dur) * 24
        ramp = 10.0
        env = np.clip((t - a) / ramp, 0, 1) * np.clip((b - t) / ramp, 0, 1)
        episode_h += amp * env
    diurnal = 1.0 + 0.22 * np.exp(-((hod - 8) ** 2) / 4) + 0.30 * np.exp(-((hod - 20) ** 2) / 6)
    regional_h = regional_daily[day_idx] * diurnal + episode_h

    district_latent = {k: np.clip(regional_h + DISTRICT_PM_OFFSET[k], 1, None) for k in DISTRICT_LAYOUT_KM}

    # --- ground truth district-day table -----------------------------------------------------------------
    dates = pd.date_range(start_local, periods=n_days, freq="D")
    truth_rows = []
    for k in DISTRICT_LAYOUT_KM:
        pm_d = district_latent[k].reshape(n_days, 24).mean(axis=1)
        truth_rows.append(pd.DataFrame({"district": k, "date_local": dates, "pm25_true": pm_d,
                                        "pm10_true": 1.7 * pm_d + 5.0, "temp_true": temp_daily}))
    truth = pd.concat(truth_rows, ignore_index=True)

    # --- admissions from the known model ----------------------------------------------------------------
    beta = math.log(1 + TRUE_PCT_PER_10 / 100) / 10
    truth = truth.sort_values(["district", "date_local"]).reset_index(drop=True)
    truth["pm25_lag1_true"] = truth.groupby("district")["pm25_true"].shift(TRUE_LAG)
    lam = (truth["district"].map(DISTRICT_BASE_ADMISSIONS).astype(float)
           * np.exp(beta * (truth["pm25_lag1_true"].fillna(truth["pm25_true"]) - 20)
                    + TEMP_COEF * (truth["temp_true"] - 22)
                    + truth["date_local"].dt.dayofweek.map(DOW_EFFECT).astype(float)))
    truth["admissions_true"] = rng.poisson(lam.values)

    # --- station series ------------------------------------------------------------------------------------
    st_true = {}
    for sid, name, vendor, ref, x, y, dist in STATIONS:
        noise = np.zeros(len(hod))
        for i in range(1, len(hod)):
            noise[i] = 0.8 * noise[i - 1] + rng.normal(0, 1.8)
        st_true[sid] = np.clip(district_latent[dist] + rng.normal(0, 1.5) + noise, 0.5, None)

    def present_mask(sid):
        m = rng.random(len(hod)) > 0.02
        if sid in STATION_OUTAGES:
            a, b = STATION_OUTAGES[sid]
            m &= ~((day_idx >= a) & (day_idx < b))
        return m

    def inject_faults(vals):
        vals = vals.copy()
        spikes = rng.random(len(vals)) < 0.004
        vals[spikes] *= rng.uniform(4, 10, spikes.sum())
        for _ in range(2):                                       # stuck-at episodes
            s = rng.integers(0, len(vals) - 40)
            vals[s:s + rng.integers(18, 31)] = vals[s]
        return vals, spikes

    # Vendor A: CSV, UTC with Z, irregular minute offsets, retransmissions (T7)
    rows_a = []
    for sid, name, vendor, ref, x, y, dist in STATIONS:
        if vendor != "A":
            continue
        pm25, _ = inject_faults(st_true[sid])
        pm10 = 1.7 * pm25 + 5 + rng.normal(0, 2.0, len(pm25))
        no2 = 12 + 0.6 * st_true[sid] + rng.normal(0, 3, len(pm25))
        rh = np.clip(75 + 10 * np.sin(2 * np.pi * (hod - 3) / 24) + rng.normal(0, 5, len(pm25)), 20, 100)
        mask = present_mask(sid)
        offs = rng.integers(0, 600, len(pm25))
        for i in np.where(mask)[0]:
            ts = hours_utc[i] + pd.Timedelta(seconds=int(offs[i]))
            rec = [ref, ts.strftime("%Y-%m-%dT%H:%M:%SZ"), round(pm25[i], 1), round(pm10[i], 1), round(no2[i], 1),
                   "" if rng.random() < 0.01 else round(rh[i], 0)]
            rows_a.append(rec)
            if rng.random() < 0.04:
                ts2 = ts + pd.Timedelta(seconds=int(rng.integers(5, 91)))
                rows_a.append([ref, ts2.strftime("%Y-%m-%dT%H:%M:%SZ"), float(round(pm25[i])), float(round(pm10[i])),
                               float(round(no2[i])), rec[5]])
    rows_a.sort(key=lambda r: (r[1], r[0]))
    with open(raw_dir / "vendor_a_readings.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["sensor_code", "timestamp", "pm25_ugm3", "pm10_ugm3", "no2_ppb", "rh"])
        w.writerows(rows_a)

    # Vendor B: nested JSON lines, local naive time (T3), mg/m³ except after fw 3.0 (T2), name-based ids (T4)
    lines_b = []
    for sid, name, vendor, ref, x, y, dist in STATIONS:
        if vendor != "B":
            continue
        pm25, _ = inject_faults(st_true[sid])
        pm1 = 0.68 * pm25 + rng.normal(0, 0.8, len(pm25))
        pm10 = 1.7 * pm25 + 5 + rng.normal(0, 2.0, len(pm25))
        rh = np.clip(75 + 10 * np.sin(2 * np.pi * (hod - 3) / 24) + rng.normal(0, 5, len(pm25)), 20, 100)
        lat, lon = km_to_latlon(x, y)
        mask = present_mask(sid)
        for i in np.where(mask)[0]:
            switched = sid in FIRMWARE_SWITCH and day_idx[i] >= FIRMWARE_SWITCH[sid]
            f = 1.0 if switched else 0.001
            nd = 1 if switched else 4
            lines_b.append({
                "device": {"name": ref, "fw": "3.0" if switched else "2.4",
                           "lat": round(lat + rng.normal(0, 0.0007), 5), "lon": round(lon + rng.normal(0, 0.0007), 5)},
                "obs": {"ts_local": hours_local[i].strftime("%Y-%m-%d %H:%M:%S"),
                        "pm1_0": round(max(pm1[i], 0.1) * f, nd), "pm2_5_conc": round(pm25[i] * f, nd),
                        "pm10_conc": round(pm10[i] * f, nd), "rh_pct": round(float(rh[i]), 0)},
            })
    lines_b.sort(key=lambda r: (r["obs"]["ts_local"], r["device"]["name"]))
    with open(raw_dir / "vendor_b_readings.jsonl", "w", encoding="utf-8") as f:
        for rec in lines_b:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    vendor_metadata = {
        "vendor_a": {"format": "csv", "timezone": "UTC", "units": {"pm25_ugm3": "ug/m3", "pm10_ugm3": "ug/m3",
                                                                   "no2_ppb": "ppb", "rh": "%"}},
        "vendor_b": {"format": "jsonl", "timezone": CITY_TZ,
                     "units": {"pm1_0": "mg/m3", "pm2_5_conc": "mg/m3", "pm10_conc": "mg/m3", "rh_pct": "%"},
                     "changelog": [
                         {"fw": "2.4", "date": "2025-11-02", "note": "Improved humidity compensation."},
                         {"fw": "3.0", "date": "2026-04-30",
                          "note": "Concentration fields are now reported in ug/m3 (previously mg/m3). "
                                  "Rollout is gradual; the units block above is updated after rollout completes."}]},
    }
    (raw_dir / "vendor_metadata.json").write_text(json.dumps(vendor_metadata, indent=2, ensure_ascii=False), encoding="utf-8")

    # Station registry (no district column: it must be derived)
    reg = []
    for sid, name, vendor, ref, x, y, dist in STATIONS:
        lat, lon = km_to_latlon(x, y)
        reg.append({"station_id": sid, "name": name, "vendor": vendor, "lat": round(lat, 6), "lon": round(lon, 6),
                    "commissioned": "2024-0%d-15" % (1 + int(sid[-1]) % 9)})
    pd.DataFrame(reg).to_csv(raw_dir / "station_registry.csv", index=False)

    # District boundaries (GeoJSON)
    feats = []
    for k, (x0, x1, y0, y1) in DISTRICT_LAYOUT_KM.items():
        ring = [km_to_latlon(x, y)[::-1] for x, y in [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
        feats.append({"type": "Feature", "properties": {"district": k, "population": DISTRICT_BASE_ADMISSIONS[k] * 2100},
                      "geometry": {"type": "Polygon", "coordinates": [[list(map(lambda v: round(v, 6), p)) for p in ring]]}})
    (raw_dir / "districts.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": feats},
                                                          ensure_ascii=False), encoding="utf-8")

    # Weather (UTC, two stations, gap T9)
    wx = []
    for wid, x, y, bias in WEATHER_STATIONS:
        for i in range(len(hod)):
            if rng.random() < 0.03:
                continue
            if wid == WEATHER_GAP[0] and WEATHER_GAP[1] <= day_idx[i] < WEATHER_GAP[2]:
                continue
            wx.append({"station": wid, "timestamp_utc": hours_utc[i].strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "temp_c": round(temp_hourly[i] + bias + rng.normal(0, 0.6), 1),
                       "rh": round(float(np.clip(70 + rng.normal(0, 8), 20, 100)), 0)})
    pd.DataFrame(wx).to_csv(raw_dir / "weather_hourly.csv", index=False)
    wst = []
    for wid, x, y, bias in WEATHER_STATIONS:
        lat, lon = km_to_latlon(x, y)
        wst.append({"station": wid, "lat": round(lat, 6), "lon": round(lon, 6)})
    pd.DataFrame(wst).to_csv(raw_dir / "weather_stations.csv", index=False)

    # Hospital admissions (per hospital per local day; spelling drift T10; out-of-area hospital T11)
    adm = []
    tr_idx = truth.set_index(["district", "date_local"])["admissions_true"]
    first_share = {}                       # (district, date) -> count assigned to the first hospital of a pair
    for hid, dist, sp0, sp1, sw, share in HOSPITALS:
        for di, dt in enumerate(dates):
            if dist is None:
                n = int(rng.poisson(18))
            elif share == 1.0:
                n = int(tr_idx[(dist, dt)])
            elif (dist, dt) not in first_share:
                n = int(rng.binomial(int(tr_idx[(dist, dt)]), share))
                first_share[(dist, dt)] = n
            else:
                n = int(tr_idx[(dist, dt)]) - first_share[(dist, dt)]
            spelling = sp1 if (sp1 is not None and di >= sw) else sp0
            adm.append({"date": dt.strftime("%Y-%m-%d"), "hospital_id": hid, "district_name": spelling,
                        "respiratory_admissions": n})
    pd.DataFrame(adm).to_csv(raw_dir / "hospital_admissions.csv", index=False)

    # Hidden ground truth
    truth.to_csv(truth_dir / "district_daily_truth.csv", index=False)
    true_station_district = {sid: dist for sid, _, _, _, _, _, dist in STATIONS}
    gt = {"pct_change_per_10ugm3": TRUE_PCT_PER_10, "lag_days": TRUE_LAG, "temp_coef_log_rate_per_degC": TEMP_COEF,
          "station_district": true_station_district,
          "vendor_b_name_to_station": {ref: sid for sid, _, v, ref, *_ in STATIONS if v == "B"},
          "firmware_switch_day": FIRMWARE_SWITCH, "episodes": EPISODES, "outages": STATION_OUTAGES,
          "out_of_area_hospitals": ["H11"], "n_days": n_days, "start_local": start_local, "seed": seed}
    (truth_dir / "truth.json").write_text(json.dumps(gt, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"files": sorted(p.name for p in raw_dir.iterdir()), "vendor_a_rows": len(rows_a), "vendor_b_rows": len(lines_b),
            "hospital_rows": len(adm), "weather_rows": len(wx)}

def generate_case(root: Path, seed: int = 7, n_days: int = 120, start_local: str = "2026-03-01") -> dict:
    root = Path(root)
    raw_dir = root / "input"
    truth_dir = root / "ground_truth_private"
    return generate_sources(seed=seed, n_days=n_days, start_local=start_local, raw_dir=raw_dir, truth_dir=truth_dir)

