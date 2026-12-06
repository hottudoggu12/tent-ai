#!/usr/bin/env python3
"""Ingest raw 4x4 cloud / 2x2 BLE / optional HA exports into clean 1-minute masters.

Idempotent. Does not talk to Home Assistant or write devices.
Always stores RAW sensor values. 2x2 AI tent-probe offsets are not applied here;
see history/calibration_events.csv for when an offset was introduced.
Usage: python3 ~/tentai/tools/ingest.py
  Drop new CSVs in ~/tentai/history/raw/ and rerun. --seed also reads the existing
  history/cloud_Grow_Controller_4x4.csv, ble_controller69.csv extracts.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path.home() / "tentai"
sys.path.insert(0, str(DIR))
import history_cols as HC  # noqa: E402

TZ = ZoneInfo("America/New_York")
UTC = timezone.utc
RAW = DIR / "history" / "raw"
CLEAN = DIR / "history" / "clean"
SAMPLES = DIR / "history" / "samples"
SEED_4X4 = DIR / "history" / "cloud_Grow_Controller_4x4.csv"
SEED_2X2 = DIR / "history" / "ble_controller69.csv"
SEED_HA = DIR / "history" / "ha_recorder_2x2_and_key_4x4.csv"
STAGE_FILE = DIR / "stage_state.json"
CFG_2X2 = DIR / "tent2x2_config.json"

COLS_4X4 = [
    "ts_utc", "ts_local_et",
    "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa", "tent_probe_sensor_port",
    "room_temp_f", "room_rh_pct", "room_vpd_kpa",
    "co2_ppm", "light_sensor_level_0_10", "co2_sensor_port",
    "out1_light_speed", "out2_exhaust_speed", "out3_heater_speed", "out4_dehum_speed",
    "out5_canopy_fan_speed", "out6_light_fan_speed", "out7_speed", "out8_speed",
    "out2_exhaust_auto", "out5_canopy_auto",
    "lights_on", "light_on", "heater_on", "dehu_on",
    "soil_plant_a_moisture_pct", "soil_plant_a_temp_f", "soil_plant_a_battery_pct",
    "period", "stage", "days_in_stage", "flags", "source",
]
COLS_2X2 = [
    "ts_utc", "ts_local_et",
    "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa",
    "room_temp_f", "room_rh_pct", "room_vpd_kpa",
    "exhaust_speed", "other_port_speed",
    "soil_plant_b_moisture_pct", "soil_plant_b_temp_f", "soil_plant_b_battery_pct",
    "soil_plant_c_moisture_pct", "soil_plant_c_temp_f", "soil_plant_c_battery_pct",
    "lights_on", "period", "stage", "days_in_stage", "flags", "source",
]
BOUNDS = {"tent_temp_f": (40, 110), "tent_rh_pct": (5, 100), "tent_vpd_kpa": (0, 4),
          "room_temp_f": (40, 110), "room_rh_pct": (5, 100), "room_vpd_kpa": (0, 4),
          "soil_plant_a_moisture_pct": (0, 100), "soil_plant_a_temp_f": (32, 120),
          "soil_plant_a_battery_pct": (0, 100),
          "soil_plant_b_moisture_pct": (0, 100), "soil_plant_b_temp_f": (32, 120),
          "soil_plant_b_battery_pct": (0, 100),
          "soil_plant_c_moisture_pct": (0, 100), "soil_plant_c_temp_f": (32, 120),
          "soil_plant_c_battery_pct": (0, 100)}
SPIKE = {"tent_temp_f": 5.0, "tent_rh_pct": 15.0, "tent_vpd_kpa": 0.8}
FLAT_MIN = 30
SHORT_GAP = 5


def _f(x):
    if x in ("", None):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _on(*vals):
    """0/1 equipment flag from an on/off state or a speed/current reading."""
    for v in vals:
        if v in (None, ""):
            continue
        if v in (1, "1", True, "on"):
            return "1"
        if v in (0, "0", False, "off"):
            return "0"
        n = _f(v)
        if n is not None:
            return "1" if n > 0 else "0"
    return ""


def _cell(v):
    if v is None or v is False:
        return ""
    if v is True:
        return "1"
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else f"{v:.4g}"
    return str(v)


def open_csv(path):
    path = Path(path)
    if path.suffix == ".gz" or path.name.endswith(".csv.gz"):
        return gzip.open(path, "rt", newline="", encoding="utf-8")
    return open(path, newline="", encoding="utf-8")


def _nul_free(f, stats=None):
    """Yield lines from an open text file, dropping any line with NUL bytes (torn writes)."""
    for line in f:
        if "\x00" in line:
            if stats is not None:
                stats["nul_lines"] = stats.get("nul_lines", 0) + 1
            continue
        yield line


SPEED_COLS = ("out1_light_speed", "out2_exhaust_speed", "out3_heater_speed", "out4_dehum_speed",
              "out5_canopy_fan_speed", "out6_light_fan_speed", "out7_speed", "out8_speed")


def _norm_speed(v):
    """Port speeds as integers when whole ("2.0" -> "2"); blanks and text stay as they are."""
    if v in (None, ""):
        return ""
    n = _f(v)
    return _cell(n) if n is not None else str(v)


def _fix_4x4_row(row):
    """Normalize port speeds and backfill blank light_on/heater_on/dehu_on from them (older master rows)."""
    for k in SPEED_COLS:
        if k in row:
            row[k] = _norm_speed(row[k])
    for flag, spd in (("light_on", "out1_light_speed"), ("heater_on", "out3_heater_speed"), ("dehu_on", "out4_dehum_speed")):
        if flag in row and row[flag] in (None, ""):
            row[flag] = _on(row.get(spd))
    return row


def _prefixed(raw, *names):
    """Look up a value under clean, cloud, or sampler (t4_/t2_) column names."""
    for n in names:
        if raw.get(n) not in (None, ""):
            return raw.get(n)
    return None


def parse_any(s):
    if not s:
        return None
    s = str(s).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(UTC).replace(second=0, microsecond=0)


def pair_ts(utc_s, et_s=None):
    dt = parse_any(utc_s) or parse_any(et_s)
    if dt is None:
        return None, None, None
    et = dt.astimezone(TZ)
    return dt, et, dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def classify(path: Path) -> str:
    try:
        with open_csv(path) as f:
            header = next(csv.reader(f))
    except Exception:
        return "unknown"
    h = {c.strip() for c in header}
    if "entity_id" in h and "state" in h:
        return "ha"
    if "t4_tent_temp_f" in h or "t2_tent_temp_f" in h:
        return "sample"
    if {"p1_fan", "temp_f"} <= h or {"timestamp_et", "p1_fan"} <= h:
        return "2x2"
    if "exhaust_speed" in h and "tent_temp_f" in h:
        return "2x2"
    if "port1_speed" in h or "s4_p7" in h or "s0_p1" in h or "s0_p2" in h:
        return "4x4"
    if "tent_temp_f" in h and ("room_temp_f" in h or "out2_exhaust_speed" in h):
        return "4x4"
    return "unknown"


def load_stages():
    out = {}
    try:
        data = json.loads(STAGE_FILE.read_text())
        for k, t in (data.get("tents") or {}).items():
            started = t.get("started_on") or None
            out[k] = {"stage": t.get("stage") or "", "started_on": started}
    except Exception:
        pass
    return out


def load_2x2_hours():
    on, off = 5, 23
    try:
        c = json.loads(CFG_2X2.read_text())
        on = int(c.get("lights_on_hour", on))
        off = int(c.get("lights_off_hour", off))
    except Exception:
        pass
    return on, off


def stage_fields(tent, et, stages):
    info = stages.get(tent) or {}
    started = info.get("started_on")
    stg = info.get("stage") or ""
    if not started:
        return stg, ""
    try:
        d0 = date.fromisoformat(started)
    except ValueError:
        return stg, ""
    if et.date() < d0:
        return "", ""
    return stg, (et.date() - d0).days


def row_4x4(raw, source, stages):
    utc, et, key = pair_ts(raw.get("ts_utc"), raw.get("ts_local_et"))
    if key is None:
        return None
    if _prefixed(raw, "tent_temp_f", "t4_tent_temp_f") not in (None, "") or _prefixed(raw, "s0_p1", "s0_p2") in (None, ""):
        # already in real units (clean / HA 1-min / sampler)
        t = _f(_prefixed(raw, "tent_temp_f", "t4_tent_temp_f"))
        rh = _f(_prefixed(raw, "tent_rh_pct", "t4_tent_rh_pct"))
        v = _f(_prefixed(raw, "tent_vpd_kpa", "t4_tent_vpd_kpa"))
        port = _prefixed(raw, "tent_probe_sensor_port") or ""
        rt = _f(_prefixed(raw, "room_temp_f", "t4_room_temp_f"))
        rrh = _f(_prefixed(raw, "room_rh_pct", "t4_room_rh_pct"))
        rv = _f(_prefixed(raw, "room_vpd_kpa", "t4_room_vpd_kpa"))
        co2 = _f(_prefixed(raw, "co2_ppm", "t4_co2_ppm"))
        light = _f(_prefixed(raw, "light_sensor_level_0_10", "t4_light_level_0_10"))
        cport = _prefixed(raw, "co2_sensor_port") or ""
        if t is None and rh is None:
            t, rh, v, port = HC.tent_probe(raw)
            rt, rrh, rv = HC.room(raw)
            co2, light, cport = HC.co2_light(raw)
    else:
        t, rh, v, port = HC.tent_probe(raw)
        rt, rrh, rv = HC.room(raw)
        co2, light, cport = HC.co2_light(raw)
    p1 = _f(_prefixed(raw, "port1_speed", "out1_light_speed", "t4_out1_light", "t4_light_cur", "t4_light_set"))
    lights_on = bool(p1 is not None and p1 > 0) or (_on(raw.get("t4_light_on"), raw.get("light_on")) == "1")
    period = "day" if lights_on else "night"
    stg, days = stage_fields("4x4", et, stages)
    return {
        "ts_utc": key, "ts_local_et": et.isoformat(timespec="seconds"),
        "tent_temp_f": t, "tent_rh_pct": rh, "tent_vpd_kpa": v,
        "tent_probe_sensor_port": port or "",
        "room_temp_f": rt, "room_rh_pct": rrh, "room_vpd_kpa": rv,
        "co2_ppm": co2, "light_sensor_level_0_10": light, "co2_sensor_port": cport or "",
        "out1_light_speed": _prefixed(raw, "out1_light_speed", "port1_speed", "t4_out1_light", "t4_light_cur") or "",
        "out2_exhaust_speed": _prefixed(raw, "out2_exhaust_speed", "port2_speed", "t4_out2_exhaust", "t4_inline_fan_cur") or "",
        "out3_heater_speed": _prefixed(raw, "out3_heater_speed", "port3_speed", "t4_out3_heater", "t4_heater_cur") or "",
        "out4_dehum_speed": _prefixed(raw, "out4_dehum_speed", "port4_speed", "t4_out4_dehum", "t4_dehumidifier_cur") or "",
        "out5_canopy_fan_speed": _prefixed(raw, "out5_canopy_fan_speed", "port5_speed", "t4_out5_canopy", "t4_canopy_fan_cur") or "",
        "out6_light_fan_speed": _prefixed(raw, "out6_light_fan_speed", "port6_speed", "t4_out6_light_fan", "t4_light_fan_cur") or "",
        "out7_speed": _prefixed(raw, "out7_speed", "port7_speed", "t4_out7") or "",
        "out8_speed": _prefixed(raw, "out8_speed", "port8_speed", "t4_out8") or "",
        "out2_exhaust_auto": raw.get("port2_auto", ""),
        "out5_canopy_auto": raw.get("port5_auto", ""),
        "lights_on": "1" if lights_on else "0",
        "light_on": _on(raw.get("light_on"), raw.get("t4_light_on"), p1),
        "heater_on": _on(raw.get("heater_on"), raw.get("t4_heater_on"),
                         _prefixed(raw, "out3_heater_speed", "port3_speed", "t4_heater_cur", "t4_out3_heater")),
        "dehu_on": _on(raw.get("dehu_on"), raw.get("t4_dehumidifier_on"),
                       _prefixed(raw, "out4_dehum_speed", "port4_speed", "t4_dehumidifier_cur", "t4_out4_dehum")),
        "soil_plant_a_moisture_pct": _f(_prefixed(raw, "soil_plant_a_moisture_pct", "t4_soil_plant_a_moisture_pct")),
        "soil_plant_a_temp_f": _f(_prefixed(raw, "soil_plant_a_temp_f", "t4_soil_plant_a_temp_f")),
        "soil_plant_a_battery_pct": _f(_prefixed(raw, "soil_plant_a_battery_pct", "t4_soil_plant_a_battery_pct")),
        "period": period,
        "stage": stg, "days_in_stage": days, "flags": "", "source": source,
        "_dt": utc,
    }


def row_2x2(raw, source, stages, hours):
    utc, et, key = pair_ts(raw.get("timestamp_utc") or raw.get("ts_utc"),
                           raw.get("timestamp_et") or raw.get("ts_local_et"))
    if key is None:
        return None
    on, off = hours
    lights_on = on <= et.hour < off
    stg, days = stage_fields("2x2", et, stages)
    return {
        "ts_utc": key, "ts_local_et": et.isoformat(timespec="seconds"),
        "tent_temp_f": _f(_prefixed(raw, "tent_temp_f", "temp_f", "t2_tent_temp_f")),
        "tent_rh_pct": _f(_prefixed(raw, "tent_rh_pct", "rh", "t2_tent_rh_pct")),
        "tent_vpd_kpa": _f(_prefixed(raw, "tent_vpd_kpa", "vpd", "t2_tent_vpd_kpa")),
        "room_temp_f": _f(raw.get("room_temp_f")), "room_rh_pct": _f(raw.get("room_rh_pct")),
        "room_vpd_kpa": _f(raw.get("room_vpd_kpa")),
        "exhaust_speed": _prefixed(raw, "exhaust_speed", "p1_fan", "t2_exhaust", "t2_fan_setting") or "",
        "other_port_speed": _prefixed(raw, "other_port_speed", "p2_fan") or "",
        "soil_plant_b_moisture_pct": _f(_prefixed(raw, "soil_plant_b_moisture_pct", "t2_soil_plant_b_moisture_pct")),
        "soil_plant_b_temp_f": _f(_prefixed(raw, "soil_plant_b_temp_f", "t2_soil_plant_b_temp_f")),
        "soil_plant_b_battery_pct": _f(_prefixed(raw, "soil_plant_b_battery_pct", "t2_soil_plant_b_battery_pct")),
        "soil_plant_c_moisture_pct": _f(_prefixed(raw, "soil_plant_c_moisture_pct", "t2_soil_plant_c_moisture_pct")),
        "soil_plant_c_temp_f": _f(_prefixed(raw, "soil_plant_c_temp_f", "t2_soil_plant_c_temp_f")),
        "soil_plant_c_battery_pct": _f(_prefixed(raw, "soil_plant_c_battery_pct", "t2_soil_plant_c_battery_pct")),
        "lights_on": "1" if lights_on else "0",
        "period": "day" if lights_on else "night",
        "stage": stg, "days_in_stage": days, "flags": "", "source": source,
        "_dt": utc,
    }


def read_master(path, cols, tent, stages, hours=None):
    out = {}
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for raw in csv.DictReader(_nul_free(f)):
            if tent == "4x4":
                # already-clean rows: keep fields, just re-key
                utc, et, key = pair_ts(raw.get("ts_utc"), raw.get("ts_local_et"))
                if key is None:
                    continue
                row = {c: raw.get(c, "") for c in cols}
                row["ts_utc"] = key
                row["ts_local_et"] = et.isoformat(timespec="seconds")
                for k in ("tent_temp_f", "tent_rh_pct", "tent_vpd_kpa",
                          "room_temp_f", "room_rh_pct", "room_vpd_kpa", "co2_ppm",
                          "light_sensor_level_0_10",
                          "soil_plant_a_moisture_pct", "soil_plant_a_temp_f", "soil_plant_a_battery_pct"):
                    if k in row:
                        row[k] = _f(row[k])
                row["_dt"] = utc
                _fix_4x4_row(row)
            else:
                row = row_2x2(raw, raw.get("source") or path.name, stages, hours)
            if row:
                out[row["ts_utc"]] = row
    return out


def ingest_file(path, kind, bucket, stages, hours, stats):
    n = dup = bad = 0
    with open_csv(path) as f:
        for raw in csv.DictReader(_nul_free(f, stats)):
            n += 1
            row = row_4x4(raw, path.name, stages) if kind == "4x4" else row_2x2(raw, path.name, stages, hours)
            if row is not None and kind == "4x4":
                _fix_4x4_row(row)
            if row is None:
                bad += 1
                continue
            key = row["ts_utc"]
            if key in bucket:
                dup += 1
            bucket[key] = row
    stats["read"] += n
    stats["dupes"] += dup
    stats["bad_ts"] += bad
    stats["files"].append(f"{path.name} ({kind}, {n} rows, {dup} timestamp collisions)")


def flag_series(rows):
    counts = Counter()
    flagged = 0
    gaps_short = gaps_long = 0
    gap_max = 0
    prev = None
    run = 0
    run_start = 0
    keys = ("tent_temp_f", "tent_rh_pct")

    def flush_flat(end_i):
        nonlocal flagged
        if run >= FLAT_MIN:
            for j in range(run_start, end_i):
                _add_flag(rows[j], "flatline")
                flagged += 1
            counts["flatline"] += run

    for i, r in enumerate(rows):
        for col, (lo, hi) in BOUNDS.items():
            if col not in r:
                continue
            v = r[col]
            if v is None:
                if col.startswith("tent_"):
                    _add_flag(r, "dropout")
                    counts["dropout"] += 1
                    flagged += 1
                continue
            if not (lo <= v <= hi):
                _add_flag(r, f"impossible_{col}")
                r[col] = None
                counts["impossible"] += 1
                flagged += 1
        if prev is not None:
            delta = int((r["_dt"] - prev["_dt"]).total_seconds() // 60)
            if delta > 1:
                gap_max = max(gap_max, delta - 1)
                if delta - 1 <= SHORT_GAP:
                    _add_flag(r, f"gap_short:{delta - 1}")
                    gaps_short += 1
                    counts["gap_short"] += 1
                else:
                    _add_flag(r, f"gap_long:{delta - 1}")
                    gaps_long += 1
                    counts["gap_long"] += 1
                flagged += 1
            if delta == 1:
                for col, lim in SPIKE.items():
                    a, b = prev.get(col), r.get(col)
                    if a is not None and b is not None and abs(b - a) > lim:
                        _add_flag(r, f"spike_{col}")
                        counts["spike"] += 1
                        flagged += 1
        # flatline run of identical tent T+RH
        same = (prev is not None
                and r.get("tent_temp_f") is not None and r.get("tent_rh_pct") is not None
                and prev.get("tent_temp_f") == r.get("tent_temp_f")
                and prev.get("tent_rh_pct") == r.get("tent_rh_pct")
                and r.get("_dt") - prev.get("_dt") == timedelta(minutes=1))
        if same:
            run += 1
        else:
            flush_flat(i)
            run = 1
            run_start = i
        prev = r
    flush_flat(len(rows))
    # unique flagged rows
    nflag = sum(1 for r in rows if r.get("flags"))
    return {"flagged_rows": nflag, "counts": counts,
            "gaps_short": gaps_short, "gaps_long": gaps_long, "gap_max_min": gap_max}


def _add_flag(r, flag):
    cur = r.get("flags") or ""
    parts = [p for p in cur.split(";") if p]
    if flag not in parts:
        parts.append(flag)
    r["flags"] = ";".join(parts)


def write_csv(path: Path, cols, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([_cell(r.get(c, "")) for c in cols])
    tmp.replace(path)


def collect_sources(raw_dir: Path, seed: bool, sample_dir=None):
    files = {"4x4": [], "2x2": [], "ha": []}
    def add(p):
        kind = classify(p)
        if kind == "sample":
            files["4x4"].append(p); files["2x2"].append(p)
        elif kind in files:
            files[kind].append(p)
    if raw_dir.exists():
        for p in sorted(list(raw_dir.glob("*.csv")) + list(raw_dir.glob("*.csv.gz"))):
            add(p)
    if sample_dir:
        sd = Path(sample_dir)
        if sd.exists():
            for p in sorted(list(sd.glob("*.csv")) + list(sd.glob("*.csv.gz"))):
                add(p)
    if seed:
        if SEED_4X4.exists():
            files["4x4"].append(SEED_4X4)
        if SEED_2X2.exists():
            files["2x2"].append(SEED_2X2)
        if SEED_HA.exists():
            files["ha"].append(SEED_HA)
    # unique, preserve order
    for k in files:
        seen, out = set(), []
        for p in files[k]:
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(p)
        files[k] = out
    return files


def run(raw_dir=RAW, clean_dir=CLEAN, seed=False, stage_file=None, sample_dir=None):
    global STAGE_FILE
    if stage_file:
        STAGE_FILE = Path(stage_file)
    stages = load_stages()
    hours = load_2x2_hours()
    if sample_dir is None and Path(raw_dir).resolve() == RAW.resolve():
        sample_dir = SAMPLES
    sources = collect_sources(Path(raw_dir), seed, sample_dir=sample_dir)
    clean_dir = Path(clean_dir)
    clean_dir.mkdir(parents=True, exist_ok=True)
    report = [f"Ingest {datetime.now(TZ).strftime('%Y-%m-%d %H:%M %Z')}",
              f"raw={raw_dir}  clean={clean_dir}  seed={seed}"]
    out_stats = {}
    for tent, cols, master_name, kind in (
        ("4x4", COLS_4X4, "tent_4x4.csv", "4x4"),
        ("2x2", COLS_2X2, "tent_2x2.csv", "2x2"),
    ):
        master = clean_dir / master_name
        before = 0
        if master.exists():
            # count existing keys without using read_master's 2x2 reparse path for speed? we need keys
            bucket = read_master(master, cols, tent, stages, hours)
            before = len(bucket)
        else:
            bucket = {}
        stats = {"read": 0, "dupes": 0, "bad_ts": 0, "files": []}
        for p in sources[kind]:
            ingest_file(p, kind, bucket, stages, hours, stats)
        rows = [bucket[k] for k in sorted(bucket)]
        flags = flag_series(rows)
        write_csv(master, cols, rows)
        added = max(0, len(rows) - before)
        out_stats[tent] = {"rows": len(rows), "added": added, "before": before, **flags, **stats}
        report.append("")
        report.append(f"== {tent} -> {master} ==")
        report.append(f"  sources: " + ("; ".join(stats["files"]) or "(none)"))
        report.append(f"  read {stats['read']}  prior master {before}  written {len(rows)}  added {added}")
        report.append(f"  timestamp collisions (last wins): {stats['dupes']}  bad timestamps: {stats['bad_ts']}")
        report.append(f"  flagged rows: {flags['flagged_rows']}  {dict(flags['counts'])}")
        report.append(f"  gaps short (<=5m): {flags['gaps_short']}  long: {flags['gaps_long']}  longest missing stretch: {flags['gap_max_min']} min")
        report.append("  long gaps are marked on the resume row only; values are not interpolated.")
    if sources["ha"]:
        report.append("")
        report.append("== HA recorder (not merged into 1-min masters; different grain) ==")
        for p in sources["ha"]:
            n = sum(1 for _ in open(p, encoding="utf-8")) - 1
            report.append(f"  {p.name}: {max(0, n)} state-change rows (reference only)")
    text = "\n".join(report) + "\n"
    (clean_dir / "ingest_report.txt").write_text(text)
    print(text, end="")
    return out_stats


def main(argv=None):
    ap = argparse.ArgumentParser(description="Clean and append controller history into history/clean/")
    ap.add_argument("--raw", default=str(RAW))
    ap.add_argument("--clean", default=str(CLEAN))
    ap.add_argument("--seed", action="store_true", help="also ingest history/cloud_*.csv and ble_controller69.csv")
    ap.add_argument("--no-seed", action="store_true")
    args = ap.parse_args(argv)
    seed = args.seed or (not args.no_seed and not (Path(args.clean) / "tent_4x4.csv").exists())
    run(raw_dir=args.raw, clean_dir=args.clean, seed=seed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
