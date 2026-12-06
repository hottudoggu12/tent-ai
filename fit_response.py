#!/usr/bin/env python3
"""Fit per-tent fan-response models from 4x4 cloud and 2x2 BLE history,
backtest them against persistence and against the current rule policy, and
write response_models.json plus history/response_backtest.txt.

Does not talk to Home Assistant or write devices.
"""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path.home() / "tentai"))
import loop as L
import stages
import tent2x2 as T
import response_model as RM
import history_cols as HC

TZ = ZoneInfo("America/New_York")
HIST = Path.home() / "tentai" / "history"
OUT_JSON = Path.home() / "tentai" / "response_models.json"
OUT_TXT = HIST / "response_backtest.txt"
VARIANT = "probe_room"  # headline | probe | probe_room (set by --variant)
HORIZON = 25
PRE = 20
HEATER_HIGH = 6.0


def parse_et(s):
    s = (s or "").strip()
    if "T" in s:
        return datetime.fromisoformat(s).astimezone(TZ)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=TZ)
        except ValueError:
            pass
    raise ValueError(s)


def fnum(x):
    if x in ("", None):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def lstsq(X, y, ridge=1e-6, w=None):
    """Solve min ||Xb - y|| via ridge-normal equations. Pure Python. Optional per-row weights."""
    n = len(y)
    if n == 0 or not X or len(X[0]) == 0:
        return None
    k = len(X[0])
    xtx = [[0.0] * k for _ in range(k)]
    xty = [0.0] * k
    for idx, (row, yi) in enumerate(zip(X, y)):
        if yi is None or any(v is None or (isinstance(v, float) and math.isnan(v)) for v in row):
            continue
        wi = 1.0 if not w else float(w[idx])
        if wi <= 0:
            continue
        for i in range(k):
            xty[i] += wi * row[i] * yi
            xi = row[i]
            for j in range(i, k):
                xtx[i][j] += wi * xi * row[j]
    for i in range(k):
        for j in range(i):
            xtx[i][j] = xtx[j][i]
        xtx[i][i] += ridge
    # Gaussian elimination with partial pivot
    A = [xtx[i][:] + [xty[i]] for i in range(k)]
    for i in range(k):
        piv = max(range(i, k), key=lambda r: abs(A[r][i]))
        if abs(A[piv][i]) < 1e-12:
            return None
        A[i], A[piv] = A[piv], A[i]
        div = A[i][i]
        for j in range(i, k + 1):
            A[i][j] /= div
        for r in range(k):
            if r == i:
                continue
            fac = A[r][i]
            for j in range(i, k + 1):
                A[r][j] -= fac * A[i][j]
    return [A[i][k] for i in range(k)]


def mae(pairs):
    xs = [abs(a - b) for a, b in pairs if a is not None and b is not None]
    return (sum(xs) / len(xs)) if xs else None, len(xs)


def _on01(v):
    if v in (None, ""):
        return None
    if v in (1, "1", True, "on"):
        return 1.0
    if v in (0, "0", False, "off"):
        return 0.0
    n = fnum(v)
    return None if n is None else (1.0 if n > 0 else 0.0)


