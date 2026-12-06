#!/usr/bin/env python3
"""Pull recent HA history and write 1-min decoded CSVs into history/raw/.

Read-only. Reuses the tentlog HA token path; never prints the token.
Fills forward between state changes. Does not invent values across gaps > 15 min.
"""
from __future__ import annotations

import csv, json, os, sys, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path.home() / "tentai"
RAW = DIR / "history" / "raw"
TOKEN_FILE = Path.home() / ".config" / "tent" / "ha_token.txt"
HA = os.environ.get("TENTAI_HA_URL", "http://ha.example.lan")
TZ = ZoneInfo("America/New_York")
P = "grow_controller_4x4_"
MAX_GAP = 15  # minutes; longer gaps stay empty (ingest will flag them)

MAP_4X4 = {
    f"sensor.{P}probe_sensor_probe_temperature": "tent_temp_f",
    f"sensor.{P}probe_sensor_probe_humidity": "tent_rh_pct",
    f"sensor.{P}probe_sensor_probe_vpd": "tent_vpd_kpa",
    f"sensor.{P}controller_temperature": "room_temp_f",
    f"sensor.{P}controller_humidity": "room_rh_pct",
    f"sensor.{P}controller_vpd": "room_vpd_kpa",
    f"sensor.{P}co2_light_sensor_co2": "co2_ppm",
    f"sensor.{P}co2_light_sensor_light_level": "light_sensor_level_0_10",
    f"sensor.{P}port_1_current_power": "out1_light_speed",
    f"sensor.{P}port_2_current_power": "out2_exhaust_speed",
    f"sensor.{P}port_3_current_power": "out3_heater_speed",
    f"sensor.{P}port_4_current_power": "out4_dehum_speed",
    f"sensor.{P}port_5_current_power": "out5_canopy_fan_speed",
    f"sensor.{P}port_6_current_power": "out6_light_fan_speed",
    f"sensor.{P}port_7_current_power": "out7_speed",
    f"sensor.{P}port_8_current_power": "out8_speed",
}
MAP_2X2 = {
    "sensor.tent_2x2_temperature": "tent_temp_f",
    "sensor.tent_2x2_humidity": "tent_rh_pct",
    "sensor.tent_2x2_vpd": "tent_vpd_kpa",
    "sensor.tent_2x2_fan_level": "exhaust_speed",
    "number.tent_2x2_fan_level_setting": "other_port_speed",  # unused name; we'll also set exhaust from fan if needed
}
COLS_4 = ["ts_utc", "ts_local_et", "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa", "tent_probe_sensor_port",
          "room_temp_f", "room_rh_pct", "room_vpd_kpa", "co2_ppm", "light_sensor_level_0_10",
          "out1_light_speed", "out2_exhaust_speed", "out3_heater_speed", "out4_dehum_speed",
          "out5_canopy_fan_speed", "out6_light_fan_speed", "out7_speed", "out8_speed"]
COLS_2 = ["ts_utc", "ts_local_et", "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa",
          "exhaust_speed", "other_port_speed"]


def _num(s):
    if s in (None, "", "unknown", "unavailable", "none"):
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def ha_get(path, token, timeout=180):
    req = urllib.request.Request(HA + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def history(token, entities, hours):
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = now - timedelta(hours=hours)
    start_iso = start.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    end_iso = now.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    out = {e: [] for e in entities}
    ents = list(entities)
    for i in range(0, len(ents), 40):
        chunk = ents[i:i + 40]
        q = urllib.parse.urlencode({"filter_entity_id": ",".join(chunk),
                                    "end_time": end_iso, "minimal_response": "1", "no_attributes": "1"})
        path = "/api/history/period/" + urllib.parse.quote(start_iso) + "?" + q
        for series in ha_get(path, token):
            if not series:
                continue
            eid = series[0].get("entity_id")
            if eid not in out:
                continue
            for ev in series:
                ts = ev.get("last_changed") or ev.get("last_updated")
                if not ts:
                    continue
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)
                out[eid].append((dt, ev.get("state")))
            out[eid].sort()
    return start, now, out


def light_scale(col, v):
    if col == "light_sensor_level_0_10" and v is not None and v > 10:
        return round(v / 10.0, 3)
    return v


def minutes_forward(start, end, series_by_ent, mapping, extra=None):
    # pointer per entity
    idxs = {e: 0 for e in series_by_ent}
    last = {col: None for col in mapping.values()}
    last_ts = {col: None for col in mapping.values()}
    t = start
    rows = []
    while t <= end:
        et = t.astimezone(TZ)
        for ent, col in mapping.items():
            evs = series_by_ent.get(ent) or []
            i = idxs[ent]
            while i < len(evs) and evs[i][0] <= t + timedelta(seconds=59):
                last[col] = light_scale(col, _num(evs[i][1]) if col != "unused" else evs[i][1])
                last_ts[col] = evs[i][0]
                i += 1
            idxs[ent] = i
        row = {"ts_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "ts_local_et": et.isoformat(timespec="seconds")}
        stale = False
        for col, val in last.items():
            if last_ts[col] is not None and (t - last_ts[col]) > timedelta(minutes=MAX_GAP):
                row[col] = None
                stale = True
            else:
                row[col] = val
        if extra:
            extra(row)
        rows.append(row)
        t += timedelta(minutes=1)
    return rows


def write_csv(path, cols, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: "" if r.get(c) is None else r.get(c) for c in cols})
    tmp.replace(path)


def run(hours=36, raw_dir=RAW):
    token = TOKEN_FILE.read_text(encoding="utf-8-sig").strip()
    raw_dir = Path(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    day = datetime.now(TZ).strftime("%Y%m%d")
    ents = list(MAP_4X4) + list(MAP_2X2)
    start, end, series = history(token, ents, hours)
    def extra4(row):
        row["tent_probe_sensor_port"] = "p1"
    r4 = minutes_forward(start, end, {e: series[e] for e in MAP_4X4}, MAP_4X4, extra4)
    r2 = minutes_forward(start, end, {e: series[e] for e in MAP_2X2}, MAP_2X2)
    # 2x2: prefer actual fan level as exhaust
    p4 = raw_dir / f"ha_1min_4x4_{day}.csv"
    p2 = raw_dir / f"ha_1min_2x2_{day}.csv"
    write_csv(p4, COLS_4, r4)
    write_csv(p2, COLS_2, r2)
    print(f"export {len(r4)} 4x4 min -> {p4.name}; {len(r2)} 2x2 min -> {p2.name}")
    return {"4x4": str(p4), "2x2": str(p2), "rows": len(r4)}


def main():
    hours = 36
    if "--hours" in sys.argv:
        hours = float(sys.argv[sys.argv.index("--hours") + 1])
    run(hours=hours)
    return 0


if __name__ == "__main__":
    sys.exit(main())
