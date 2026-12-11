#!/usr/bin/env python3
"""Simulation tests for the 2026-12-09 manual tent modes (SPRAY / RELEASE / WORK) driven through the real loop.main().
Everything is patched: HA (a copy of the live states, read once with a GET), acloud, notify, time, state/log/queue files (temp dir).
No device is written. Run: python3 test_modes.py [-v]  (prints the actions each cycle would take)."""
import copy, json, os, sys, tempfile, time as _time, types
from datetime import datetime, timedelta
from pathlib import Path
sys.path.insert(0, os.path.expanduser("~/tentai")); sys.path.insert(0, os.path.expanduser("~/tentai/tools"))
import loop as L
import dash_cmd as D
import manual_modes as MM
import stages

VERBOSE = "-v" in sys.argv
fails = 0
def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, (detail if (not cond or VERBOSE) else ""))
    fails += not cond

ET = L.TZ
P = L.P
_time.sleep = lambda *_: None
TMP = Path(tempfile.mkdtemp(prefix="modes_sim_"))
L.STATE = str(TMP / "state.json"); L.LIVE = str(TMP / "live.log"); L.DECISIONS = str(TMP / "decisions.csv")
L.DEHUM_DECISIONS = str(TMP / "decisions_dehum.csv"); L.MODE_LOG = str(TMP / "modes.log")
D.QUEUE = TMP / "dash_queue.json"; D.QUEUE_LOCK = TMP / "dash_queue.lock"; D.DIR = TMP
L.refresh_stage_state = lambda *a, **k: None
L.apply_mpc_plan = lambda r, tr, st, plan: plan
L.ask_reason = lambda ctx, dec: "sim"
L.fetch_series = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no history in sim"))
L.DRYRUN = False; L.MODE = "apply"
LIVE_CFG = json.load(open(os.path.expanduser("~/tentai/tentai_config.json")))
L.AI_CFG_FILE = str(TMP / "cfg.json"); json.dump(LIVE_CFG, open(L.AI_CFG_FILE, "w"))

# Public snapshot: the live test starts from one read-only GET of the Home Assistant states (needs the HA token).
# Here the same starting states are built synthetically, so the test runs offline with no token and no HA.
_ts0 = datetime(2026, 12, 10, 4, 40, tzinfo=L.TZ).isoformat()
def _ent(eid, state): return {"entity_id": eid, "state": str(state), "last_reported": _ts0, "last_updated": _ts0}
SNAP = {e["entity_id"]: e for e in [
    _ent(f"sensor.{P}probe_sensor_probe_temperature", 74.0), _ent(f"sensor.{P}probe_sensor_probe_humidity", 57.0),
    _ent(f"sensor.{P}probe_sensor_probe_vpd", 1.1), _ent(f"sensor.{P}co2_light_sensor_co2", 500),
    _ent(f"sensor.{P}controller_temperature", 79.0), _ent(f"sensor.{P}controller_humidity", 37.0),
    _ent(f"sensor.{P}controller_vpd", 1.4),
    _ent(f"binary_sensor.{P}port_1_state", "off"), _ent(f"sensor.{P}port_1_current_power", 0),
    _ent(f"select.{P}port_2_active_mode", "On"), _ent(f"number.{P}port_2_on_power", 2), _ent(f"sensor.{P}port_2_current_power", 2),
    _ent(f"select.{P}port_3_active_mode", "Auto"), _ent(f"select.{P}port_3_auto_settings_mode", "Target"),
    _ent(f"number.{P}port_3_target_temperature", 65), _ent(f"switch.{P}port_3_target_temperature_enabled", "on"),
    _ent(f"select.{P}port_4_active_mode", "Auto"), _ent(f"select.{P}port_4_auto_settings_mode", "Auto"),
    _ent(f"number.{P}port_4_humidity_high_trigger", 59), _ent(f"switch.{P}port_4_humidity_high_trigger_enabled", "on"),
    _ent(f"binary_sensor.{P}port_4_state", "off"), _ent(f"sensor.{P}port_4_current_power", 0),
    _ent(f"select.{P}port_5_active_mode", "On"), _ent(f"number.{P}port_5_on_power", 5), _ent(f"sensor.{P}port_5_current_power", 5),
]}

