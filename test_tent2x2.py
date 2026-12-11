#!/usr/bin/env python3
"""Unit tests for the 2x2 tent AI rules and hard limits. Run: python3 test_tent2x2.py"""
import sys, os, copy, json
from datetime import datetime, timedelta
sys.path.insert(0, os.path.expanduser("~/tentai"))
import tent2x2 as T
import tempfile
_td = tempfile.mkdtemp(prefix="tent2x2_test_")
T.DECISIONS2 = os.path.join(_td, "decisions2x2.csv")
T.CAL_LOG = os.path.join(_td, "calibration_log.csv")
T.CAL_EVENTS = os.path.join(_td, "calibration_events.csv")
C_LIVE = T.cfg()
C = copy.deepcopy(C_LIVE)
C["sensor_offsets"] = {"tent_temp_f": 0.0, "tent_rh": 0.0}
TZ = T.L.TZ

def R(t, rh, vpd, setting=4, mode="on", hour=12, minute=0, hum=None, rh_updated=None):
    now = datetime(2026, 11, 28, hour, minute, tzinfo=TZ)
    st = {"sensor.tent_2x2_temperature": {"state": str(t)}, "sensor.tent_2x2_humidity": {"state": str(rh)}, "sensor.tent_2x2_vpd": {"state": str(vpd)},
          "sensor.tent_2x2_fan_level": {"state": str(setting)}, "sensor.tent_2x2_fan_mode": {"state": mode}, "number.tent_2x2_fan_level_setting": {"state": str(setting)}}
    if rh_updated is not None:
        raw = rh_updated.isoformat() if hasattr(rh_updated, "isoformat") else str(rh_updated)
        st["sensor.tent_2x2_humidity"]["last_updated"] = raw
    if hum is not None:  # (mode, level, water) or (mode, level, water, water_warning)
        warn = bool(hum[3]) if len(hum) > 3 else False
        st["humidifier.aerostream_h05_humidifier"] = {"state": "on", "attributes": {"mode": hum[0], "water_warning": warn}}
        st["number.aerostream_h05_mist_level"] = {"state": str(hum[1])}
        st["sensor.aerostream_h05_water_level"] = {"state": str(hum[2])}
        st["binary_sensor.aerostream_h05_connected"] = {"state": "on"}
    return T.readings(st, now, C)

def act(r, tr=None): return T.decide(r, tr or {}, C)[0]
ok = 0
def check(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name); ok += (not cond)

# periods use the 2x2's own schedule (05:00-23:00)
check("04:59 is night", R(72, 65, 1.0, hour=4, minute=59)["period"] == "night")
check("05:00 is day", R(78, 65, 1.0, hour=5)["period"] == "day")
check("22:59 is day", R(78, 65, 1.0, hour=22, minute=59)["period"] == "day")
check("23:00 is night", R(72, 65, 1.0, hour=23)["period"] == "night")
check("targets day 75-80", R(78, 65, 1.0, hour=12)["tgt"] == (75, 80))
check("targets night 70-74", R(72, 65, 1.0, hour=2)["tgt"] == (70, 74))
# decisions
check("in band holds", act(R(78, 65, 0.95)) == "hold")
check("hot -> up", act(R(82, 65, 1.3)) == "up")
check("cold + dry (low RH) -> down", act(R(74, 52, 1.34)) == "down")
check("high RH, temp ok -> up", act(R(77.5, 76, 0.6)) == "up")
check("RH low alone, temp ok -> down", act(R(77.5, 52, 0.95)) == "down")
check("temp low but RH high -> no down (RH cap)", act(R(74, 76, 0.7)) != "down")
check("never up when RH low even if VPD low-ish", act(R(77, 52, 0.7)) != "up")
check("trending back into band waits", act(R(74.9, 65, 1.0), {"temp": 1.5}) == "hold")
# limits
now = datetime(2026, 11, 28, 12, 0, tzinfo=TZ)
r = R(74, 52, 1.34, setting=4); st = {}
check("step down allowed 4->3", T.check_limit("down", r, st, C)[0] == 3)
check("down 1->0 is allowed", T.check_limit("down", R(74, 52, 1.34, setting=1), st, C)[0] == 0)
check("exhaust floor blocks 1->0 at RH 62", T.check_limit("down", R(68, 62, 0.9, setting=1), st, C)[0] is None)
check("exhaust floor blocks 1->0 at RH 58 (release 58, ctrlfix)", T.check_limit("down", R(68, 58, 1.0, setting=1), st, C)[0] is None)
check("exhaust floor still allows 2->1 at RH 62", T.check_limit("down", R(68, 62, 0.9, setting=2), st, C)[0] == 1)
check("exhaust floor releases when RH below 58", T.check_limit("down", R(74, 57, 1.3, setting=1), st, C)[0] == 0)
check("exhaust floor never blocks up from 0", T.check_limit("up", R(80, 62, 1.0, setting=0), st, C)[0] == 1)
# 2026-12-09 18:00 tune: watch release_rh (66) is honored by the exhaust-floor guard
check("floor guard honors watch release_rh 66 at RH 65", T.check_limit("down", dict(R(76, 65, 1.1, setting=1), floor_release=True, release_rh=66.0), copy.deepcopy(st), C)[0] == 0)
check("floor guard still blocks at RH 66 with release_rh 66", T.check_limit("down", dict(R(76, 66, 1.05, setting=1), floor_release=True, release_rh=66.0), copy.deepcopy(st), C)[0] is None)
check("cycle release without release_rh still needs RH < 64", T.check_limit("down", dict(R(76, 65, 1.1, setting=1), floor_release=True), copy.deepcopy(st), C)[0] is None)
check("release_rh ignored without floor_release", T.check_limit("down", dict(R(76, 62, 1.2, setting=1), release_rh=66.0), copy.deepcopy(st), C)[0] is None)
check("at min 0 blocks down", T.check_limit("down", R(74, 52, 1.34, setting=0), st, C)[0] is None)
check("fan can go 8 -> 9 (8 is not a cap)", T.check_limit("up", R(85, 52, 1.34, setting=8), dict(st), C)[0] == 9)
check("at max 10 blocks up", T.check_limit("up", R(85, 52, 1.34, setting=10), dict(st), C)[0] is None)
check("auto mode blocks write", T.check_limit("down", R(74, 52, 1.34, setting=4, mode="auto"), st, C)[0] is None)
check("cooldown 20m blocks at 5m", T.check_limit("down", r, {"last_change": (now - timedelta(minutes=5)).isoformat()}, C)[0] is None)
check("cooldown 20m still settling at 13m", T.check_limit("down", r, {"last_change": (now - timedelta(minutes=13)).isoformat(), "hist": [{"ts": (now - timedelta(minutes=13)).isoformat(), "dir": "down", "from": 5, "to": 4}]}, C)[0] is None)
check("after 21m ok", T.check_limit("down", r, {"last_change": (now - timedelta(minutes=21)).isoformat(), "hist": [{"ts": (now - timedelta(minutes=21)).isoformat(), "dir": "down", "from": 5, "to": 4}]}, C)[0] == 3)
h3 = [{"ts": (now - timedelta(minutes=m)).isoformat(), "dir": "down", "from": 7, "to": 6} for m in (50, 35, 20)]
check("max 3/hour blocks", T.check_limit("down", r, {"hist": h3, "last_change": h3[-1]["ts"]}, C)[0] is None)
check("reversal within 30m blocks", T.check_limit("up", R(82, 65, 1.3, setting=4), {"hist": [{"ts": (now - timedelta(minutes=20)).isoformat(), "dir": "down", "from": 5, "to": 4}], "last_change": (now - timedelta(minutes=20)).isoformat()}, C)[0] is None)
check("reversal after 31m ok", T.check_limit("up", R(82, 65, 1.3, setting=4), {"hist": [{"ts": (now - timedelta(minutes=31)).isoformat(), "dir": "down", "from": 5, "to": 4}], "last_change": (now - timedelta(minutes=31)).isoformat()}, C)[0] == 5)
check("within 20m after flip blocks", T.check_limit("down", R(74, 52, 1.34, setting=4, hour=5, minute=10), st, C)[0] is None)
check("within 20m before flip blocks", T.check_limit("down", R(74, 52, 1.34, setting=4, hour=22, minute=45), st, C)[0] is None)
check("paused blocks", T.check_limit("down", r, {"paused_until": (now + timedelta(minutes=30)).isoformat()}, C)[0] is None)
_rv = {"hist": [{"ts": (now - timedelta(minutes=10)).isoformat(), "dir": "down", "from": 1, "to": 0}], "last_change": (now - timedelta(minutes=10)).isoformat()}
check("RH over cap vent skips cooldown and reversal", T.check_limit("up", R(68, 72, 0.6, setting=0), dict(_rv), C)[0] == 1)
check("RH under cap up still waits on cooldown", T.check_limit("up", R(68, 66, 0.7, setting=0), dict(_rv), C)[0] is None)
check("RH over cap does not let down skip cooldown", T.check_limit("down", R(68, 72, 0.6, setting=2), dict(_rv), C)[0] is None)
check("RH over cap vent still honors pause", T.check_limit("up", R(68, 72, 0.6, setting=0), dict(_rv, paused_until=(now + timedelta(minutes=30)).isoformat()), C)[0] is None)
_h3 = [{"ts": (now - timedelta(minutes=m)).isoformat(), "dir": "down", "from": 2, "to": 1} for m in (50, 30, 10)]
check("RH over cap vent still honors hourly cap", T.check_limit("up", R(68, 72, 0.6, setting=0), {"hist": _h3, "last_change": _h3[-1]["ts"]}, C)[0] is None)
# only one writable entity, bounds enforced on write
check("writable set is exactly fan setting + mist level", T.WRITABLE == {"number.tent_2x2_fan_level_setting", "number.aerostream_h05_mist_level"})
try:
    T.apply_level(-1, C); check("apply_level(-1) rejected", False)
