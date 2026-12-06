#!/usr/bin/env python3
"""Tests for 2x2 sensor offsets, VPD recompute, gun logging, and raw history paths."""
import csv, os, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path
sys.path.insert(0, os.path.expanduser("~/tentai"))
import tent2x2 as T
import copy
import importlib.util

def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
_tools = os.path.expanduser("~/tentai/tools")
LG = _load("log_gun_reading", os.path.join(_tools, "log_gun_reading.py"))
CR = _load("calibration_report", os.path.join(_tools, "calibration_report.py"))

td = tempfile.mkdtemp(prefix="tent_cal_test_")
T.DECISIONS2 = os.path.join(td, "decisions2x2.csv")
T.CAL_LOG = os.path.join(td, "calibration_log.csv")
T.CAL_EVENTS = os.path.join(td, "calibration_events.csv")
T.GUN_READINGS = os.path.join(td, "gun_readings.csv")
C = copy.deepcopy(T.cfg())
C["sensor_offsets"] = {"tent_temp_f": -1.5, "tent_rh": 0.0}
TZ = T.L.TZ
ok = 0

def check(name, cond, detail=None):
    global ok
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or detail is None else f"  {detail}"))
    ok += (not cond)

# VPD formula matches the gun (70.8 F, 45.3% RH -> 1.40 kPa)
v = T.vpd_kpa(70.8, 45.3)
check("Magnus-Tetens VPD matches gun 70.8F / 45.3% (~1.40)", v is not None and abs(v - 1.40) < 0.02, v)
v2 = T.vpd_kpa(70.5, 45.5)
check("Magnus-Tetens VPD matches gun 70.5F / 45.5% (~1.38)", v2 is not None and abs(v2 - 1.38) < 0.02, v2)

t, rh, vpd, ot, orh = T.apply_sensor_offsets(72.99, 45.7, C)
check("temp offset -1.5 is applied", abs(t - 71.49) < 1e-9 and ot == -1.5)
check("RH offset 0 leaves RH unchanged", abs(rh - 45.7) < 1e-9 and orh == 0.0)
check("corrected VPD is recomputed, not copied from raw", vpd is not None and abs(vpd - T.vpd_kpa(71.49, 45.7)) < 1e-12)

# readings() applies tent offsets and records humidifier probe raw
now = datetime(2026, 11, 29, 10, 42, tzinfo=TZ)
st = {
    "sensor.tent_2x2_temperature": {"state": "72.99"},
    "sensor.tent_2x2_humidity": {"state": "45.7"},
    "sensor.tent_2x2_vpd": {"state": "1.44"},
    "sensor.tent_2x2_fan_level": {"state": "1"},
    "sensor.tent_2x2_fan_mode": {"state": "on"},
    "number.tent_2x2_fan_level_setting": {"state": "1"},
    "sensor.aerostream_h05_probe_temperature": {"state": "72.59"},
    "sensor.aerostream_h05_probe_humidity": {"state": "52.28"},
    "sensor.aerostream_h05_probe_vpd": {"state": "1.30"},
}
r = T.readings(st, now, C)
check("readings stores raw tent temp", abs(r["t_raw"] - 72.99) < 1e-9)
check("readings uses corrected tent temp for rules", abs(r["t"] - 71.49) < 1e-9)
check("readings RH stays raw when offset is 0", abs(r["rh"] - 45.7) < 1e-9 and abs(r["rh_raw"] - 45.7) < 1e-9)
check("readings keeps raw HA VPD separately", abs(r["vpd_raw"] - 1.44) < 1e-9)
check("readings recomputes VPD from corrected T", abs(r["vpd"] - T.vpd_kpa(71.49, 45.7)) < 1e-12)
check("humidifier probe temp is recorded raw", abs(r["h"]["own_t"] - 72.59) < 1e-9)
check("humidifier probe RH is recorded raw", abs(r["h"]["own_rh"] - 52.28) < 1e-9)
check("humidifier probe VPD is recorded raw", abs(r["h"]["own_vpd"] - 1.30) < 1e-9)
check("humidifier probe is not offset", abs(r["h"]["own_t"] - 72.59) < 1e-9 and r["h"]["own_t"] != r["t"])

# zero-offset config leaves readings unchanged except recomputed VPD still may differ from HA VPD
C0 = copy.deepcopy(C); C0["sensor_offsets"] = {"tent_temp_f": 0.0, "tent_rh": 0.0}
r0 = T.readings(st, now, C0)
check("zero offset keeps tent temp raw", abs(r0["t"] - 72.99) < 1e-9)
# VPD still recomputed from T/RH even at zero offset — that is documented
check("zero offset still recomputes VPD from T/RH", abs(r0["vpd"] - T.vpd_kpa(72.99, 45.7)) < 1e-12)

T.log_calibration_cycle(r, now, C, path=T.CAL_LOG)
with open(T.CAL_LOG, encoding="utf-8") as f:
    cal = list(csv.DictReader(f))
