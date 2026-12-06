#!/usr/bin/env python3
"""Print gun versus tent sensor versus humidifier probe differences.

Groups by location_note and reports mean and spread (min, max, sample stdev).
The humidifier probe is raw (the AI never applies an offset to it). The tent
sensor is shown both raw and with the configured offset.
"""
from __future__ import annotations

import argparse, csv, math, sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path.home() / "tentai"))
import tent2x2 as T


def _f(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def stats(values):
    xs = [x for x in values if x is not None]
    if not xs:
        return None
    n = len(xs)
    mean = sum(xs) / n
    if n == 1:
        return {"n": n, "mean": mean, "min": xs[0], "max": xs[0], "stdev": 0.0, "spread": 0.0}
    var = sum((x - mean) ** 2 for x in xs) / (n - 1)
    return {"n": n, "mean": mean, "min": min(xs), "max": max(xs), "stdev": math.sqrt(var), "spread": max(xs) - min(xs)}


def load_rows(path=None):
    path = Path(path or T.GUN_READINGS)
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def row_diffs(row):
    gun_t, gun_rh, gun_v = _f(row.get("gun_air_f")), _f(row.get("gun_rh")), _f(row.get("gun_vpd_air"))
    tent_t, tent_rh, tent_v = _f(row.get("raw_tent_temp_f")), _f(row.get("raw_tent_rh")), _f(row.get("raw_tent_vpd"))
    corr_t, corr_rh, corr_v = _f(row.get("corrected_tent_temp_f")), _f(row.get("corrected_tent_rh")), _f(row.get("corrected_vpd"))
    hum_t, hum_rh, hum_v = _f(row.get("hum_probe_temp_f")), _f(row.get("hum_probe_rh")), _f(row.get("hum_probe_vpd"))
    def sub(a, b):
        return None if a is None or b is None else a - b
    return {
        "gun_minus_tent_raw_t": sub(gun_t, tent_t),
        "gun_minus_tent_raw_rh": sub(gun_rh, tent_rh),
        "gun_minus_tent_raw_vpd": sub(gun_v, tent_v),
        "gun_minus_tent_corr_t": sub(gun_t, corr_t),
        "gun_minus_tent_corr_rh": sub(gun_rh, corr_rh),
        "gun_minus_tent_corr_vpd": sub(gun_v, corr_v),
        "gun_minus_hum_t": sub(gun_t, hum_t),
        "gun_minus_hum_rh": sub(gun_rh, hum_rh),
        "gun_minus_hum_vpd": sub(gun_v, hum_v),
    }


def report(rows=None, path=None):
    rows = list(rows if rows is not None else load_rows(path))
    groups = defaultdict(list)
    for row in rows:
        groups[row.get("location_note") or "(none)"].append(row)
    return groups


def _fmt(st, nd=2):
    if not st:
        return "n/a"
    return f"n={st['n']}  mean {st['mean']:.{nd}f}  min {st['min']:.{nd}f}  max {st['max']:.{nd}f}  spread {st['spread']:.{nd}f}  stdev {st['stdev']:.{nd}f}"


def render(rows=None, path=None):
    rows = list(rows if rows is not None else load_rows(path))
    lines = []
    if not rows:
        return "No gun readings in history/gun_readings.csv."
    lines.append("Each gun air reading versus the nearest raw tent sensor, the offset-corrected tent value, and the raw humidifier probe.")
    lines.append("Implied offset = gun minus device (negative means the device reads warmer or wetter than the gun).")
    lines.append("")
    # per-row table
    hdr = (f"{'time':<25} {'loc':<28} {'gun T':>6} {'gun RH':>6} {'gun V':>6}  "
           f"{'tent raw T':>10} {'corr T':>7} {'tent RH':>7} {'tent V':>6} {'corr V':>6}  "
           f"{'hum T':>7} {'hum RH':>7} {'hum V':>6}  "
           f"{'dT tent':>7} {'dT corr':>7} {'dT hum':>7} {'dRH tent':>8} {'dRH hum':>7}")
    lines.append(hdr)
    for row in rows:
        d = row_diffs(row)
        loc = (row.get("location_note") or "")[:28]
        def g(k, nd=2):
            v = _f(row.get(k))
            return "" if v is None else f"{v:.{nd}f}"
        def gd(k, nd=2):
            v = d.get(k)
            return "" if v is None else f"{v:.{nd}f}"
        lines.append(
            f"{row.get('timestamp_et') or '':<25} {loc:<28} {g('gun_air_f'):>6} {g('gun_rh'):>6} {g('gun_vpd_air',3):>6}  "
            f"{g('raw_tent_temp_f'):>10} {g('corrected_tent_temp_f'):>7} {g('raw_tent_rh'):>7} {g('raw_tent_vpd',3):>6} {g('corrected_vpd',3):>6}  "
            f"{g('hum_probe_temp_f'):>7} {g('hum_probe_rh'):>7} {g('hum_probe_vpd',3):>6}  "
            f"{gd('gun_minus_tent_raw_t'):>7} {gd('gun_minus_tent_corr_t'):>7} {gd('gun_minus_hum_t'):>7} "
            f"{gd('gun_minus_tent_raw_rh'):>8} {gd('gun_minus_hum_rh'):>7}"
        )
    lines.append("")
    key_map = [
        ("gun minus tent raw T F", "gun_minus_tent_raw_t", 2),
        ("gun minus tent corrected T F", "gun_minus_tent_corr_t", 2),
        ("gun minus humidifier probe T F", "gun_minus_hum_t", 2),
        ("gun minus tent raw RH points", "gun_minus_tent_raw_rh", 2),
        ("gun minus tent corrected RH points", "gun_minus_tent_corr_rh", 2),
        ("gun minus humidifier probe RH points", "gun_minus_hum_rh", 2),
        ("gun minus tent raw VPD kPa", "gun_minus_tent_raw_vpd", 3),
        ("gun minus tent corrected VPD kPa", "gun_minus_tent_corr_vpd", 3),
        ("gun minus humidifier probe VPD kPa", "gun_minus_hum_vpd", 3),
    ]
    for loc, group in report(rows).items():
        lines.append(f"Location: {loc}  ({len(group)} reading(s))")
        diffs = [row_diffs(r) for r in group]
        for label, key, nd in key_map:
            lines.append(f"  {label}: {_fmt(stats([d[key] for d in diffs]), nd)}")
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Report VPD-gun versus tent and humidifier probe readings.")
    ap.add_argument("--file", default=None, help="gun_readings.csv path")
    args = ap.parse_args(argv)
    print(render(path=args.file))


if __name__ == "__main__":
    main()