class FakeDT(datetime):
    cur = None
    @classmethod
    def now(cls, tz=None):
        return cls.cur.astimezone(tz) if tz else cls.cur.replace(tzinfo=None)
L.datetime = FakeDT

E_T = f"sensor.{P}probe_sensor_probe_temperature"; E_H = f"sensor.{P}probe_sensor_probe_humidity"; E_V = f"sensor.{P}probe_sensor_probe_vpd"
ALLOWED_SET = {f"number.{P}port_2_on_power", f"number.{P}port_5_on_power", f"number.{P}port_4_humidity_high_trigger"}

class Sim:
    def __init__(self):
        for f in ("state.json", "live.log", "decisions.csv", "decisions_dehum.csv", "modes.log", "dash_queue.json"):
            (TMP / f).unlink(missing_ok=True)
        self.S = copy.deepcopy(SNAP); self.writes = []; self.light = 10; self.light_fail = 0; self.light_calls = []
        self.S[f"select.{P}port_2_active_mode"]["state"] = "On"; self.S[f"select.{P}port_5_active_mode"]["state"] = "On"
        self.set_num(f"number.{P}port_2_on_power", 2); self.set_num(f"number.{P}port_5_on_power", 5)
        self.set_num(f"number.{P}port_4_humidity_high_trigger", 59)
        L.ha_get = self.ha_get; L.ha_post = self.ha_post; L.acloud = self.acloud
        L.LOCK = types.SimpleNamespace(read_lock=lambda g: types.SimpleNamespace(reason="sim", helpers_exist=True, allow_writes=lambda x: True),
                                       claim_lock=lambda g, p, dryrun=False: (True, "sim"), touch_lock=lambda g, p, dryrun=False: (True, "sim"))
        L.notify = lambda title, msg, data=None, urgent=False: self.writes.append(("notify", title, msg, bool(urgent or (data or {}).get("urgent"))))
        L.mode_push = lambda msg: self.writes.append(("notify", "mode", msg, False))
    def set_num(self, e, v):
        self.S[e]["state"] = str(v)
        cp = e.replace("number.", "sensor.").replace("_on_power", "_current_power")
        if cp in self.S: self.S[cp]["state"] = str(v)
    def ha_get(self, path):
        if path == "/api/states": return list(self.S.values())
        e = path.split("/api/states/", 1)[1]
        if e not in self.S: raise KeyError(e)
        return self.S[e]
    def ha_post(self, path, body=None):
        if path.endswith("/number/set_value"):
            self.writes.append(("set", body["entity_id"].replace(P, ""), body["value"])); self.set_num(body["entity_id"], body["value"])
        elif "/notify/" in path:
            self.writes.append(("notify", body.get("title"), body.get("message"), bool((body.get("data") or {}).get("importance") == "high" and (body.get("data") or {}).get("ttl") == 0)))
        else:
            self.writes.append(("post", path))
        return {}
    def acloud(self, *a, timeout=60):
        if a[0] == "get":
            return {"ok": True, "settings": {"atType": 7, "onSpead": self.light}}
        if a[0] == "set-light":
            lv = int(a[1]); fl = max(1, min(int(a[2]), 5)) if len(a) > 2 else 5
            self.light_calls.append(("set-light", lv, fl))
            if self.light_fail > 0:
                self.light_fail -= 1; return {"ok": False, "error": "sim cloud failure"}
            if not (fl <= lv <= 10): return {"ok": False, "error": f"light level {lv} outside {fl}..10"}
            before, self.light = self.light, lv
            return {"ok": True, "note": "written, readback ok", "before": before}
        return {"ok": False, "error": "sim: unexpected acloud " + str(a)}
    def queue(self, action, mode, now, exp_min=10):
        D.enqueue({"cmd": "mode_request", "tent": "4x4", "mode": mode, "action": action, "id": f"t{len(self.writes)}{action[:1]}{mode[:2]}",
                   "requested": now.isoformat(), "expires": (now + timedelta(minutes=exp_min)).isoformat(), "source": "dash"})
    def cycle(self, when, t, rh, room_rh=37.0):
        FakeDT.cur = when
        lights = when.hour >= 17 or when.hour < 5
        ts = when.isoformat()
        vpd = round(0.6108 * pow(2.718281828, 17.27 * ((t - 32) * 5 / 9) / (((t - 32) * 5 / 9) + 237.3)) * (1 - rh / 100), 2)
        for e, v in ((E_T, t), (E_H, rh), (E_V, vpd), (f"sensor.{P}controller_temperature", t + 5), (f"sensor.{P}controller_humidity", room_rh)):
            self.S[e]["state"] = str(v); self.S[e]["last_reported"] = ts; self.S[e]["last_updated"] = ts
        self.S[f"binary_sensor.{P}port_1_state"]["state"] = "on" if lights else "off"
        self.S[f"sensor.{P}port_1_current_power"]["state"] = str(self.light if lights else 0)
        self.writes.clear()
        L.main()
        st = json.load(open(L.STATE))
        return list(self.writes), st
    def p2(self): return float(self.S[f"number.{P}port_2_on_power"]["state"])
    def p5(self): return float(self.S[f"number.{P}port_5_on_power"]["state"])
    def trig(self): return float(self.S[f"number.{P}port_4_humidity_high_trigger"]["state"])

