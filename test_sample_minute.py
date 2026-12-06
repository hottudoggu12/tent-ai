#!/usr/bin/env python3
"""Unit tests for the read-only 1-minute sampler. Never talks to HA or writes ports."""
import csv, gzip, json, os, sys, tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.expanduser("~/tentai/tools"))
import sample_minute as S

TZ = ZoneInfo("America/New_York")
fails = 0

def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond

td = Path(tempfile.mkdtemp(prefix="tent_sample_test_"))
states = {
    S.ENT["t4_tent_temp_f"]: {"state": "76.5"},
    S.ENT["t4_tent_rh_pct"]: {"state": "61.2"},
    S.ENT["t4_tent_vpd_kpa"]: {"state": "1.18"},
    S.ENT["t4_room_temp_f"]: {"state": "73.4"},
    S.ENT["t4_room_rh_pct"]: {"state": "44.1"},
    S.ENT["t4_room_vpd_kpa"]: {"state": "1.57"},
    S.ENT["t4_co2_ppm"]: {"state": "700"},
    S.ENT["t4_light_level_0_10"]: {"state": "100.0"},
    S.ENT["t4_light_cur"]: {"state": "10"},
    S.ENT["t4_inline_fan_cur"]: {"state": "2"},
    S.ENT["t4_heater_cur"]: {"state": "0"},
    S.ENT["t4_dehumidifier_cur"]: {"state": "unavailable"},
    S.ENT["t4_canopy_fan_cur"]: {"state": "3"},
    S.ENT["t4_light_fan_cur"]: {"state": "10"},
    S.ENT["t2_tent_temp_f"]: {"state": "75.2"},
    S.ENT["t2_tent_rh_pct"]: {"state": "62.0"},
    S.ENT["t2_tent_vpd_kpa"]: {"state": "1.12"},
    S.ENT["t2_exhaust"]: {"state": "1"},
    S.ENT["t2_fan_setting"]: {"state": "1"},
    S.ENT["t2_fan_mode"]: {"state": "on"},
}

# equipment mode / set / on-off
states[S.ENT["t4_light_mode"]] = {"state": "scheduled"}
states[S.ENT["t4_light_set"]] = {"state": "6"}
states[S.ENT["t4_light_on"]] = {"state": "on"}
states[S.ENT["t4_heater_mode"]] = {"state": "on"}
states[S.ENT["t4_heater_set"]] = {"state": "0"}
states[S.ENT["t4_heater_on"]] = {"state": "off"}
states[S.ENT["t4_dehumidifier_mode"]] = {"state": "unavailable"}
states[S.ENT["t4_dehumidifier_set"]] = {"state": "unavailable"}
states[S.ENT["t4_dehumidifier_on"]] = {"state": "unavailable"}
states[S.ENT["t4_inline_fan_mode"]] = {"state": "on"}
states[S.ENT["t4_inline_fan_set"]] = {"state": "2"}
states[S.ENT["t4_inline_fan_on"]] = {"state": "on"}
states[S.ENT["t4_canopy_fan_mode"]] = {"state": "on"}
states[S.ENT["t4_canopy_fan_set"]] = {"state": "3"}
states[S.ENT["t4_canopy_fan_on"]] = {"state": "on"}
states[S.ENT["t4_light_fan_mode"]] = {"state": "scheduled"}
states[S.ENT["t4_light_fan_set"]] = {"state": "10"}
states[S.ENT["t4_light_fan_on"]] = {"state": "on"}
states[S.ENT["t2_hum_state"]] = {"state": "on", "attributes": {"mode": "manual"}}
states[S.ENT["t2_hum_mist"]] = {"state": "0"}
states[S.ENT["t4_soil_plant_a_moisture_pct"]] = {"state": "28.5"}
states[S.ENT["t4_soil_plant_a_temp_f"]] = {"state": "73.4"}
states[S.ENT["t4_soil_plant_a_battery_pct"]] = {"state": "100"}
states[S.ENT["t2_soil_plant_b_moisture_pct"]] = {"state": "53.6"}
states[S.ENT["t2_soil_plant_b_temp_f"]] = {"state": "73.7"}
states[S.ENT["t2_soil_plant_b_battery_pct"]] = {"state": "100"}
states[S.ENT["t2_soil_plant_c_moisture_pct"]] = {"state": "45.2"}
states[S.ENT["t2_soil_plant_c_temp_f"]] = {"state": "73.5"}
states[S.ENT["t2_soil_plant_c_battery_pct"]] = {"state": "100"}

