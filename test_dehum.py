#!/usr/bin/env python3
"""Tests for hybrid port 4 dehumidifier trigger control. No HA, no device writes (everything is patched)."""
import os, sys, tempfile
from datetime import datetime, timedelta
sys.path.insert(0, os.path.expanduser("~/tentai/tools"))
import loop as L
import dehum as D
import stages
# Pin flower_1_4 to the fixture bands these checks were written for, so live stage retuning (2026-12-04 VPD 1.2) does not break them.
stages.PROFILES["flower_1_4"] = dict(stages.PROFILES["flower_1_4"], rh=(45, 55), vpd=(1.1, 1.7))
import sample_minute as S
import build_full as B

fails = 0
def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond

L.apply_stage("flower_1_4")
RH_HI = L.TARGETS["rh"][1]

# ---- pure logic
check("range = [high-5, high] clamped", D.trigger_range(55) == (50, 55) and D.trigger_range(60) == (55, 60), (D.trigger_range(55), D.trigger_range(60)))
check("range clamps to 45..62", D.trigger_range(50) == (45, 50) and D.trigger_range(80) == (62, 62) and D.trigger_range(40) == (45, 45), (D.trigger_range(50), D.trigger_range(80), D.trigger_range(40)))
now = datetime.now(L.TZ)
def rd(t=77, rh=52, vpd=1.3, day=True):
    return {"t": t, "rh": rh, "vpd": vpd, "lights_on": day, "tgt": (76, 80)}
tg, why = D.desired(rd(), {}, 55, 45, 1.1, 1.7, (76, 80))
check("day base is high-2", tg == 53, (tg, why))
tg, _ = D.desired(rd(day=False, t=71), {}, 55, 45, 1.1, 1.7, (70, 72))
check("night base is high-3", tg == 52, tg)
tg, _ = D.desired(rd(vpd=0.95), {}, 55, 45, 1.1, 1.7, (76, 80))
check("VPD low tightens", tg == 52, tg)
tg, _ = D.desired(rd(rh=57), {}, 55, 45, 1.1, 1.7, (76, 80))
check("RH over stage high -> full dehumidify (range low)", tg == 50, tg)
tg, _ = D.desired(rd(vpd=1.9, rh=44), {}, 55, 45, 1.1, 1.7, (76, 80))
check("dry tent relaxes but never above stage high", 53 < tg <= 55, tg)
tg, why = D.desired(rd(t=79.8), {}, 55, 45, 1.1, 1.7, (76, 80))
check("near temp band top relaxes (dehumidifier adds heat)", tg == 54, (tg, why))
tg, _ = D.desired(rd(), {"rh": 1.5}, 55, 45, 1.1, 1.7, (76, 80))
check("fast RH rise tightens early", tg == 52, tg)
tg, _ = D.desired(rd(t=75, rh=54.5), {}, 55, 45, 1.1, 1.7, (76, 80))
check("cold + RH near high leans on dehumidifier", tg == 52, tg)

check("plan: step is +/-1", D.plan(55, 50, 50, 55) == (54, "down", "") and D.plan(51, 53, 50, 55)[:2] == (52, "up"))
check("plan: at target holds", D.plan(53, 53, 50, 55)[0] is None)
nv, d, note = D.plan(58, 53, 50, 55)
check("plan: above range recenters to edge", (nv, d) == (55, "down") and "recenter" in note, (nv, d, note))
nv, d, _ = D.plan(40, 53, 50, 55)
check("plan: below range recenters up to edge", (nv, d) == (50, "up"), (nv, d))

