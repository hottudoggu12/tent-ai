#!/usr/bin/env python3
"""Unit tests for tentalert probe_soil (arming, hysteresis, battery, stale)."""
import os, time
from importlib.machinery import SourceFileLoader
from pathlib import Path

ta = SourceFileLoader("tentalert", os.path.expanduser("~/tentai/tentalert-src/tentalert")).load_module()

PROBES = [{
    "id": "1", "plant": "Plant A", "tent": "4x4",
    "moisture": "sensor.soil_probe_1_soil_moisture",
    "temperature": "sensor.soil_probe_1_temperature",
    "battery": "sensor.soil_probe_1_battery",
}]
CFG = {"ha": {"urls": ["http://example.invalid"], "token_file": "/dev/null",
              "soil_probes": PROBES, "soil_dry_pct": 25, "soil_recover_pct": 30,
              "soil_arm_pct": 8, "soil_arm_checks": 3, "soil_batt_lo": 20,
              "soil_batt_recover": 25, "soil_stale_sec": 7200}}


def ent(state, age_s=10, ts=None, reported_age_s=None, updated_age_s=None):
    if ts is None:
        ts = (ta.now().timestamp() - age_s)
    from datetime import datetime, timezone
    iso = datetime.fromtimestamp(ts, timezone.utc).isoformat()
    d = {"state": state, "last_updated": iso, "last_changed": iso}
    if updated_age_s is not None:
        d["last_updated"] = datetime.fromtimestamp(ta.now().timestamp() - updated_age_s, timezone.utc).isoformat()
    if reported_age_s is not None:
        d["last_reported"] = datetime.fromtimestamp(ta.now().timestamp() - reported_age_s, timezone.utc).isoformat()
    return d


def set_gets(moist, temp=72, batt=100, age_s=10):
    def fake(c, eid):
        if eid.endswith("moisture"):
            return None if moist is None else ent(moist, age_s)
        if eid.endswith("temperature"):
            return ent(temp, age_s)
        if eid.endswith("battery"):
            return None if batt is None else ent(batt, age_s)
        return None
    ta.ha_get = fake


def keys(out):
    return {k: ok for k, ok, *_ in out}


fails = 0
def check(name, cond):
    global fails
    if cond:
        print("OK ", name)
    else:
        fails += 1
        print("FAIL", name)

# 0% unplanted: no dry alert (not armed)
st = {"soil": {}}
set_gets(0.0)
out = ta.probe_soil(CFG, st)
check("unplanted 0% has no dry key", "soil1-dry" not in keys(out))
check("unplanted stays unarmed", st["soil"]["1"]["armed"] is False)
check("avail ok when fresh", keys(out)["soil1-avail"] is True)
check("battery 100 ok", keys(out)["soil1-batt"] is True)

# arm after 3 readings >= 8%
for i in range(3):
    set_gets(12.0)
    ta.probe_soil(CFG, st)
check("armed after 3 wet readings", st["soil"]["1"]["armed"] is True)

# still ok at 26%
set_gets(26.0)
out = ta.probe_soil(CFG, st)
check("26% not dry", keys(out)["soil1-dry"] is True)

# dip to 20% -> dry
set_gets(20.0)
out = ta.probe_soil(CFG, st)
check("20% is dry", keys(out)["soil1-dry"] is False)
check("short uses plant name", any("Plant A soil dry" in x[3] for x in out))
check("detail uses plant+tent", any("Plant A in the 4x4" in x[4] for x in out))

# hysteresis: 28% still dry, 30% clears
set_gets(28.0)
out = ta.probe_soil(CFG, st)
check("28% stays dry (hysteresis)", keys(out)["soil1-dry"] is False)
set_gets(30.0)
out = ta.probe_soil(CFG, st)
check("30% clears dry", keys(out)["soil1-dry"] is True)

# battery
set_gets(40.0, batt=19)
out = ta.probe_soil(CFG, st)
check("batt 19% fails", keys(out)["soil1-batt"] is False)
check("batt short has plant", any("Plant A battery 19%" in x[3] for x in out))
set_gets(40.0, batt=24)
out = ta.probe_soil(CFG, st)
check("batt 24% still low (hysteresis)", keys(out)["soil1-batt"] is False)
set_gets(40.0, batt=25)
out = ta.probe_soil(CFG, st)
check("batt 25% clears", keys(out)["soil1-batt"] is True)