def load_4x4(path, variant=None):
    """variant: headline = old (WRONG: controller built-in sensor, outside the tent);
    probe = in-tent probe only; probe_room = in-tent probe plus room air as a feature.
    Accepts the cloud extract or history/clean/tent_4x4.csv. Optional light_on / heater_on / dehu_on
    and soil_* columns are loaded as features for later model work when present (older rows may be
    blank). They are not used in the current fit and never drive actuation."""
    variant = variant or VARIANT
    ts, T, RH, VPD, P1, P2, P3, P5, RT, RRH = [], [], [], [], [], [], [], [], [], []
    LON, HON, DON = [], [], []
    SOIL_4 = ("soil_plant_a_moisture_pct", "soil_plant_a_temp_f", "soil_plant_a_battery_pct")
    soil = {k: [] for k in SOIL_4}
    with open(path, newline="") as f:
        rdr = csv.DictReader(f)
        fields = set(rdr.fieldnames or [])
        is_clean = "tent_temp_f" in fields
        for row in rdr:
            ts.append(parse_et(row.get("ts_local_et") or row.get("timestamp_et") or ""))
            for k in SOIL_4:
                soil[k].append(fnum(row.get(k)) if k in fields else None)
            if is_clean:
                T.append(fnum(row.get("tent_temp_f")))
                RH.append(fnum(row.get("tent_rh_pct")))
                VPD.append(fnum(row.get("tent_vpd_kpa")))
                RT.append(fnum(row.get("room_temp_f")))
                RRH.append(fnum(row.get("room_rh_pct")))
                P1.append(fnum(row.get("out1_light_speed") or row.get("port1_speed")))
                P2.append(fnum(row.get("out2_exhaust_speed") or row.get("port2_speed")))
                P3.append(fnum(row.get("out3_heater_speed") or row.get("port3_speed")))
                P5.append(fnum(row.get("out5_canopy_fan_speed") or row.get("port5_speed")))
                LON.append(_on01(row.get("light_on") or row.get("lights_on") or P1[-1]))
                HON.append(_on01(row.get("heater_on") or P3[-1]))
                DON.append(_on01(row.get("dehu_on") or row.get("out4_dehum_speed")))
            else:
                if variant == "headline":
                    T.append(fnum(row.get("temperature_f")))
                    RH.append(fnum(row.get("humidity_pct")))
                    VPD.append(fnum(row.get("vpd_kpa")))
                else:
                    t, rh, v, _port = HC.tent_probe(row)
                    T.append(t); RH.append(rh); VPD.append(v)
                rt, rrh, _rv = HC.room(row)
                RT.append(rt); RRH.append(rrh)
                P1.append(fnum(row.get("port1_speed")))
                P2.append(fnum(row.get("port2_speed")))
                P3.append(fnum(row.get("port3_speed")))
                P5.append(fnum(row.get("port5_speed")))
                LON.append(_on01(row.get("light_on") or P1[-1]))
                HON.append(_on01(row.get("heater_on") or P3[-1]))
                DON.append(_on01(row.get("dehu_on") or row.get("port4_speed")))
    use_room = variant == "probe_room"
    out = {"tent": "4x4", "ts": ts, "temp_f": T, "rh": RH, "vpd": VPD,
            "p1": P1, "exh": P2, "heater": P3, "can": P5, "variant": variant,
            "room_t": RT if use_room else None, "room_rh": RRH if use_room else None,
            "light_on": LON, "heater_on": HON, "dehu_on": DON}
    out.update(soil)
    return out


def load_2x2(path):
    ts, T, RH, VPD, EX, CAN = [], [], [], [], [], []
    SOIL_2 = ("soil_plant_b_moisture_pct", "soil_plant_b_temp_f", "soil_plant_b_battery_pct",
              "soil_plant_c_moisture_pct", "soil_plant_c_temp_f", "soil_plant_c_battery_pct")
    soil = {k: [] for k in SOIL_2}
    with open(path, newline="") as f:
        rdr = csv.DictReader(f)
        fields = set(rdr.fieldnames or [])
        is_clean = "tent_temp_f" in fields
        for row in rdr:
            for k in SOIL_2:
                soil[k].append(fnum(row.get(k)) if k in fields else None)
            if is_clean:
                ts.append(parse_et(row.get("ts_local_et") or ""))
                T.append(fnum(row.get("tent_temp_f")))
                RH.append(fnum(row.get("tent_rh_pct")))
                VPD.append(fnum(row.get("tent_vpd_kpa")))
                EX.append(fnum(row.get("exhaust_speed") or row.get("p1_fan")))
                CAN.append(fnum(row.get("other_port_speed") or row.get("p2_fan")))
            else:
                ts.append(parse_et(row["timestamp_et"]))
                T.append(fnum(row.get("temp_f")))
                RH.append(fnum(row.get("rh")))
                VPD.append(fnum(row.get("vpd")))
                EX.append(fnum(row.get("p1_fan")))
                CAN.append(fnum(row.get("p2_fan")))
    out = {"tent": "2x2", "ts": ts, "temp_f": T, "rh": RH, "vpd": VPD,
            "p1": None, "exh": EX, "heater": None, "can": CAN, "room_t": None, "room_rh": None}
    out.update(soil)
    return out


def period_of(tent, tsi, p1):
    if tent == "4x4":
        if p1 is not None:
            return "day" if p1 > 0 else "night"
        return "day" if (tsi.hour >= 17 or tsi.hour < 5) else "night"
    # 2x2 lights 05:00-23:00
    return "day" if 5 <= tsi.hour < 23 else "night"