except AssertionError: check("apply_level(-1) rejected", True)
# the 4x4 module is untouched by this file
src = open(os.path.expanduser("~/tentai/tent2x2.py")).read()
check("no 4x4 port entity names written", "wizard_cheef" not in src)

# ================= humidifier =================
HC = C["humidifier"]; HM = ("manual", 35, 60)
def hact(r, tr=None): return T.h_decide(r, tr or {}, C)[0]
check("RH low -> mist up", hact(R(77, 54, 1.2, hum=HM)) == "up")
check("RH high -> mist down", hact(R(77, 73, 0.7, hum=("manual", 35, 60))) == "down")
check("leftover mist at RH 66 is cut (at early stop / pulse ceiling 66)", hact(R(77, 66, 0.95, hum=HM)) == "down")
check("VPD high at RH 60 -> pulse (below ceiling 66)", hact(R(77, 60, 1.3, hum=("manual", 0, 60))) == "up")
check("up blocked at RH ceiling 66", hact(R(77, 66, 1.3, hum=HM)) == "down")
check("leftover mist at RH 60 is kept (below ceiling 66)", hact(R(77, 60, 0.7, hum=("manual", 35, 60))) == "up")
check("leftover mist is cut when RH is rising", hact(R(77, 58.5, 1.0, hum=HM), {"rh": 4.0}) == "down")
r0 = R(77, 54, 1.2, hum=HM); nowt = r0["now"]
check("up from level 1 (35) is blocked (cap is 35)", T.h_check_limit("up", r0, {}, C)[0] is None)
check("up from 0 -> 35 (app level 1)", T.h_check_limit("up", R(77, 54, 1.2, hum=("manual", 0, 60)), {}, C)[0] == 35)
check("down from level 1 (35) -> 0", T.h_check_limit("down", R(77, 73, 0.7, hum=HM), {}, C)[0] == 0)
check("top step (level 1) blocks up", T.h_check_limit("up", R(77, 54, 1.2, hum=("manual", 35, 60)), {}, C)[0] is None)
check("bottom step blocks down", T.h_check_limit("down", R(77, 73, 0.7, hum=("manual", 0, 60)), {}, C)[0] is None)
check("auto mode blocks", T.h_check_limit("up", R(77, 54, 1.2, hum=("auto", 35, 60)), {}, C)[0] is None)
check("no humidifier entity blocks", T.h_check_limit("up", R(77, 54, 1.2), {}, C)[0] is None)
check("stuck low water % does not block a pulse", T.h_check_limit("up", R(77, 54, 1.2, hum=("manual", 0, 3)), {}, C)[0] == 35)
check("stuck 20% water does not block a pulse", T.h_check_limit("up", R(77, 54, 1.2, hum=("manual", 0, 20)), {}, C)[0] == 35)
check("water_warning blocks a pulse", T.h_check_limit("up", R(77, 54, 1.2, hum=("manual", 0, 80, True)), {}, C)[0] is None)
check("cooldown 12m blocks", T.h_check_limit("up", r0, {"last_change_h": (nowt - timedelta(minutes=5)).isoformat()}, C)[0] is None)
check("after 13m still blocked at cap 35", T.h_check_limit("up", r0, {"last_change_h": (nowt - timedelta(minutes=13)).isoformat(), "hist_h": [{"ts": (nowt - timedelta(minutes=13)).isoformat(), "dir": "up", "from": 0, "to": 35}]}, C)[0] is None)
hh = [{"ts": (nowt - timedelta(minutes=m)).isoformat(), "dir": "up", "from": 0, "to": 35} for m in (50, 35, 20)]
check("max 3/hour blocks", T.h_check_limit("up", r0, {"hist_h": hh, "last_change_h": hh[-1]["ts"]}, C)[0] is None)
check("reversal within 30m blocks", T.h_check_limit("down", R(77, 73, 0.7, hum=("manual", 50, 60)), {"hist_h": [{"ts": (nowt - timedelta(minutes=20)).isoformat(), "dir": "up", "from": 0, "to": 35}], "last_change_h": (nowt - timedelta(minutes=20)).isoformat()}, C)[0] is None)
check("within 20m of light flip blocks", T.h_check_limit("up", R(77, 54, 1.2, hour=5, minute=10, hum=HM), {}, C)[0] is None)
check("humidifier paused blocks", T.h_check_limit("up", r0, {"paused_until_h": (nowt + timedelta(minutes=30)).isoformat()}, C)[0] is None)
# humidity-first coordination with the fan
rd = R(74, 52, 1.3, setting=4, hum=HM)   # cold-ish + dry
check("RH-only fan down allowed when RH under 55 release", T.coordinate_fan("down", "need less exhaust: rh low, vpd high", rd, C, {})[0] == "down")
check("temp-low fan down is not blocked", T.coordinate_fan("down", "need less exhaust: temp low, rh low", rd, C, {})[0] == "down")
check("fan down allowed when no pulse allowed (RH>=66)", T.coordinate_fan("down", "need less exhaust: rh low", R(77, 66, 1.3, setting=4, hum=("manual", 0, 60)), C, {})[0] == "down")
check("fan down allowed when humidifier unavailable", T.coordinate_fan("down", "need less exhaust: rh low", R(77, 52, 1.3, setting=4), C, {})[0] == "down")
rh_ = R(77, 74, 0.7, setting=4, hum=("manual", 35, 60))
check("RH-high fan up waits for humidifier down", T.coordinate_fan("up", "need more exhaust: rh high", rh_, C, {})[0] == "hold")
check("temp-high fan up is not blocked", T.coordinate_fan("up", "need more exhaust: temp high, rh high", rh_, C, {})[0] == "up")
check("fan up allowed when humidifier already off", T.coordinate_fan("up", "need more exhaust: rh high", R(77, 74, 0.7, setting=4, hum=("manual", 0, 60)), C, {})[0] == "up")
# write safety
for bad in (5, 10, 20, 25, 50, 70, 85, 100, 120):
    try: T.apply_mist(bad, C); check(f"apply_mist({bad}) rejected", False)
    except AssertionError: check(f"apply_mist({bad}) rejected", True)
