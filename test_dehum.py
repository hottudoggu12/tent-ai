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

# ---- 2026-12-08 night dehumidifier-as-heat (flower_5_7 and later, lights off); heater is backup only
ND = D.nd_cfg({})
check("night rule defaults: enabled, floor 45, heat trigger 48, step 2, heater 68F, cold 64F",
      ND["enabled"] and ND["rh_floor"] == 45 and ND["heat_trigger"] == 48 and ND["step"] == 2 and ND["heater_target_f"] == 68 and ND["backup_cold_f"] == 64)
check("night rule applies to flower_5_7/ripen/flush, not flower_1_4/veg",
      all(D.nd_stage_ok(x, ND) for x in ("flower_5_7", "ripen", "flush")) and not any(D.nd_stage_ok(x, ND) for x in ("flower_1_4", "veg", "transition")))
check("night rule off when disabled", not D.nd_stage_ok("flower_5_7", D.nd_cfg({"night_dehu": {"enabled": False}})))
check("night floor trigger is rh_floor+1 (46), never under the 45 clamp", D.nd_floor_trigger(ND) == 46 and D.nd_floor_trigger({"rh_floor": 30}) == D.ABS_MIN)
nr = lambda t=68.0, rh=53.0, day=False: {"t": t, "rh": rh, "lights_on": day}
check("heat call at night when under band top and RH above floor", D.night_heat_target(nr(), ND, (66, 70))[0] == 48)
check("no heat call with lights on", D.night_heat_target(nr(day=True), ND, (66, 70))[0] is None)
check("no heat call within 1F of night band top (never push temp above the band)", D.night_heat_target(nr(t=69.0), ND, (66, 70))[0] is None and D.night_heat_target(nr(t=68.9), ND, (66, 70))[0] == 48)
check("no heat call when RH is within 2 of the 45 floor", D.night_heat_target(nr(rh=46.9), ND, (66, 70))[0] is None and D.night_heat_target(nr(rh=47.0), ND, (66, 70))[0] == 48)
check("heat trigger can never be configured under the floor trigger", D.night_heat_target(nr(), D.nd_cfg({"night_dehu": {"heat_trigger": 30}}), (66, 70))[0] == 46)
check("backup cold floor = safer of 64F and band low - 2 (66 -> 64, 70 -> 68)", D.backup_cold_floor(ND, (66, 70)) == 64 and D.backup_cold_floor(ND, (70, 72)) == 68 and D.backup_cold_floor(ND, (64, 68)) == 64)
check("plan: step override moves by 2, still clamped", D.plan(54, 48, 46, 56, 2) == (52, "down", "") and D.plan(47, 48, 46, 56, 2)[0] == 48 and D.plan(54, 48, 46, 56)[0] == 53)

L.apply_stage("flower_5_7")
check("flower_5_7 night band is 66-70", tuple(L.TARGETS["night"]["temp"]) == (66, 70), L.TARGETS["night"])
cfgs.pop("night_dehu", None)
note, st = run(reading(trigger=56, rh=57, vpd=1.35, t=68.0, day=False))
check("night + flower_5_7: trigger steps DOWN by 2 toward the stage floor 53 (single trigger write)", len(posts) == 1 and posts[0][1]["value"] == 54 and posts[0][1]["entity_id"] == L.DEHUM_TRIGGER, (posts, note))
note, _ = run(reading(trigger=54, rh=57, vpd=1.35, t=68.0, day=False), st)
check("next heat step is rate limited by the 20m cooldown", not posts and "interval" in note, note)
note, _ = run(reading(trigger=53, rh=57, vpd=1.35, t=68.0, day=False))
check("at the heat trigger (stage floor 52 + 1 = 53): hold", not posts, note)
note, _ = run(reading(trigger=48, rh=53, vpd=1.35, t=69.5, day=False))
check("temp near band top: heat call drops, trigger goes UP toward normal", len(posts) == 1 and posts[0][1]["value"] > 48, (posts, note))
note, _ = run(reading(trigger=48, rh=46.0, vpd=1.35, t=68.0, day=False))
check("RH near the 45 floor: no further dehumidifying (trigger steps up, never down)", all(p[1]["value"] > 48 for p in posts), (posts, note))
for rh_ in (50.0, 46.5, 44.0):
    note, _ = run(reading(trigger=47, rh=rh_, vpd=1.35, t=68.0, day=False))
    check(f"RH {rh_}: trigger never written below 46", all(p[1]["value"] >= 46 for p in posts), (posts, note))
