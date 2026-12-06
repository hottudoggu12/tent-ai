#!/usr/bin/env python3
"""Synthetic-file tests for build_full and weather cache. No HA, no tent writes, no network."""
from __future__ import annotations

import csv
import os
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
# When installed, tests live in ~/tentai next to tools/. Support both layouts.
if (ROOT / "tools" / "build_full.py").exists():
    TOOLS = ROOT / "tools"
    sys.path.insert(0, str(TOOLS))
    sys.path.insert(0, str(ROOT))
else:
    TOOLS = Path(os.path.expanduser("~/tentai/tools"))
    sys.path.insert(0, str(TOOLS))
    sys.path.insert(0, str(Path(os.path.expanduser("~/tentai"))))

import build_full as B
import weather_openmeteo as WX
import sample_minute as S

TZ = ZoneInfo("America/New_York")
UTC = timezone.utc
fails = 0


def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond


td = Path(tempfile.mkdtemp(prefix="tent_full_test_"))
clean, samples, full, tlog, wxdir = td / "clean", td / "samples", td / "full", td / "tentlog", td / "weather"
for p in (clean, samples, full, tlog, wxdir):
    p.mkdir()

# Weather: one hourly point at 12:00 ET and a 15-min at 12:15
# 12:00 ET = 17:00Z on 2026-11-20 (EST)
def et(s):
    return datetime.fromisoformat(s).replace(tzinfo=TZ)

def utc_key(s_et):
    return et(s_et).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

wx_rows = [
    {
        "ts_utc": utc_key("2026-11-20T12:00:00"),
        "ts_local_et": "2026-11-20T12:00:00-05:00",
        "temp_c": 10, "temp_f": 50.0, "rh_pct": 40,
        "dewpoint_c": 0, "dewpoint_f": 32.0,
        "pressure_hpa": 1015, "cloud_cover_pct": 20, "precip_mm": 0,
        "interval_min": 60, "source": "open-meteo-archive",
    },
    {
        "ts_utc": utc_key("2026-11-20T12:15:00"),
        "ts_local_et": "2026-11-20T12:15:00-05:00",
        "temp_c": 11, "temp_f": 51.8, "rh_pct": 41,
        "dewpoint_c": 0.5, "dewpoint_f": 32.9,
        "pressure_hpa": 1014, "cloud_cover_pct": 30, "precip_mm": 0.1,
        "interval_min": 15, "source": "open-meteo-forecast-15min",
    },
]
wx_path = wxdir / "open_meteo_hourly.csv"
WX.write_cache({r["ts_utc"]: r for r in wx_rows}, wx_path)
idx = WX.index_for_lookup(WX.load_cache(wx_path))
hit = WX.lookup(et("2026-11-20T12:10:00"), idx)
check("hourly weather covers 12:10", hit and float(hit["temp_f"]) == 50.0, hit)
hit15 = WX.lookup(et("2026-11-20T12:16:00"), idx)
check("15-min weather covers 12:16", hit15 and float(hit15["temp_f"]) == 51.8, hit15)

# cache merge prefers 15-min at same ts
same = dict(wx_rows[0], source="open-meteo-forecast-15min", interval_min=15, temp_f=55)
by = WX.load_cache(wx_path)
WX.merge_rows(by, [same])
check("15-min beats archive at same ts", float(by[wx_rows[0]["ts_utc"]]["temp_f"]) == 55)

# update_cache with mocked fetch does not use the network
called = {"arch": 0, "recent": 0}

def fake_arch(start, end, timeout=120):
    called["arch"] += 1
    return [dict(wx_rows[0], ts_utc=utc_key("2026-03-30T00:00:00"),
                 ts_local_et="2026-03-30T00:00:00-04:00")]

def fake_recent(past_days=2, forecast_days=1, timeout=60):
    called["recent"] += 1
    return [wx_rows[1]]

empty_cache = wxdir / "empty.csv"
WX.update_cache(empty_cache, start=date(2026, 3, 30), end=date(2026, 3, 30),
                fetch_archive_fn=fake_arch, fetch_recent_fn=fake_recent, today=date(2026, 3, 31))
check("mocked weather update used no live API hooks besides fakes", called["arch"] == 1 and called["recent"] == 1)
check("mocked archive landed in cache", utc_key("2026-03-30T00:00:00") in WX.load_cache(empty_cache))

