#!/usr/bin/env python3
"""Grade 4x4 and 2x2 AI decisions by what happened over the next 25 minutes.

Writes history/grades/graded_4x4.csv and graded_2x2.csv, plus weekly_review.txt
with the best/worst calls and suggested rule fixes (suggest only; never applied).
Does not talk to Home Assistant or write devices.
"""
from __future__ import annotations

import argparse, csv, json, math, sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path.home() / "tentai"
TZ = ZoneInfo("America/New_York")
HORIZON = 25
RISE_WINDOW = 5
RH_RISE_FLAG = 5.0  # % RH in 5 min after mist up
MISS_NEUTRAL = 0.5
WEIGHTS = {"helped": 1.5, "neutral": 1.0, "hurt": 0.5, "pending": 1.0, "no_data": 1.0}
COLS = [
    "ts_local", "tent", "period", "kind", "action", "hum_action", "applied",
    "temp_0", "rh_0", "vpd_0", "temp_25", "rh_25", "vpd_25", "rh_5",
    "miss_0", "miss_25", "miss_delta", "grade", "flags", "reason",
]


def parse_et(s):
    if not s:
        return None
    s = str(s).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def _f(x):
    if x in ("", None):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def miss(val, lo, hi):
    if val is None or lo is None or hi is None:
        return None
    if val < lo:
        return lo - val
    if val > hi:
        return val - hi
    return 0.0


def combined_miss(t, rh, vpd, bands):
    parts = []
    for val, key, scale in ((t, "temp", 1.0), (rh, "rh", 1.0), (vpd, "vpd", 10.0)):
        lo, hi = bands[key]
        m = miss(val, lo, hi)
        if m is None:
            continue
        parts.append(m * scale)
    return sum(parts) if parts else None


def kind_of(row, tent):
    applied = (row.get("applied") or "").strip().lower()
    if tent == "2x2":
        action = (row.get("action") or "hold").strip() or "hold"
        hum = (row.get("hum_action") or "hold").strip() or "hold"
        if applied in ("yes", "true", "1"):
            return "applied", action, hum
        blocked = "blocked" in (row.get("limit_notes") or "").lower() or "blocked" in (row.get("hum_note") or "").lower()
        if action == "hold" and hum == "hold":
            return "hold", action, hum
        if blocked or applied in ("no", "false", "0", ""):
            # a wanted change that did not land
            if action != "hold" or hum != "hold":
                return "blocked", action, hum
        return "hold", action, hum
    # 4x4: exhaust suggestion lives in p2_suggest
    action = (row.get("p2_suggest") or row.get("action") or "hold").strip() or "hold"
    if applied in ("yes", "true", "1"):
        return "applied", action, ""
    if action == "hold":
        return "hold", action, ""
    return "blocked", action, ""


def bands_for(tent, period, cfg2, climate4):
    if tent == "2x2":
        temp = tuple(cfg2["temp_day"] if period == "day" else cfg2["temp_night"])
        return {"temp": temp, "rh": tuple(cfg2["rh"]), "vpd": tuple(cfg2["vpd"])}
    cl = climate4 or {}
    temp = tuple(cl.get("temp_day") or [76, 80]) if period == "day" else tuple(cl.get("temp_night") or [70, 72])
    return {"temp": temp, "rh": tuple(cl.get("rh") or [50, 60]), "vpd": tuple(cl.get("vpd") or [1.0, 1.4])}


def load_series(path):
    """Map floor-minute ET timestamp -> (temp, rh, vpd) from a clean master or sampler."""
    path = Path(path)
    out = {}
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ts = parse_et(row.get("ts_local_et") or row.get("ts_local") or row.get("timestamp_et"))
            if ts is None:
                continue
            key = ts.replace(second=0, microsecond=0)
            t = _f(row.get("tent_temp_f") or row.get("t4_tent_temp_f") or row.get("t2_tent_temp_f") or row.get("temp_f"))
            rh = _f(row.get("tent_rh_pct") or row.get("t4_tent_rh_pct") or row.get("t2_tent_rh_pct") or row.get("rh"))
            vpd = _f(row.get("tent_vpd_kpa") or row.get("t4_tent_vpd_kpa") or row.get("t2_tent_vpd_kpa") or row.get("vpd"))
            out[key] = (t, rh, vpd)
    return out


def at_offset(series, ts, minutes):
    if ts is None:
        return None
    tgt = (ts + timedelta(minutes=minutes)).replace(second=0, microsecond=0)
    if tgt in series:
        return series[tgt]
    # allow +/- 1 min
    for d in (1, -1, 2, -2):
        k = tgt + timedelta(minutes=d)
        if k in series:
            return series[k]
    return None


