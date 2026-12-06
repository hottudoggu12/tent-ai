#!/usr/bin/env python3
"""Tests for tent2x2_guard.decide. Does not talk to HA or change devices."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent) if ROOT.name.lower() == "windows" else str(ROOT))

# Decide is imported after we can... tent2x2_guard imports loop.token via loop.
# Tests call decide() with a fake ha_get so loop.ha_get is unused if we pass ha_get.
import tentai_lock as LK
import tent2x2_guard as G

TZ = ZoneInfo("America/New_York")
fails = 0


def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond


class Fake:
    def __init__(self, states):
        self.states = states

    def get(self, path):
        eid = path.rsplit("/", 1)[-1]
        if eid not in self.states:
            raise FileNotFoundError("404")
        return {"state": self.states[eid]}


os.environ["TENTAI_HOST"] = "main-rig-windows"
now = datetime(2026, 11, 29, 11, 0, tzinfo=TZ)
fresh_ts = (now - timedelta(minutes=3)).strftime("%Y-%m-%d %H:%M:%S")
stale_ts = (now - timedelta(minutes=13)).strftime("%Y-%m-%d %H:%M:%S")
fresh_last = now - timedelta(minutes=4)
stale_last = now - timedelta(minutes=15)

ha_other = Fake({LK.HOST_ENTITY: "grow-rig", LK.CYCLE_ENTITY: fresh_ts})
ha_stale = Fake({LK.HOST_ENTITY: "grow-rig", LK.CYCLE_ENTITY: stale_ts})
ha_us = Fake({LK.HOST_ENTITY: "main-rig-windows", LK.CYCLE_ENTITY: fresh_ts})
ha_miss = Fake({})

a, w = G.decide(now=now, ha_get=ha_other.get, last=stale_last, dryrun=False)
check("skip --safe when other host is fresh, even if local cycle is stale", a == "skip", (a, w))

a, w = G.decide(now=now, ha_get=ha_miss.get, last=stale_last, dryrun=False)
check("skip --safe when helpers missing", a == "skip" and "missing" in w, (a, w))

a, w = G.decide(now=now, ha_get=ha_us.get, last=stale_last, dryrun=True)
check("skip --safe in dryrun even if we hold the lock", a == "skip" and "dryrun" in w, (a, w))

a, w = G.decide(now=now, ha_get=ha_us.get, last=fresh_last, dryrun=False)
check("ok when we hold lock and cycle is fresh", a == "ok", (a, w))

a, w = G.decide(now=now, ha_get=ha_us.get, last=stale_last, dryrun=False)
check("run --safe when we hold lock and cycle is stale", a == "safe", (a, w))

a, w = G.decide(now=now, ha_get=ha_stale.get, last=stale_last, dryrun=False)
check("run --safe when other host is stale and local cycle is stale", a == "safe", (a, w))

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