# stale > 2h
set_gets(40.0, age_s=7201)
out = ta.probe_soil(CFG, st)
check("stale >2h fails avail", keys(out)["soil1-avail"] is False)
check("stale does not emit dry", "soil1-dry" not in keys(out))

# missing entity uses last_seen clock
set_gets(40.0, age_s=10)
ta.probe_soil(CFG, st)
st["soil"]["1"]["last_seen"] = time.time() - 7300
def gone(c, eid):
    return None
ta.ha_get = gone
out = ta.probe_soil(CFG, st)
check("missing after 2h fails avail", keys(out)["soil1-avail"] is False)

# no probes configured
check("empty config no checks", ta.probe_soil({"ha": {}}, {}) == [])

# single wet reading does not arm
st2 = {"soil": {}}
set_gets(50.0)
ta.probe_soil(CFG, st2)
set_gets(0.0)
out = ta.probe_soil(CFG, st2)
check("one wet reading then 0% does not arm", st2["soil"]["1"]["armed"] is False)
check("resets arm_hits on 0%", st2["soil"]["1"]["arm_hits"] == 0)


# unchanged moisture last_updated must not false-alarm if last_reported is fresh
def custom_gets(ents):
    def fake(c, eid):
        for suffix, payload in ents.items():
            if eid.endswith(suffix):
                return payload
        return None
    ta.ha_get = fake

custom_gets({
    "moisture": ent(40.0, updated_age_s=7201, reported_age_s=10),
    "temperature": ent(72, updated_age_s=7201),
    "battery": ent(100, updated_age_s=7201),
})
out = ta.probe_soil(CFG, st)
check("fresh last_reported beats stale last_updated", keys(out)["soil1-avail"] is True)

# moisture value unchanged (stale last_updated, no last_reported) but temp reported recently
custom_gets({
    "moisture": ent(40.0, updated_age_s=7201),
    "temperature": ent(72, updated_age_s=10),
    "battery": ent(100, updated_age_s=7201),
})
out = ta.probe_soil(CFG, st)
check("fresh temp last_updated keeps probe available", keys(out)["soil1-avail"] is True)

# moisture just went unavailable, battery still reporting: do not trip 30-min rule yet
custom_gets({
    "moisture": ent("unavailable", updated_age_s=60),
    "temperature": ent("unknown", updated_age_s=60),
    "battery": ent(90, updated_age_s=15),
})
out = ta.probe_soil(CFG, {"soil": {}})
check("brief moisture unavail with fresh battery stays available", keys(out)["soil1-avail"] is True)

# moisture unavailable for 30+ min is a quiet banner even if battery/temp is live
custom_gets({
    "moisture": ent("unavailable", updated_age_s=1801),
    "temperature": ent(72, updated_age_s=15),
    "battery": ent(90, updated_age_s=15),
})
out = ta.probe_soil(CFG, {"soil": {}})
check("moisture unavail 30+ min fails avail even if temp is fresh", keys(out)["soil1-avail"] is False)
sevs = {k: sev for k, ok, sev, *_ in out}
check("unavail uses banner severity", sevs.get("soil1-avail") == "banner")

# all sensors stale by last_reported and last_updated
custom_gets({
    "moisture": ent(40.0, updated_age_s=8000, reported_age_s=7300),
    "temperature": ent(72, updated_age_s=8000, reported_age_s=7300),
    "battery": ent(100, updated_age_s=8000, reported_age_s=7300),
})
out = ta.probe_soil(CFG, st)
check("all sensors stale by last_reported fails avail", keys(out)["soil1-avail"] is False)


# armed dry reading is urgent (phone), not a warn
st_u = {"soil": {"1": {"armed": True, "arm_hits": 3, "dry": False, "batt_low": False}}}
set_gets(20.0)
out = ta.probe_soil(CFG, st_u)
sevs = {k: sev for k, ok, sev, *_ in out}
oks = keys(out)
check("20% dry is not ok", oks.get("soil1-dry") is False)
check("dry uses urgent severity", sevs.get("soil1-dry") == "urgent")

raise SystemExit(fails)