check("steps are 0/35 (off, app level 1 only)", HC["steps"] == [0, 35] and HC.get("max_level") == 35 and T.MIST_APP_LV[1]==35 and T.MIST_APP_LV[2]==50 and T.MIST_APP_LV[5]==100)
src = open(os.path.expanduser("~/tentai/tent2x2.py")).read()
check("fan range is 0..10", C["level_min"] == 0 and C["level_max"] == 10)
for bad in (-1, 11):
    try: T.apply_level(bad, C); check(f"apply_level({bad}) rejected", False)
    except AssertionError: check(f"apply_level({bad}) rejected", True)
# ---- hard safety ----
import types
calls = {"off": 0, "push": 0, "notify": 0, "safe": 0}
T.hum_off = lambda c, h: calls.__setitem__("off", calls["off"] + 1) or True
T.L.notify = lambda *a, **k: calls.__setitem__("notify", calls["notify"] + 1)
T.push = lambda *a, **k: calls.__setitem__("push", calls["push"] + 1)
T.save_state = lambda st: None
T.live = lambda *a, **k: None
def fs(rh, hour=12, hum=("manual", 35, 60), st=None):
    for k in calls: calls[k] = 0
    r = R(77, rh, 0.9, hour=hour, hum=hum); st = {} if st is None else st
    return T.hum_failsafe(st, r, r["now"], True, C), dict(calls)
T.DRYRUN = False
a, k = fs(70.0); check("day RH 70 with mist -> off", a and k["off"] == 1)
a, k = fs(69.0); check("day RH 69 -> no action", not a and k["off"] == 0)
a, k = fs(69.0, hour=3); check("night RH 69 -> no failsafe (limit 70)", not a and k["off"] == 0)
a, k = fs(72.0, hour=3); check("night RH 72 -> off", a and k["off"] == 1)
a, k = fs(76.0); check("RH 76 -> off + urgent push", a and k["off"] == 1 and k["notify"] == 1)
a, k = fs(76.0, hum=("manual", 0, 60)); check("RH 76, already off -> urgent push only", not a and k["off"] == 0 and k["notify"] == 1)
a, k = fs(70.0, hum=("manual", 0, 60)); check("RH 70, already off -> nothing", not a and k["off"] == 0 and k["notify"] == 0)
a, k = fs(76.0, st={"rh_urgent_push": datetime.now(T.L.TZ).isoformat()}); check("urgent push is throttled", k["notify"] == 0 and k["off"] == 1)
a, k = fs(73.0, hum=("auto", 10, 60)); check("auto mode misting at RH 73 -> off", a and k["off"] == 1)
rr = R(77, 60, 0.95, hum=HM); nowt = rr["now"]
check("fan pause counts as pause", T.h_paused({"paused_until": (nowt + timedelta(minutes=5)).isoformat()}, nowt))
check("humidifier pause counts as pause", T.h_paused({"paused_until_h": (nowt + timedelta(minutes=5)).isoformat()}, nowt))
check("expired pause does not count", not T.h_paused({"paused_until": (nowt - timedelta(minutes=5)).isoformat()}, nowt))
check("paused AI cannot step mist", T.h_check_limit("up", R(77, 54, 1.2, hum=HM), {"paused_until": (nowt + timedelta(minutes=5)).isoformat()}, C)[0] is None)
check("hum_misting", T.hum_misting({"state": "on", "mode": "manual", "level": 10}) and not T.hum_misting({"state": "off", "mode": "manual", "level": 0}) and T.hum_misting({"state": "on", "mode": "auto", "level": 0}))
check("safe state config", C["humidifier"]["safe_mode"] == "auto" and C["humidifier"]["safe_target"] <= 60)
# safe-state / takeover with a fake HA (--safe must write mist 0, including mid-pulse death)
posts = []
fake_hum = {"state": "on", "attributes": {"mode": "manual"}}
fake_mist = {"state": "35.0", "attributes": {}}
def hget(path):
    return fake_mist if "mist_level" in path else fake_hum
def fpost(path, body):
    posts.append((path, body))
    if path.endswith("set_value") and body.get("entity_id")==T.E["h_mist"] and body.get("value")==0:
        fake_mist["state"] = "0.0"; fake_hum["state"] = "off"
    if path.endswith("set_mode"): fake_hum["attributes"]["mode"] = body["mode"]
    if path.endswith("turn_off"): fake_hum["state"] = "off"
T.L.ha_get = hget
T.L.ha_post = fpost; T.time.sleep = lambda *_: None
st_ = {}; ok_ = T.hum_safe_state(C, st_, "test")
STGT = C["humidifier"]["safe_target"]
check("safe_target stays 50", STGT == 50)
check("SAFE / --safe writes mist 0", ok_ and any(b.get("entity_id")==T.E["h_mist"] and b.get("value")==0 for _,b in posts) and st_.get("h_safe"))
posts.clear(); T.hum_safe_state(C, st_, "again"); check("safe state is idempotent", posts == [])
fake_hum.update({"state": "off"}); fake_hum["attributes"]["mode"] = "manual"; fake_mist["state"] = "0.0"
posts.clear(); T.hum_safe_state(C, {}, "off stays off")
check("already-off humidifier is left alone", posts == [])
# takeover only if we set safe state
rt = R(77, 60, 0.95, hum=("auto", 0, 60)); rt["h"]["mode"] = "auto"
check("no takeover when Owner chose auto himself", T.hum_takeover({}, rt, C, rt["now"]) is False)
check("src: set_mode only in takeover or pre-mist manual ensure", src.count("humidifier/set_mode") == 3)

# --- 2x2 is a permanent veg/mother tent; tuned bands (RH 62-70), not the generic veg table ---
check("2x2 default stage is veg", T.climate(C)["stage"] == "veg" and tuple(T.climate(C)["rh"]) == (62, 70))
check("2x2 veg VPD is 0.9-1.1", tuple(T.climate(C)["vpd"]) == (0.9, 1.1))
check("2x2 veg day 75-80", tuple(T.climate(C)["temp_day"]) == (75, 80))
check("2x2 is marked permanent veg", T.climate(C).get("permanent_veg") is True and C.get("permanent_veg") is True)
c_veg = dict(C); c_veg["stage"] = "veg"
cl = T.climate(c_veg)
check("2x2 veg keeps tuned RH 62-70", tuple(cl["rh"]) == (62, 70) and tuple(cl["temp_night"]) == (70, 74))
rv = T.readings({
    T.E["temp"]: {"state": "77"}, T.E["rh"]: {"state": "62"}, T.E["vpd"]: {"state": "1.0"},
    T.E["fan"]: {"state": "4"}, T.E["set"]: {"state": "4"}, T.E["mode"]: {"state": "on"},
    T.E["h_ent"]: {"state": "on", "attributes": {"mode": "manual"}}, T.E["h_mist"]: {"state": "10"},
}, datetime(2026, 11, 28, 12, 0, tzinfo=TZ), c_veg)
check("readings honor veg stage", rv["stage"] == "veg" and rv["bands"]["rh"] == (62, 70))
check("fan settle is 20 in config", C["cooldown_min"] == 20 and C.get("settle_min") == 20)
check("humidifier cooldown stays 8", C["humidifier"]["cooldown_min"] == 8)
check("humidifier safe_target not changed", C["humidifier"]["safe_target"] == 50)
check("fan range still 0-10", C["level_min"] == 0 and C["level_max"] == 10)


