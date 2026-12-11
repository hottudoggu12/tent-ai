#!/usr/bin/env python3
"""Manual 4x4 tent modes (2026-12-09): SPRAY, RELEASE and WORK. Pure helpers, no I/O, no device writes.
Started only from the tent dash buttons; the AI loop (the single writer) applies them. Parameters: tentai_config.json -> manual_modes.
State lives in state.json['manual_mode'] = {id, mode, phase: active|restoring, started, expires, saved:{...}, ...} so a restart keeps the expiry."""
from __future__ import annotations
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
MODES = ("spray", "release", "work")
LABEL = {"spray": "SPRAY MODE", "release": "RELEASE MODE", "work": "TENT WORK MODE"}
DEFAULTS = {
    "spray": {"minutes": 150, "exhaust_min": 3, "exhaust_max": 6, "vent_rh_above": 60, "vent_rh_fast_above": 62,
              "settle_rh_below": 58, "step_down_min": 10, "dehum_trigger": 58, "urgent_rh": 64, "urgent_remind_min": 20,
              "alert_sustain_min": 5},
    "release": {"minutes": 75, "canopy_p5": 0, "exhaust_p2": 0, "resume_exhaust_rh": 62, "resume_clear_rh": 60,
                "resume_exhaust_level": 1, "abort_temp_f": 80, "dehum_trigger": 58, "urgent_rh": 64,
                "urgent_remind_min": 20, "alert_sustain_min": 5},
    "work": {"minutes": 30, "light_level": 3, "light_floor": 2, "exhaust_p2": 0, "resume_rh": 62, "resume_temp_f": 82,
             "resume_exhaust_level": 4},
}


def enabled(full_cfg):
    mm = (full_cfg or {}).get("manual_modes")
    return bool(isinstance(mm, dict) and mm.get("enabled", True))


def cfg(full_cfg, mode):
    """Defaults overlaid with tentai_config.json manual_modes[mode]. Unknown mode -> {}."""
    if mode not in MODES:
        return {}
    out = dict(DEFAULTS[mode])
    mm = (full_cfg or {}).get("manual_modes")
    if isinstance(mm, dict) and isinstance(mm.get(mode), dict):
        out.update({k: v for k, v in mm[mode].items() if not k.startswith("_")})
    return out


def request_ttl_min(full_cfg):
    try:
        return float(((full_cfg or {}).get("manual_modes") or {}).get("request_ttl_min", 10))
    except Exception:
        return 10.0


def parse(s):
    try:
        d = datetime.fromisoformat(str(s))
        return d if d.tzinfo else d.replace(tzinfo=ET)
    except Exception:
        return None


def new_state(mode, now, c, saved, mid):
    return {"id": mid, "mode": mode, "phase": "active", "started": now.isoformat(timespec="seconds"),
            "expires": (now + timedelta(minutes=float(c.get("minutes", 30)))).isoformat(timespec="seconds"),
            "minutes": float(c.get("minutes", 30)), "saved": saved or {}}


def is_active(ms, now):
    """Mode is controlling the tent: phase active and not past its expiry."""
    if not ms or ms.get("phase") != "active":
        return False
    exp = parse(ms.get("expires"))
    return exp is not None and now < exp


def remaining_s(ms, now):
    exp = parse((ms or {}).get("expires"))
    return max(0, int((exp - now).total_seconds())) if exp else 0


def dehum_pin(ms, now, full_cfg):
    """Dehumidifier trigger to pin while spray or release mode is active, else None."""
    if not is_active(ms, now) or ms.get("mode") not in ("spray", "release"):
        return None
    try:
        return int(round(float(cfg(full_cfg, ms["mode"]).get("dehum_trigger", 58))))
    except Exception:
        return None


