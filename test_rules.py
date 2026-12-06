#!/usr/bin/env python3
"""Sanity-rule tests. Does not talk to Home Assistant or change devices."""
import sys
from datetime import datetime, timedelta
import loop as L
import stages

def fake(t, rh, vpd, period="night", p2=6, p5=3, heater=None):
    tgt = L.TARGETS[period]["temp"]
    now = datetime.now(L.TZ)
    r = {"now": now, "period": period, "lights_on": period == "day", "last_flip": now - timedelta(hours=3),
         "tgt": tgt, "stage": L.STAGE, "t": t, "rh": rh, "vpd": vpd, "co2": 500, "ct": t, "crh": rh, "cvpd": vpd,
         "ctl": {2: {"mode": "On", "on_power": p2, "cur": p2}, 5: {"mode": "On", "on_power": p5, "cur": p5}},
         "heater": heater or {"on": False, "power": 0}}
    st_ = lambda v, rg, db: None if v is None else ("low" if v < rg[0] - db else "high" if v > rg[1] + db else "ok")
    r["status"] = {"temp": st_(t, tgt, 0.3), "rh": st_(rh, L.TARGETS["rh"], 1.0),
                   "vpd": st_(vpd, L.TARGETS["vpd"], 0.03)}
    return r

fails = 0

def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond

# Restore default stage in case a previous test run changed in-memory constants.
L.apply_stage("flower_1_4")

# The 12:35:59 bad suggestion case: 70.106F night, RH 48.4, VPD 1.29. Never up.
r = fake(70.106, 48.4, 1.29, "night")
a, why = L.rule_direction(r)
check("12:35 never up", a != "up", (a, why, r["status"]))
check("12:35 hold or down", a in ("hold", "down"), (a, why))
sa, note = L.sanitize_action("up", r)
check("12:35 model-up overridden", sa == "hold" and note.startswith("overridden:"), (sa, note))

r = fake(71.5, 63.0, 1.05, "night")
a, why = L.rule_direction(r)
check("high RH -> up", a == "up", (a, why, r["status"]))

r = fake(71.4, 54.4, 1.19, "night")
a, why = L.rule_direction(r)
check("in range hold", a == "hold", (a, why, r["status"]))

# Temp above the night band while RH is below the stage low: each direction
# is blocked, so the loop holds. 48% was below the old 50-60 band; it is
# in-band now and correctly votes "up: temp high".
_rh_conflict = L.TARGETS["rh"][0] - 2.0  # below low minus the 1.0 status deadband
_vpd_mid = (L.TARGETS["vpd"][0] + L.TARGETS["vpd"][1]) / 2.0
_t_conflict = L.TARGETS["night"]["temp"][1] + 1.0
r = fake(_t_conflict, _rh_conflict, _vpd_mid, "night")
a, why = L.rule_direction(r)
check("conflict hold", a == "hold" and "no safe move" in why and "RH is below target low" in why and "above band high" in why, (a, why, r["status"]))

r = fake(69.5, 48.0, 1.3, "night")
a, why = L.rule_direction(r)
check("cold+dry down", a == "down", (a, why, r["status"]))

# --- Phase 1: pacing ---
check("settle/cooldown is 20 min (15-30 min response)", L.COOLDOWN_MIN == 20 and L.SETTLE_MIN == 20, L.COOLDOWN_MIN)
now = datetime.now(L.TZ)
r = fake(69.5, 48.0, 1.3, "night", p2=6)
r["now"] = now
st = {"last_change_p2": (now - timedelta(minutes=13)).isoformat(), "hist": []}
nv, note = L.check_limit(2, "down", r, st)
check("13 min after a step is still settling", nv is None and "min interval" in note, (nv, note))
st = {"last_change_p2": (now - timedelta(minutes=21)).isoformat(), "hist": []}
nv, note = L.check_limit(2, "down", r, st)
check("21 min after a step is allowed", nv == 5, (nv, note))