# --- 0-10 range safety ---
check("safe_idle_level is 2", C.get("safe_idle_level") == 2)
check("watch_hot_level is 8+", C["watch_hot_level"] >= 8)
# RH over cap vents from 0 (current cap is 70)
rvent = R(74, 74, 0.7, setting=0, hour=12)
up_ok, why = T.why_up(rvent, C)
check("RH over cap why_up from 0", up_ok and "over cap" in why)
a, why, _ = T.decide(rvent, {}, C)
check("RH over cap decide is up", a == "up" and "over cap" in why)
# humidity-first must not swallow an over-cap vent
a2, w2 = T.coordinate_fan(a, why, rvent, C, {})
check("RH over cap is not held for humidifier", a2 == "up", )
# hot watchdog 0 -> 8
rhot = R(83, 50, 1.3, setting=0, hour=12)
posts=[]; T.L.ha_post=lambda path, body: posts.append((path, body)); T.L.notify=lambda *a, **k: None
old_sleep=T.time.sleep; T.time.sleep=lambda *_: None
moved=T.watchdog({}, rhot, rhot["now"], True, C)
check("hot watchdog lifts 0 to 8+", moved and posts and posts[-1][1].get("value") == 8, )
# stale/pause lift 0 -> 2
posts=[]; r0=R(77, 62, 1.0, setting=0, hour=12)
lifted=T.lift_idle_if_off({}, r0, r0["now"], True, C, "test")
check("stale/pause lifts fan 0->2", lifted and posts and posts[-1][1].get("value") == 2)
# apply_level(0) is in range (mocked)
posts=[]; T.apply_level(0, C)
check("apply_level(0) allowed", posts and posts[-1][1]["value"]==0)
T.time.sleep=old_sleep


# 4x4 no_dehum must not change the 2x2 current tent
check("2x2 veg RH cap stays 70", T.down_rh_cap_for(R(77, 62, 1.0, hour=12), C) == 70)
check("2x2 humidifier safe_target still 50", C["humidifier"]["safe_target"] == 50)
# ---- mist cap / ramp / stop (after 2026-11-28 overshoot) ----
check("mist cap is app level 1 (lv 35)", C["humidifier"]["max_level"] == 35 and C["humidifier"]["steps"] == [0, 35] and C["humidifier"]["pulse_s"]==45 and C["humidifier"]["pulse_s_max"]==45)
check("up from level 1 is blocked", T.h_check_limit("up", R(77, 54, 1.2, hum=("manual", 35, 60)), {}, C)[0] is None)
check("lv 50 (app 2) is above cap, up snaps or blocks", T.h_next_level(50, "up", C)[0] in (None, 35))
check("lv 35 is app level 1 and is the cap", T.h_next_level(35, "up", C)[0] is None)
check("lv 100 (app 5) snaps down to cap 35", T.h_check_limit("down", R(77, 73, 0.7, hum=("manual", 100, 60)), {}, C)[0] == 35)
check("lv 70 (app 3) snaps down to cap 35", T.h_next_level(70, "down", C)[0] == 35)
check("lv 100 on hold snaps to cap 35", T.h_next_level(100, "hold", C)[0] == 35)
check("level 1 with stop mist snaps to 0", T.h_next_level(35, "down", C, why="stop mist: RH 70")[0] == 0)

check("down from above cap (50) snaps to 35", T.h_check_limit("down", R(77, 73, 0.7, hum=("manual", 50, 60)), {}, C)[0] == 35)
check("illegal lv 5 downs to 0", T.h_check_limit("down", R(77, 73, 0.7, hum=("manual", 5, 60)), {}, C)[0] == 0)
check("RH 69 at mist stop cuts mist", T.h_decide(R(77, 69, 1.0, hum=("manual", 35, 60)), {}, C)[0] == "down")
check("stop mist goes to 0, not one step", T.h_check_limit("down", R(77, 69, 1.0, hum=("manual", 50, 60)), {}, C, why="stop mist: RH 69 is at/above mist stop 69")[0] == 0)
check("RH 69 already off holds", T.h_decide(R(77, 69, 1.0, hum=("manual", 0, 60)), {}, C)[0] == "hold")
check("fast RH rise stops mist", T.h_decide(R(77, 64, 1.0, hum=("manual", 35, 60)), {"rh": 12.0}, C)[0] == "down")
check("fast rise while off blocks up", T.h_decide(R(77, 64, 1.0, hum=("manual", 0, 60)), {"rh": 12.0}, C)[0] == "hold")

check("no misting at 69", T.h_decide(R(77, 69, 1.0, hum=("manual", 35, 60)), {}, C)[0] == "down")
check("early stop at 66 cuts mist", T.h_decide(R(77, 66, 1.0, hum=("manual", 35, 60)), {}, C)[0] == "down")
check("below early stop, low RH still ups mist", T.h_decide(R(77, 54, 1.2, hum=("manual", 0, 60)), {}, C)[0] == "up")
check("mist_stop_rh is 69", C["humidifier"]["mist_stop_rh"] == 69)
check("down_rh_floor follows mist stop 69", C["humidifier"]["down_rh_floor"] == 69)
check("leftover mist at RH 65 is not cut (below early stop 66)", T.h_decide(R(77, 65, 1.0, hum=("manual", 35, 60)), {}, C)[0] != "down")
check("hard cap 70 and urgent 72", C["humidifier"]["off_rh_day"] == 70 and C["humidifier"]["off_rh_night"] == 70 and C["humidifier"]["rh_urgent"] == 72 and C["down_rh_cap"] == 70)
_posts = []
_old = T.L.ha_post
_oldg = T.L.ha_get
T.L.ha_get = lambda path: {"state": "on", "attributes": {"mode": "manual"}}
T.L.ha_post = lambda path, body: _posts.append((path, body))
try:
    T.apply_mist(35, C); T.apply_mist(0, C)
    check("apply_mist(35) and (0) write only those raw lv values",
          len(_posts) == 2 and all(b.get("entity_id") == T.E["h_mist"] and b.get("value") in (35, 0) for _, b in _posts))
finally:
    T.L.ha_post = _old
    T.L.ha_get = _oldg
check("2x2 stage is still veg", C.get("stage") == "veg")

# HA writes: never talk to live HA in these tests
import urllib.error
class _FP:
    def read(self): return b""
    def close(self): pass
def _boom(path, body):
    raise urllib.error.HTTPError("http://ha" + path, 500, "Internal Server Error", hdrs=None, fp=_FP())
_old_post, _old_get = T.L.ha_post, T.L.ha_get

def _hum_get(on=True, mode="manual"):
    def _g(path):
        if path.endswith(T.E["h_ent"]) or path.endswith("/" + T.E["h_ent"]):
            return {"state": "on" if on else "off", "attributes": {"mode": mode}}
        if path.endswith(T.E["h_mist"]) or path.endswith("/" + T.E["h_mist"]):
            return {"state": "0.0", "attributes": {}}
        return {"state": "unknown", "attributes": {}}
    return _g

_posts = []
def _record(path, body):
    _posts.append((path, body))
    return {"ok": True}

# already on: only set_value; 500 is non-fatal
T.L.ha_get = _hum_get(on=True)
T.L.ha_post = _boom
try:
    raised = False
    mist_ok = "raised"
    try:
        mist_ok = T.apply_mist(35, C)
    except Exception as e:
        raised = True; mist_ok = e
    check("apply_mist HA 500 is non-fatal", raised is False and mist_ok is False)
    raised = False
    fan_ok = "raised"
    try:
        fan_ok = T.apply_level(2, C)
    except Exception as e:
        raised = True; fan_ok = e
    check("apply_level HA 500 is non-fatal", raised is False and fan_ok is False)
finally:
    T.L.ha_post, T.L.ha_get = _old_post, _old_get

# humidifier off: turn_on first, then set mist
_posts = []
_state = {"on": False}
def _get_off_then_on(path):
    if T.E["h_ent"] in path:
        return {"state": "on" if _state["on"] else "off", "attributes": {"mode": "manual"}}
    return {"state": "0.0", "attributes": {}}
def _post_flip(path, body):
    _posts.append((path, body))
    if path.endswith("/humidifier/turn_on"):
        _state["on"] = True
    return {"ok": True}
_real_sleep = T.time.sleep
T.time.sleep = lambda s: None
T.L.ha_get = _get_off_then_on
T.L.ha_post = _post_flip
try:
    ok_m = T.apply_mist(35, C)
    paths = [x[0] for x in _posts]
    check("mist up while off writes lv 35 and does not turn_on", ok_m is True and any(p.endswith("/number/set_value") and _posts[i][1].get("value")==35 for i,p in enumerate(paths)) and not any(p.endswith("/humidifier/turn_on") for p in paths))
    check("mist write is raw lv 35 (app level 1)", any(b.get("entity_id")==T.E["h_mist"] and b.get("value")==35 for _,b in _posts))
    _posts.clear()
    _state["on"] = True
    T.L.ha_get = lambda path: {"state": "on", "attributes": {"mode": "manual"}}
    T.apply_mist(35, C)
    check("already on does not turn_on again", not any(p.endswith("/humidifier/turn_on") for p in [x[0] for x in _posts]))
    _posts.clear()
    T.apply_mist(0, C)
    check("mist 0 does not turn humidifier on",
          (not any(p.endswith("/humidifier/turn_on") for p in [x[0] for x in _posts])) and any(x[1].get("value") == 0 for x in _posts))
