#!/usr/bin/env python3
"""Read-only 1-minute sampler for both tents. Writes history/samples/YYYY-MM-DD.csv.

Never writes a Home Assistant entity or tent port. Does not import the control loops.
Usage: python3 ~/tentai/tools/sample_minute.py
       python3 ~/tentai/tools/sample_minute.py --states-file FILE --out-dir DIR   # tests
"""
from __future__ import annotations

import os
import argparse, bisect, csv, gzip, json, socket, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path.home() / "tentai"
SAMPLE_DIR = DIR / "history" / "samples"
TOKEN_FILE = Path.home() / ".config" / "tent" / "ha_token.txt"
HA = os.environ.get("TENTAI_HA_URL", "http://ha.example.lan")
TZ = ZoneInfo("America/New_York")
P = "grow_controller_4x4_"
KEEP_UNCOMPRESSED_DAYS = 2
KEEP_GZ_DAYS = 180
ROLES_4X4 = (("light", 1), ("inline_fan", 2), ("heater", 3),
             ("dehumidifier", 4), ("canopy_fan", 5), ("light_fan", 6))

COLS = [
    "ts_utc", "ts_local_et",
    "t4_tent_temp_f", "t4_tent_rh_pct", "t4_tent_vpd_kpa",
    "t4_room_temp_f", "t4_room_rh_pct", "t4_room_vpd_kpa",
    "t4_co2_ppm", "t4_light_level_0_10",
    "t4_light_mode", "t4_light_set", "t4_light_cur", "t4_light_on",
    "t4_inline_fan_mode", "t4_inline_fan_set", "t4_inline_fan_cur", "t4_inline_fan_on",
    "t4_heater_mode", "t4_heater_set", "t4_heater_cur", "t4_heater_on",
    "t4_dehumidifier_mode", "t4_dehumidifier_set", "t4_dehumidifier_cur", "t4_dehumidifier_on",
    "t4_dehumidifier_auto_mode", "t4_dehumidifier_hi_trigger", "t4_dehumidifier_trigger_enabled",
    "t4_canopy_fan_mode", "t4_canopy_fan_set", "t4_canopy_fan_cur", "t4_canopy_fan_on",
    "t4_light_fan_mode", "t4_light_fan_set", "t4_light_fan_cur", "t4_light_fan_on",
    "t4_ai_action", "t4_ai_dehum_action",
    "t4_soil_plant_a_moisture_pct", "t4_soil_plant_a_temp_f", "t4_soil_plant_a_battery_pct",
    "t2_tent_temp_f", "t2_tent_rh_pct", "t2_tent_vpd_kpa",
    "t2_exhaust", "t2_fan_setting", "t2_fan_mode",
    "t2_hum_state", "t2_hum_mode", "t2_hum_mist",
    "t2_ai_action", "t2_ai_hum_action",
    "t2_soil_plant_b_moisture_pct", "t2_soil_plant_b_temp_f", "t2_soil_plant_b_battery_pct",
    "t2_soil_plant_c_moisture_pct", "t2_soil_plant_c_temp_f", "t2_soil_plant_c_battery_pct",
    "flags",
]
ENT = {
    "t4_tent_temp_f": f"sensor.{P}probe_sensor_probe_temperature",
    "t4_tent_rh_pct": f"sensor.{P}probe_sensor_probe_humidity",
    "t4_tent_vpd_kpa": f"sensor.{P}probe_sensor_probe_vpd",
    "t4_room_temp_f": f"sensor.{P}controller_temperature",
    "t4_room_rh_pct": f"sensor.{P}controller_humidity",
    "t4_room_vpd_kpa": f"sensor.{P}controller_vpd",
    "t4_co2_ppm": f"sensor.{P}co2_light_sensor_co2",
    "t4_light_level_0_10": f"sensor.{P}co2_light_sensor_light_level",
    "t2_tent_temp_f": "sensor.tent_2x2_temperature",
    "t2_tent_rh_pct": "sensor.tent_2x2_humidity",
    "t2_tent_vpd_kpa": "sensor.tent_2x2_vpd",  # RAW HA values only; 2x2 AI sensor offsets are not applied here
    "t2_exhaust": "sensor.tent_2x2_fan_level",
    "t2_fan_setting": "number.tent_2x2_fan_level_setting",
    "t2_fan_mode": "sensor.tent_2x2_fan_mode",
    "t2_hum_state": "humidifier.aerostream_h05_humidifier",
    "t2_hum_mist": "number.aerostream_h05_mist_level",
}
# Port 4 controller trigger (the lever the loop steers) and its enable switch, read-only here.
ENT["t4_dehumidifier_auto_mode"] = f"select.{P}port_4_auto_settings_mode"
ENT["t4_dehumidifier_hi_trigger"] = f"number.{P}port_4_humidity_high_trigger"
ENT["t4_dehumidifier_trigger_enabled"] = f"switch.{P}port_4_humidity_high_trigger_enabled"
for _role, _n in ROLES_4X4:
    ENT[f"t4_{_role}_mode"] = f"select.{P}port_{_n}_active_mode"
    ENT[f"t4_{_role}_set"] = f"number.{P}port_{_n}_on_power"
    ENT[f"t4_{_role}_cur"] = f"sensor.{P}port_{_n}_current_power"
    ENT[f"t4_{_role}_on"] = f"binary_sensor.{P}port_{_n}_state"

