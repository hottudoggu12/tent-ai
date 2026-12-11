#!/usr/bin/env python3
"""Tent AI fan loop. SUGGEST-ONLY by default.

Reads tent sensors + port 2 (inline fan) / port 5 (canopy fan) settings from Home Assistant,
decides fan direction from deterministic sanity rules (the model only writes the reason),
enforces hard limits in code, and logs to decisions.csv and live.log.
In MODE=suggest it never calls a HA service that changes anything (GET only, plus notify).
The apply path exists but only runs when MODE=apply, or from an Approve tap in the listener.
The HA token is read from ~/.config/tent/ha_token.txt and never printed or logged.
"""
import csv, json, os, subprocess, sys, urllib.request, uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import stages
import dehum as DEHUM
import manual_modes as MM

# ---------------- config ----------------
MODE = os.environ.get("TENTAI_MODE", "suggest")      # "suggest" (approval pushes) or "apply" (auto micro adjust)
DRYRUN = os.environ.get("TENTAI_DRYRUN", "0") == "1" # compute + log only: no writes, no pushes
import tentai_lock as LOCK
HA = "http://ha.example.lan"
OLLAMA = "http://localhost:11434"
MODEL = "qwen3:8b"
# Thinking is for the live console only. Timed on startup; disabled if it is too slow.
THINK = os.environ.get("TENTAI_THINK", "1") not in ("0", "false", "no")
THINK_BUDGET_SEC = 40
TZ = ZoneInfo("America/New_York")
DIR = os.path.expanduser("~/tentai")
ACLOUD = os.path.join(DIR, "acloud.py")
AUTO_LOW_WRITES = False   # cloud Auto speed writes did not apply (17:12 test): hold port 2 in Auto, controller triggers run it
AUTO_CTL = {}   # port -> {"hi": Auto high level} while that port runs on controller Auto triggers (lever = Auto LOW level via cloud)


def acloud(*args, timeout=60):
    """AC Infinity cloud helper (port 2 Auto low level). Returns dict; never raises."""
    try:
        r = subprocess.run([sys.executable, ACLOUD, *map(str, args)], capture_output=True, text=True, timeout=timeout)
        return json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception as e:
        return {"ok": False, "error": type(e).__name__}
TOKEN_FILE = os.path.expanduser("~/.config/tent/ha_token.txt")
P = "grow_controller_4x4_"
LIGHTS_ON_HOUR, LIGHTS_OFF_HOUR = 17, 5              # lights on 17:00 -> 05:00 ET
# Exhaust pacing: the 4x4 cloud log shows a 15-30 min response to a +/-1 exhaust
# step. Wait 20 minutes (middle of that window) so the trend can show before the
# next notch. Reversal stays 30 minutes (the long end of the same measurement).
AI_CFG_FILE = os.path.join(DIR, "tentai_config.json")

def load_ai_config():
    try:
        return json.load(open(AI_CFG_FILE))
    except Exception:
        return {}

AI_CFG = load_ai_config()
SETTLE_MIN = int(AI_CFG.get("settle_min", stages.SETTLE_MIN))
COOLDOWN_MIN = int(AI_CFG.get("cooldown_min", SETTLE_MIN))
HEAT_ESCAPE_F = float(AI_CFG.get("heat_escape_f", 2.0))   # 2026-12-10: p2 up skips cooldown/reversal when temp >= band high + this
TREND_WINDOW_MIN = int(AI_CFG.get("trend_window_min", stages.TREND_WINDOW_MIN))
TREND_AHEAD_MIN = int(AI_CFG.get("trend_ahead_min", stages.TREND_AHEAD_MIN))
FLIP_QUIET_MIN = 20                                  # no changes within N min after a light flip
STAGE = stages.resolve_name("4x4", cfg_stage=AI_CFG.get("stage"))

def _climate_from_stage(stage):
    if stage == "current" and AI_CFG.get("temp_day"):
        return stages.climate_for("4x4", "current", AI_CFG)
    name = "flower_1_4" if stage == "current" else stage
    return stages.climate_for("4x4", name)

OVERRIDE = None   # active treatment_override dict (tentai_config.json) or None; see stages.effective_climate()


def apply_stage(stage, persist=False):
    """Set TARGETS / DOWN_RH_CAP / WATCH_COLD from a named stage (plus any active treatment_override). Never writes devices."""
    global STAGE, TARGETS, DOWN_RH_CAP, WATCH_COLD, OVERRIDE
    STAGE = stages.normalize(stage) or stages.DEFAULT_STAGE["4x4"]
    cl = _climate_from_stage(STAGE)
    cfg = load_ai_config()
    cl = stages.apply_no_dehum(cl, bool(cfg.get("no_dehum", AI_CFG.get("no_dehum", False))))
    cl, OVERRIDE = stages.effective_climate("4x4", cl, cfg)   # expires by itself; stage and stage_state are untouched
    TARGETS = {"day": {"temp": tuple(cl["temp_day"])}, "night": {"temp": tuple(cl["temp_night"])},
               "rh": tuple(cl["rh"]), "vpd": tuple(cl["vpd"])}
    if cl.get("vpd_day") and cl.get("vpd_night"):
        TARGETS["vpd_day"], TARGETS["vpd_night"] = tuple(cl["vpd_day"]), tuple(cl["vpd_night"])
    DOWN_RH_CAP = float(cl.get("rh_cap") or stages.down_rh_cap(TARGETS["rh"][1]))
    WATCH_COLD = stages.watch_cold(TARGETS["night"]["temp"][0], 70.0)
    if persist:
        cfg = load_ai_config()
        cfg["stage"] = STAGE
        json.dump(cfg, open(AI_CFG_FILE, "w"), indent=2)
        cfg["stage"] = STAGE
    return STAGE, cl

TARGETS = {"day": {"temp": (76, 80)}, "night": {"temp": (70, 72)},
           "rh": (50, 60), "vpd": (1.0, 1.4)}
# Only these entities may ever be written, and only in apply mode. One step = +/-1 on_power.
CONTROL = {
    2: {"entity": f"number.{P}port_2_on_power", "mode": f"select.{P}port_2_active_mode",
        "cur": f"sensor.{P}port_2_current_power", "min": 0, "max": 8, "step": 1},
    5: {"entity": f"number.{P}port_5_on_power", "mode": f"select.{P}port_5_active_mode",
        "cur": f"sensor.{P}port_5_current_power", "min": 0, "max": 6, "step": 1},
}
FORBIDDEN_PORTS = {1, 3, 4, 6}                       # light, heater, dehumidifier, light fan (generic on_power/mode path)
# Port 4 (dehumidifier) has ONE sanctioned write path: the controller's own humidity-high trigger value, in apply_dehum_trigger().
# Mode, auto settings mode, the trigger enable switch and on_power are never written, so the controller Auto trigger stays the failsafe.
DEHUM_TRIGGER = f"number.{P}port_4_humidity_high_trigger"
DEHUM_ENT = {"mode": f"select.{P}port_4_active_mode", "auto_mode": f"select.{P}port_4_auto_settings_mode",
             "trigger": DEHUM_TRIGGER, "enabled": f"switch.{P}port_4_humidity_high_trigger_enabled",
             "on": f"binary_sensor.{P}port_4_state", "cur": f"sensor.{P}port_4_current_power"}
HEATER_TARGET = f"number.{P}port_3_target_temperature"   # 2026-12-08: the ONLY heater write, see apply_heater_target()
HEATER_MODE_ENT = {"mode": f"select.{P}port_3_active_mode", "auto_mode": f"select.{P}port_3_auto_settings_mode",
                   "target_on": f"switch.{P}port_3_target_temperature_enabled"}
DEHUM_DECISIONS = os.path.join(DIR, "decisions_dehum.csv")
DEHUM_FIELDS = ["ts_local", "mode", "period", "stage", "temp_f", "rh", "vpd", "rh_trend_15m", "p2_set",
                "rh_high", "range_lo", "range_hi", "p4_mode", "p4_on", "p4_cur_power", "trigger_before", "trigger_target",
                "trigger_after", "action", "applied", "reason", "limit_notes"]
DECISIONS = os.path.join(DIR, "decisions.csv")
STATE = os.path.join(DIR, "state.json")
NOTIFY = "mobile_app_phone"
PENDING_MIN = 20                                     # pending suggestion expiry
CHAT = os.path.join(DIR, "chat.csv")
LIVE = os.path.join(DIR, "live.log")
FIELDS = ["ts_local", "mode", "period", "temp_f", "rh", "vpd", "co2", "ctrl_temp_f", "ctrl_rh", "ctrl_vpd",
          "p2_mode", "p2_on_power", "p2_cur_power", "p5_mode", "p5_on_power", "p5_cur_power",
          "p2_suggest", "p5_suggest", "reason", "p2_would_apply", "p5_would_apply", "limit_notes", "applied", "approved_by"]
# ----------------------------------------

MAX_PER_PORT_HOUR = 3                                # changes per port per rolling hour
MAX_TOTAL_HOUR = 5
REVERSAL_MIN = 30                                    # opposite-direction change needs this long
MAX_PUSH_PER_HOUR = 3                                # info pushes
STALE_MIN = 15                                       # probe reading older than this => hold
CO2_DOWN_BLOCK = 1000                                # no exhaust reduction when CO2 above this
SAFE_DEFAULT = {2: 6, 5: 3}
# If we stop deciding (stale/pause), do not leave a fan off. Old never-off floors.
SAFE_IDLE = {2: 2, 5: 1}
# Hot watchdog must force exhaust up, at least to 8 (capped by port max).
WATCH_HOT_TARGET = {2: 8, 5: 3}
WATCH_COLD, WATCH_HOT = 70.0, 82.0
# 2026-12-07: hot watchdog raises exhaust at most +3 per cycle, to at most 4; full target only if temp >= 85F.
WATCH_HOT_STEP = 3
WATCH_HOT_MAX = 4
WATCH_HOT_EXTREME = 85.0
# Floor margin: never raise exhaust unless temp is at least this far above the period floor.
UP_FLOOR_MARGIN = 0.7
# Don't lower exhaust if RH is already this high. Early flower cap is 65 while dehum is out.
DOWN_RH_CAP = 65.0
apply_stage(STAGE)


def token():
    return open(TOKEN_FILE, encoding="utf-8-sig").read().strip()


def ha_get(path):
    r = urllib.request.Request(HA + path, headers={"Authorization": "Bearer " + token()})
    return json.load(urllib.request.urlopen(r, timeout=20))


def ha_post(path, body):  # only reachable from apply_change() or notify()
    r = urllib.request.Request(HA + path, data=json.dumps(body).encode(), method="POST",
                               headers={"Authorization": "Bearer " + token(), "Content-Type": "application/json"})
    return urllib.request.urlopen(r, timeout=20).read()


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None



# Read-only Third Reality soil probes. Never used for actuation.
SOIL_PROBES = (
    (1, "Plant A", "sensor.soil_probe_1_soil_moisture",
     "sensor.soil_probe_1_temperature", "sensor.soil_probe_1_battery"),
)


def read_soil(states, probes=SOIL_PROBES):
    """[{probe, plant, moisture_pct, temp_f, battery_pct}, ...] from HA states. Read-only."""
    out = []
    for n, plant, mid, tid, bid in probes:
        out.append({
            "probe": n, "plant": plant,
            "moisture_pct": num(states.get(mid, {}).get("state")),
            "temp_f": num(states.get(tid, {}).get("state")),
            "battery_pct": num(states.get(bid, {}).get("state")),
        })
    return out


def soil_ctx(soils):
    return {s["plant"]: {"probe": s["probe"], "moisture_pct": s["moisture_pct"],
                         "temp_f": s["temp_f"], "battery_pct": s["battery_pct"]}
            for s in soils}


def soil_line(soils):
    parts = []
    for s in soils:
        m = "?" if s["moisture_pct"] is None else f"{s['moisture_pct']:.1f}%"
        t = "?" if s["temp_f"] is None else f"{s['temp_f']:.1f}F"
        b = "?" if s["battery_pct"] is None else f"{s['battery_pct']:.0f}%"
        parts.append(f"{s['plant']} {m} {t} batt {b}")
    return "soil " + " | ".join(parts) if parts else "soil n/a"


def period_info(now):
    lights_on = now.hour >= LIGHTS_ON_HOUR or now.hour < LIGHTS_OFF_HOUR
    flips = []
    for d in (0, -1):
        base = (now + timedelta(days=d)).replace(minute=0, second=0, microsecond=0)
        for fh in (LIGHTS_OFF_HOUR, LIGHTS_ON_HOUR):
            flips.append(base.replace(hour=fh))
    return lights_on, max(f for f in flips if f <= now)


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save_state(st):
    json.dump(st, open(STATE, "w"))


