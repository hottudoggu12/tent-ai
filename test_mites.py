#!/usr/bin/env python3
"""Tests for the 2026-12-08 4x4 spider-mite treatment_override (self-expiring config override), the night dehumidifier floor,
canopy fan floor, gradual light dimming (port 1) and the climate_alert/dashboard readers. No HA, no device writes (all patched)."""
import copy, hashlib, json, os, sys, tempfile, time as _time
from datetime import datetime, timedelta
from pathlib import Path
sys.path.insert(0, os.path.expanduser("~/tentai"))
sys.path.insert(0, os.path.expanduser("~/tentai/tools"))
sys.path.insert(0, os.path.expanduser("~/tentai/dash"))
import stages
import loop as L
import dehum as D
import acloud as AC

fails = 0
def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond

ROOT = Path(os.path.expanduser("~/tentai"))
LIVE_CFG = json.load(open(ROOT / "tentai_config.json"))
OV = LIVE_CFG["treatment_override"]
ET = L.TZ
t0 = datetime(2026, 12, 9, 14, 0, tzinfo=ET)

# ---- the live config values Owner asked for
check("override window: expires Dec 19 17:00 ET", OV["expires"] == "2026-12-19T17:00:00-05:00" and OV["enabled"])
check("override day 73-77, night 66-70", tuple(OV["temp_day"]) == (73, 77) and tuple(OV["temp_night"]) == (66, 70))
check("override RH 55-60, cap 62", tuple(OV["rh"]) == (55, 60) and OV["rh_cap"] == 62)
check("override VPD day 1.0-1.3, night 0.9-1.2", tuple(OV["vpd_day"]) == (1.0, 1.3) and tuple(OV["vpd_night"]) == (0.9, 1.2))
check("night dehu floor 58 (dumb humidifier 55), dehu trigger range 58-61, RH cap still 62, canopy min 5, heater backup 65F",
      OV["night_dehu_rh_floor"] == 58 and OV["dehum_trigger_range"] == [58, 61] and OV["rh_cap"] == 62 and OV["canopy_min"] == 5
      and LIVE_CFG["night_dehu"]["heater_target_f"] == 65)
check("light dimming floor 80%, hot above 77F", OV["lights"]["min_fraction"] == 0.8 and OV["lights"]["hot_above_f"] == 77 and OV["lights"]["port"] == 1)

# ---- resolver: applied before expiry, reverts after it
base = stages.climate_for("4x4", "flower_5_7")
cfg = {"treatment_override": copy.deepcopy(OV)}
eff, ov = stages.effective_climate("4x4", base, cfg, datetime(2026, 12, 18, 12, 0, tzinfo=ET))
check("before expiry: override applied", ov is not None and tuple(eff["temp_day"]) == (73, 77) and tuple(eff["rh"]) == (55, 60) and eff["rh_cap"] == 62.0, eff)
check("before expiry: vpd union 0.9-1.3 plus per-period bands", tuple(eff["vpd"]) == (0.9, 1.3) and tuple(eff["vpd_night"]) == (0.9, 1.2))
eff, ov = stages.effective_climate("4x4", base, cfg, datetime(2026, 12, 19, 16, 59, tzinfo=ET))
check("one minute before expiry: still applied", ov is not None)
eff, ov = stages.effective_climate("4x4", base, cfg, datetime(2026, 12, 19, 17, 0, tzinfo=ET))
check("at expiry: reverts to the stage profile", ov is None and tuple(eff["temp_day"]) == (74, 78) and tuple(eff["rh"]) == (52, 56) and eff["rh_cap"] == 59.0, eff)
eff, ov = stages.effective_climate("4x4", base, cfg, datetime(2027, 1, 5, 9, 0, tzinfo=ET))
check("long after expiry: stage profile", ov is None and tuple(eff["rh"]) == (52, 56))
check("not started yet: ignored", stages.treatment_override("4x4", {"treatment_override": dict(OV, start="2026-12-30T00:00:00-05:00")}, t0) is None)
check("disabled: ignored", stages.treatment_override("4x4", {"treatment_override": dict(OV, enabled=False)}, t0) is None)
check("other tent: ignored", stages.treatment_override("2x2", cfg, t0) is None)
check("malformed band: ignored", stages.treatment_override("4x4", {"treatment_override": dict(OV, rh=[60, 55])}, t0) is None)
check("no block: ignored", stages.treatment_override("4x4", {}, t0) is None and stages.treatment_override("4x4", None, t0) is None)
check("naive 'now' is read as ET", stages.treatment_override("4x4", cfg, datetime(2026, 12, 20, 9, 0)) is None)