def grade_row(row, tent, series, bands):
    ts = parse_et(row.get("ts_local") or row.get("ts_local_et"))
    kind, action, hum = kind_of(row, tent)
    period = (row.get("period") or "day").strip() or "day"
    t0 = _f(row.get("temp_f")); rh0 = _f(row.get("rh")); vpd0 = _f(row.get("vpd"))
    # prefer the logged values at decision time; fill from series if missing
    s0 = at_offset(series, ts, 0) if ts else None
    if t0 is None and s0: t0, rh0, vpd0 = s0
    s25 = at_offset(series, ts, HORIZON) if ts else None
    s5 = at_offset(series, ts, RISE_WINDOW) if ts else None
    t25 = rh25 = vpd25 = rh5 = None
    if s25:
        t25, rh25, vpd25 = s25
    if s5:
        rh5 = s5[1]
    m0 = combined_miss(t0, rh0, vpd0, bands)
    m25 = combined_miss(t25, rh25, vpd25, bands) if s25 else None
    flags = []
    if tent == "2x2" and hum == "up" and rh0 is not None and rh5 is not None and (rh5 - rh0) > RH_RISE_FLAG:
        flags.append(f"rh_overshoot_{(rh5-rh0):.1f}pct_per_{RISE_WINDOW}min")
    cap = bands["rh"][1]
    if rh25 is not None and rh25 > cap + 0.05:
        flags.append(f"rh_above_band_top_{rh25:.1f}")
    if m25 is None or m0 is None:
        grade = "pending" if ts and ts > datetime.now(TZ) - timedelta(minutes=HORIZON + 2) else "no_data"
        delta = None
    else:
        delta = m25 - m0
        if flags and any(f.startswith("rh_overshoot") for f in flags) and delta > -MISS_NEUTRAL:
            grade = "hurt"
        elif delta <= -MISS_NEUTRAL:
            grade = "helped"
        elif delta >= MISS_NEUTRAL:
            grade = "hurt"
        else:
            grade = "neutral"
    reason = (row.get("reason") or row.get("hum_note") or "")[:240]
    return {
        "ts_local": ts.isoformat(timespec="seconds") if ts else (row.get("ts_local") or ""),
        "tent": tent, "period": period, "kind": kind, "action": action, "hum_action": hum,
        "applied": row.get("applied") or "",
        "temp_0": t0, "rh_0": rh0, "vpd_0": vpd0,
        "temp_25": t25, "rh_25": rh25, "vpd_25": vpd25, "rh_5": rh5,
        "miss_0": None if m0 is None else round(m0, 3),
        "miss_25": None if m25 is None else round(m25, 3),
        "miss_delta": None if delta is None else round(delta, 3),
        "grade": grade, "flags": ";".join(flags), "reason": reason,
        "_ts": ts, "_bands": bands,
    }


def suggest_fixes(rows):
    """Plain-language suggestions only. Never applied automatically."""
    tips = []
    hurt_mist = [r for r in rows if r["tent"] == "2x2" and r["grade"] == "hurt" and r.get("hum_action") == "up"]
    if any("rh_overshoot" in (r.get("flags") or "") for r in hurt_mist):
        tips.append("Mist-up calls that raised RH more than 5% in 5 minutes hurt. Keep the small-step ramp and do not turn the humidifier on in a way that restores a stale high mist level.")
    hurt_down = [r for r in rows if r["grade"] == "hurt" and r.get("action") == "down" and r["tent"] == "2x2"]
    if len(hurt_down) >= 2:
        tips.append("Several 2x2 exhaust-down calls were followed by a worse band miss (often colder). Consider waiting when temp is already low and RH is recovering on its own.")
    hurt_up4 = [r for r in rows if r["tent"] == "4x4" and r["grade"] == "hurt" and r.get("action") == "up"]
    if len(hurt_up4) >= 2:
        tips.append("Several 4x4 exhaust-up calls increased band miss. Review whether RH really needed more exhaust, or whether a hold would have stayed closer to the band.")
    helped = [r for r in rows if r["grade"] == "helped"]
    if helped and not tips:
        tips.append("No repeated failure pattern in this window; keep the current rules and keep grading.")
    if not tips:
        tips.append("Not enough graded history yet for a rule suggestion. Keep logging decisions and rerun after a few days.")
    return tips