def d(day, hh, mm): return datetime(2026, 12, day, hh, mm, tzinfo=ET)
def show(tag, w, extra=""):
    if VERBOSE:
        print("   ", tag, [x for x in w if x[0] == "set"], extra)
def only_allowed(w): return all(x[1] in {e.replace(P, "") for e in ALLOWED_SET} for x in w if x[0] == "set")
def modes_log(): return (TMP / "modes.log").read_text().splitlines() if (TMP / "modes.log").exists() else []

# ------------------------------------------------------------------ pure helpers
c = MM.cfg(LIVE_CFG, "spray")
check("config: spray 150 min, release 75 min, work 30 min", MM.cfg(LIVE_CFG, "spray")["minutes"] == 150 and MM.cfg(LIVE_CFG, "release")["minutes"] == 75 and MM.cfg(LIVE_CFG, "work")["minutes"] == 30)
check("config: no date windows left in treatment_override", "spray_mode" not in LIVE_CFG["treatment_override"] and "release_mode" not in LIVE_CFG["treatment_override"])
check("spray plan: pre-position to 3", MM.spray_exhaust_plan(c, 0, 57, d(10, 4, 45))[0] == 3)
check("spray plan: RH 61 -> +1, RH 63 -> +2, capped at 6", MM.spray_exhaust_plan(c, 3, 61, d(10, 5, 0))[0] == 4 and MM.spray_exhaust_plan(c, 3, 63, d(10, 5, 0))[0] == 5 and MM.spray_exhaust_plan(c, 5, 65, d(10, 5, 0))[0] == 6 and MM.spray_exhaust_plan(c, 6, 65, d(10, 5, 0))[0] is None)
check("spray plan: step down only at RH <= 58 and 10 min apart, never under 3", MM.spray_exhaust_plan(c, 5, 57, d(10, 5, 30), d(10, 5, 25))[0] is None and MM.spray_exhaust_plan(c, 5, 57, d(10, 5, 40), d(10, 5, 25))[0] == 4 and MM.spray_exhaust_plan(c, 3, 50, d(10, 6, 0))[0] is None and MM.spray_exhaust_plan(c, 5, 59, d(10, 6, 0))[0] is None)