# ---- loop picks it up through apply_stage; stage_state.json is never touched
ss_md5 = lambda: hashlib.md5((ROOT / "stage_state.json").read_bytes()).hexdigest()
before = ss_md5()
state = {"cfg": copy.deepcopy(LIVE_CFG)}
L.load_ai_config = lambda: copy.deepcopy(state["cfg"])
state["cfg"]["treatment_override"] = dict(OV, expires=(datetime.now(ET) + timedelta(days=3)).isoformat(timespec="seconds"), start="2026-12-01T00:00:00-05:00")
name, cl = L.apply_stage("flower_5_7")
check("loop: stage stays flower_5_7", name == "flower_5_7" and L.STAGE == "flower_5_7")
check("loop: TARGETS use the override", L.TARGETS["day"]["temp"] == (73, 77) and L.TARGETS["night"]["temp"] == (66, 70) and L.TARGETS["rh"] == (55, 60), L.TARGETS)
check("loop: RH cap 62 and cold watch unchanged (66)", L.DOWN_RH_CAP == 62.0 and L.WATCH_COLD == 66.0, (L.DOWN_RH_CAP, L.WATCH_COLD))
check("loop: OVERRIDE flag set", L.OVERRIDE is not None)
check("stage_state.json untouched", ss_md5() == before)
state["cfg"]["treatment_override"]["expires"] = (datetime.now(ET) - timedelta(minutes=1)).isoformat(timespec="seconds")
L.apply_stage("flower_5_7")
check("loop after expiry: back to flower_5_7 targets", L.OVERRIDE is None and L.TARGETS["day"]["temp"] == (74, 78) and L.TARGETS["rh"] == (52, 56) and L.DOWN_RH_CAP == 59.0, L.TARGETS)
check("loop after expiry: no per-period VPD leftovers", "vpd_day" not in L.TARGETS)
state["cfg"]["treatment_override"]["expires"] = (datetime.now(ET) + timedelta(days=3)).isoformat(timespec="seconds")
L.apply_stage("flower_5_7")

# per-period VPD in get_readings
P = L.P
states = {f"sensor.{P}probe_sensor_probe_temperature": {"state": "70", "last_reported": datetime.now().astimezone().isoformat()},
          f"sensor.{P}probe_sensor_probe_humidity": {"state": "58"}, f"sensor.{P}probe_sensor_probe_vpd": {"state": "1.0"}}
rr = L.get_readings(states, datetime(2026, 12, 9, 12, 0, tzinfo=ET))   # lights off 05:00-17:00
check("lights off (12:00): night VPD band 0.9-1.2, night temp band", L.TARGETS["vpd"] == (0.9, 1.2) and rr["tgt"] == (66, 70), (L.TARGETS["vpd"], rr["tgt"]))
rr = L.get_readings(states, datetime(2026, 12, 9, 20, 0, tzinfo=ET))   # lights on
check("lights on (20:00): day VPD band 1.0-1.3, day temp band", L.TARGETS["vpd"] == (1.0, 1.3) and rr["tgt"] == (73, 77), (L.TARGETS["vpd"], rr["tgt"]))
L.apply_stage("flower_5_7")

# ---- patched I/O for loop-level checks
posts = []
tmp = tempfile.mkdtemp(prefix="tent_mites_test_")
L.DEHUM_DECISIONS = os.path.join(tmp, "decisions_dehum.csv")
L.LIVE = os.path.join(tmp, "live.log")
trig = {"v": 0}
L.ha_post = lambda path, body: (posts.append((path, body)), trig.__setitem__("v", body["value"]))
L.ha_get = lambda path: {"state": str(trig["v"])}
L.live = lambda m: None
_time.sleep = lambda s: None
L.DRYRUN = False
L.MODE = "apply"

