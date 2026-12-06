#!/usr/bin/env python3
"""Append a VPD-gun reading and stamp the nearest tent and humidifier probe values.

Reads the HA token only from ~/.config/tent/ha_token.txt (via loop.token / loop.ha_get)
and never prints it.

Usage:
  python3 ~/tentai/tools/log_gun_reading.py --air-f 70.8 --rh 45.3 --vpd-air 1.40 \\
      --leaf-f 72.5 --vpd-leaf 1.56 --location "canopy, plant" \\
      --timestamp "2026-11-29T10:42:00-05:00"
  # omit --timestamp to stamp the current HA state
"""
from __future__ import annotations

import argparse, os, sys, urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path.home() / "tentai"))
import loop as L
import tent2x2 as T

TZ = ZoneInfo("America/New_York")
ENTS = [
    T.E["temp"], T.E["rh"], T.E["vpd"],
    T.E["h_probe_t"], T.E["h_probe_rh"], T.E["h_probe_vpd"],
]


def parse_ts(s, default=None):
    if not s:
        return default or datetime.now(TZ)
    raw = str(s).strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def implied(gun, raw):
    if gun is None or raw is None:
        return None
    return float(gun) - float(raw)


def points_from_states(states):
    out = {}
    for ent in ENTS:
        row = states.get(ent) or {}
        ts = T.parse_ha_ts(row.get("last_updated") or row.get("last_changed") or row.get("last_reported"))
        out[ent] = [(ts, L.num(row.get("state")))] if (ts or row.get("state") is not None) else []
    return out


def fetch_history(start, end):
    """HA history with a timezone-aware start time. Token stays inside L.ha_get."""
    start_iso = start.isoformat(timespec="seconds")
    end_iso = end.isoformat(timespec="seconds")
    q = urllib.parse.urlencode({
        "filter_entity_id": ",".join(ENTS),
        "end_time": end_iso,
        "minimal_response": "1",
        "no_attributes": "1",
    })
    path = "/api/history/period/" + urllib.parse.quote(start_iso, safe="") + "?" + q
    out = {e: [] for e in ENTS}
    for ser in L.ha_get(path):
        if not ser:
            continue
        eid = ser[0].get("entity_id")
        if eid not in out:
            continue
        for ev in ser:
            ts = T.parse_ha_ts(ev.get("last_changed") or ev.get("last_updated"))
            if ts is None:
                continue
            out[eid].append((ts.astimezone(TZ), L.num(ev.get("state"))))
        out[eid].sort()
    return out


def stamp_from_points(points, when, c=None):
    c = c if c is not None else T.cfg()
    tent_t_ts, tent_t = T.nearest_history_point(points.get(T.E["temp"]) or [], when)
    _, tent_rh = T.nearest_history_point(points.get(T.E["rh"]) or [], when)
    _, tent_vpd = T.nearest_history_point(points.get(T.E["vpd"]) or [], when)
    hum_t_ts, hum_t = T.nearest_history_point(points.get(T.E["h_probe_t"]) or [], when)
    _, hum_rh = T.nearest_history_point(points.get(T.E["h_probe_rh"]) or [], when)
    _, hum_vpd = T.nearest_history_point(points.get(T.E["h_probe_vpd"]) or [], when)
    t_corr, rh_corr, vpd_corr, off_t, off_rh = T.apply_sensor_offsets(tent_t, tent_rh, c)
    return {
        "raw_tent_temp_f": tent_t,
        "corrected_tent_temp_f": t_corr,
        "raw_tent_rh": tent_rh,
        "corrected_tent_rh": rh_corr,
        "raw_tent_vpd": tent_vpd,
        "corrected_vpd": vpd_corr,
        "hum_probe_temp_f": hum_t,
        "hum_probe_rh": hum_rh,
        "hum_probe_vpd": hum_vpd,
        "offset_temp_f": off_t,
        "offset_rh": off_rh,
        "ha_tent_ts": tent_t_ts.isoformat(timespec="seconds") if tent_t_ts else "",
        "ha_hum_ts": hum_t_ts.isoformat(timespec="seconds") if hum_t_ts else "",
    }