# --- Phase 1: night over-venting (heater is read-only) ---
ov = fake(68.0, 52.0, 1.2, "night", p2=7, heater={"on": True, "power": 7})
check("over_venting detects heater-high night under 70F", L.over_venting_now(ov))
plan, _ = L.decide(ov, {}, {})
check("over-venting with exhaust high -> down", plan[2][0] == "down" and "over-venting" in plan[2][1], plan[2])
check("canopy is not moved for over-venting", plan[5][0] == "hold", plan[5])
ok, why = L.why_up(ov)
check("over-venting blocks exhaust up", not ok and "over-venting" in why, (ok, why))
nv, note = L.check_limit(2, "up", ov, {})
check("hard limit blocks over-venting up", nv is None and "over-venting" in note, (nv, note))

day = fake(68.0, 52.0, 1.2, "day", p2=7, heater={"on": True, "power": 7})
check("over-venting does not fire during lights-on", not L.over_venting_now(day))

cool_heat = fake(68.0, 52.0, 1.2, "night", p2=7, heater={"on": True, "power": 3})
check("over-venting needs heater at 6+", not L.over_venting_now(cool_heat))

warm = fake(71.0, 52.0, 1.2, "night", p2=7, heater={"on": True, "power": 8})
check("over-venting needs temp under 70F", not L.over_venting_now(warm))

# exhaust not yet high: do not raise, but do not force down
low_ex = fake(68.0, 52.0, 1.2, "night", p2=4, heater={"on": True, "power": 8})
# in-band-ish RH 52, temp low 68 -> decide may already want down from temp low
plan, _ = L.decide(low_ex, {}, {})
check("over-venting never raises exhaust even if not high yet", plan[2][0] != "up", plan[2])

# --- forbidden ports ---
for port in (1, 3, 4, 6):
    nv, note = L.check_limit(port, "down", ov, {})
    check(f"port {port} is never writable", nv is None and "not allowed" in note, (nv, note))
check("CONTROL is only ports 2 and 5", set(L.CONTROL) == {2, 5})
check("FORBIDDEN includes heater port 3", 3 in L.FORBIDDEN_PORTS)

# --- stages ---
check("default stage is flower_1_4", L.STAGE == "flower_1_4")
_cfg = L.load_ai_config()
_cl = stages.apply_no_dehum(stages.climate_for("4x4", "flower_1_4"), bool(_cfg.get("no_dehum")))
_expected = {"day": {"temp": tuple(_cl["temp_day"])}, "night": {"temp": tuple(_cl["temp_night"])},
             "rh": tuple(_cl["rh"]), "vpd": tuple(_cl["vpd"])}
check("flower_1_4 matches early-flower targets", L.TARGETS == _expected, (L.TARGETS, _expected))
L.apply_stage("seedling")
check("seedling raises RH targets", L.TARGETS["rh"] == (65, 75) and L.TARGETS["night"]["temp"] == (72, 75), L.TARGETS)
check("seedling down-RH cap follows the new high", L.DOWN_RH_CAP == 78.0, L.DOWN_RH_CAP)
r = fake(73.0, 68.0, 0.7, "night")
check("seedling mid-band holds", L.rule_direction(r)[0] == "hold", (L.rule_direction(r), r["status"], r["tgt"]))
L.apply_stage("ripen")
check("ripen watchdog cold follows night floor below 70", L.WATCH_COLD == 64.0, L.WATCH_COLD)
L.apply_stage("flower_1_4")
check("stage restored to flower_1_4", L.STAGE == "flower_1_4" and L.WATCH_COLD == 70.0 and L.DOWN_RH_CAP == 65.0, (L.STAGE, L.WATCH_COLD, L.DOWN_RH_CAP))
check("no_dehum is off for the 4x4", (not bool(_cfg.get("no_dehum"))) and L.DOWN_RH_CAP == float(_cl["rh_cap"]), (_cfg.get("no_dehum"), L.DOWN_RH_CAP, _cl.get("rh_cap")))


# --- full range 0 plus safety ---
check("port 2 min is 0", L.CONTROL[2]["min"] == 0 and L.CONTROL[2]["max"] == 8)
check("port 5 min is 0", L.CONTROL[5]["min"] == 0 and L.CONTROL[5]["max"] == 6)
now = datetime.now(L.TZ)
r0 = fake(69.5, 48.0, 1.3, "night", p2=1)
r0["now"] = now; r0["last_flip"] = now - timedelta(hours=3)
nv, note = L.check_limit(2, "down", r0, {})
check("down 1->0 is allowed", nv == 0, (nv, note))
r00 = fake(69.5, 48.0, 1.3, "night", p2=0)
r00["now"] = now; r00["last_flip"] = now - timedelta(hours=3)
nv, note = L.check_limit(2, "down", r00, {})
check("down from 0 is blocked at the range", nv is None and "outside" in note, (nv, note))