def rd(t=68.0, rh=58.0, vpd=1.0, day=False, trigger=57.0, p2=3, p5=3):
    n = datetime.now(L.TZ)
    return {"now": n, "period": "day" if day else "night", "lights_on": day, "last_flip": n - timedelta(hours=3),
            "tgt": L.TARGETS["day" if day else "night"]["temp"], "stage": L.STAGE, "t": t, "rh": rh, "vpd": vpd, "co2": 500,
            "ctl": {2: {"mode": "On", "on_power": p2, "cur": p2}, 5: {"mode": "On", "on_power": p5, "cur": p5}},
            "heater": {"on": False, "power": 0},
            "status": {k: (None if v is None else ("low" if v < b[0] - d else "high" if v > b[1] + d else "ok"))
                       for k, v, b, d in (("temp", t, L.TARGETS["day" if day else "night"]["temp"], 0.3),
                                          ("rh", rh, L.TARGETS["rh"], 1.0), ("vpd", vpd, L.TARGETS["vpd"], 0.03))},
            "dehum": {"mode": "Auto", "auto_mode": "Auto", "trigger": trigger, "enabled": "on", "on": "off", "cur": 0.0}}

def dehu(r, st=None, apply=True):
    posts.clear(); st = {} if st is None else st
    note = L.control_dehum(st, r, {}, r["now"], apply, False)
    return note, st

# ---- night dehumidifier-as-heat honors the override RH floor (55): trigger never under 56, no drying under 55
# ---- 17:40 dumb humidifier (55%): port 4 trigger stays 58-61 day or night; night heat floor 58
for day in (False, True):
    for trg in (55, 56, 57):
        note, _ = dehu(rd(rh=57.0, trigger=float(trg), day=day, t=68.0 if not day else 75.0))
        check(f"{'day' if day else 'night'}: trigger {trg} below 58 is recentered up into 58-61", len(posts) == 1 and 58 <= posts[0][1]["value"] <= 61, (posts, note))
    for trg, rh in ((58, 57), (59, 58), (60, 59), (61, 60), (58, 55), (60, 56), (59, 70), (61, 70)):
        note, _ = dehu(rd(rh=rh, trigger=float(trg), day=day, t=68.0 if not day else 75.0))
        check(f"{'day' if day else 'night'}: trigger {trg} RH {rh}: any write stays within 58-61",
              all(58 <= p[1]["value"] <= 61 for p in posts), (posts, note))
for rh in (62.0, 63.0, 70.0):
    note, _ = dehu(rd(rh=rh, trigger=61.0, day=True, t=75.0))
    check(f"day RH {rh}: dehumidifier trigger goes DOWN toward 58 (dehumidifier runs), never below 58", len(posts) == 1 and posts[0][1]["value"] == 60, (posts, note))
    acts, _n = L.decide(rd(rh=rh, trigger=61.0, day=True, t=75.0), {}, {})
    check(f"day RH {rh}: exhaust goes UP (vent)", acts[2][0] == "up", acts)
for rh in ():
    acts, _n = L.decide(rd(rh=rh, trigger=61.0, day=True, t=75.0), {}, {})
    check(f"day RH {rh}: exhaust goes UP (vent)", acts[2][0] == "up", acts)
for rh in (62.0, 63.0, 70.0):
    acts, _n = L.decide(rd(rh=rh, trigger=61.0, day=False, t=68.0), {}, {})
    check(f"night RH {rh}: exhaust goes UP (vent)", acts[2][0] == "up", acts)
for rh in (61.0,):
    note, _ = dehu(rd(rh=rh, trigger=61.0, day=False, t=68.0))
    check(f"night RH {rh} (above band high 60): dehumidifier trigger goes down toward 58, never below", posts and 58 <= posts[0][1]["value"] < 61, (posts, note))
check("RH cap is 62: 62.5 must vent, 61 not", L.rh_must_vent(rd(rh=62.5)) and not L.rh_must_vent(rd(rh=61.0)))