def log_decision(**kw):
    os.makedirs(DIR, exist_ok=True)
    new = not os.path.exists(DECISIONS)
    with open(DECISIONS, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(FIELDS)
        w.writerow([kw.get(k, "") for k in FIELDS])


def log_chat(who, text, pid=""):
    os.makedirs(DIR, exist_ok=True)
    new = not os.path.exists(CHAT)
    with open(CHAT, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts_local", "who", "pending_id", "text"])
        w.writerow([datetime.now(TZ).isoformat(timespec="seconds"), who, pid, text])


def live(msg):
    """Append a human-readable line to the live console log. Never logs secrets."""
    os.makedirs(DIR, exist_ok=True)
    ts = datetime.now(TZ).strftime("%H:%M:%S")
    line = f"{ts}  {msg}".rstrip()
    with open(LIVE, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


# Routine notices use a new low-importance channel so Android shows a
# banner without sound or vibration. The old tent_ai channel was created
# as high importance and Android will not downgrade it. Urgent notices
# use tent_ai_urgent and may buzz.
NOTIFY_QUIET = {"channel": "tent_ai_quiet", "importance": "low", "priority": "low"}
NOTIFY_URGENT = {"channel": "tent_ai_urgent", "importance": "high", "priority": "high", "ttl": 0}
_NOTIFY_OVERRIDE_KEYS = ("channel", "importance", "priority", "ttl")


def notify(title, message, data=None, urgent=False):
    """Push to Owner's phone via the HA companion app. Never changes a tent device.

    Routine notices (fan/humidifier corrections, status) are silent banners.
    Pass urgent=True for something Owner must physically step in on or decide
    right now (temp/RH out of safe range, water/refill, device really down).
    """
    incoming = dict(data or {})
    if incoming.pop("urgent", False):
        urgent = True
    if (
        not urgent
        and str(incoming.get("priority", "")).lower() == "high"
        and incoming.get("ttl") == 0
    ):
        urgent = True
    for k in _NOTIFY_OVERRIDE_KEYS:
        incoming.pop(k, None)
    payload = dict(NOTIFY_URGENT if urgent else NOTIFY_QUIET)
    payload.update(incoming)
    body = {"title": title, "message": message, "data": payload}
    ha_post(f"/api/services/notify/{NOTIFY}", body)


def clear_notification(tag="tentai"):
    ha_post(f"/api/services/notify/{NOTIFY}", {"message": "clear_notification", "data": {"tag": tag}})


def get_readings(states, now):
    g = lambda e: states.get(e, {}).get("state")
    lights_on, last_flip = period_info(now)
    period = "day" if lights_on else "night"
    tgt = TARGETS[period]["temp"]
    if TARGETS.get("vpd_day") and TARGETS.get("vpd_night"):
        TARGETS["vpd"] = TARGETS["vpd_day"] if lights_on else TARGETS["vpd_night"]
    r = {"now": now, "period": period, "lights_on": lights_on, "last_flip": last_flip, "tgt": tgt,
         "stage": STAGE,
         "t": num(g(f"sensor.{P}probe_sensor_probe_temperature")),
         "rh": num(g(f"sensor.{P}probe_sensor_probe_humidity")),
         "vpd": num(g(f"sensor.{P}probe_sensor_probe_vpd")),
         "co2": num(g(f"sensor.{P}co2_light_sensor_co2")),
         "ct": num(g(f"sensor.{P}controller_temperature")),
         "crh": num(g(f"sensor.{P}controller_humidity")),
         "cvpd": num(g(f"sensor.{P}controller_vpd")),
         "ctl": {p: {"mode": g(c["mode"]), "on_power": num(g(c["entity"])), "cur": num(g(c["cur"]))}
                 for p, c in CONTROL.items()}}
    # port 2 on controller Auto (82F / 65% RH triggers): the loop steers the Auto LOW level instead of the On level
    for p in (2,):
        if r["ctl"][p]["mode"] == "Auto":
            g2 = acloud("get", p)
            s2 = g2.get("settings") or {}
            if g2.get("ok") and s2.get("atType") == 3 and s2.get("onSpead"):
                r["ctl"][p].update(on_power=num(s2.get("offSpead")), auto_hi=num(s2.get("onSpead")), lever="auto_low")
                AUTO_CTL[p] = {"hi": int(s2["onSpead"])}
            else:
                r["ctl"][p]["on_power"] = None   # cannot read the Auto low level: hold this port
                AUTO_CTL.pop(p, None)
        else:
            AUTO_CTL.pop(p, None)
    r["dehum"] = {k: g(e) for k, e in DEHUM_ENT.items()}
    r["dehum"]["trigger"] = num(r["dehum"].get("trigger"))
    r["dehum"]["cur"] = num(r["dehum"].get("cur"))
    # small deadband so sensor noise right at an edge does not trigger changes
    st_ = lambda v, rg, db: None if v is None else ("low" if v < rg[0] - db else "high" if v > rg[1] + db else "ok")
    r["status"] = {"temp": st_(r["t"], tgt, 0.3), "rh": st_(r["rh"], TARGETS["rh"], 1.0),
                   "vpd": st_(r["vpd"], TARGETS["vpd"], 0.03)}
    r["soil"] = read_soil(states)
    r["ctx"] = {"time_et": now.strftime("%H:%M"), "lights": "on" if lights_on else "off",
                "status_vs_target": r["status"],
                "targets": {"temp_f": list(tgt), "rh_pct": list(TARGETS["rh"]), "vpd_kpa": list(TARGETS["vpd"])},
                "tent_probe": {"temp_f": r["t"], "rh": r["rh"], "vpd": r["vpd"], "co2_ppm": r["co2"]},
                "controller_reading_for_reference": {"temp_f": r["ct"], "rh": r["crh"], "vpd": r["cvpd"]},
                "port2_inline_fan": r["ctl"][2], "port5_canopy_fan": r["ctl"][5],
                "soil": soil_ctx(r["soil"]),
                "soil_note": "Read-only soil moisture for Plant A. No watering actuation."}
    return r


def status_line(r):
    def fmt(name, val, unit, st):
        if val is None:
            return f"{name}=? "
        v = f"{val:.1f}{unit}" if name != "VPD" else f"{val:.2f}"
        return f"{name}={v} ({st or '?'})"
    s = r.get("status") or {}
    fans = (f"p2 {r['ctl'][2]['mode']} set={r['ctl'][2]['on_power']:g} now={r['ctl'][2]['cur']:g}, "
            f"p5 {r['ctl'][5]['mode']} set={r['ctl'][5]['on_power']:g} now={r['ctl'][5]['cur']:g}")
    lo, hi = r["tgt"]
    rhlo, rhhi = TARGETS["rh"]
    vlo, vhi = TARGETS["vpd"]
    stg = r.get("stage") or STAGE
    soil = ("  " + soil_line(r["soil"])) if r.get("soil") else ""
    return (f"{r['period']} {stg} (target {lo:g}-{hi:g}F, RH {rhlo:g}-{rhhi:g}, VPD {vlo:g}-{vhi:g})  "
            f"{fmt('T', r['t'], 'F', s.get('temp'))}  {fmt('RH', r['rh'], '%', s.get('rh'))}  "
            f"{fmt('VPD', r['vpd'], '', s.get('vpd'))}  CO2={r['co2'] or '?'}  {fans}{soil}")


def rh_must_vent(r):
    """RH is already over the down-cap: exhaust must go up, even from 0."""
    return r.get("rh") is not None and r["rh"] > DOWN_RH_CAP


def lift_idle_if_off(st, r, now, can_apply, why):
    """Stale/pause fallback: never leave port 2 or 5 at 0. Does not write 1, 3, 4, or 6."""
    lifted = []
    for p, idle in SAFE_IDLE.items():
        if p not in CONTROL or p in FORBIDDEN_PORTS:
            continue
        cur = (r.get("ctl") or {}).get(p, {}).get("on_power")
        mode = (r.get("ctl") or {}).get(p, {}).get("mode")
        if (r.get("ctl") or {}).get(p, {}).get("lever") == "auto_low":
            idle = 1          # Auto low level 1 is not "off": the controller triggers still ramp to the high level
        if cur is None or cur >= idle:
            continue
        if mode in (None, "unavailable", "unknown", "Off"):
            continue
        if DRYRUN or not can_apply:
            live(f"SAFE IDLE  would lift p{p} {cur:g} -> {idle} ({why})")
            lifted.append(p)
            continue
        apply_change(p, idle)
        record_change(st, p, "up", cur, idle, now, "safe_idle")
        live(f"SAFE IDLE  p{p} {cur:g} -> {idle} ({why})")
        r["ctl"][p]["on_power"] = idle
        lifted.append(p)
    if lifted and can_apply and not DRYRUN:
        save_state(st)
    return bool(lifted)


# 2026-12-08 tune: late flower is temp-first by day. Owner accepts hot and dry in late flower;
# when the lights are on and the tent is over its temp band, the high VPD is heat-driven, and
# history shows more exhaust lowers both temp and VPD while RH stays about the same (room air is
# drier than the tent at any exhaust level). So RH-low / VPD-high no longer block exhaust UP and
# VPD-high no longer votes DOWN in that case. RH floor keeps a hard stop if the tent gets very dry.
TEMP_FIRST_STAGES = {"flower_5_7", "ripen", "flush"}
TEMP_FIRST_RH_FLOOR = 40.0
# 2026-12-09 tune: under the floor, temp-first still applies when room air (controller RH) is
# within TEMP_FIRST_ROOM_RH_MARGIN of tent RH: exhaust cannot dry the tent below room air, so
# holding only lets heat build (12-08 21:15-00:15: p2 2 -> 78.9F, p2 4 -> 76F, RH 40 vs 39.7).
TEMP_FIRST_ROOM_RH_MARGIN = 3.0


def temp_first_rh_ok(r):
    rh, crh = r.get("rh"), r.get("crh")
    if rh is None:
        return False
    if rh >= TEMP_FIRST_RH_FLOOR:
        return True
    return crh is not None and crh >= rh - TEMP_FIRST_ROOM_RH_MARGIN


def temp_first(r):
    st = r.get("status") or {}
    return ((r.get("stage") or STAGE) in TEMP_FIRST_STAGES and bool(r.get("lights_on"))
            and st.get("temp") == "high" and temp_first_rh_ok(r))


def why_up(r):
    """If exhaust/fan UP is allowed, return a short why; otherwise the blocking rule."""
    st, t, rh = r["status"], r["t"], r["rh"]
    floor = r["tgt"][0]
    reasons, blocks = [], []
    if st.get("temp") == "high":
        reasons.append("temp high")
    if st.get("rh") == "high":
        reasons.append("RH high")
    if rh_must_vent(r):
        reasons.append("RH over cap")
    if st.get("vpd") == "low":
        reasons.append("VPD low")
    if not reasons:
        blocks.append("no high-temp/high-RH/low-VPD signal")
    tf = temp_first(r)
    if st.get("rh") == "low" and not tf:
        blocks.append("RH is below target low")
    if st.get("vpd") == "high" and not tf:
        blocks.append("VPD is above target high")
    if t is not None and t < floor + UP_FLOOR_MARGIN and not rh_must_vent(r):
        blocks.append(f"temp {t:.1f}F is under floor+{UP_FLOOR_MARGIN}F ({floor:g}+{UP_FLOOR_MARGIN})")
    if over_venting_now(r) and not rh_must_vent(r):
        blocks.append("night over-venting (heater high, temp under 70F): do not raise exhaust")
    if t is None:
        blocks.append("no temp")
    if reasons and not blocks:
        return True, "up: " + ", ".join(reasons)
    return False, "up blocked: " + (", ".join(blocks) if blocks else "not indicated")


def why_down(r):
    """If exhaust/fan DOWN is allowed, return a short why; otherwise the blocking rule."""
    st, t, rh = r["status"], r["t"], r["rh"]
    ceil = r["tgt"][1]
    reasons, blocks = [], []
    if st.get("rh") == "low":
        reasons.append("RH low")
    if st.get("vpd") == "high":
        reasons.append("VPD high")
    if st.get("temp") == "low":
        reasons.append("temp low")
    if not reasons:
        blocks.append("no low-temp/low-RH/high-VPD signal")
    if t is not None and t > ceil:
        blocks.append(f"temp {t:.1f}F is above band high {ceil:g}")
    if rh is not None and rh > DOWN_RH_CAP:
        blocks.append(f"RH {rh:.0f} is above {DOWN_RH_CAP:g}")
    if t is None:
        blocks.append("no temp")
    if reasons and not blocks:
        return True, "down: " + ", ".join(reasons)
    return False, "down blocked: " + (", ".join(blocks) if blocks else "not indicated")


def rule_direction(r):
    """Deterministic fan direction from low/ok/high flags. Conservative if signals conflict."""
    if r["t"] is None or r["rh"] is None:
        return "hold", "probe unavailable"
    up_ok, up_why = why_up(r)
    down_ok, down_why = why_down(r)
    if up_ok and not down_ok:
        return "up", up_why
    if down_ok and not up_ok:
        return "down", down_why
    if up_ok and down_ok:
        return "hold", f"conflict, holding ({up_why}; {down_why})"
    if r["status"] and all(v == "ok" for v in r["status"].values()):
        return "hold", "in range"
    return "hold", f"no safe move ({up_why}; {down_why})"


def sanitize_action(action, r):
    """Override a proposed up/down to hold if it violates sanity rules. Returns (action, note)."""
    if action not in ("up", "down"):
        return "hold", ""
    ok, why = (why_up if action == "up" else why_down)(r)
    if ok:
        return action, ""
    return "hold", f"overridden: {why}"


def check_limit(p, a, r, st):
    """Hard limits + sanity rules. Returns (new_value or None, note)."""
    if p not in CONTROL or p in FORBIDDEN_PORTS:
        return None, f"p{p} not allowed"
    c, cur, now = CONTROL[p], r["ctl"][p], r["now"]
    if r["t"] is None or r["rh"] is None:
        return None, "probe unavailable"
    if a not in ("up", "down"):
        return None, "hold"
    if p == 2 and a == "up":
        _cap, _cwhy = mite_exhaust_cap(r)
        if _cap is not None and cur_p2_level(r) >= _cap:
            return None, "p2 up blocked: " + _cwhy
    sa, note = sanitize_action(a, r)
    if sa != a:
        return None, note or "overridden"
    if cur["mode"] in (None, "unavailable", "unknown", "Off") or cur["on_power"] is None:
        return None, f"p{p} mode/setting unavailable or Off"
    if cur.get("lever") == "auto_low" and not AUTO_LOW_WRITES:
        return None, f"p{p} held: on controller Auto triggers (82F / 65% RH); loop does not write it"
    if now - r["last_flip"] < timedelta(minutes=FLIP_QUIET_MIN):
        return None, f"p{p} blocked: within {FLIP_QUIET_MIN}m of light flip"
    if st.get("paused_until") and now < datetime.fromisoformat(st["paused_until"]):
        return None, "AI paused"
    hist = [h for h in st.get("hist", []) if now - datetime.fromisoformat(h["ts"]) < timedelta(hours=1)]
    mine = [h for h in hist if h["port"] == p]
    last = st.get(f"last_change_p{p}")
    # heat escape: exhaust up may undo a recent step when temp is well over the band top (hourly caps still apply)
    heat_escape = (p == 2 and a == "up" and r["t"] >= r["tgt"][1] + HEAT_ESCAPE_F)
    if last and not heat_escape and now - datetime.fromisoformat(last) < timedelta(minutes=COOLDOWN_MIN):
        return None, f"p{p} blocked: min interval {COOLDOWN_MIN}m since last change"
    if len(mine) >= MAX_PER_PORT_HOUR:
        return None, f"p{p} blocked: hourly cap {MAX_PER_PORT_HOUR}"
    if len(hist) >= MAX_TOTAL_HOUR:
        return None, f"p{p} blocked: total hourly cap {MAX_TOTAL_HOUR}"
    if mine and not heat_escape and mine[-1]["dir"] != a and now - datetime.fromisoformat(mine[-1]["ts"]) < timedelta(minutes=REVERSAL_MIN):
        return None, f"p{p} blocked: reversal within {REVERSAL_MIN}m (anti oscillation)"
    if a == "down" and r.get("co2") and r["co2"] > CO2_DOWN_BLOCK:
        return None, f"p{p} down blocked: CO2 {r['co2']:.0f} needs air exchange"
    # also keep the original temp-band guards
    if a == "up" and over_venting_now(r) and p == 2:
        return None, "p2 up blocked: night over-venting (heater high, temp under 70F)"
    if a == "up" and r["t"] < r["tgt"][0] and not rh_must_vent(r):
        return None, f"p{p} up blocked: temp below band"
    if a == "down" and r["t"] > r["tgt"][1]:
        return None, f"p{p} down blocked: temp above band"
    nv = cur["on_power"] + (c["step"] if a == "up" else -c["step"])
    lo, hi = c["min"], c["max"]
    if cur.get("lever") == "auto_low":
        lo, hi = max(lo, 1), min(hi, int(cur.get("auto_hi") or hi))
    if not (lo <= nv <= hi):
        return None, f"p{p} {a} blocked: {nv:g} outside [{lo},{hi}]" + (" (Auto low level)" if cur.get("lever") == "auto_low" else "")
    return nv, ""


def apply_change(port, new_value):
    assert port in CONTROL and port not in FORBIDDEN_PORTS
    if port in AUTO_CTL:   # controller Auto: write only the Auto LOW level (never mode or triggers)
        if not AUTO_LOW_WRITES:
            raise RuntimeError(f"p{port} is on controller Auto; loop writes disabled")
        lv = int(new_value)
        if not (1 <= lv <= AUTO_CTL[port]["hi"]):
            raise RuntimeError(f"p{port} Auto low level {lv} outside 1..{AUTO_CTL[port]['hi']}")
        res = acloud("set-low", port, lv)
        if not res.get("ok"):
            raise RuntimeError(f"p{port} Auto low level write failed: {res.get('error') or res.get('note')}")
        return
    ha_post("/api/services/number/set_value", {"entity_id": CONTROL[port]["entity"], "value": new_value})


FAN = {2: "inline fan (port 2)", 5: "canopy fan (port 5)"}


def summarize(r):
    return (f"{r['t']:.1f}F, RH {r['rh']:.0f}, VPD {r['vpd']}, lights {'on' if r['lights_on'] else 'off'}"
            if r["t"] is not None and r["rh"] is not None else "probe unavailable")


def post_pending(st, r, changes, reason, source):
    """Make `changes` ({port: (action, from, to)}) the single pending suggestion and push it."""
    pid = uuid.uuid4().hex[:8]
    now = r["now"]
    st["pending"] = {"id": pid, "created": now.isoformat(), "source": source, "reason": reason,
                     "changes": {str(p): {"action": a, "from": f, "to": t} for p, (a, f, t) in changes.items()}}
    # a newly posted suggestion is not expired
    exp = set(st.get("expired_ids") or [])
    exp.discard(pid)
    st["expired_ids"] = list(exp)
    save_state(st)
    what = "; ".join(f"{FAN[p]} {a} {f:g} to {t:g}" for p, (a, f, t) in changes.items())
    msg = f"{summarize(r)}. Suggest: {what}. {reason}"
    notify("Tent AI suggestion", msg, {
        "tag": "tentai", "importance": "high", "timeout": PENDING_MIN * 60,
        "actions": [{"action": f"TENTAI_APPROVE_{pid}", "title": "Approve"},
                    {"action": f"TENTAI_IGNORE_{pid}", "title": "Ignore"},
                    {"action": f"TENTAI_REPLY_{pid}", "title": "Reply", "behavior": "textInput"}]})
    live(f"PUSH suggestion {pid}: {what}. {reason}")
    return pid


def expire_pending(st, now):
    p = st.get("pending")
    if p and now - datetime.fromisoformat(p["created"]) >= timedelta(minutes=PENDING_MIN):
        st.pop("pending")
        st["snooze_until"] = (now + timedelta(minutes=PENDING_MIN)).isoformat()
        st["expired_ids"] = list(set(st.get("expired_ids") or []) | {p["id"]})
        save_state(st)
        try:
            clear_notification("tentai")
        except Exception:
            pass
        log_decision(ts_local=now.isoformat(timespec="seconds"), mode=MODE, limit_notes=f"pending {p['id']} expired", applied="no")
        live(f"EXPIRED suggestion {p['id']} after {PENDING_MIN} min (Approve would be rejected)")
        return True
    return False


def chat_raw(system, user, num_predict, think=None):
    """Call Ollama. Returns (parsed_json or None, thinking_text, error_or_none). Never prints the token."""
    use_think = THINK if think is None else think
    body = {"model": MODEL, "stream": False, "think": bool(use_think), "format": "json",
            "options": {"temperature": 0.1, "num_predict": num_predict},
            "messages": [{"role": "system", "content": ("" if use_think else "/no_think\n") + system},
                         {"role": "user", "content": ("" if use_think else "/no_think\n") + user}]}
    req = urllib.request.Request(OLLAMA + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = datetime.now()
    out = json.load(urllib.request.urlopen(req, timeout=180))
    dt = (datetime.now() - t0).total_seconds()
    msg = out.get("message") or {}
    thinking = (msg.get("thinking") or "").strip()
    txt = (msg.get("content") or "").strip()
    try:
        data = json.loads(txt)
    except Exception:
        data = None
    return data, thinking, dt


def maybe_log_thinking(thinking, dt):
    global THINK
    if thinking:
        live("AI thinking: " + " ".join(thinking.split())[:600])
    if dt is not None and dt > THINK_BUDGET_SEC and THINK:
        THINK = False
        live(f"AI thinking took {dt:.1f}s, turning think off for later cycles")


def chat_json(system, user, num_predict):
    data, thinking, dt = chat_raw(system, user, num_predict)
    maybe_log_thinking(thinking, dt)
    if data is None:
        raise ValueError("model returned non-JSON")
    return data


def ask_reason(ctx, decision):
    """Model only writes the reason; the action is already decided by rules."""
    sys_prompt = (
        "You explain a grow tent fan decision already made by safety rules. "
        "Reply with JSON only: {\"reason\":\"one short sentence\"}. "
        "Do not propose a different action. The decision is fixed: "
        f"port2 (inline exhaust)={decision['port2']}, port5 (canopy)={decision['port5']}. "
        "Explain why that decision fits the readings and targets.")
    try:
        d = chat_json(sys_prompt, json.dumps(ctx), 160)
        return str(d.get("reason", "")).strip()[:300] or decision.get("rule", "rule decision")
    except Exception as e:
        return f"{decision.get('rule', 'rule decision')} (model {type(e).__name__})"


# ======================= dynamic controller =======================
import urllib.parse
from datetime import timezone

HEATER_STATE = f"binary_sensor.{P}port_3_state"      # READ ONLY, never written
HEATER_POWER = f"sensor.{P}port_3_current_power"     # READ ONLY
SERIES = {"temp": f"sensor.{P}probe_sensor_probe_temperature", "rh": f"sensor.{P}probe_sensor_probe_humidity",
          "vpd": f"sensor.{P}probe_sensor_probe_vpd"}


def fetch_series(now, minutes=None):
    if minutes is None:
        minutes = TREND_WINDOW_MIN + 15
    """Probe history for the last `minutes`: {key: [(datetime, float)]}."""
    start = (now - timedelta(minutes=minutes)).astimezone(timezone.utc)
    q = urllib.parse.urlencode({"filter_entity_id": ",".join(SERIES.values()),
                                "end_time": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                                "minimal_response": "1", "no_attributes": "1"})
    path = "/api/history/period/" + urllib.parse.quote(start.strftime("%Y-%m-%dT%H:%M:%S+00:00")) + "?" + q
    out = {}
    for ser in ha_get(path):
        if not ser:
            continue
        eid = ser[0].get("entity_id")
        key = next((k for k, v in SERIES.items() if v == eid), None)
        if not key:
            continue
        pts = []
        for row in ser:
            v = num(row.get("state"))
            ts = row.get("last_changed") or row.get("last_updated")
            if v is not None and ts:
                pts.append((datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(TZ), v))
        out[key] = pts
    return out


def slope15(pts, now, window=None):
    if window is None:
        window = TREND_WINDOW_MIN
    """Least squares change per 15 min over the last `window` minutes (1 min resample, last value held)."""
    if not pts:
        return None
    t0 = now - timedelta(minutes=window)
    inwin = [p for p in pts if p[0] >= t0]
    if len(inwin) < 3:
        return None
    prior = [p for p in pts if p[0] < t0]
    cur = prior[-1][1] if prior else inwin[0][1]
    xs, ys, j = [], [], 0
    for m in range(window + 1):
        t = t0 + timedelta(minutes=m)
        while j < len(inwin) and inwin[j][0] <= t:
            cur = inwin[j][1]; j += 1
        xs.append(m); ys.append(cur)
    n = len(xs); mx = sum(xs) / n; my = sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    return 0.0 if den == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * 15


# 2026-12-08 tune: when RH and VPD are both low (cool nights), VPD low comes from temperature, not
# moisture. VPD ~ SVP*(1-RH), so VPD at the RH band low is vpd*(100-rh_lo)/(100-rh). If even that is
# under the VPD band low, no exhaust level can put both in band; more exhaust only dries the tent
# further. In that case VPD-low does not vote up, so RH low steps exhaust down.
def vpd_low_unreachable(r):
    s = r.get("status") or {}
    rh, vpd = r.get("rh"), r.get("vpd")
    if s.get("vpd") != "low" or s.get("rh") != "low" or rh is None or vpd is None or rh >= 100:
        return False
    rh_lo, vpd_lo = TARGETS["rh"][0], TARGETS["vpd"][0]
    return vpd * (100 - rh_lo) / (100 - rh) < vpd_lo


def pressures(r, tr):
    """Weighted need for more (up) or less (down) exhaust from flags, ignoring metrics that are about to recover."""
    s = r["status"]
    band = {"temp": r["tgt"], "rh": TARGETS["rh"], "vpd": TARGETS["vpd"]}
    val = {"temp": r["t"], "rh": r["rh"], "vpd": r["vpd"]}
    w = {"temp": 4, "rh": 2, "vpd": 1}
    dirs = {("temp", "high"): "up", ("rh", "high"): "up", ("vpd", "low"): "up",
            ("temp", "low"): "down", ("rh", "low"): "down", ("vpd", "high"): "down"}
    up = dn = 0
    ups, dns, notes = [], [], []
    for k in ("temp", "rh", "vpd"):
        flag = s.get(k)
        if flag in (None, "ok"):
            continue
        if k == "vpd" and flag == "high" and temp_first(r):
            notes.append("vpd high is heat-driven (late flower, temp high, lights on): not voting down")
            continue
        if k == "vpd" and flag == "low" and vpd_low_unreachable(r):
            notes.append("vpd low but unreachable inside the RH band at this temp (RH also low): RH wins, not voting up")
            continue
        sl = tr.get(k)
        if sl is not None and val[k] is not None:
            pred = val[k] + sl * (TREND_AHEAD_MIN / 15)
            lo, hi = band[k]
            if (flag == "low" and pred >= lo) or (flag == "high" and pred <= hi):
                notes.append(f"{k} {flag} but trending back into band (pred {pred:.2f} in {TREND_AHEAD_MIN}m), waiting")
                continue
        if dirs[(k, flag)] == "up":
            up += w[k]; ups.append(f"{k} {flag}")
        else:
            dn += w[k]; dns.append(f"{k} {flag}")
    return up, dn, ups, dns, notes


def diagnose(r, tr, heater):
    t, s = r["status"].get("temp"), r["status"]
    p2 = r["ctl"][2]
    hot_on = heater.get("on")
    hp = heater.get("power")
    heat = "heater ON" + (f" at power {hp:g}" if hp is not None else "") if hot_on else "heater idle"
    if s.get("temp") == "low":
        if hot_on and p2["on_power"] is not None and p2["on_power"] >= SAFE_DEFAULT[2]:
            return f"temp low while {heat} and exhaust at {p2['on_power']:g}: over-venting, the heater cannot keep up. Step exhaust down."
        if s.get("rh") == "low":
            return f"temp and RH both low ({heat}): too much air exchange. Step exhaust down."
        return f"temp low ({heat}): reduce heat loss from exhaust."
    if s.get("temp") == "high":
        return f"temp high ({heat}): more exhaust needed."
    if s.get("rh") == "high":
        return f"RH high with temp {s.get('temp')}: moisture building, more exhaust needed."
    if s.get("rh") == "low":
        return f"RH low with temp {s.get('temp')}: exhaust is drying the tent, step it down."
    if s.get("vpd") == "high":
        return "VPD high: air too dry, step exhaust down."
    if s.get("vpd") == "low":
        return "VPD low: air too humid, more exhaust."
    return "all readings in band, no action needed."


def over_venting_now(r):
    """Night, heater high, temp under 70F. Heater is read-only; never written."""
    return stages.over_venting(r.get("lights_on"), r.get("t"), r.get("heater"))



def apply_mpc_plan(r, tr, st, plan):
    """Shadow or live response-model overlay. Safety-forced actions always win."""
    try:
        import response_model as RM
    except Exception:
        return plan
    mode = RM.mode_for("4x4", load_ai_config())
    if mode == "off":
        return plan
    a2, why2 = plan[2]
    legal = [("hold", 0, 0)]
    forced = RM.safety_forced(why2)
    if not forced:
        for a, de in (("up", 1), ("down", -1)):
            nv, note = check_limit(2, a, r, st)
            if nv is not None:
                legal.append((a, de, 0))
            elif note and "outside" in (note or ""):
                nv5, note5 = check_limit(5, a, r, st)
                if nv5 is not None:
                    legal.append((a + "_p5", 0, de))
    targets = {"temp": r.get("tgt"), "rh": TARGETS["rh"], "vpd": TARGETS.get("vpd")}
    heater = (r.get("heater") or {})
    heater_high = bool((heater.get("power") or 0) >= 6 or heater.get("on"))
    action, info = RM.advise(
        "4x4", mode, r.get("period"), r.get("t"), r.get("rh"), r.get("vpd"),
        a2, why2, legal, targets, RM.drift_from_trends(tr), heater_high,
        ts=(r.get("now").isoformat(timespec="seconds") if r.get("now") else None),
        # controller built-in sensor = room air OUTSIDE the tent; shadow-model feature only, never a steering input
        room={"temp_f": r.get("ct"), "rh": r.get("crh")},
    )
    r["mpc"] = info
    if action and mode == "live" and not info.get("forced"):
        if info.get("d_can") and not info.get("d_exh"):
            plan[5] = (action.replace("_p5", ""), info.get("why") or "mpc canopy")
            plan[2] = ("hold", "exhaust at bound; mpc stepped canopy")
        else:
            plan[2] = (action, info.get("why") or "mpc")
    return plan


ROOM_SENSORS = (("room_temp", "ct", "4x4 room temperature (outside tent)", "\u00b0F", "temperature"),
                ("room_rh", "crh", "4x4 room humidity (outside tent)", "%", "humidity"),
                ("room_vpd", "cvpd", "4x4 room VPD (outside tent)", "kPa", None))


def publish_room_sensors(r):
    """Mirror the controller built-in sensor (room air OUTSIDE the tent) as read-only HA sensors.
    Information only: these are never read back as steering inputs. Never raises."""
    if DRYRUN:
        return
    for key, field, name, unit, dclass in ROOM_SENSORS:
        v = r.get(field)
        if v is None:
            continue
        attrs = {"friendly_name": name, "unit_of_measurement": unit, "state_class": "measurement",
                 "source": "AC Infinity controller built-in sensor (outside the tent)"}
        if dclass:
            attrs["device_class"] = dclass
        try:
            ha_post(f"/api/states/sensor.tent_4x4_{key}", {"state": round(v, 2), "attributes": attrs})
        except Exception as e:
            live(f"ROOM  publish {key} failed ({type(e).__name__})")
            return


def refresh_stage_state():
    try:
        import stage_io
        if DRYRUN:
            stage_io.tick("4x4", load_ai_config(), ha_post=None, notify=None)
        else:
            stage_io.tick("4x4", load_ai_config(), ha_post=ha_post, notify=notify)
    except Exception as e:
        live(f"STAGE  update failed ({type(e).__name__})")

def decide(r, tr, st):
    """Deterministic controller. Returns {port: (action, why)} for ports 2 and 5."""
    up, dn, ups, dns, notes = pressures(r, tr)
    if r["t"] is None or r["rh"] is None:
        return {2: ("hold", "probe unavailable")}, notes
    action, why = "hold", "in band" if not (ups or dns) else "no clear direction"
    if up > dn + 1:
        action, why = "up", "need more exhaust: " + ", ".join(ups)
    elif dn > up + 1:
        action, why = "down", "need less exhaust: " + ", ".join(dns)
    elif ups and dns:
        why = f"conflict ({', '.join(ups)} vs {', '.join(dns)}), holding"
    if rh_must_vent(r):
        p2 = (r.get("ctl") or {}).get(2, {}).get("on_power")
        if not (over_venting_now(r) and stages.exhaust_is_high(p2)):
            action, why = "up", f"RH {r['rh']:.0f} is over cap {DOWN_RH_CAP:g}, venting"
    # Night over-venting: heater high and temp under 70F. Never raise exhaust.
    # If exhaust is already high (>=6), step it down. Port 3 (heater) is never written.
    if over_venting_now(r):
        p2 = (r.get("ctl") or {}).get(2, {}).get("on_power")
        if stages.exhaust_is_high(p2):
            action, why = "down", "night over-venting: heater high and temp under 70F, step exhaust down"
        elif action == "up" and not rh_must_vent(r):
            action, why = "hold", "night over-venting: heater high and temp under 70F, not raising exhaust"
    if action != "hold":
        sa, note = sanitize_action(action, r)
        if sa == "hold":
            # Forced over-venting downs should still go through why_down / check_limit,
            # but do not let sanitize drop a safety down unless why_down hard-blocks.
            if why.startswith("night over-venting") and action == "down":
                pass
            else:
                action, why = "hold", note
    if notes and action == "hold" and not ups and not dns:
        why = "; ".join(notes)
    return {2: (action, why), 5: ("hold", "canopy follows only when exhaust is at its bound")}, notes


def record_change(st, p, a, frm, to, now, by):
    st[f"last_change_p{p}"] = now.isoformat()
    hist = [h for h in st.get("hist", []) if now - datetime.fromisoformat(h["ts"]) < timedelta(hours=24)]
    hist.append({"ts": now.isoformat(), "port": p, "dir": a, "from": frm, "to": to, "by": by})
    st["hist"] = hist


def ask_reason(ctx, decision):
    """The model only explains. The action is already decided and bounded by deterministic rules."""
    sys_prompt = (
        "You explain a grow tent fan decision that was already made by safety rules. You cannot change it. "
        'Reply with JSON only: {"reason":"one or two plain sentences","watch":"one thing to watch next, or none"}. '
        f"Decision: port2 inline exhaust={decision['port2']}, port5 canopy={decision['port5']}. "
        f"Diagnosis: {decision['diagnosis']} "
        "Mention the trend and, if relevant, the heater and exhaust interaction.")
    try:
        import corrections as _C; sys_prompt, ctx = _C.advise(sys_prompt, ctx, "4x4")
        d = chat_json(sys_prompt, json.dumps(ctx), 700 if THINK else 200)
        r_ = str(d.get("reason", "")).strip()[:300]
        w_ = str(d.get("watch", "")).strip()[:120]
        return (r_ + (f" Watch: {w_}" if w_ and w_.lower() != "none" else "")) or decision["diagnosis"]
    except Exception:
        return decision["diagnosis"]


def push_info(st, now, title, msg, data, kind="change"):
    """Throttled informational push (max MAX_PUSH_PER_HOUR per hour)."""
    pushes = [x for x in st.get("pushes", []) if now - datetime.fromisoformat(x) < timedelta(hours=1)]
    if len(pushes) >= MAX_PUSH_PER_HOUR:
        live(f"PUSH skipped (throttle {MAX_PUSH_PER_HOUR}/h): {msg}")
        st["pushes"] = pushes
        return False
    try:
        notify(title, msg, data)
        pushes.append(now.isoformat()); st["pushes"] = pushes
        live(f"PUSH {kind}: {msg}")
        return True
    except Exception as e:
        live(f"PUSH FAILED {type(e).__name__}")
        return False


def auto_apply(st, r, p, a, nv, why, now, by="auto"):
    frm = r["ctl"][p]["on_power"]
    apply_change(p, nv)
    record_change(st, p, a, frm, nv, now, by)
    pid = uuid.uuid4().hex[:8]
    st["last_auto"] = {"id": pid, "port": p, "from": frm, "to": nv, "ts": now.isoformat()}
    save_state(st)
    live(f"ACTION  APPLIED p{p} {a} {frm:g} -> {nv:g}  ({why})")
    return pid, frm


def verify_value(p, expect):
    import time
    time.sleep(3)
    try:
        if p in AUTO_CTL:
            g2 = acloud("get", p)
            v = num((g2.get("settings") or {}).get("offSpead")) if g2.get("ok") else None
        else:
            v = num(ha_get("/api/states/" + CONTROL[p]["entity"])["state"])
    except Exception:
        return "verify failed"
    ok = v is not None and abs(v - expect) < 0.01
    live(f"VERIFY  p{p} on_power now {v} ({'ok' if ok else 'MISMATCH expected %g' % expect})")
    return "ok" if ok else "mismatch"


def watchdog(st, r, now, can_apply):
    """Last line of defense: below 70F at night or above 82F anywhere. Only moves a fan toward its safe default
    when that is the safe direction (never adds venting when cold, never removes it when hot). Urgent push."""
    t = r["t"]
    if t is None:
        return False
    cold = (not r["lights_on"]) and t < WATCH_COLD
    hot = t > WATCH_HOT
    if not (cold or hot):
        return False
    moves = []
    targets = SAFE_DEFAULT if cold else {p: min(CONTROL[p]["max"], WATCH_HOT_TARGET.get(p, d)) for p, d in SAFE_DEFAULT.items()}
    targets = {p: (min(d, int(r["ctl"][p].get("auto_hi") or d)) if r["ctl"][p].get("lever") == "auto_low" else d) for p, d in targets.items()}
    for p, dflt in targets.items():
        cur = r["ctl"][p]["on_power"]
        if cur is None or cur == dflt or r["ctl"][p]["mode"] in (None, "unavailable", "unknown", "Off") \
                or (r["ctl"][p].get("lever") == "auto_low" and not AUTO_LOW_WRITES):
            continue
        if (cold and cur > dflt) or (hot and cur < dflt):
            if hot and p == 2:
                # 2026-12-07 alerts fix: a 0/1 -> 8 jump at lights-on dried the 4x4 (RH 64 -> 47 on Dec 6 and Dec 7).
                # Step exhaust up by at most WATCH_HOT_STEP per cycle, never past WATCH_HOT_MAX unless temp is extreme.
                cap = CONTROL[p]["max"] if t >= WATCH_HOT_EXTREME else min(dflt, WATCH_HOT_MAX)
                d = min(cur + WATCH_HOT_STEP, cap)
                if d <= cur:
                    continue
                moves.append((p, cur, d))
                continue
            moves.append((p, cur, dflt))
    what = "below 70F at night" if cold else "above 82F"
    live(f"WATCHDOG  temp {t:.1f}F {what}. moves toward safe defaults: {moves or 'none needed'}")
    last = st.get("watchdog_push")
    if DRYRUN:
        return False
    if not last or now - datetime.fromisoformat(last) > timedelta(minutes=60):
        try:
            txt = ("Setting " + ", ".join(f"{FAN[p]} {c:g} to {d:g}" for p, c, d in moves)) if moves and can_apply else "Watching, no safe fan move available."
            notify("Tent AI URGENT", f"Tent temp {t:.1f}F is {what}. {txt}",
                   {"tag": "tentai_alert", "importance": "high", "priority": "high", "ttl": 0},
                   urgent=True)
            st["watchdog_push"] = now.isoformat()
        except Exception:
            live("WATCHDOG push failed")
    if can_apply:
        for p, cur, d in moves:
            apply_change(p, d)
            record_change(st, p, "down" if cold else "up", cur, d, now, "watchdog")
            live(f"WATCHDOG APPLIED  p{p} {cur:g} -> {d:g}")
            log_decision(ts_local=now.isoformat(timespec="seconds"), mode="watchdog", period=r["period"], temp_f=t,
                         rh=r["rh"], vpd=r["vpd"], p2_on_power=r["ctl"][2]["on_power"], p5_on_power=r["ctl"][5]["on_power"],
                         reason=f"watchdog {what}", limit_notes=f"p{p} {cur:g}->{d:g}", applied="yes", approved_by="watchdog")
        save_state(st)
    return bool(moves) and can_apply



def apply_dehum_trigger(value):
    """The ONLY write allowed on port 4: the humidity-high trigger number, as a whole percent in the safe clamp."""
    v = int(value)
    assert DEHUM.ABS_MIN <= v <= DEHUM.ABS_MAX, f"dehum trigger {v} outside {DEHUM.ABS_MIN}-{DEHUM.ABS_MAX}"
    ha_post("/api/services/number/set_value", {"entity_id": DEHUM_TRIGGER, "value": v})


def apply_heater_target(value, nd=None):
    """The ONLY write allowed on port 3 (heater): its Target-mode temperature, whole F inside [heater_min_f, heater_max_f].
    Never its mode, power, triggers or switches."""
    nd = nd or DEHUM.nd_cfg({})
    v = int(round(float(value)))
    assert float(nd["heater_min_f"]) <= v <= float(nd["heater_max_f"]), f"heater target {v} outside safe range"
    ha_post("/api/services/number/set_value", {"entity_id": HEATER_TARGET, "value": v})


HEATER_WRITE_GAP_MIN = 30


def control_heater_backup(st, states, r, now, can_apply, paused):
    """Night-dehumidifier-as-heat follow-up: once the stage is flower_5_7 or later (and the rule is enabled), lower the
    heater's Target to nd.heater_target_f (68F) so it is backup only. Only ever lowers a higher target; restores the
    previous target when the rule is disabled or the stage leaves the set (only if the value is still the one we wrote).
    Also logs when the tent is below the cold backup floor with the heater idle. Returns a short note or ''."""
    cfg = load_ai_config()
    nd = DEHUM.nd_cfg(cfg)
    stage_now = r.get("stage") or STAGE
    active = DEHUM.nd_stage_ok(stage_now, nd)
    nds = st.get("night_dehu") or {}
    g = lambda e: (states.get(e) or {}).get("state")
    cur = num(g(HEATER_TARGET))
    notes = []
    night_band = TARGETS["night"]["temp"]
    if active and not r.get("lights_on", True) and r.get("t") is not None:
        floor_ = DEHUM.backup_cold_floor(nd, night_band)
        if r["t"] < floor_ and not (r.get("heater") or {}).get("on"):
            live(f"NIGHT HEAT  tent {r['t']:.1f}F is below the backup floor {floor_:g}F and the heater is idle: check port 3")
            notes.append(f"cold {r['t']:.1f}F<{floor_:g} heater idle")
    if cur is None:
        return "; ".join(notes + ["heater target unavailable"])
    ok_mode = g(HEATER_MODE_ENT["mode"]) == "Auto" and g(HEATER_MODE_ENT["auto_mode"]) == "Target" \
        and g(HEATER_MODE_ENT["target_on"]) == "on"
    want, why = None, ""
    if active:
        tgt = float(nd["heater_target_f"])
        if cur > tgt:
            want, why = tgt, f"night-dehu backup role: heater target {cur:g}->{tgt:g}F"
    elif nds.get("prev") is not None:
        if cur == nds.get("wrote"):
            want, why = nds["prev"], f"night-dehu rule off: restore heater target {cur:g}->{nds['prev']:g}F"
        else:
            st.pop("night_dehu", None)
            notes.append("heater target changed by hand, forgetting restore value")
    if want is None:
        return "; ".join(notes)
    if not ok_mode:
        return "; ".join(notes + ["heater not in Auto/Target mode: not touching it"])
    last = nds.get("ts")
    if last and now - datetime.fromisoformat(last) < timedelta(minutes=HEATER_WRITE_GAP_MIN):
        return "; ".join(notes + [f"heater write waits {HEATER_WRITE_GAP_MIN}m"])
    if paused or DRYRUN or not can_apply:
        live(f"NIGHT HEAT  would write: {why} (not applying)")
        return "; ".join(notes + [f"would: {why}"])
    try:
        apply_heater_target(want, nd)
    except Exception as e:
        return "; ".join(notes + [f"heater write failed {type(e).__name__}"])
    if active:
        nds = {"prev": nds.get("prev") if nds.get("prev") is not None else cur, "wrote": want, "ts": now.isoformat()}
        st["night_dehu"] = nds
    else:
        st.pop("night_dehu", None)
    import time as _t
    _t.sleep(3)
    try:
        got = num(ha_get("/api/states/" + HEATER_TARGET)["state"])
    except Exception:
        got = None
    ok = got is not None and abs(got - want) < 0.01
    live(f"NIGHT HEAT  {why} ({'verified' if ok else 'VERIFY FAILED, got %s' % got})")
    return "; ".join(notes + [why + (" verified" if ok else " UNVERIFIED")])


def mite_exhaust_cap(r):
    """Mite override, lights on: (cap level, info) while RH is below the override RH low (unless T >= safety temp); else (None, why)."""
    cap = (OVERRIDE or {}).get("exhaust_cap_low_rh")
    if not cap or not r.get("lights_on") or r.get("rh") is None:
        return None, ""
    lo = float(cap.get("rh_below", (OVERRIDE.get("rh") or [55])[0]))
    if r["rh"] >= lo:
        return None, ""
    if r.get("t") is not None and r["t"] >= float(cap.get("safety_temp_f", 80.0)):
        return None, f"temp {r['t']:.1f}F >= safety {float(cap.get('safety_temp_f', 80)):g}F"
    return float(cap.get("level", 4)), f"RH {r['rh']:.0f} < {lo:g} with lights on (mite override): exhaust capped at {float(cap.get('level', 4)):g}"


def cur_p2_level(r):
    v = ((r.get("ctl") or {}).get(2) or {}).get("on_power")
    return float(v) if v is not None else 0.0


def control_canopy_min(st, r, now, can_apply, paused):
    """Mite treatment: keep the canopy fan (port 5) at or above override.canopy_min, one step per 10 min. Never lowers it."""
    cm = (OVERRIDE or {}).get("canopy_min")
    if cm is None:
        return ""
    if MANUAL and MANUAL.get("mode") == "release":   # 2026-12-09 release mode owns the canopy fan until it ends
        return ""
    c5 = (r.get("ctl") or {}).get(5) or {}
    cur = c5.get("on_power")
    if cur is None or c5.get("mode") != "On" or cur >= float(cm):
        return ""
    last = st.get("mite_canopy_ts")
    if last and now - datetime.fromisoformat(last) < timedelta(minutes=10):
        return "canopy raise waits 10m"
    nv = min(cur + CONTROL[5]["step"], float(cm), CONTROL[5]["max"])
    if paused or DRYRUN or not can_apply:
        return f"would raise canopy p5 {cur:g}->{nv:g} (not applying)"
    apply_change(5, nv)
    record_change(st, 5, "up", cur, nv, now, "mite_canopy")
    st["mite_canopy_ts"] = now.isoformat()
    verify_value(5, nv)
    live(f"MITE  canopy fan p5 {cur:g} -> {nv:g} (treatment override, min {float(cm):g})")
    return f"p5 {cur:g}->{nv:g} mite canopy min {float(cm):g}"


LIGHT_PORT = 1
LIGHT_POWER = f"sensor.{P}port_1_current_power"


def apply_light_level(level, floor=5):
    """The ONLY write allowed on port 1 (light): the Schedule ON level via the cloud helper, floor..10 of 10 (floor 5 for mite dimming;
    work mode passes its own lower floor, never under 1). Never mode/times, so it cannot turn the light on in the dark."""
    lv = int(level)
    floor = max(1, min(int(floor), 5))
    assert floor <= lv <= 10, f"light level {lv} outside {floor}..10"
    res = acloud("set-light", lv, floor) if floor < 5 else acloud("set-light", lv)
    if not res.get("ok"):
        raise RuntimeError(f"light level write failed: {res.get('error') or res.get('note')}")
    return res


def _mite_light_restore(st, ml, can_write, why, now):
    """Put a light that dimming lowered back to its full (baseline) level, unless it was changed by hand since. Returns a note."""
    if not (ml.get("cur") is not None and ml.get("baseline") is not None and ml["cur"] != ml["baseline"]):
        st.pop("mite_light", None)
        return ""
    if not can_write:
        return "mite light restore pending (not applying)"
    g = acloud("get", LIGHT_PORT)
    cloud = ((g.get("settings") or {}).get("onSpead")) if g.get("ok") else None
    if cloud is None:
        return "mite light restore: cloud read failed, retry next cycle"
    if int(cloud) == int(ml["cur"]):
        try:
            res = apply_light_level(int(ml["baseline"]))
        except Exception as e:
            # 2026-12-08 dimfix: a failed restore is recorded once; retried at most every 60 min (no retry spam)
            ml["restore_fail"] = int(ml.get("restore_fail", 0)) + 1
            ml["restore_fail_ts"] = now.isoformat()
            st["mite_light"] = ml
            live(f"MITE  light restore to {ml['baseline']} failed ({str(e)[:90]}): will retry in 60 min")
            return "mite light restore failed (retry in 60 min)"
        live(f"MITE  light port 1 level {res.get('before')} -> {ml['baseline']} of 10: {why} ({res.get('note')})")
        st.pop("mite_light", None)
        return f"light {res.get('before')}->{ml['baseline']} {why}"
    live("MITE  light level was changed by hand since; leaving it, forgetting restore value")
    st.pop("mite_light", None)
    return ""


def control_mite_lights(st, states, r, now, can_apply, paused):
    """Mite treatment (Owner, 2026-12-08): dim the 4x4 light gradually when day temp stays above override.lights.hot_above_f with
    exhaust already high; never below min_fraction (80%) of the starting level; step back up with margin; restore the full level
    at lights-off and automatically when the override expires or is disabled. Returns a short note or ''."""
    lcfg = (OVERRIDE or {}).get("lights") or {}
    active = bool(OVERRIDE) and bool(lcfg.get("enabled"))
    ml = dict(st.get("mite_light") or {})
    if not active and not ml:
        return ""
    can_write = can_apply and not paused and not DRYRUN
    iso = lambda d: d.isoformat()
    gap = timedelta(minutes=max(COOLDOWN_MIN, 1))
    last = datetime.fromisoformat(ml["ts"]) if ml.get("ts") else None
    in_gap = bool(last and now - last < gap)
    pwr = num((states.get(LIGHT_POWER) or {}).get("state"))

    def write(level, why):
        if not can_write:
            live(f"MITE  light would go {ml.get('cur', '?')} -> {level}: {why} (not applying)")
            return f"would: light {level} ({why})"
        try:
            res = apply_light_level(level)
        except Exception as e:   # 2026-12-08 18:44: a failed/mismatched write is recorded once and dimming is disabled (no retry spam)
            ml["write_fail"] = int(ml.get("write_fail", 0)) + 1
            ml["disabled"] = True
            ml["disabled_reason"] = f"light write failed ({str(e)[:90]})"
            st["mite_light"] = ml
            live(f"MITE  light write to {level} failed ({str(e)[:90]}): dimming DISABLED until fixed; light stays as is")
            return "mite light write failed: dimming disabled"
        ml["cur"], ml["ts"] = level, iso(now)
        if ml.get("baseline") is None:
            ml["baseline"] = res.get("before")
        st["mite_light"] = ml
        live(f"MITE  light port 1 level {res.get('before')} -> {level} of 10: {why} ({res.get('note')})")
        return f"light {res.get('before')}->{level} {why}"

    # --- restore path: override over / lights disabled
    if not active:
        if ml.get("restore_fail_ts") and now - datetime.fromisoformat(ml["restore_fail_ts"]) < timedelta(minutes=60):
            return "mite light restore failed earlier (retry in 60 min)"
        return _mite_light_restore(st, ml, can_write, "override over, back to full level", now)
    # --- verify the last write took effect on the device (sensor follows the schedule level while lights are on)
    if ml.get("cur") is not None and r.get("lights_on") and last and now - last >= timedelta(minutes=4) and pwr is not None \
            and not ml.get("disabled"):
        if abs(pwr - ml["cur"]) < 0.01:
            ml["verified"], ml["fail"] = True, 0
        else:
            ml["fail"] = int(ml.get("fail", 0)) + 1
            if ml["fail"] >= 2:
                ml["disabled"] = True
                live(f"MITE  light write not seen by the device (sensor {pwr:g}, wanted {ml['cur']}): dimming disabled until override ends")
        st["mite_light"] = ml
    if ml.get("disabled") or lcfg.get("write_disabled"):
        if not ml.get("disabled"):
            ml["disabled"] = True
            ml["disabled_reason"] = "lights.write_disabled in config"
        st["mite_light"] = ml
        # 2026-12-08 dimfix: even with dimming disabled, a light dimming had lowered goes back to full at lights-off
        if not r.get("lights_on") and ml.get("cur") is not None and ml.get("baseline") is not None and ml["cur"] != ml["baseline"]:
            if not (ml.get("restore_fail_ts") and now - datetime.fromisoformat(ml["restore_fail_ts"]) < timedelta(minutes=60)):
                rn = _mite_light_restore(st, ml, can_write, "lights off, back to full (dimming disabled)", now)
                if rn:
                    return f"mite dimming disabled; {rn}"
        return f"mite dimming disabled ({ml.get('disabled_reason', 'device did not follow')})"
    t = r.get("t")
    hot_f = float(lcfg.get("hot_above_f", (OVERRIDE.get("temp_day") or [0, 77])[1]))
    margin = float(lcfg.get("cool_margin_f", 2.0))
    p2 = ((r.get("ctl") or {}).get(2) or {}).get("on_power")
    hot = bool(r.get("lights_on")) and t is not None and t > hot_f and p2 is not None and p2 >= float(lcfg.get("exhaust_high_at", stages.EXHAUST_HIGH))
    if hot:
        ml.setdefault("hot_since", iso(now))
    else:
        ml.pop("hot_since", None)
    sustained = hot and now - datetime.fromisoformat(ml["hot_since"]) >= timedelta(minutes=float(lcfg.get("sustain_min", 10)))
    step = max(int(lcfg.get("step", 1)), 1)
    note = ""
    if sustained and not in_gap:
        if ml.get("baseline") is None:
            g = acloud("get", LIGHT_PORT)
            sset = g.get("settings") or {}
            if not g.get("ok") or sset.get("atType") != 7 or not sset.get("onSpead"):
                st["mite_light"] = ml
                return "mite light: cannot read port 1 schedule level, not dimming"
            ml["baseline"], ml["cur"] = int(sset["onSpead"]), int(sset["onSpead"])
        floor_ = int(-(-float(lcfg.get("min_fraction", 0.8)) * ml["baseline"] // 1))   # ceil
        nv = max(ml["cur"] - step, floor_)
        if nv < ml["cur"]:
            note = write(nv, f"temp {t:.1f}F over {hot_f:g}F with exhaust p2 {p2:g}; floor {floor_}/{ml['baseline']}")
    elif ml.get("cur") is not None and ml.get("baseline") is not None and ml["cur"] < ml["baseline"] and not in_gap \
            and (not r.get("lights_on") or (t is not None and t <= hot_f - margin)):
        nv = ml["baseline"] if not r.get("lights_on") else min(ml["cur"] + step, ml["baseline"])
        note = write(nv, "lights off, back to full" if not r.get("lights_on") else f"temp {t:.1f}F has {margin:g}F margin under {hot_f:g}F")
        if ml.get("cur") == ml.get("baseline"):
            st.pop("mite_light", None)
            return note
    if ml.get("baseline") is not None or ml.get("hot_since"):
        st["mite_light"] = ml
    return note


def log_dehum(**kw):
    new = not os.path.exists(DEHUM_DECISIONS)
    with open(DEHUM_DECISIONS, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(DEHUM_FIELDS)
        w.writerow([kw.get(k, "") for k in DEHUM_FIELDS])


def control_dehum(st, r, tr, now, can_apply, paused):
    """Hybrid port 4 control: steer only the controller's humidity-high trigger. Returns a short note for decisions.csv.
    Stale probe data never reaches here (main returns earlier); every hold leaves the controller Auto trigger running."""
    d = r.get("dehum")
    cfg = load_ai_config()
    rh_lo, rh_hi = TARGETS["rh"]
    lo, hi = DEHUM.trigger_range(rh_hi)
    row = dict(ts_local=now.isoformat(timespec="seconds"), mode=("dryrun" if DRYRUN else MODE), period=r.get("period"),
               stage=r.get("stage") or STAGE, temp_f=r.get("t"), rh=r.get("rh"), vpd=r.get("vpd"),
               rh_trend_15m="" if (tr or {}).get("rh") is None else round(tr["rh"], 2),
               p2_set=((r.get("ctl") or {}).get(2) or {}).get("on_power"), rh_high=rh_hi, range_lo=lo, range_hi=hi,
               p4_mode=(d or {}).get("mode"), p4_on=(d or {}).get("on"), p4_cur_power=(d or {}).get("cur"),
               trigger_before=(d or {}).get("trigger"), applied="no")

    def finish(action, why, limit="", target="", after=""):
        row.update(action=action, reason=why, limit_notes=limit, trigger_target=target,
                   trigger_after=after if after != "" else (d or {}).get("trigger"))
        try:
            log_dehum(**row)
        except Exception as e:
            live(f"DEHUM  log failed ({type(e).__name__})")
        live(f"DEHUM  {action}  {why}" + (f"  [{limit}]" if limit else ""))
        return f"p4 trigger {action}: {why}" + (f" [{limit}]" if limit else "")

    if not cfg.get("dehum_ai", True):
        return finish("hold", "dehum_ai off in tentai_config.json: controller Auto trigger only")
    if cfg.get("no_dehum", AI_CFG.get("no_dehum", False)):
        return finish("hold", "no_dehum set: dehumidifier out, not touching it")
    bad = DEHUM.hold_reason(d)
    if bad:
        return finish("hold", bad)
    if r.get("t") is None or r.get("rh") is None:
        return finish("hold", "probe unavailable")
    target, why = DEHUM.desired(r, tr, rh_hi, rh_lo, TARGETS["vpd"][0], TARGETS["vpd"][1], r.get("tgt"),
                                ((r.get("ctl") or {}).get(2) or {}).get("on_power"))
    cur = int(round(d["trigger"]))
    # 2026-12-08 night dehumidifier-as-heat (flower_5_7 and later, lights off): allow a lower trigger, floored at rh_floor+1
    nd = DEHUM.nd_cfg(cfg)
    # 2026-12-08 tune: the night floor never sits under the stage RH low (flower_5_7 52), so night heat cannot dry the tent out of band
    nd = dict(nd, rh_floor=max(float(nd.get("rh_floor", 45.0)), float(rh_lo)))
    if OVERRIDE and isinstance(OVERRIDE.get("dehum_trigger_range"), (list, tuple)) and len(OVERRIDE["dehum_trigger_range"]) == 2:
        # 2026-12-08 17:40 (dumb humidifier set to 55 in the 4x4): keep the trigger inside the override range (58-61), day or night
        tl, th = (int(round(float(x))) for x in OVERRIDE["dehum_trigger_range"])
        tl, th = max(DEHUM.ABS_MIN, tl), min(DEHUM.ABS_MAX, th)
        lo, hi = min(tl, th), th
        row["range_lo"], row["range_hi"] = lo, hi
    if OVERRIDE and OVERRIDE.get("night_dehu_rh_floor") is not None:   # mite treatment: night floor
        nd = dict(nd, rh_floor=max(float(nd["rh_floor"]), float(OVERRIDE["night_dehu_rh_floor"])))
    step = None
    stage_now = r.get("stage") or STAGE
    if DEHUM.nd_stage_ok(stage_now, nd):
        if not r.get("lights_on", True):
            lo = min(lo, DEHUM.nd_floor_trigger(nd))
            row["range_lo"] = lo
            heat_t, heat_why = DEHUM.night_heat_target(r, nd, TARGETS["night"]["temp"])
            if heat_t is not None:
                target, why, step = heat_t, [heat_why], int(nd.get("step", 2))
            else:
                why = list(why) + [f"night heat off: {heat_why}"]
    elif nd.get("enabled"):
        why = list(why) + [f"night heat inactive: stage {stage_now} is not in {','.join(nd.get('stages') or DEHUM.NIGHT_STAGES)}"]
    pin = MM.dehum_pin(MANUAL, now, cfg)   # 2026-12-09 spray / release mode: trigger pinned (58), bypassing the rate limits
    if pin is not None:
        target, why, step, lo, hi = pin, [f"{MM.LABEL[MANUAL['mode']]}: trigger pinned at {pin}"], None, pin, pin
        row["range_lo"], row["range_hi"] = lo, hi
    nv, direction, pnote = DEHUM.plan(cur, target, lo, hi, step)
    reason = f"trigger {cur} target {target} (range {lo}-{hi}): " + "; ".join(why)
    if nv is None:
        return finish("hold", reason, target=target)
    hist = [dict(ts=datetime.fromisoformat(h["ts"]), dir=h["dir"]) for h in st.get("dehum_hist", [])
            if now - datetime.fromisoformat(h["ts"]) < timedelta(hours=24)]
    pu = st.get("paused_until")
    lim = "" if pin is not None else DEHUM.check_limits(hist, direction, now, r.get("last_flip"),
                                                         datetime.fromisoformat(pu) if pu else None, cooldown=COOLDOWN_MIN)
    if paused and not lim and pin is None:
        lim = "AI paused"
    if lim:
        return finish("hold", reason, limit=lim, target=target)
    if DRYRUN or not can_apply:
        return finish(direction, reason + f"; would write {cur}->{nv}", limit=pnote or "not applying (suggest/standby)", target=target)
    try:
        apply_dehum_trigger(nv)
    except Exception as e:
        return finish("hold", reason, limit=f"write failed {type(e).__name__}", target=target)
    hl = [h for h in st.get("dehum_hist", []) if now - datetime.fromisoformat(h["ts"]) < timedelta(hours=24)]
    hl.append({"ts": now.isoformat(), "dir": direction, "from": cur, "to": nv})
    st["dehum_hist"] = hl
    import time as _t
    _t.sleep(3)
    try:
        got = num(ha_get("/api/states/" + DEHUM_TRIGGER)["state"])
    except Exception:
        got = None
    ok = got is not None and abs(got - nv) < 0.01
    row["applied"] = "yes" if ok else "unverified"
    return finish(direction, reason + f"; wrote {cur}->{nv} ({'verified' if ok else 'VERIFY FAILED, got %s' % got})",
                  limit=pnote, target=target, after=nv if ok else got)


# ---------------- 2026-12-09 manual tent modes (SPRAY / RELEASE / WORK), started only from the tent dash ----------------
MODE_LOG = os.path.join(DIR, "modes.log")
MANUAL = None   # the active manual mode dict (state.json['manual_mode'], phase active, not expired) for this cycle, else None


def mode_log(now, event, ms, detail=""):
    """One line in modes.log (press, expiry, cancel, restore, safety) plus live.log. No secrets."""
    ms = ms or {}
    line = f"{now.isoformat(timespec='seconds')},{event},{ms.get('mode', '')},{ms.get('id', '')},{str(detail).replace(',', ';')}"
    try:
        with open(MODE_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    live(f"MODE  {event} {ms.get('mode', '')} {detail}")


def mode_push(msg):
    try:
        notify("Tent mode", msg, {"tag": "tentai_mode"})
    except Exception as e:
        live(f"MODE  push failed {type(e).__name__}")


def read_light_level():
    """Port 1 Schedule ON level from the cloud (1..10), or None if unreadable or not in Schedule mode."""
    g = acloud("get", LIGHT_PORT)
    s_ = (g.get("settings") or {}) if g.get("ok") else {}
    if s_.get("atType") != 7 or not s_.get("onSpead"):
        return None
    return int(s_["onSpead"])


def mm_write(st, r, now, port, nv, why, tag, can_write):
    """One p2/p5 write for a manual mode: bypasses flip quiet, cooldown, hourly caps and over-venting blocks. Returns True if written."""
    c_ = (r.get("ctl") or {}).get(port) or {}
    cur = c_.get("on_power")
    lo, hi = CONTROL[port]["min"], CONTROL[port]["max"]
    nv = max(lo, min(hi, float(nv)))
    if cur is None or abs(cur - nv) < 0.01:
        return False
    if c_.get("mode") != "On":
        live(f"MODE  p{port} mode is {c_.get('mode')!r}, not On: not writing ({why})")
        return False
    if not can_write:
        live(f"MODE  would p{port} {cur:g} -> {nv:g} ({why}) (not applying)")
        return False
    apply_change(port, nv)
    record_change(st, port, "up" if nv > cur else "down", cur, nv, now, tag)
    verify_value(port, nv)
    c_["on_power"] = nv
    live(f"MODE  p{port} {cur:g} -> {nv:g} ({why})")
    return True


def manual_start(st, r, now, mode, can_write, req_id):
    """Start a mode: capture what must be restored, persist the state FIRST, then write. Returns (ok, message)."""
    cfg = load_ai_config()
    c = MM.cfg(cfg, mode)
    ctl = r.get("ctl") or {}
    saved = {"p2": (ctl.get(2) or {}).get("on_power"), "p5": (ctl.get(5) or {}).get("on_power"), "lights_on": r.get("lights_on")}
    if mode == "work":
        prior = read_light_level()
        if prior is None:
            return False, "work mode not started: cannot read the port 1 Schedule level (cloud), so I could not guarantee the restore"
        saved["light_level"] = prior
    ms = MM.new_state(mode, now, c, saved, req_id)
    st["manual_mode"] = ms
    save_state(st)
    mode_log(now, "start", ms, f"until {ms['expires'][11:16]} saved p2={saved['p2']} p5={saved['p5']}" + (f" light={saved.get('light_level')}" if mode == "work" else ""))
    try:
        log_decision(ts_local=now.isoformat(timespec="seconds"), mode="manual-mode", period=r.get("period"), temp_f=r.get("t"), rh=r.get("rh"),
                     vpd=r.get("vpd"), reason=f"{MM.LABEL[mode]} started from the dash for {c.get('minutes')} min", applied="yes", approved_by="dashboard")
    except Exception:
        pass
    if mode == "work":
        target = max(int(c.get("light_floor", 2)), min(10, int(c.get("light_level", 3))))
        prior = saved["light_level"]
        if target < prior:
            try:
                res = apply_light_level(target, int(c.get("light_floor", 2)))
                ms["light_applied"] = target
                mode_log(now, "light", ms, f"port 1 level {res.get('before')} -> {target} of 10 ({res.get('note')})")
            except Exception as e:
                ms["start_failed"] = str(e)[:90]
                mode_log(now, "start_failed", ms, f"light write failed ({str(e)[:90]}); rolling back")
                manual_end(st, r, now, "start failed", can_write)
                return False, "work mode not started: the light write failed (" + str(e)[:60] + ")"
        else:
            ms["light_applied"] = prior
    return True, f"{MM.LABEL[mode]} on for {c.get('minutes'):g} min (until {ms['expires'][11:16]} ET)"


def manual_end(st, r, now, reason, can_write):
    """Begin the restore: phase restoring, then try it now. Never clears the mode until the restore is verified."""
    ms = st.get("manual_mode")
    if not ms:
        return
    if ms.get("phase") != "restoring":
        ms["phase"] = "restoring"
        ms["end_reason"] = reason
        ms["ended"] = now.isoformat(timespec="seconds")
        mode_log(now, {"expired": "expired", "cancelled": "cancel"}.get(reason, "end"), ms, reason)
    manual_restore(st, r, now, can_write)


def manual_restore(st, r, now, can_write):
    ms = st.get("manual_mode")
    if not ms or ms.get("phase") != "restoring":
        return
    mode, saved = ms["mode"], ms.get("saved") or {}
    ok = True
    ctl = r.get("ctl") or {}
    if not can_write:
        return
    try:
        if mode == "work":
            if not ms.get("light_restored"):
                prior = saved.get("light_level")
                cur = read_light_level()
                if prior is None:
                    ms["light_restored"] = True
                elif cur is None:
                    ok = False; live("MODE  work restore: light level unreadable, retry next cycle")
                elif int(cur) != int(prior):
                    res = apply_light_level(int(prior), int(MM.cfg(load_ai_config(), "work").get("light_floor", 2)))
                    ms["light_restored"] = True
                    mode_log(now, "light", ms, f"port 1 level restored {res.get('before')} -> {prior} ({res.get('note')})")
                else:
                    ms["light_restored"] = True
            if not ms.get("exhaust_restored"):
                tgt = saved.get("p2")
                if tgt is None or (ctl.get(2) or {}).get("on_power") is None:
                    ms["exhaust_restored"] = True
                else:
                    mm_write(st, r, now, 2, tgt, "work mode over: restore exhaust", "manual_work_end", True)
                    p2c = ctl.get(2) or {}
                    ms["exhaust_restored"] = p2c.get("mode") != "On" or abs(float(p2c.get("on_power")) - float(tgt)) < 0.01
                ok = ok and bool(ms.get("exhaust_restored"))
            ok = ok and bool(ms.get("light_restored"))
        elif mode == "release":
            tgt = saved.get("p5")
            if tgt is not None and (ctl.get(5) or {}).get("on_power") is not None and not ms.get("canopy_restored"):
                cm = (OVERRIDE or {}).get("canopy_min")
                tgt = max(float(tgt), float(cm)) if cm is not None else float(tgt)
                mm_write(st, r, now, 5, tgt, "release mode over: restore canopy fan", "manual_release_end", True)
                p5c = ctl.get(5) or {}
                ms["canopy_restored"] = p5c.get("mode") != "On" or abs(float(p5c.get("on_power")) - tgt) < 0.01
                ok = bool(ms["canopy_restored"])
    except Exception as e:
        ok = False
        ms["restore_fail"] = int(ms.get("restore_fail", 0)) + 1
        live(f"MODE  restore failed ({type(e).__name__}: {str(e)[:90]}); retry next cycle")
    if ok:
        mode_log(now, "restored", ms, f"{MM.LABEL[mode]} over ({ms.get('end_reason')}); prior levels back")
        st["manual_mode_last"] = {"mode": mode, "id": ms.get("id"), "ended": now.isoformat(timespec="seconds"), "reason": ms.get("end_reason")}
        st.pop("manual_mode", None)
        mode_push(f"{MM.LABEL[mode]} ended ({ms.get('end_reason')}). Prior settings restored.")
    else:
        tries = int(ms.get("restore_tries", 0)) + 1
        ms["restore_tries"] = tries
        if tries == 3 and mode == "work":
            try:
                notify("Tent AI", "Work mode ended but the 4x4 light level could not be restored yet. Retrying every cycle.", {"tag": "tentai_mode", "urgent": True}, urgent=True)
            except Exception:
                pass


def manual_requests(st, r, now, can_write):
    """Apply queued dash button presses (start/cancel). One mode at a time: a start while any mode is active or restoring is refused."""
    try:
        import dash_cmd as _dash
        reqs = _dash.take_mode_requests(now)
    except Exception as e:
        live(f"MODE  request read failed ({type(e).__name__})")
        return
    cfg = load_ai_config()
    for q in reqs:
        mode, action, qid = q.get("mode"), q.get("action"), q.get("id") or uuid.uuid4().hex[:8]
        ms = st.get("manual_mode")
        msg, ok = "", False
        if not MM.enabled(cfg):
            msg = "manual modes are switched off in tentai_config.json"
        elif action == "cancel":
            if ms and ms.get("phase") == "active":
                manual_end(st, r, now, "cancelled", can_write)
                msg, ok = f"{MM.LABEL[ms['mode']]} cancelled", True
            elif ms:
                msg = "already ending"
            else:
                msg = "no mode is active"
        elif action == "start" and mode in MM.MODES:
            if ms:
                msg = f"refused: {MM.LABEL.get(ms.get('mode'), 'a mode')} is {ms.get('phase')}; end it first"
                mode_log(now, "refused", {"mode": mode, "id": qid}, msg)
            else:
                ok, msg = manual_start(st, r, now, mode, can_write, qid)
        else:
            msg = f"unknown request {action}/{mode}"
        st["manual_mode_msg"] = {"ts": now.isoformat(timespec="seconds"), "id": qid, "ok": ok, "text": msg}
        live(f"MODE  request {action} {mode}: {msg}")


def control_manual_mode(st, r, now, can_apply, wd, stale=False):
    """Per-cycle manual mode driver (single writer: runs only in the loop). Handles dash requests, expiry, restore and the active
    mode's control. Sets the global MANUAL. Manual modes override an AI pause (they are explicit button presses).
    stale=True (probe unavailable): only requests/expiry/restore run, no climate control."""
    global MANUAL
    MANUAL = None
    can_write = bool(can_apply) and not DRYRUN
    notes = []
    if can_write:
        manual_requests(st, r, now, can_write)
    ms = st.get("manual_mode")
    if not ms:
        return ""
    if ms.get("phase") == "active" and not MM.is_active(ms, now):
        manual_end(st, r, now, "expired", can_write)   # includes the first restore attempt
        return "manual mode expired and restored" if not st.get("manual_mode") else "manual mode expired, restoring"
    if ms.get("phase") == "restoring":
        manual_restore(st, r, now, can_write)
        return "manual mode restoring" if st.get("manual_mode") else "manual mode restored"
    MANUAL = ms
    if stale or not can_write or wd:
        return f"{MM.LABEL[ms['mode']]} active, no control this cycle ({'stale' if stale else 'wd' if wd else 'not applying'})"
    c = MM.cfg(load_ai_config(), ms["mode"])
    ctl = r.get("ctl") or {}
    cur2, cur5 = (ctl.get(2) or {}).get("on_power"), (ctl.get(5) or {}).get("on_power")
    rh, t = r.get("rh"), r.get("t")
    try:
        if ms["mode"] == "spray":
            ld = MM.parse(ms.get("last_down"))
            nv, why = MM.spray_exhaust_plan(c, cur2 if cur2 is not None else 0, rh, now, ld)
            if nv is not None and cur2 is not None and mm_write(st, r, now, 2, nv, why, "manual_spray", can_write):
                if nv < cur2:
                    ms["last_down"] = now.isoformat(timespec="seconds")
                notes.append(f"p2 {cur2:g}->{nv:g} {why}")
            else:
                notes.append(why)
        elif ms["mode"] == "release":
            plan = MM.release_plan(c, cur2, cur5, rh, t)
            if plan["p5"] is not None:
                mm_write(st, r, now, 5, plan["p5"], "release mode: canopy fan off", "manual_release", can_write)
            if plan["p2"] is not None:
                mm_write(st, r, now, 2, plan["p2"], "release mode: " + plan["why"], "manual_release", can_write)
            notes.append(plan["why"])
        elif ms["mode"] == "work":
            nv, tripped, why = MM.work_plan(c, cur2, (ms.get("saved") or {}).get("p2"), rh, t, bool(ms.get("tripped")))
            if tripped and not ms.get("tripped"):
                ms["tripped"] = True
                mode_log(now, "safety", ms, why)
                mode_push(f"Work mode safety: {why}")
            if nv is not None:
                mm_write(st, r, now, 2, nv, why, "manual_work", can_write)
            notes.append(why)
    except Exception as e:
        live(f"MODE  control failed ({type(e).__name__}: {str(e)[:90]})")
        notes.append("control failed")
    return f"{MM.LABEL[ms['mode']]} {MM.remaining_s(ms, now) // 60} min left: " + "; ".join(notes)


def main():
    now = datetime.now(TZ)
    os.makedirs(DIR, exist_ok=True)
    st = load_state()
    try:
        states = {s["entity_id"]: s for s in ha_get("/api/states")}
    except Exception as e:
        st.setdefault("ha_down_since", now.isoformat()); save_state(st)
        live(f"HA UNREACHABLE ({type(e).__name__}): holding all fans, no changes. Will alert when it returns.")
        log_decision(ts_local=now.isoformat(timespec="seconds"), mode=MODE, limit_notes=f"HA unreachable {type(e).__name__}: hold", applied="no")
        return
    if st.get("ha_down_since"):
        since = st.pop("ha_down_since")
        push_info(st, now, "Tent AI", f"Home Assistant was unreachable from the Linux PC since {since[11:16]}. It held all fans. Back now.", {"tag": "tentai_status"}, "alert")
    apply_stage(stages.resolve_name("4x4", cfg_stage=load_ai_config().get("stage"), ha_states=states))
    refresh_stage_state()
    r = get_readings(states, now)
    publish_room_sensors(r)
    can_apply = MODE == "apply" and not DRYRUN
    try:
        lk = LOCK.read_lock(ha_get)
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
            ok, why = LOCK.claim_lock(ha_get, ha_post, dryrun=False)
            live("LOCK  claim: " + why)
            if not ok:
                can_apply = False
    except Exception as e:
        live(f"LOCK  check failed ({type(e).__name__}): holding writes")
        if not DRYRUN:
            can_apply = False
    notes = []
    pe = states.get(SERIES["temp"], {})
    stale = r["t"] is None or r["rh"] is None
    try:
        lr = datetime.fromisoformat((pe.get("last_reported") or pe.get("last_updated")).replace("Z", "+00:00"))
        if now - lr > timedelta(minutes=STALE_MIN):
            stale = True
    except Exception:
        pass
    h = {"on": states.get(HEATER_STATE, {}).get("state") == "on", "power": num(states.get(HEATER_POWER, {}).get("state"))}
    r["heater"] = h
    live("CYCLE  " + status_line(r) + f"  [{'DRYRUN' if DRYRUN else MODE}]")
    if stale:
        live("STALE  probe unavailable or older than %d min: HOLD, no changes" % STALE_MIN)
        try:
            if not st.get("stale_push") or now - datetime.fromisoformat(st["stale_push"]) > timedelta(minutes=60):
                notify("Tent AI", "Tent probe data is stale or unavailable. AI is holding all fans.", {"tag": "tentai_alert"})
                st["stale_push"] = now.isoformat()
        except Exception:
            pass
        try:
            _mn = control_manual_mode(st, r, now, can_apply, False, stale=True)
        except Exception as e:
            _mn = ""; live(f"MODE  stale-cycle handler failed ({type(e).__name__}: {str(e)[:90]})")
        lifted = lift_idle_if_off(st, r, now, can_apply, "probe stale: do not leave a fan at 0")
        log_decision(ts_local=now.isoformat(timespec="seconds"), mode=MODE, period=r["period"],
                     limit_notes="probe stale/unavailable: hold" + ("; lifted idle fan" if lifted else ""),
                     applied="yes" if lifted and can_apply and not DRYRUN else "no")
        save_state(st)
        return
    try:
        tr = {k: slope15(v, now) for k, v in fetch_series(now).items()}
    except Exception as e:
        tr = {}; notes.append(f"trend fetch failed {type(e).__name__}")
    f = lambda k, u: "n/a" if tr.get(k) is None else f"{tr[k]:+.2f}{u}/15m"
    live(f"TRENDS  T {f('temp','F')}  RH {f('rh','%')}  VPD {f('vpd','')}  |  heater {'ON' if h['on'] else 'idle'}"
         + (f" power {h['power']:g}" if h['power'] is not None else "")
         + f"  |  exhaust p2 set {r['ctl'][2]['on_power']:g}, canopy p5 set {r['ctl'][5]['on_power']:g}")
    diag = diagnose(r, tr, h)
    live(f"DIAGNOSIS  {diag}")
    if expire_pending(st, now):
        notes.append("previous pending expired")
    paused = bool(st.get("paused_until") and now < datetime.fromisoformat(st["paused_until"]))
    if paused:
        live(f"PAUSED  AI paused until {st['paused_until'][11:16]}; no climate changes")
        lift_idle_if_off(st, r, now, can_apply, "AI paused: do not leave a fan at 0")
    wd = watchdog(st, r, now, can_apply and not paused)
    if wd:
        notes.append("watchdog acted")
    try:
        mnote = control_manual_mode(st, r, now, can_apply, wd)
        if mnote:
            notes.append(mnote)
    except Exception as e:
        live(f"MODE  manual mode handler failed ({type(e).__name__}: {str(e)[:90]})")
    dash_applied = set()
    try:
        import dash_cmd as _dash
        dash_applied = _dash.apply_4x4_commands(st, r, now, can_apply=can_apply and not wd, paused=paused)
        if dash_applied:
            notes.append("dashboard command applied")
    except Exception as e:
        live(f"DASH  command hook failed ({type(e).__name__})")
    plan, pnotes = decide(r, tr, st)
    plan = apply_mpc_plan(r, tr, st, plan)
    if MANUAL:   # 2026-12-09 a manual mode owns exhaust and canopy until it ends
        for _p in (2, 5):
            plan[_p] = ("hold", f"{MM.LABEL[MANUAL['mode']]}: manual mode controls the fans")
    if dash_applied:
        for _p in dash_applied:
            plan[_p] = ("hold", "dashboard command already applied this cycle")
    notes += pnotes
    for n_ in pnotes:
        live(f"TREND NOTE  {n_}")
    a2, why2 = plan[2]
    live(f"RULE  p2={a2}  {why2}")
    info = r.get("mpc") or {}
    if info.get("mode") in ("shadow", "live"):
        live(f"MPC  {info.get('mode')}  rule={info.get('rule')} mpc={info.get('mpc')}  "
             f"pred scores rule={info.get('rule_score')} mpc={info.get('mpc_score')}  {info.get('why') or ''}")

    changes, would = {}, {2: "hold", 5: "hold"}
    if not paused and not wd:
        nv, note = (check_limit(2, a2, r, st) if a2 != "hold" else (None, ""))
        if a2 != "hold" and nv is None:
            notes.append(note); live(f"LIMIT  {note}")
            if "outside" in note:  # exhaust at its bound: canopy takes the same step
                nv5, note5 = check_limit(5, a2, r, st)
                if nv5 is None:
                    notes.append(note5); live(f"LIMIT  {note5}")
                else:
                    changes[5] = (a2, r["ctl"][5]["on_power"], nv5); would[5] = a2
        elif nv is not None:
            changes[2] = (a2, r["ctl"][2]["on_power"], nv); would[2] = a2
    need_ai = bool(changes) or any(v not in (None, "ok") for v in r["status"].values())
    last_ai = st.get("last_ai")
    if not need_ai and last_ai and now - datetime.fromisoformat(last_ai) < timedelta(minutes=30):
        reason = diag
    else:
        ctx = dict(r["ctx"]); ctx["trend_per_15min"] = {k: (None if v is None else round(v, 2)) for k, v in tr.items()}
        ctx["heater"] = {"on": h["on"], "power": h["power"]}
        reason = ask_reason(ctx, {"port2": a2, "port5": "hold", "diagnosis": diag})
        st["last_ai"] = now.isoformat()
    live(f"REASON  {reason}")
    applied, by = "no", ""
    for p, (a, frm, to) in changes.items():
        if can_apply:
            pid, _ = auto_apply(st, r, p, a, to, why2, now)
            verify_value(p, to)
            applied, by = "yes", "auto"
            try:
                ok, why = LOCK.touch_lock(ha_get, ha_post, dryrun=False)
                live("LOCK  touch: " + why)
            except Exception as e:
                live(f"LOCK  touch failed ({type(e).__name__})")
            msg = f"{summarize(r)}. {FAN[p]} {a} {frm:g} to {to:g}. {diag}"
            push_info(st, now, "Tent AI adjusted", msg, {
                "tag": "tentai_change",
                "actions": [{"action": f"TENTAI_UNDO_{pid}", "title": "Undo (pause 1h)"},
                            {"action": f"TENTAI_PAUSE_{pid}", "title": "Pause AI"},
                            {"action": f"TENTAI_REPLY_{pid}", "title": "Reply", "behavior": "textInput"}]})
        elif DRYRUN:
            live(f"DRYRUN  would apply p{p} {a} {frm:g} -> {to:g}")
        else:
            pend, snooze = st.get("pending"), st.get("snooze_until")
            if pend:
                live(f"HOLD PUSH  pending {pend['id']} still open")
            elif snooze and now < datetime.fromisoformat(snooze):
                live(f"HOLD PUSH  snoozed until {snooze}")
            else:
                post_pending(st, r, {p: (a, frm, to)}, reason, "loop")
    if not changes:
        live(f"DECISION  hold  ({why2})")
    try:
        dnote = control_dehum(st, r, tr, now, can_apply and not wd, paused or wd)
        notes.append(dnote)
    except Exception as e:
        live(f"DEHUM  control failed ({type(e).__name__}: {e})")
    try:
        hnote = control_heater_backup(st, states, r, now, can_apply and not wd, paused or wd)
        if hnote:
            notes.append("p3 " + hnote)
    except Exception as e:
        live(f"NIGHT HEAT  heater backup control failed ({type(e).__name__}: {e})")
    try:
        _cap, _cwhy = mite_exhaust_cap(r)
        _cur2 = cur_p2_level(r)
        if _cap is not None and _cur2 > _cap and not paused and not wd and can_apply and not DRYRUN and not MANUAL \
                and ((r.get("ctl") or {}).get(2) or {}).get("mode") == "On":
            _nv2 = _cur2 - CONTROL[2]["step"]
            apply_change(2, _nv2)
            record_change(st, 2, "down", _cur2, _nv2, now, "mite_exhaust_cap")
            verify_value(2, _nv2)
            live(f"MITE  exhaust p2 {_cur2:g} -> {_nv2:g} ({_cwhy})")
            notes.append(f"p2 {_cur2:g}->{_nv2:g} mite exhaust cap")
    except Exception as e:
        live(f"MITE  exhaust cap failed ({type(e).__name__}: {e})")
    # 2026-12-08 mite treatment override: canopy fan floor (port 5) and gradual light dimming (port 1); both self-expire
    try:
        cnote = control_canopy_min(st, r, now, can_apply and not wd, paused or wd)
        if cnote:
            notes.append("p5 " + cnote)
    except Exception as e:
        live(f"MITE  canopy control failed ({type(e).__name__}: {e})")
    try:
        if (st.get("manual_mode") or {}).get("mode") == "work":
            lnote = "mite dimming suspended: work mode owns the light"
        else:
            lnote = control_mite_lights(st, states, r, now, can_apply and not wd, paused or wd)
        if lnote:
            notes.append("p1 " + lnote)
    except Exception as e:
        live(f"MITE  light control failed ({type(e).__name__}: {e})")
    save_state(st)
    c = r["ctl"]
    log_decision(ts_local=now.isoformat(timespec="seconds"), mode=("dryrun" if DRYRUN else MODE), period=r["period"],
                 temp_f=r["t"], rh=r["rh"], vpd=r["vpd"], co2=r["co2"], ctrl_temp_f=r["ct"], ctrl_rh=r["crh"], ctrl_vpd=r["cvpd"],
                 p2_mode=c[2]["mode"], p2_on_power=c[2]["on_power"], p2_cur_power=c[2]["cur"],
                 p5_mode=c[5]["mode"], p5_on_power=c[5]["on_power"], p5_cur_power=c[5]["cur"],
                 p2_suggest=a2, p5_suggest="hold", reason=reason + " | " + diag, p2_would_apply=would[2], p5_would_apply=would[5],
                 limit_notes="; ".join(notes + [f"trend T{f('temp','')} RH{f('rh','')} heater={'on' if h['on'] else 'off'}"]),
                 applied=applied, approved_by=by)


if __name__ == "__main__":
    if "--list-stages" in sys.argv:
        for n in stages.names():
            if n == "current":
                print(f"{n:14} saved bands (no retune)")
            else:
                p = stages.profile(n)
                print(f"{p['name']:14} {p['label']}: day {p['temp_day'][0]:g}-{p['temp_day'][1]:g}F  "
                      f"night {p['temp_night'][0]:g}-{p['temp_night'][1]:g}F  RH {p['rh'][0]:g}-{p['rh'][1]:g}  "
                      f"VPD {p['vpd'][0]:g}-{p['vpd'][1]:g}")
        raise SystemExit(0)
    if "--stage" in sys.argv:
        i = sys.argv.index("--stage")
        if i + 1 >= len(sys.argv):
            raise SystemExit("usage: loop.py --stage NAME")
        apply_stage(sys.argv[i + 1], persist=False)
        # persist only through tentstage / ctl; --stage is a one-shot override
        import os as _os
        _os.environ["TENTAI_STAGE"] = stages.normalize(sys.argv[i + 1]) or sys.argv[i + 1]
    try:
        main()
    except Exception as e:
        try:
            live(f"ERROR  {type(e).__name__}: {e}")
        except Exception:
            pass
        print("ERROR", type(e).__name__, e, file=sys.stderr)
        sys.exit(1)
