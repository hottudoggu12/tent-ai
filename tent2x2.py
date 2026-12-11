#!/usr/bin/env python3
"""Tent AI for the 2x2 veg/clone tent (AC Infinity Controller 69 over BLE via the Pi bridge).

Same style as the 4x4 loop: deterministic, trend aware rules decide ONE +/-1 step on the inline fan
(port 1); the local model only explains. Hard limits are enforced in code. The only entity this file
may ever write is number.tent_2x2_fan_level_setting. Never touches the 4x4 or the controller's light port.
The humidifier is not controllable from here, so low RH can only be helped by less exhaust.
Env: TENTAI_MODE=apply|suggest (default apply for this unit), TENTAI_DRYRUN=1 computes and logs only.
Tunables live in tent2x2_config.json."""
import csv, json, math, os, sys, time, urllib.parse, uuid
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.expanduser("~/tentai"))
import loop as L
import stages
import ctrl2x2 as CX

DIR = L.DIR
CFG_FILE = os.path.join(DIR, "tent2x2_config.json")
STATE2 = os.path.join(DIR, "state2x2.json")
DECISIONS2 = os.path.join(DIR, "decisions2x2.csv")
CAL_LOG = os.path.join(DIR, "history", "calibration_log.csv")
CAL_EVENTS = os.path.join(DIR, "history", "calibration_events.csv")
GUN_READINGS = os.path.join(DIR, "history", "gun_readings.csv")
MODE = os.environ.get("TENTAI_MODE", "apply")
DRYRUN = os.environ.get("TENTAI_DRYRUN", "0") == "1"
import tentai_lock as LOCK
TAG = "T2x2"
E = {"temp": "sensor.tent_2x2_temperature", "rh": "sensor.tent_2x2_humidity", "vpd": "sensor.tent_2x2_vpd",
     "fan": "sensor.tent_2x2_fan_level", "mode": "sensor.tent_2x2_fan_mode", "set": "number.tent_2x2_fan_level_setting",
     "h_ent": "humidifier.aerostream_h05_humidifier", "h_mist": "number.aerostream_h05_mist_level",
     "h_water": "sensor.aerostream_h05_water_level", "h_conn": "binary_sensor.aerostream_h05_connected",
     "h_probe_t": "sensor.aerostream_h05_probe_temperature", "h_probe_rh": "sensor.aerostream_h05_probe_humidity",
     "h_probe_vpd": "sensor.aerostream_h05_probe_vpd"}
# Read-only Third Reality probe in the Plant C pot. Never used for actuation.
SOIL_PROBES = (
    (2, "Plant B", "sensor.soil_probe_2_soil_moisture",
     "sensor.soil_probe_2_temperature", "sensor.soil_probe_2_battery"),
    (3, "Plant C", "sensor.soil_probe_3_soil_moisture",
     "sensor.soil_probe_3_temperature", "sensor.soil_probe_3_battery"),
)
WRITABLE = {E["set"], E["h_mist"]}  # numeric writes: 2x2 fan setting and H05 mist level (turn_on/set_mode only as a prerequisite when misting)
FIELDS = ["ts_local", "mode", "period", "temp_f", "rh", "vpd", "fan_actual", "fan_setting", "ctl_mode", "action", "reason",
          "limit_notes", "applied", "approved_by", "hum_level", "hum_mode", "hum_action", "hum_note", "pulse_s",
          "raw_temp_f", "raw_rh", "raw_vpd", "offset_temp_f", "offset_rh"]


def cfg():
    return json.load(open(CFG_FILE))


def climate(c):
    """Active climate bands.

    The 2x2 is a permanent veg / mother / starting tent. It always uses the
    tuned bands in this config (RH 62-70, hard cap 70, mist stop 69, pulse ceiling 66), not the generic veg table.
    Flower, flip, and harvest stages are not applied here.
    """
    current = {"temp_day": c["temp_day"], "temp_night": c["temp_night"], "rh": c["rh"], "vpd": c["vpd"]}
    if c.get("permanent_veg", True):
        cap = float(c.get("down_rh_cap", 70))
        return {
            "name": "veg", "stage": "veg", "label": "Veg / mother (permanent)",
            "temp_day": tuple(current["temp_day"]), "temp_night": tuple(current["temp_night"]),
            "rh": tuple(current["rh"]), "vpd": tuple(current["vpd"]), "rh_cap": cap,
            "permanent_veg": True,
        }
    stage = stages.resolve_name("2x2", cfg_stage=c.get("stage"))
    cl = stages.climate_for("2x2", stage, current)
    cl["stage"] = stage
    return cl


def save_stage(name):
    key = stages.normalize(name)
    if not key:
        raise ValueError(f"unknown stage {name!r}")
    c = cfg()
    if c.get("permanent_veg", True):
        import stage_io
        err = stage_io.blocked_2x2_stage(key)
        if err:
            raise ValueError(err)
        key = "veg"
    c["stage"] = key
    c["permanent_veg"] = True
    json.dump(c, open(CFG_FILE, "w"), indent=2)
    return key


def live(msg):
    L.live(f"{TAG}  {msg}")


def load_state():
    try:
        return json.load(open(STATE2))
    except Exception:
        return {}


def save_state(st):
    json.dump(st, open(STATE2, "w"))