# ---- post-spray RH spike at night (RH ~70): vent + dehumidify toward 60, RH cap 62
r70 = rd(t=68.0, rh=70.0, vpd=0.7, trigger=57.0)
check("RH 70 at night is over the 62 cap: must vent", L.rh_must_vent(r70))
check("RH 61 is not over the cap", not L.rh_must_vent(rd(rh=61.0)) and L.rh_must_vent(rd(rh=62.5)))
acts, _n = L.decide(r70, {}, {})
check("spike: exhaust goes UP at night (not blocked by night over-venting)", acts[2][0] == "up", acts)
note, _ = dehu(r70)
check("spike with trigger 57: the trigger is only brought UP to the 58 floor (57 -> 58), never down", len(posts) == 1 and posts[0][1]["value"] == 58, (posts, note))

# ---- canopy fan floor
L.OVERRIDE = dict(OV)
def canopy(p5, st=None, apply=True, paused=False, mode="On", now=None):
    posts.clear(); st = {} if st is None else st
    r = rd(p5=p5); r["ctl"][5]["mode"] = mode
    n = now or r["now"]
    return L.control_canopy_min(st, r, n, apply, paused), st
note, st = canopy(3)
check("canopy 3 -> 4 (one step) via port 5 on_power only", len(posts) == 1 and posts[0][1] == {"entity_id": L.CONTROL[5]["entity"], "value": 4}, (posts, note))
n2, _ = canopy(4, st)
check("canopy next step waits 10 min", not posts and "waits" in n2, n2)
n3, st3 = canopy(4, st, now=datetime.now(L.TZ) + timedelta(minutes=11))
check("canopy 4 -> 5 after 10 min, stops at the floor 5", len(posts) == 1 and posts[0][1]["value"] == 5, posts)
canopy(5); check("canopy already at 5: no write", not posts)
canopy(6); check("canopy above the floor (6) is never lowered", not posts)
canopy(3, apply=False); check("canopy: no write when not the active writer", not posts)
canopy(3, paused=True); check("canopy: no write while paused", not posts)
canopy(3, mode="Auto"); check("canopy: no write when port 5 is not in On", not posts)
L.OVERRIDE = None
canopy(3); check("canopy: no write without an active override", not posts)

# ---- light dimming (port 1): gradual, floor 80%, back up with margin, restore at lights-off and at expiry
calls = []
cloud = {"onSpead": 10, "atType": 7}
def fake_acloud(*a, timeout=60):
    calls.append(a)
    if a[0] == "get":
        return {"ok": True, "settings": {"atType": cloud["atType"], "onSpead": cloud["onSpead"]}}
    if a[0] == "set-light":
        before = cloud["onSpead"]; cloud["onSpead"] = int(a[1])
        return {"ok": True, "note": "written, readback ok", "before": before}
    return {"ok": False}
L.acloud = fake_acloud
L.OVERRIDE = dict(OV)
def lights(st, t, p2, now, day=True, pwr=None, apply=True, paused=False):
    r = rd(t=t, day=day, p2=p2)
    s_ = {L.LIGHT_POWER: {"state": str(cloud["onSpead"] if pwr is None else pwr)}}
    calls.clear()
    return L.control_mite_lights(st, s_, r, now, apply, paused)
