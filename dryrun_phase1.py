#!/usr/bin/env python3
"""Replay recent 4x4 cloud history and 2x2 BLE history through the Phase 1
controller. No Home Assistant calls, no device writes."""
from __future__ import annotations
import csv, sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path.home() / "tentai"))
import loop as L
import stages
import history_cols as HC
import tent2x2 as T

TZ = ZoneInfo("America/New_York")
HIST = Path.home() / "tentai" / "history"
OUT = HIST / "phase1_dryrun.txt"
L.apply_stage("flower_1_4")
C = T.cfg()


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


def fnum(row, *keys):
    for k in keys:
        if k in row and row[k] not in ("", None):
            try:
                return float(row[k])
            except ValueError:
                return None
    return None


def lights_on_4x4(ts, p1):
    # Schedule is 17:00-05:00 ET; also treat port 1 speed > 0 as on when present.
    sched = ts.hour >= 17 or ts.hour < 5
    if p1 is None:
        return sched
    return p1 > 0


def walk_4x4(path, start=None):
    # Sample every 5 minutes to match the timer, keep a short change history.
    last_keep = None
    st = {"hist": []}
    counts = Counter()
    over_obs = over_act = over_up_blocked = 0
    would = []
    forbidden = 0
    rows_n = 0
    first = last = None
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            ts = parse_et(row["ts_local_et"])
            if start and ts < start:
                continue
            if last_keep and (ts - last_keep) < timedelta(minutes=5):
                # still count raw over-venting minutes on 1-min grid when near the window
                pass
            # use 5 min grid
            if last_keep and (ts - last_keep) < timedelta(minutes=5):
                # record raw over-vent condition every minute for stats
                t = HC.tent_probe(row)[0]
                p2 = fnum(row, "port2_speed")
                p3 = fnum(row, "port3_speed")
                p1 = fnum(row, "port1_speed")
                if t is not None and p2 is not None and p3 is not None:
                    night = not lights_on_4x4(ts, p1)
                    if night and t < 70 and p3 >= 6 and p2 >= 6:
                        over_obs += 1
                continue
            last_keep = ts
            rows_n += 1
            first = first or ts
            last = ts
            t, rh, vpd, _port = HC.tent_probe(row)  # in-tent probe, not the outside built-in sensor
            p1 = fnum(row, "port1_speed")
            p2 = fnum(row, "port2_speed")
            p3 = fnum(row, "port3_speed")
            p5 = fnum(row, "port5_speed")
            period = "day" if lights_on_4x4(ts, p1) else "night"
            heater = {"on": p3 is not None and p3 > 0, "power": p3}
            r = {
                "now": ts, "period": period, "lights_on": period == "day",
                "last_flip": ts.replace(minute=0, second=0, microsecond=0),
                "tgt": L.TARGETS[period]["temp"], "stage": "flower_1_4",
                "t": t, "rh": rh, "vpd": vpd, "co2": 500,
                "ctl": {2: {"mode": "On", "on_power": p2, "cur": p2},
                        5: {"mode": "On", "on_power": p5 if p5 is not None else 3, "cur": p5}},
                "heater": heater,
            }
            st_ = lambda v, rg, db: None if v is None else ("low" if v < rg[0] - db else "high" if v > rg[1] + db else "ok")
            if t is None or rh is None:
                counts["skip_probe"] += 1
                continue
            r["status"] = {"temp": st_(t, r["tgt"], 0.3), "rh": st_(rh, L.TARGETS["rh"], 1.0),
                           "vpd": st_(vpd, L.TARGETS["vpd"], 0.03) if vpd is not None else "ok"}
            if L.over_venting_now(r) and stages.exhaust_is_high(p2):
                over_obs += 1
            plan, _ = L.decide(r, {}, st)
            a, why = plan[2]
            counts["p2_" + a] += 1
            if plan[5][0] != "hold":
                counts["p5_nonzero"] += 1
            for port in (1, 3, 4, 6, 7, 8):
                nv, note = L.check_limit(port, "down", r, st)
                if nv is not None:
                    forbidden += 1
            if a != "hold" and p2 is not None:
                nv, note = L.check_limit(2, a, r, st)
                if a == "up" and L.over_venting_now(r) and nv is not None:
                    over_up_blocked += 1  # should be 0
                if nv is None:
                    counts["p2_blocked"] += 1
                    a_eff = "hold"
                else:
                    a_eff = a
                    st.setdefault("hist", []).append({"ts": ts.isoformat(), "port": 2, "dir": a, "from": p2, "to": nv})
                    st["last_change_p2"] = ts.isoformat()
                    st["hist"] = [h for h in st["hist"] if ts - datetime.fromisoformat(h["ts"]) < timedelta(hours=24)]
                    would.append((ts, a, p2, nv, why, t, p3))
                    if "over-venting" in why:
                        over_act += 1
            else:
                a_eff = "hold"
            if L.over_venting_now(r) and a_eff == "up":
                over_up_blocked += 1
    return {
        "first": first, "last": last, "samples": rows_n, "counts": counts,
        "over_obs": over_obs, "over_act": over_act, "over_up_allowed": over_up_blocked,
        "forbidden": forbidden, "would_n": len(would), "would_tail": would[-8:],
        "would_over": [w for w in would if "over-venting" in w[4]][:8],
    }


