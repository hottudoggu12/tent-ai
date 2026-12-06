#!/usr/bin/env python3
"""Build additive per-tent 1-minute training tables (history/full/).

Read-only on Home Assistant and tent ports. Does not import or call the
control loops. Safe to rerun. Writes only under history/full/, history/weather/,
and a short report. Use TENTAI_SKIP_FULL=1 to skip when called from nightly.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path.home() / "tentai"
HIST = DIR / "history"
CLEAN = HIST / "clean"
SAMPLES = HIST / "samples"
FULL = HIST / "full"
TENTLOG = Path.home() / "tentlog" / "data"
WRITER_LOG = HIST / "writer_log.csv"
DECISIONS_4 = DIR / "decisions.csv"
DECISIONS_2 = DIR / "decisions2x2.csv"
DECISIONS_DEHUM = DIR / "decisions_dehum.csv"
TZ = ZoneInfo("America/New_York")
UTC = timezone.utc
MAX_GAP_MIN = 15
DECISION_WINDOW_MIN = 7

sys.path.insert(0, str(Path(__file__).resolve().parent))
import weather_openmeteo as WX  # noqa: E402

COLS_4X4_FULL = [
    "ts_utc", "ts_local_et",
    "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa", "tent_probe_sensor_port",
    "room_temp_f", "room_rh_pct", "room_vpd_kpa", "room_source",
    "co2_ppm", "light_sensor_level_0_10", "co2_sensor_port",
    "out1_light_speed", "out2_exhaust_speed", "out3_heater_speed", "out4_dehum_speed",
    "out5_canopy_fan_speed", "out6_light_fan_speed", "out7_speed", "out8_speed",
    "out2_exhaust_auto", "out5_canopy_auto",
    "light_mode", "light_set", "light_cur",
    "exhaust_mode", "exhaust_set", "exhaust_cur",
    "heater_mode", "heater_set", "heater_cur",
    "dehum_mode", "dehum_set", "dehum_cur",
    "dehum_auto_mode", "dehum_hi_trigger", "dehum_trigger_enabled",
    "canopy_mode", "canopy_set", "canopy_cur",
    "light_fan_mode", "light_fan_set", "light_fan_cur",
    "lights_on", "light_on", "heater_on", "dehu_on",
    "period", "stage", "days_in_stage",
    "ai_p2_suggest", "ai_p5_suggest", "ai_action", "ai_reason", "ai_applied", "ai_decision_ts",
    "ai_dehum_action", "ai_dehum_trigger_before", "ai_dehum_trigger_target", "ai_dehum_trigger_after",
    "ai_dehum_applied", "ai_dehum_reason", "ai_dehum_decision_ts",
    "active_host", "writer",
    "wx_temp_f", "wx_rh_pct", "wx_dewpoint_f", "wx_pressure_hpa",
    "wx_cloud_cover_pct", "wx_precip_mm", "wx_ts", "wx_source",
    "watering_event", "watering_kind", "watering_volume_ml",
    "minutes_since_last_watering", "last_watering_volume_ml", "last_watering_kind", "last_watering_ts",
    "soil_plant_a_moisture_pct", "soil_plant_a_temp_f", "soil_plant_a_battery_pct",
    "flags", "source",
]

COLS_2X2_FULL = [
    "ts_utc", "ts_local_et",
    "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa",
    "room_temp_f", "room_rh_pct", "room_vpd_kpa", "room_source",
    "room2x2_temp_f", "room2x2_rh_pct", "room2x2_vpd_kpa", "room2x2_source",
    "exhaust_speed", "other_port_speed", "fan_mode", "fan_setting",
    "hum_state", "hum_mode", "hum_mist",
    "hum_probe_temp_f", "hum_probe_rh", "hum_probe_vpd",
    "lights_on", "period", "stage", "days_in_stage",
    "ai_action", "ai_hum_action", "ai_reason", "ai_applied", "ai_decision_ts",
    "active_host", "writer",
    "wx_temp_f", "wx_rh_pct", "wx_dewpoint_f", "wx_pressure_hpa",
    "wx_cloud_cover_pct", "wx_precip_mm", "wx_ts", "wx_source",
    "watering_event", "watering_kind", "watering_volume_ml",
    "minutes_since_last_watering", "last_watering_volume_ml", "last_watering_kind", "last_watering_ts",
    "soil_plant_b_moisture_pct", "soil_plant_b_temp_f", "soil_plant_b_battery_pct",
    "soil_plant_c_moisture_pct", "soil_plant_c_temp_f", "soil_plant_c_battery_pct",
    "flags", "source",
]

TENTLOG_MAP = {
    "select.grow_controller_4x4_port_1_active_mode": ("4x4", "light_mode"),
    "number.grow_controller_4x4_port_1_on_power": ("4x4", "light_set"),
    "sensor.grow_controller_4x4_port_1_current_power": ("4x4", "light_cur"),
    "select.grow_controller_4x4_port_2_active_mode": ("4x4", "exhaust_mode"),
    "number.grow_controller_4x4_port_2_on_power": ("4x4", "exhaust_set"),
    "sensor.grow_controller_4x4_port_2_current_power": ("4x4", "exhaust_cur"),
    "select.grow_controller_4x4_port_3_active_mode": ("4x4", "heater_mode"),
    "number.grow_controller_4x4_port_3_on_power": ("4x4", "heater_set"),
    "sensor.grow_controller_4x4_port_3_current_power": ("4x4", "heater_cur"),
    "select.grow_controller_4x4_port_4_active_mode": ("4x4", "dehum_mode"),
    "number.grow_controller_4x4_port_4_on_power": ("4x4", "dehum_set"),
    "sensor.grow_controller_4x4_port_4_current_power": ("4x4", "dehum_cur"),
    "select.grow_controller_4x4_port_5_active_mode": ("4x4", "canopy_mode"),
    "number.grow_controller_4x4_port_5_on_power": ("4x4", "canopy_set"),
    "sensor.grow_controller_4x4_port_5_current_power": ("4x4", "canopy_cur"),
    "select.grow_controller_4x4_port_6_active_mode": ("4x4", "light_fan_mode"),
    "number.grow_controller_4x4_port_6_on_power": ("4x4", "light_fan_set"),
    "sensor.grow_controller_4x4_port_6_current_power": ("4x4", "light_fan_cur"),
    "sensor.tent_2x2_fan_mode": ("2x2", "fan_mode"),
    "number.tent_2x2_fan_level_setting": ("2x2", "fan_setting"),
    "humidifier.aerostream_h05_humidifier": ("2x2", "hum_state"),
    "number.aerostream_h05_mist_level": ("2x2", "hum_mist"),
    "sensor.aerostream_h05_probe_temperature": ("2x2", "hum_probe_temp_f"),
    "sensor.aerostream_h05_probe_humidity": ("2x2", "hum_probe_rh"),
    "sensor.aerostream_h05_probe_vpd": ("2x2", "hum_probe_vpd"),
    "sensor.tent_2x2_room_temperature": ("2x2", "room2x2_temp_f"),
    "sensor.tent_2x2_room_humidity": ("2x2", "room2x2_rh_pct"),
    "sensor.tent_2x2_room_vpd": ("2x2", "room2x2_vpd_kpa"),
    "input_text.tentai_active_host": ("both", "active_host"),
    "sensor.soil_probe_1_soil_moisture": ("4x4", "soil_plant_a_moisture_pct"),
    "sensor.soil_probe_1_temperature": ("4x4", "soil_plant_a_temp_f"),
    "sensor.soil_probe_1_battery": ("4x4", "soil_plant_a_battery_pct"),
    "sensor.soil_probe_2_soil_moisture": ("2x2", "soil_plant_b_moisture_pct"),
    "sensor.soil_probe_2_temperature": ("2x2", "soil_plant_b_temp_f"),
    "sensor.soil_probe_2_battery": ("2x2", "soil_plant_b_battery_pct"),
    "sensor.soil_probe_3_soil_moisture": ("2x2", "soil_plant_c_moisture_pct"),
    "sensor.soil_probe_3_temperature": ("2x2", "soil_plant_c_temp_f"),
    "sensor.soil_probe_3_battery": ("2x2", "soil_plant_c_battery_pct"),
}

SAMPLE_4X4 = {
    "t4_light_mode": "light_mode", "t4_light_set": "light_set", "t4_light_cur": "light_cur",
    "t4_inline_fan_mode": "exhaust_mode", "t4_inline_fan_set": "exhaust_set",
    "t4_inline_fan_cur": "exhaust_cur",
    "t4_heater_mode": "heater_mode", "t4_heater_set": "heater_set", "t4_heater_cur": "heater_cur",
    "t4_dehumidifier_mode": "dehum_mode", "t4_dehumidifier_set": "dehum_set",
    "t4_dehumidifier_cur": "dehum_cur",
    "t4_dehumidifier_auto_mode": "dehum_auto_mode", "t4_dehumidifier_hi_trigger": "dehum_hi_trigger",
    "t4_dehumidifier_trigger_enabled": "dehum_trigger_enabled",
    "t4_canopy_fan_mode": "canopy_mode", "t4_canopy_fan_set": "canopy_set",
    "t4_canopy_fan_cur": "canopy_cur",
    "t4_light_fan_mode": "light_fan_mode", "t4_light_fan_set": "light_fan_set",
    "t4_light_fan_cur": "light_fan_cur",
    "t4_ai_action": "ai_action",
    "t4_soil_plant_a_moisture_pct": "soil_plant_a_moisture_pct",
    "t4_soil_plant_a_temp_f": "soil_plant_a_temp_f",
    "t4_soil_plant_a_battery_pct": "soil_plant_a_battery_pct",
}
SAMPLE_2X2 = {
    "t2_fan_mode": "fan_mode", "t2_fan_setting": "fan_setting",
    "t2_hum_state": "hum_state", "t2_hum_mode": "hum_mode", "t2_hum_mist": "hum_mist",
    "t2_ai_action": "ai_action", "t2_ai_hum_action": "ai_hum_action",
    "t2_soil_plant_b_moisture_pct": "soil_plant_b_moisture_pct",
    "t2_soil_plant_b_temp_f": "soil_plant_b_temp_f",
    "t2_soil_plant_b_battery_pct": "soil_plant_b_battery_pct",
    "t2_soil_plant_c_moisture_pct": "soil_plant_c_moisture_pct",
    "t2_soil_plant_c_temp_f": "soil_plant_c_temp_f",
    "t2_soil_plant_c_battery_pct": "soil_plant_c_battery_pct",
}
STICKY_COLS = {
    "light_mode", "light_set", "exhaust_mode", "exhaust_set",
    "heater_mode", "heater_set", "dehum_mode", "dehum_set",
    "canopy_mode", "canopy_set", "light_fan_mode", "light_fan_set",
    "active_host", "writer", "hum_state", "hum_mode", "fan_mode", "fan_setting",
}


def _blank(v):
    if v is None:
        return True
    s = str(v).strip()
    return s == "" or s.lower() in ("none", "nan", "unknown", "unavailable")


def parse_ts(s, default_tz=UTC):
    if not s:
        return None
    s = str(s).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt


def minute_utc_key(dt):
    if dt is None:
        return None
    dt = dt.astimezone(UTC).replace(second=0, microsecond=0)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def load_csv_by_minute(path, ts_fields=("ts_utc",)):
    path = Path(path)
    if not path.exists():
        return {}
    out = {}
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            dt = None
            for name in ts_fields:
                default = UTC if "utc" in name else TZ
                dt = parse_ts(row.get(name) or "", default)
                if dt:
                    break
            key = minute_utc_key(dt)
            if key:
                out[key] = row
    return out


def load_samples(sample_dir=SAMPLES):
    by = {}
    sample_dir = Path(sample_dir)
    if not sample_dir.exists():
        return by
    files = list(sample_dir.glob("*.csv")) + list(sample_dir.glob("*.csv.gz"))
    for p in sorted(files, key=lambda x: x.name):
        is_gz = p.name.endswith(".csv.gz") or p.suffix == ".gz"
        try:
            if is_gz:
                f = gzip.open(p, "rt", encoding="utf-8", errors="replace", newline="")
            else:
                f = open(p, "r", encoding="utf-8", errors="replace", newline="")
            with f:
                for row in csv.DictReader(f):
                    key = minute_utc_key(parse_ts(row.get("ts_utc") or "", UTC))
                    if key:
                        by[key] = row
        except OSError:
            continue
    return by


def load_tentlog(tentlog_dir=TENTLOG):
    events = {}
    tentlog_dir = Path(tentlog_dir)
    if not tentlog_dir.exists():
        return events
    for p in sorted(tentlog_dir.glob("tent_*.csv")):
        with p.open(newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.DictReader(f):
                mapping = TENTLOG_MAP.get(row.get("entity_id") or "")
                if not mapping:
                    continue
                tent, col = mapping
                dt = parse_ts(row.get("ts_utc") or "", UTC)
                if dt is None:
                    continue
                val = "" if _blank(row.get("state")) else row.get("state")
                events.setdefault((tent, col), []).append((dt.astimezone(UTC), val))
    for k in events:
        events[k].sort(key=lambda x: x[0])
    return events


def tentlog_at(events, tent, col, dt, max_gap_min=MAX_GAP_MIN):
    series = events.get((tent, col)) or events.get(("both", col))
    if not series or dt is None:
        return ""
    dt = dt.astimezone(UTC)
    times = [x[0] for x in series]
    i = bisect.bisect_right(times, dt) - 1
    if i < 0:
        return ""
    age = (dt - times[i]).total_seconds() / 60.0
    if age > max_gap_min + 0.5:
        if col not in STICKY_COLS or age > 24 * 60:
            return ""
    return series[i][1]


def load_decisions(path):
    path = Path(path)
    if not path.exists():
        return []
    rows = []
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            dt = parse_ts(row.get("ts_local") or row.get("ts") or "", TZ)
            if dt is None:
                continue
            rows.append((dt.astimezone(UTC), row))
    rows.sort(key=lambda x: x[0])
    return rows


def join_decision(decisions, dt, window_min=DECISION_WINDOW_MIN):
    if not decisions or dt is None:
        return None
    dt = dt.astimezone(UTC)
    times = [x[0] for x in decisions]
    i = bisect.bisect_right(times, dt) - 1
    if i < 0:
        return None
    age = (dt - times[i]).total_seconds() / 60.0
    if age > window_min + 0.5:
        return None
    return decisions[i]


def format_4x4_action(p2, p5):
    p2 = (p2 or "").strip()
    p5 = (p5 or "").strip()
    if not p2 and not p5:
        return ""
    return f"{p2 or '-'}/{p5 or '-'}"


def overlay(dst, key, val):
    if not _blank(val) and _blank(dst.get(key)):
        dst[key] = val


def apply_map(dst, sample, mapping):
    if not sample:
        return
    for src, dest in mapping.items():
        overlay(dst, dest, sample.get(src))


def apply_wx(row, dt, wx_index):
    row.update(WX.wx_fields(WX.lookup(dt, wx_index) if wx_index else None))


def apply_writer(row, key, writer):
    wr = writer.get(key) if key else None
    if wr:
        overlay(row, "active_host", wr.get("active_host"))
        overlay(row, "writer", wr.get("writer"))
    if _blank(row.get("writer")) and not _blank(row.get("active_host")):
        row["writer"] = row["active_host"]


def build_4x4_row(clean, sample, events, decisions, writer, wx_index):
    dt = parse_ts(clean.get("ts_utc") or "", UTC)
    row = {c: "" for c in COLS_4X4_FULL}
    for c, v in clean.items():
        if c in row and not _blank(v):
            row[c] = v
    if not _blank(row.get("room_temp_f")) or not _blank(row.get("room_rh_pct")):
        row["room_source"] = "4x4_controller"
    apply_map(row, sample, SAMPLE_4X4)
    if dt is not None:
        for col in (
            "light_mode", "light_set", "light_cur",
            "exhaust_mode", "exhaust_set", "exhaust_cur",
            "heater_mode", "heater_set", "heater_cur",
            "dehum_mode", "dehum_set", "dehum_cur",
            "canopy_mode", "canopy_set", "canopy_cur",
            "light_fan_mode", "light_fan_set", "light_fan_cur",
            "active_host",
        ):
            tent = "both" if col == "active_host" else "4x4"
            overlay(row, col, tentlog_at(events, tent, col, dt))
        for cur, speed in (
            ("light_cur", "out1_light_speed"),
            ("exhaust_cur", "out2_exhaust_speed"),
            ("heater_cur", "out3_heater_speed"),
            ("dehum_cur", "out4_dehum_speed"),
            ("canopy_cur", "out5_canopy_fan_speed"),
            ("light_fan_cur", "out6_light_fan_speed"),
        ):
            if _blank(row.get(cur)) and not _blank(row.get(speed)):
                row[cur] = row[speed]
    dec = join_decision(decisions, dt)
    if dec:
        dts, drow = dec
        row["ai_p2_suggest"] = drow.get("p2_suggest") or ""
        row["ai_p5_suggest"] = drow.get("p5_suggest") or ""
        row["ai_action"] = format_4x4_action(row["ai_p2_suggest"], row["ai_p5_suggest"]) or (drow.get("action") or "")
        row["ai_reason"] = drow.get("reason") or ""
        row["ai_applied"] = drow.get("applied") or ""
        row["ai_decision_ts"] = dts.astimezone(TZ).isoformat(timespec="seconds")
    apply_writer(row, minute_utc_key(dt), writer)
    apply_wx(row, dt, wx_index)
    return row


def build_2x2_row(clean, sample, events, decisions, writer, wx_index, room_by_ts):
    dt = parse_ts(clean.get("ts_utc") or "", UTC)
    row = {c: "" for c in COLS_2X2_FULL}
    for c, v in clean.items():
        if c in row and not _blank(v):
            row[c] = v
    key = minute_utc_key(dt)
    native_room = not _blank(row.get("room_temp_f")) or not _blank(row.get("room_rh_pct"))
    if native_room:
        row["room_source"] = "2x2"
    else:
        room = room_by_ts.get(key) if key else None
        if room:
            for c in ("room_temp_f", "room_rh_pct", "room_vpd_kpa"):
                if not _blank(room.get(c)):
                    row[c] = room[c]
            if not _blank(row.get("room_temp_f")) or not _blank(row.get("room_rh_pct")):
                row["room_source"] = "4x4_controller"
    apply_map(row, sample, SAMPLE_2X2)
    if dt is not None:
        for col in (
            "fan_mode", "fan_setting", "hum_state", "hum_mode", "hum_mist",
            "hum_probe_temp_f", "hum_probe_rh", "hum_probe_vpd",
            "room2x2_temp_f", "room2x2_rh_pct", "room2x2_vpd_kpa", "active_host",
        ):
            tent = "both" if col == "active_host" else "2x2"
            overlay(row, col, tentlog_at(events, tent, col, dt))
        if not _blank(row.get("room2x2_temp_f")) or not _blank(row.get("room2x2_rh_pct")):
            row["room2x2_source"] = "dht11"
    dec = join_decision(decisions, dt)
    if dec:
        dts, drow = dec
        overlay(row, "ai_action", drow.get("action"))
        overlay(row, "ai_hum_action", drow.get("hum_action"))
        if drow.get("action"):
            row["ai_action"] = drow.get("action")
        if drow.get("hum_action"):
            row["ai_hum_action"] = drow.get("hum_action")
        row["ai_reason"] = drow.get("reason") or ""
        row["ai_applied"] = drow.get("applied") or ""
        row["ai_decision_ts"] = dts.astimezone(TZ).isoformat(timespec="seconds")
    apply_writer(row, key, writer)
    apply_wx(row, dt, wx_index)
    return row


WATER_LOG = HIST / "watering_log.csv"
DHT_LOG = HIST / "dht11_room2x2.csv"
DHT_REMOTE = "piuser@tentai-pi:/srv/tentbackups/logs/dht11_room2x2.csv"


def load_watering(path=None):
    path = Path(path) if path else WATER_LOG
    if not path.exists():
        return []
    rows = []
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            dt = parse_ts(row.get("ts_utc") or row.get("ts_local_et") or "", UTC if row.get("ts_utc") else TZ)
            if dt is None:
                continue
            row["_dt"] = dt.astimezone(UTC)
            rows.append(row)
    rows.sort(key=lambda r: r["_dt"])
    return rows


def attach_watering(rows, tent, watering):
    evs = [w for w in watering if (w.get("tent") or "") == tent]
    for row in rows:
        dt = parse_ts(row.get("ts_utc") or "", UTC)
        if dt is None:
            continue
        last = None
        event = None
        key = minute_utc_key(dt)
        dt_end = dt.astimezone(UTC).replace(second=59, microsecond=999999)
        for ev in evs:
            if ev["_dt"] <= dt_end:
                last = ev
                if minute_utc_key(ev["_dt"]) == key:
                    event = ev
            else:
                break
        if event:
            row["watering_event"] = "1"
            row["watering_kind"] = event.get("kind") or ""
            row["watering_volume_ml"] = event.get("volume_ml") or ""
        if last:
            mins = int((dt.astimezone(UTC) - last["_dt"]).total_seconds() // 60)
            row["minutes_since_last_watering"] = mins
            row["last_watering_volume_ml"] = last.get("volume_ml") or ""
            row["last_watering_kind"] = last.get("kind") or ""
            row["last_watering_ts"] = last.get("ts_local_et") or last.get("ts_utc") or ""
    return rows


def attach_dehum(rows, dehum_dec, window_min=DECISION_WINDOW_MIN):
    """Join the AI dehumidifier trigger decisions (decisions_dehum.csv) to 4x4 rows, nearest prior cycle within the window."""
    if not dehum_dec:
        return rows
    for row in rows:
        dec = join_decision(dehum_dec, parse_ts(row.get("ts_utc") or "", UTC), window_min)
        if not dec:
            continue
        dts, d = dec
        row["ai_dehum_action"] = d.get("action") or ""
        row["ai_dehum_trigger_before"] = d.get("trigger_before") or ""
        row["ai_dehum_trigger_target"] = d.get("trigger_target") or ""
        row["ai_dehum_trigger_after"] = d.get("trigger_after") or ""
        row["ai_dehum_applied"] = d.get("applied") or ""
        row["ai_dehum_reason"] = d.get("reason") or ""
        row["ai_dehum_decision_ts"] = dts.astimezone(TZ).isoformat(timespec="seconds")
    return rows


def load_dht(path=None):
    path = Path(path) if path else DHT_LOG
    if not path.exists():
        return {}
    by = {}
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            if (row.get("status") or "ok") not in ("ok", ""):
                continue
            key = minute_utc_key(parse_ts(row.get("ts_utc") or "", UTC))
            if key:
                by[key] = row
    return by


def attach_dht(rows, dht_by, max_age_min=15):
    if not dht_by:
        return rows
    keys = sorted(dht_by)
    import bisect
    for row in rows:
        dt = parse_ts(row.get("ts_utc") or "", UTC)
        key = minute_utc_key(dt)
        if not key:
            continue
        if not _blank(row.get("room2x2_temp_f")):
            if _blank(row.get("room2x2_source")):
                row["room2x2_source"] = "dht11"
            continue
        i = bisect.bisect_right(keys, key) - 1
        if i < 0:
            continue
        src_key = keys[i]
        src_dt = parse_ts(src_key, UTC)
        age = (dt - src_dt).total_seconds() / 60.0 if dt and src_dt else 999
        if age < 0 or age > max_age_min + 0.5:
            continue
        src = dht_by[src_key]
        row["room2x2_temp_f"] = src.get("temp_f") or ""
        row["room2x2_rh_pct"] = src.get("rh_pct") or ""
        row["room2x2_vpd_kpa"] = src.get("vpd_kpa") or ""
        row["room2x2_source"] = "dht11"
    return rows


def pull_dht_csv(dest=None):
    """Copy the Pi DHT log if tentai-pi is reachable. Failures are silent."""
    import subprocess
    dest = Path(dest) if dest else DHT_LOG
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
             "tentai-pi:/srv/tentbackups/logs/dht11_room2x2.csv", str(dest)],
            check=False, timeout=20, capture_output=True,
        )
    except Exception:
        pass



def write_csv(path, cols, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})
    tmp.replace(path)


def append_csv(path, cols, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if new_file:
            w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})


def load_clean(path):
    path = Path(path)
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        return list(csv.DictReader(f))


def existing_header(path):
    path = Path(path)
    if not path.exists():
        return None
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        try:
            return next(csv.reader(f))
        except StopIteration:
            return None


def last_ts(path):
    path = Path(path)
    if not path.exists():
        return None
    last = None
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            last = row.get("ts_utc")
    return last


def count_rows(path):
    path = Path(path)
    if not path.exists():
        return 0
    with path.open(encoding="utf-8", errors="replace") as f:
        return max(sum(1 for _ in f) - 1, 0)


def room_index_from_clean(rows4):
    out = {}
    for r in rows4:
        key = minute_utc_key(parse_ts(r.get("ts_utc") or "", UTC))
        if not key:
            continue
        out[key] = {
            "room_temp_f": r.get("room_temp_f") or "",
            "room_rh_pct": r.get("room_rh_pct") or "",
            "room_vpd_kpa": r.get("room_vpd_kpa") or "",
        }
    return out


def build_one(name, src, out, cols, builder, cleans, samples, events, decisions,
              writer, wx_index, extra, rebuild, report, stats):
    extra = dict(extra or {})
    watering = extra.pop("_watering", [])
    dht_by = extra.pop("_dht", {})
    dehum_dec = extra.pop("_dehum", [])
    out = Path(out)
    header = existing_header(out)
    do_rebuild = rebuild or (header is not None and list(header) != list(cols))
    if do_rebuild or not out.exists():
        rows = []
        for clean in cleans:
            dt = parse_ts(clean.get("ts_utc") or "", UTC)
            key = minute_utc_key(dt)
            rows.append(builder(clean, samples.get(key), events, decisions, writer, wx_index, **extra))
        rows = attach_watering(rows, "4x4" if "4x4" in name else "2x2", watering)
        if "4x4" in name:
            rows = attach_dehum(rows, dehum_dec)
        if "2x2" in name:
            rows = attach_dht(rows, dht_by)
        write_csv(out, cols, rows)
        mode = "rebuilt" if header else "created"
        first = rows[0]["ts_utc"] if rows else ""
        last = rows[-1]["ts_utc"] if rows else ""
        stats[name] = {"rows": len(rows), "added": len(rows), "mode": mode, "first": first, "last": last}
        report.append(f"{name} {mode} rows={len(rows)} first={first} last={last} -> {out}")
        return stats[name]
    cutoff = last_ts(out)
    added = []
    for clean in cleans:
        ts = clean.get("ts_utc") or ""
        if cutoff and ts <= cutoff:
            continue
        dt = parse_ts(ts, UTC)
        key = minute_utc_key(dt)
        added.append(builder(clean, samples.get(key), events, decisions, writer, wx_index, **extra))
    added = attach_watering(added, "4x4" if "4x4" in name else "2x2", watering)
    if "4x4" in name:
        added = attach_dehum(added, dehum_dec)
    if "2x2" in name:
        added = attach_dht(added, dht_by)
    if added:
        append_csv(out, cols, added)
    n = count_rows(out)
    last = added[-1]["ts_utc"] if added else cutoff
    stats[name] = {"rows": n, "added": len(added), "mode": "appended", "first": cutoff, "last": last}
    report.append(f"{name} appended added={len(added)} total={n} last={last} -> {out}")
    return stats[name]


def run(clean_dir=CLEAN, sample_dir=SAMPLES, full_dir=FULL, tentlog_dir=TENTLOG,
        decisions_4=DECISIONS_4, decisions_2=DECISIONS_2, writer_log=WRITER_LOG, decisions_dehum=None,
        weather_cache=None, rebuild=False, update_weather=True,
        fetch_archive_fn=None, fetch_recent_fn=None):
    clean_dir = Path(clean_dir)
    full_dir = Path(full_dir)
    full_dir.mkdir(parents=True, exist_ok=True)
    report = []
    cache_path = Path(weather_cache) if weather_cache else WX.CACHE
    wx_by = {}
    if update_weather:
        kwargs = {}
        if fetch_archive_fn:
            kwargs["fetch_archive_fn"] = fetch_archive_fn
        if fetch_recent_fn:
            kwargs["fetch_recent_fn"] = fetch_recent_fn
        try:
            wx_by, added = WX.update_cache(cache_path, **kwargs)
            report.append(f"weather cache rows={len(wx_by)} added_or_replaced={added}")
        except Exception as e:
            wx_by = WX.load_cache(cache_path)
            report.append(
                f"weather update failed ({type(e).__name__}: {e}); using cache rows={len(wx_by)}"
            )
    else:
        wx_by = WX.load_cache(cache_path)
        report.append(f"weather cache (no fetch) rows={len(wx_by)}")
    wx_index = WX.index_for_lookup(wx_by)

    watering_path = Path(clean_dir).parent / "watering_log.csv"
    dht_path = Path(clean_dir).parent / "dht11_room2x2.csv"
    try:
        if Path(clean_dir).resolve() == CLEAN.resolve():
            pull_dht_csv(dht_path)
    except Exception:
        pass
    watering = load_watering(watering_path)
    dht_by = load_dht(dht_path)
    samples = load_samples(sample_dir)
    events = load_tentlog(tentlog_dir)
    dec4 = load_decisions(decisions_4)
    dec2 = load_decisions(decisions_2)
    dec_dehum = load_decisions(decisions_dehum if decisions_dehum is not None else Path(decisions_4).parent / "decisions_dehum.csv")
    writer = load_csv_by_minute(writer_log)
    report.append(
        f"sources samples={len(samples)} tentlog_series={len(events)} "
        f"decisions_4x4={len(dec4)} decisions_2x2={len(dec2)} writer_log={len(writer)}"
    )

    rows4 = load_clean(clean_dir / "tent_4x4.csv")
    rows2 = load_clean(clean_dir / "tent_2x2.csv")
    room_by_ts = room_index_from_clean(rows4)
    stats = {}
    build_one(
        "4x4", clean_dir / "tent_4x4.csv", full_dir / "tent_4x4_full.csv",
        COLS_4X4_FULL, build_4x4_row, rows4, samples, events, dec4, writer, wx_index,
        {"_watering": watering, "_dht": dht_by, "_dehum": dec_dehum}, rebuild, report, stats,
    )
    build_one(
        "2x2", clean_dir / "tent_2x2.csv", full_dir / "tent_2x2_full.csv",
        COLS_2X2_FULL, build_2x2_row, rows2, samples, events, dec2, writer, wx_index,
        {"room_by_ts": room_by_ts, "_watering": watering, "_dht": dht_by}, rebuild, report, stats,
    )
    text = "Full table build\n" + "\n".join(report) + "\n"
    (full_dir / "build_full_report.txt").write_text(text, encoding="utf-8")
    return {"stats": stats, "report": report}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build or append history/full training tables")
    ap.add_argument("--rebuild", action="store_true", help="rewrite both full tables from clean masters")
    ap.add_argument("--no-weather-fetch", action="store_true")
    ap.add_argument("--clean-dir", default=str(CLEAN))
    ap.add_argument("--full-dir", default=str(FULL))
    ap.add_argument("--sample-dir", default=str(SAMPLES))
    ap.add_argument("--tentlog-dir", default=str(TENTLOG))
    args = ap.parse_args(argv)
    result = run(
        clean_dir=args.clean_dir, sample_dir=args.sample_dir, full_dir=args.full_dir,
        tentlog_dir=args.tentlog_dir, rebuild=args.rebuild,
        update_weather=not args.no_weather_fetch,
    )
    print("\n".join(result["report"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