writes = lambda: [c[1] for c in calls if c[0] == "set-light"]
st = {}
lights(st, 79.0, 8, t0)
check("hot first seen: waits for the sustain time (no write yet)", not writes() and "hot_since" in st.get("mite_light", {}), st)
lights(st, 79.0, 8, t0 + timedelta(minutes=5)); check("5 min hot: still no write", not writes())
n = lights(st, 79.0, 8, t0 + timedelta(minutes=11))
check("11 min hot + exhaust high: light 10 -> 9 (one step, baseline 10 read from the cloud)", writes() == [9] and st["mite_light"]["baseline"] == 10, (calls, st))
lights(st, 79.0, 8, t0 + timedelta(minutes=20)); check("inside the 20 min cooldown: no second step", not writes())
lights(st, 79.0, 8, t0 + timedelta(minutes=32)); check("after cooldown: 9 -> 8", writes() == [8], calls)
lights(st, 79.0, 8, t0 + timedelta(minutes=55)); check("floor reached (80% of 10 = 8): never goes below", not writes() and cloud["onSpead"] == 8, (calls, cloud))
lights(st, 76.5, 8, t0 + timedelta(minutes=80)); check("76.5F (under 77 but < 2F margin): hold at 8", not writes())
lights(st, 74.9, 8, t0 + timedelta(minutes=81)); check("74.9F (>=2F margin): step back up 8 -> 9", writes() == [9], calls)
lights(st, 74.9, 8, t0 + timedelta(minutes=95)); check("cooldown again: no step", not writes())
lights(st, 74.9, 8, t0 + timedelta(minutes=105)); check("then 9 -> 10 and state cleared (full level)", writes() == [10] and "mite_light" not in st, (calls, st))
st = {}
lights(st, 79.0, 3, t0); lights(st, 79.0, 3, t0 + timedelta(minutes=15))
check("exhaust not high (p2 3): no dimming even when hot", not writes() and cloud["onSpead"] == 10)
st = {}
lights(st, 76.0, 8, t0); lights(st, 76.0, 8, t0 + timedelta(minutes=15)); check("temp under 77F: no dimming", not writes())
st = {}
lights(st, 79.0, 8, t0, day=False); lights(st, 79.0, 8, t0 + timedelta(minutes=15), day=False); check("lights off: no dimming", not writes())
st = {}
lights(st, 79.0, 8, t0, apply=False); lights(st, 79.0, 8, t0 + timedelta(minutes=15), apply=False)
check("not the active writer: no light writes", not writes() and cloud["onSpead"] == 10)
lights(st, 79.0, 8, t0 + timedelta(minutes=30), paused=True); check("paused: no light writes", not writes())
# restore at lights-off
st = {"mite_light": {"baseline": 10, "cur": 8, "ts": (t0 - timedelta(hours=1)).isoformat()}}; cloud["onSpead"] = 8
lights(st, 70.0, 8, t0, day=False)
check("lights off with a dimmed light: straight back to full", writes() == [10] and "mite_light" not in st, (calls, st))
# restore at expiry / disable
L.OVERRIDE = None
cloud["onSpead"] = 8
st = {"mite_light": {"baseline": 10, "cur": 8, "ts": (t0 - timedelta(hours=1)).isoformat()}}
lights(st, 79.0, 8, t0)
check("override expired: light restored to full automatically and state cleared", writes() == [10] and "mite_light" not in st and cloud["onSpead"] == 10, (calls, st))
cloud["onSpead"] = 9
st = {"mite_light": {"baseline": 10, "cur": 8, "ts": (t0 - timedelta(hours=1)).isoformat()}}
lights(st, 79.0, 8, t0)
check("expired but the level was changed by hand: left alone", not writes() and "mite_light" not in st and cloud["onSpead"] == 9, (calls, st))
cloud["onSpead"] = 10
lights({}, 79.0, 8, t0); check("no override and no state: nothing happens", not calls or all(c[0] != "set-light" for c in calls))
# override on but lights disabled in config -> restore too
L.OVERRIDE = dict(OV, lights=dict(OV["lights"], enabled=False)); cloud["onSpead"] = 9
st = {"mite_light": {"baseline": 10, "cur": 9, "ts": (t0 - timedelta(hours=1)).isoformat()}}
lights(st, 79.0, 8, t0); check("lights.enabled false: restored to full", writes() == [10], calls)
# device does not follow -> self-disable
L.OVERRIDE = dict(OV); cloud["onSpead"] = 10
st = {}
lights(st, 79.0, 8, t0); lights(st, 79.0, 8, t0 + timedelta(minutes=11))
lights(st, 79.0, 8, t0 + timedelta(minutes=16), pwr=10)
n = lights(st, 79.0, 8, t0 + timedelta(minutes=21), pwr=10)
check("sensor never follows the write: dimming disables itself", st["mite_light"].get("disabled") is True, st)
lights(st, 79.0, 8, t0 + timedelta(minutes=60), pwr=10); check("disabled: no further dimming", not writes())
L.OVERRIDE = None; cloud["onSpead"] = 9
lights(st, 79.0, 8, t0 + timedelta(minutes=70)); check("disabled state is still restored at expiry", writes() == [10], (calls, st))
# write guards
for bad in (4, 11, 0):
    try:
        L.apply_light_level(bad); check(f"apply_light_level rejects {bad}", False)
    except AssertionError:
        check(f"apply_light_level rejects {bad}", True)