def index_by_minute(d):
    """Map epoch-minute -> row index for near-exact horizon lookup."""
    m = {}
    for i, t in enumerate(d["ts"]):
        key = int(t.timestamp() // 60)
        m[key] = i
    return m


def at_offset(d, idx, minutes, imap):
    key = int(d["ts"][idx].timestamp() // 60) + minutes
    j = imap.get(key)
    if j is None:
        j = imap.get(key - 1) or imap.get(key + 1)
    return j


def unchanged(series, i, j, tol=0.1):
    if series is None:
        return True
    a, b = series[i], series[j]
    if a is None or b is None:
        return False
    return abs(a - b) <= tol


def collect_events(d, imap):
    """Isolated ±1 (or ±2) fan steps held for the horizon, plus hold samples."""
    tent = d["tent"]
    n = len(d["ts"])
    events = []
    last_hold_bucket = None
    for i in range(1, n):
        if d["temp_f"][i] is None or d["rh"][i] is None:
            continue
        j = at_offset(d, i, HORIZON, imap)
        p = at_offset(d, i, -PRE, imap)
        if j is None or p is None:
            continue
        if d["temp_f"][j] is None or d["rh"][j] is None or d["temp_f"][p] is None:
            continue
        # lights / heater must be stable across the horizon (and the pre window)
        if d["p1"] is not None and not (unchanged(d["p1"], i, j) and unchanged(d["p1"], p, i)):
            continue
        if d["heater"] is not None and not (unchanged(d["heater"], i, j, tol=0.6) and unchanged(d["heater"], p, i, tol=0.6)):
            continue
        exh0, exh1 = d["exh"][i - 1], d["exh"][i]
        can0 = d["can"][i - 1] if d["can"] else None
        can1 = d["can"][i] if d["can"] else None
        if exh1 is None:
            continue
        d_exh = 0.0 if exh0 is None else exh1 - exh0
        d_can = 0.0 if (can0 is None or can1 is None) else can1 - can0
        # hold the new levels through the horizon
        if not unchanged(d["exh"], i, j):
            continue
        if d["can"] is not None and can1 is not None and not unchanged(d["can"], i, j):
            continue
        kind = "hold"
        if abs(d_exh) >= 0.5 and abs(d_can) < 0.5:
            kind = "exh"
        elif abs(d_can) >= 0.5 and abs(d_exh) < 0.5:
            kind = "can"
        elif abs(d_exh) >= 0.5 and abs(d_can) >= 0.5:
            kind = "both"
        else:
            # subsample holds: one per 20 min
            bucket = int(d["ts"][i].timestamp() // (PRE * 60))
            if bucket == last_hold_bucket:
                continue
            last_hold_bucket = bucket
            # also require no change in the pre window so drift is clean
            if not unchanged(d["exh"], p, i):
                continue
            if d["can"] is not None and not unchanged(d["can"], p, i):
                continue
        if kind in ("exh", "can", "both") and max(abs(d_exh), abs(d_can)) > 3:
            continue  # skip huge jumps
        per = period_of(tent, d["ts"][i], d["p1"][i] if d["p1"] is not None else None)
        heat = d["heater"][i] if d["heater"] is not None else None
        rdT = rdRH = None
        if d.get("room_t") is not None and d["room_t"][i] is not None and d["room_rh"][i] is not None:
            rdT = d["room_t"][i] - d["temp_f"][i]      # room minus tent, F
            rdRH = d["room_rh"][i] - d["rh"][i]        # room minus tent, % RH
        ev = {
            "rdT": rdT, "rdRH": rdRH,
            "i": i, "j": j, "p": p, "ts": d["ts"][i], "kind": kind, "period": per,
            "d_exh": d_exh, "d_can": d_can,
            "exh": exh1, "can": can1,
            "heater_high": bool(heat is not None and heat >= HEATER_HIGH),
            "heater": heat,
            "t": d["temp_f"][i], "rh": d["rh"][i], "vpd": d["vpd"][i],
            "dT": d["temp_f"][j] - d["temp_f"][i],
            "dRH": d["rh"][j] - d["rh"][i],
            "dVPD": None if (d["vpd"][i] is None or d["vpd"][j] is None) else d["vpd"][j] - d["vpd"][i],
            "driftT": d["temp_f"][i] - d["temp_f"][p],
            "driftRH": d["rh"][i] - d["rh"][p],
            "driftVPD": None if (d["vpd"][i] is None or d["vpd"][p] is None) else d["vpd"][i] - d["vpd"][p],
        }
        events.append(ev)
    return events


def fit_period(events, tent):
    """Fit each output in this period's event list. Returns coeff dict."""
    out = {}
    names = (("temp_f", "dT", "driftT"), ("rh", "dRH", "driftRH"), ("vpd", "dVPD", "driftVPD"))
    has_heater = tent == "4x4"
    has_can = True
    rooms = [e for e in events if e.get("rdT") is not None]
    m_rt = sum(e["rdT"] for e in rooms) / len(rooms) if rooms else 0.0
    m_rr = sum(e["rdRH"] for e in rooms) / len(rooms) if rooms else 0.0
    use_room = len(rooms) >= 30 and len(rooms) == len(events)
    for out_name, ykey, dkey in names:
        X, y, wts = [], [], []
        for ev in events:
            yi = ev[ykey]
            if yi is None:
                continue
            # [b0, d_exh, d_can, persist*drift, heater_high, room_T_gap, room_RH_gap]
            # room gaps are centered on the training mean, so a missing room reading adds 0.
            row = [1.0, ev["d_exh"], ev["d_can"] if has_can else 0.0,
                   ev[dkey] if ev[dkey] is not None else 0.0,
                   1.0 if (has_heater and ev["heater_high"]) else 0.0,
                   (ev["rdT"] - m_rt) if use_room else 0.0,
                   (ev["rdRH"] - m_rr) if use_room else 0.0]
            X.append(row)
            y.append(yi)
            wts.append(float(ev.get("weight") or 1.0))
        beta = lstsq(X, y, w=wts) if len(y) >= 30 else None
        c = {"n": len(y), "b0": 0.0, "g_exh": 0.0, "g_can": 0.0, "persist": 0.0, "g_heater": 0.0,
             "g_room_t": 0.0, "g_room_rh": 0.0, "m_room_t": round(m_rt, 4), "m_room_rh": round(m_rr, 4)}
        if beta:
            (c["b0"], c["g_exh"], c["g_can"], c["persist"], c["g_heater"],
             c["g_room_t"], c["g_room_rh"]) = (round(v, 6) for v in beta)
        # in-sample mae
        if beta:
            pred = [sum(b * x for b, x in zip(beta, row)) for row in X]
            err = [abs(a - b) for a, b in zip(pred, y)]
            c["fit_mae"] = round(sum(err) / len(err), 4)
        out[out_name] = c
    return out


def apply_coeff(c, ev, ykey, dkey):
    if ev[ykey] is None:
        return None
    drift = ev[dkey] if ev[dkey] is not None else 0.0
    v = (c.get("b0") or 0) + (c.get("g_exh") or 0) * ev["d_exh"] + (c.get("g_can") or 0) * ev["d_can"] + \
        (c.get("persist") or 0) * drift + (c.get("g_heater") or 0) * (1.0 if ev["heater_high"] else 0.0)
    if ev.get("rdT") is not None:
        v += (c.get("g_room_t") or 0) * (ev["rdT"] - (c.get("m_room_t") or 0)) + \
             (c.get("g_room_rh") or 0) * (ev["rdRH"] - (c.get("m_room_rh") or 0))
    return v


def model_mae(events, by_period):
    acc = {k: [] for k in ("temp_f", "rh", "vpd")}
    persist = {k: [] for k in acc}
    zero = {k: [] for k in acc}
    keymap = {"temp_f": ("dT", "driftT"), "rh": ("dRH", "driftRH"), "vpd": ("dVPD", "driftVPD")}
    for ev in events:
        per = by_period.get(ev["period"]) or {}
        for name, (ykey, dkey) in keymap.items():
            if ev[ykey] is None:
                continue
            c = per.get(name)
            if not c:
                continue
            pr = apply_coeff(c, ev, ykey, dkey)
            acc[name].append((pr, ev[ykey]))
            # persistence: next change ≈ pre-window change scaled to horizon
            scale = HORIZON / PRE
            persist[name].append(((ev[dkey] or 0.0) * scale, ev[ykey]))
            zero[name].append((0.0, ev[ykey]))
    def pack(d):
        out = {}
        for k, pairs in d.items():
            m, n = mae(pairs)
            out[k] = {"mae": None if m is None else round(m, 4), "n": n}
        return out
    return {"model": pack(acc), "persist": pack(persist), "zero": pack(zero)}


def beats_persist(report):
    """True if model MAE is lower than persistence for temp and RH (VPD optional)."""
    ok = True
    details = {}
    for k in ("temp_f", "rh"):
        m = (report["model"].get(k) or {}).get("mae")
        p = (report["persist"].get(k) or {}).get("mae")
        z = (report["zero"].get(k) or {}).get("mae")
        base = p
        # also require not worse than the stronger of persist/zero
        if p is not None and z is not None:
            base = min(p, z)
        details[k] = {"model": m, "baseline": base}
        if m is None or base is None or m >= base - 1e-6:
            ok = False
    return ok, details


# ---------- policy backtest ----------
def status_of(t, rh, vpd, tgt_temp, rhb, vpdb):
    st_ = lambda v, rg, db: None if v is None else ("low" if v < rg[0] - db else "high" if v > rg[1] + db else "ok")
    return {"temp": st_(t, tgt_temp, 0.3), "rh": st_(rh, rhb, 1.0),
            "vpd": st_(vpd, vpdb, 0.03) if vpd is not None else "ok"}


def legal_4x4(r, st, rule_action, rule_why):
    """Actions the current safety stack would allow, plus hold. Forced safety is tagged."""
    forced = RM.safety_forced(rule_why)
    out = [("hold", 0, 0)]
    if forced:
        if rule_action in ("up", "down"):
            de = 1 if rule_action == "up" else -1
            return [(rule_action, de, 0)], True
        return out, True
    for a, de in (("up", 1), ("down", -1)):
        nv, note = L.check_limit(2, a, r, st)
        if nv is not None:
            out.append((a, de, 0))
        elif note and "outside" in note:
            nv5, note5 = L.check_limit(5, a, r, st)
            if nv5 is not None:
                out.append((a + "_p5", 0, de))
    return out, False


def legal_2x2(r, st, c, rule_action, rule_why):
    forced = RM.safety_forced(rule_why)
    out = [("hold", 0, 0)]
    if forced:
        if rule_action in ("up", "down"):
            de = 1 if rule_action == "up" else -1
            return [(rule_action, de, 0)], True
        return out, True
    for a, de in (("up", 1), ("down", -1)):
        nv, note = T.check_limit(a, r, st, c)
        if nv is not None:
            out.append((a, de, 0))
    return out, False


def realized_at(d, imap, i, targets):
    j = at_offset(d, i, HORIZON, imap)
    if j is None or d["temp_f"][j] is None or d["rh"][j] is None:
        return None, None
    pred = {"temp_f": d["temp_f"][j], "rh": d["rh"][j], "vpd": d["vpd"][j]}
    return pred, RM.score(pred, targets)


def policy_backtest(d, imap, by_period, start, end):
    tent = d["tent"]
    L.apply_stage("flower_1_4")
    C = T.cfg()
    st = {"hist": []}
    last_keep = None
    n = agree = disagree = forced_n = 0
    rule_pred_sum = mpc_pred_sum = 0.0
    rule_real_sum = mpc_real_sum = 0.0
    rule_real_n = mpc_real_n = 0
    hist_vs = defaultdict(int)
    rows_used = 0
    # walk 5-min like the timer
    for i, tsi in enumerate(d["ts"]):
        if tsi < start or tsi > end:
            continue
        if last_keep and (tsi - last_keep) < timedelta(minutes=5):
            continue
        if d["temp_f"][i] is None or d["rh"][i] is None or d["exh"][i] is None:
            continue
        last_keep = tsi
        rows_used += 1
        per = period_of(tent, tsi, d["p1"][i] if d["p1"] is not None else None)
        # pre-trend as 15-min slope from PRE window
        p = at_offset(d, i, -PRE, imap)
        tr = {}
        if p is not None and d["temp_f"][p] is not None:
            scale = 15.0 / PRE
            tr = {"temp": (d["temp_f"][i] - d["temp_f"][p]) * scale,
                  "rh": (d["rh"][i] - d["rh"][p]) * scale,
                  "vpd": None if (d["vpd"][i] is None or d["vpd"][p] is None) else (d["vpd"][i] - d["vpd"][p]) * scale}
        if tent == "4x4":
            tgt = L.TARGETS[per]["temp"]
            rhb, vpdb = L.TARGETS["rh"], L.TARGETS["vpd"]
            p2, p5 = d["exh"][i], (d["can"][i] if d["can"][i] is not None else 3)
            p3 = d["heater"][i] if d["heater"] is not None else 0
            r = {
                "now": tsi, "period": per, "lights_on": per == "day",
                "last_flip": tsi - timedelta(hours=3),
                "tgt": tgt, "stage": "flower_1_4",
                "t": d["temp_f"][i], "rh": d["rh"][i], "vpd": d["vpd"][i], "co2": 500,
                "ctl": {2: {"mode": "On", "on_power": p2, "cur": p2},
                        5: {"mode": "On", "on_power": p5, "cur": p5}},
                "heater": {"on": p3 is not None and p3 > 0, "power": p3},
            }
            r["status"] = status_of(r["t"], r["rh"], r["vpd"], tgt, rhb, vpdb)
            plan, _ = L.decide(r, tr, st)
            rule, why = plan[2]
            legal, forced = legal_4x4(r, st, rule, why)
            targets = {"temp": tgt, "rh": rhb, "vpd": vpdb}
            heater_high = bool(p3 is not None and p3 >= HEATER_HIGH)
        else:
            cl = T.climate(C)
            tgt = cl["temp_day"] if per == "day" else cl["temp_night"]
            rhb, vpdb = cl["rh"], cl["vpd"]
            setting = d["exh"][i]
            r = {
                "now": tsi, "period": per, "lights_on": per == "day",
                "last_flip": tsi - timedelta(hours=3),
                "prev_flip": tsi - timedelta(hours=6),
                "next_flip": tsi + timedelta(hours=6),
                "tgt": tgt,
                "bands": {"rh": rhb, "vpd": vpdb, "temp_day": cl["temp_day"], "temp_night": cl["temp_night"]},
                "t": d["temp_f"][i], "rh": d["rh"][i], "vpd": d["vpd"][i],
                "setting": setting, "fan": setting, "ctl_mode": "on",
                "h": {"level": 0, "mode": "manual", "avail": True, "conn": "on", "water": 50, "water_warn": False, "entity": True},
            }
            r["status"] = status_of(r["t"], r["rh"], r["vpd"], tgt, rhb, vpdb)
            a, why, _ = T.decide(r, tr, C)
            a, why = T.coordinate_fan(a, why, r, C, st)
            rule, why = a, why
            legal, forced = legal_2x2(r, st, C, rule, why)
            targets = {"temp": tgt, "rh": rhb, "vpd": vpdb}
            heater_high = False
        drift = RM.drift_from_trends(tr, 15)
        room = None
        if d.get("room_t") is not None and d["room_t"][i] is not None and d["room_rh"][i] is not None:
            room = {"temp_f": d["room_t"][i], "rh": d["room_rh"][i]}
        # predicted scores
        rule_de = 0 if rule == "hold" else (1 if rule == "up" else -1)
        # Use module cache? We pass a synthetic data wrapper:
        data = {"tents": {tent: {"by_period": by_period}}, "horizon_min": HORIZON}
        rule_pred = RM.predict_state(tent, per, d["temp_f"][i], d["rh"][i], d["vpd"][i],
                                    rule_de, 0, drift, heater_high, data, room=room)
        rule_sc = RM.score(rule_pred, targets) if rule_pred else None
        picked = RM.choose(tent, per, d["temp_f"][i], d["rh"][i], d["vpd"][i], legal, targets,
                           drift, heater_high, data=data, room=room)
        if picked is None or rule_sc is None:
            continue
        mpc, de, dc, mpc_pred, mpc_sc, why_m, _ = picked
        if forced:
            mpc, de, dc, mpc_sc = rule, rule_de, 0, rule_sc
            forced_n += 1
        n += 1
        rule_pred_sum += rule_sc
        mpc_pred_sum += mpc_sc
        if mpc == rule or (mpc.startswith(rule) if isinstance(mpc, str) else False):
            agree += 1
        else:
            disagree += 1
        # historical actual step over the next minute (what the tent really did)
        hist_de = 0
        if i + 1 < len(d["exh"]) and d["exh"][i + 1] is not None and d["exh"][i] is not None:
            # use change from now to now+5 min if available, else next minute
            j5 = at_offset(d, i, 5, imap) or (i + 1)
            if d["exh"][j5] is not None:
                delta = d["exh"][j5] - d["exh"][i]
                if delta >= 0.5:
                    hist_de = 1
                elif delta <= -0.5:
                    hist_de = -1
        hist_vs[(rule, mpc, hist_de)] += 1
        real, real_sc = realized_at(d, imap, i, targets)
        if real_sc is None:
            continue
        # matched-action realized error: history followed this policy's exhaust move
        if hist_de == rule_de:
            rule_real_sum += real_sc
            rule_real_n += 1
        if hist_de == de:
            mpc_real_sum += real_sc
            mpc_real_n += 1
        # keep rate limits modestly honest: if rule/mpc wanted a step, record it as if applied when we would
        if rule in ("up", "down") and tent == "4x4":
            nv, note = L.check_limit(2, rule, r, st)
            if nv is not None:
                st.setdefault("hist", []).append({"ts": tsi.isoformat(), "port": 2, "dir": rule, "from": d["exh"][i], "to": nv})
                st["last_change_p2"] = tsi.isoformat()
                st["hist"] = [h for h in st["hist"] if tsi - datetime.fromisoformat(h["ts"]) < timedelta(hours=24)]
        elif rule in ("up", "down") and tent == "2x2":
            nv, note = T.check_limit(rule, r, st, C)
            if nv is not None:
                st.setdefault("hist", []).append({"ts": tsi.isoformat(), "dir": rule, "from": d["exh"][i], "to": nv})
                st["last_change"] = tsi.isoformat()
                st["hist"] = [h for h in st["hist"] if tsi - datetime.fromisoformat(h["ts"]) < timedelta(hours=24)]
    def avg(s, k):
        return None if k == 0 else round(s / k, 4)
    return {
        "samples": rows_used, "scored": n, "agree": agree, "disagree": disagree, "forced": forced_n,
        "agree_rate": None if n == 0 else round(agree / n, 3),
        "rule_pred_score": avg(rule_pred_sum, n),
        "mpc_pred_score": avg(mpc_pred_sum, n),
        "rule_realized_matched": avg(rule_real_sum, rule_real_n),
        "rule_realized_n": rule_real_n,
        "mpc_realized_matched": avg(mpc_real_sum, mpc_real_n),
        "mpc_realized_n": mpc_real_n,
    }


def go_live_ok(model_beats, policy):
    if not model_beats:
        return False, "model does not beat persistence/zero on held-out temp and RH"
    rp, mp = policy.get("rule_pred_score"), policy.get("mpc_pred_score")
    if rp is None or mp is None or policy.get("scored", 0) < 50:
        return False, "not enough scored policy samples"
    if mp > rp * 0.95:  # need at least a 5% predicted-score improvement
        return False, f"predicted score not clearly better (mpc {mp} vs rules {rp})"
    # realized matched should not be clearly worse when sample is large enough
    rr, mr = policy.get("rule_realized_matched"), policy.get("mpc_realized_matched")
    rn, mn = policy.get("rule_realized_n") or 0, policy.get("mpc_realized_n") or 0
    if rn >= 40 and mn >= 40 and mr is not None and rr is not None and mr > rr * 1.10:
        return False, f"realized matched error worse for mpc ({mr} vs rules {rr})"
    return True, "held-out model beats baseline and mpc predicted score is at least 5% better"


def describe_gains(by_period):
    lines = []
    for per, block in by_period.items():
        bits = []
        for name, label in (("temp_f", "T"), ("rh", "RH"), ("vpd", "VPD")):
            c = block.get(name) or {}
            rm = ""
            if c.get("g_room_t") or c.get("g_room_rh"):
                rm = f", per +1F room-tent gap {c.get('g_room_t', 0):+.3f}, per +1% RH gap {c.get('g_room_rh', 0):+.3f}"
            bits.append(f"{label} exh+1 {c.get('g_exh', 0):+.3f}, can+1 {c.get('g_can', 0):+.3f}{rm} (n={c.get('n', 0)})")
        lines.append(f"  {per}: " + "; ".join(bits))
    return "\n".join(lines)


def split_events(events, cut):
    train = [e for e in events if e["ts"] < cut]
    test = [e for e in events if e["ts"] >= cut]
    return train, test



def _attach_grade_weights(events, tent):
    """Use graded decision outcomes as sample weights. Missing grades stay weight 1. Shadow only."""
    if not tent or not events:
        return
    try:
        sys.path.insert(0, str(Path.home() / "tentai" / "tools"))
        import grade_decisions as G
        path = Path.home() / "tentai" / "history" / "grades" / f"graded_{tent}.csv"
        grades = G.load_grades(path)
    except Exception:
        return
    if not grades:
        return
    # index by epoch-minute
    by = {}
    for g in grades:
        ts = g.get("_ts")
        if ts is None:
            continue
        by[int(ts.timestamp() // 60)] = g
    for ev in events:
        key = int(ev["ts"].timestamp() // 60)
        g = by.get(key) or by.get(key - 1) or by.get(key + 1) or by.get(key - 2) or by.get(key + 2)
        if g:
            ev["weight"] = G.weight_for(g)
            ev["grade"] = g.get("grade") or ""
        else:
            ev.setdefault("weight", 1.0)


def fit_tent(d, cut):
    imap = index_by_minute(d)
    print(f"collecting events for {d['tent']} ({len(d['ts'])} rows)...", flush=True)
    events = collect_events(d, imap)
    _attach_grade_weights(events, d.get("tent"))
    kinds = defaultdict(int)
    for e in events:
        kinds[e["kind"] + ":" + e["period"]] += 1
    print(f"  events {len(events)} {dict(kinds)}", flush=True)
    train, test = split_events(events, cut)
    by_period = {}
    for per in ("day", "night"):
        evs = [e for e in train if e["period"] == per]
        by_period[per] = fit_period(evs, d["tent"])
        print(f"  fitted {d['tent']} {per} n={len(evs)}", flush=True)
    test_rep = model_mae(test, by_period)
    train_rep = model_mae(train, by_period)
    beats, details = beats_persist(test_rep)
    print(f"  test mae model={test_rep['model']} persist={test_rep['persist']} zero={test_rep['zero']} beats={beats}", flush=True)
    end = d["ts"][-1]
    print(f"  policy backtest {cut} .. {end} ...", flush=True)
    policy = policy_backtest(d, imap, by_period, cut, end)
    live, reason = go_live_ok(beats, policy)
    policy["go_live"] = live
    policy["go_live_reason"] = reason
    print(f"  policy {policy}", flush=True)
    return {
        "events_n": len(events),
        "train_n": len(train),
        "test_n": len(test),
        "train_end": cut.isoformat(),
        "test_start": cut.isoformat(),
        "by_period": by_period,
        "train_mae": train_rep,
        "test_mae": test_rep,
        "beats_persist": beats,
        "beats_details": details,
        "policy": policy,
        "gains_text": describe_gains(by_period),
    }


def _arg(argv, flag, default=None):
    if flag in argv:
        i = argv.index(flag)
        if i + 1 < len(argv) and not str(argv[i + 1]).startswith("--"):
            return argv[i + 1]
    return default


def main():
    global VARIANT, OUT_JSON, OUT_TXT
    argv = sys.argv[1:]
    if "--variant" in argv:
        VARIANT = argv[argv.index("--variant") + 1]
    assert VARIANT in ("headline", "probe", "probe_room"), VARIANT
    out_json = _arg(argv, "--out-json")
    out_txt = _arg(argv, "--out-txt")
    if out_json:
        OUT_JSON = Path(out_json)
        OUT_TXT = Path(out_txt) if out_txt else OUT_JSON.with_suffix(".txt")
        OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    elif VARIANT != "probe_room" or "--no-install" in argv:
        # comparison runs never overwrite the live model file or the main report
        vd = HIST / "variants"
        vd.mkdir(exist_ok=True)
        OUT_JSON = vd / f"response_models_{VARIANT}.json"
        OUT_TXT = vd / f"response_backtest_{VARIANT}.txt"
    L.apply_stage("flower_1_4")
    now = datetime.now(TZ)
    if "--from-clean" in argv:
        d4 = load_4x4(HIST / "clean" / "tent_4x4.csv", VARIANT)
        d2 = load_2x2(HIST / "clean" / "tent_2x2.csv")
    else:
        d4 = load_4x4(HIST / "cloud_Grow_Controller_4x4.csv", VARIANT)
        d2 = load_2x2(HIST / "ble_controller69.csv")
    # hold out the last ~14 days of 4x4 and last ~7 days of 2x2
    cut4 = d4["ts"][-1] - timedelta(days=14)
    cut2 = d2["ts"][-1] - timedelta(days=7)
    print("4x4 range", d4["ts"][0], "->", d4["ts"][-1], "cut", cut4)
    print("2x2 range", d2["ts"][0], "->", d2["ts"][-1], "cut", cut2)
    res4 = fit_tent(d4, cut4)
    res2 = fit_tent(d2, cut2)
    payload = {
        "version": 1,
        "horizon_min": HORIZON,
        "pre_min": PRE,
        "fitted_at": now.isoformat(timespec="seconds"),
        "variant_4x4": VARIANT,
        "tents": {"4x4": res4, "2x2": res2},
    }
    # strip non-serializable / bulky text stays
    OUT_JSON.write_text(json.dumps(payload, indent=2, default=str) + "\n")
    lines = []
    lines.append(f"Response-model backtest  ({now.strftime('%Y-%m-%d %H:%M %Z')})")
    lines.append(f"Horizon {HORIZON} min, pre-trend window {PRE} min.  4x4 sensor variant: {VARIANT}")
    lines.append("  headline = controller built-in sensor (OUTSIDE the tent; the old, wrong input)")
    lines.append("  probe = in-tent probe only; probe_room = in-tent probe plus room temp/RH gap features")
    lines.append("Pre-step drift is the proxy for other loads; room (outside) air is a feature on the 4x4 only.")
    lines.append("")
    for name, d, res, cut in (("4x4", d4, res4, cut4), ("2x2", d2, res2, cut2)):
        lines.append(f"== {name} ==")
        lines.append(f"Rows {len(d['ts'])}  {d['ts'][0]} -> {d['ts'][-1]}")
        lines.append(f"Train before {cut.isoformat()}  (n={res['train_n']})   test n={res['test_n']}")
        lines.append("Gains (change over 25 min per +1 fan step):")
        lines.append(res["gains_text"])
        tm, tp, tz = res["test_mae"]["model"], res["test_mae"]["persist"], res["test_mae"]["zero"]
        lines.append(f"Held-out MAE  model T {tm['temp_f']['mae']} / RH {tm['rh']['mae']} / VPD {tm['vpd']['mae']}")
        lines.append(f"             persist T {tp['temp_f']['mae']} / RH {tp['rh']['mae']} / VPD {tp['vpd']['mae']}")
        lines.append(f"             zero    T {tz['temp_f']['mae']} / RH {tz['rh']['mae']} / VPD {tz['vpd']['mae']}")
        lines.append(f"Beats persist/zero on T and RH: {res['beats_persist']}  {res['beats_details']}")
        p = res["policy"]
        lines.append(f"Policy scored {p['scored']} of {p['samples']} 5-min samples, agree {p['agree_rate']} "
                     f"(forced safety {p['forced']})")
        lines.append(f"Predicted band-miss score  rules {p['rule_pred_score']}  mpc {p['mpc_pred_score']}")
        lines.append(f"Realized score when history matched the action  rules {p['rule_realized_matched']} (n={p['rule_realized_n']})  "
                     f"mpc {p['mpc_realized_matched']} (n={p['mpc_realized_n']})")
        lines.append(f"Go live: {p['go_live']}  ({p['go_live_reason']})")
        lines.append("")
    lines.append("Go-live rule: held-out model MAE must beat persistence and zero-change on")
    lines.append("temp and RH, and MPC predicted band-miss must be at least 5% better than rules,")
    lines.append("without clearly worse realized error on action-matched history. Otherwise shadow.")
    OUT_TXT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print("wrote", OUT_JSON, "and", OUT_TXT)
    return 0 if res4 and res2 else 1


if __name__ == "__main__":
    sys.exit(main())
