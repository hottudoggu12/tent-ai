#!/usr/bin/env python3
"""4x4 dehumidifier (port 4) hybrid trigger control. Pure decision logic, no I/O.

The loop may adjust ONLY number.grow_controller_4x4_port_4_humidity_high_trigger.
It never changes port 4 mode, auto_settings_mode, the trigger enable switch, on_power or anything else,
so the controller's own Auto trigger keeps running as the failsafe if the grow rig or HA is down.
Trigger range is derived from the stage RH high: [rh_high - 5, rh_high], clamped to [45, 62] (flower_5_7 at RH 52-56 => trigger 51-56).
"""
from __future__ import annotations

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
RH_RISING_PER_15M = 1.0            # pre-emptive tighten when RH climbs this fast
TEMP_HOT_MARGIN = 0.5              # dehumidifier adds heat: relax near the top of the temp band
HELD_MODES = ("Auto",)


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


def plan(cur, target, lo, hi):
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
    nv = int(clamp(cur + (STEP if d == "up" else -STEP), lo, hi))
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