check("generic path still forbids ports 1,3,4,6; CONTROL still ports 2,5", L.FORBIDDEN_PORTS == {1, 3, 4, 6} and set(L.CONTROL) == {2, 5})

# ---- acloud.set_light is port 1 / Schedule / onSpead only
class FakeCloud:
    updates = []
    at = 7
    speak = 10
    def __init__(self): pass
    def settings(self, port):
        assert port == 1
        return {"atType": FakeCloud.at, "onSpead": 10 if not FakeCloud.updates else FakeCloud.updates[-1][1]["onSpead"], "onSelfSpead": 6,
                "devHtf": 194, "devHh": 100, "speak": FakeCloud.speak, "schedStartTime": 1020, "schedEndtTime": 300}
    id_strs = []
    speak_follows = True
    def update(self, port, vals, id_str=None):
        FakeCloud.updates.append((port, vals)); FakeCloud.id_strs.append(id_str)
        if FakeCloud.speak_follows:
            FakeCloud.speak = vals.get("onSpead", FakeCloud.speak)
    def reset(self):
        FakeCloud.updates = []; FakeCloud.id_strs = []; FakeCloud.at = 7; FakeCloud.speak = 10; FakeCloud.speak_follows = True
AC.Cloud = FakeCloud; _time.sleep = lambda s: None
res = AC.set_light(9)
check("set_light writes only {onSpead: 9} on port 1 and reads back", FakeCloud.updates == [(1, {"onSpead": 9})] and res["ok"] and res["before"] == 10, (FakeCloud.updates, res))
check("set_light sends the Schedule idStr plus ON-level id 18 (dimfix 18:51)", FakeCloud.id_strs == ["[16,22,23,40,18]"], FakeCloud.id_strs)
FakeCloud.speak_follows = False
res = AC.set_light(8)
check("device ignores the level (speak stays): readback MISMATCH", not res["ok"] and "MISMATCH" in res["note"], res)
FakeCloud.reset(None)
for bad in (4, 11):
    try:
        AC.set_light(bad); check(f"set_light rejects {bad}", False)
    except AC.CloudError:
        check(f"set_light rejects {bad} (absolute floor 5)", True)
FakeCloud.at = 3
try:
    AC.set_light(9); check("set_light refuses when port 1 is not in Schedule", False)
except AC.CloudError:
    check("set_light refuses when port 1 is not in Schedule", True)
check("acloud.set_low still port 2 only", "only port 2" in open(ROOT / "acloud.py").read())

# ---- dimfix: failed light write is recorded once and dimming backs off (no retry every cycle); restore still works
cloud["fail"] = True
_orig_fake = fake_acloud
def failing_acloud(*a, timeout=60):
    if a[0] == "set-light" and cloud.get("fail"):
        calls.append(a)
        return {"ok": False, "note": "written, readback MISMATCH"}
    return _orig_fake(*a, timeout=timeout)
