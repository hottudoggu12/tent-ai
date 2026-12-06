#!/usr/bin/env python3
"""Synthetic-file tests for tools/ingest.py. Never writes to history/clean/."""
import csv, json, os, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.expanduser("~/tentai"))
sys.path.insert(0, os.path.expanduser("~/tentai/tools"))
import ingest

TZ = ZoneInfo("America/New_York")
fails = 0

def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond

td = Path(tempfile.mkdtemp(prefix="tent_ingest_test_"))
raw, clean, stg = td / "raw", td / "clean", td / "stage_state.json"
raw.mkdir(); clean.mkdir()
stg.write_text(json.dumps({"tents": {
    "4x4": {"stage": "flower_1_4", "started_on": "2026-11-10"},
    "2x2": {"stage": "veg", "started_on": "2026-01-01"},
}}))
ingest.STAGE_FILE = stg
ingest.CFG_2X2 = Path(os.path.expanduser("~/tentai/tent2x2_config.json"))

def ts(et_s):
    et = datetime.fromisoformat(et_s).replace(tzinfo=TZ)
    return et.astimezone(ingest.UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00"), et.isoformat(timespec="seconds")

# 4x4 cloud-shaped rows: 12:00, dupe 12:00, 12:01, (skip 12:02-12:03 = 2 min), 12:04,
# impossible temp at 12:05, then a 20-min gap to 12:25, then a +10F spike at 12:26.
cols4 = ["ts_utc", "ts_local_et", "temperature_f", "humidity_pct", "vpd_kpa",
         "port1_speed", "port2_speed", "port3_speed", "port4_speed", "port5_speed",
         "port6_speed", "port7_speed", "port8_speed", "port2_auto", "port5_auto",
         "s0_p1", "s2_p1", "s3_p1", "s4_p7", "s6_p7", "s7_p7", "s11_p2", "s12_p2"]
# tent 76F / 55% RH / 1.2 VPD stored x0.1; room 72F / 45%
base = dict(temperature_f=72.0, humidity_pct=45.0, vpd_kpa=1.5,
            port1_speed=10, port2_speed=2, port3_speed=0, port4_speed=0,
            port5_speed=3, port6_speed=10, port7_speed=0, port8_speed=0,
            port2_auto=1, port5_auto=1,
            s0_p1=7.60, s2_p1=5.50, s3_p1=0.120, s4_p7=7.20, s6_p7=4.50, s7_p7=0.150,
            s11_p2=80.0, s12_p2=10.0)

def r4(et_s, **over):
    u, e = ts(et_s)
    d = dict(base, ts_utc=u, ts_local_et=e, **over)
    return d

rows4 = [
    r4("2026-11-20T12:00:00"),
    r4("2026-11-20T12:00:00", s0_p1=7.61),  # dupe, last wins (76.1F)
    r4("2026-11-20T12:01:00"),
    r4("2026-11-20T12:04:00"),              # 2-min short gap (12:02, 12:03 missing)
    r4("2026-11-20T12:05:00", s0_p1=15.0),  # 150F impossible
    r4("2026-11-20T12:25:00", s0_p1=7.60),  # 19-min long gap (20 min between 12:05 and 12:25, 19 missing)
    r4("2026-11-20T12:26:00", s0_p1=8.60),  # +10F spike
]
with open(raw / "cloud_new.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols4); w.writeheader(); w.writerows(rows4)

cols2 = ["timestamp_et", "timestamp_utc", "temp_c", "temp_f", "rh", "vpd", "fan", "off", "p1_fan", "p2_fan", "port_state"]
def r2(et_s, temp=77.0, rh=62.0, vpd=1.1, p1=2):
    u, e = ts(et_s)
    return dict(timestamp_et=e, timestamp_utc=u, temp_c=(temp-32)/1.8, temp_f=temp, rh=rh, vpd=vpd,
                fan=p1, off=0, p1_fan=p1, p2_fan=0, port_state=1)
rows2 = [r2("2026-11-20T12:00:00"), r2("2026-11-20T12:00:00", temp=77.2), r2("2026-11-20T12:01:00")]
with open(raw / "ble_new.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols2); w.writeheader(); w.writerows(rows2)

# isolate from live seed files
ingest.SEED_4X4 = td / "nope4.csv"
ingest.SEED_2X2 = td / "nope2.csv"
ingest.SEED_HA = td / "nopeha.csv"

s1 = ingest.run(raw_dir=raw, clean_dir=clean, seed=False, stage_file=stg)
c4 = list(csv.DictReader(open(clean / "tent_4x4.csv")))
c2 = list(csv.DictReader(open(clean / "tent_2x2.csv")))
rep = (clean / "ingest_report.txt").read_text()

check("4x4 dupe collapsed to one minute", len(c4) == 6, len(c4))
check("4x4 last-write wins on dupe (76.1F)", abs(float(c4[0]["tent_temp_f"]) - 76.1) < 1e-6, c4[0]["tent_temp_f"])
check("4x4 tent vs room columns decoded x0.1",
      abs(float(c4[0]["room_temp_f"]) - 72.0) < 1e-6 and c4[0]["tent_probe_sensor_port"] == "p1",
      (c4[0]["room_temp_f"], c4[0]["room_rh_pct"], c4[0]["tent_probe_sensor_port"]))
check("4x4 lights_on / period from port 1", c4[0]["lights_on"] == "1" and c4[0]["period"] == "day")
check("4x4 stage and days_in_stage from started_on", c4[0]["stage"] == "flower_1_4" and c4[0]["days_in_stage"] == "10")
check("impossible 150F flagged and cleared",
      "impossible_tent_temp_f" in c4[3]["flags"] and c4[3]["tent_temp_f"] == "", c4[3]["flags"])
check("short gap flagged, no interpolated minutes",
      any("gap_short:2" in r["flags"] for r in c4) and len(c4) == 6, [r["flags"] for r in c4])
check("long gap flagged, not interpolated",
      any("gap_long:" in r["flags"] for r in c4) and len(c4) == 6)
check("spike flagged", any("spike_tent_temp_f" in r["flags"] for r in c4), [r["flags"] for r in c4])
check("2x2 ingested, dupe collapsed, exhaust named",
      len(c2) == 2 and c2[0]["exhaust_speed"] == "2" and abs(float(c2[0]["tent_temp_f"]) - 77.2) < 1e-6)
check("2x2 room columns present and empty", "room_temp_f" in c2[0] and c2[0]["room_temp_f"] == "")
check("2x2 period is day at noon", c2[0]["period"] == "day" and c2[0]["stage"] == "veg")
check("report written with counts", "added" in rep and "flagged rows" in rep and (clean / "ingest_report.txt").exists())

s2 = ingest.run(raw_dir=raw, clean_dir=clean, seed=False, stage_file=stg)
c4b = list(csv.DictReader(open(clean / "tent_4x4.csv")))
check("idempotent rerun adds 0 rows", s2["4x4"]["added"] == 0 and s2["2x2"]["added"] == 0 and len(c4b) == 6,
      (s2["4x4"]["added"], s2["2x2"]["added"], len(c4b)))
# did not touch live clean dir
live = Path(os.path.expanduser("~/tentai/history/clean"))
check("test used a temp clean dir, not history/clean", clean != live and clean.resolve() != live.resolve())


# equipment flags from sampler-style columns
feat = ingest.row_4x4({
    "ts_utc": "2026-11-28T21:47:00Z", "ts_local_et": "2026-11-28T16:47:00-05:00",
    "t4_tent_temp_f": "76.5", "t4_tent_rh_pct": "61", "t4_tent_vpd_kpa": "1.1",
    "t4_light_cur": "10", "t4_light_on": "on",
    "t4_heater_cur": "0", "t4_heater_on": "off",
    "t4_dehumidifier_cur": "4", "t4_dehumidifier_on": "on",
}, "sample", {})
check("sampler ports map into clean out speeds", feat["out1_light_speed"] == "10" and feat["out3_heater_speed"] == "0")
check("light_on heater_on dehu_on derived for fit_response",
      feat["light_on"] == "1" and feat["heater_on"] == "0" and feat["dehu_on"] == "1")
check("feature columns are on the 4x4 master schema",
      all(c in ingest.COLS_4X4 for c in ("light_on", "heater_on", "dehu_on")))
check("soil columns are on the clean schemas",
      "soil_plant_a_moisture_pct" in ingest.COLS_4X4
      and "soil_plant_b_moisture_pct" in ingest.COLS_2X2
      and "soil_plant_c_moisture_pct" in ingest.COLS_2X2)

# Sampler-style soil columns ingest into the clean masters; older rows stay blank.
soil_sample = raw / "sample_soil.csv"
import sample_minute as _S
scols = list(_S.COLS)
srow = {c: "" for c in scols}
srow.update({
    "ts_utc": "2026-11-20T17:30:00Z", "ts_local_et": "2026-11-20T12:30:00-05:00",
    "t4_tent_temp_f": "76.0", "t4_tent_rh_pct": "55", "t4_tent_vpd_kpa": "1.2",
    "t2_tent_temp_f": "75.0", "t2_tent_rh_pct": "60", "t2_tent_vpd_kpa": "1.1",
    "t4_soil_plant_a_moisture_pct": "28.5", "t4_soil_plant_a_temp_f": "73.4",
    "t4_soil_plant_a_battery_pct": "100",
    "t2_soil_plant_b_moisture_pct": "53.6", "t2_soil_plant_b_temp_f": "73.7",
    "t2_soil_plant_b_battery_pct": "100",
    "t2_soil_plant_c_moisture_pct": "45.2", "t2_soil_plant_c_temp_f": "73.5",
    "t2_soil_plant_c_battery_pct": "98",
})
with open(soil_sample, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=scols); w.writeheader(); w.writerow(srow)
s3 = ingest.run(raw_dir=raw, clean_dir=clean, seed=False, stage_file=stg)
c4s = list(csv.DictReader(open(clean / "tent_4x4.csv")))
c2s = list(csv.DictReader(open(clean / "tent_2x2.csv")))
row4s = next(r for r in c4s if r["ts_utc"].startswith("2026-11-20T17:30"))
row2s = next(r for r in c2s if r["ts_utc"].startswith("2026-11-20T17:30"))
check("4x4 soil ingested from sampler columns",
      abs(float(row4s["soil_plant_a_moisture_pct"]) - 28.5) < 1e-6
      and row4s["soil_plant_a_battery_pct"] in ("100", "100.0"))
check("2x2 soil ingested for both plants",
      abs(float(row2s["soil_plant_b_moisture_pct"]) - 53.6) < 1e-6
      and abs(float(row2s["soil_plant_c_moisture_pct"]) - 45.2) < 1e-6)
check("older 4x4 rows keep blank soil", c4s[0]["soil_plant_a_moisture_pct"] == "")
check("older 2x2 rows keep blank soil", c2s[0]["soil_plant_b_moisture_pct"] == ""
      and c2s[0]["soil_plant_c_moisture_pct"] == "")

# data quality: speed normalization, flag backfill, NUL lines
fx = ingest._fix_4x4_row({"out2_exhaust_speed": "2.0", "out5_canopy_fan_speed": "3", "out3_heater_speed": "10.0",
                          "out1_light_speed": "0", "out4_dehum_speed": "", "light_on": "", "heater_on": "", "dehu_on": ""})
check("speeds normalized 2.0 -> 2", fx["out2_exhaust_speed"] == "2" and fx["out3_heater_speed"] == "10" and fx["out5_canopy_fan_speed"] == "3", fx)
check("blank flags backfilled from speeds", fx["heater_on"] == "1" and fx["light_on"] == "0" and fx["dehu_on"] == "", fx)
fx2 = ingest._fix_4x4_row({"out3_heater_speed": "10", "heater_on": "0"})
check("existing flag is not overwritten", fx2["heater_on"] == "0", fx2)
import io as _io
_st = {}
_lines = list(ingest._nul_free(_io.StringIO("a,b\n1,2\n3\x00,4\n5,6\n"), _st))
check("NUL lines dropped and counted", len(_lines) == 3 and _st.get("nul_lines") == 1, (_lines, _st))

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