note, _ = run(reading(trigger=48, rh=53, vpd=1.35, t=68.0, day=True))
check("lights on (day): trigger below the normal range recenters up to 51, no heat mode", len(posts) == 1 and posts[0][1]["value"] == 51, (posts, note))
note, _ = run(reading(trigger=48, rh=53, vpd=1.35, t=68.0, day=False), apply=False)
check("not the active writer: no writes", not posts)
note, _ = run(reading(trigger=54, rh=53, vpd=1.35, t=68.0, day=False, mode="On"))
check("port 4 not in Auto: still hands off", not posts)
cfgs["night_dehu"] = {"enabled": False}
note, _ = run(reading(trigger=54, rh=53, vpd=1.35, t=68.0, day=False))
check("rule disabled: normal night trigger only (54 stays in 51-56, holds or moves by 1 only)", all(abs(p[1]["value"] - 54) == 1 for p in posts) and all(p[1]["value"] >= 51 for p in posts), (posts, note))
cfgs.pop("night_dehu", None)
L.apply_stage("flower_1_4")
note, _ = run(reading(trigger=52, rh=52, vpd=1.3, t=71.0, day=False))
check("flower_1_4 night: rule inactive, trigger held at its normal night target", not posts and "night heat inactive" in note, (posts, note))
note, _ = run(reading(trigger=48, rh=52, vpd=1.3, t=71.0, day=False))
check("flower_1_4 night: a low trigger is recentered up into the normal 50-55 range, never lowered", len(posts) == 1 and posts[0][1]["value"] == 50, (posts, note))

# heater backup role (port 3): only after the stage is flower_5_7+, only lowers the target, restores when off
HT = L.HEATER_TARGET
def hstates(target=70.0, mode="Auto", auto="Target", tgt_on="on"):
    return {HT: {"state": str(target)}, L.HEATER_MODE_ENT["mode"]: {"state": mode}, L.HEATER_MODE_ENT["auto_mode"]: {"state": auto},
            L.HEATER_MODE_ENT["target_on"]: {"state": tgt_on}}
def hrun(stage, states, st=None, apply=True, paused=False, t=68.0, day=False, heater_on=False, now_=None):
    posts.clear(); st = {} if st is None else st
    L.apply_stage(stage)
    r = reading(t=t, day=day); r["heater"] = {"on": heater_on, "power": 0.0}
    n = now_ or r["now"]
    return L.control_heater_backup(st, states, r, n, apply, paused), st
note, st = hrun("flower_1_4", hstates())
check("flower_1_4: heater target never touched (rule inactive until stage changes)", not posts, note)
note, st = hrun("flower_5_7", hstates(70.0))
check("flower_5_7: heater target 70 -> 68 with ONE write to port 3 target only",
      len(posts) == 1 and posts[0][1] == {"entity_id": HT, "value": 68} and posts[0][0] == "/api/services/number/set_value", (posts, note))
check("previous heater target remembered for restore", st["night_dehu"]["prev"] == 70.0 and st["night_dehu"]["wrote"] == 68)
note, st = hrun("flower_5_7", hstates(68.0), st)
check("heater already at 68: hold", not posts, note)
note, _ = hrun("flower_5_7", hstates(66.0))
check("heater target already lower than 68 (set by hand): never raised", not posts, note)
note, _ = hrun("flower_5_7", hstates(70.0), apply=False)
check("heater not written when not the active writer", not posts)
note, _ = hrun("flower_5_7", hstates(70.0), paused=True)
check("heater not written while paused", not posts)
for kw in ({"mode": "On"}, {"auto": "Timer"}, {"tgt_on": "off"}):
    note, _ = hrun("flower_5_7", hstates(70.0, **kw))
    check(f"heater hands off when {kw}", not posts, note)
