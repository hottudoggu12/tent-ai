#!/usr/bin/env python3
"""4x4 dehumidifier (port 4) hybrid trigger control. Pure decision logic, no I/O.

The loop may adjust ONLY number.grow_controller_4x4_port_4_humidity_high_trigger.
It never changes port 4 mode, auto_settings_mode, the trigger enable switch, on_power or anything else,
so the controller's own Auto trigger keeps running as the failsafe if the grow rig or HA is down.
Trigger range is derived from the stage RH high: [rh_high - 5, rh_high], clamped to [45, 62] (flower_5_7 at RH 52-56 => trigger 51-56).
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

ABS_MIN, ABS_MAX = 45, 62          # absolute clamp for the trigger
SPAN_BELOW_HIGH = 5                # trigger may sit up to this far below the stage RH high
STEP = 1                           # +/- per write
COOLDOWN_MIN = 20                  # min minutes between trigger writes
MAX_PER_HOUR = 3                   # trigger writes per rolling hour
REVERSAL_MIN = 30                  # opposite-direction write needs this long
FLIP_QUIET_MIN = 20                # no writes this soon after a light flip
BASE_DAY_BELOW_HIGH = 2            # preferred trigger by day: stage RH high - 2
BASE_NIGHT_BELOW_HIGH = 3          # by night: 1 tighter (cool air holds RH, no transpiration to track)
VPD_TIGHTEN_RH_MARGIN = 2.0       # 2026-12-08: skip the VPD-low tighten when RH < stage RH low + this
RH_RISING_PER_15M = 1.0            # pre-emptive tighten when RH climbs this fast
TEMP_HOT_MARGIN = 0.5              # dehumidifier adds heat: relax near the top of the temp band
HELD_MODES = ("Auto",)

# 2026-12-08 Owner: in late flower, lights OFF, the dehumidifier is the primary heat source (it dries the air and adds
# heat) and the heater (port 3) is backup only. Still ONLY the port 4 humidity-high trigger is written; the extra
# range below the normal trigger range ends at rh_floor + 1 so the dehumidifier cannot overdry the tent.
NIGHT_STAGES = ("flower_5_7", "ripen", "flush")
ND_DEFAULTS = {"enabled": True, "stages": list(NIGHT_STAGES), "rh_floor": 45.0, "heat_trigger": 48, "step": 2,
               "temp_margin": 1.0, "heater_target_f": 68.0, "backup_cold_f": 64.0, "cold_margin": 2.0,
               "heater_min_f": 62.0, "heater_max_f": 72.0}


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def trigger_range(rh_high):
    """(lo, hi) allowed trigger for this stage RH high."""
    hi = int(clamp(round(float(rh_high)), ABS_MIN, ABS_MAX))
    lo = int(clamp(round(float(rh_high)) - SPAN_BELOW_HIGH, ABS_MIN, ABS_MAX))
    return min(lo, hi), hi


def hold_reason(d):
    """Why the loop must not touch the trigger at all, or '' if it may."""
    if d is None:
        return "port 4 state unavailable"
    if d.get("mode") not in HELD_MODES:
        return f"port 4 mode is {d.get('mode')!r}, not Auto: not touching it"
    if d.get("auto_mode") not in (None, "Auto"):
        return f"port 4 auto settings mode is {d.get('auto_mode')!r}: not touching it"
    if d.get("enabled") != "on":
        return "port 4 humidity high trigger is not enabled: not touching it"
    if d.get("trigger") is None:
        return "port 4 trigger value unavailable"
    return ""


def desired(r, tr, rh_high, rh_low, vpd_lo, vpd_hi, temp_band, p2_set=None):
    """Preferred trigger (int, clamped to the safe range) and the reasons behind it."""
    lo, hi = trigger_range(rh_high)
    night = not r.get("lights_on", True)
    t = int(round(rh_high)) - (BASE_NIGHT_BELOW_HIGH if night else BASE_DAY_BELOW_HIGH)
    why = ["night base" if night else "day base"]
    rh, vpd, temp = r.get("rh"), r.get("vpd"), r.get("t")
    rh_trend = (tr or {}).get("rh")
    if vpd is not None and vpd < vpd_lo:
        # 2026-12-08 09:25 tune: flower_5_7 nights (66-70F) cannot reach VPD 1.3 inside RH 52-56, so this tighten
        # dragged the trigger to 52 and flip-flopped 52/54 against the RH-low relax, parking RH at/under the band floor.
        if rh is not None and rh < rh_low + VPD_TIGHTEN_RH_MARGIN:
            why.append(f"VPD {vpd:.2f} below {vpd_lo:g} but RH {rh:.1f} within {VPD_TIGHTEN_RH_MARGIN:g} of stage low {rh_low:g}: no tighten")
        else:
            t -= 1
            why.append(f"VPD {vpd:.2f} below {vpd_lo:g}: tighten")
    if rh_trend is not None and rh_trend >= RH_RISING_PER_15M and rh is not None and rh > t - 3:
        t -= 1
        why.append(f"RH rising {rh_trend:+.1f}/15m: tighten early")
    if (vpd is not None and vpd > vpd_hi) or (rh is not None and rh < rh_low):
        t += 2
        why.append("tent dry (VPD high or RH low): relax")
    if temp is not None and temp_band and temp > temp_band[1] - TEMP_HOT_MARGIN:
        t = max(t, int(round(rh_high)) - 1)
        why.append(f"temp {temp:.1f}F near band top: dehumidifier adds heat, relax")
    elif temp is not None and temp_band and temp < temp_band[0] and rh is not None and rh >= rh_high - 1:
        t -= 1
        why.append(f"temp {temp:.1f}F below band and RH near high: exhaust cannot help, lean on dehumidifier")
    if rh is not None and rh > rh_high + 1:
        t = lo
        why.append(f"RH {rh:.0f} over stage high {rh_high:g}: full dehumidify")
    return int(clamp(t, lo, hi)), why


def nd_cfg(cfg):
    d = dict(ND_DEFAULTS)
    d.update((cfg or {}).get("night_dehu") or {})
    return d


def nd_stage_ok(stage, nd):
    """True when the night-dehumidifier-as-heat rule applies to this stage (flower_5_7 and later; not flower_1_4)."""
    return bool(nd.get("enabled")) and stage in (nd.get("stages") or NIGHT_STAGES)


def nd_floor_trigger(nd):
    """Lowest trigger the night rule may ever use: the dehumidifier stops when RH falls to the trigger, so RH
    cannot be dried below about rh_floor. Never below the absolute clamp."""
    return int(max(ABS_MIN, math.ceil(float(nd.get("rh_floor", 45.0))) + 1))


def night_heat_target(r, nd, night_band):
    """(trigger or None, why). A trigger below the normal range that makes the dehumidifier run (and heat) while
    lights are off. None means no heat call: lights on, temp near the top of the night band, RH near the floor."""
    if r.get("lights_on", True):
        return None, "lights on"
    t, rh = r.get("t"), r.get("rh")
    if t is None or rh is None or not night_band:
        return None, "no temp/RH"
    hi = float(night_band[1])
    if t >= hi - float(nd.get("temp_margin", 1.0)):
        return None, f"temp {t:.1f}F within {nd.get('temp_margin', 1.0):g}F of night band top {hi:g}"
    if rh < float(nd.get("rh_floor", 45.0)) + 2:
        return None, f"RH {rh:.0f} near floor {nd.get('rh_floor', 45):g}"
    trig = max(int(nd.get("heat_trigger", 48)), nd_floor_trigger(nd))
    return trig, f"night heat: temp {t:.1f}F under band top {hi:g}, RH {rh:.0f} above floor {nd.get('rh_floor', 45):g}, trigger -> {trig}"


def backup_cold_floor(nd, night_band):
    """Temp below which the heater backup must be firing: the safer (higher) of backup_cold_f and band low - margin."""
    lo = float(night_band[0]) if night_band else float(nd.get("backup_cold_f", 64.0))
    return max(float(nd.get("backup_cold_f", 64.0)), lo - float(nd.get("cold_margin", 2.0)))


def plan(cur, target, lo, hi, step=None):
    """Next single write toward target: (new_value or None, direction, note).
    Normal step is +/-STEP. If the live trigger sits outside [lo, hi] it is brought straight to the nearest edge
    (this only ever moves INTO the safe range, e.g. after a stage change)."""
    cur = int(round(cur))
    if cur < lo:
        return lo, "up", f"recenter {cur}->{lo} (below safe range {lo}-{hi})"
    if cur > hi:
        return hi, "down", f"recenter {cur}->{hi} (above safe range {lo}-{hi})"
    if target == cur:
        return None, "hold", "at target"
    d = "up" if target > cur else "down"
    stp = STEP if step is None else int(step)
    nv = min(cur + stp, int(target)) if d == "up" else max(cur - stp, int(target))   # never overshoots the target
    nv = int(clamp(nv, lo, hi))
    if nv == cur:
        return None, "hold", "at range edge"
    return nv, d, ""


def check_limits(hist, d, now, last_flip, paused_until, cooldown=COOLDOWN_MIN):
    """Rate limits for a trigger write. hist = list of {'ts','dir'} for port 4 within 24 h. Returns '' if OK else reason."""
    if paused_until and now < paused_until:
        return "AI paused"
    if last_flip is not None and now - last_flip < timedelta(minutes=FLIP_QUIET_MIN):
        return f"within {FLIP_QUIET_MIN}m of light flip"
    recent = [h for h in hist if now - h["ts"] < timedelta(hours=1)]
    if hist and now - hist[-1]["ts"] < timedelta(minutes=cooldown):
        return f"min interval {cooldown}m since last trigger change"
    if len(recent) >= MAX_PER_HOUR:
        return f"hourly cap {MAX_PER_HOUR}"
    if hist and hist[-1]["dir"] != d and now - hist[-1]["ts"] < timedelta(minutes=REVERSAL_MIN):
        return f"reversal within {REVERSAL_MIN}m (anti oscillation)"
    return ""