H = lambda mins, dr: {"ts": now - timedelta(minutes=mins), "dir": dr}
check("limits: clean", D.check_limits([], "down", now, now - timedelta(hours=3), None) == "")
check("limits: flip quiet", "flip" in D.check_limits([], "down", now, now - timedelta(minutes=5), None))
check("limits: cooldown", "interval" in D.check_limits([H(10, "down")], "down", now, now - timedelta(hours=3), None))
check("limits: hourly cap", "hourly" in D.check_limits([H(55, "down"), H(40, "down"), H(25, "down")], "down", now, now - timedelta(hours=3), None))
check("limits: reversal", "reversal" in D.check_limits([H(25, "down")], "up", now, now - timedelta(hours=3), None))
check("limits: reversal ok after 30m", D.check_limits([H(31, "down")], "up", now, now - timedelta(hours=3), None) == "")
check("limits: paused", D.check_limits([], "down", now, now - timedelta(hours=3), now + timedelta(minutes=5)) == "AI paused")
good = {"mode": "Auto", "auto_mode": "Auto", "enabled": "on", "trigger": 58.0}
check("hold_reason ok when Auto + trigger on", D.hold_reason(good) == "")
for k, v in (("mode", "On"), ("auto_mode", "Timer"), ("enabled", "off"), ("trigger", None)):
    check(f"hold_reason blocks when {k}={v}", D.hold_reason({**good, k: v}) != "")
check("hold_reason blocks when unavailable", D.hold_reason(None) != "")

# ---- loop integration with patched I/O
tmp = tempfile.mkdtemp(prefix="tent_dehum_test_")
L.DEHUM_DECISIONS = os.path.join(tmp, "decisions_dehum.csv")
posts, states_after = [], {}
L.ha_post = lambda path, body: (posts.append((path, body)), states_after.__setitem__("trig", body["value"]))
L.ha_get = lambda path: {"state": str(states_after.get("trig", 0))}
L.live = lambda m: None
import time; time.sleep = lambda s: None
cfgs = {"dehum_ai": True, "no_dehum": False}
L.load_ai_config = lambda: dict(cfgs)
L.DRYRUN = False
L.MODE = "apply"
L.apply_stage("flower_1_4")

def reading(trigger=58.0, rh=57.0, vpd=1.3, t=77.0, mode="Auto", day=True, flip_h=3, enabled="on", auto="Auto"):
    n = datetime.now(L.TZ)
    return {"now": n, "period": "day" if day else "night", "lights_on": day, "last_flip": n - timedelta(hours=flip_h),
            "tgt": L.TARGETS["day" if day else "night"]["temp"], "stage": L.STAGE, "t": t, "rh": rh, "vpd": vpd,
            "ctl": {2: {"mode": "On", "on_power": 3, "cur": 3}, 5: {"mode": "On", "on_power": 2, "cur": 2}},
            "dehum": {"mode": mode, "auto_mode": auto, "trigger": trigger, "enabled": enabled, "on": "off", "cur": 0.0}}

def run(r, st=None, apply=True, paused=False, tr=None):
    posts.clear(); st = {} if st is None else st
    note = L.control_dehum(st, r, tr or {}, r["now"], apply, paused)
    return note, st

note, st = run(reading(trigger=58, rh=57))
check("above-range trigger recentered with ONE write to the trigger entity only",
      len(posts) == 1 and posts[0][1]["entity_id"] == L.DEHUM_TRIGGER and posts[0][1]["value"] == 55, (posts, note))
check("write goes through number.set_value", posts and posts[0][0] == "/api/services/number/set_value")
check("history recorded for rate limits", len(st.get("dehum_hist", [])) == 1)
note, st2 = run(reading(trigger=55, rh=57), st)
check("second write blocked by cooldown", not posts and "interval" in note, note)
note, _ = run(reading(trigger=55, rh=57), apply=False)
check("no writes when not the active writer / suggest mode", not posts)
note, _ = run(reading(trigger=55, rh=57), paused=True)
check("no writes when paused", not posts and "paused" in note.lower(), note)
for kw in ({"mode": "On"}, {"enabled": "off"}, {"auto": "Timer"}, {"trigger": None}):
    note, _ = run(reading(**kw))
    check(f"hold and no write for {kw}", not posts, note)
note, _ = run(reading(flip_h=0))
check("no write right after a light flip", not posts, note)
cfgs["dehum_ai"] = False
note, _ = run(reading(trigger=58, rh=57)); check("dehum_ai off => no write", not posts, note)
cfgs["dehum_ai"] = True; cfgs["no_dehum"] = True
note, _ = run(reading(trigger=58, rh=57)); check("no_dehum => no write", not posts, note)
cfgs["no_dehum"] = False
# normal step
note, _ = run(reading(trigger=53, rh=52, vpd=0.95))
check("VPD low steps trigger down by exactly 1", len(posts) == 1 and posts[0][1]["value"] == 52, (posts, note))
for body in [p[1] for p in posts]:
    check("every post targets only the humidity high trigger", body["entity_id"] == "number.grow_controller_4x4_port_4_humidity_high_trigger")