# Read-only Third Reality soil probes. Never used for actuation.
# Probe 1 Plant A is in the 4x4; probes 2 Plant B and 3 Plant C are in the 2x2.
SOIL_ENT = {
    "t4_soil_plant_a_moisture_pct": "sensor.soil_probe_1_soil_moisture",
    "t4_soil_plant_a_temp_f": "sensor.soil_probe_1_temperature",
    "t4_soil_plant_a_battery_pct": "sensor.soil_probe_1_battery",
    "t2_soil_plant_b_moisture_pct": "sensor.soil_probe_2_soil_moisture",
    "t2_soil_plant_b_temp_f": "sensor.soil_probe_2_temperature",
    "t2_soil_plant_b_battery_pct": "sensor.soil_probe_2_battery",
    "t2_soil_plant_c_moisture_pct": "sensor.soil_probe_3_soil_moisture",
    "t2_soil_plant_c_temp_f": "sensor.soil_probe_3_temperature",
    "t2_soil_plant_c_battery_pct": "sensor.soil_probe_3_battery",
}
ENT.update(SOIL_ENT)
SOIL_COLS = list(SOIL_ENT)

TEXT_COLS = {"t2_fan_mode", "t2_hum_state", "t2_hum_mode", "t4_dehumidifier_auto_mode",
             "t4_ai_action", "t4_ai_dehum_action", "t2_ai_action", "t2_ai_hum_action"} | {f"t4_{r}_mode" for r, _ in ROLES_4X4}
ON_COLS = {f"t4_{r}_on" for r, _ in ROLES_4X4} | {"t4_dehumidifier_trigger_enabled"}


def _num(s):
    if s in (None, "", "unknown", "unavailable", "none"):
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else f"{v:.4g}"
    return str(v)


def light_0_10(v):
    if v is None:
        return None
    return round(v / 10.0, 3) if v > 10 else v


def _state(states, ent):
    st = states.get(ent) or {}
    if isinstance(st, dict):
        return st.get("state"), st.get("attributes") or {}
    return st, {}



def format_4x4_action_from_row(row):
    """Map decisions.csv p2_suggest/p5_suggest to the t4_ai_action string."""
    p2 = (row.get("p2_suggest") or "").strip()
    p5 = (row.get("p5_suggest") or "").strip()
    if not p2 and not p5:
        return ""
    return f"{p2 or '-'}/{p5 or '-'}"


def last_4x4_action(path):
    path = Path(path)
    if not path.exists():
        return ""
    try:
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            return ""
        return format_4x4_action_from_row(rows[-1])
    except Exception:
        return ""


def last_dehum_action(path):
    """Last AI dehumidifier trigger decision, e.g. 'down 58->57' or 'hold 58'. Read-only."""
    path = Path(path)
    if not path.exists():
        return ""
    try:
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            return ""
        r = rows[-1]
        act = (r.get("action") or "").strip()
        a, b = (r.get("trigger_before") or "").strip(), (r.get("trigger_after") or "").strip()
        if not act:
            return ""
        return f"{act} {a}->{b}" if act != "hold" and a and b and a != b else f"{act} {b or a}".strip()
    except Exception:
        return ""


def last_decision(path, fields):
    """Read the last row of a local decisions CSV. Read-only; never writes."""
    path = Path(path)
    out = {k: "" for k in fields}
    if not path.exists():
        return out
    try:
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            return out
        row = rows[-1]
        for k, col in fields.items():
            out[k] = row.get(col) or ""
    except Exception:
        pass
    return out


def load_states(states_file=None, token_file=TOKEN_FILE, ha=HA, timeout=10):
    if states_file:
        data = json.loads(Path(states_file).read_text())
        if isinstance(data, dict):
            return data, ""
        return {s["entity_id"]: s for s in data}, ""
    token = Path(token_file).read_text(encoding="utf-8-sig").strip()
    req = urllib.request.Request(ha + "/api/states",
                                 headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode())
    return {s["entity_id"]: s for s in data}, ""