finally:
    T.time.sleep = _real_sleep
    T.L.ha_post, T.L.ha_get = _old_post, _old_get


# first set_value 500, retry succeeds
_posts = []
_n = {"n": 0}
def _post_fail_once(path, body):
    _posts.append((path, body))
    _n["n"] += 1
    if path.endswith("/number/set_value") and _n["n"] == 1:
        raise urllib.error.HTTPError("http://ha"+path, 500, "Internal Server Error", hdrs=None, fp=_FP())
    return {"ok": True}
T.time.sleep = lambda s: None
T.L.ha_get = lambda path: {"state": "on", "attributes": {"mode": "manual"}}
T.L.ha_post = _post_fail_once
try:
    ok_r = T.apply_mist(35, C)
    sets = [b for p,b in _posts if p.endswith("/number/set_value")]
    check("mist set_value is retried after a 500", ok_r is True and len(sets) == 2 and all(b.get("value")==35 for b in sets))
finally:
    T.time.sleep = _real_sleep
    T.L.ha_post, T.L.ha_get = _old_post, _old_get


_posts = []
def _always_500(path, body):
    _posts.append((path, body))
    raise urllib.error.HTTPError("http://ha"+path, 500, "Internal Server Error", hdrs=None, fp=_FP())
T.time.sleep = lambda s: None
T.L.ha_get = lambda path: {"state": "100.0" if T.E["h_mist"] in path else "on", "attributes": {"mode": "manual"}}
T.L.ha_post = _always_500
try:
    ok_f = T.apply_mist(35, C)
    cut = any(p.endswith("/number/set_value") and b.get("value")==0 for p,b in _posts)
    check("above-cap mist after failed write is cut to 0", ok_f is False and cut)
finally:
    T.time.sleep = _real_sleep
    T.L.ha_post, T.L.ha_get = _old_post, _old_get


# ---- pulse misting: 35 for pulse_s then 0; no pulse if RH near stop or rising; settle 3m + 2 updates ----
check("pulse_s default 45, capped at 45", T.pulse_seconds(C) == 45)
c_p = dict(C); c_p["humidifier"] = dict(C["humidifier"]); c_p["humidifier"]["pulse_s"] = 180
check("pulse_s is capped at pulse_s_max 45", T.pulse_seconds(c_p) == 45)
check("pulse settle config is 3 min and 2 updates", C["humidifier"]["pulse_settle_min"] == 3 and C["humidifier"]["pulse_settle_updates"] == 2)
check("near-stop ceiling is 66 (up_rh_ceiling; mist stop 69, margin 3)", T.pulse_ceiling(C) == 66 and C["humidifier"]["up_rh_ceiling"] == 66 and C["humidifier"]["pulse_near_stop_margin"] == 3)
check("pulse allowed at RH 60 (below ceiling 66)", T.h_decide(R(77, 60, 1.2, hum=("manual", 0, 60)), {}, C)[0] == "up")
check("no pulse at RH 66 even if VPD high", T.h_decide(R(77, 66, 1.3, hum=("manual", 0, 60)), {}, C)[0] == "hold")
check("slope 1.5 does not block a pulse", T.h_decide(R(77, 54, 1.2, hum=("manual", 0, 60)), {"rh": 1.5}, C)[0] == "up")
check("slope above 1.5 still blocks a pulse", T.h_decide(R(77, 54, 1.2, hum=("manual", 0, 60)), {"rh": 1.51}, C)[0] == "hold")
okp, pwhy = T.may_pulse(R(77, 54, 1.2, hum=("manual", 0, 60)), {}, {"pulse_observe": True}, C)
check("no pulse until one cycle has been observed", (not okp) and "observing" in pwhy)
okp2, _ = T.may_pulse(R(77, 54, 1.2, hum=("manual", 0, 60)), {"rh": -1.0}, {}, C)
check("pulse allowed when RH low and falling", okp2 is True)

_posts = []
_mist = {"state": "0.0"}
def _pg(path):
    if "mist_level" in path:
        return {"state": _mist["state"], "attributes": {}}
    return {"state": "on" if _mist["state"] not in ("0", "0.0") else "off", "attributes": {"mode": "manual"}}
def _pp(path, body):
    _posts.append((path, body))
    if path.endswith("/number/set_value") and body.get("entity_id")==T.E["h_mist"]:
        _mist["state"] = str(float(body.get("value")))
    return {"ok": True}
_oldp, _oldg = T.L.ha_post, T.L.ha_get
_realsleep = T.time.sleep
T.time.sleep = lambda s: None
T.L.ha_get = _pg
T.L.ha_post = _pp
try:
    okpulse, secs = T.apply_mist_pulse(C, seconds=20)
    vals = [b.get("value") for p,b in _posts if p.endswith("/number/set_value")]
    check("pulse writes 35 then 0", okpulse is True and secs == 20 and 35 in vals and vals[-1] == 0)
    # mid-pulse interrupt still writes 0 via finally
    _posts.clear(); _mist["state"] = "0.0"
    def _sleep_boom(s):
        raise KeyboardInterrupt("killed mid-pulse")
    T.time.sleep = _sleep_boom
    died = False
    try:
        T.apply_mist_pulse(C, seconds=20)
    except KeyboardInterrupt:
        died = True
    vals2 = [b.get("value") for p,b in _posts if p.endswith("/number/set_value")]
    check("mid-pulse death still writes 0 in finally", died and 35 in vals2 and vals2[-1] == 0)
finally:
    T.time.sleep = _realsleep
    T.L.ha_post, T.L.ha_get = _oldp, _oldg

# pulse_s is a logged decisions column
check("pulse_s is a decisions column", "pulse_s" in T.FIELDS)
T.log_decision(ts_local="2026-11-28T22:00:00", mode="test", hum_action="up", pulse_s=20, rh=54)
import csv
with open(T.DECISIONS2, encoding="utf-8") as f:
    rows = list(csv.DictReader(f))
check("log_decision writes pulse_s", rows and "pulse_s" in rows[-1] and rows[-1]["pulse_s"] == "20")
# Flip quiet and other h_check_limit blocks must still prevent a pulse (starting from 0, even if leftover is 35).
r_quiet = R(77, 54, 1.2, hour=22, minute=45, hum=("manual", 0, 60))
check("flip quiet blocks a pulse from off", T.h_check_limit("up", r_quiet, {}, C)[0] is None)
r_quiet35 = dict(r_quiet); r_quiet35["h"] = dict(r_quiet["h"]); r_quiet35["h"]["level"] = 0
check("pulse start uses off-level limit check (quiet still blocks)", T.h_check_limit("up", r_quiet35, {}, C)[0] is None)