note, _ = hrun("flower_5_7", hstates(70.0), st=dict(st, night_dehu={"prev": 70.0, "wrote": 68, "ts": datetime.now(L.TZ).isoformat()}))
check("heater write rate limited to one per 30m", not posts, note)
old = dict(st["night_dehu"], ts=(datetime.now(L.TZ) - timedelta(hours=2)).isoformat())
note, st3 = hrun("flower_1_4", hstates(68.0), st=dict(st, night_dehu=old))
check("stage back to flower_1_4 restores heater to the remembered 70 (only because 68 is still our value)", len(posts) == 1 and posts[0][1]["value"] == 70 and "night_dehu" not in st3, (posts, note))
note, st3 = hrun("flower_1_4", hstates(67.0), st=dict(st, night_dehu=old))
check("heater changed by hand since: no restore, forgotten", not posts and "night_dehu" not in st3, note)
cfgs["night_dehu"] = {"enabled": False}
note, st3 = hrun("flower_5_7", hstates(70.0))
check("rule disabled: heater not lowered", not posts, note)
cfgs.pop("night_dehu", None)
lines = []
L.live = lambda m: lines.append(m)
note, _ = hrun("flower_5_7", hstates(68.0), t=63.0, heater_on=False)
check("below the cold backup floor (64F) with heater idle: loud NIGHT HEAT line", any("below the backup floor" in m for m in lines), lines)
lines.clear(); note, _ = hrun("flower_5_7", hstates(68.0), t=63.0, heater_on=True)
check("heater running below floor: no alarm", not any("below the backup floor" in m for m in lines), lines)
L.live = lambda m: None
for bad in (50, 61, 73, 100):
    try:
        L.apply_heater_target(bad); check(f"apply_heater_target rejects {bad}", False)
    except AssertionError:
        check(f"apply_heater_target rejects {bad}", True)
posts.clear(); L.apply_heater_target(68)
check("apply_heater_target writes only port 3 Target temperature", posts == [("/api/services/number/set_value", {"entity_id": "number.grow_controller_4x4_port_3_target_temperature", "value": 68})], posts)
check("generic path still forbids ports 1,3,4,6 and CONTROL is still ports 2,5", L.FORBIDDEN_PORTS == {1, 3, 4, 6} and set(L.CONTROL) == {2, 5})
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

# ---- 2026-12-08 09:25 tune: VPD-low tighten skipped when RH is within 2 of the stage RH low
tg, why = D.desired(rd(t=66, rh=52.3, vpd=1.03, day=False), {}, 56, 52, 1.3, 1.4, (66, 70))
check("night flower_5_7 RH 52.3 VPD low: no tighten, trigger 53", tg == 53, (tg, why))
tg, why = D.desired(rd(t=66, rh=55, vpd=1.15, day=False), {}, 56, 52, 1.3, 1.4, (66, 70))
check("night flower_5_7 RH 55 VPD low: still tightens to 52", tg == 52, (tg, why))
print("ALL PASS" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)

# ---- 2026-12-08 tune: night heat floor follows the stage RH low (flower_5_7 52-56)
L.apply_stage("flower_5_7")
cfgs.pop("night_dehu", None)
note, st = run(reading(trigger=48, rh=47.4, vpd=1.27, t=68.9, day=False))
check("night flower_5_7 RH 47 (under 52 low): no heat call, trigger not stepped lower", all(p_[1]["value"] > 48 for p_ in posts), (posts, note))
note, st = run(reading(trigger=56, rh=53, vpd=1.3, t=68.0, day=False))
check("night flower_5_7 RH 53 (< floor 52 + 2): no step down under 53", all(p_[1]["value"] >= 53 for p_ in posts), (posts, note))
note, st = run(reading(trigger=58, rh=55, vpd=1.3, t=67.0, day=False))
check("night flower_5_7 RH 55: heat call still allowed but floored at trigger 53+", all(p_[1]["value"] >= 53 for p_ in posts), (posts, note))