def build_row(states, now, flags=""):
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    now = now.astimezone(TZ).replace(second=0, microsecond=0)
    utc = now.astimezone(timezone.utc)
    row = {"ts_utc": utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "ts_local_et": now.isoformat(timespec="seconds"),
           "flags": flags}
    missing = []
    for col, ent in ENT.items():
        val, attrs = _state(states, ent)
        if col in TEXT_COLS:
            row[col] = "" if val in (None, "", "unknown", "unavailable") else str(val)
            if col == "t2_hum_state":
                row["t2_hum_mode"] = attrs.get("mode") or ""
        elif col in ON_COLS:
            if val in ("on", "off"):
                row[col] = 1 if val == "on" else 0
            else:
                cur = _num((_state(states, ENT.get(col.replace("_on", "_cur"), ""))[0]))
                row[col] = None if cur is None else (1 if cur > 0 else 0)
        elif col == "t4_light_level_0_10":
            row[col] = light_0_10(_num(val))
        else:
            row[col] = _num(val)
        if row.get(col) in (None, "") and col.startswith(("t4_tent_", "t2_tent_")):
            missing.append(col)
    # Derived on flags if binary missing but current power present
    for role, _ in ROLES_4X4:
        onk, curk = f"t4_{role}_on", f"t4_{role}_cur"
        if row.get(onk) is None and row.get(curk) is not None:
            row[onk] = 1 if row[curk] > 0 else 0
    # AI last action from local decision logs (no HA entity exists for this)
    row["t4_ai_action"] = last_4x4_action(DIR / "decisions.csv")
    row["t4_ai_dehum_action"] = last_dehum_action(DIR / "decisions_dehum.csv")
    d2 = last_decision(DIR / "decisions2x2.csv", {"t2_ai_action": "action", "t2_ai_hum_action": "hum_action"})
    row.update(d2)
    if missing:
        row["flags"] = ";".join([p for p in [flags, "dropout"] if p])
    return row



WRITER_LOG = DIR / "history" / "writer_log.csv"


def append_writer_log(row, states, out_dir):
    """Append ts/host to writer_log.csv when writing the live sample dir only."""
    if Path(out_dir).resolve() != SAMPLE_DIR.resolve():
        return
    host, _ = _state(states, "input_text.tentai_active_host")
    if host in (None, "", "unknown", "unavailable"):
        host = socket.gethostname()
    WRITER_LOG.parent.mkdir(parents=True, exist_ok=True)
    new_file = not WRITER_LOG.exists()
    with open(WRITER_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["ts_utc", "ts_local_et", "active_host", "writer"])
        if new_file:
            w.writeheader()
        w.writerow({
            "ts_utc": row.get("ts_utc") or "",
            "ts_local_et": row.get("ts_local_et") or "",
            "active_host": host or "",
            "writer": host or "",
        })



def ensure_header(path, cols=None):
    """Rewrite a daily sample CSV if its header is missing newer columns. Old values kept; new cols blank."""
    path = Path(path)
    cols = list(cols or COLS)
    if not path.exists():
        return False
    with open(path, newline="", encoding="utf-8") as f:
        rdr = csv.DictReader(f)
        header = list(rdr.fieldnames or [])
        if header == cols:
            return False
        rows = list(rdr)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow({c: row.get(c, "") for c in cols})
    tmp.replace(path)
    return True


def _parse_ha_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_ha_history(entity_ids, start, end, token_file=TOKEN_FILE, ha=HA, timeout=60):
    """Read-only HA history fetch. Returns {entity_id: [(aware datetime, state_str), ...]}."""
    token = Path(token_file).read_text(encoding="utf-8-sig").strip()
    start_s = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    end_s = end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    q = urllib.parse.urlencode({
        "filter_entity_id": ",".join(entity_ids),
        "end_time": end_s,
        "significant_changes_only": "0",
        "minimal_response": "0",
    })
    url = ha.rstrip("/") + "/api/history/period/" + urllib.parse.quote(start_s) + "?" + q
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode())
    out = {e: [] for e in entity_ids}
    for series in data or []:
        for pt in series or []:
            eid = pt.get("entity_id")
            if eid not in out:
                continue
            dt = _parse_ha_ts(pt.get("last_updated") or pt.get("last_changed") or pt.get("last_reported"))
            if dt is None:
                continue
            out[eid].append((dt.astimezone(timezone.utc), pt.get("state")))
    for eid in out:
        out[eid].sort(key=lambda x: x[0])
    return out


def history_value_at(series, when):
    """Last known state at or before `when`, or None."""
    if not series or when is None:
        return None
    when = when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)
    times = [t for t, _ in series]
    i = bisect.bisect_right(times, when) - 1
    if i < 0:
        return None
    return series[i][1]