# ------------------------------------------------------------------ SPRAY: press at 04:45 Dec 10, inputs at 04:45 and 05:30
S = Sim()
w, st = S.cycle(d(10, 4, 40), 74.0, 57.0)
check("spray 04:40 no mode: loop takes no mode action", "manual_mode" not in st and not any("manual" in str(x) for x in w))
S.queue("start", "spray", d(10, 4, 45))
w, st = S.cycle(d(10, 4, 45), 74.0, 57.0)
show("04:45", w)
ms = st.get("manual_mode") or {}
check("spray 04:45: mode started, expires 07:15 (150 min)", ms.get("mode") == "spray" and ms.get("expires", "")[:16] == "2026-12-10T07:15", ms.get("expires"))
check("spray 04:45: exhaust pre-positioned 2 -> 3", S.p2() == 3.0, S.p2())
check("spray 04:45: dehumidifier trigger pinned 59 -> 58", S.trig() == 58.0, S.trig())
check("spray 04:45: canopy fan untouched, light untouched", S.p5() == 5.0 and not S.light_calls)
check("spray 04:45: only p2 / trigger written", only_allowed(w), w)
w, st = S.cycle(d(10, 5, 0), 73.0, 66.0)   # lights flip, wet spray, RH 66
show("05:00 RH66", w)
check("spray 05:00 RH 66 (inside the 20 min flip quiet): exhaust 3 -> 5 with no wait", S.p2() == 5.0, S.p2())
w, st = S.cycle(d(10, 5, 5), 72.0, 64.0)
check("spray 05:05 RH 64: exhaust 5 -> 6 (max)", S.p2() == 6.0, S.p2())
w, st = S.cycle(d(10, 5, 10), 71.5, 61.0)
check("spray 05:10 RH 61: exhaust holds at max 6", S.p2() == 6.0)
w, st = S.cycle(d(10, 5, 15), 71.0, 59.5)
check("spray 05:15 RH 59.5: hold (between 58 and 60)", S.p2() == 6.0)
w, st = S.cycle(d(10, 5, 30), 70.0, 57.5)
show("05:30 RH57.5", w, st.get("manual_mode", {}).get("last_down"))
check("spray 05:30 RH 57.5: steps down 6 -> 5", S.p2() == 5.0, S.p2())
w, st = S.cycle(d(10, 5, 35), 70.0, 57.0)
check("spray 05:35: no second down step inside 10 min", S.p2() == 5.0)
w, st = S.cycle(d(10, 5, 40), 70.0, 57.0)
check("spray 05:40: down 5 -> 4", S.p2() == 4.0)
for mm_ in (50, 55):
    w, st = S.cycle(d(10, 5, mm_), 70.0, 56.0)
w, st = S.cycle(d(10, 6, 5), 70.0, 56.0)
check("spray: exhaust never goes under the floor 3 while active", S.p2() == 3.0 and True, S.p2())
w, st = S.cycle(d(10, 7, 10), 70.0, 56.0)
check("spray 07:10: still active (expires 07:15)", (st.get("manual_mode") or {}).get("mode") == "spray")
w, st = S.cycle(d(10, 7, 15), 70.0, 56.0)
lg = modes_log()
check("spray 07:15: expired, auto-reverted, state cleared", "manual_mode" not in st and (st.get("manual_mode_last") or {}).get("reason") == "expired", st.get("manual_mode_last"))
check("spray log: press/start, expired and restored all logged", any(",start,spray" in x for x in lg) and any(",expired,spray" in x for x in lg) and any(",restored,spray" in x for x in lg), lg)
check("spray: lights never written", not S.light_calls)
# cancel path
S = Sim()
S.queue("start", "spray", d(10, 4, 45)); S.cycle(d(10, 4, 45), 74.0, 57.0)
S.queue("cancel", "spray", d(10, 4, 55)); w, st = S.cycle(d(10, 4, 55), 74.0, 57.0)
check("spray cancel: mode cleared at once, 'cancel' logged", "manual_mode" not in st and any(",cancel,spray" in x for x in modes_log()), modes_log())

