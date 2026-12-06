#!/usr/bin/env python3
"""Response-model unit tests with a tiny synthetic model. No HA, no devices."""
import json, tempfile
from pathlib import Path
import response_model as RM

fails = 0
def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond

# Isolated model file
td = Path(tempfile.mkdtemp())
RM.MODEL_FILE = td / "response_models.json"
RM.PRED_LOG = td / "predictions.csv"
RM._CACHE["mtime"] = None
RM._CACHE["data"] = None

# One +1 exhaust step drops T 0.2F and RH 0.5 in 25 min; persist 1:1
model = {
    "version": 1, "horizon_min": 25,
    "tents": {"4x4": {"by_period": {
        "day": {
            "temp_f": {"n": 100, "b0": 0, "g_exh": -0.2, "g_can": 0, "persist": 1.0, "g_heater": 0},
            "rh": {"n": 100, "b0": 0, "g_exh": -0.5, "g_can": 0, "persist": 1.0, "g_heater": 0},
            "vpd": {"n": 100, "b0": 0, "g_exh": 0.02, "g_can": 0, "persist": 1.0, "g_heater": 0},
        }
    }}}
}
RM.MODEL_FILE.write_text(json.dumps(model))
d = RM.load(force=True)
pred_hold = RM.predict_state("4x4", "day", 76.5, 61.0, 1.2, 0, 0, {"temp_f": 0, "rh": 0, "vpd": 0})
pred_up = RM.predict_state("4x4", "day", 76.5, 61.0, 1.2, 1, 0, {"temp_f": 0, "rh": 0, "vpd": 0})
check("hold predicts almost no change", abs(pred_hold["temp_f"] - 76.5) < 1e-6 and abs(pred_hold["rh"] - 61.0) < 1e-6, pred_hold)
check("up drops T and RH", abs(pred_up["temp_f"] - 76.3) < 1e-6 and abs(pred_up["rh"] - 60.5) < 1e-6, pred_up)

targets = {"temp": (76, 80), "rh": (50, 60), "vpd": (1.0, 1.4)}
# RH 61 is just over the high; up should beat hold
legal = [("hold", 0, 0), ("up", 1, 0), ("down", -1, 0)]
picked = RM.choose("4x4", "day", 76.5, 61.0, 1.2, legal, targets)
check("mpc picks up when RH is just over high", picked and picked[0] == "up", picked[0] if picked else None)
# safety: advise in live still will not override a forced reason
action, info = RM.advise("4x4", "live", "day", 76.5, 66.0, 1.0, "up", "RH 66 is over cap 65, venting",
                         legal, targets, ts="2026-11-28T20:00:00")
check("safety-forced live does not replace the rule", action is None and info["forced"] is True, info)
# shadow never replaces
action, info = RM.advise("4x4", "shadow", "day", 76.5, 61.0, 1.2, "hold", "in band", legal, targets)
check("shadow does not replace the rule action", action is None and info["mpc"] == "up", info)
check("mode_for live/shadow/off", RM.mode_for("4x4", {"response_model": "shadow"}) == "shadow"
      and RM.mode_for("4x4", {"response_model": "live"}) == "live"
      and RM.mode_for("4x4", {}) == "off")

# ---- room (outside the tent) feature: optional, centered, never required ----
model2 = json.loads(json.dumps(model))
c = model2["tents"]["4x4"]["by_period"]["day"]["temp_f"]
c.update({"g_room_t": 0.05, "g_room_rh": 0.0, "m_room_t": -3.0, "m_room_rh": -10.0})
RM.MODEL_FILE.write_text(json.dumps(model2))
RM.load(force=True)
z = {"temp_f": 0, "rh": 0, "vpd": 0}
p_none = RM.predict_state("4x4", "day", 77.0, 60.0, 1.2, 0, 0, z)
p_mean = RM.predict_state("4x4", "day", 77.0, 60.0, 1.2, 0, 0, z, room={"temp_f": 74.0, "rh": 50.0})
p_cold = RM.predict_state("4x4", "day", 77.0, 60.0, 1.2, 0, 0, z, room={"temp_f": 67.0, "rh": 50.0})
check("missing room reading adds nothing", abs(p_none["temp_f"] - 77.0) < 1e-9, p_none)
check("room gap equal to training mean adds nothing", abs(p_mean["temp_f"] - 77.0) < 1e-9, p_mean)
check("colder room pulls tent T down by coeff*(gap-mean)", abs(p_cold["temp_f"] - (77.0 + 0.05 * (-10 + 3))) < 1e-9, p_cold)
check("room with a None field is ignored", abs(RM.predict_state("4x4", "day", 77.0, 60.0, 1.2, 0, 0, z, room={"temp_f": None, "rh": 50})["temp_f"] - 77.0) < 1e-9)
a, info = RM.advise("4x4", "shadow", "day", 77.0, 60.0, 1.2, "hold", "in band", legal, targets, room={"temp_f": 70.0, "rh": 45.0})
check("advise accepts room and stays shadow", a is None and info["mode"] == "shadow", info)