def log_decision(**kw):
    r = kw.pop("reading", None)
    if r:
        kw.setdefault("temp_f", r.get("t"))
        kw.setdefault("rh", r.get("rh"))
        kw.setdefault("vpd", r.get("vpd"))
        kw.setdefault("raw_temp_f", r.get("t_raw"))
        kw.setdefault("raw_rh", r.get("rh_raw"))
        kw.setdefault("raw_vpd", r.get("vpd_raw"))
        kw.setdefault("offset_temp_f", r.get("offset_temp_f"))
        kw.setdefault("offset_rh", r.get("offset_rh"))
        if r.get("h"):
            kw.setdefault("hum_level", r["h"].get("level"))
            kw.setdefault("hum_mode", r["h"].get("mode"))
    if os.path.exists(DECISIONS2):
        with open(DECISIONS2, encoding="utf-8") as f0:
            header = f0.readline()
        if "hum_level" not in header:  # header predates the humidifier columns: rotate once
            os.replace(DECISIONS2, DECISIONS2.replace(".csv", "_pre_humid.csv"))
            header = ""
        need_rewrite = header and any(col not in header for col in ("pulse_s", "raw_temp_f", "raw_rh", "raw_vpd"))
        if need_rewrite:
            with open(DECISIONS2, encoding="utf-8") as f0:
                rows = list(csv.DictReader(f0))
            with open(DECISIONS2, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
                w.writeheader()
                for row in rows:
                    w.writerow(row)
    new = not os.path.exists(DECISIONS2)
    with open(DECISIONS2, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(FIELDS)
        w.writerow(["" if kw.get(k) is None else kw.get(k, "") for k in FIELDS])


def period_info(now, c):
    on_h, off_h = c["lights_on_hour"], c["lights_off_hour"]
    lights_on = on_h <= now.hour < off_h
    flips = []
    for d in (0, -1, 1):
        base = (now + timedelta(days=d)).replace(minute=0, second=0, microsecond=0)
        for fh in (on_h, off_h):
            flips.append(base.replace(hour=fh))
    prev = max(f for f in flips if f <= now)
    nxt = min(f for f in flips if f > now)
    return lights_on, prev, nxt


def parse_ha_ts(raw):
    """Parse a Home Assistant last_updated / last_changed stamp. None if missing or invalid."""
    if not raw:
        return None
    if isinstance(raw, datetime):
        return raw
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except Exception:
        return None


CAL_LOG_FIELDS = ["timestamp_et", "raw_tent_temp_f", "corrected_tent_temp_f", "raw_tent_rh", "corrected_tent_rh",
                  "raw_tent_vpd", "corrected_vpd", "hum_probe_temp_f", "hum_probe_rh", "hum_probe_vpd",
                  "offset_temp_f", "offset_rh"]
CAL_EVENT_FIELDS = ["timestamp_et", "tent_temp_f_offset", "tent_rh_offset", "note"]
GUN_FIELDS = ["timestamp_et", "location_note", "gun_air_f", "gun_rh", "gun_vpd_air", "gun_leaf_f", "gun_vpd_leaf",
              "raw_tent_temp_f", "corrected_tent_temp_f", "raw_tent_rh", "corrected_tent_rh",
              "raw_tent_vpd", "corrected_vpd", "hum_probe_temp_f", "hum_probe_rh", "hum_probe_vpd",
              "offset_temp_f", "offset_rh", "implied_tent_temp_offset_f", "implied_tent_rh_offset",
              "implied_hum_temp_offset_f", "implied_hum_rh_offset", "ha_tent_ts", "ha_hum_ts"]


def svp_kpa(temp_f):
    """Magnus-Tetens saturation vapor pressure in kPa from air temperature in Fahrenheit."""
    if temp_f is None:
        return None
    t = (float(temp_f) - 32.0) * 5.0 / 9.0
    return 0.6108 * math.exp((17.27 * t) / (t + 237.3))


def vpd_kpa(temp_f, rh):
    """Air VPD in kPa from Fahrenheit temperature and RH percent. None if either input is missing."""
    if temp_f is None or rh is None:
        return None
    return svp_kpa(temp_f) * (1.0 - float(rh) / 100.0)


def sensor_offsets(c):
    """(tent_temp_f offset, tent_rh offset). Humidifier probe is never corrected."""
    so = (c or {}).get("sensor_offsets") or {}
    return float(so.get("tent_temp_f") or 0), float(so.get("tent_rh") or 0)


def apply_sensor_offsets(t_raw, rh_raw, c):
    """Return (t_corr, rh_corr, vpd_corr, offset_temp_f, offset_rh).

    Corrected VPD is recomputed from the corrected temperature and RH. The HA
    tent VPD entity is stored separately as the raw reading; it is not offset.
    """
    off_t, off_rh = sensor_offsets(c)
    t_corr = None if t_raw is None else float(t_raw) + off_t
    rh_corr = None if rh_raw is None else float(rh_raw) + off_rh
    return t_corr, rh_corr, vpd_kpa(t_corr, rh_corr), off_t, off_rh


def nearest_history_point(points, when):
    """Return (ts, value) from [(ts, value), ...] nearest to `when`, or (None, None)."""
    best = None
    for ts, val in points or []:
        if ts is None:
            continue
        try:
            dt = abs((ts - when).total_seconds())
        except Exception:
            continue
        # Prefer the closer sample; on a tie, prefer the one at or before `when`.
        if best is None or dt < best[0] or (abs(dt - best[0]) < 1e-9 and ts <= when < best[1]):
            best = (dt, ts, val)
    if best is None:
        return None, None
    return best[1], best[2]


def _csv_num(v, nd=3):
    if v is None or v == "":
        return ""
    try:
        return f"{float(v):.{nd}f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(v)


def _append_csv(path, fields, row):
    path = Path_if_needed(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in fields})


def Path_if_needed(path):
    return path if isinstance(path, str) else str(path)


def log_calibration_cycle(r, now, c, path=None):
    """Append one raw-versus-corrected row. Never raises into the control loop."""
    try:
        off_t, off_rh = sensor_offsets(c)
        h = r.get("h") or {}
        _append_csv(path or CAL_LOG, CAL_LOG_FIELDS, {
            "timestamp_et": (now or r.get("now")).isoformat(timespec="seconds") if (now or r.get("now")) else "",
            "raw_tent_temp_f": _csv_num(r.get("t_raw"), 3),
            "corrected_tent_temp_f": _csv_num(r.get("t"), 3),
            "raw_tent_rh": _csv_num(r.get("rh_raw"), 2),
            "corrected_tent_rh": _csv_num(r.get("rh"), 2),
            "raw_tent_vpd": _csv_num(r.get("vpd_raw"), 3),
            "corrected_vpd": _csv_num(r.get("vpd"), 3),
            "hum_probe_temp_f": _csv_num(h.get("own_t"), 3),
            "hum_probe_rh": _csv_num(h.get("own_rh"), 2),
            "hum_probe_vpd": _csv_num(h.get("own_vpd"), 3),
            "offset_temp_f": _csv_num(r.get("offset_temp_f", off_t), 3),
            "offset_rh": _csv_num(r.get("offset_rh", off_rh), 3),
        })
    except Exception as e:
        live(f"CAL  log failed ({type(e).__name__})")


def ensure_calibration_event(c, now=None, note="", path=None):
    """Append a row to calibration_events.csv when the configured offsets change."""
    off_t, off_rh = sensor_offsets(c)
    now = now or datetime.now(L.TZ)
    path = path or CAL_EVENTS
    last = None
    if os.path.exists(path) and os.path.getsize(path) > 0:
        with open(path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if rows:
            last = rows[-1]
    if last:
        try:
            if abs(float(last.get("tent_temp_f_offset") or 0) - off_t) < 1e-9 and abs(float(last.get("tent_rh_offset") or 0) - off_rh) < 1e-9:
                return False
        except (TypeError, ValueError):
            pass
    _append_csv(path, CAL_EVENT_FIELDS, {
        "timestamp_et": now.isoformat(timespec="seconds"),
        "tent_temp_f_offset": _csv_num(off_t, 3),
        "tent_rh_offset": _csv_num(off_rh, 3),
        "note": note or "sensor offset deployed or changed; ingest and the 1-minute sampler stay on raw HA values",
    })
    return True


def readings(states, now, c):
    g = lambda k: states.get(E[k], {}).get("state")
    lights_on, prev, nxt = period_info(now, c)
    cl = climate(c)
    tgt = tuple(cl["temp_day"] if lights_on else cl["temp_night"])
    t_raw, rh_raw, vpd_raw = L.num(g("temp")), L.num(g("rh")), L.num(g("vpd"))
    t_corr, rh_corr, vpd_corr, off_t, off_rh = apply_sensor_offsets(t_raw, rh_raw, c)
    r = {"now": now, "period": "day" if lights_on else "night", "lights_on": lights_on, "prev_flip": prev, "next_flip": nxt,
         "tgt": tgt, "stage": cl["stage"], "t_raw": t_raw, "rh_raw": rh_raw, "vpd_raw": vpd_raw,
         "t": t_corr, "rh": rh_corr, "vpd": vpd_corr, "offset_temp_f": off_t, "offset_rh": off_rh,
         "fan": L.num(g("fan")),
         "setting": L.num(g("set")), "ctl_mode": g("mode"),
         "bands": {"rh": tuple(cl["rh"]), "vpd": tuple(cl["vpd"]), "temp_day": tuple(cl["temp_day"]), "temp_night": tuple(cl["temp_night"])}}
    hs = states.get(E["h_ent"], {})
    ha = hs.get("attributes", {})
    probe_t = states.get(E["h_probe_t"], {}) if "h_probe_t" in E else states.get("sensor.aerostream_h05_probe_temperature", {})
    probe_rh = states.get(E.get("h_probe_rh", "sensor.aerostream_h05_probe_humidity"), {})
    probe_vpd = states.get(E.get("h_probe_vpd", "sensor.aerostream_h05_probe_vpd"), {})
    r["h"] = {"state": hs.get("state"), "mode": ha.get("mode"), "level": L.num(states.get(E["h_mist"], {}).get("state")),
              "avail": hs.get("state") not in (None, "unavailable", "unknown") and states.get(E["h_mist"], {}).get("state") not in (None, "unavailable", "unknown"),
              "conn": states.get(E["h_conn"], {}).get("state"), "water": L.num(states.get(E["h_water"], {}).get("state")),
              "water_warn": bool(ha.get("water_warning")),
              "own_t": L.num((probe_t or {}).get("state")),
              "own_rh": L.num((probe_rh or states.get("sensor.aerostream_h05_probe_humidity", {})).get("state")),
              "own_vpd": L.num((probe_vpd or {}).get("state"))}
    # Humidifier probe is recorded raw only. No offset is applied to it.
    rh_ent = states.get(E["rh"], {}) or {}
    r["rh_updated"] = parse_ha_ts(rh_ent.get("last_updated") or rh_ent.get("last_changed") or rh_ent.get("last_reported"))
    db = c["deadband"]
    st_ = lambda v, rg, d: None if v is None else ("low" if v < rg[0] - d else "high" if v > rg[1] + d else "ok")
    r["status"] = {"temp": st_(r["t"], tgt, db["temp"]), "rh": st_(r["rh"], cl["rh"], db["rh"]), "vpd": st_(r["vpd"], cl["vpd"], db["vpd"])}
    r["soil"] = L.read_soil(states, SOIL_PROBES)
    r["ctx"] = {"tent": "2x2 veg/clone tent, 18/6 lights", "time_et": now.strftime("%H:%M"), "lights": "on" if lights_on else "off",
                "status_vs_target": r["status"], "stage": cl["stage"],
                "targets": {"temp_f": list(tgt), "rh_pct": list(cl["rh"]), "vpd_kpa": list(cl["vpd"])},
                "tent": {"temp_f": r["t"], "rh": r["rh"], "vpd": r["vpd"],
                         "raw_temp_f": r["t_raw"], "raw_rh": r["rh_raw"], "raw_vpd": r["vpd_raw"],
                         "offset_temp_f": r["offset_temp_f"], "offset_rh": r["offset_rh"]},
                "inline_fan": {"setting": r["setting"], "actual": r["fan"], "controller_mode": r["ctl_mode"]},
                "humidifier": {"mist_level": r["h"]["level"], "mode": r["h"]["mode"], "water_warning": r["h"]["water_warn"]},
                "soil": L.soil_ctx(r["soil"]),
                "soil_note": "Read-only soil moisture for Plant B and Plant C in the 2x2 starting/clone tent. No watering actuation.",
                "note": "AC Infinity probe is the only humidity truth. Humidity first: the humidifier steps up before exhaust is cut for RH, and steps down before exhaust is raised for RH."}
    return r


def status_line(r, c):
    s = r["status"]
    f = lambda n, v, u, k: f"{n}=? " if v is None else f"{n}={v:.2f}{u} ({s.get(k) or '?'})" if n == "VPD" else f"{n}={v:.1f}{u} ({s.get(k) or '?'})"
    rh, vpd = r.get("bands", {}).get("rh", c["rh"]), r.get("bands", {}).get("vpd", c["vpd"])
    stg = r.get("stage") or c.get("stage") or "current"
    raw = ""
    if r.get("t_raw") is not None and r.get("offset_temp_f"):
        raw = f" [raw T {r['t_raw']:.1f}F"
        if r.get("vpd_raw") is not None:
            raw += f", VPD {r['vpd_raw']:.2f}"
        raw += "]"
    soil = ("  " + L.soil_line(r["soil"])) if r.get("soil") else ""
    return (f"{r['period']} {stg} (target {r['tgt'][0]:g}-{r['tgt'][1]:g}F, RH {rh[0]:g}-{rh[1]:g}, VPD {vpd[0]:g}-{vpd[1]:g})  "
            f"{f('T', r['t'], 'F', 'temp')}  {f('RH', r['rh'], '%', 'rh')}  {f('VPD', r['vpd'], '', 'vpd')}{raw}  "
            f"fan set={r['setting']} now={r['fan']} mode={r['ctl_mode']}  hum {r['h']['mode']} mist={r['h']['level']}" + ("  water_warn" if r["h"].get("water_warn") else "") + soil)


def rh_must_vent(r, c):
    """RH over the hard cap. r['rh'] is the smoothed RH (ctrlfix 2026-12-06); a single raw reading at/above
    rh_vent_raw (default 72, the urgent level) also counts so a real spike is never ignored."""
    if r.get("rh") is not None and r["rh"] > down_rh_cap_for(r, c):
        return True
    now_rh = r.get("rh_now")
    return now_rh is not None and now_rh >= float(c.get("rh_vent_raw", 72))


def safe_idle_level(c):
    return int(c.get("safe_idle_level", 2))


def lift_idle_if_off(st, r, now, can_apply, c, why):
    """Stale/pause fallback: never leave the exhaust fan at 0."""
    idle = safe_idle_level(c)
    cur = r.get("setting")
    if cur is None or cur >= idle or r.get("ctl_mode") != "on":
        return False
    if DRYRUN or not can_apply:
        live(f"SAFE IDLE  would lift fan {cur:g} -> {idle} ({why})")
        return False
    apply_level(idle, c)
    record_change(st, "up", cur, idle, now, "safe_idle")
    r["setting"] = idle
    live(f"SAFE IDLE  fan {cur:g} -> {idle} ({why})")
    save_state(st)
    return True


def down_rh_cap_for(r, c):
    """Named stages use the profile cap, except the 2x2 permanent veg tent keeps config down_rh_cap (70)."""
    if c.get("permanent_veg", True):
        return float(c.get("down_rh_cap", 70))
    rh_hi = r.get("rh_band") or (r.get("bands") or {}).get("rh") or c.get("rh") or (0, 0)
    stage = c.get("stage")
    if stage not in (None, "current"):
        cl = stages.climate_for("2x2", stage)
        if cl.get("rh_cap") is not None:
            return float(cl["rh_cap"])
        return stages.down_rh_cap(cl["rh"][1])
    return float(c.get("down_rh_cap", stages.down_rh_cap(rh_hi[1])))


def why_up(r, c):
    s, t = r["status"], r["t"]
    reasons, blocks = [], []
    if s.get("temp") == "high": reasons.append("temp high")
    if s.get("rh") == "high": reasons.append("RH high")
    if s.get("vpd") == "low": reasons.append("VPD low")
    if rh_must_vent(r, c): reasons.append("RH over cap")
    guard = bool(r.get("night_rh_guard"))
    if guard: reasons.append("night RH guard")
    if not reasons: blocks.append("no high-temp/high-RH/low-VPD signal")
    if s.get("temp") != "high" and not rh_must_vent(r, c) and not guard:  # a hot tent is cooled even when RH is low or VPD is high (heat is the bigger risk)
        if s.get("rh") == "low": blocks.append("RH is below target low")
        if s.get("vpd") == "high": blocks.append("VPD is above target high")
    if t is not None and t < r["tgt"][0] + c["up_floor_margin"] and not rh_must_vent(r, c) and not guard:
        blocks.append(f"temp {t:.1f}F is under floor+{c['up_floor_margin']}F")
    if t is None: blocks.append("no temp")
    return (True, "up: " + ", ".join(reasons)) if reasons and not blocks else (False, "up blocked: " + (", ".join(blocks) or "not indicated"))


def why_down(r, c):
    s, t, rh = r["status"], r["t"], r["rh"]
    reasons, blocks = [], []
    if s.get("rh") == "low": reasons.append("RH low")
    if s.get("vpd") == "high": reasons.append("VPD high")
    if s.get("temp") == "low": reasons.append("temp low")
    if not reasons: blocks.append("no low-temp/low-RH/high-VPD signal")
    if t is not None and t > r["tgt"][1]: blocks.append(f"temp {t:.1f}F is above band high {r['tgt'][1]:g}")
    cap = down_rh_cap_for(r, c)
    if rh is not None and rh > cap: blocks.append(f"RH {rh:.0f} is above {cap:g}")
    if CX.night_rh_guard_blocks_down(r, c, cap): blocks.append(f"night RH guard: RH {rh:.1f} not yet clearly below cap {cap:g}")
    if t is None: blocks.append("no temp")
    return (True, "down: " + ", ".join(reasons)) if reasons and not blocks else (False, "down blocked: " + (", ".join(blocks) or "not indicated"))


def fetch_series(now, minutes=None):
    if minutes is None:
        minutes = int(cfg().get("trend_window_min", stages.TREND_WINDOW_MIN)) + 15
    ids = [E["temp"], E["rh"], E["vpd"]]
    start = (now - timedelta(minutes=minutes)).astimezone(timezone.utc)
    q = urllib.parse.urlencode({"filter_entity_id": ",".join(ids), "end_time": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                                "minimal_response": "1", "no_attributes": "1"})
    path = "/api/history/period/" + urllib.parse.quote(start.strftime("%Y-%m-%dT%H:%M:%S+00:00")) + "?" + q
    out = {}
    for ser in L.ha_get(path):
        if not ser:
            continue
        key = next((k for k in ("temp", "rh", "vpd") if E[k] == ser[0].get("entity_id")), None)
        pts = []
        for row in ser:
            v = L.num(row.get("state")); ts = row.get("last_changed") or row.get("last_updated")
            if v is not None and ts:
                pts.append((datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(L.TZ), v))
        if key:
            out[key] = pts
    return out


def pressures(r, tr, c):
    s = r["status"]
    bands = r.get("bands") or {}
    band = {"temp": r["tgt"], "rh": tuple(bands.get("rh") or c["rh"]), "vpd": tuple(bands.get("vpd") or c["vpd"])}
    val = {"temp": r["t"], "rh": r["rh"], "vpd": r["vpd"]}
    ahead = int(c.get("trend_ahead_min", stages.TREND_AHEAD_MIN))
    w = {"temp": 4, "rh": 2, "vpd": 1}
    dirs = {("temp", "high"): "up", ("rh", "high"): "up", ("vpd", "low"): "up",
            ("temp", "low"): "down", ("rh", "low"): "down", ("vpd", "high"): "down"}
    up = dn = 0; ups, dns, notes = [], [], []
    for k in ("temp", "rh", "vpd"):
        flag = s.get(k)
        if flag in (None, "ok"):
            continue
        sl = tr.get(k)
        if sl is not None and val[k] is not None:
            pred = val[k] + sl * (ahead / 15); lo, hi = band[k]
            if (flag == "low" and pred >= lo) or (flag == "high" and pred <= hi):
                notes.append(f"{k} {flag} but trending back into band (pred {pred:.2f} in {ahead}m), waiting"); continue
        if dirs[(k, flag)] == "up": up += w[k]; ups.append(f"{k} {flag}")
        else: dn += w[k]; dns.append(f"{k} {flag}")
    return up, dn, ups, dns, notes


def diagnose(r):
    s = r["status"]; lvl = r["setting"]
    if s.get("temp") == "low":
        return f"temp low and RH {s.get('rh')}: heat is being vented away; the humidifier handles RH (humidity first). Step exhaust down." if s.get("rh") == "low" else "temp low: reduce heat loss from exhaust."
    if s.get("temp") == "high": return "temp high: more exhaust needed."
    if s.get("rh") == "high": return "RH high: moisture building, more exhaust needed."
    if s.get("rh") == "low": return f"RH low: humidifier steps up first (humidity first); exhaust only steps down if the humidifier is maxed. Fan setting {lvl:g}."
    if s.get("vpd") == "high": return "VPD high: air too dry, step exhaust down."
    if s.get("vpd") == "low": return "VPD low: air too humid, more exhaust."
    return "all readings in band, no action needed."


def decide(r, tr, c):
    up, dn, ups, dns, notes = pressures(r, tr, c)
    if r["t"] is None or r["rh"] is None:
        return "hold", "sensor unavailable", notes
    action, why = "hold", "in band" if not (ups or dns) else "no clear direction"
    if up > dn + 1: action, why = "up", "need more exhaust: " + ", ".join(ups)
    elif dn > up + 1: action, why = "down", "need less exhaust: " + ", ".join(dns)
    elif ups and dns: why = f"conflict ({', '.join(ups)} vs {', '.join(dns)}), holding"
    if rh_must_vent(r, c):
        action, why = "up", f"RH {r['rh']:.0f} is over cap {down_rh_cap_for(r, c):g}, venting"
    else:
        g_ok, g_why = CX.night_rh_guard_up(r, c, down_rh_cap_for(r, c))
        if g_ok and action != "up":
            r["night_rh_guard"] = True
            action, why = "up", g_why
    if action != "hold":
        ok, w2 = (why_up if action == "up" else why_down)(r, c)
        if not ok: action, why = "hold", "overridden: " + w2
    if notes and action == "hold" and not ups and not dns:
        why = "; ".join(notes)
    return action, why, notes


def flip_quiet_undo_ok(a, r, st, c, fl):
    """2026-12-09 tune: the floor-return watch writes 0 -> 1 even inside the light-flip quiet window (70 cap safety),
    but the matching floor release (1 -> 0) was blocked by flip quiet, so the fan sat at 1 for up to 40 min and RH
    crashed (12-09 04:45-05:25: 70 -> 48.6). Allow ONLY that release, ONLY when the latest fan change was a floor
    return made inside this same quiet window and the fan is still at that level. Every other check_limit rule still
    applies. Switch: floor_release.flip_quiet_undo (false = old behavior)."""
    frel = CX._frel_cfg(c)
    if not (a == "down" and r.get("floor_release") and frel.get("enabled") and frel.get("flip_quiet_undo")):
        return False
    hist = st.get("hist") or []
    if not hist or r.get("setting") is None:
        return False
    h = hist[-1]
    try:
        if h.get("dir") != "up" or not CX.is_dance({"from": h["from"], "to": h["to"]}, c.get("exhaust_floor", 0)):
            return False
        ts = datetime.fromisoformat(h["ts"])
    except Exception:
        return False
    return abs(ts - fl) < timedelta(minutes=c["flip_quiet_min"]) and float(r["setting"]) == float(h["to"])


def check_limit(a, r, st, c):
    """Hard limits. Returns (new_level or None, note). Mirrors the 4x4 limits."""
    now = r["now"]
    if a not in ("up", "down"): return None, "hold"
    if r["setting"] is None or r["ctl_mode"] != "on": return None, f"fan controller mode is {r['ctl_mode']}, AI only writes in 'on' mode"
    if st.get("paused_until") and now < datetime.fromisoformat(st["paused_until"]): return None, "2x2 AI paused"
    for fl in (r["prev_flip"], r["next_flip"]):
        if abs(now - fl) < timedelta(minutes=c["flip_quiet_min"]):
            if flip_quiet_undo_ok(a, r, st, c, fl):
                continue
            return None, f"blocked: within {c['flip_quiet_min']}m of light flip at {fl:%H:%M}"
    hist = [h for h in st.get("hist", []) if now - datetime.fromisoformat(h["ts"]) < timedelta(hours=1)]
    last = st.get("last_change")
    nv = r["setting"] + (c["step"] if a == "up" else -c["step"])
    fl = c.get("exhaust_floor", 0)
    frel = CX._frel_cfg(c)
    dance_on = bool(frel.get("enabled"))
    dance_hist, other_hist = CX.split_hist(hist, fl) if dance_on else ([], hist)
    release = a == "down" and bool(r.get("floor_release"))
    # Only the floor dance itself (a floor release down, or a floor return up) uses the dance cap.
    this_dance = dance_on and (release or (a == "up" and bool(r.get("floor_return")))) \
        and CX.is_dance({"from": r["setting"], "to": nv}, fl)
    # RH over the hard cap: a venting step up skips the cooldown and reversal timers (rate limits, not
    # safety caps). Bounds, pause, controller mode, flip quiet and the hourly cap still apply.
    # 2026-12-07 floor release (1 -> 0 when RH < 64) also skips them; the floor return brings the fan back.
    rh_vent = a == "up" and (rh_must_vent(r, c) or bool(r.get("floor_return")))
    skip_timers = rh_vent or release
    if last and not skip_timers and now - datetime.fromisoformat(last) < timedelta(minutes=c["cooldown_min"]):
        return None, f"blocked: min interval {c['cooldown_min']}m since last change"
    if this_dance:
        dcap = int(frel.get("dance_hourly_cap", 12))
        if len(dance_hist) >= dcap:
            return None, f"blocked: floor dance hourly cap {dcap}"
        gap = float(frel.get("min_gap_min", 3.0))
        if release and last and now - datetime.fromisoformat(last) < timedelta(minutes=gap):
            return None, f"floor release waits: {gap:g}m after last fan change"
    elif len(other_hist) >= c["max_changes_per_hour"]:
        return None, f"blocked: hourly cap {c['max_changes_per_hour']}"
    rev_hist = other_hist if this_dance else hist
    if rev_hist and not skip_timers and rev_hist[-1]["dir"] != a and now - datetime.fromisoformat(rev_hist[-1]["ts"]) < timedelta(minutes=c["reversal_min"]):
        return None, f"blocked: reversal within {c['reversal_min']}m (anti oscillation)"
    if not (c["level_min"] <= nv <= c["level_max"]):
        return None, f"{a} blocked: {nv:g} outside [{c['level_min']},{c['level_max']}] (at bound)"
    # Exhaust floor: stepping below exhaust_floor (default 1) drove RH over the 70% cap within 30 min in
    # 9 of 11 cases on 2026-11-29 with no measurable temp gain. Only allow it when the air is already dry.
    rel = c.get("exhaust_floor_rh_release", 55)
    if release and dance_on:
        rel = max(float(rel), float(frel.get("rh", 64.0)))
        # 2026-12-09 18:00 tune: the in-cycle release watch passes release_rh (watch_rh 66); this guard still used 64,
        # so every watch release at median 64-66 was blocked ("exhaust floor 1 (RH 65.x not below 64.0)").
        if r.get("release_rh") is not None:
            rel = max(float(rel), float(r["release_rh"]))
    if a == "down" and nv < fl and (r.get("rh") is None or r["rh"] >= rel):
        return None, f"down blocked: exhaust floor {fl:g} (RH {r.get('rh')} not below {rel})"
    if a == "down" and nv < fl:
        if this_dance:
            dcap = int(frel.get("dance_hourly_cap", 12))
            if len(dance_hist) > dcap - 2:
                return None, f"down blocked: no floor dance hourly room left for the floor return ({len(dance_hist)} dance changes in the last hour)"
        elif not CX.floor_entry_budget_ok(hist, c):
            return None, f"down blocked: no hourly room left for the floor return ({len(hist)} changes in the last hour)"
    return nv, ""


def ha_call(path, body, label):
    """POST to Home Assistant. Never raises. Returns True on success. Failures are logged and left to the caller."""
    try:
        L.ha_post(path, body)
        return True
    except Exception as e:
        live(f"ERROR  {label}: {type(e).__name__}: {e}")
        return False


def apply_level(level, c):
    assert c["level_min"] <= level <= c["level_max"] and E["set"] in WRITABLE
    return ha_call("/api/services/number/set_value", {"entity_id": E["set"], "value": level},
                   f"fan set {level:g}")


def verify_level(expect, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(4)
        try:
            v = L.num(L.ha_get("/api/states/" + E["set"])["state"])
        except Exception:
            continue
        if v is not None and abs(v - expect) < 0.01:
            return True
    return False


def record_change(st, a, frm, to, now, by):
    st["last_change"] = now.isoformat()
    hist = [h for h in st.get("hist", []) if now - datetime.fromisoformat(h["ts"]) < timedelta(hours=24)]
    hist.append({"ts": now.isoformat(), "dir": a, "from": frm, "to": to, "by": by}); st["hist"] = hist


def push(st, now, title, msg, data, kind="change", urgent=False):
    c = cfg()
    mine = [x for x in st.get("pushes", []) if now - datetime.fromisoformat(x) < timedelta(hours=1)]
    other = [x for x in L.load_state().get("pushes", []) if now - datetime.fromisoformat(x) < timedelta(hours=1)]
    if not urgent and (len(mine) >= c["max_push_per_hour"] or len(mine) + len(other) >= c["max_push_both_tents_per_hour"]):
        live(f"PUSH skipped (throttle): {msg}"); st["pushes"] = mine; return False
    try:
        L.notify(title, msg, data); mine.append(now.isoformat()); st["pushes"] = mine
        live(f"PUSH {kind}: {msg}"); return True
    except Exception as e:
        live(f"PUSH FAILED {type(e).__name__}"); return False


def alert_once(st, key, now, msg, minutes=60):
    last = st.get(key)
    if last and now - datetime.fromisoformat(last) < timedelta(minutes=minutes):
        return
    if DRYRUN:
        return
    try:
        L.notify("Tent 2x2 AI", msg, {"tag": "tent2x2_alert", "importance": "high"}); st[key] = now.isoformat(); live(f"PUSH alert: {msg}")
    except Exception:
        live("alert push failed")


def watchdog(st, r, now, can_apply, c):
    t = r["t"]
    if t is None: return False
    cold = (not r["lights_on"]) and t < c["watch_cold_f"]
    hot = t > c["watch_hot_f"]
    if not (cold or hot): return False
    cur = r["setting"]; target = c["watch_cold_level"] if cold else max(int(c.get("watch_hot_level", 8)), 8)
    target = min(max(target, c["level_min"]), c["level_max"])
    what = f"below {c['watch_cold_f']:g}F at night" if cold else f"above {c['watch_hot_f']:g}F"
    move = cur is not None and r["ctl_mode"] == "on" and ((cold and cur > target) or (hot and cur < target))
    live(f"WATCHDOG  temp {t:.1f}F {what}. " + (f"move fan {cur:g} -> {target}" if move else "no safe fan move available"))
    if DRYRUN: return False
    last = st.get("watchdog_push")
    if not last or now - datetime.fromisoformat(last) > timedelta(minutes=60):
        txt = f"Setting fan {cur:g} to {target}." if move and can_apply else "Watching, no safe fan move available."
        try:
            L.notify("Tent 2x2 URGENT", f"Tent 2x2 temp {t:.1f}F is {what}. {txt}", {"tag": "tent2x2_alert", "importance": "high", "priority": "high", "ttl": 0}, urgent=True)
            st["watchdog_push"] = now.isoformat()
        except Exception:
            live("WATCHDOG push failed")
    if move and can_apply:
        apply_level(target, c); record_change(st, "down" if cold else "up", cur, target, now, "watchdog")
        live(f"WATCHDOG APPLIED  fan {cur:g} -> {target}"); save_state(st)
        log_decision(ts_local=now.isoformat(timespec="seconds"), mode="watchdog", period=r["period"], temp_f=r.get("t", t), rh=r["rh"], vpd=r["vpd"], reading=r,
                     fan_setting=cur, ctl_mode=r["ctl_mode"], action="watchdog", reason=f"watchdog {what}", applied="yes", approved_by="watchdog")
        return True
    return False


def ask_reason(ctx, action, diag, what="inline exhaust fan"):
    sys_prompt = ("You explain a grow tent decision that was already made by safety rules. You cannot change it. "
                  'Reply with JSON only: {"reason":"one or two plain sentences","watch":"one thing to watch next, or none"}. '
                  f"Decision: {what} {action}. Diagnosis: {diag} "
                  "This is the 2x2 propagation tent. The AC Infinity probe is the only humidity truth. Humidity first: the humidifier is stepped before exhaust is cut for RH.")
    try:
        import corrections as _C; sys_prompt, ctx = _C.advise(sys_prompt, ctx, "2x2")
        d = L.chat_json(sys_prompt, json.dumps(ctx), 700 if L.THINK else 200)
        rs, w = str(d.get("reason", "")).strip()[:300], str(d.get("watch", "")).strip()[:120]
        return (rs + (f" Watch: {w}" if w and w.lower() != "none" else "")) or diag
    except Exception:
        return diag


# ======================= humidifier (Vivosun AeroStream H05) =======================
# App mist levels 1-5 map to the H05 raw hmdf.manu.lv values. HA's number entity
# is 0-100 step 1 (a percent-looking slider), not the app's 1-5 scale.
# Observed and documented: off=0, 1=35, 2=50, 3=70, 4=85, 5=100.
# humidifier.turn_on writes hmdf.on, a key the H05 does not have, so it does not
# actually turn the device on. A non-zero valid lv is on; lv 0 is off.
# HTTP 500s on set_value came from writing illegal lv values (5, 10, 20, 30) and
# from integration quirks, not from a "cloud restore of stale 35" (35 is app level 1).
MIST_APP_LV = {0: 0, 1: 35, 2: 50, 3: 70, 4: 85, 5: 100}
MIST_ACCEPTED_LV = (0, 35, 50, 70, 85, 100)


def h_cfg(c):
    return c["humidifier"]



def h_steps(c):
    return h_cfg(c)["steps"]


def h_idx(level, steps):
    return min(range(len(steps)), key=lambda i: abs(steps[i] - (level or 0)))


def h_paused(st, now):
    """Either the fan or humidifier pause counts: a paused AI must not leave the humidifier misting in manual."""
    return any(st.get(k) and now < datetime.fromisoformat(st[k]) for k in ("paused_until", "paused_until_h"))


def h_usable(r, c, st):
    """Can the AI use the humidifier right now? (enabled, online, manual mode, not paused, no water warning)"""
    h = r["h"]; now = r["now"]
    if not h_cfg(c).get("enabled"): return False, "humidifier control disabled"
    if not h["avail"] or h["conn"] == "off": return False, "humidifier offline/unavailable"
    if h["mode"] != "manual": return False, f"humidifier mode is {h['mode']}, AI needs manual"
    if h["level"] is None: return False, "mist level unknown"
    # Cloud water % (sensor.aerostream_h05_water_level) is untrusted; only water_warning blocks mist.
    if h["water_warn"]: return False, "humidifier out of water"
    if h_paused(st, now): return False, "AI paused (humidifier goes to its safe state)"
    return True, ""


def pulse_ceiling(c):
    """RH at/above this value may not start a pulse: up_rh_ceiling, else mist_stop minus pulse_near_stop_margin (config 69-3=66)."""
    hc = h_cfg(c)
    mist_stop = float(hc.get("mist_stop_rh", 62))
    near = float(hc.get("pulse_near_stop_margin", 5))
    return float(hc.get("up_rh_ceiling", mist_stop - near))


def _iso(ts):
    if ts is None:
        return None
    if hasattr(ts, "isoformat"):
        return ts.isoformat()
    return str(ts)


def note_pulse_sensor_update(r, st):
    """Count a new tent RH last_updated value after a pulse. Call once per cycle, before may_pulse.

    If the sensor timestamp is missing, a later cycle (after last_pulse_ts) counts as one update.
    The cycle that just pulsed is not counted.
    """
    if st.get("pulse_settle_done") and not st.get("pulse_observe"):
        return
    if not (st.get("last_pulse_ts") or st.get("pulse_observe")):
        return
    now = r.get("now")
    last_p = st.get("last_pulse_ts")
    if last_p and now is not None:
        try:
            if now <= datetime.fromisoformat(last_p):
                return
        except Exception:
            pass
    cur_s = _iso(r.get("rh_updated"))
    last_s = st.get("pulse_last_seen_updated") or st.get("pulse_rh_updated")
    if cur_s:
        baseline = last_s or st.get("pulse_rh_updated")
        if baseline is None or cur_s != baseline:
            st["pulse_updates_seen"] = int(st.get("pulse_updates_seen", 0)) + 1
        st["pulse_last_seen_updated"] = cur_s
    else:
        st["pulse_updates_seen"] = int(st.get("pulse_updates_seen", 0)) + 1


def pulse_settled(r, st, c):
    """After a pulse, require at least pulse_settle_min minutes and pulse_settle_updates sensor updates."""
    hc = h_cfg(c)
    if st.get("pulse_settle_done") and not st.get("pulse_observe"):
        return True, ""
    last = st.get("last_pulse_ts")
    if not last and not st.get("pulse_observe"):
        return True, ""
    if st.get("pulse_observe") and not last:
        return False, "no pulse: observing since last pulse"
    settle_min = float(hc.get("pulse_settle_min", 3))
    need = int(hc.get("pulse_settle_updates", 2))
    reasons = []
    now = r.get("now")
    if last and now is not None:
        try:
            if now - datetime.fromisoformat(last) < timedelta(minutes=settle_min):
                reasons.append(f"settling {settle_min:g}m since last pulse")
        except Exception:
            reasons.append("settling since last pulse")
    seen = int(st.get("pulse_updates_seen", 0))
    if seen < need:
        reasons.append(f"waiting for {need} sensor updates (seen {seen})")
    if reasons:
        return False, "no pulse: " + "; ".join(reasons)
    return True, ""


def mark_pulse_started(st, r, now=None):
    """Record settle-tracking state after a pulse is applied (or would be, in tests)."""
    when = now or (r.get("now") if r else None)
    st["pulse_observe"] = True
    st["pulse_settle_done"] = False
    st["last_pulse_ts"] = _iso(when)
    st["pulse_updates_seen"] = 0
    st["pulse_rh_updated"] = _iso((r or {}).get("rh_updated"))
    st.pop("pulse_last_seen_updated", None)
    return st


def h_decide(r, tr, c):
    s, rh, hc = r["status"], r["rh"], h_cfg(c)
    if rh is None: return "hold", "AC probe RH unavailable", []
    band = {"rh": c["rh"], "vpd": c["vpd"]}; val = {"rh": rh, "vpd": r["vpd"]}
    # Hard stop: no misting at/above mist_stop_rh (config, currently 69). Early stop is stop_rh_margin below that (currently 66).
    misting = (r.get("h") or {}).get("level") or 0
    margin = float(hc.get("stop_rh_margin", 3))
    mist_stop = float(hc.get("mist_stop_rh", 62))
    early_stop = mist_stop - margin
    if not r.get("lights_on", True):
        if misting > 0:
            return "down", "stop mist: lights off (no pulses in the quiet window)", []
        return "hold", "no pulse: lights off", []
    rise_lim = float(hc.get("rise_block_per_5min", 3))
    sl = tr.get("rh") if tr else None
    rise_5 = None if sl is None else sl * (5.0 / 15.0)
    if rh >= mist_stop:
        if misting > 0:
            return "down", f"stop mist: RH {rh:.0f} is at/above mist stop {mist_stop:g}", []
        return "hold", f"mist held: RH {rh:.0f} is at/above mist stop {mist_stop:g}", []
    if rh >= early_stop:
        if misting > 0:
            return "down", f"stop mist: RH {rh:.0f} is within {margin:g}% of mist stop {mist_stop:g}", []
        return "hold", f"mist held: RH {rh:.0f} is within {margin:g}% of mist stop {mist_stop:g}", []
    if rise_5 is not None and rise_5 > rise_lim:
        if misting > 0:
            return "down", f"stop mist: RH rising {rise_5:.1f}%/5min (limit {rise_lim:g})", []
        return "hold", f"mist up blocked: RH rising {rise_5:.1f}%/5min (limit {rise_lim:g})", []
    # Pulse policy: short level-1 pulses only. Never start a pulse at/above the
    # near-stop ceiling (up_rh_ceiling / mist_stop - margin, currently 66) or while RH is rising.
    pulse_ceil = pulse_ceiling(c)
    if c.get("dash_hum_target") is not None:
        try:
            # User target may tighten the ceiling; it must never loosen existing safety caps.
            pulse_ceil = min(pulse_ceil, float(c["dash_hum_target"]))
        except (TypeError, ValueError):
            pass
    if sl is not None and sl > float(h_cfg(c).get("rise_slope_block_15m", 0)):
        if misting > 0:
            return "down", f"stop mist: RH rising {sl:.1f}%/15m", []
        return "hold", f"no pulse: RH rising {sl:.1f}%/15m", []
    if rh >= pulse_ceil:
        if misting > 0:
            return "down", f"stop mist: RH {rh:.0f} is at/above {pulse_ceil:g}", []
        return "hold", f"no pulse: RH {rh:.0f} is at/above {pulse_ceil:g}", []
    up = dn = 0; ups, dns, notes = [], [], []
    for k, w, up_flag in (("rh", 2, "low"), ("vpd", 1, "high")):
        flag = s.get(k)
        if flag in (None, "ok"): continue
        sl = tr.get(k)
        if sl is not None and val[k] is not None:
            pred = val[k] + sl * (10 / 15); lo, hi = band[k]
            if (flag == "low" and pred >= lo) or (flag == "high" and pred <= hi):
                notes.append(f"humidifier: {k} {flag} but trending back into band (pred {pred:.2f} in 10m), waiting"); continue
        if flag == up_flag: up += w; ups.append(f"{k} {flag}")
        else: dn += w; dns.append(f"{k} {flag}")
    if up > dn:
        if rh >= hc["up_rh_ceiling"]: return "hold", f"mist up blocked: RH {rh:.0f} is at/above {hc['up_rh_ceiling']}", notes
        if s.get("temp") == "high" and s.get("rh") != "low": return "hold", "mist up blocked: temp high, cooling first", notes
        return "up", "more mist: " + ", ".join(ups), notes
    if dn > up:
        if s.get("rh") != "high" and rh <= hc["down_rh_floor"]: return "hold", f"mist down blocked: RH {rh:.0f} is not above {hc['down_rh_floor']}", notes
        return "down", "less mist: " + ", ".join(dns), notes
    return "hold", ("in band" if not (ups or dns) else f"conflict ({', '.join(ups)} vs {', '.join(dns)}), holding"), notes



def h_next_level(cur, a, c, why=""):
    """One app-level step along config steps, never above max_level. Stop-mist goes to 0.
    Illegal HA values (anything other than 0/35/50/70/85/100) and readings above the cap
    snap onto the capped step list."""
    hc = h_cfg(c)
    steps = [s for s in h_steps(c) if s <= float(hc.get("max_level", 50)) + 1e-9]
    mx = float(hc.get("max_level", steps[-1] if steps else 50))
    cur = 0.0 if cur is None else float(cur)
    if a == "off" or (why or "").startswith("stop mist") or (a == "down" and (why or "").startswith("stop mist")):
        return (0, "") if cur > 0 else (None, "humidifier already off")
    valid = cur in steps or cur in MIST_ACCEPTED_LV
    if (not valid or cur > mx + 1e-9) and a in ("hold", "up", "down", None, ""):
        if a == "up":
            above = [s for s in steps if s > cur + 1e-9]
            if above:
                return above[0], "snap to next valid app level"
            if cur > mx + 1e-9:
                return mx, "snap above cap to app level cap"
            return None, f"humidifier up blocked: already at cap {mx:g}"
        if a == "down":
            below = [s for s in steps if s < min(cur, mx + 1e-9) - 1e-9] or [s for s in steps if s < cur - 1e-9]
            if cur > mx + 1e-9:
                return mx, "snap above cap to app level cap"
            if below:
                return below[-1], "snap to next valid app level"
            return (0, "snap invalid mist to 0") if cur > 0 else (None, "humidifier down blocked: already at bottom step (0)")
        # hold or unknown: nearest capped step
        nearest = min(steps, key=lambda s: (abs(s - min(cur, mx)), -s))
        return nearest, "snap to nearest valid app level"
    if a == "up":
        if cur >= mx - 1e-9:
            return None, f"humidifier up blocked: already at cap {mx:g}"
        above = [s for s in steps if s > cur + 1e-9 and s <= mx + 1e-9]
        if not above:
            return None, f"humidifier up blocked: already at cap {mx:g}"
        return above[0], ""
    if a == "down":
        if cur > mx + 1e-9:
            return mx, "snap above cap to app level cap"
        below = [s for s in steps if s < cur - 1e-9]
        if not below:
            return None, f"humidifier down blocked: already at bottom step (0)"
        return below[-1], ""
    if a == "hold":
        return None, "hold"
    return None, f"unknown humidifier action {a}"


def h_check_limit(a, r, st, c, why=""):
    now, hc, h = r["now"], h_cfg(c), r["h"]
    ok, blocked = h_usable(r, c, st)
    if not ok: return None, blocked
    for fl in (r["prev_flip"], r["next_flip"]):
        if abs(now - fl) < timedelta(minutes=hc["flip_quiet_min"]):
            return None, f"humidifier blocked: within {hc['flip_quiet_min']}m of light flip at {fl:%H:%M}"
    hist = [x for x in st.get("hist_h", []) if now - datetime.fromisoformat(x["ts"]) < timedelta(hours=1)]
    last = st.get("last_change_h")
    if last and now - datetime.fromisoformat(last) < timedelta(minutes=hc["cooldown_min"]):
        return None, f"humidifier blocked: min interval {hc['cooldown_min']}m since last change"
    if len(hist) >= hc["max_changes_per_hour"]: return None, f"humidifier blocked: hourly cap {hc['max_changes_per_hour']}"
    if hist and hist[-1]["dir"] != a and now - datetime.fromisoformat(hist[-1]["ts"]) < timedelta(minutes=hc["reversal_min"]):
        return None, f"humidifier blocked: reversal within {hc['reversal_min']}m (anti oscillation)"
    return h_next_level(h["level"], a, c, why)


def hum_entity_state():
    """(state, mode) of the H05 humidifier entity. Missing/error -> (None, None). Read-only."""
    try:
        s = L.ha_get("/api/states/" + E["h_ent"]) or {}
        return s.get("state"), (s.get("attributes") or {}).get("mode")
    except Exception:
        return None, None


def ensure_hum_on_manual(c):
    """Vivosun rejects number.set_value on mist_level with HTTP 500 while the humidifier is off.
    Turn it on and force manual mode before any mist > 0. Returns True if it looks ready."""
    state, mode = hum_entity_state()
    if state in ("unavailable", "unknown"):
        live(f"ERROR  humidifier is {state}, cannot set mist")
        return False
    if state != "on":
        if not ha_call("/api/services/humidifier/turn_on", {"entity_id": E["h_ent"]},
                       "humidifier turn_on before mist write"):
            return False
        # Vivosun/cloud can lag a few seconds; keep trying, but still set mist after a 200 turn_on.
        for _ in range(5):
            time.sleep(2)
            state, mode = hum_entity_state()
            if state == "on":
                break
        if state != "on":
            live(f"NOTE  humidifier state still {state or 'unknown'} after turn_on; trying mist write anyway")
    if mode and mode != "manual":
        if not ha_call("/api/services/humidifier/set_mode",
                       {"entity_id": E["h_ent"], "mode": "manual"},
                       "humidifier set_mode manual before mist write"):
            return False
    return True


def apply_mist(level, c):
    """Write a raw manu.lv value. Only 0/35/50 (off / app 1 / app 2) are in the current step list.
    Do not call humidifier.turn_on: the H05 ignores hmdf.on. lv 0 is off; a valid non-zero lv is on."""
    assert level in h_steps(c) and level in MIST_ACCEPTED_LV and E["h_mist"] in WRITABLE
    state, mode = hum_entity_state()
    live(f"humidifier entity {state}/{mode} before mist write {level:g} (app level {[k for k,v in MIST_APP_LV.items() if v==level] or ['?']})")
    # set_mode manual only if needed; never turn_on (H05 has no hmdf.on)
    if level > 0 and mode and mode != "manual":
        ha_call("/api/services/humidifier/set_mode",
                {"entity_id": E["h_ent"], "mode": "manual"},
                "humidifier set_mode manual before mist write")
    attempts = 3 if level > 0 else 1
    ok = False
    for i in range(attempts):
        ok = ha_call("/api/services/number/set_value", {"entity_id": E["h_mist"], "value": int(level)},
                     f"mist set {level:g} (app level) on {E['h_mist']}")
        if ok:
            return True
        if i + 1 < attempts:
            live(f"NOTE  mist write {level:g} failed, retry {i+2}/{attempts} after settle")
            time.sleep(3)
    try:
        cur = L.num((L.ha_get("/api/states/" + E["h_mist"]) or {}).get("state"))
    except Exception:
        cur = None
    mx = float(h_cfg(c).get("max_level", 50))
    if cur is not None and (cur > mx + 1e-9 or (cur > 0 and cur not in MIST_ACCEPTED_LV)):
        live(f"ERROR  illegal or above-cap mist {cur:g} after failed write to {level:g}; cutting to 0")
        ha_call("/api/services/number/set_value", {"entity_id": E["h_mist"], "value": 0},
                "emergency mist 0 after illegal/above-cap reading")
    return ok


def pulse_seconds(c):
    hc = h_cfg(c)
    sec = int(float(hc.get("pulse_s", 20)))
    mx = int(float(hc.get("pulse_s_max", 25)))
    return max(1, min(sec, mx))


def apply_mist_pulse(c, seconds=None):
    """Write app level 1 (lv 35) for `seconds`, then write 0 in this same cycle.

    If this process is killed mid-sleep, systemd ExecStopPost --safe (and the timer
    guard) must set mist to 0 via hum_safe_state. finally also tries to write 0 on
    a normal interrupt. Returns (ok, seconds).
    """
    seconds = pulse_seconds(c) if seconds is None else int(seconds)
    seconds = max(1, min(seconds, int(float(h_cfg(c).get("pulse_s_max", 25)))))
    live(f"PULSE  on at 35 (app level 1) for {seconds}s, then 0")
    started = False
    try:
        if not apply_mist(35, c):
            apply_mist(0, c)
            return False, 0
        started = True
        time.sleep(seconds)
    finally:
        apply_mist(0, c)
    ok = verify_mist(0, timeout=20)
    if not ok:
        live("PULSE  mist did not return to 0")
    return ok, seconds


def may_pulse(r, tr, st, c):
    """Whether this cycle may start a pulse.

    After any pulse, wait at least pulse_settle_min minutes and pulse_settle_updates
    tent RH sensor updates. Also block if RH rose by rise_block_per_cycle or more
    since the last cycle, if RH is within pulse_near_stop_margin of mist_stop, or
    if lights are off. Legacy st['pulse_observe'] still blocks when no timestamp is stored.
    """
    rh = r.get("rh")
    if rh is None:
        return False, "no pulse: RH unavailable"
    if not r.get("lights_on", True):
        return False, "no pulse: lights off"
    pd_b, pd_why = CX.pre_dark_block(r, h_cfg(c))
    if pd_b:
        return False, pd_why
    ceil = pulse_ceiling(c)
    near = float(h_cfg(c).get("pulse_near_stop_margin", 5))
    if rh >= ceil:
        return False, f"no pulse: RH {rh:.0f} is at/above {ceil:g} (within {near:g} of mist stop)"
    sl = (tr or {}).get("rh")
    if sl is not None and sl > float(h_cfg(c).get("rise_slope_block_15m", 0)):
        return False, f"no pulse: RH rising {sl:.1f}%/15m"
    prev = st.get("last_cycle_rh")
    rise_lim = float(h_cfg(c).get("rise_block_per_cycle", 3))
    if prev is not None and (rh - float(prev)) >= rise_lim - 1e-9:
        return False, f"no pulse: RH rose {rh - float(prev):.1f} points since last cycle (limit {rise_lim:g})"
    ok, why = pulse_settled(r, st, c)
    if not ok:
        return False, why
    return True, ""


def verify_mist(expect, timeout=60):

    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(4)
        try:
            s = L.ha_get("/api/states/" + E["h_mist"]); v = L.num(s["state"])
            if v is not None and abs(v - expect) < 0.01: return True
        except Exception:
            continue
    return False


def record_change_h(st, a, frm, to, now, by):
    st["last_change_h"] = now.isoformat()
    hist = [x for x in st.get("hist_h", []) if now - datetime.fromisoformat(x["ts"]) < timedelta(hours=24)]
    hist.append({"ts": now.isoformat(), "dir": a, "from": frm, "to": to, "by": by}); st["hist_h"] = hist


def hum_misting(h):
    return h["state"] == "on" and not (h["mode"] == "manual" and (h["level"] or 0) == 0)


def hum_off(c, h):
    """Hard off: manual -> mist 0, any other mode -> turn_off. Returns True if confirmed."""
    if h["mode"] == "manual" and h["level"] is not None:
        apply_mist(0, c); return verify_mist(0)
    L.ha_post("/api/services/humidifier/turn_off", {"entity_id": E["h_ent"]})
    t0 = time.time()
    while time.time() - t0 < 40:
        time.sleep(4)
        try:
            if L.ha_get("/api/states/" + E["h_ent"])["state"] == "off": return True
        except Exception: pass
    return False


def hum_safe_state(c, st, why):
    """Stop misting immediately: write lv 0 (H05 off). Used by tent2x2.py --safe, ExecStopPost, and the timer guard.
    This must cut a mid-pulse 35 to 0 if the cycle is killed. Off/already-zero stays put. Safe to call repeatedly."""
    if DRYRUN:
        live(f"DRYRUN  would set mist 0 (safe): {why}"); return False
    try:
        hum = L.ha_get("/api/states/" + E["h_ent"]) or {}
        mist = L.ha_get("/api/states/" + E["h_mist"]) or {}
    except Exception as e:
        live(f"SAFE  could not read humidifier ({type(e).__name__}); still writing mist 0: {why}")
        hum, mist = {}, {}
    state_ = hum.get("state")
    cur = L.num((mist or {}).get("state"))
    if state_ in ("unavailable", "unknown") and cur is None:
        # still try the write; a mid-pulse death must not skip 0
        pass
    if state_ == "off" and (cur is None or cur == 0):
        st["h_safe"] = True
        return True
    if cur == 0 and state_ != "on":
        st["h_safe"] = True
        return True
    ok = False
    try:
        apply_mist(0, c)
        ok = verify_mist(0, timeout=20)
    except Exception as e:
        live(f"SAFE  mist 0 failed ({type(e).__name__}): {why}")
        return False
    st["h_safe"] = bool(ok)
    live(f"SAFE  humidifier mist 0 ({'confirmed' if ok else 'NOT confirmed'}): {why}")
    return ok


def hum_takeover(st, r, c, now):
    """After a pause/stale safe state, the AI takes the humidifier back (manual, mist 0) once fresh data and no pause.
    Only if WE put it in the safe state (a mode Owner chose himself is left alone)."""
    h = r["h"]; hc = h_cfg(c)
    if not (hc.get("enabled") and st.get("h_safe") and h["avail"] and h["mode"] != "manual" and h["state"] != "unavailable"): return False
    if h["water_warn"]: return False
    live("TAKEOVER  fresh data and no pause: AI takes the humidifier back (manual, mist 0)")
    if DRYRUN: return False
    try: apply_mist(0, c)
    except Exception: pass
    L.ha_post("/api/services/humidifier/set_mode", {"entity_id": E["h_ent"], "mode": "manual"})
    time.sleep(4); apply_mist(0, c); ok = verify_mist(0)
    try: ok = ok and L.ha_get("/api/states/" + E["h_ent"])["attributes"].get("mode") == "manual"
    except Exception: ok = False
    if ok: st.pop("h_safe", None)
    live(f"TAKEOVER  humidifier manual, mist 0 ({'confirmed' if ok else 'NOT confirmed'})")
    return ok


def hum_failsafe(st, r, now, can_apply, c):
    """Hard RH limits, checked every cycle, even while paused: RH >= 70 (lights on) / 72 (any time) -> humidifier OFF.
    RH > 75 also sends an urgent push. Returns True if it acted."""
    hc, rh, h = h_cfg(c), r["rh"], r["h"]
    if rh is None: return False
    if r.get("rh_now") is not None:
        rh = max(rh, r["rh_now"])  # safety check uses the worse of smoothed and single reading
    thr = hc["off_rh_day"] if r["period"] == "day" else hc["off_rh_night"]
    if rh >= thr and hum_misting(h):
        live(f"WATCHDOG  RH {rh:.0f}% is at/above {thr}% ({r['period']}): humidifier must be off")
    elif rh <= hc["rh_urgent"]: return False
    if DRYRUN or not can_apply: return False
    last = st.get("rh_urgent_push")
    if rh > hc["rh_urgent"] and (not last or now - datetime.fromisoformat(last) > timedelta(minutes=hc["urgent_cooldown_min"])):
        try:
            L.notify("Tent 2x2 humidifier URGENT", f"2x2 RH is {rh:.0f}% (limit {hc['rh_urgent']}%). " + ("Turning the humidifier off." if hum_misting(h) else "Humidifier is already off; venting."),
                     {"tag": "tent2x2_alert", "importance": "high", "priority": "high", "ttl": 0}, urgent=True); st["rh_urgent_push"] = now.isoformat()
        except Exception: live("WATCHDOG push failed")
    if rh >= thr and hum_misting(h) and h["avail"]:
        frm = h["level"]; ok = hum_off(c, h)
        record_change_h(st, "down", frm or 0, 0, now, "failsafe"); live(f"WATCHDOG APPLIED  humidifier off (was mist {frm}) ({'confirmed' if ok else 'NOT confirmed'})")
        if rh <= hc["rh_urgent"]:
            push(st, now, "Tent 2x2 humidifier", f"2x2 RH reached {rh:.0f}% (limit {thr}%), so I turned the humidifier off.", {"tag": "tent2x2_hum_change", "actions": [
                {"action": "TENTAI_PAUSE2H_x", "title": "Pause humidifier AI"}]})
        save_state(st); return True
    return False


def hum_housekeeping(st, r, now, c):
    """Water-warning push once per day, offline alert hourly.

    The H05 cloud water % is untrusted (stuck or inaccurate) and is not used for
    alerts or mist blocking. Only the humidifier entity's water_warning flag is.
    """
    h, hc = r["h"], h_cfg(c)
    low = bool(h["water_warn"])
    if low and st.get("water_push_day") != now.strftime("%Y-%m-%d") and not DRYRUN:
        try:
            L.notify("Tent 2x2 humidifier", "Humidifier water warning is on. Please refill.", {"tag": "tent2x2_water"}, urgent=True)
            st["water_push_day"] = now.strftime("%Y-%m-%d"); live("PUSH alert: humidifier water warning")
        except Exception:
            live("water push failed")
    if low: live("HUMIDIFIER  water warning: refill needed")
    if h_cfg(c).get("enabled") and (not h["avail"] or h["conn"] == "off"):
        live("HUMIDIFIER  offline or cloud unreachable: humidifier held, fan logic unchanged")
        alert_once(st, "hum_offline_push", now, "Tent 2x2 humidifier is offline or the VIVOSUN cloud is unreachable. AI is holding it.", 120)
    elif st.get("hum_offline_push"):
        st.pop("hum_offline_push"); live("RECOVERED  humidifier is back online")


def coordinate_fan(a, why, r, c, st):
    """Humidity first: while a mist pulse can still run (or leftover mist should be cut), the humidifier
    acts before the exhaust fan reacts to RH/VPD. Temperature-driven fan moves are never blocked."""
    h_ok, _ = h_usable(r, c, st)
    lvl = (r.get("h") or {}).get("level") or 0
    rh = r.get("rh")
    can_pulse = h_ok and rh is not None and rh < pulse_ceiling(c)
    # 2026-12-02: when RH is far below band (under exhaust_floor_rh_release), let exhaust step down while misting
    far_low = rh is not None and rh < float(c.get("exhaust_floor_rh_release", 55))
    if a == "down" and "temp low" not in why and can_pulse and not far_low:
        return "hold", f"humidity first: humidifier (mist {lvl:g}) may pulse before exhaust is cut for RH/VPD"
    if a == "up" and "temp high" not in why and "over cap" not in why and "floor return" not in why and "night RH guard" not in why and h_ok and lvl > 0:
        return "hold", f"humidity first: humidifier (mist {lvl:g}) steps down before exhaust is raised for RH"
    return a, why


def main():
    c = cfg(); hc = h_cfg(c)
    now = datetime.now(L.TZ)
    st = load_state()
    try:
        states = {s["entity_id"]: s for s in L.ha_get("/api/states")}
    except Exception as e:
        live(f"HA UNREACHABLE ({type(e).__name__}): holding, no changes"); return
    c = dict(c)
    c["permanent_veg"] = True
    c["stage"] = "veg"
    try:
        import stage_io
        if not DRYRUN:
            stage_io.tick("2x2", c, ha_post=L.ha_post, notify=None)
        else:
            stage_io.tick("2x2", c, ha_post=None, notify=None)
    except Exception as e:
        live(f"STAGE  update failed ({type(e).__name__})")
    r = readings(states, now, c)
    can_apply = MODE == "apply" and not DRYRUN
    try:
        lk = LOCK.read_lock(L.ha_get)
        live("LOCK  " + lk.reason)
        if DRYRUN:
            pass
        elif not lk.helpers_exist:
            live("LOCK  helpers missing; this host will not write")
            can_apply = False
        elif not lk.allow_writes(False):
            live("LOCK  standby; no device writes")
            can_apply = False
        else:
            ok, why = LOCK.claim_lock(L.ha_get, L.ha_post, dryrun=False)
            live("LOCK  claim: " + why)
            if not ok:
                can_apply = False
    except Exception as e:
        live(f"LOCK  check failed ({type(e).__name__}): holding writes")
        if not DRYRUN:
            can_apply = False
    try:
        if ensure_calibration_event(c, now):
            live(f"CAL  recorded offset event T {r.get('offset_temp_f')}F, RH {r.get('offset_rh')}")
    except Exception as e:
        live(f"CAL  event log failed ({type(e).__name__})")
    log_calibration_cycle(r, now, c)
    live("CYCLE  " + status_line(r, c) + f"  [{'DRYRUN' if DRYRUN else MODE}]")
    if r.get("offset_temp_f") or r.get("offset_rh"):
        live(f"CAL  tent T {r.get('t_raw')}->{r.get('t')} (offset {r.get('offset_temp_f')})  "
             f"RH {r.get('rh_raw')}->{r.get('rh')} (offset {r.get('offset_rh')})  "
             f"VPD raw {r.get('vpd_raw')} recomputed {r.get('vpd')}  "
             f"hum probe raw T {r.get('h', {}).get('own_t')} RH {r.get('h', {}).get('own_rh')} VPD {r.get('h', {}).get('own_vpd')} (not corrected)")
    if not DRYRUN:
        try:
            if can_apply:
                ok, why = LOCK.touch_lock(L.ha_get, L.ha_post, dryrun=False)
                live("LOCK  touch: " + why)
        except Exception as e:
            live(f"LOCK  touch failed ({type(e).__name__})")
        try:  # heartbeat for the independent HA-side dead-man automation
            L.ha_post("/api/states/" + hc["heartbeat_entity"], {"state": now.isoformat(timespec="seconds"), "attributes": {"friendly_name": "Tent 2x2 AI heartbeat"}})
        except Exception as e: live(f"HEARTBEAT failed ({type(e).__name__})")
    hum_housekeeping(st, r, now, c)
    # stale / unavailable AC probe data => hold + alert (and drop mist to the lowest on step after a long blind spell)
    te = states.get(E["temp"], {})
    stale = r["t"] is None or r["rh"] is None or te.get("state") in (None, "unavailable", "unknown")
    try:
        lr = datetime.fromisoformat((te.get("last_reported") or te.get("last_updated")).replace("Z", "+00:00"))
        if now - lr > timedelta(minutes=c["stale_min"]): stale = True
    except Exception:
        stale = True
    if stale:
        live(f"STALE  2x2 sensor data unavailable or older than {c['stale_min']} min (Pi/controller offline?): HOLD, no changes")
        alert_once(st, "stale_push", now, "2x2 tent sensor data is stale or unavailable (Pi or controller offline). AI is holding the fan and humidifier.")
        st.setdefault("stale_since", now.isoformat())
        if can_apply and hc.get("enabled"):
            hum_safe_state(c, st, "AC probe data stale/unavailable")
            alert_once(st, "stale_drop_push", now, "2x2 sensors are stale, so the humidifier mist was set to 0 until data is back.", 240)
        lifted = lift_idle_if_off(st, r, now, can_apply, c, "probe stale: do not leave the fan at 0")
        log_decision(ts_local=now.isoformat(timespec="seconds"), mode=MODE, period=r["period"],
                     limit_notes="stale: hold" + ("; lifted idle fan" if lifted else ""),
                     applied="yes" if lifted else "no", reading=r)
        save_state(st); return
    if st.get("stale_push") or st.get("stale_since"):
        for k in ("stale_push", "stale_since", "stale_dropped", "stale_drop_push"): st.pop(k, None)
        live("RECOVERED  2x2 data is fresh again")
    paused = bool(st.get("paused_until") and now < datetime.fromisoformat(st["paused_until"]))
    if paused:
        live(f"PAUSED  2x2 fan AI paused until {st['paused_until'][11:16]}; no climate fan changes")
        lift_idle_if_off(st, r, now, can_apply, c, "AI paused: do not leave the fan at 0")
    if st.get("paused_until_h") and now < datetime.fromisoformat(st["paused_until_h"]):
        live(f"PAUSED  2x2 humidifier AI paused until {st['paused_until_h'][11:16]}; no mist changes")
    series = {}
    try:
        series = fetch_series(now)
        tr = {k: L.slope15(v, now) for k, v in series.items()}
    except Exception as e:
        tr = {}; live(f"TREND NOTE  trend fetch failed {type(e).__name__}")
    try:
        r = CX.apply_smoothing(r, series.get("rh"), now, c)
        if r.get("rh_now") is not None:
            live(f"SMOOTH  RH {r['rh_now']:.1f} now -> {r['rh']:.1f} ({c.get('rh_smooth_min')}m median), VPD {r['vpd']:.2f}, status {r['status']}")
    except Exception as e:
        live(f"SMOOTH  failed ({type(e).__name__}); using single reading")
    r["rh_series"] = series.get("rh") or []
    f = lambda k, u: "n/a" if tr.get(k) is None else f"{tr[k]:+.2f}{u}/15m"
    live(f"TRENDS  T {f('temp','F')}  RH {f('rh','%')}  VPD {f('vpd','')}  |  fan setting {r['setting']}, actual {r['fan']}  |  mist {r['h']['level']}  (humidifier's own RH {r['h']['own_rh']} ignored)")
    diag = diagnose(r); live(f"DIAGNOSIS  {diag}")
    hf = hum_failsafe(st, r, now, can_apply, c)
    wd = watchdog(st, r, now, can_apply and not paused, c)
    dash_fan = False
    try:
        import dash_cmd as _dash
        _dash.attach_hum_target(st, now, c)
        if c.get("dash_hum_target") is not None:
            live(f"DASH  2x2 humidifier target {c['dash_hum_target']:g}% (pulse ceiling will not exceed existing safety cap)")
        dash_fan = _dash.apply_2x2_commands(st, r, now, c, can_apply=can_apply and not wd, paused=paused)
    except Exception as e:
        live(f"DASH  command hook failed ({type(e).__name__})")
    if hc.get("enabled") and can_apply and not hf:
        if h_paused(st, now):
            hum_safe_state(c, st, "AI paused")
        elif hum_takeover(st, r, c, now):
            save_state(st); return
    # ---- fan decision, with humidity-first coordination ----
    a, why, notes = decide(r, tr, c)
    for n_ in notes: live(f"TREND NOTE  {n_}")
    a, why = coordinate_fan(a, why, r, c, st)
    fr_ok, fr_why = CX.floor_return(r, tr, st, c, now)
    if fr_ok:
        a, why = "up", fr_why
        r["floor_return"] = True
    else:
        rel_ok, rel_why = CX.floor_release(r, c)
        if rel_ok and "temp high" not in why:
            a, why = "down", rel_why
            r["floor_release"] = True
    live(f"RULE  fan={a}  {why}")
    try:
        import response_model as RM
        mode = RM.mode_for("2x2", c)
        if mode != "off":
            legal = [("hold", 0, 0)]
            if not RM.safety_forced(why):
                for act, de in (("up", 1), ("down", -1)):
                    nv0, _ = check_limit(act, r, st, c)
                    if nv0 is not None:
                        legal.append((act, de, 0))
            cl = climate(c)
            targets = {"temp": r.get("tgt"), "rh": cl["rh"], "vpd": cl.get("vpd")}
            action, info = RM.advise(
                "2x2", mode, r.get("period"), r.get("t"), r.get("rh"), r.get("vpd"),
                a, why, legal, targets, RM.drift_from_trends(tr), False,
                ts=now.isoformat(timespec="seconds"),
            )
            r["mpc"] = info
            live(f"MPC  {info.get('mode')}  rule={info.get('rule')} mpc={info.get('mpc')}  "
                 f"pred scores rule={info.get('rule_score')} mpc={info.get('mpc_score')}  {info.get('why') or ''}")
            if action and mode == "live" and not info.get("forced"):
                a, why = action, info.get("why") or why
    except Exception as e:
        live(f"MPC  unavailable ({type(e).__name__})")
    nv, lim = (None, "")
    if dash_fan:
        lim = "dashboard command already applied this cycle"
        a, why = "hold", lim
        live(f"RULE  fan={a}  {why}")
    elif a != "hold" and not wd and not paused:
        nv, lim = check_limit(a, r, st, c)
        if nv is None: live(f"LIMIT  {lim}")
    elif wd:
        lim = "watchdog acted"
    # ---- humidifier decision (one actuator per cycle: a fan change goes first) ----
    try:
        gnote = CX.gain_observe(st, r, now, hc)
        if gnote:
            live(f"PULSE  {gnote}")
        if CX.hum_noresp_alert_due(st, now, hc) and not DRYRUN:
            n_ = int(st.get("hum_noresp_run", 0))
            msg = (f"2x2 humidifier: the last {n_} mist pulses did not raise tent RH (learned gain {st.get('hum_gain')}%/s). "
                   "Please check the water tank and that it actually mists on level 1.")
            try:
                L.notify("Tent 2x2 humidifier check", msg, {"tag": "tent2x2_hum_noresp"})
                st["hum_noresp_push"] = now.isoformat(); live(f"PUSH alert: {msg}")
            except Exception:
                live("humidifier no-response push failed")
    except Exception as e:
        live(f"PULSE  gain tracking failed ({type(e).__name__})")
    pulse_plan = CX.pulse_len(r.get("rh"), st.get("hum_gain"), hc, pulse_ceiling(c))
    ha_, hwhy, hnotes = h_decide(r, tr, c)
    for n_ in hnotes: live(f"TREND NOTE  {n_}")
    live(f"RULE  mist={ha_}  {hwhy}")
    hv, hlim = None, ""
    mx_h = float(hc.get("max_level", 35))
    stale = (r.get("h") or {}).get("level")
    if hc.get("enabled") and not hf and stale is not None and stale > mx_h + 1e-9 and nv is None and not wd:
        # Illegal or above-cap raw lv (not 0/35/50 under the current cap) must snap every cycle.
        hv, hlim = h_next_level(stale, ha_, c, why=hwhy if (hwhy or "").startswith("stop mist") else "snap stale mist")
        live(f"LIMIT  snapping stale mist {stale:g} -> {hv} ({hlim})")
    elif hc.get("enabled") and ha_ != "hold" and not hf:
        if nv is not None or wd:
            hlim = "humidifier waits: fan change this cycle"
        else:
            hv, hlim = h_check_limit(ha_, r, st, c, why=hwhy)
        if hv is None: live(f"LIMIT  {hlim}")
    elif not hc.get("enabled"):
        hlim = "humidifier control disabled"
    applied, by = "no", ""
    need_ai = nv is not None or hv is not None
    last_ai = st.get("last_ai")
    if not need_ai and last_ai and now - datetime.fromisoformat(last_ai) < timedelta(minutes=30):
        reason = diag
    else:
        ctx = dict(r["ctx"]); ctx["trend_per_15min"] = {k: (None if v is None else round(v, 2)) for k, v in tr.items()}
        what = "inline exhaust fan" if nv is not None or hv is None else "humidifier mist level"
        act = (a if (nv is not None or a == 'hold') else f'hold (wanted {a} but blocked: {lim})') if what.startswith("inline") else ha_
        reason = ask_reason(ctx, act, diag, what); st["last_ai"] = now.isoformat()
    live(f"REASON  {reason}")
    if nv is not None:
        frm = r["setting"]
        if can_apply:
            pid = uuid.uuid4().hex[:8]
            ok = False
            try:
                ok = bool(apply_level(nv, c)) and verify_level(nv)
            except Exception as e:
                live(f"ERROR  fan write failed: {type(e).__name__}: {e}")
                ok = False
            if ok:
                record_change(st, a, frm, nv, now, "auto")
                st["last_auto"] = {"id": pid, "from": frm, "to": nv, "ts": now.isoformat()}; st["fail_count"] = 0
                applied, by = "yes", "auto"
                live(f"ACTION  APPLIED fan {a} {frm:g} -> {nv:g}  ({why})")
                live(f"VERIFY  fan setting now {nv:g} (ok)")
                msg = f"Tent 2x2: {r['t']:.1f}F, RH {r['rh']:.0f}%, VPD {r['vpd']:.2f}. Inline fan {a} {frm:g} to {nv:g}. {diag}"
                push(st, now, "Tent 2x2 AI adjusted", msg, {"tag": "tent2x2_change", "actions": [
                    {"action": f"TENTAI_UNDO2_{pid}", "title": "Undo (pause 1h)"}, {"action": f"TENTAI_PAUSE2_{pid}", "title": "Pause 2x2 AI"}]})
            else:
                st["fail_count"] = st.get("fail_count", 0) + 1
                live(f"VERIFY  MISMATCH fan setting did not reach {nv:g} (failure {st['fail_count']})")
                alert_once(st, "write_fail_push", now, f"2x2 fan write to {nv:g} could not be confirmed (Pi/Bluetooth). Nothing further changed.", 30)
                if st["fail_count"] >= c["pause_after_failed_writes"]:
                    st["paused_until"] = (now + timedelta(hours=1)).isoformat(); live("PAUSED  2x2 fan AI paused 1h after repeated failed writes")
        elif DRYRUN:
            live(f"DRYRUN  would apply fan {a} {r['setting']:g} -> {nv:g}")
        else:
            live(f"SUGGEST  fan {a} {r['setting']:g} -> {nv:g} (suggest mode, not applied)")
    elif a == "hold" and not lim and hv is None:
        live(f"DECISION  hold  ({why})")
    happ = ""
    pulse_s = ""
    leftover = (r.get("h") or {}).get("level") or 0
    # Pulse instead of leaving mist at 35. One actuator: if the fan already moved, wait.
    # Never override a flip-quiet / cooldown / pause / empty-water block: check limits as if starting from 0
    # (being already at the 35 cap must not skip those blocks or start a pulse during quiet).
    note_pulse_sensor_update(r, st)
    # ctrlfix 2026-12-06: count real RH sensor updates since the pulse (HA history), not one per 5-min cycle.
    seen_hist = CX.updates_since(r.get("rh_series"), st.get("last_pulse_ts"))
    if st.get("last_pulse_ts") and seen_hist > int(st.get("pulse_updates_seen", 0)):
        st["pulse_updates_seen"] = seen_hist
    if ha_ == "up":
        okp, pwhy = may_pulse(r, tr, st, c)
        if not okp:
            ha_, hwhy, hv, hlim = "hold", pwhy, None, pwhy
        elif nv is not None or wd:
            hlim = "humidifier waits: fan change this cycle"
            hv = None
        else:
            r_from_off = dict(r)
            r_from_off["h"] = dict(r.get("h") or {})
            r_from_off["h"]["level"] = 0
            allowed, lim = h_check_limit("up", r_from_off, st, c, why=hwhy)
            if allowed is None:
                ha_, hwhy, hv, hlim = "hold", lim or "pulse blocked", None, lim
            else:
                hv = 35
    # Never leave leftover non-zero mist between cycles (level 1 overshoots if held).
    if leftover > 0 and ha_ != "up":
        ha_, hwhy, hv, hlim = "down", "cut leftover mist to 0 (pulse only)", 0, ""
    if hv is not None:
        frm = r["h"]["level"]
        if can_apply:
            pid = uuid.uuid4().hex[:8]
            ok = False
            try:
                if ha_ == "up" and hv == 35:
                    ok, secs = apply_mist_pulse(c, seconds=pulse_plan)
                    pulse_s = secs if ok or secs else 0
                    hv_final = 0
                else:
                    ok = bool(apply_mist(hv, c)) and verify_mist(hv)
                    hv_final = hv
            except Exception as e:
                live(f"ERROR  mist write failed: {type(e).__name__}: {e}")
                ok = False
                hv_final = 0
                try:
                    apply_mist(0, c)
                except Exception:
                    pass
            if ok:
                record_change_h(st, ha_, frm, hv_final, now, "auto")
                st["last_auto_h"] = {"id": pid, "from": frm, "to": hv_final, "ts": now.isoformat(), "pulse_s": pulse_s}; st["fail_count_h"] = 0
                if ha_ == "up":
                    mark_pulse_started(st, r, now=datetime.now(L.TZ))
                    CX.gain_pending_set(st, r, datetime.now(L.TZ), pulse_s)
                applied, by, happ = "yes", "auto", "yes"
                if ha_ == "up":
                    live(f"ACTION  APPLIED mist pulse 35 for {pulse_s}s then 0  ({hwhy})")
                    msg = f"Tent 2x2: {r['t']:.1f}F, RH {r['rh']:.0f}% (AC probe), VPD {r['vpd']:.2f}. Humidifier pulse {pulse_s}s at level 1, then off. {hwhy}"
                else:
                    live(f"ACTION  APPLIED mist {ha_} {frm:g} -> {hv_final:g}  ({hwhy})")
                    live(f"VERIFY  mist level now {hv_final:g} (ok)")
                    msg = f"Tent 2x2: {r['t']:.1f}F, RH {r['rh']:.0f}% (AC probe), VPD {r['vpd']:.2f}. Humidifier mist {ha_} {frm:g} to {hv_final:g}. {hwhy}"
                push(st, now, "Tent 2x2 humidifier", msg, {"tag": "tent2x2_hum_change", "actions": [
                    {"action": f"TENTAI_UNDO2H_{pid}", "title": "Undo (pause 1h)"}, {"action": f"TENTAI_PAUSE2H_{pid}", "title": "Pause humidifier AI"}]})
            else:
                st["fail_count_h"] = st.get("fail_count_h", 0) + 1
                live(f"VERIFY  MISMATCH humidifier write not confirmed (failure {st['fail_count_h']})")
                alert_once(st, "hum_write_fail_push", now, f"2x2 humidifier write could not be confirmed (VIVOSUN cloud). Mist was commanded back to 0.", 30)
                if st["fail_count_h"] >= hc["pause_after_failed_writes"]:
                    st["paused_until_h"] = (now + timedelta(hours=1)).isoformat(); live("PAUSED  2x2 humidifier AI paused 1h after repeated failed writes")
        elif DRYRUN:
            if ha_ == "up":
                live(f"DRYRUN  would pulse mist 35 for {pulse_plan}s then 0")
                pulse_s = pulse_plan
            else:
                live(f"DRYRUN  would apply mist {ha_} {frm:g} -> {hv:g}")
        else:
            live(f"SUGGEST  mist {ha_} {frm:g} -> {hv:g} (suggest mode, not applied)")
    elif ha_ == "hold" and hc.get("enabled"):
        live(f"DECISION  humidifier hold  ({hwhy})")
    # After a pulse, keep settling until 3 min and 2 sensor updates have passed.
    if ha_ != "up" and (st.get("pulse_observe") or st.get("last_pulse_ts")) and not st.get("pulse_settle_done"):
        settled, swhy = pulse_settled(r, st, c)
        if settled:
            st["pulse_observe"] = False
            st["pulse_settle_done"] = True
            live("PULSE  settle complete; next cycle may pulse")
        else:
            live(f"PULSE  still settling ({swhy})")
    if r.get("rh") is not None:
        st["last_cycle_rh"] = r["rh"]
    save_state(st)
    log_decision(ts_local=now.isoformat(timespec="seconds"), mode=("dryrun" if DRYRUN else MODE), period=r["period"], temp_f=r["t"], rh=r["rh"],
                 vpd=r["vpd"], fan_actual=r["fan"], fan_setting=r["setting"], ctl_mode=r["ctl_mode"], action=a, reason=reason + " | " + diag,
                 limit_notes=lim or "; ".join(notes) or hlim, applied=applied, approved_by=by, hum_level=r["h"]["level"], hum_mode=r["h"]["mode"],
                 hum_action=ha_, hum_note=hlim or hwhy, pulse_s=pulse_s, reading=r)
    try:
        floor_watch(st, r, c, now, can_apply and not paused)
    except Exception as e:
        live(f"WATCH  failed ({type(e).__name__})")


def floor_watch(st, r, c, start, can_apply, budget_min=None):
    """ctrlfix 2026-12-06: while the fan sits below exhaust_floor (0), keep this cycle alive for up to
    floor_return.watch_min minutes (never past watch_cycle_budget_min after the cycle start) and step back to the
    floor the moment the 3-reading RH median reaches watch_rh. At fan 0 RH climbs ~1 point/min, so the 5-min timer
    alone overshoots the 70 cap. Only the timing of the one return write changes; no extra writes."""
    W, thr, poll, budget = CX.watch_cfg(c)
    if budget_min is not None:   # 2026-12-11 tune: return watch chained after a release watch uses chain_budget_min
        budget = float(budget_min)
    fr = CX._fr_cfg(c)
    floor = float(c.get("exhaust_floor", 0) or 0)
    if not fr.get("enabled") or W <= 0 or DRYRUN or not can_apply:
        return False
    try:
        cur = L.num((L.ha_get("/api/states/" + E["set"]) or {}).get("state"))
        mode = (L.ha_get("/api/states/" + E["mode"]) or {}).get("state")
    except Exception:
        return False
    if cur is not None and mode == "on" and floor > 0 and cur == floor and CX._frel_cfg(c).get("watch"):
        return release_watch(st, r, c, start, cur, mode, floor, W, poll, budget)
    if cur is None or cur >= floor or mode != "on":
        return False
    if st.get("paused_until") and datetime.now(L.TZ) < datetime.fromisoformat(st["paused_until"]):
        return False
    off = float(((c.get("sensor_offsets") or {}).get("tent_rh")) or 0)
    end = min(datetime.now(L.TZ) + timedelta(minutes=W), start + timedelta(minutes=budget))
    vals = [r.get("rh_now")]
    live(f"WATCH  fan {cur:g} below floor {floor:g}: watching RH until {end:%H:%M:%S} (return at 3-reading median >= {thr:g})")
    while datetime.now(L.TZ) + timedelta(seconds=poll) <= end:
        time.sleep(poll)
        try:
            v = L.num((L.ha_get("/api/states/" + E["rh"]) or {}).get("state"))
        except Exception:
            v = None
        if v is not None:
            vals.append(v + off)
        ok, why = CX.watch_should_return(vals, c)
        if not ok:
            continue
        now2 = datetime.now(L.TZ)
        hist = [h for h in st.get("hist", []) if now2 - datetime.fromisoformat(h["ts"]) < timedelta(hours=1)]
        frel_w = CX._frel_cfg(c)
        if frel_w.get("enabled") and CX.is_dance({"from": cur, "to": floor}, floor):
            dance_hist, _o = CX.split_hist(hist, floor)
            dcap = int(frel_w.get("dance_hourly_cap", 12))
            if len(dance_hist) >= dcap:
                live(f"WATCH  {why} but floor dance hourly cap {dcap} reached; next cycle decides")
                return False
        elif len(hist) >= c["max_changes_per_hour"]:
            live(f"WATCH  {why} but hourly cap {c['max_changes_per_hour']} reached; next cycle decides")
            return False
        ok_w = False
        try:
            ok_w = bool(apply_level(int(floor), c)) and verify_level(int(floor))
        except Exception as e:
            live(f"ERROR  watch fan write failed: {type(e).__name__}: {e}")
        if ok_w:
            record_change(st, "up", cur, int(floor), now2, "auto")
            st["fail_count"] = 0
            live(f"ACTION  APPLIED fan up {cur:g} -> {int(floor)}  ({why})")
            save_state(st)
            log_decision(ts_local=now2.isoformat(timespec="seconds"), mode=MODE, period=r["period"], temp_f=r.get("t"), rh=vals[-1],
                         vpd=None, fan_actual=cur, fan_setting=cur, ctl_mode=mode, action="up", reason=why,
                         limit_notes="floor watch", applied="yes", approved_by="auto", reading=r)
            chain_release_watch(st, r, c, start, now2, mode, floor, poll)
            return True
        st["fail_count"] = st.get("fail_count", 0) + 1
        live(f"VERIFY  MISMATCH watch fan write to {int(floor)} not confirmed (failure {st['fail_count']})")
        save_state(st)
        return False
    live("WATCH  ended without a return (RH stayed under the watch threshold)")
    return False


def chain_window(fr, start, ret_at, poll):
    """2026-12-08 15:16 tune: (wake, end) for the release watch chained after a floor return, or None.
    Wake 2 polls before min_gap_min after the return (fresh readings fill the median), end at
    start + chain_budget_min (kept under the 5-min timer and the 300 s service timeout)."""
    if not (fr.get("enabled") and fr.get("watch") and fr.get("chain_after_return")):
        return None
    gap = float(fr.get("min_gap_min", 3.0))
    end = start + timedelta(minutes=float(fr.get("chain_budget_min", 4.3)))
    wake = max(start, ret_at + timedelta(minutes=gap) - timedelta(seconds=2 * poll))
    if ret_at + timedelta(minutes=gap) + timedelta(seconds=poll) > end:
        return None
    return wake, end


def chain_release_watch(st, r, c, start, ret_at, mode, floor, poll):
    """2026-12-08 15:16 tune: returns happen ~0.5 min into a cycle, so the fan sat at 1 for the full 5 min until the
    next cycle's release and RH crashed 69 -> 55-58. Keep watching in the same cycle and release (1 -> 0) once
    min_gap_min has passed and the fresh 3-reading median is under watch_rh. All check_limit rules still apply."""
    if DRYRUN or not r.get("lights_on", True):
        return False
    win = chain_window(CX._frel_cfg(c), start, ret_at, poll)
    if not win:
        return False
    wake, end = win
    live(f"WATCH  chained release watch after the return (wake {wake:%H:%M:%S}, end {end:%H:%M:%S})")
    time.sleep(max(0.0, (wake - datetime.now(L.TZ)).total_seconds()))
    W = (end - datetime.now(L.TZ)).total_seconds() / 60.0
    if W <= 0:
        return False
    budget = (end - start).total_seconds() / 60.0
    return release_watch(st, dict(r, rh_now=None), c, start, float(floor), mode, floor, W, poll, budget)


def return_after_release_watch(st, r, c, start, poll):
    """2026-12-11 tune: a release made by the in-cycle watch ended the cycle with nothing watching fan 0, so RH ran
    64 -> 72-75 (over the 70 cap) before the next 5-min cycle returned the fan (night 18-19 Dec 10-11, 19% of night
    over 70). Keep watching for the floor return until start + chain_budget_min. Same return rule/caps, one write max."""
    end_min = float(CX._frel_cfg(c).get("chain_budget_min", 4.3))
    if (start + timedelta(minutes=end_min) - datetime.now(L.TZ)).total_seconds() < 2 * poll:
        return False
    live("WATCH  chained return watch after the release")
    return floor_watch(st, dict(r, rh_now=None), c, start, True, budget_min=end_min)


def release_watch(st, r, c, start, cur, mode, floor, W, poll, budget):
    """2026-12-08 tune: fan at the floor (1), lights on: keep the cycle alive like the floor-return watch and drop
    1 -> 0 the moment the 3-reading RH median is under floor_release.watch_rh. All check_limit rules apply (flip quiet,
    dance cap with room for the return, min_gap_min after the last change, pause, controller mode). One write max."""
    from statistics import median as _med
    lit = r.get("lights_on", True)
    if not lit and not CX._frel_cfg(c).get("night"):
        return False
    if st.get("paused_until") and datetime.now(L.TZ) < datetime.fromisoformat(st["paused_until"]):
        return False
    hi_t = float(tuple(climate(c)["temp_day" if lit else "temp_night"])[1])
    if r.get("t") is not None and float(r["t"]) >= hi_t:
        return False
    off = float(((c.get("sensor_offsets") or {}).get("tent_rh")) or 0)
    end = min(datetime.now(L.TZ) + timedelta(minutes=W), start + timedelta(minutes=budget))
    vals = [r.get("rh_now")]
    thr = float(CX._frel_cfg(c).get("watch_rh", CX._frel_cfg(c)["rh"]))
    live(f"WATCH  fan {cur:g} at floor: watching RH until {end:%H:%M:%S} (release at 3-reading median < {thr:g})")
    blocked_note = None
    frel_ra = CX._frel_cfg(c)
    while datetime.now(L.TZ) + timedelta(seconds=poll) <= end:
        time.sleep(poll)
        try:
            v = L.num((L.ha_get("/api/states/" + E["rh"]) or {}).get("state"))
        except Exception:
            v = None
        if v is not None:
            vals.append(v + off)
        ok, why = CX.watch_should_release(vals, c)
        if not ok:
            continue
        now2 = datetime.now(L.TZ)
        m = float(_med([x for x in vals if x is not None][-3:]))
        r2 = dict(r, now=now2, setting=cur, ctl_mode=mode, rh=m, floor_release=True, release_rh=thr)
        rel_ok, _w = CX.floor_release(r2, c)
        nv, note = check_limit("down", r2, st, c) if rel_ok else (None, "floor release conditions not met")
        if nv is not None and int(nv) < int(floor) and not lit and frel_ra.get("return_after_release"):
            # 2026-12-11 tune: at night RH climbs ~2-3 pts/min at fan 0, so only release while enough of the cycle is
            # left to watch (and make) the floor return in the same cycle; otherwise fan stays at 1 to the next cycle.
            left = (start + timedelta(minutes=float(frel_ra.get("chain_budget_min", 4.3))) - now2).total_seconds() / 60.0
            if left < float(frel_ra.get("night_release_min_left_min", 1.5)):
                nv, note = None, "night release skipped: too little cycle left to watch the return"
        if nv is None or int(nv) >= int(floor):
            # 2026-12-09 12:18 tune: keep watching (e.g. min_gap_min not yet passed) instead of leaving the fan at 1
            # until the next 5-min cycle; still one write max, all limits re-checked each poll.
            if note != blocked_note:
                live(f"WATCH  {why} but {note}; still watching")
                blocked_note = note
            continue
        ok_w = False
        try:
            ok_w = bool(apply_level(int(nv), c)) and verify_level(int(nv))
        except Exception as e:
            live(f"ERROR  watch fan write failed: {type(e).__name__}: {e}")
        if ok_w:
            record_change(st, "down", cur, int(nv), now2, "auto")
            st["fail_count"] = 0
            live(f"ACTION  APPLIED fan down {cur:g} -> {int(nv)}  ({why})")
            save_state(st)
            log_decision(ts_local=now2.isoformat(timespec="seconds"), mode=MODE, period=r["period"], temp_f=r.get("t"), rh=vals[-1],
                         vpd=None, fan_actual=cur, fan_setting=cur, ctl_mode=mode, action="down", reason=why,
                         limit_notes="release watch", applied="yes", approved_by="auto", reading=r)
            if frel_ra.get("return_after_release"):
                try:
                    return_after_release_watch(st, r, c, start, poll)
                except Exception as e:
                    live(f"WATCH  chained return watch failed ({type(e).__name__})")
            return True
        st["fail_count"] = st.get("fail_count", 0) + 1
        live(f"VERIFY  MISMATCH watch fan write to {int(nv)} not confirmed (failure {st['fail_count']})")
        save_state(st)
        return False
    live("WATCH  ended without a release (RH stayed at/over the release threshold)")
    return False


# ---- phone action helpers (called by listener.py) ----
def _safe_after_pause(st, why):
    try:
        c = cfg()
        if h_cfg(c).get("enabled") and MODE == "apply": hum_safe_state(c, st, "AI paused: " + why)
    except Exception as e:
        live(f"SAFE  could not set humidifier safe state after pause ({type(e).__name__})")

def phone_undo(pid, say):
    now = datetime.now(L.TZ); st = load_state(); c = cfg(); la = st.get("last_auto"); msg = ""
    if la and la["id"] == pid:
        cur = L.num(L.ha_get("/api/states/" + E["set"])["state"])
        if cur is not None and abs(cur - la["to"]) < 0.01 and c["level_min"] <= la["from"] <= c["level_max"]:
            apply_level(la["from"], c); record_change(st, "up" if la["from"] > cur else "down", cur, la["from"], now, "undo")
            msg = f"Undone: 2x2 fan back to {la['from']:g}. "; live(f"PHONE  UNDO {pid}: fan {cur:g} -> {la['from']:g}")
        else:
            msg = "2x2 fan was already changed, so I left it. "; live(f"PHONE  Undo {pid} skipped, setting already {cur}")
    else:
        msg = "That 2x2 change is no longer the latest, nothing undone. "
    st["paused_until"] = (now + timedelta(hours=1)).isoformat(); _safe_after_pause(st, "fan undo/pause"); save_state(st); live("PAUSED  2x2 AI paused for 1 hour by Undo")
    say("Tent 2x2 AI paused", msg + "2x2 fan AI is paused for 1 hour.", "tent2x2_status", {"actions": [{"action": "TENTAI_RESUME2_x", "title": "Resume 2x2 AI"}]})


def phone_pause(pid, say, hours=1):
    now = datetime.now(L.TZ); st = load_state(); st["paused_until"] = (now + timedelta(hours=hours)).isoformat(); _safe_after_pause(st, "phone pause"); save_state(st)
    live(f"PAUSED  2x2 AI paused for {hours:g}h from phone")
    say("Tent 2x2 AI paused", "2x2 fan AI is paused for 1 hour. The fan stays where it is.", "tent2x2_status",
        {"actions": [{"action": "TENTAI_RESUME2_x", "title": "Resume 2x2 AI"}]})


def phone_resume(pid, say):
    st = load_state(); st.pop("paused_until", None); save_state(st); live("RESUMED  2x2 fan AI resumed from phone")
    say("Tent 2x2 AI resumed", "2x2 fan AI is running again.", "tent2x2_status")


def phone_undo_h(pid, say):
    now = datetime.now(L.TZ); st = load_state(); c = cfg(); la = st.get("last_auto_h"); msg = ""
    if la and la["id"] == pid:
        cur = L.num(L.ha_get("/api/states/" + E["h_mist"])["state"])
        if cur is not None and abs(cur - la["to"]) < 0.01 and la["from"] in h_steps(c):
            apply_mist(la["from"], c); record_change_h(st, "up" if la["from"] > cur else "down", cur, la["from"], now, "undo")
            msg = f"Undone: humidifier mist back to {la['from']:g}. "; live(f"PHONE  UNDO {pid}: mist {cur:g} -> {la['from']:g}")
        else:
            msg = "Humidifier was already changed, so I left it. "; live(f"PHONE  Undo {pid} skipped, mist already {cur}")
    else:
        msg = "That humidifier change is no longer the latest, nothing undone. "
    st["paused_until_h"] = (now + timedelta(hours=1)).isoformat(); _safe_after_pause(st, "humidifier undo/pause"); save_state(st); live("PAUSED  2x2 humidifier AI paused for 1 hour by Undo")
    say("Tent 2x2 humidifier paused", msg + "Humidifier AI is paused for 1 hour.", "tent2x2_status", {"actions": [{"action": "TENTAI_RESUME2H_x", "title": "Resume humidifier AI"}]})


def phone_pause_h(pid, say, hours=1):
    now = datetime.now(L.TZ); st = load_state(); st["paused_until_h"] = (now + timedelta(hours=hours)).isoformat(); _safe_after_pause(st, "phone pause"); save_state(st)
    live(f"PAUSED  2x2 humidifier AI paused for {hours:g}h from phone")
    say("Tent 2x2 humidifier paused", "Humidifier AI is paused for 1 hour. It stays where it is.", "tent2x2_status",
        {"actions": [{"action": "TENTAI_RESUME2H_x", "title": "Resume humidifier AI"}]})


def phone_resume_h(pid, say):
    st = load_state(); st.pop("paused_until_h", None); save_state(st); live("RESUMED  2x2 humidifier AI resumed from phone")
    say("Tent 2x2 humidifier resumed", "Humidifier AI is running again.", "tent2x2_status")


if __name__ == "__main__":
    if "--list-stages" in sys.argv:
        for n in stages.names():
            if n == "current":
                print(f"{n:14} saved bands in tent2x2_config.json")
            else:
                pr = stages.profile(n)
                print(f"{pr['name']:14} {pr['label']}: day {pr['temp_day'][0]:g}-{pr['temp_day'][1]:g}F  "
                      f"night {pr['temp_night'][0]:g}-{pr['temp_night'][1]:g}F  RH {pr['rh'][0]:g}-{pr['rh'][1]:g}  "
                      f"VPD {pr['vpd'][0]:g}-{pr['vpd'][1]:g}")
        raise SystemExit(0)
    if "--stage" in sys.argv:
        i = sys.argv.index("--stage")
        if i + 1 >= len(sys.argv):
            raise SystemExit("usage: tent2x2.py --stage NAME")
        import os as _os
        _os.environ["TENTAI_STAGE_2X2"] = stages.normalize(sys.argv[i + 1]) or sys.argv[i + 1]
    if len(sys.argv) > 1 and sys.argv[1] == "--safe":   # used on stop/failure: humidifier -> safe state
        try:
            allowed, why = LOCK.allow_safe(L.ha_get)
        except Exception as e:
            allowed, why = False, f"lock check failed ({type(e).__name__})"
        if not allowed:
            live("SAFE skipped: " + why); sys.exit(0)
        st = load_state(); ok = hum_safe_state(cfg(), st, "AI stopped or failed"); save_state(st); sys.exit(0 if ok else 1)
    if len(sys.argv) > 1 and sys.argv[1] in ("--pause", "--resume", "--pause-h", "--resume-h"):
        st = load_state(); key = "paused_until_h" if sys.argv[1].endswith("-h") else "paused_until"; who = "humidifier" if key.endswith("_h") else "fan"
        if sys.argv[1].startswith("--pause"):
            h = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
            st[key] = (datetime.now(L.TZ) + timedelta(hours=h)).isoformat(); live(f"PAUSED  2x2 {who} AI paused {h:g}h from terminal")
        else:
            st.pop(key, None); live(f"RESUMED  2x2 {who} AI resumed from terminal")
        if sys.argv[1].startswith("--pause"):
            try: hum_safe_state(cfg(), st, "AI paused from terminal")
            except Exception as e: live(f"SAFE  failed ({type(e).__name__})")
        save_state(st); sys.exit(0)
    try:
        main()
    except Exception as e:
        try: live(f"ERROR  {type(e).__name__}: {e}")
        except Exception: pass
        print("ERROR", type(e).__name__, e, file=sys.stderr)
        # Device/HA HTTP failures must not abort the cycle or trigger ExecStopPost --safe.
        if isinstance(e, (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ConnectionError, OSError)):
            try:
                now = datetime.now(L.TZ)
                log_decision(ts_local=now.isoformat(timespec="seconds"), mode=MODE,
                             limit_notes=f"cycle continued after {type(e).__name__}: {e}", applied="no")
            except Exception:
                pass
            sys.exit(0)
        sys.exit(1)