def spray_exhaust_plan(c, cur, rh, now, last_down=None):
    """Next exhaust (port 2) level in spray mode: (new_level or None, why). One decision per loop cycle, no 20 minute wait."""
    fl = int(c.get("exhaust_min", 3)); mx = int(c.get("exhaust_max", 6))
    above = float(c.get("vent_rh_above", 60)); fast = float(c.get("vent_rh_fast_above", 62))
    settle = float(c.get("settle_rh_below", 58)); gap = timedelta(minutes=float(c.get("step_down_min", 10)))
    cur = float(cur)
    if cur < fl:
        return float(fl), f"pre-position exhaust {cur:g} -> {fl} (spray floor)"
    if rh is None:
        return None, "RH unavailable: hold"
    if rh > fast and cur < mx:
        nv = min(cur + 2, mx)
        return nv, f"RH {rh:.0f} over {fast:g}: exhaust {cur:g} -> {nv:g} (fast, no wait)"
    if rh > above and cur < mx:
        return cur + 1, f"RH {rh:.0f} over {above:g}: exhaust {cur:g} -> {cur + 1:g} (no wait)"
    if rh <= settle and cur > fl and (last_down is None or now - last_down >= gap):
        return cur - 1, f"RH {rh:.0f} at or under {settle:g}: exhaust {cur:g} -> {cur - 1:g}"
    if rh > above and cur >= mx:
        return None, f"RH {rh:.0f} over {above:g} but exhaust already at max {mx}"
    return None, f"RH {rh:.0f}: hold exhaust {cur:g} (floor {fl}, max {mx})"


def release_plan(c, cur_p2, cur_p5, rh, temp):
    """Release mode targets: dict(p2=level|None, p5=level|None, why). None = leave. Canopy -> canopy_p5, exhaust -> exhaust_p2;
    exhaust returns at resume_exhaust_level when RH >= resume_exhaust_rh or T >= abort_temp_f and drops off again once RH <= resume_clear_rh."""
    p5t = float(c.get("canopy_p5", 0)); p2t = float(c.get("exhaust_p2", 0))
    res_rh = float(c.get("resume_exhaust_rh", 62)); clr_rh = float(c.get("resume_clear_rh", 60))
    lvl = float(c.get("resume_exhaust_level", 1)); abort_t = float(c.get("abort_temp_f", 80))
    hot = temp is not None and temp >= abort_t
    why = []; p2 = p5 = None
    if cur_p5 is not None and cur_p5 != p5t:
        p5 = p5t; why.append(f"canopy p5 {cur_p5:g} -> {p5t:g}")
    want = p2t
    if hot or (rh is not None and rh >= res_rh):
        want = max(p2t, lvl)
        why.append("exhaust may run at %g (%s)" % (want, ("T %.1fF >= %g" % (temp, abort_t)) if hot else ("RH %.0f >= %g" % (rh, res_rh))))
    elif cur_p2 is not None and p2t < cur_p2 <= lvl and rh is not None and rh > clr_rh:
        want = cur_p2
        why.append(f"exhaust holds at {cur_p2:g} (RH {rh:.0f} still over {clr_rh:g})")
    if cur_p2 is not None and cur_p2 != want:
        p2 = want; why.append(f"exhaust p2 {cur_p2:g} -> {want:g}")
    return {"p2": p2, "p5": p5, "why": "; ".join(why) or "release: fans already at release levels"}


def work_plan(c, cur_p2, prior_p2, rh, temp, tripped):
    """Work mode exhaust: (new_p2 or None, tripped, why). Exhaust off (exhaust_p2) until RH >= resume_rh or T > resume_temp_f; then it
    comes back at max(prior level, resume_exhaust_level) and stays on for the rest of the mode (one more step per cycle while RH stays >= resume_rh)."""
    off = float(c.get("exhaust_p2", 0)); res_rh = float(c.get("resume_rh", 62)); res_t = float(c.get("resume_temp_f", 82))
    lvl = float(c.get("resume_exhaust_level", 4))
    trip_now = (rh is not None and rh >= res_rh) or (temp is not None and temp > res_t)
    if trip_now or tripped:
        why_t = ("RH %.0f >= %g" % (rh, res_rh)) if (rh is not None and rh >= res_rh) else (("T %.1fF > %g" % (temp, res_t)) if (temp is not None and temp > res_t) else "tripped earlier")
        want = max(float(prior_p2 or 0), lvl)
        if cur_p2 is not None and cur_p2 > want:
            want = float(cur_p2)                      # never lowered while tripped
        if cur_p2 is not None and cur_p2 >= want and rh is not None and rh >= res_rh:
            want = min(float(cur_p2) + 1, 8.0)        # RH still at or over the trip level: one more step per cycle
        if cur_p2 is None or cur_p2 != want:
            return want, True, f"safety: {why_t}, exhaust {cur_p2} -> {want:g}"
        return None, True, f"safety active ({why_t}), exhaust at {cur_p2:g}"
    if cur_p2 is not None and cur_p2 != off:
        return off, False, f"work mode: exhaust {cur_p2:g} -> {off:g}"
    return None, False, "work mode: exhaust off, watching RH/T"