# ------------------------------------------------------------------ RELEASE: Dec 17 05:00, 75 min
S = Sim()
S.set_num(f"number.{P}port_2_on_power", 0)
S.queue("start", "release", d(17, 5, 0))
w, st = S.cycle(d(17, 5, 0), 70.0, 58.0)
show("release 05:00", w)
ms = st.get("manual_mode") or {}
check("release 05:00: started, expires 06:15 (75 min)", ms.get("mode") == "release" and ms.get("expires", "")[:16] == "2026-12-17T06:15")
check("release 05:00: canopy 5 -> 0, exhaust off (0), trigger 58", S.p5() == 0.0 and S.p2() == 0.0 and S.trig() == 58.0, (S.p5(), S.p2(), S.trig()))
w, st = S.cycle(d(17, 5, 20), 70.0, 61.0)
check("release 05:20 RH 61: fans stay off", S.p5() == 0.0 and S.p2() == 0.0)
w, st = S.cycle(d(17, 5, 25), 70.5, 62.5)
check("release 05:25 RH 62.5: exhaust back on at the low step 1, canopy stays off", S.p2() == 1.0 and S.p5() == 0.0, (S.p2(), S.p5()))
w, st = S.cycle(d(17, 5, 30), 70.5, 61.0)
check("release 05:30 RH 61: exhaust holds at 1 (hysteresis)", S.p2() == 1.0)
w, st = S.cycle(d(17, 5, 35), 70.5, 59.5)
check("release 05:35 RH 59.5: exhaust off again", S.p2() == 0.0)
w, st = S.cycle(d(17, 6, 10), 70.0, 58.0)
check("release 06:10: canopy still off, mode active", S.p5() == 0.0 and (st.get("manual_mode") or {}).get("mode") == "release")
w, st = S.cycle(d(17, 6, 15), 70.0, 58.0)
check("release 06:15: expired, canopy fan restored to 5 in one write, state cleared", S.p5() == 5.0 and "manual_mode" not in st, (S.p5(), st.get("manual_mode")))
check("release log: start / expired / restored", all(any(f",{e},release" in x for x in modes_log()) for e in ("start", "expired", "restored")), modes_log())
S = Sim(); S.queue("start", "release", d(17, 5, 0)); S.cycle(d(17, 5, 0), 70.0, 58.0)
S.queue("cancel", "release", d(17, 5, 10)); w, st = S.cycle(d(17, 5, 10), 70.0, 58.0)
check("release cancel: canopy back to 5 immediately", S.p5() == 5.0 and "manual_mode" not in st)