def build_row(when, location, air_f, rh, vpd_air, leaf_f, vpd_leaf, stamp):
    row = {
        "timestamp_et": when.isoformat(timespec="seconds"),
        "location_note": location or "",
        "gun_air_f": air_f,
        "gun_rh": rh,
        "gun_vpd_air": vpd_air,
        "gun_leaf_f": leaf_f,
        "gun_vpd_leaf": vpd_leaf,
    }
    row.update(stamp)
    row["implied_tent_temp_offset_f"] = implied(air_f, stamp.get("raw_tent_temp_f"))
    row["implied_tent_rh_offset"] = implied(rh, stamp.get("raw_tent_rh"))
    row["implied_hum_temp_offset_f"] = implied(air_f, stamp.get("hum_probe_temp_f"))
    row["implied_hum_rh_offset"] = implied(rh, stamp.get("hum_probe_rh"))
    # format numbers for the CSV
    out = {}
    for k in T.GUN_FIELDS:
        v = row.get(k)
        if k in ("timestamp_et", "location_note", "ha_tent_ts", "ha_hum_ts"):
            out[k] = v if v is not None else ""
        else:
            nd = 2 if "rh" in k and "offset" not in k or k.endswith("_rh") else 3
            # tighter: temps 2-3, vpd 3, rh 2, offsets 3
            if "vpd" in k:
                nd = 3
            elif k.endswith("_rh") or k.endswith("gun_rh") or k == "implied_tent_rh_offset" or k == "implied_hum_rh_offset" or k == "offset_rh":
                nd = 2
            else:
                nd = 3
            out[k] = T._csv_num(v, nd)
    return out


def log_reading(air_f, rh, vpd_air, leaf_f, vpd_leaf, location="", timestamp=None, points=None, c=None, path=None):
    when = parse_ts(timestamp) if not isinstance(timestamp, datetime) else timestamp
    if when.tzinfo is None:
        when = when.replace(tzinfo=TZ)
    when = when.astimezone(TZ)
    c = c if c is not None else T.cfg()
    if points is None:
        if timestamp:
            start = when - timedelta(minutes=20)
            end = when + timedelta(minutes=10)
            points = fetch_history(start, end)
        else:
            states = {s["entity_id"]: s for s in L.ha_get("/api/states")}
            points = points_from_states(states)
    stamp = stamp_from_points(points, when, c)
    row = build_row(when, location, air_f, rh, vpd_air, leaf_f, vpd_leaf, stamp)
    T._append_csv(path or T.GUN_READINGS, T.GUN_FIELDS, row)
    return row


def main(argv=None):
    ap = argparse.ArgumentParser(description="Log a VPD-gun reading and stamp nearest HA sensor values.")
    ap.add_argument("--air-f", type=float, required=True, help="Gun air temperature, F")
    ap.add_argument("--rh", type=float, required=True, help="Gun air RH, percent")
    ap.add_argument("--vpd-air", type=float, default=None, help="Gun air VPD, kPa")
    ap.add_argument("--leaf-f", type=float, default=None, help="Gun leaf temperature, F")
    ap.add_argument("--vpd-leaf", type=float, default=None, help="Gun leaf VPD, kPa")
    ap.add_argument("--location", default="", help="Where the gun was held")
    ap.add_argument("--timestamp", default=None, help="Aware ISO timestamp in ET, e.g. 2026-11-29T10:42:00-05:00")
    args = ap.parse_args(argv)
    row = log_reading(args.air_f, args.rh, args.vpd_air, args.leaf_f, args.vpd_leaf,
                      location=args.location, timestamp=args.timestamp)
    # Print a short confirmation with no secrets
    print("logged", row.get("timestamp_et"), "gun air", row.get("gun_air_f"),
          "tent raw", row.get("raw_tent_temp_f"), "hum probe raw", row.get("hum_probe_temp_f"))


if __name__ == "__main__":
    main()