# Clean masters
cols4 = ["ts_utc", "ts_local_et", "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa",
         "room_temp_f", "room_rh_pct", "room_vpd_kpa",
         "out2_exhaust_speed", "lights_on", "period", "stage", "flags", "source"]
rows4 = [
    {"ts_utc": utc_key("2026-11-20T12:00:00"), "ts_local_et": "2026-11-20T12:00:00-05:00",
     "tent_temp_f": "76", "tent_rh_pct": "55", "tent_vpd_kpa": "1.2",
     "room_temp_f": "72", "room_rh_pct": "45", "room_vpd_kpa": "1.5",
     "out2_exhaust_speed": "2", "lights_on": "1", "period": "day", "stage": "flower_1_4",
     "flags": "", "source": "test"},
    {"ts_utc": utc_key("2026-11-20T12:16:00"), "ts_local_et": "2026-11-20T12:16:00-05:00",
     "tent_temp_f": "76.2", "tent_rh_pct": "54", "tent_vpd_kpa": "1.22",
     "room_temp_f": "72.1", "room_rh_pct": "45", "room_vpd_kpa": "1.5",
     "out2_exhaust_speed": "2", "lights_on": "1", "period": "day", "stage": "flower_1_4",
     "flags": "", "source": "test"},
]
with open(clean / "tent_4x4.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols4); w.writeheader(); w.writerows(rows4)

cols2 = ["ts_utc", "ts_local_et", "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa",
         "room_temp_f", "room_rh_pct", "room_vpd_kpa", "exhaust_speed",
         "lights_on", "period", "stage", "flags", "source"]
rows2 = [
    {"ts_utc": utc_key("2026-11-20T12:00:00"), "ts_local_et": "2026-11-20T12:00:00-05:00",
     "tent_temp_f": "75", "tent_rh_pct": "60", "tent_vpd_kpa": "1.1",
     "room_temp_f": "", "room_rh_pct": "", "room_vpd_kpa": "",
     "exhaust_speed": "1", "lights_on": "1", "period": "day", "stage": "veg",
     "flags": "", "source": "test"},
    {"ts_utc": utc_key("2026-11-20T12:16:00"), "ts_local_et": "2026-11-20T12:16:00-05:00",
     "tent_temp_f": "75.1", "tent_rh_pct": "59", "tent_vpd_kpa": "1.12",
     "room_temp_f": "", "room_rh_pct": "", "room_vpd_kpa": "",
     "exhaust_speed": "1", "lights_on": "1", "period": "day", "stage": "veg",
     "flags": "", "source": "test"},
]
with open(clean / "tent_2x2.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols2); w.writeheader(); w.writerows(rows2)

# Sample at 12:16 with humidifier + 4x4 modes
scols = list(S.COLS)
srow = {c: "" for c in scols}
srow.update({
    "ts_utc": utc_key("2026-11-20T12:16:00"), "ts_local_et": "2026-11-20T12:16:00-05:00",
    "t4_inline_fan_mode": "on", "t4_inline_fan_set": "2", "t4_inline_fan_cur": "2",
    "t2_hum_state": "on", "t2_hum_mode": "manual", "t2_hum_mist": "0",
    "t2_fan_mode": "on", "t2_fan_setting": "1",
    "t2_ai_action": "hold", "t2_ai_hum_action": "up",
    "t4_soil_plant_a_moisture_pct": "28.5", "t4_soil_plant_a_temp_f": "73.4",
    "t4_soil_plant_a_battery_pct": "100",
    "t2_soil_plant_b_moisture_pct": "53.6", "t2_soil_plant_b_temp_f": "73.7",
    "t2_soil_plant_b_battery_pct": "100",
    "t2_soil_plant_c_moisture_pct": "45.2", "t2_soil_plant_c_temp_f": "73.5",
    "t2_soil_plant_c_battery_pct": "98",
})
with open(samples / "2026-11-20.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=scols); w.writeheader(); w.writerow(srow)

# tentlog: humidifier probe + host at 12:00, still valid at 12:16 (sticky host; probe within 15m? 16 min - bump to 12:05)
def tlog_row(ts, eid, state):
    dt = et(ts).astimezone(UTC)
    return {"ts_utc": dt.isoformat(), "ts_local": et(ts).isoformat(), "entity_id": eid, "state": state}

trows = [
    tlog_row("2026-11-20T12:00:00", "sensor.aerostream_h05_probe_temperature", "76.2"),
    tlog_row("2026-11-20T12:00:00", "sensor.aerostream_h05_probe_humidity", "56.0"),
    tlog_row("2026-11-20T12:00:00", "sensor.aerostream_h05_probe_vpd", "1.34"),
    tlog_row("2026-11-20T12:00:00", "input_text.tentai_active_host", "grow-rig"),
    tlog_row("2026-11-20T12:10:00", "sensor.aerostream_h05_probe_temperature", "76.3"),
]
with open(tlog / "tent_2026-11-20.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["ts_utc", "ts_local", "entity_id", "state"])
    w.writeheader(); w.writerows(trows)

# decisions: 4x4 uses p2_suggest/p5_suggest; 2x2 uses action
d4 = td / "decisions.csv"
with open(d4, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["ts_local", "p2_suggest", "p5_suggest", "reason", "applied"])
    w.writeheader()
    w.writerow({"ts_local": "2026-11-20T12:15:00-05:00", "p2_suggest": "hold", "p5_suggest": "up",
                "reason": "test", "applied": "no"})
d2 = td / "decisions2x2.csv"
with open(d2, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["ts_local", "action", "hum_action", "reason", "applied"])
    w.writeheader()
    w.writerow({"ts_local": "2026-11-20T12:15:00-05:00", "action": "hold", "hum_action": "up",
                "reason": "rh low", "applied": "yes"})


# Watering log + DHT11 room sensor (files live next to clean/, as in history/)
with open(td / "watering_log.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["ts_utc","ts_local_et","tent","kind","volume_ml","nutrients","dose","ph_in","ec_ppm_in","runoff_ml","runoff_ph","runoff_ec_ppm","notes","source"])
    w.writeheader()
    w.writerow({"ts_utc": utc_key("2026-11-20T11:50:00"), "ts_local_et": "2026-11-20T11:50:00-05:00",
                "tent": "4x4", "kind": "water", "volume_ml": "2000", "nutrients": "", "dose": "",
                "ph_in": "", "ec_ppm_in": "", "runoff_ml": "", "runoff_ph": "", "runoff_ec_ppm": "",
                "notes": "test water", "source": "test"})
    w.writerow({"ts_utc": utc_key("2026-11-20T12:16:00"), "ts_local_et": "2026-11-20T12:16:00-05:00",
                "tent": "2x2", "kind": "feed", "volume_ml": "500", "nutrients": "Jack's", "dose": "",
                "ph_in": "6.2", "ec_ppm_in": "", "runoff_ml": "", "runoff_ph": "", "runoff_ec_ppm": "",
                "notes": "", "source": "test"})
with open(td / "dht11_room2x2.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["ts_utc","ts_local_et","temp_c","temp_f","rh_pct","vpd_kpa","gpio","status"])
    w.writeheader()
    w.writerow({"ts_utc": utc_key("2026-11-20T12:00:00"), "ts_local_et": "2026-11-20T12:00:00-05:00",
                "temp_c": "22", "temp_f": "71.6", "rh_pct": "48", "vpd_kpa": "1.38", "gpio": "4", "status": "ok"})

result = B.run(
    clean_dir=clean, sample_dir=samples, full_dir=full, tentlog_dir=tlog,
    decisions_4=d4, decisions_2=d2, writer_log=td / "writer_log.csv",
    weather_cache=wx_path, rebuild=True, update_weather=False,
)
f4 = list(csv.DictReader(open(full / "tent_4x4_full.csv")))
f2 = list(csv.DictReader(open(full / "tent_2x2_full.csv")))
check("4x4 full has two rows", len(f4) == 2, len(f4))
check("2x2 full has two rows", len(f2) == 2, len(f2))
check("2x2 room copied from 4x4 at 12:00",
      f2[0]["room_temp_f"] == "72" and f2[0]["room_source"] == "4x4_controller",
      (f2[0]["room_temp_f"], f2[0]["room_source"]))
check("4x4 room_source is 4x4_controller", f4[0]["room_source"] == "4x4_controller")
check("weather on 4x4 12:16 is 15-min", f4[1]["wx_temp_f"] == "51.8" and "15min" in f4[1]["wx_source"],
      (f4[1]["wx_temp_f"], f4[1]["wx_source"]))
check("4x4 sample port mode landed", f4[1]["exhaust_mode"] == "on" and f4[1]["exhaust_set"] == "2")
check("2x2 humidifier from sample", f2[1]["hum_state"] == "on" and f2[1]["hum_mode"] == "manual")
check("2x2 probe from tentlog", f2[1]["hum_probe_temp_f"] == "76.3", f2[1]["hum_probe_temp_f"])
check("4x4 decision joined as p2/p5", f4[1]["ai_action"] == "hold/up" and f4[1]["ai_p2_suggest"] == "hold",
      f4[1]["ai_action"])
check("2x2 decision joined", f2[1]["ai_action"] == "hold" and f2[1]["ai_hum_action"] == "up")
check("active host from tentlog (sticky)", f4[1]["active_host"] == "grow-rig" and f4[1]["writer"] == "grow-rig")
check("light phase preserved", f4[0]["period"] == "day" and f2[0]["stage"] == "veg")
check("watering joined on 4x4", f4[0]["minutes_since_last_watering"] == "10" and f4[0]["last_watering_volume_ml"] == "2000",
      (f4[0].get("minutes_since_last_watering"), f4[0].get("last_watering_volume_ml")))
check("watering event on 2x2 at 12:16", f2[1]["watering_event"] == "1" and f2[1]["watering_volume_ml"] == "500",
      (f2[1].get("watering_event"), f2[1].get("watering_volume_ml")))
check("2x2 dht11 room fields", f2[0]["room2x2_temp_f"] == "71.6" and f2[0]["room2x2_source"] == "dht11",
      (f2[0].get("room2x2_temp_f"), f2[0].get("room2x2_source")))
check("soil columns exist on both full schemas",
      "soil_plant_a_moisture_pct" in f4[0]
      and "soil_plant_b_moisture_pct" in f2[0]
      and "soil_plant_c_moisture_pct" in f2[0])
check("older full rows leave soil blank",
      f4[0]["soil_plant_a_moisture_pct"] == ""
      and f2[0]["soil_plant_b_moisture_pct"] == ""
      and f2[0]["soil_plant_c_moisture_pct"] == "")
check("4x4 Plant A soil from sample at 12:16",
      f4[1]["soil_plant_a_moisture_pct"] == "28.5"
      and f4[1]["soil_plant_a_temp_f"] == "73.4"
      and f4[1]["soil_plant_a_battery_pct"] == "100")
check("2x2 Plant B and Plant C soil from sample at 12:16",
      f2[1]["soil_plant_b_moisture_pct"] == "53.6"
      and f2[1]["soil_plant_c_moisture_pct"] == "45.2"
      and f2[1]["soil_plant_c_battery_pct"] == "98")

# append only the new clean row
rows4.append({"ts_utc": utc_key("2026-11-20T12:17:00"), "ts_local_et": "2026-11-20T12:17:00-05:00",
              "tent_temp_f": "76.3", "tent_rh_pct": "54", "tent_vpd_kpa": "1.22",
              "room_temp_f": "72.1", "room_rh_pct": "45", "room_vpd_kpa": "1.5",
              "out2_exhaust_speed": "2", "lights_on": "1", "period": "day", "stage": "flower_1_4",
              "flags": "", "source": "test"})
with open(clean / "tent_4x4.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols4); w.writeheader(); w.writerows(rows4)
result2 = B.run(
    clean_dir=clean, sample_dir=samples, full_dir=full, tentlog_dir=tlog,
    decisions_4=d4, decisions_2=d2, writer_log=td / "writer_log.csv",
    weather_cache=wx_path, rebuild=False, update_weather=False,
)
f4b = list(csv.DictReader(open(full / "tent_4x4_full.csv")))
check("append adds only the new minute", len(f4b) == 3 and result2["stats"]["4x4"]["added"] == 1, (len(f4b), result2["stats"]["4x4"]))
check("test did not write the live history/full", full.resolve() != (Path.home() / "tentai" / "history" / "full").resolve())

# sampler 4x4 action mapping
dec_td = td / "decisions_map.csv"
with open(dec_td, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["ts_local", "p2_suggest", "p5_suggest", "applied"])
    w.writeheader()
    w.writerow({"ts_local": "2026-11-20T12:15:00-05:00", "p2_suggest": "hold", "p5_suggest": "down", "applied": "no"})
check("format_4x4_action hold/down", S.format_4x4_action_from_row({"p2_suggest": "hold", "p5_suggest": "down"}) == "hold/down")
check("format_4x4_action empty", S.format_4x4_action_from_row({}) == "")
action = S.last_4x4_action(dec_td)
check("last_4x4_action reads p2/p5", action == "hold/down", action)

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