# ------------------------------------------------------------------ WORK
S = Sim(); S.light = 9; S.set_num(f"number.{P}port_2_on_power", 4)
S.queue("start", "work", d(9, 20, 0))
w, st = S.cycle(d(9, 20, 0), 76.0, 52.0)
show("work 20:00", w, (S.light, S.light_calls))
ms = st.get("manual_mode") or {}
check("work 20:00 (lights on): started, expires 20:30", ms.get("mode") == "work" and ms.get("expires", "")[:16] == "2026-12-09T20:30")
check("work: light 9 -> 3 via set-light with the lower floor, exhaust 4 -> 0", S.light == 3 and S.light_calls[-1] == ("set-light", 3, 2) and S.p2() == 0.0, (S.light, S.light_calls, S.p2()))
check("work: saved prior light 9 and exhaust 4", (ms.get("saved") or {}).get("light_level") == 9 and (ms.get("saved") or {}).get("p2") == 4)
w, st = S.cycle(d(9, 20, 10), 77.0, 55.0)
check("work 20:10: stays dimmed, exhaust stays off, no mite dimming write", S.light == 3 and S.p2() == 0.0)
w, st = S.cycle(d(9, 20, 15), 77.0, 62.0)
check("work 20:15 RH 62: exhaust comes back (safety), logged", S.p2() == 4.0 and (st.get("manual_mode") or {}).get("tripped") and any(",safety,work" in x for x in modes_log()), (S.p2(), modes_log()))
w, st = S.cycle(d(9, 20, 20), 77.0, 58.0)
check("work 20:20: exhaust stays on after safety (sticky)", S.p2() == 4.0)
w, st = S.cycle(d(9, 20, 30), 77.0, 58.0)
check("work 20:30: expired, light restored 3 -> 9, exhaust back to its prior level 4", S.light == 9 and S.p2() == 4.0 and "manual_mode" not in st, (S.light, S.p2()))
check("work log: start / light / expired / restored", all(any(f",{e},work" in x for x in modes_log()) for e in ("start", "expired", "restored")), modes_log())
# heat trip
S = Sim(); S.queue("start", "work", d(9, 20, 0)); S.cycle(d(9, 20, 0), 76.0, 52.0)
w, st = S.cycle(d(9, 20, 5), 82.6, 50.0)
check("work: T 82.6F (> 82) brings the exhaust back on", S.p2() >= 3.0, S.p2())
# cancel
S = Sim(); S.queue("start", "work", d(9, 20, 0)); S.cycle(d(9, 20, 0), 76.0, 52.0)
S.queue("cancel", "work", d(9, 20, 8)); w, st = S.cycle(d(9, 20, 8), 76.0, 52.0)
check("work cancel: light back to 10 and exhaust back to 2 at once", S.light == 10 and S.p2() == 2.0 and "manual_mode" not in st, (S.light, S.p2()))
# spans lights off: start 04:50, expire 05:20
S = Sim(); S.queue("start", "work", d(10, 4, 50)); S.cycle(d(10, 4, 50), 76.0, 52.0)
w, st = S.cycle(d(10, 5, 5), 70.0, 56.0)
check("work across the 05:00 lights-off: still dimmed, nothing turned on", S.light == 3 and all(c_[0] == "set-light" for c_ in S.light_calls))
S.light_calls.clear()
w, st = S.cycle(d(10, 5, 20), 69.0, 56.0)
check("work expires in the dark: level restored to 10 (Schedule level only, no on/off write), state cleared", S.light == 10 and "manual_mode" not in st and S.light_calls == [("set-light", 10, 2)], (S.light, S.light_calls))
# work started in the dark
S = Sim(); S.queue("start", "work", d(10, 9, 0)); w, st = S.cycle(d(10, 9, 0), 68.0, 57.0)
w, st = S.cycle(d(10, 9, 30), 68.0, 57.0)
check("work in the dark: starts and restores, only Schedule level writes", S.light == 10 and "manual_mode" not in st and all(c_[0] == "set-light" for c_ in S.light_calls))
# restore failure retried, never cleared until verified
S = Sim(); S.queue("start", "work", d(9, 20, 0)); S.cycle(d(9, 20, 0), 76.0, 52.0)
S.light_fail = 2
w, st = S.cycle(d(9, 20, 30), 76.0, 52.0)
check("work: failed restore keeps the mode in 'restoring' (not cleared)", (st.get("manual_mode") or {}).get("phase") == "restoring" and S.light == 3, st.get("manual_mode"))
w, st = S.cycle(d(9, 20, 35), 76.0, 52.0)
check("work: second failed restore still retrying", (st.get("manual_mode") or {}).get("phase") == "restoring" and S.light == 3)
w, st = S.cycle(d(9, 20, 40), 76.0, 52.0)
check("work: restore succeeds on the next cycle, light back at 10, state cleared", S.light == 10 and "manual_mode" not in st, (S.light, st.get("manual_mode")))
# start failure rolls back
S = Sim(); S.light_fail = 1; S.queue("start", "work", d(9, 20, 0)); w, st = S.cycle(d(9, 20, 0), 76.0, 52.0)
check("work: light write fails at start -> mode not started, light untouched, exhaust not forced to 0", S.p2() > 0 and S.light == 10 and "manual_mode" not in st, (st.get("manual_mode"), (st.get("manual_mode_msg") or {}).get("text")))
check("work: loop reports why", "not started" in ((st.get("manual_mode_msg") or {}).get("text") or ""), st.get("manual_mode_msg"))