# early stop is mist_stop 69 minus stop_rh_margin 3 = 66; pulse ceiling is up_rh_ceiling 66
check("leftover mist at RH 59 is kept (below ceiling 66)", T.h_decide(R(77, 59, 1.0, hum=("manual", 35, 60)), {}, C)[0] == "up")
check("RH 66 already off holds (at/above near-stop ceiling 66)", T.h_decide(R(77, 66, 1.1, hum=("manual", 0, 60)), {}, C)[0] == "hold")
check("pulse allowed at RH 57 (below ceiling 66)", T.h_decide(R(77, 57, 1.2, hum=("manual", 0, 60)), {}, C)[0] == "up")
okp61, why61 = T.may_pulse(R(77, 66, 1.2, hum=("manual", 0, 60)), {"rh": -1.0}, {}, C)
check("may_pulse blocks at near-stop ceiling 66", (not okp61) and "66" in why61)
okp65, _ = T.may_pulse(R(77, 65, 1.2, hum=("manual", 0, 60)), {"rh": -1.0}, {}, C)
check("may_pulse allows RH 65 (below ceiling 66)", okp65 is True)
# cycle-to-cycle rise of 3+ points blocks a new pulse
okp_rise, why_rise = T.may_pulse(R(77, 54, 1.2, hum=("manual", 0, 60)), {"rh": -1.0}, {"last_cycle_rh": 51.0}, C)
check("no pulse if RH rose 3 points since last cycle", (not okp_rise) and "rose 3.0" in why_rise)
okp_okrise, _ = T.may_pulse(R(77, 54, 1.2, hum=("manual", 0, 60)), {"rh": -1.0}, {"last_cycle_rh": 52.0}, C)
check("pulse allowed if RH rose only 2 points since last cycle", okp_okrise is True)
# settle wait: 3 minutes AND 2 sensor updates
now_p = datetime(2026, 11, 28, 12, 0, tzinfo=TZ)
r_settle = R(77, 54, 1.2, hum=("manual", 0, 60), rh_updated=now_p)
st_s = T.mark_pulse_started({}, r_settle, now=now_p)
# 2 minutes later, one new sensor update: still blocked
t2 = now_p + timedelta(minutes=2)
r2 = R(77, 54, 1.2, hum=("manual", 0, 60), rh_updated=t2)
r2["now"] = t2
T.note_pulse_sensor_update(r2, st_s)
ok_early, why_early = T.may_pulse(r2, {"rh": -1.0}, st_s, C)
check("no pulse before 3 minutes even after 1 sensor update", (not ok_early) and "settling 3m" in why_early)
# 3 minutes later, still only 1 update: blocked
t3 = now_p + timedelta(minutes=3)
r3 = R(77, 54, 1.2, hum=("manual", 0, 60), rh_updated=t2)  # same last_updated as r2
r3["now"] = t3
T.note_pulse_sensor_update(r3, st_s)
ok_one, why_one = T.may_pulse(r3, {"rh": -1.0}, st_s, C)
check("no pulse until 2 sensor updates even after 3 minutes", (not ok_one) and "waiting for 2 sensor updates" in why_one)
# second distinct update at 3+ minutes: allowed
t3b = now_p + timedelta(minutes=3, seconds=30)
r4 = R(77, 54, 1.2, hum=("manual", 0, 60), rh_updated=t3b)
r4["now"] = t3b
T.note_pulse_sensor_update(r4, st_s)
ok_ready, _ = T.may_pulse(r4, {"rh": -1.0}, st_s, C)
check("pulse allowed after 3 min and 2 sensor updates", ok_ready is True)
# lights-off quiet window: no pulses, leftover mist is cut
check("no pulse when lights are off", T.h_decide(R(72, 54, 1.2, hour=1, hum=("manual", 0, 60)), {}, C)[0] == "hold")
check("leftover mist is cut when lights are off", T.h_decide(R(72, 54, 1.2, hour=1, hum=("manual", 35, 60)), {}, C)[0] == "down")
ok_night, why_night = T.may_pulse(R(72, 54, 1.2, hour=1, hum=("manual", 0, 60)), {"rh": -1.0}, {}, C)
check("may_pulse blocks during lights off", (not ok_night) and "lights off" in why_night)
# no-timestamp fallback: a later cycle counts as one update; need two
st_nt = {"last_pulse_ts": now_p.isoformat(), "pulse_observe": True, "pulse_updates_seen": 0}
r_later = R(77, 54, 1.2, hum=("manual", 0, 60))
r_later["now"] = now_p + timedelta(minutes=5)
T.note_pulse_sensor_update(r_later, st_nt)
ok_nt1, why_nt1 = T.may_pulse(r_later, {"rh": -1.0}, st_nt, C)
check("no-timestamp settle still waits for a second observe cycle", (not ok_nt1) and "seen 1" in why_nt1)
r_later2 = R(77, 54, 1.2, hum=("manual", 0, 60))
r_later2["now"] = now_p + timedelta(minutes=10)
T.note_pulse_sensor_update(r_later2, st_nt)
ok_nt2, _ = T.may_pulse(r_later2, {"rh": -1.0}, st_nt, C)
check("no-timestamp settle allows a pulse after 2 observe cycles and 3 min", ok_nt2 is True)
# once settle is marked done, a stale last_pulse_ts must not keep blocking or counting
st_done = {"last_pulse_ts": now_p.isoformat(), "pulse_observe": False, "pulse_settle_done": True, "pulse_updates_seen": 2}
r_done = R(77, 54, 1.2, hum=("manual", 0, 60))
r_done["now"] = now_p + timedelta(hours=2)
T.note_pulse_sensor_update(r_done, st_done)
ok_done, _ = T.may_pulse(r_done, {"rh": -1.0}, st_done, C)
check("stale last_pulse_ts with settle done still allows a pulse", ok_done is True and st_done.get("pulse_updates_seen") == 2)



# untrusted cloud water %: no alerts or status-line logging; water_warning still alerts
_old_live, _old_notify, _old_dry = T.live, T.L.notify, T.DRYRUN
_lives, _notes = [], []
T.live = lambda m: _lives.append(m)
T.L.notify = lambda *a, **k: _notes.append(a)
T.DRYRUN = False
_st_w = {}
_now_w = R(77, 54, 1.2, hum=("manual", 0, 20))["now"]
T.hum_housekeeping(_st_w, R(77, 54, 1.2, hum=("manual", 0, 20)), _now_w, C)
check("stuck water % does not push or log a low-water alert", not _notes and not any("water" in str(x).lower() for x in _lives))
T.hum_housekeeping(_st_w, R(77, 54, 1.2, hum=("manual", 0, 80, True)), _now_w, C)
check("water_warning pushes once and logs a warning (no %)", len(_notes) == 1 and "water warning" in _notes[0][1].lower() and "%" not in _notes[0][1] and any("water warning" in str(x).lower() for x in _lives))
_n0 = len(_notes)
T.hum_housekeeping(_st_w, R(77, 54, 1.2, hum=("manual", 0, 80, True)), _now_w, C)
check("water_warning is not re-pushed the same day", len(_notes) == _n0)
T.live, T.L.notify, T.DRYRUN = _old_live, _old_notify, _old_dry
_line = T.status_line(R(77, 54, 1.2, hum=("manual", 0, 20)), C)
check("status line omits untrusted water %", "water=" not in _line and "water 20" not in _line)
_line_w = T.status_line(R(77, 54, 1.2, hum=("manual", 0, 80, True)), C)
check("status line notes water_warn without a %", "water_warn" in _line_w and "80" not in _line_w.split("mist=")[-1])

# --safe path is wired
src2 = open(os.path.expanduser("~/tentai/tent2x2.py")).read()
check("--safe calls hum_safe_state (ExecStopPost / guard)", '"--safe"' in src2 and "hum_safe_state" in src2)
check("--safe does not switch the humidifier to auto", "humidifier/set_mode" in src2 and '"auto"' not in src2.split("def hum_safe_state")[1].split("def hum_takeover")[0])

check("live config tent temp offset is -1.5 F", float((C_LIVE.get("sensor_offsets") or {}).get("tent_temp_f")) == -1.5)
check("live config tent RH offset is 0", float((C_LIVE.get("sensor_offsets") or {}).get("tent_rh") or 0) == 0)
check("raw decision columns exist", "raw_temp_f" in T.FIELDS and "raw_rh" in T.FIELDS and "raw_vpd" in T.FIELDS)
T.log_decision(ts_local="2026-11-29T10:00:00", mode="test", temp_f=70.5, rh=45.0, vpd=1.30, raw_temp_f=72.0, raw_rh=45.0, raw_vpd=1.44, offset_temp_f=-1.5, offset_rh=0, pulse_s="")
import csv
with open(T.DECISIONS2, encoding="utf-8") as f:
    rows = list(csv.DictReader(f))
check("log_decision writes raw columns", rows and rows[-1].get("raw_temp_f") == "72.0" and rows[-1].get("temp_f") == "70.5" and rows[-1].get("offset_temp_f") == "-1.5")