# decision logging
rows = open(L.DEHUM_DECISIONS).read().splitlines()
check("decisions_dehum.csv written with header + rows", rows[0].startswith("ts_local,") and len(rows) > 5, len(rows))
# safety asserts on the write function itself
for bad in (44, 63, 100, 0):
    try:
        L.apply_dehum_trigger(bad); check(f"apply_dehum_trigger rejects {bad}", False)
    except AssertionError:
        check(f"apply_dehum_trigger rejects {bad}", True)
check("ports 1,3,4,6 still forbidden on the generic path", L.FORBIDDEN_PORTS == {1, 3, 4, 6})
check("port 4 not in CONTROL (no mode/on_power writes)", 4 not in L.CONTROL and set(L.CONTROL) == {2, 5})
src = open(os.path.expanduser("~/tentai/loop.py")).read()
check("loop never references port 4 mode/enable writes", "number/set_value" in src and "select/select_option" not in src and "switch/turn" not in src)

# ---- late flower: range follows stage
L.apply_stage("flower_5_7")
note, _ = run(reading(trigger=58, rh=47, vpd=1.4, t=75, day=True))
check("late flower recenters trigger into 51-56", len(posts) == 1 and posts[0][1]["value"] == 56, (posts, note))
L.apply_stage("flower_1_4")

# ---- data path: sampler + full table carry trigger and AI decisions
ent = S.ENT
check("sampler reads trigger + enable + auto mode", all(k in S.COLS for k in ("t4_dehumidifier_hi_trigger", "t4_dehumidifier_trigger_enabled", "t4_dehumidifier_auto_mode", "t4_ai_dehum_action")))
states = {ent["t4_dehumidifier_hi_trigger"]: {"state": "58"}, ent["t4_dehumidifier_trigger_enabled"]: {"state": "on"},
          ent["t4_dehumidifier_auto_mode"]: {"state": "Auto"}, ent["t4_dehumidifier_mode"]: {"state": "Auto"},
          ent["t4_dehumidifier_cur"]: {"state": "6"}, ent["t4_dehumidifier_on"]: {"state": "on"},
          ent["t4_tent_temp_f"]: {"state": "77"}, ent["t4_tent_rh_pct"]: {"state": "55"}}
row = S.build_row(states, datetime.now(S.TZ))
check("sample row has trigger 58, enabled 1, on 1, power 6, Auto",
      (row["t4_dehumidifier_hi_trigger"], row["t4_dehumidifier_trigger_enabled"], row["t4_dehumidifier_on"], row["t4_dehumidifier_cur"], row["t4_dehumidifier_auto_mode"]) == (58, 1, 1, 6, "Auto"), row)
check("sample columns all present in COLS", set(row) <= set(S.COLS), set(row) - set(S.COLS))
p = os.path.join(tmp, "dd.csv")
open(p, "w").write(",".join(L.DEHUM_FIELDS) + "\n" + "2026-12-04T14:00:00-05:00,apply,day,flower_1_4,77,57,1.3,,3,55,50,55,Auto,off,0,58,53,55,down,yes,why,\n")
check("last_dehum_action reads decision", S.last_dehum_action(p) == "down 58->55", S.last_dehum_action(p))
dec = B.load_decisions(p)
rows_ = [{"ts_utc": "2026-12-04T19:02:00Z"}, {"ts_utc": "2026-12-04T19:30:00Z"}]
B.attach_dehum(rows_, dec)
check("full table joins AI trigger decision within window", rows_[0].get("ai_dehum_trigger_after") == "55" and rows_[0].get("ai_dehum_action") == "down" and "ai_dehum_action" not in rows_[1], rows_)
check("full table has trigger columns", all(c in B.COLS_4X4_FULL for c in ("dehum_hi_trigger", "dehum_trigger_enabled", "dehum_auto_mode", "ai_dehum_trigger_target")))
check("sampler map carries trigger into full table", B.SAMPLE_4X4.get("t4_dehumidifier_hi_trigger") == "dehum_hi_trigger")

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)