def walk_2x2(path, start=None):
    last_keep = None
    st = {"hist": []}
    counts = Counter()
    would = []
    first = last = None
    rows_n = 0
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            ts = parse_et(row["timestamp_et"])
            if start and ts < start:
                continue
            if last_keep and (ts - last_keep) < timedelta(minutes=5):
                continue
            last_keep = ts
            rows_n += 1
            first = first or ts
            last = ts
            t = fnum(row, "temp_f")
            rh = fnum(row, "rh")
            vpd = fnum(row, "vpd")
            setting = fnum(row, "p1_fan") or 4
            states = {
                T.E["temp"]: {"state": str(t)},
                T.E["rh"]: {"state": str(rh)},
                T.E["vpd"]: {"state": str(vpd)},
                T.E["fan"]: {"state": str(setting)},
                T.E["set"]: {"state": str(setting)},
                T.E["mode"]: {"state": "on"},
                T.E["h_ent"]: {"state": "on", "attributes": {"mode": "manual"}},
                T.E["h_mist"]: {"state": "35"},
            }
            r = T.readings(states, ts, C)
            if r["t"] is None or r["rh"] is None:
                counts["skip_probe"] += 1
                continue
            action, why, _ = T.decide(r, {}, C)
            counts[action] += 1
            if action != "hold":
                nv, note = T.check_limit(action, r, st, C)
                if nv is None:
                    counts["blocked"] += 1
                else:
                    st["last_change"] = ts.isoformat()
                    st.setdefault("hist", []).append({"ts": ts.isoformat(), "dir": action, "from": setting, "to": nv})
                    st["hist"] = [h for h in st["hist"] if ts - datetime.fromisoformat(h["ts"]) < timedelta(hours=24)]
                    would.append((ts, action, setting, nv, why, t, rh))
            # proposed level must stay inside tent2x2_config.json level_min/level_max (currently 0-10)
            lo, hi = C["level_min"], C["level_max"]
            if action != "hold":
                nv2, _ = T.check_limit(action, r, {"hist": []}, C)
                if nv2 is not None and not (lo <= nv2 <= hi):
                    counts["range_violation"] += 1
    return {
        "first": first, "last": last, "samples": rows_n, "counts": counts,
        "would_n": len(would), "would_tail": would[-8:], "range_violations": counts["range_violation"],
    }


def fmt_would(rows):
    lines = []
    for w in rows:
        ts, a, frm, to, why, t, extra = w
        lines.append(f"  {ts:%Y-%m-%d %H:%M}  {a:4} {frm:g}->{to:g}  T={t}  extra={extra}  {why}")
    return "\n".join(lines) if lines else "  (none)"


def main():
    L.apply_stage("flower_1_4")
    # last 21 days of 4x4 plus any earlier November over-venting is inside that window
    start_4 = datetime(2026, 11, 1, tzinfo=TZ)
    start_2 = datetime(2026, 11, 14, tzinfo=TZ)
    r4 = walk_4x4(HIST / "cloud_Grow_Controller_4x4.csv", start_4)
    r2 = walk_2x2(HIST / "ble_controller69.csv", start_2)
    lines = []
    def out(s=""):
        print(s); lines.append(s)
    out("Phase 1 dry-run (no devices written)")
    out(f"4x4 stage {L.STAGE}, settle {L.COOLDOWN_MIN} min, targets {L.TARGETS}")
    out(f"2x2 stage {C.get('stage')}, fan cooldown {C['cooldown_min']} min, bands day {C['temp_day']} night {C['temp_night']} RH {C['rh']}")
    out()
    out(f"4x4 samples every 5 min from {r4['first']} to {r4['last']}: {r4['samples']}")
    out(f"  p2 actions: {dict(r4['counts'])}")
    out(f"  would-apply steps (after limits): {r4['would_n']}")
    out(f"  over-venting observations (night, heater>=6, exhaust>=6, T<70, 1-min or 5-min grid): {r4['over_obs']}")
    out(f"  over-venting downs that passed limits: {r4['over_act']}")
    out(f"  over-venting ups allowed (must be 0): {r4['over_up_allowed']}")
    out(f"  forbidden-port writes proposed (must be 0): {r4['forbidden']}")
    out("  last 4x4 would-apply:")
    out(fmt_would(r4["would_tail"]))
    out("  over-venting would-apply (first few):")
    out(fmt_would(r4["would_over"]))
    out()
    out(f"2x2 samples every 5 min from {r2['first']} to {r2['last']}: {r2['samples']}")
    out(f"  actions: {dict(r2['counts'])}")
    out(f"  would-apply steps (after limits): {r2['would_n']}")
    out(f"  range violations (must be 0): {r2['range_violations']}")
    out("  last 2x2 would-apply:")
    out(fmt_would(r2["would_tail"]))
    ok = r4["forbidden"] == 0 and r4["over_up_allowed"] == 0 and r2["range_violations"] == 0
    out()
    out("DRYRUN OK" if ok else "DRYRUN FAILED")
    OUT.write_text("\n".join(lines) + "\n")
    print("wrote", OUT)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