L.acloud = failing_acloud
L.OVERRIDE = dict(OV, lights=dict(OV["lights"], write_disabled=False)); cloud["onSpead"] = 10
st = {}
lights(st, 79.0, 8, t0); lights(st, 79.0, 8, t0 + timedelta(minutes=11))
ml = st.get("mite_light", {})
check("failed write: recorded once, dimming disabled", writes() == [9] and ml.get("disabled") is True and ml.get("write_fail") == 1, (calls, st))
lights(st, 79.0, 8, t0 + timedelta(minutes=16)); lights(st, 79.0, 8, t0 + timedelta(minutes=40))
check("disabled after a failed write: no retry on later cycles", not writes() and st["mite_light"].get("write_fail") == 1, (calls, st))
# config kill switch
L.OVERRIDE = dict(OV, lights=dict(OV["lights"], write_disabled=True)); cloud["fail"] = False
st = {}
lights(st, 79.0, 8, t0); lights(st, 79.0, 8, t0 + timedelta(minutes=11))
check("lights.write_disabled true: no light write", not writes() and st["mite_light"].get("disabled") is True, (calls, st))
# disabled, but the light was dimmed earlier: lights-off still restores full
st = {"mite_light": {"baseline": 10, "cur": 9, "disabled": True, "disabled_reason": "x"}}; cloud["onSpead"] = 9
lights(st, 70.0, 4, t0, day=False)
check("dimming disabled + lights off: dimmed light restored to full", writes() == [10] and "mite_light" not in st, (calls, st))
# disabled + lights on: stays put
st = {"mite_light": {"baseline": 10, "cur": 9, "disabled": True, "disabled_reason": "x"}}; cloud["onSpead"] = 9
lights(st, 79.0, 4, t0)
check("dimming disabled + lights on: light left as is", not writes() and st["mite_light"]["cur"] == 9, (calls, st))
# restore write fails: recorded, retried only after 60 min
cloud["fail"] = True
L.OVERRIDE = None
st = {"mite_light": {"baseline": 10, "cur": 9}}; cloud["onSpead"] = 9
lights(st, 70.0, 4, t0, day=False)
check("failed restore at expiry: recorded once", writes() == [10] and st["mite_light"].get("restore_fail") == 1, (calls, st))
lights(st, 70.0, 4, t0 + timedelta(minutes=30), day=False)
check("failed restore: no retry within 60 min", not writes(), calls)
cloud["fail"] = False
lights(st, 70.0, 4, t0 + timedelta(minutes=61), day=False)
check("failed restore: retried after 60 min and restored", writes() == [10] and "mite_light" not in st, (calls, st))
L.acloud = _orig_fake
cloud.pop("fail", None)
L.OVERRIDE = dict(OV)
cloud["onSpead"] = 10

# ---- climate_alert reads the same effective targets; night spray spike gets a grace period
import climate_alert as CA
real_load = CA.load_json
ss = json.load(open(ROOT / "stage_state.json"))
def fake_load(p, d):
    p = str(p)
    if p.endswith("stage_state.json"): return ss
    if p.endswith("tentai_config.json"): return {"treatment_override": dict(OV)}
    return real_load(p, d)
CA.load_json = fake_load
tg = CA.stage_targets("4x4")
check("climate_alert uses the override targets", tg["temp_day"] == [73, 77] and tg["rh"] == [55, 60] and tg.get("override") and tg["stage"] == "flower_5_7", tg)
fresh = lambda v: {"state": str(v), "last_reported": datetime.now().astimezone().isoformat(), "last_updated": datetime.now().astimezone().isoformat()}
def ev(t, rh, on):
    s_ = {TENT["temp"]: fresh(t), TENT["rh"]: fresh(rh), TENT["vpd"]: fresh(1.0)}
    return CA.evaluate("4x4", s_, on)
TENT = CA.TENTS["4x4"]
e = ev(70.0, 70.0, False)
check("night RH 70 (spray spike) is flagged but with a 120 min grace", e["why"] and "RH" in e["why"][0] and e["grace_min"] == 120.0, e)
e = ev(70.0, 58.0, False); check("night RH 58 in band: nothing", not e["why"], e)
e = ev(70.0, 70.0, True); check("DAY RH 70: no grace", e["grace_min"] == 0.0 and e["why"], e)
e = ev(79.5, 58.0, True); check("day 79.5F over 77+1: out of band", any("temp" in w for w in e["why"]), e)
e = ev(75.0, 58.0, True); check("day 75F, RH 58: in band", not e["why"], e)
CA.load_json = lambda p, d: ss if str(p).endswith("stage_state.json") else ({"treatment_override": dict(OV, expires="2026-12-08T09:00:00-05:00")} if str(p).endswith("tentai_config.json") else real_load(p, d))
tg = CA.stage_targets("4x4")
check("climate_alert after expiry: stage_state targets", tg["rh"] == ss["tents"]["4x4"]["climate"]["rh"] and not tg.get("override"), tg)
CA.load_json = real_load

