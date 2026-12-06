#!/usr/bin/env python3
"""Unit tests for decision grading. Uses temp dirs only; never writes live grades or devices."""
import csv, json, os, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.expanduser("~/tentai/tools"))
import grade_decisions as G

TZ = ZoneInfo("America/New_York")
fails = 0

def check(name, cond):
    global fails
    print(("OK  " if cond else "FAIL"), name)
    fails += not cond

td = Path(tempfile.mkdtemp(prefix="tent_grade_test_"))
(td / "history" / "clean").mkdir(parents=True)
# minimal configs
json.dump({
    "temp_day": [75, 80], "temp_night": [70, 74], "rh": [60, 70], "vpd": [0.8, 1.1],
}, open(td / "tent2x2_config.json", "w"))
json.dump({"tents": {"4x4": {"climate": {"temp_day": [76, 80], "temp_night": [70, 72], "rh": [50, 60], "vpd": [1.0, 1.4]}}}},
          open(td / "stage_state.json", "w"))

t0 = datetime(2026, 11, 28, 20, 0, tzinfo=TZ)
# 2x2 clean series: mist up at 20:00, RH 59 -> 66 in 5 min (overshoot), 72 at 25 min (hurt)
# and a helpful hold later
rows2 = []
for m in range(0, 30):
    ts = t0 + timedelta(minutes=m)
    if m <= 5:
        rh = 59 + (66-59)*m/5
    else:
        rh = 66 + (72-66)*min(m-5, 20)/20
    rows2.append({"ts_local_et": ts.isoformat(timespec="seconds"), "tent_temp_f": "76", "tent_rh_pct": f"{rh:.2f}", "tent_vpd_kpa": "1.0"})
# second window: 21:00 RH 61 hold stays 61 (neutral/helped)
t1 = datetime(2026, 11, 28, 21, 0, tzinfo=TZ)
for m in range(0, 30):
    ts = t1 + timedelta(minutes=m)
    rows2.append({"ts_local_et": ts.isoformat(timespec="seconds"), "tent_temp_f": "76", "tent_rh_pct": "61", "tent_vpd_kpa": "1.0"})

with open(td / "history" / "clean" / "tent_2x2.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["ts_local_et","tent_temp_f","tent_rh_pct","tent_vpd_kpa"])
    w.writeheader(); w.writerows(rows2)
# 4x4: exhaust up at 20:00, temp in band, RH 62 -> 55 (helped, RH back into 50-60)
rows4 = []
for m in range(0, 30):
    ts = t0 + timedelta(minutes=m)
    rh = 62 - (62-55)*min(m,25)/25
    rows4.append({"ts_local_et": ts.isoformat(timespec="seconds"), "tent_temp_f": "77", "tent_rh_pct": f"{rh:.2f}", "tent_vpd_kpa": "1.2"})
with open(td / "history" / "clean" / "tent_4x4.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["ts_local_et","tent_temp_f","tent_rh_pct","tent_vpd_kpa"])
    w.writeheader(); w.writerows(rows4)

# decisions
f2 = open(td / "decisions2x2.csv", "w", newline="")
w = csv.DictWriter(f2,
                   fieldnames=["ts_local","period","temp_f","rh","vpd","action","hum_action","applied","limit_notes","reason"])
w.writeheader()
w.writerow({"ts_local": t0.isoformat(timespec="seconds"), "period":"day","temp_f":"76","rh":"59","vpd":"1.0",
            "action":"hold","hum_action":"up","applied":"yes","limit_notes":"","reason":"more mist"})
w.writerow({"ts_local": t1.isoformat(timespec="seconds"), "period":"day","temp_f":"76","rh":"61","vpd":"1.0",
            "action":"hold","hum_action":"hold","applied":"no","limit_notes":"","reason":"in band"})
# blocked example with no future data (pending/no_data)
w.writerow({"ts_local": (t1+timedelta(days=1)).isoformat(timespec="seconds"), "period":"day","temp_f":"76","rh":"55","vpd":"1.2",
            "action":"down","hum_action":"up","applied":"no","limit_notes":"blocked: cooldown","reason":"wanted down"})

f2.close()
f4 = open(td / "decisions.csv", "w", newline="")
w = csv.DictWriter(f4,
                   fieldnames=["ts_local","period","temp_f","rh","vpd","p2_suggest","applied","limit_notes","reason"])
w.writeheader()
w.writerow({"ts_local": t0.isoformat(timespec="seconds"), "period":"day","temp_f":"77","rh":"62","vpd":"1.2",
            "p2_suggest":"up","applied":"yes","limit_notes":"","reason":"RH high"})

f4.close()
res = G.run(dir=td, now=t1 + timedelta(minutes=40))
g2 = list(csv.DictReader(open(td / "history" / "grades" / "graded_2x2.csv")))
g4 = list(csv.DictReader(open(td / "history" / "grades" / "graded_4x4.csv")))
check("2x2 mist-up overshoot is hurt", g2[0]["grade"] == "hurt" and "rh_overshoot" in g2[0]["flags"])
check("2x2 in-band hold is neutral or helped", g2[1]["grade"] in ("neutral", "helped"))
check("future/blocked with no series is pending or no_data", g2[2]["grade"] in ("pending", "no_data") and g2[2]["kind"] == "blocked")
check("4x4 applied exhaust-up that cut RH is helped", g4[0]["grade"] == "helped" and g4[0]["kind"] == "applied")
rev = (td / "history" / "grades" / "weekly_review.txt").read_text()
check("weekly review names best and worst and is suggest-only",
      "Best 5" in rev and "Worst 5" in rev and "not applied" in rev.lower() and "Suggested rule fixes" in rev)
# weights
loaded = G.load_grades(td / "history" / "grades" / "graded_2x2.csv")
check("overshoot row is down-weighted", loaded[0]["weight"] == 0.25 and loaded[0]["grade"] == "hurt")
check("test used a temp dir", td.resolve() != Path(os.path.expanduser("~/tentai")).resolve())

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