# load_4x4 / load_2x2 accept the clean master schema, including equipment flags
import tempfile as _tf
from pathlib import Path as _P
_td = _P(_tf.mkdtemp(prefix="tent_fit_clean_"))
_c4 = _td / "tent_4x4.csv"
_c4.write_text("ts_utc,ts_local_et,tent_temp_f,tent_rh_pct,tent_vpd_kpa,room_temp_f,room_rh_pct,"
               "out1_light_speed,out2_exhaust_speed,out3_heater_speed,out5_canopy_fan_speed,"
               "light_on,heater_on,dehu_on\n"
               "2026-11-28T21:47:00Z,2026-11-28T16:47:00-05:00,77.0,60.0,1.2,73.0,44.0,6,2,0,3,1,0,1\n")
_c2 = _td / "tent_2x2.csv"
_c2.write_text("ts_utc,ts_local_et,tent_temp_f,tent_rh_pct,tent_vpd_kpa,exhaust_speed,other_port_speed\n"
               "2026-11-28T21:47:00Z,2026-11-28T16:47:00-05:00,75.0,62.0,1.1,2,0\n")
import fit_response as FR
d4c = FR.load_4x4(_c4, "probe_room")
d2c = FR.load_2x2(_c2)
check("load_4x4 reads clean tent + room + flags",
      d4c["temp_f"][0] == 77.0 and d4c["room_t"][0] == 73.0 and d4c["heater"][0] == 0
      and d4c["light_on"][0] == 1.0 and d4c["heater_on"][0] == 0.0 and d4c["dehu_on"][0] == 1.0)
check("load_2x2 reads clean tent schema", d2c["temp_f"][0] == 75.0 and d2c["exh"][0] == 2)
check("soil features are None when the clean file has no soil columns",
      d4c.get("soil_plant_a_moisture_pct") == [None]
      and d2c.get("soil_plant_b_moisture_pct") == [None]
      and d2c.get("soil_plant_c_moisture_pct") == [None])

_c4s = _td / "tent_4x4_soil.csv"
_c4s.write_text("ts_utc,ts_local_et,tent_temp_f,tent_rh_pct,tent_vpd_kpa,room_temp_f,room_rh_pct,"
                "out1_light_speed,out2_exhaust_speed,out3_heater_speed,out5_canopy_fan_speed,"
                "light_on,heater_on,dehu_on,soil_plant_a_moisture_pct,soil_plant_a_temp_f,soil_plant_a_battery_pct\n"
                "2026-11-28T21:46:00Z,2026-11-28T16:46:00-05:00,77.0,60.0,1.2,73.0,44.0,6,2,0,3,1,0,1,,,\n"
                "2026-11-28T21:47:00Z,2026-11-28T16:47:00-05:00,77.0,60.0,1.2,73.0,44.0,6,2,0,3,1,0,1,28.5,73.4,100\n")
_c2s = _td / "tent_2x2_soil.csv"
_c2s.write_text("ts_utc,ts_local_et,tent_temp_f,tent_rh_pct,tent_vpd_kpa,exhaust_speed,other_port_speed,"
                "soil_plant_b_moisture_pct,soil_plant_b_temp_f,soil_plant_b_battery_pct,"
                "soil_plant_c_moisture_pct,soil_plant_c_temp_f,soil_plant_c_battery_pct\n"
                "2026-11-28T21:46:00Z,2026-11-28T16:46:00-05:00,75.0,62.0,1.1,2,0,,,,,,\n"
                "2026-11-28T21:47:00Z,2026-11-28T16:47:00-05:00,75.0,62.0,1.1,2,0,53.6,73.7,100,45.2,73.5,98\n")
d4s = FR.load_4x4(_c4s, "probe_room")
d2s = FR.load_2x2(_c2s)
check("load_4x4 tolerates blank then populated soil",
      d4s["temp_f"][0] == 77.0 and d4s["soil_plant_a_moisture_pct"][0] is None
      and d4s["soil_plant_a_moisture_pct"][1] == 28.5
      and d4s["soil_plant_a_battery_pct"][1] == 100)
check("load_2x2 tolerates blank then populated soil",
      d2s["soil_plant_b_moisture_pct"][0] is None
      and d2s["soil_plant_b_moisture_pct"][1] == 53.6
      and d2s["soil_plant_c_moisture_pct"][1] == 45.2)
# existing predict/choose still work with the same model; soil is not an input
pred = RM.predict_state("4x4", "day", 76.5, 61.0, 1.2, 0, 0, {"temp_f": 0, "rh": 0, "vpd": 0})
check("response model still predicts without soil features", pred and abs(pred["temp_f"] - 76.5) < 1e-6)


import fit_response as _FR2
X = [[1.0, 0.0], [1.0, 1.0], [1.0, 2.0]]
y = [0.0, 10.0, 20.0]
# down-weight the outlier-like first points equally vs emphasizing last
b1 = _FR2.lstsq(X, y, w=[1, 1, 1])
b2 = _FR2.lstsq(X, y, w=[0.25, 1, 1.5])
check("weighted lstsq still fits a line", b1 is not None and b2 is not None and abs(b1[1]-10) < 0.05 and b2[1] > 0)
print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