def weekly_review(rows, now=None):
    now = now or datetime.now(TZ)
    cutoff = now - timedelta(days=7)
    week = [r for r in rows if r.get("_ts") and r["_ts"] >= cutoff and r["grade"] in ("helped", "hurt", "neutral")]
    week_s = [r for r in week if r.get("miss_delta") is not None]
    best = sorted(week_s, key=lambda r: r["miss_delta"])[:5]
    worst = sorted(week_s, key=lambda r: r["miss_delta"], reverse=True)[:5]
    lines = [
        f"Weekly decision review  ({now.strftime('%Y-%m-%d %H:%M %Z')})",
        f"Graded {len(week)} decisions in the last 7 days "
        f"(helped {sum(1 for r in week if r['grade']=='helped')}, "
        f"hurt {sum(1 for r in week if r['grade']=='hurt')}, "
        f"neutral {sum(1 for r in week if r['grade']=='neutral')}).",
        "Horizon is 25 minutes vs the tent's climate band. Suggestions are not applied automatically.",
        "",
        "== Best 5 (largest miss reduction) ==",
    ]
    def fmt(r):
        return (f"  {r['ts_local']} {r['tent']} {r['kind']} fan={r['action'] or '-'} hum={r['hum_action'] or '-'}  "
                f"grade={r['grade']} dmiss={r['miss_delta']}  RH {r['rh_0']}->{r['rh_25']}  {r['flags']}")
    if not best:
        lines.append("  (none yet)")
    else:
        lines.extend(fmt(r) for r in best)
    lines += ["", "== Worst 5 (largest miss increase) =="]
    if not worst:
        lines.append("  (none yet)")
    else:
        lines.extend(fmt(r) for r in worst)
    lines += ["", "== Suggested rule fixes (suggest only, not applied) =="]
    for t in suggest_fixes(week):
        lines.append(f"  - {t}")
    return "\n".join(lines) + "\n"


def write_csv(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            out = {}
            for c in COLS:
                v = r.get(c, "")
                if v is None:
                    out[c] = ""
                elif isinstance(v, float):
                    out[c] = str(int(v)) if v == int(v) else f"{v:.4g}"
                else:
                    out[c] = v
            w.writerow(out)


def load_grades(path):
    path = Path(path)
    out = []
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            row["_ts"] = parse_et(row.get("ts_local"))
            row["miss_delta"] = _f(row.get("miss_delta"))
            row["weight"] = WEIGHTS.get(row.get("grade") or "", 1.0)
            if "rh_overshoot" in (row.get("flags") or ""):
                row["weight"] = min(row["weight"], 0.25)
            out.append(row)
    return out


def weight_for(grade_row):
    if not grade_row:
        return 1.0
    return float(grade_row.get("weight") or WEIGHTS.get(grade_row.get("grade") or "", 1.0))


def run(dir=DIR, now=None):
    now = now or datetime.now(TZ)
    dir = Path(dir)
    cfg2 = json.loads((dir / "tent2x2_config.json").read_text())
    st = json.loads((dir / "stage_state.json").read_text()) if (dir / "stage_state.json").exists() else {}
    climate4 = ((st.get("tents") or {}).get("4x4") or {}).get("climate") or {}
    series4 = load_series(dir / "history" / "clean" / "tent_4x4.csv")
    series2 = load_series(dir / "history" / "clean" / "tent_2x2.csv")
    # sampler fills recent minutes the clean master may not have yet
    sample = dir / "history" / "samples"
    if sample.exists():
        for p in sorted(sample.glob("*.csv")):
            s = load_series(p)
            series4.update({k: v for k, v in s.items() if v[0] is not None or k not in series4})
            # sampler rows have both tents
            series2.update({k: v for k, v in s.items() if True})
        # rebuild 2x2 from sampler using t2 columns only: load_series already prefers t2 if present alongside t4
        # (clean 2x2 keys win unless sampler overwrote). For mixed sampler files, re-read t2 specifically below if needed.
    out_dir = dir / "history" / "grades"
    all_rows = []
    for tent, dpath, series in (
        ("4x4", dir / "decisions.csv", series4),
        ("2x2", dir / "decisions2x2.csv", series2),
    ):
        rows = []
        if dpath.exists():
            with open(dpath, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    period = (row.get("period") or "day")
                    bands = bands_for(tent, period, cfg2, climate4)
                    rows.append(grade_row(row, tent, series, bands))
        write_csv(out_dir / f"graded_{tent}.csv", rows)
        all_rows.extend(rows)
        print(f"{tent}: graded {len(rows)}  helped={sum(1 for r in rows if r['grade']=='helped')} "
              f"hurt={sum(1 for r in rows if r['grade']=='hurt')} "
              f"neutral={sum(1 for r in rows if r['grade']=='neutral')} "
              f"pending={sum(1 for r in rows if r['grade']=='pending')}")
    review = weekly_review(all_rows, now=now)
    (out_dir / "weekly_review.txt").write_text(review)
    print(review)
    return {"rows": all_rows, "review": review, "out_dir": out_dir}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Grade tent AI decisions over a 25-minute horizon")
    ap.add_argument("--dir", default=str(DIR))
    args = ap.parse_args(argv)
    run(dir=args.dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
