#!/usr/bin/env python3
"""Per-tent exhaust/canopy response model: predict T/RH/VPD ~25 minutes ahead
and pick the legal ±1 (or hold) that best lands in the current stage bands.

The fitted coefficients live in response_models.json (written by fit_response.py).
This module never writes a tent device. Callers still apply all safety and rate
limits; forced safety moves (RH over cap, night over-venting, watchdog) win.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

DIR = Path.home() / "tentai"
MODEL_FILE = DIR / "response_models.json"
PRED_LOG = DIR / "predictions.csv"
HORIZON_MIN = 25
# Score scale: 1 F, 2.5 %RH, and 0.1 kPa are treated as similar misses.
W_TEMP, W_RH, W_VPD = 1.0, 2.5, 0.1
ACTION_COST = 0.05  # tiny tie-break so hold wins when the forecast is already in band
_CACHE = {"mtime": None, "data": None}


def load(path=None, force=False):
    path = Path(path) if path else MODEL_FILE
    if not path.exists():
        return None
    mtime = path.stat().st_mtime
    if not force and _CACHE["data"] is not None and _CACHE["mtime"] == mtime:
        return _CACHE["data"]
    try:
        data = json.loads(path.read_text())
    except Exception:
        return None
    _CACHE["mtime"] = mtime
    _CACHE["data"] = data
    return data


def mode_for(tent, cfg=None):
    """off / shadow / live. Missing file => off. Unknown tent => off."""
    cfg = cfg or {}
    raw = cfg.get("response_model")
    if isinstance(raw, dict):
        raw = raw.get(tent) or raw.get("mode")
    raw = (raw or "off")
    if isinstance(raw, bool):
        return "live" if raw else "off"
    raw = str(raw).strip().lower()
    if raw in ("live", "on", "apply"):
        return "live"
    if raw in ("shadow", "log", "preview"):
        return "shadow"
    return "off"


def horizon(data=None):
    data = data or load() or {}
    try:
        return int(data.get("horizon_min") or HORIZON_MIN)
    except Exception:
        return HORIZON_MIN


def _coeff(tent, period, output, data=None):
    data = data or load()
    if not data:
        return None
    block = ((data.get("tents") or {}).get(tent) or {}).get("by_period") or {}
    per = block.get(period) or block.get("day")
    if not per:
        return None
    c = per.get(output)
    if not c or c.get("n", 0) < 20:
        return None
    return c


def room_gap(t, rh, room):
    """Room (outside the tent) minus tent, as {'t': F, 'rh': %}. None if either side is missing."""
    if not room or t is None or rh is None:
        return None
    rt, rr = room.get("temp_f"), room.get("rh")
    try:
        if rt is None or rr is None:
            return None
        return {"t": float(rt) - float(t), "rh": float(rr) - float(rh)}
    except (TypeError, ValueError):
        return None


def predict_delta(tent, period, output, d_exh=0, d_can=0, drift=0.0, heater_high=False, data=None, gap=None):
    """Predicted change in `output` over the model horizon. gap = room minus tent (optional)."""
    c = _coeff(tent, period, output, data)
    if not c:
        return None
    d = (c.get("b0") or 0.0)
    d += (c.get("g_exh") or 0.0) * float(d_exh or 0)
    d += (c.get("g_can") or 0.0) * float(d_can or 0)
    d += (c.get("persist") or 0.0) * float(drift or 0)
    d += (c.get("g_heater") or 0.0) * (1.0 if heater_high else 0.0)
    if gap:
        d += (c.get("g_room_t") or 0.0) * (gap["t"] - (c.get("m_room_t") or 0.0))
        d += (c.get("g_room_rh") or 0.0) * (gap["rh"] - (c.get("m_room_rh") or 0.0))
    return d


def predict_state(tent, period, t, rh, vpd, d_exh=0, d_can=0, drift=None, heater_high=False, data=None, room=None):
    """Return {temp_f, rh, vpd} predicted at +horizon, or None if the model is missing.
    room = optional {'temp_f', 'rh'} of the air OUTSIDE the tent (controller built-in sensor)."""
    drift = drift or {}
    gap = room_gap(t, rh, room)
    out = {}
    for name, cur in (("temp_f", t), ("rh", rh), ("vpd", vpd)):
        if cur is None:
            out[name] = None
            continue
        d = predict_delta(tent, period, name, d_exh, d_can, drift.get(name, 0.0), heater_high, data, gap)
        if d is None:
            return None
        out[name] = cur + d
    return out


def band_miss(v, lo, hi):
    if v is None or lo is None or hi is None:
        return 0.0
    if v < lo:
        return lo - v
    if v > hi:
        return v - hi
    return 0.0


def score(pred, targets):
    """Lower is better. 0 means every predicted value is inside its band."""
    if not pred or not targets:
        return None
    td = targets.get("temp") or targets.get("temp_day") or targets.get("tgt")
    rh = targets.get("rh")
    vpd = targets.get("vpd")
    if not td or not rh:
        return None
    st = band_miss(pred.get("temp_f"), td[0], td[1]) / W_TEMP
    sr = band_miss(pred.get("rh"), rh[0], rh[1]) / W_RH
    sv = band_miss(pred.get("vpd"), vpd[0], vpd[1]) / W_VPD if vpd else 0.0
    return st * st + sr * sr + sv * sv


def choose(tent, period, t, rh, vpd, legal, targets, drift=None, heater_high=False,
           exhaust=None, canopy=None, data=None, room=None):
    """legal: iterable of ('hold'|'up'|'down', d_exh, d_can). Returns (action, d_exh, d_can, pred, sc, why) or None."""
    data = data or load()
    if not data:
        return None
    best = None
    lines = []
    for item in legal:
        if len(item) == 2:
            action, d_exh = item
            d_can = 0
        else:
            action, d_exh, d_can = item
        pred = predict_state(tent, period, t, rh, vpd, d_exh, d_can, drift, heater_high, data, room=room)
        if pred is None:
            continue
        sc = score(pred, targets)
        if sc is None:
            continue
        sc += ACTION_COST * (abs(d_exh) + abs(d_can))
        lines.append((action, d_exh, d_can, pred, sc))
        if best is None or sc < best[4] - 1e-12:
            best = (action, d_exh, d_can, pred, sc)
    if best is None:
        return None
    action, d_exh, d_can, pred, sc = best
    _f = lambda v, spec: "n/a" if v is None else format(v, spec)   # a predicted channel can be None (missing input)
    why = (f"mpc {action} for +{horizon(data)}m: "
           f"T {_f(pred['temp_f'], '.1f')}F, RH {_f(pred['rh'], '.1f')}%, VPD {_f(pred['vpd'], '.2f')} (score {sc:.3f})")
    return action, d_exh, d_can, pred, sc, why, lines


def drift_from_trends(tr, minutes=15):
    """Convert loop/tent2x2 trend slopes (units per 15 min) into a horizon-length pre-trend."""
    tr = tr or {}
    scale = HORIZON_MIN / float(minutes or 15)
    def _v(*keys):
        for k in keys:
            if tr.get(k) is not None:
                try:
                    return float(tr[k]) * scale
                except (TypeError, ValueError):
                    return 0.0
        return 0.0
    return {"temp_f": _v("temp", "temp_f", "t"), "rh": _v("rh"), "vpd": _v("vpd")}


def targets_from_ai(targets, period):
    """Normalize loop.TARGETS or a climate dict to {temp, rh, vpd}."""
    if not targets:
        return None
    if "temp" in targets and "rh" in targets and not any(k in targets for k in ("day", "temp_day")):
        return {"temp": tuple(targets["temp"]), "rh": tuple(targets["rh"]),
                "vpd": tuple(targets["vpd"]) if targets.get("vpd") else None}
    period = period or "day"
    temp = None
    if period in targets and isinstance(targets[period], dict):
        temp = targets[period].get("temp")
    temp = temp or targets.get("temp_day") if period == "day" else targets.get("temp_night")
    if not temp and "day" in targets:
        temp = (targets.get("day") or {}).get("temp")
    rh = targets.get("rh")
    vpd = targets.get("vpd")
    if not temp or not rh:
        return None
    return {"temp": tuple(temp), "rh": tuple(rh), "vpd": tuple(vpd) if vpd else None}


def fmt_pred(pred):
    if not pred:
        return "n/a"
    t, rh, vpd = pred.get("temp_f"), pred.get("rh"), pred.get("vpd")
    return (f"T {t:.1f}F" if t is not None else "T n/a") + f", RH {rh:.1f}%" + (f", VPD {vpd:.2f}" if vpd is not None else "")


def append_pred(row):
    """Append one shadow/live prediction row. Never raises."""
    try:
        PRED_LOG.parent.mkdir(parents=True, exist_ok=True)
        new = not PRED_LOG.exists()
        with PRED_LOG.open("a") as f:
            if new:
                f.write("ts,tent,mode,period,rule,mpc,d_exh,d_can,rule_score,mpc_score,t,rh,vpd,pred_t,pred_rh,pred_vpd,why\n")
            def q(v):
                if v is None:
                    return ""
                return str(v).replace(",", ";")
            keys = ["ts","tent","mode","period","rule","mpc","d_exh","d_can","rule_score","mpc_score",
                    "t","rh","vpd","pred_t","pred_rh","pred_vpd","why"]
            f.write(",".join(q(row.get(k)) for k in keys) + "\n")
    except Exception:
        pass


def safety_forced(why):
    why = (why or "").lower()
    return ("over cap" in why) or ("over-venting" in why) or ("watchdog" in why)


def advise(tent, mode, period, t, rh, vpd, rule, rule_why, legal, targets, drift=None, heater_high=False, ts=None,
           room=None):
    """Shadow or live advice. Returns (action or None, info dict).

    action is None unless mode is live and the choice is not safety-forced.
    info is always filled when a model is present, for logging.
    """
    info = {"mode": mode, "rule": rule, "mpc": rule, "forced": safety_forced(rule_why),
            "rule_score": None, "mpc_score": None, "pred": None, "why": "", "d_exh": 0, "d_can": 0}
    if mode == "off":
        return None, info
    data = load()
    if not data:
        info["why"] = "no response model file"
        return None, info
    if info["forced"]:
        info["why"] = "safety forced; mpc will not override"
        append_pred({"ts": ts, "tent": tent, "mode": mode, "period": period, "rule": rule, "mpc": rule,
                     "why": info["why"], "t": t, "rh": rh, "vpd": vpd})
        return None, info
    picked = choose(tent, period, t, rh, vpd, legal, targets, drift, heater_high, data=data, room=room)
    if not picked:
        info["why"] = "mpc had no legal scored action"
        return None, info
    action, d_exh, d_can, pred, sc, why, lines = picked
    rule_de = 0 if rule == "hold" else (1 if rule == "up" else -1 if rule == "down" else 0)
    rule_pred = predict_state(tent, period, t, rh, vpd, rule_de, 0, drift, heater_high, data, room=room)
    info.update({"mpc": action, "d_exh": d_exh, "d_can": d_can, "pred": pred, "mpc_score": sc,
                 "rule_score": score(rule_pred, targets) if rule_pred else None, "why": why})
    append_pred({
        "ts": ts, "tent": tent, "mode": mode, "period": period, "rule": rule, "mpc": action,
        "d_exh": d_exh, "d_can": d_can, "rule_score": info["rule_score"], "mpc_score": sc,
        "t": t, "rh": rh, "vpd": vpd,
        "pred_t": pred.get("temp_f") if pred else None,
        "pred_rh": pred.get("rh") if pred else None,
        "pred_vpd": pred.get("vpd") if pred else None,
        "why": why,
    })
    if mode == "live" and action != rule:
        return action, info
    return None, info