# ---- ctrlfix 2026-12-06: smoothing, floor return, night RH guard, adaptive pulse ----
import ctrl2x2 as CX
check("live config has ctrlfix blocks", C_LIVE.get("rh_smooth_min") == 5 and C_LIVE["floor_return"]["enabled"] and C_LIVE["night_rh_guard"]["enabled"] and C_LIVE["humidifier"]["pulse_adaptive"]["enabled"])
check("hard caps unchanged (70 / urgent 72 / mist stop 69 / pulse ceiling 66)", C_LIVE["down_rh_cap"] == 70 and C_LIVE["humidifier"]["rh_urgent"] == 72 and C_LIVE["humidifier"]["mist_stop_rh"] == 69 and T.pulse_ceiling(C_LIVE) == 66)
_now = datetime(2026, 11, 28, 12, 0, tzinfo=TZ)
_r = R(76, 69, 1.0, setting=1)
_pts = [(_now - timedelta(minutes=m), v) for m, v in ((4, 63.0), (3, 64.0), (2, 62.0), (1, 63.0))]
_r = CX.apply_smoothing(_r, _pts, _now, C)
check("smoothing: a 69 spike among 62-64 readings is read as 63", _r["rh"] == 63.0 and _r["rh_now"] == 69)
check("raw reading >= 72 still vents even if the median is under the cap", T.rh_must_vent(dict(R(76, 66, 1.0, setting=1), rh_now=72.4), C))
check("raw reading 71 alone does not vent when the median is 66", not T.rh_must_vent(dict(R(76, 66, 1.0, setting=1), rh_now=71.0), C))
_rv0 = {"hist": [{"ts": (_now - timedelta(minutes=6)).isoformat(), "dir": "down", "from": 1, "to": 0}], "last_change": (_now - timedelta(minutes=6)).isoformat()}
_rf = dict(R(77, 66, 1.05, setting=0), floor_return=True)
check("floor return skips cooldown and reversal (0 -> 1 six minutes after going to 0)", T.check_limit("up", _rf, dict(_rv0), C)[0] == 1)
check("without the floor-return flag the same up waits on cooldown", T.check_limit("up", R(77, 66, 1.05, setting=0), dict(_rv0), C)[0] is None)
_h2 = [{"ts": (_now - timedelta(minutes=m)).isoformat(), "dir": d, "from": 1, "to": 0} for m, d in ((50, "down"), (35, "up"))]
check("step below the floor blocked when the hourly cap has no room for the return", T.check_limit("down", R(74, 52, 1.34, setting=1), {"hist": _h2, "last_change": _h2[-1]["ts"]}, C)[0] is None)
_ok, _w = CX.floor_return(R(77, 68.4, 1.0, setting=0), {}, {}, C, _now)
check("floor return fires at smoothed RH 68", _ok and "floor return" in _w)
_ok2, _ = CX.floor_return(R(77, 60, 1.25, setting=0), {"rh": 40.0}, {}, C, _now)
check("floor return fires when RH is predicted over 72 next cycle", _ok2)
_ok3, _ = CX.floor_return(R(77, 60, 1.25, setting=0), {"rh": 0.0}, dict(_rv0), C, _now)
check("floor return waits at RH 60, flat, 6 min in", not _ok3)
_rn = R(69.5, 68.6, 0.75, setting=1, hour=2)
check("night RH guard: RH 68.6 at 69.5F (band 70-74) -> up", act(_rn) == "up")
check("night RH guard off when temp is >1.5F under band (68.0F)", act(R(68.0, 68.6, 0.7, setting=1, hour=2)) != "up")
check("night RH guard holds fan 2 against a temp-low down until RH <= 64", act(R(69.2, 66.0, 0.85, setting=2, hour=2)) != "down")
check("night: temp-low down allowed again once RH is 63", act(R(69.2, 63.0, 0.95, setting=2, hour=2)) == "down")
_hc = C_LIVE["humidifier"]
check("adaptive pulse: 45 s at RH 58, 25 s at RH 63, 10 s at RH 65.5", CX.pulse_len(58, None, _hc, 66) == 45 and CX.pulse_len(63, None, _hc, 66) == 25 and CX.pulse_len(65.5, None, _hc, 66) == 10)
_rd = R(77, 60, 1.25, hour=22, minute=40, hum=("manual", 0, 60))
check("no pulse in the last 30 min before lights-off", not T.may_pulse(_rd, {}, {}, C)[0])

# 2026-12-07 floor release (Owner approved): fan at floor 1 drops to 0 when smoothed RH < 64
_now2 = R(77, 60, 1.2, setting=1)["now"]
_dance = [{"ts": (_now2 - timedelta(minutes=40)).isoformat(), "dir": "down", "from": 1, "to": 0},
          {"ts": (_now2 - timedelta(minutes=12)).isoformat(), "dir": "up", "from": 0, "to": 1}]
_st_rel = {"hist": _dance, "last_change": _dance[-1]["ts"]}
_r_rel = dict(R(77, 60, 1.2, setting=1), floor_release=True)
check("floor release: 1->0 at RH 60 twelve min after a floor return (skips cooldown/reversal)",
      T.check_limit("down", _r_rel, dict(_st_rel), C)[0] == 0)
check("without release flag the same 1->0 waits", T.check_limit("down", R(77, 60, 1.2, setting=1), dict(_st_rel), C)[0] is None)
_r_rel65 = dict(R(77, 65, 1.0, setting=1), floor_release=True)
check("floor release never drops below floor at RH 65", T.check_limit("down", _r_rel65, dict(_st_rel), C)[0] is None)
_recent = _dance + [{"ts": (_now2 - timedelta(minutes=1.5)).isoformat(), "dir": "up", "from": 0, "to": 1}]
check("floor release waits min_gap (2m since 2026-12-08 15:16) after last fan change",
      T.check_limit("down", _r_rel, {"hist": _recent, "last_change": _recent[-1]["ts"]}, C)[0] is None)
_many = []
for k in range(11):
    _many.append({"ts": (_now2 - timedelta(minutes=55 - 5 * k)).isoformat(), "dir": "down" if k % 2 == 0 else "up",
                  "from": 1 if k % 2 == 0 else 0, "to": 0 if k % 2 == 0 else 1})
check("floor release blocked when dance hourly cap leaves no room for the return",
      T.check_limit("down", _r_rel, {"hist": _many, "last_change": _many[-1]["ts"]}, C)[0] is None)
_r_fr = dict(R(77, 68.5, 0.95, setting=0), floor_return=True)
check("floor return 0->1 allowed despite many dance steps (own cap 12)",
      T.check_limit("up", _r_fr, {"hist": _many[:6], "last_change": _many[5]["ts"]}, C)[0] == 1)
check("floor return threshold stays 68", float(C["floor_return"]["rh"]) == 68 and float(C["floor_return"]["watch_rh"]) == 68)

# 2026-12-08 15:16 tune: release watch chained after a floor return in the same cycle
_fr = dict(C["floor_release"])
check("chain config: on, min gap 2, budget 4.3", _fr.get("chain_after_return") is True and float(_fr["min_gap_min"]) == 2.0 and float(_fr["chain_budget_min"]) == 4.3)
_st0 = _now2
_w = T.chain_window(_fr, _st0, _st0 + timedelta(seconds=40), 30)
check("chain window: return at +40s -> wake at +1:40, end at +4:18", _w is not None and _w[0] == _st0 + timedelta(seconds=100) and _w[1] == _st0 + timedelta(minutes=4.3))
check("chain window: late return (+2:00) leaves no room -> None", T.chain_window(_fr, _st0, _st0 + timedelta(minutes=2), 30) is None)
check("chain window: off when chain_after_return false", T.chain_window(dict(_fr, chain_after_return=False), _st0, _st0, 30) is None)
check("chain window: off when watch false", T.chain_window(dict(_fr, watch=False), _st0, _st0, 30) is None)
check("chain budget stays under the 5-min timer", float(_fr["chain_budget_min"]) < 4.6)
_r_gap = dict(R(77, 62, 1.15, setting=1), floor_release=True)
_ret = [{"ts": (_now2 - timedelta(minutes=2.1)).isoformat(), "dir": "up", "from": 0, "to": 1}]
check("chained release allowed 2.1m after the return at RH 62", T.check_limit("down", _r_gap, {"hist": _dance + _ret, "last_change": _ret[-1]["ts"]}, C)[0] == 0)