# ---- dashboard phone page reads the same effective targets
import phone as PH
PH.D._load_json = lambda p, d: ({"treatment_override": dict(OV)} if str(p).endswith("tentai_config.json") else json.load(open(p)))
tg = PH._targets(ss, "4x4")
check("phone page shows override targets + expiry", tg["temp_day"] == [73, 77] and tg["rh_cap"] == 62.0 and tg.get("override_expires") == OV["expires"], tg)
tg2 = PH._targets(ss, "2x2")
check("2x2 targets untouched", tg2["rh"] == ss["tents"]["2x2"]["climate"]["rh"] and "override" not in tg2, tg2)
PH.D._load_json = lambda p, d: ({"treatment_override": dict(OV, expires="2026-12-08T09:00:00-05:00")} if str(p).endswith("tentai_config.json") else json.load(open(p)))
tg = PH._targets(ss, "4x4"); check("phone page after expiry: stage_state targets", tg["rh"] == ss["tents"]["4x4"]["climate"]["rh"] and "override" not in tg, tg)

check("stage_state.json still untouched at the end", ss_md5() == before)
# ---- 18:20: dimming may start at exhaust 4; exhaust capped at 4 while lights on and RH < 55 (unless T >= 80F)
check("config: dimming exhaust_high_at 4 and exhaust_cap_low_rh level 4 / RH<55 / safety 80F",
      OV["lights"]["exhaust_high_at"] == 4 and OV["exhaust_cap_low_rh"] == {"level": 4, "rh_below": 55, "safety_temp_f": 80})
check("config: dimming floor 80%, step 1, expiry unchanged", OV["lights"]["min_fraction"] == 0.8 and OV["lights"]["step"] == 1 and OV["expires"] == "2026-12-19T17:00:00-05:00")
L.OVERRIDE = dict(OV)
def cap_r(t=78.2, rh=41.8, day=True, p2=4):
    return rd(t=t, rh=rh, day=day, p2=p2)
check("cap active: lights on, RH 41.8 < 55, T 78.2 -> cap 4", L.mite_exhaust_cap(cap_r())[0] == 4.0)
check("no cap when RH is 55 or more", L.mite_exhaust_cap(cap_r(rh=55.0))[0] is None and L.mite_exhaust_cap(cap_r(rh=58))[0] is None)
check("no cap at T >= 80F (safety)", L.mite_exhaust_cap(cap_r(t=80.0))[0] is None and L.mite_exhaust_cap(cap_r(t=80.5))[0] is None)
check("cap still applies at 79.9F", L.mite_exhaust_cap(cap_r(t=79.9))[0] == 4.0)
check("no cap with lights off", L.mite_exhaust_cap(cap_r(day=False))[0] is None)
L.OVERRIDE = None
check("no cap without the override", L.mite_exhaust_cap(cap_r())[0] is None)
L.OVERRIDE = dict(OV)
st0 = {}
nv, note = L.check_limit(2, "up", cap_r(p2=4), st0)
check("p2 4 -> 5 blocked when capped", nv is None and "capped" in note, note)
nv, note = L.check_limit(2, "up", cap_r(p2=3), st0)
check("p2 3 -> 4 still allowed (below the cap)", nv == 4, (nv, note))
nv, note = L.check_limit(2, "up", cap_r(t=80.5, p2=4), st0)
check("p2 4 -> 5 allowed at T >= 80F", nv == 5, (nv, note))
nv, note = L.check_limit(2, "up", cap_r(rh=57, p2=4), st0)
check("p2 4 -> 5 allowed when RH >= 55", nv == 5, (nv, note))
nv, note = L.check_limit(2, "up", cap_r(day=False, p2=4), st0)
check("lights off: p2 4 -> 5 not blocked by the mite cap", "mite" not in note, note)

# dimming starts at exhaust 4
cloud["onSpead"] = 10
st = {}
lights(st, 78.2, 4, t0)
lights(st, 78.2, 4, t0 + timedelta(minutes=11))
check("lights on, T 78.2, exhaust 4: light dims 10 -> 9 after the sustain time", writes() == [9], (calls, st))
st = {}
cloud["onSpead"] = 10
lights(st, 78.2, 3, t0)
lights(st, 78.2, 3, t0 + timedelta(minutes=11))
check("exhaust 3: no dimming", not writes())
L.OVERRIDE = None
lights({}, 78.2, 4, t0 + timedelta(minutes=30), day=False)
cloud["onSpead"] = 10

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)