def apply_soil_history(row, history_by_ent, when):
    """Fill blank soil sample columns from a preloaded HA history dict. Read-only."""
    filled = 0
    for col, ent in SOIL_ENT.items():
        if row.get(col) not in (None, ""):
            continue
        raw = history_value_at(history_by_ent.get(ent) or [], when)
        val = _num(raw)
        if val is None:
            continue
        row[col] = val
        filled += 1
    return filled


def backfill_soil_csv(path, history_by_ent, cols=None):
    """Fill blank soil columns in an existing daily sample CSV. Returns (rows_touched, cells_filled)."""
    path = Path(path)
    cols = list(cols or COLS)
    if not path.exists():
        return 0, 0
    ensure_header(path, cols)
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    touched = filled = 0
    for row in rows:
        when = _parse_ha_ts(row.get("ts_utc") or row.get("ts_local_et"))
        n = apply_soil_history(row, history_by_ent, when)
        if n:
            touched += 1
            filled += n
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow({c: _cell(row.get(c, "")) for c in cols})
    tmp.replace(path)
    return touched, filled


def backfill_soil_day(day=None, out_dir=SAMPLE_DIR, token_file=TOKEN_FILE, ha=HA, history_by_ent=None):
    """Backfill one local day's sample file from HA history (or a provided history dict)."""
    day = day or datetime.now(TZ).date()
    if isinstance(day, str):
        day = datetime.fromisoformat(day).date()
    start = datetime(day.year, day.month, day.day, tzinfo=TZ)
    end = start + timedelta(days=1)
    path = Path(out_dir) / f"{day.isoformat()}.csv"
    if history_by_ent is None:
        history_by_ent = fetch_ha_history(list(SOIL_ENT.values()), start, end, token_file=token_file, ha=ha)
    return path, *backfill_soil_csv(path, history_by_ent)


def append_row(row, out_dir=SAMPLE_DIR):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    day = row["ts_local_et"][:10]
    path = out_dir / f"{day}.csv"
    if path.exists():
        ensure_header(path, COLS)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow({c: _cell(row.get(c, "")) for c in COLS})
    return path


def rotate(out_dir=SAMPLE_DIR, now=None, keep_uncompressed=KEEP_UNCOMPRESSED_DAYS, keep_gz=KEEP_GZ_DAYS):
    now = now or datetime.now(TZ)
    out_dir = Path(out_dir)
    if not out_dir.exists():
        return []
    actions = []
    for p in sorted(out_dir.glob("*.csv")):
        try:
            day = datetime.fromisoformat(p.stem).replace(tzinfo=TZ)
        except ValueError:
            continue
        age = (now.date() - day.date()).days
        if age >= keep_uncompressed:
            gz = p.with_suffix(".csv.gz")
            if not gz.exists():
                with open(p, "rb") as src, gzip.open(gz, "wb") as dst:
                    dst.write(src.read())
            p.unlink()
            actions.append(f"gzip {p.name}")
    cutoff = now.date() - timedelta(days=keep_gz)
    for p in sorted(out_dir.glob("*.csv.gz")):
        try:
            day = datetime.fromisoformat(p.name.replace(".csv.gz", "")).replace(tzinfo=TZ)
        except ValueError:
            continue
        if day.date() < cutoff:
            p.unlink()
            actions.append(f"delete {p.name}")
    return actions


def run(states_file=None, out_dir=SAMPLE_DIR, now=None, rotate_files=True):
    flags = ""
    try:
        states, _ = load_states(states_file)
    except Exception as e:
        states, flags = {}, f"ha_unreachable:{type(e).__name__}"
    row = build_row(states, now or datetime.now(TZ), flags)
    path = append_row(row, out_dir)
    actions = rotate(out_dir, now or datetime.now(TZ)) if rotate_files else []
    return row, path, actions


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only 1-minute tent sampler")
    ap.add_argument("--states-file", default=None)
    ap.add_argument("--out-dir", default=str(SAMPLE_DIR))
    ap.add_argument("--no-rotate", action="store_true")
    ap.add_argument("--backfill-soil", metavar="YYYY-MM-DD", nargs="?", const="today",
                    help="fill blank soil columns in that day's sample CSV from HA history (today if omitted)")
    args = ap.parse_args(argv)
    if args.backfill_soil:
        day = None if args.backfill_soil == "today" else args.backfill_soil
        path, touched, filled = backfill_soil_day(day=day, out_dir=args.out_dir)
        print(f"backfill soil {path.name}: rows_touched={touched} cells_filled={filled}")
        return 0
    t0 = time.time()
    row, path, actions = run(args.states_file, args.out_dir, rotate_files=not args.no_rotate)
    print(f"sample {row['ts_local_et']} -> {path.name} flags={row.get('flags') or '-'} "
          f"{int((time.time()-t0)*1000)}ms" + (f" rotate:{','.join(actions)}" if actions else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