sf = td / "states.json"
sf.write_text(json.dumps(states))
now = datetime(2026, 11, 28, 21, 47, 33, tzinfo=TZ)
row, path, _ = S.run(states_file=sf, out_dir=td, now=now, rotate_files=False)
rows = list(csv.DictReader(open(path)))
check("floors to the minute", row["ts_local_et"] == "2026-11-28T21:47:00-05:00", row["ts_local_et"])
check("4x4 tent and room are separate",
      abs(float(rows[0]["t4_tent_temp_f"]) - 76.5) < 1e-6 and abs(float(rows[0]["t4_room_temp_f"]) - 73.4) < 1e-6)
check("HA light 100% stored as 0-10", abs(float(rows[0]["t4_light_level_0_10"]) - 10.0) < 1e-6, rows[0]["t4_light_level_0_10"])
check("2x2 BLE readings logged", abs(float(rows[0]["t2_tent_temp_f"]) - 75.2) < 1e-6 and rows[0]["t2_exhaust"] == "1")

check("4x4 light equipment logged", rows[0]["t4_light_mode"] == "scheduled" and rows[0]["t4_light_set"] == "6" and rows[0]["t4_light_on"] == "1")
check("4x4 heater is off and logged", rows[0]["t4_heater_on"] == "0" and rows[0]["t4_heater_cur"] == "0")
check("4x4 dehum unavailable left blank", rows[0]["t4_dehumidifier_on"] == "" or rows[0]["t4_dehumidifier_mode"] in ("", "unavailable"))
check("2x2 humidifier state and mode logged", rows[0]["t2_hum_state"] == "on" and rows[0]["t2_hum_mode"] == "manual" and rows[0]["t2_hum_mist"] == "0")
check("derived feature columns exist", all(k in rows[0] for k in ("t4_heater_on","t4_dehumidifier_on","t4_light_on")))
check("soil columns exist on the sample schema",
      all(k in S.COLS and k in rows[0] for k in (
          "t4_soil_plant_a_moisture_pct", "t4_soil_plant_a_temp_f", "t4_soil_plant_a_battery_pct",
          "t2_soil_plant_b_moisture_pct", "t2_soil_plant_b_temp_f", "t2_soil_plant_b_battery_pct",
          "t2_soil_plant_c_moisture_pct", "t2_soil_plant_c_temp_f", "t2_soil_plant_c_battery_pct")))
check("4x4 Plant A soil logged", abs(float(rows[0]["t4_soil_plant_a_moisture_pct"]) - 28.5) < 1e-6
      and abs(float(rows[0]["t4_soil_plant_a_temp_f"]) - 73.4) < 1e-6
      and rows[0]["t4_soil_plant_a_battery_pct"] == "100")
check("2x2 Plant B and Plant C soil logged",
      abs(float(rows[0]["t2_soil_plant_b_moisture_pct"]) - 53.6) < 1e-6
      and abs(float(rows[0]["t2_soil_plant_c_moisture_pct"]) - 45.2) < 1e-6)

check("unavailable ports left blank, not written as text", rows[0].get("t4_dehumidifier_cur","") == "")
check("no flags when readings present", rows[0]["flags"] == "")
# dropout
row2, _, _ = S.run(states_file=td / "empty.json" if False else None, out_dir=td, now=now, rotate_files=False)
# actually write empty states file
empty = td / "empty.json"; empty.write_text("{}")
row2, path2, _ = S.run(states_file=empty, out_dir=td, now=now.replace(minute=48), rotate_files=False)
check("missing tent probes flagged dropout", "dropout" in (row2.get("flags") or ""), row2.get("flags"))
check("missing soil is blank, not a dropout by itself",
      row2.get("t4_soil_plant_a_moisture_pct") in (None, "") and "soil" not in (row2.get("flags") or ""))