check("calibration_log has raw and corrected temp", cal and float(cal[-1]["raw_tent_temp_f"]) == 72.99 and float(cal[-1]["corrected_tent_temp_f"]) == 71.49)
check("calibration_log records humidifier probe raw", abs(float(cal[-1]["hum_probe_temp_f"]) - 72.59) < 1e-9 and abs(float(cal[-1]["hum_probe_rh"]) - 52.28) < 1e-9)
check("calibration_log records offsets used", float(cal[-1]["offset_temp_f"]) == -1.5 and float(cal[-1]["offset_rh"]) == 0)

wrote = T.ensure_calibration_event(C, now, note="test deploy", path=T.CAL_EVENTS)
wrote2 = T.ensure_calibration_event(C, now + timedelta(minutes=5), note="same offsets", path=T.CAL_EVENTS)
check("calibration_events writes on first deploy", wrote is True)
check("calibration_events does not duplicate the same offsets", wrote2 is False)
with open(T.CAL_EVENTS, encoding="utf-8") as f:
    ev = list(csv.DictReader(f))
check("calibration_events stores -1.5 / 0", len(ev) == 1 and float(ev[0]["tent_temp_f_offset"]) == -1.5 and float(ev[0]["tent_rh_offset"]) == 0)

# nearest history point
pts = [
    (datetime(2026, 11, 29, 10, 41, 40, tzinfo=TZ), 72.8),
    (datetime(2026, 11, 29, 10, 42, 5, tzinfo=TZ), 72.99),
]
ts, val = T.nearest_history_point(pts, datetime(2026, 11, 29, 10, 42, 0, tzinfo=TZ))
check("nearest history point picks the closer sample", abs(val - 72.99) < 1e-9)
tie, _ = T.nearest_history_point([
    (datetime(2026, 11, 29, 10, 41, 50, tzinfo=TZ), 72.8),
    (datetime(2026, 11, 29, 10, 42, 10, tzinfo=TZ), 73.0),
], datetime(2026, 11, 29, 10, 42, 0, tzinfo=TZ))
# 10s before and 10s after: prefer at-or-before
_, tie_val = T.nearest_history_point([
    (datetime(2026, 11, 29, 10, 41, 50, tzinfo=TZ), 72.8),
    (datetime(2026, 11, 29, 10, 42, 10, tzinfo=TZ), 73.0),
], datetime(2026, 11, 29, 10, 42, 0, tzinfo=TZ))
check("nearest point tie prefers the sample at or before the gun time", abs(tie_val - 72.8) < 1e-9)

# gun log with fake points, no live HA
when = datetime(2026, 11, 29, 10, 42, tzinfo=TZ)
points = {
    T.E["temp"]: [(when, 72.99)],
    T.E["rh"]: [(when, 45.7)],
    T.E["vpd"]: [(when, 1.44)],
    T.E["h_probe_t"]: [(when, 72.59)],
    T.E["h_probe_rh"]: [(when, 52.28)],
    T.E["h_probe_vpd"]: [(when, 1.30)],
}
row = LG.log_reading(70.8, 45.3, 1.40, 72.5, 1.56,
                     location="unknown, mixed plant and non-plant spots",
                     timestamp=when, points=points, c=C, path=T.GUN_READINGS)
check("gun log stamps tent raw and corrected", abs(float(row["raw_tent_temp_f"]) - 72.99) < 1e-9 and abs(float(row["corrected_tent_temp_f"]) - 71.49) < 1e-9)
check("gun log records implied tent temp offset (gun minus tent raw)", abs(float(row["implied_tent_temp_offset_f"]) - (70.8 - 72.99)) < 1e-9)
check("gun log records implied humidifier probe temp offset", abs(float(row["implied_hum_temp_offset_f"]) - (70.8 - 72.59)) < 1e-9)
check("gun log does not correct the humidifier probe", abs(float(row["hum_probe_temp_f"]) - 72.59) < 1e-9)

text = CR.render(path=T.GUN_READINGS)
check("calibration report mentions humidifier probe", "humidifier probe" in text.lower())
check("calibration report includes a mean", "mean" in text)
d = CR.row_diffs(row)
check("report gun minus tent raw T is about -2.2 F", d["gun_minus_tent_raw_t"] is not None and abs(d["gun_minus_tent_raw_t"] - (70.8 - 72.99)) < 1e-9)
check("report gun minus corrected T is closer", abs(d["gun_minus_tent_corr_t"]) < abs(d["gun_minus_tent_raw_t"]))

# ingest and sampler stay on raw values (no offset application)
ing = open(os.path.expanduser("~/tentai/tools/ingest.py"), encoding="utf-8").read()
smp = open(os.path.expanduser("~/tentai/tools/sample_minute.py"), encoding="utf-8").read()
check("ingest does not import tent2x2", "import tent2x2" not in ing and "sensor_offsets" not in ing.split("Always stores RAW")[0])
check("sample_minute does not import tent2x2", "import tent2x2" not in smp)
check("ingest documents raw-only history", "RAW sensor values" in ing)
check("sample_minute documents raw-only 2x2 values", "RAW HA values" in smp)

print("ALL PASS" if ok == 0 else f"{ok} FAILED")
sys.exit(1 if ok else 0)