# ------------------------------------------------------------------ mutual exclusion + persistence + stale
S = Sim(); S.queue("start", "spray", d(10, 4, 45)); S.cycle(d(10, 4, 45), 74.0, 57.0)
S.queue("start", "work", d(10, 4, 50)); w, st = S.cycle(d(10, 4, 50), 74.0, 57.0)
check("exclusive: work refused while spray is on, spray continues, light untouched", (st.get("manual_mode") or {}).get("mode") == "spray" and "refused" in ((st.get("manual_mode_msg") or {}).get("text") or "") and not S.light_calls, st.get("manual_mode_msg"))
S.queue("start", "release", d(10, 4, 52)); w, st = S.cycle(d(10, 4, 52), 74.0, 57.0)
check("exclusive: release refused too", (st.get("manual_mode") or {}).get("mode") == "spray")
exp = (st.get("manual_mode") or {}).get("expires")
import importlib; importlib.reload(MM)   # a restart: nothing in memory matters, the expiry is in state.json
w, st = S.cycle(d(10, 5, 0), 73.0, 66.0)
check("persistence: after a 'restart' the same expiry and mode continue to control", (st.get("manual_mode") or {}).get("expires") == exp and S.p2() >= 5.0, (exp, S.p2()))
# expired queue request is dropped
S = Sim(); S.queue("start", "spray", d(10, 4, 0), exp_min=5); w, st = S.cycle(d(10, 4, 45), 74.0, 57.0)
check("stale button press (older than 10 min) is ignored", "manual_mode" not in st)
# mite dimming suspended during work
S = Sim(); S.queue("start", "work", d(9, 20, 0)); S.cycle(d(9, 20, 0), 79.5, 45.0)
w, st = S.cycle(d(9, 20, 10), 79.5, 45.0)
check("work: mite dimming does not fight work mode (light stays 3, no extra writes)", S.light == 3 and len([c_ for c_ in S.light_calls]) == 1, S.light_calls)
# probe stale: expiry still restores
S = Sim(); S.queue("start", "work", d(9, 20, 0)); S.cycle(d(9, 20, 0), 76.0, 52.0)
FakeDT.cur = d(9, 20, 40)
for e in (E_T, E_H, E_V): S.S[e]["last_reported"] = d(9, 19, 0).isoformat(); S.S[e]["last_updated"] = d(9, 19, 0).isoformat()
S.writes.clear(); L.main(); st = json.load(open(L.STATE))
check("stale probe: work mode still expires and restores the light", S.light == 10 and "manual_mode" not in st, (S.light, st.get("manual_mode")))

# ------------------------------------------------------------------ dash side
D.QUEUE = TMP / "dq2.json"
kicked = []
D._kick_loop = lambda rid, tries=9: kicked.append(rid)
res = D.request_mode("spray", "start")
check("dash request_mode queues one request and kicks the loop", res["ok"] and len(kicked) == 1 and any(i.get("cmd") == "mode_request" for i in D.peek_queue()))
check("take_due (fan commands) leaves mode requests alone", D.take_due("4x4") == [] and any(i.get("cmd") == "mode_request" for i in D.peek_queue()))
check("take_mode_requests returns it once", len(D.take_mode_requests()) == 1 and not D.take_mode_requests())
res = D.request_mode("bogus", "start")
check("dash rejects unknown mode", not res["ok"])
print("\nsim temp dir:", TMP)
print("FAILS:", fails)
sys.exit(1 if fails else 0)