# 2026-12-09 tune: release may undo a floor return made inside the light-flip quiet window
_rq = dict(R(73, 58, 1.1, setting=1, hour=5, minute=5), floor_release=True)
_qn = _rq["now"]
_qret = [{"ts": (_qn - timedelta(minutes=40)).isoformat(), "dir": "down", "from": 1, "to": 0},
         {"ts": (_qn - timedelta(minutes=19)).isoformat(), "dir": "up", "from": 0, "to": 1}]
check("flip quiet: release undoes a floor return made inside the quiet window",
      T.check_limit("down", _rq, {"hist": _qret, "last_change": _qret[-1]["ts"]}, C)[0] == 0)
_qold = [{"ts": (_qn - timedelta(minutes=50)).isoformat(), "dir": "down", "from": 1, "to": 0},
         {"ts": (_qn - timedelta(minutes=30)).isoformat(), "dir": "up", "from": 0, "to": 1}]
check("flip quiet: return made before the quiet window -> release still blocked",
      T.check_limit("down", _rq, {"hist": _qold, "last_change": _qold[-1]["ts"]}, C)[0] is None)
check("flip quiet: no floor_release flag -> blocked",
      T.check_limit("down", R(73, 58, 1.1, setting=1, hour=5, minute=5), {"hist": _qret, "last_change": _qret[-1]["ts"]}, C)[0] is None)
_Coff = copy.deepcopy(C); _Coff["floor_release"]["flip_quiet_undo"] = False
check("flip quiet: switch off -> blocked", T.check_limit("down", _rq, {"hist": _qret, "last_change": _qret[-1]["ts"]}, _Coff)[0] is None)
_qnon = [{"ts": (_qn - timedelta(minutes=19)).isoformat(), "dir": "up", "from": 1, "to": 2}]
check("flip quiet: non-dance last change -> other down still blocked",
      T.check_limit("down", dict(R(73, 58, 1.1, setting=2, hour=5, minute=5), floor_release=True), {"hist": _qnon, "last_change": _qnon[-1]["ts"]}, C)[0] is None)
check("flip quiet: normal step still blocked at 05:10", T.check_limit("down", R(74, 52, 1.34, setting=4, hour=5, minute=10), {}, C)[0] is None)
check("flip_quiet_undo on in live config", C_LIVE["floor_release"].get("flip_quiet_undo") is True)

# 2026-12-09 tune: release watch threshold 64 -> 66 (RH kept falling 3-6 pts after a 64 release, bottoming 57-60)
import ctrl2x2 as _CX66
check("release watch_rh 66 in live config", float(C_LIVE["floor_release"]["watch_rh"]) == 66.0)
check("release watch_rh stays 2 under floor return watch", float(C_LIVE["floor_return"]["watch_rh"]) - float(C_LIVE["floor_release"]["watch_rh"]) >= 2)
check("live config releases at median 65.5", _CX66.watch_should_release([68, 65.5, 65], C_LIVE)[0] is True)
check("live config holds at median 66.5", _CX66.watch_should_release([68, 66.5, 66], C_LIVE)[0] is False)
check("cycle release rh stays 64", float(C_LIVE["floor_release"]["rh"]) == 64.0)

# 2026-12-09 12:18 tune: release watch uses watch_rh for the release check and keeps watching while blocked
import time as _tm
_saved = (T.L.ha_get, T.apply_level, T.verify_level, T.save_state, T.log_decision, T.check_limit, T.live)
_rhs = iter([65.5, 65.2, 65.0, 64.8, 64.6, 64.4, 64.2, 64.0])
_writes = []; _calls = {"n": 0}; _logs = []
def _cl(a, r2, st, c):
    _calls["n"] += 1
    _calls["rh_ok"] = r2.get("release_rh")
    return (None, "blocked: min gap") if _calls["n"] < 2 else (0, "")
try:
    T.L.ha_get = lambda path: {"state": str(next(_rhs, 64.0))}
    T.apply_level = lambda lv, c: _writes.append(lv) or True
    T.verify_level = lambda lv, *a, **k: True
    T.save_state = lambda st: None
    T.log_decision = lambda **kw: None
    T.check_limit = _cl
    T.live = lambda m: _logs.append(m)
    _st = {}
    _now = datetime.now(TZ)
    _r = {"lights_on": True, "t": 74.0, "rh_now": None, "period": "day"}
    _res = T.release_watch(_st, _r, C_LIVE, _now, 1.0, "on", 1, 0.08, 0.1, 5.0)
finally:
    (T.L.ha_get, T.apply_level, T.verify_level, T.save_state, T.log_decision, T.check_limit, T.live) = _saved
check("release watch passes release_rh = watch_rh", _calls.get("rh_ok") == float(C_LIVE["floor_release"]["watch_rh"]))
check("release watch keeps watching after a block and releases once", _res is True and _writes == [0] and _calls["n"] == 2)
check("blocked note logged once, no 'next cycle decides'", sum("still watching" in m for m in _logs) == 1 and not any("next cycle decides" in m for m in _logs))


# 2026-12-11 tune: chained return watch after a release watch; night release needs time left in the cycle
_saved2 = (T.L.ha_get, T.apply_level, T.verify_level, T.save_state, T.log_decision, T.check_limit, T.live, T.CX.floor_release)
def _run_rel(lit, mins_ago, rh_seq):
    cc = copy.deepcopy(C_LIVE); cc["floor_return"]["watch_poll_s"] = 0.05
    state = {"lv": 1}; seq = iter(rh_seq); writes = []; logs = []
    def _ha(path):
        if path.endswith(T.E["set"]): return {"state": str(state["lv"])}
        if path.endswith(T.E["mode"]): return {"state": "on"}
        return {"state": str(next(seq, rh_seq[-1]))}
    def _ap(lv, c):
        writes.append(lv); state["lv"] = lv; return True
    try:
        T.L.ha_get = _ha; T.apply_level = _ap; T.verify_level = lambda lv, *a, **k: True
        T.save_state = lambda st: None; T.log_decision = lambda **kw: None
        T.check_limit = lambda a, r2, st, c: (0, ""); T.live = lambda m: logs.append(m)
        T.CX.floor_release = lambda r2, c: (True, "")
        st = {}; now = datetime.now(TZ); start = now - timedelta(minutes=mins_ago)
        r = {"lights_on": lit, "t": 66.0 if not lit else 74.0, "rh_now": None, "period": "night" if not lit else "day"}
        res = T.release_watch(st, r, cc, start, 1.0, "on", 1, 0.05, 0.05, 4.3)
    finally:
        (T.L.ha_get, T.apply_level, T.verify_level, T.save_state, T.log_decision, T.check_limit, T.live, T.CX.floor_release) = _saved2
    return res, writes, logs
check("return_after_release on in live config", C_LIVE["floor_release"].get("return_after_release") is True)
_res, _w, _lg = _run_rel(False, 3.9, [65.0, 64.8, 64.6, 64.5, 64.4])
check("night release skipped with <1.5 min of cycle left", _w == [] and any("night release skipped" in m for m in _lg))
_res, _w, _lg = _run_rel(False, 4.3 - 0.4, [65.0]) if False else _run_rel(False, 2.0, [65.0, 64.8, 64.6, 67.5, 69.0, 70.0, 70.5, 71.0])
check("night release then chained return in the same cycle", _res is True and _w == [0, 1] and any("chained return watch" in m for m in _lg))
_res, _w, _lg = _run_rel(True, 4.1, [65.0, 64.8, 64.6, 64.5])
check("day release not gated by time left", _w[:1] == [0])

print("ALL PASS" if ok == 0 else f"{ok} FAILED"); sys.exit(1 if ok else 0)