# header upgrade on an older daily file
legacy = td / "2026-11-21.csv"
legacy.write_text("ts_utc,ts_local_et,t4_tent_temp_f,flags\n2026-11-21T16:00:00Z,2026-11-21T11:00:00-05:00,76,\n")
check("ensure_header adds soil columns", S.ensure_header(legacy) is True)
leg = list(csv.DictReader(open(legacy)))
check("upgraded file keeps old values and blanks new soil cols",
      leg[0]["t4_tent_temp_f"] == "76" and "t4_soil_plant_a_moisture_pct" in leg[0]
      and leg[0]["t4_soil_plant_a_moisture_pct"] == ""
      and "t2_soil_plant_b_moisture_pct" in leg[0])
check("ensure_header is a no-op when already current", S.ensure_header(legacy) is False)

# backfill from a fake history dict (no HA)
from datetime import timezone as _tz
when = datetime(2026, 11, 21, 16, 0, tzinfo=_tz.utc)
hist = {
    S.SOIL_ENT["t4_soil_plant_a_moisture_pct"]: [(when.replace(minute=0), "30.0")],
    S.SOIL_ENT["t4_soil_plant_a_temp_f"]: [(when.replace(minute=0), "72.0")],
    S.SOIL_ENT["t4_soil_plant_a_battery_pct"]: [(when.replace(minute=0), "99")],
}
touched, filled = S.backfill_soil_csv(legacy, hist)
leg2 = list(csv.DictReader(open(legacy)))
check("backfill fills blank Plant A soil", touched == 1 and filled >= 3
      and abs(float(leg2[0]["t4_soil_plant_a_moisture_pct"]) - 30) < 1e-6
      and leg2[0]["t4_soil_plant_a_battery_pct"] == "99", (touched, filled, leg2[0]))
# later history must not overwrite an already-filled cell
hist2 = {S.SOIL_ENT["t4_soil_plant_a_moisture_pct"]: [(when.replace(minute=0), "11")]}
S.backfill_soil_csv(legacy, hist2)
leg3 = list(csv.DictReader(open(legacy)))
check("backfill does not overwrite a filled soil cell", abs(float(leg3[0]["t4_soil_plant_a_moisture_pct"]) - 30) < 1e-6)

# rotate/compress
old = td / "2026-11-20.csv"
old.write_text("ts_utc\nold\n")
acts = S.rotate(td, now=now, keep_uncompressed=2, keep_gz=180)
check("old csv gzipped and removed", (td / "2026-11-20.csv.gz").exists() and not old.exists(), acts)
with gzip.open(td / "2026-11-20.csv.gz", "rt") as f:
    check("gzip contents preserved", "old" in f.read())
# very old gz deleted
ancient = td / "2025-01-01.csv.gz"
gzip.open(ancient, "wt").write("x")
acts = S.rotate(td, now=now, keep_uncompressed=2, keep_gz=30)
check("ancient gz deleted", not ancient.exists(), acts)

# never points at a write API
src = Path(S.__file__).read_text()

check("format_4x4_action hold/down", S.format_4x4_action_from_row({"p2_suggest": "hold", "p5_suggest": "down"}) == "hold/down")
check("format_4x4_action empty row", S.format_4x4_action_from_row({}) == "")
import csv as _csv
dec_tmp = td / "decisions_map.csv"
with open(dec_tmp, "w", newline="") as _f:
    _w = _csv.DictWriter(_f, fieldnames=["ts_local", "p2_suggest", "p5_suggest", "applied"])
    _w.writeheader()
    _w.writerow({"ts_local": "2026-11-20T12:15:00-05:00", "p2_suggest": "hold", "p5_suggest": "up", "applied": "no"})
check("last_4x4_action reads p2/p5", S.last_4x4_action(dec_tmp) == "hold/up")

check("sampler has no HA POST or port write",
      "/api/services" not in src and "set_value" not in src and "ha_post" not in src)
check("test wrote to a temp dir, not history/samples", td.resolve() != S.SAMPLE_DIR.resolve())

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
