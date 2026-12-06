#!/usr/bin/env python3
"""Unit tests for tentai_lock.py. No Home Assistant calls."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import tentai_lock as LK

TZ = ZoneInfo("America/New_York")
fails = 0


def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond


class FakeHA:
    def __init__(self, states=None, missing=(), fail_post=False):
        self.states = dict(states or {})
        self.missing = set(missing)
        self.posts = []
        self.fail_post = fail_post

    def get(self, path):
        eid = path.rsplit("/", 1)[-1]
        if eid in self.missing:
            raise FileNotFoundError(f"404 {eid}")
        if eid not in self.states:
            raise FileNotFoundError(f"404 {eid}")
        return {"entity_id": eid, "state": self.states[eid]}

    def post(self, path, body):
        if self.fail_post:
            raise RuntimeError("post failed")
        self.posts.append((path, dict(body)))
        eid = body.get("entity_id")
        if path.endswith("input_text/set_value"):
            self.states[eid] = body.get("value")
        elif path.endswith("input_datetime/set_datetime"):
            self.states[eid] = body.get("datetime")
        return b"[]"


def set_env(host="main-rig-windows", dry="0"):
    os.environ["TENTAI_HOST"] = host
    os.environ["TENTAI_DRYRUN"] = dry


# parse
check("parse iso with offset", LK.parse_cycle("2026-11-29T10:45:00-05:00").year == 2026)
check("parse HA datetime", LK.parse_cycle("2026-11-29 10:45:00").hour == 10)
check("parse unknown is none", LK.parse_cycle("unknown") is None)
check("parse empty is none", LK.parse_cycle("") is None)
check("format cycle", LK.format_cycle(datetime(2026, 11, 29, 10, 45, tzinfo=TZ)) == "2026-11-29 10:45:00")

# missing helpers
set_env(dry="0")
ha = FakeHA(missing={LK.HOST_ENTITY, LK.CYCLE_ENTITY})
st = LK.read_lock(ha.get)
check("missing helpers exist=false", st.helpers_exist is False)
check("missing helpers cannot take", st.can_take is False and st.allow_writes(False) is False)
ok, why = LK.claim_lock(ha.get, ha.post, dryrun=False)
check("claim refused if missing", ok is False and "missing" in why and ha.posts == [])
ok, why = LK.allow_safe(ha.get, dryrun=False)
check("safe refused if missing", ok is False and "missing" in why)

# empty lock
set_env(dry="0")
ha = FakeHA({LK.HOST_ENTITY: "", LK.CYCLE_ENTITY: "unknown"})
st = LK.read_lock(ha.get)
check("empty lock can_take", st.can_take is True and st.host is None)
ok, why = LK.claim_lock(ha.get, ha.post, dryrun=False)
check("claim empty succeeds", ok is True, why)
check("claim posted both helpers", len(ha.posts) == 2)
check("claim stored hostname", ha.states[LK.HOST_ENTITY] == "main-rig-windows")

# dryrun never posts
set_env(dry="1")
ha = FakeHA({LK.HOST_ENTITY: "", LK.CYCLE_ENTITY: "unknown"})
ok, why = LK.claim_lock(ha.get, ha.post)
check("dryrun claim refused", ok is False and "dryrun" in why and ha.posts == [])
check("dryrun allow_writes false", LK.read_lock(ha.get).allow_writes() is False)
ok, why = LK.allow_safe(ha.get)
check("dryrun skip --safe", ok is False and "dryrun" in why)
ok, why = LK.touch_lock(ha.get, ha.post)
check("dryrun never touch", ok is False and ha.posts == [])

# other host fresh
set_env(host="main-rig-windows", dry="0")
fresh = (datetime.now(TZ) - timedelta(minutes=3)).strftime("%Y-%m-%d %H:%M:%S")
ha = FakeHA({LK.HOST_ENTITY: "grow-rig", LK.CYCLE_ENTITY: fresh})
st = LK.read_lock(ha.get)
check("fresh other host is standby", st.can_take is False and st.is_holder is False)
check("fresh reason names host", "grow-rig" in st.reason)
ok, why = LK.claim_lock(ha.get, ha.post, dryrun=False)
check("cannot claim fresh other", ok is False and ha.posts == [])
ok, why = LK.allow_safe(ha.get, dryrun=False)
check("cannot --safe while other fresh", ok is False)

# other host stale (13 min)
stale = (datetime.now(TZ) - timedelta(minutes=13)).strftime("%Y-%m-%d %H:%M:%S")
ha = FakeHA({LK.HOST_ENTITY: "grow-rig", LK.CYCLE_ENTITY: stale})
st = LK.read_lock(ha.get)
check("stale other can_take", st.stale is True and st.can_take is True)
ok, why = LK.claim_lock(ha.get, ha.post, dryrun=False)
check("claim stale succeeds", ok is True, why)
check("takeover stores this host", ha.states[LK.HOST_ENTITY] == "main-rig-windows")
ok, why = LK.allow_safe(ha.get, dryrun=False)
check("--safe allowed when stale/holder", ok is True, why)

# this host already holder
fresh = (datetime.now(TZ) - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
ha = FakeHA({LK.HOST_ENTITY: "main-rig-windows", LK.CYCLE_ENTITY: fresh})
st = LK.read_lock(ha.get)
check("holder is_holder", st.is_holder is True and st.allow_writes(False) is True)
ok, why = LK.touch_lock(ha.get, ha.post, dryrun=False)
check("holder can touch", ok is True and len(ha.posts) == 2)

# touch refused for other holder
ha = FakeHA({LK.HOST_ENTITY: "grow-rig", LK.CYCLE_ENTITY: fresh})
ok, why = LK.touch_lock(ha.get, ha.post, dryrun=False)
check("non-holder cannot touch", ok is False and ha.posts == [])

# race: after post, other host is set
class RaceHA(FakeHA):
    def post(self, path, body):
        super().post(path, body)
        # someone else overwrites the host
        self.states[LK.HOST_ENTITY] = "grow-rig"
        self.states[LK.CYCLE_ENTITY] = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")

set_env(dry="0")
ha = RaceHA({LK.HOST_ENTITY: "", LK.CYCLE_ENTITY: "unknown"})
ok, why = LK.claim_lock(ha.get, ha.post, dryrun=False)
check("claim lost on re-read", ok is False and "re-read" in why)

# TENTAI_HOST override
set_env(host="custom-host", dry="0")
check("this_host honors env", LK.this_host() == "custom-host")

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
