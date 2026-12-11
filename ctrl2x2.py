"""2x2 control helpers (pure logic, no I/O). Added 2026-12-06 (ctrlfix), used by tent2x2.py and the backtest.

Log evidence behind each rule (Nov 29 - Dec 6 2026, see DEVLOG 2026-12-06 ctrlfix):
- RH smoothing: the AC Infinity 2x2 probe RH jumps +/-3 points between 30 s readings (e.g. 61.9 -> 68.3 -> 64.4),
  so single readings tripped mist stops, cap vents and the RH<55 exhaust-floor release on noise.
- Floor return: all 51 lit fan-0 episodes since Nov 29 ran 15-56 min and ended with RH at/over the 70 cap
  (fan 0 adds ~11 points in 10 min, ~14 in 15 min); the 20 min cooldown / 30 min reversal timers held the fan
  at 0 until the over-cap vent fired. Return to the floor early instead.
- Night RH guard: lights-off RH sat at 67-70 with the fan held at 1 because "temp low" (weight 4) won, giving
  VPD ~0.75-0.8 and over-cap minutes; one step more exhaust brought RH to ~65 for ~0.2 F.
- Adaptive pulse: healthy 20 s pulses (Nov 29-30) raised 5-min-median RH ~2.2-2.5 points (~0.12 %/s); a 45 s pulse
  at that gain from RH 65 would overshoot the cap, so pulse length is sized from the headroom.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median


def svp_kpa(temp_f):
    import math
    t = (float(temp_f) - 32.0) * 5.0 / 9.0
    return 0.6108 * math.exp((17.27 * t) / (t + 237.3))


def smooth_rh(points, now, minutes=5.0, current=None):
    """Median of RH points (list of (datetime, value)) in the last `minutes`, plus `current` if given.
    Returns None if nothing usable."""
    vals = []
    if points:
        t0 = now - timedelta(minutes=float(minutes))
        vals = [v for (ts, v) in points if v is not None and ts >= t0 and ts <= now + timedelta(seconds=5)]
    if current is not None:
        vals.append(float(current))
    if not vals:
        return None
    return float(median(vals))


def status_of(v, band, db):
    if v is None:
        return None
    return "low" if v < band[0] - db else "high" if v > band[1] + db else "ok"


def apply_smoothing(r, rh_points_raw, now, c):
    """Replace r['rh'] with the smoothed corrected RH; keep the single corrected reading in r['rh_now'].
    Recomputes r['vpd'] and r['status'] from the smoothed RH. rh_points_raw are raw HA RH values;
    the configured tent_rh offset is added. No-op if smoothing is disabled or no data."""
    mins = float(c.get("rh_smooth_min", 0) or 0)
    if mins <= 0 or r.get("rh") is None:
        return r
    off = float(((c.get("sensor_offsets") or {}).get("tent_rh")) or 0)
    pts = [(ts, v + off) for (ts, v) in (rh_points_raw or []) if v is not None]
    s = smooth_rh(pts, now, mins, current=r["rh"])
    if s is None:
        return r
    r["rh_now"] = r["rh"]
    r["rh"] = round(s, 2)
    if r.get("t") is not None:
        r["vpd"] = svp_kpa(r["t"]) * (1.0 - r["rh"] / 100.0)
    bands = r.get("bands") or {}
    db = c["deadband"]
    st = dict(r.get("status") or {})
    st["rh"] = status_of(r["rh"], tuple(bands.get("rh") or c["rh"]), db["rh"])
    st["vpd"] = status_of(r["vpd"], tuple(bands.get("vpd") or c["vpd"]), db["vpd"])
    r["status"] = st
    return r


def _fr_cfg(c):
    d = {"enabled": False, "rh": 65.0, "pred_rh": 68.0, "max_dwell_min": 10.0, "ahead_min": 5.0}
    d.update(c.get("floor_return") or {})
    return d


def below_floor_since(st, floor, now, setting):
    """When the fan went below the exhaust floor (from st['hist'] / last change), or None if not below."""
    if setting is None or setting >= floor:
        return None
    for h in reversed(st.get("hist", []) or []):
        try:
            if h.get("dir") == "down" and float(h.get("to", 99)) < floor:
                return datetime.fromisoformat(h["ts"])
        except Exception:
            continue
    last = st.get("last_change")
    return datetime.fromisoformat(last) if last else None


def floor_return(r, tr, st, c, now):
    """(True, why) when the fan is below the exhaust floor and must step back up now:
    smoothed RH >= floor_return.rh, or RH predicted for the next cycle >= pred_rh, or the fan has been
    below the floor for max_dwell_min. Otherwise (False, '')."""
    fr = _fr_cfg(c)
    if not fr.get("enabled"):
        return False, ""
    floor = float(c.get("exhaust_floor", 0) or 0)
    cur = r.get("setting")
    if cur is None or cur >= floor or r.get("ctl_mode") != "on":
        return False, ""
    rh = r.get("rh")
    if rh is not None and rh >= float(fr["rh"]):
        return True, f"floor return: RH {rh:.1f} >= {float(fr['rh']):g} with fan below floor {floor:g}"
    sl = (tr or {}).get("rh")
    if rh is not None and sl is not None:
        pred = rh + max(sl, 0.0) * float(fr["ahead_min"]) / 15.0
        if pred >= float(fr["pred_rh"]):
            return True, f"floor return: RH {rh:.1f} rising {sl:+.1f}/15m, predicted {pred:.1f} >= {float(fr['pred_rh']):g}"
    since = below_floor_since(st, floor, now, cur)
    if since is not None and now - since >= timedelta(minutes=float(fr["max_dwell_min"]) - 0.5):
        return True, f"floor return: fan below floor {floor:g} for {(now - since).total_seconds() / 60:.0f} min (max {float(fr['max_dwell_min']):g})"
    return False, ""


def _frel_cfg(c):
    d = {"enabled": False, "rh": 64.0, "dance_hourly_cap": 12, "min_gap_min": 3.0}
    d.update(c.get("floor_release") or {})
    return d


def is_dance(h, floor):
    """True if a recorded fan change is a 0<->floor step (the floor dance)."""
    try:
        frm, to = float(h.get("from")), float(h.get("to"))
    except (TypeError, ValueError):
        return False
    lv = {0.0, float(floor)}
    return frm != to and frm in lv and to in lv


def split_hist(hist, floor):
    dance = [h for h in hist if is_dance(h, floor)]
    other = [h for h in hist if not is_dance(h, floor)]
    return dance, other


def floor_release(r, c):
    """(True, why) when the fan sits at the exhaust floor and smoothed RH is below floor_release.rh, so the fan
    may drop below the floor again (1 -> 0) soon after a floor return. Lights-on only unless floor_release.night
    is true (2026-12-08 23:15 tune: at night fan 1 parked RH at 54-57 vs band 62-70 for hours)."""
    fr = _frel_cfg(c)
    if not fr.get("enabled"):
        return False, ""
    if not r.get("lights_on", True) and not fr.get("night"):
        return False, ""
    floor = float(c.get("exhaust_floor", 0) or 0)
    cur = r.get("setting")
    if cur is None or float(cur) != floor or floor <= 0 or r.get("ctl_mode") != "on":
        return False, ""
    rh = r.get("rh")
    # 2026-12-09 12:18 tune: the in-cycle release watch passes its own threshold (release_rh = watch_rh 66);
    # without it this check still used rh 64, so every watch release at median 64-66 aborted ("next cycle decides").
    thr = float(r.get("release_rh") or fr["rh"])
    if rh is None or rh >= thr:
        return False, ""
    return True, f"floor release: RH {rh:.1f} < {thr:g} with fan at floor {floor:g}, drop below floor"


def floor_entry_budget_ok(hist_last_hour, c):
    """A step below the exhaust floor is only allowed if the hourly cap still leaves room for the return step."""
    fr = _fr_cfg(c)
    if not fr.get("enabled"):
        return True
    return len(hist_last_hour) <= int(c["max_changes_per_hour"]) - 2


def _ng_cfg(c):
    d = {"enabled": False, "margin": 2.0, "temp_slack_f": 1.5, "max_level": 2, "release_below": 4.0}
    d.update(c.get("night_rh_guard") or {})
    return d


def night_rh_guard_up(r, c, cap):
    """Lights off: smoothed RH within `margin` of the cap -> one step more exhaust, unless temp is more than
    temp_slack_f under the night band or the fan is already at max_level."""
    g = _ng_cfg(c)
    if not g.get("enabled") or r.get("lights_on", True):
        return False, ""
    rh, t, cur = r.get("rh"), r.get("t"), r.get("setting")
    if rh is None or t is None or cur is None:
        return False, ""
    if rh < cap - float(g["margin"]):
        return False, ""
    if t < r["tgt"][0] - float(g["temp_slack_f"]):
        return False, ""
    if cur >= float(g["max_level"]):
        return False, ""
    return True, f"night RH guard: RH {rh:.1f} within {float(g['margin']):g} of cap {cap:g}, temp {t:.1f}F within {float(g['temp_slack_f']):g}F of band"


def night_rh_guard_blocks_down(r, c, cap):
    """Lights off and RH not yet clearly below the guard zone: do not step exhaust back down for temp."""
    g = _ng_cfg(c)
    if not g.get("enabled") or r.get("lights_on", True):
        return False
    rh, cur = r.get("rh"), r.get("setting")
    floor = float(c.get("exhaust_floor", 0) or 0)
    if rh is None or cur is None or cur <= floor:
        return False
    return rh > cap - float(g["margin"]) - float(g["release_below"])


def _pa_cfg(hc):
    d = {"enabled": False, "target_peak_rh": None, "gain_floor": 0.12, "gain_init": 0.12, "pulse_s_min": 10,
         "ema": 0.3, "measure_min": 4.5, "measure_max_min": 9.0, "noresp_pulses": 12, "noresp_gain": 0.02,
         "noresp_alert_hours": 12}
    d.update(hc.get("pulse_adaptive") or {})
    return d


def pulse_len(rh, gain, hc, ceiling):
    """Pulse seconds sized so the expected 5-min RH rise stays under target_peak_rh (default: the pulse ceiling).
    Uses max(learned gain, gain_floor) so a refilled humidifier is never assumed weaker than the healthy
    Nov 29-30 response. Clamped to [pulse_s_min, pulse_s_max]."""
    pa = _pa_cfg(hc)
    mx = int(float(hc.get("pulse_s_max", 25)))
    base = max(1, min(int(float(hc.get("pulse_s", 20))), mx))
    if not pa.get("enabled") or rh is None:
        return base
    tgt = float(pa["target_peak_rh"] if pa.get("target_peak_rh") is not None else ceiling)
    g = max(float(gain if gain is not None else pa["gain_init"]), float(pa["gain_floor"]))
    secs = (tgt - float(rh)) / g
    return int(max(int(pa["pulse_s_min"]), min(mx, round(secs))))


def gain_observe(st, r, now, hc):
    """Update the learned pulse gain (RH points per second of mist, 5-min-median basis) from the pending pulse.
    Returns a note string or ''. Discards the sample if the fan setting changed or the window was missed."""
    pa = _pa_cfg(hc)
    p = st.get("gain_pending")
    if not pa.get("enabled") or not p:
        return ""
    try:
        t0 = datetime.fromisoformat(p["ts"])
    except Exception:
        st.pop("gain_pending", None)
        return ""
    age = (now - t0).total_seconds() / 60.0
    if age < float(pa["measure_min"]):
        return ""
    st.pop("gain_pending", None)
    if age > float(pa["measure_max_min"]) or r.get("rh") is None:
        return "gain sample dropped (window missed)"
    if r.get("setting") != p.get("fan"):
        return "gain sample dropped (fan changed)"
    secs = float(p.get("secs") or 0)
    if secs <= 0:
        return ""
    obs = (float(r["rh"]) - float(p["rh0"])) / secs
    old = st.get("hum_gain")
    a = float(pa["ema"])
    new = obs if old is None else (1 - a) * float(old) + a * obs
    st["hum_gain"] = round(new, 4)
    st["hum_gain_n"] = int(st.get("hum_gain_n", 0)) + 1
    if obs < float(pa["noresp_gain"]):
        st["hum_noresp_run"] = int(st.get("hum_noresp_run", 0)) + 1
    else:
        st["hum_noresp_run"] = 0
    return f"pulse gain obs {obs:+.3f}%/s -> ema {new:.3f} (n={st['hum_gain_n']}, no-response run {st['hum_noresp_run']})"


def gain_pending_set(st, r, now, secs):
    st["gain_pending"] = {"ts": now.isoformat(), "secs": secs, "rh0": r.get("rh"), "fan": r.get("setting")}


def hum_noresp_alert_due(st, now, hc):
    pa = _pa_cfg(hc)
    if not pa.get("enabled"):
        return False
    if int(st.get("hum_noresp_run", 0)) < int(pa["noresp_pulses"]):
        return False
    last = st.get("hum_noresp_push")
    if last and now - datetime.fromisoformat(last) < timedelta(hours=float(pa["noresp_alert_hours"])):
        return False
    return True


def pre_dark_block(r, hc):
    """No new pulses in the last `no_pulse_before_dark_min` minutes before lights-off."""
    m = float(hc.get("no_pulse_before_dark_min", 0) or 0)
    if m <= 0 or not r.get("lights_on", True):
        return False, ""
    nxt, now = r.get("next_flip"), r.get("now")
    if nxt is None or now is None:
        return False, ""
    if timedelta(0) <= nxt - now <= timedelta(minutes=m):
        return True, f"no pulse: within {m:g} min of lights-off at {nxt:%H:%M}"
    return False, ""


def updates_since(points, since_iso):
    """Count RH sensor history points strictly after the pulse time."""
    if not points or not since_iso:
        return 0
    try:
        t0 = datetime.fromisoformat(since_iso)
    except Exception:
        return 0
    return sum(1 for (ts, _v) in points if ts > t0)


def watch_cfg(c):
    fr = _fr_cfg(c)
    return float(fr.get("watch_min", 0) or 0), float(fr.get("watch_rh", fr["rh"])), float(fr.get("watch_poll_s", 30)), float(fr.get("watch_cycle_budget_min", 4.0))


def watch_should_return(recent_corrected, c):
    """In-cycle watch while the fan is below the floor: return when the median of the last 3 corrected RH readings
    reaches watch_rh. Times the single return write; it never adds writes."""
    _w, thr, _p, _b = watch_cfg(c)
    vals = [v for v in recent_corrected if v is not None][-3:]
    if len(vals) < 2:
        return False, ""
    m = float(median(vals))
    if m >= thr:
        return True, f"floor return (watch): RH median {m:.1f} of last {len(vals)} readings >= {thr:g}"
    return False, ""


def watch_should_release(recent_corrected, c):
    """2026-12-08 tune: in-cycle mirror of the floor-return watch. With the fan at the floor (1) and lights on, release
    (1 -> 0) as soon as the median of the last 3 corrected RH readings drops under floor_release.watch_rh (default rh 64).
    At fan 1 RH falls ~1-2 points/min, so the 5-min cycle alone let it crash to ~57 before the release. Off unless
    floor_release.watch is true."""
    fr = _frel_cfg(c)
    if not fr.get("enabled") or not fr.get("watch"):
        return False, ""
    thr = float(fr.get("watch_rh", fr["rh"]))
    vals = [v for v in recent_corrected if v is not None][-3:]
    if len(vals) < 2:
        return False, ""
    m = float(median(vals))
    if m < thr:
        return True, f"floor release (watch): RH median {m:.1f} of last {len(vals)} readings < {thr:g}"
    return False, ""
