#!/usr/bin/env python3
"""Stage-plan I/O tests. No Home Assistant and no device writes."""
from datetime import date, datetime
from zoneinfo import ZoneInfo
import stages
import stage_io
import tent2x2 as T

TZ = ZoneInfo("America/New_York")
fails = 0

def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond

# Use a temp file so we don't clobber a live state during tests
import stage_io as S
from pathlib import Path
import tempfile, json

td = Path(tempfile.mkdtemp())
S.STATE_FILE = td / "stage_state.json"

cfg2 = T.cfg()
cfg4 = {"stage": "flower_1_4", "no_dehum": True}
now = datetime(2026, 11, 28, 20, 50, tzinfo=TZ)

st = S.bootstrap(cfg4, cfg2, now)
t4, t2 = st["tents"]["4x4"], st["tents"]["2x2"]
check("schema is v1", st["schema"] == S.SCHEMA)
check("4x4 is flower_1_4", t4["stage"] == "flower_1_4")
check("4x4 start inferred 2026-11-10", t4["started_on"] == "2026-11-10" and t4["started_on_source"] == "inferred_from_photoperiod")
check("4x4 days is 18 on Nov 28", t4["days_in_stage"] == 18, t4["days_in_stage"])
check("4x4 next is flower_5_7", t4["next_stage"] == "flower_5_7")
check("4x4 not permanent veg", t4["permanent_veg"] is False)
check("2x2 is veg", t2["stage"] == "veg" and t2["label"].startswith("Veg"))
check("2x2 is permanent veg", t2["permanent_veg"] is True)
check("2x2 never has a next stage", t2["next_stage"] is None)
check("2x2 proposal is null", t2["proposal"] is None)
check("2x2 climate stays 62-70 cap 70", t2["climate"]["rh"] == [62, 70] and t2["climate"]["rh_cap"] == 70, t2["climate"])
check("2x2 day band is 75-80", t2["climate"]["temp_day"] == [75, 80])

# No 2x2 proposal even if we fake a long stay
t2["started_on"] = "2026-01-01"
t2["days_in_stage"] = 300
st["tents"]["2x2"] = t2
S.save(st)
check("maybe_propose 2x2 is always None", S.maybe_propose("2x2", now, notify=None) is None)
st = S.load()
check("2x2 proposal still null after tick", st["tents"]["2x2"]["proposal"] is None)

# blocked stages
for bad in ("flower_1_4", "flower_5_7", "transition", "ripen", "flush", "flip"):
    err = S.blocked_2x2_stage(bad)
    check(f"2x2 blocks {bad}", err is not None)

check("2x2 allows veg", S.blocked_2x2_stage("veg") is None)
try:
    S.set_stage("2x2", "flower_1_4", cfg=cfg2, now=now)
    check("set_stage 2x2 flower raises", False)
except ValueError as e:
    check("set_stage 2x2 flower raises", "permanent" in str(e).lower() or "flower" in str(e).lower(), e)

# 4x4 proposal only after suggest_after (26 days). Day 18 should not propose.
posts = []
def fake_notify(title, message, data=None):
    posts.append((title, message, data))
prop = S.maybe_propose("4x4", now, fake_notify, cfg4)
check("no 4x4 proposal at 18 days", prop is None and posts == [], prop)

# Jump the start date so days >= 26
S.set_started_on("4x4", "2026-10-30", "user", cfg4, now)
st = S.load()
check("4x4 days now >= 26", st["tents"]["4x4"]["days_in_stage"] >= 26, st["tents"]["4x4"]["days_in_stage"])
prop = S.maybe_propose("4x4", now, fake_notify, cfg4)
check("4x4 proposes flower_5_7 when due", prop and prop["to"] == "flower_5_7" and prop["status"] == "pending", prop)
check("push mentions lights will not be changed", posts and "Lights will not" in posts[0][1], posts[0][1] if posts else None)
# reject does not change stage
S.apply_proposal("4x4", False, cfg4, now)
st = S.load()
check("rejected proposal leaves flower_1_4", st["tents"]["4x4"]["stage"] == "flower_1_4")
check("rejected stays rejected today", st["tents"]["4x4"]["proposal"]["status"] == "rejected")
# no re-ask same day
posts.clear()
prop2 = S.maybe_propose("4x4", now, fake_notify, cfg4)
check("no second 4x4 push the same day", posts == [])

# approve on a fresh pending
# reopen by changing suggested_on
st["tents"]["4x4"]["proposal"] = None
S.save(st)
# use tomorrow... actually clear rejected same-day block by wiping proposal and using a new "today" via different date
later = datetime(2026, 11, 29, 12, 0, tzinfo=TZ)
S.maybe_propose("4x4", later, None, cfg4)
obj = S.apply_proposal("4x4", True, cfg4, later)
check("approve moves 4x4 to flower_5_7", obj and obj["stage"] == "flower_5_7", obj)
check("approved start is the approve day", obj["started_on"] == "2026-11-29" and obj["started_on_source"] == "user", obj)
check("2x2 still veg after 4x4 approval", S.load()["tents"]["2x2"]["stage"] == "veg")

# sensors published, 2x2 veg, never writing ports
pubs = []
def ha_post(path, body):
    pubs.append((path, body))
S.publish_sensors(S.load(), ha_post)
ents = [p[0] for p in pubs]
check("publishes 4x4 and 2x2 stage sensors",
      "/api/states/sensor.tent_4x4_stage" in ents and "/api/states/sensor.tent_2x2_stage" in ents, ents)
check("publishes days sensors",
      "/api/states/sensor.tent_4x4_days_in_stage" in ents and "/api/states/sensor.tent_2x2_days_in_stage" in ents)
two = next(b for p,b in pubs if p.endswith("tent_2x2_stage"))
check("2x2 sensor state is veg", two["state"] == "veg" and two["attributes"].get("permanent_veg") is True, two)
check("2x2 sensor has no next/proposal", two["attributes"].get("next_stage") is None and two["attributes"].get("proposal_to") is None, two["attributes"])
check("no 4x4 port entities written", all("grow_controller" not in p and "port_" not in p for p,_ in pubs), ents)

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