# 60-62% early-flower RH is not an emergency (dehum out, cap 65)
L.apply_stage("flower_1_4")
for rhx in (60.0, 61.0, 62.0):
    rmid = fake(76.3, rhx, 1.2, "day", p2=2)
    plan, _ = L.decide(rmid, {}, {})
    check(f"early flower RH {rhx:g} is not over-cap venting", "over cap" not in plan[2][1], plan[2])
    check(f"early flower RH {rhx:g} is under the cap", not L.rh_must_vent(rmid), (L.DOWN_RH_CAP, rhx))

# RH over cap must still vent, even from 0 and even if temp is under the floor
rvent = fake(69.0, 66.0, 0.9, "night", p2=0)
ok, why = L.why_up(rvent)
check("RH over cap allows up from 0", ok and "over cap" in why, (ok, why))
plan, _ = L.decide(rvent, {}, {})
check("RH over cap decision is up", plan[2][0] == "up" and "over cap" in plan[2][1], plan[2])
nv, note = L.check_limit(2, "up", rvent, {})
check("RH over cap up is not blocked by the temp floor", nv == 1, (nv, note))

# Later flower stays stricter: 62% is over the late-flower cap, and no_dehum must not loosen it
L.apply_stage("flower_5_7")
check("late flower cap stays strict", L.DOWN_RH_CAP == L.stages.down_rh_cap(56) == 59.0, L.DOWN_RH_CAP)
rlate = fake(74.0, 62.0, 1.0, "day", p2=0)
check("late flower RH 62 is over cap", L.rh_must_vent(rlate), L.DOWN_RH_CAP)
plan, _ = L.decide(rlate, {}, {})
check("late flower RH 62 still vents from 0", plan[2][0] == "up" and "over cap" in plan[2][1], plan[2])
# no_dehum helper itself leaves late flower alone
cl = L.stages.apply_no_dehum(L.stages.climate_for("4x4", "flower_5_7"), True)
check("no_dehum does not raise late-flower RH cap", cl["rh"] == (52, 56) and cl["rh_cap"] == L.stages.down_rh_cap(56) and not cl["no_dehum"], cl)
L.apply_stage("flower_1_4")

# hot watchdog 0 -> 8 on exhaust
rhot = fake(83.0, 50.0, 1.3, "day", p2=0, p5=0)
rhot["heater"] = {"on": False, "power": 0}
# lights on day, temp 83
st = {}
# DRYRUN would skip apply; call watchdog with can_apply False and inspect planned defaults via a dry check
# Reuse watchdog internals: hot and p2=0 should want 8
targets = {p: min(L.CONTROL[p]["max"], L.WATCH_HOT_TARGET.get(p, d)) for p, d in L.SAFE_DEFAULT.items()}
check("hot exhaust target is 8+", targets[2] >= 8, targets)
# Simulate the move list
moves=[]
for p,dflt in targets.items():
    cur=rhot["ctl"][p]["on_power"]
    if cur < dflt:
        moves.append((p,cur,dflt))
check("hot watchdog would lift p2 0->8", (2,0,8) in moves, moves)

# stale/pause lift
posts=[]
L.apply_change = lambda port, val: posts.append((port,val))
# don't persist state in tests
real_save=L.save_state
L.save_state=lambda st: None
L.DRYRUN=False
rst = fake(74.0, 52.0, 1.2, "day", p2=0, p5=0)
rst["now"]=now
lifted=L.lift_idle_if_off({}, rst, now, True, "test stale")
check("stale/pause lifts p2 0->2 and p5 0->1", lifted and (2,2) in posts and (5,1) in posts, posts)
# never touches forbidden ports
check("idle lift never writes 1,3,4,6", not any(p in L.FORBIDDEN_PORTS for p,v in posts), posts)
L.save_state=real_save
L.DRYRUN=False

# forbidden still
check("ports 1,3,4,6 still forbidden", L.FORBIDDEN_PORTS == {1,3,4,6})

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)
