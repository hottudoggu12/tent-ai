#!/usr/bin/env python3
"""Unit tests for watering_log. No HA, no port writes."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.expanduser("~/tentai/tools"))
sys.path.insert(0, os.path.expanduser("~/tentai"))
import watering_log as W

fails = 0

def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond

td = Path(tempfile.mkdtemp(prefix="tent_water_test_"))
log = td / "watering_log.csv"

check("parse 500ml", W.parse_volume("500ml") == 500)
check("parse 2L", W.parse_volume("2L") == 2000)
check("parse 1.5 l", W.parse_volume("1.5 l") == 1500)
check("parse bare 250 as ml", W.parse_volume("250") == 250)
try:
    W.parse_volume("0")
    check("reject 0", False)
except ValueError:
    check("reject 0", True)

r = W.add_entry(tent="4x4", volume="2L", kind="water", when="2026-11-30T16:00",
                notes="first test", source="test", log_path=log)
check("logged 4x4 2L", r["tent"] == "4x4" and r["volume_ml"] == 2000 and r["kind"] == "water", r)
check("et timestamp", "2026-11-30T16:00:00" in r["ts_local_et"], r["ts_local_et"])
r2 = W.add_entry(tent="2x2", volume="500ml", kind="feed", when="2026-11-30T16:05",
                 nutrients="Jack's 3-2-1", dose="3.2 g/gal", ph_in="6.2", ec_ppm_in="1200",
                 runoff_ml="80ml", runoff_ph="6.4", notes="week 3", source="test", log_path=log)
check("logged feed with nutrients", r2["kind"] == "feed" and r2["nutrients"].startswith("Jack") and r2["ph_in"] == 6.2, r2)
rows = W.list_entries(10, log_path=log)
check("two rows on disk", len(rows) == 2, len(rows))
check("list filters tent", len(W.list_entries(10, tent="4x4", log_path=log)) == 1)

p = W.parse_chat("water 4x4 2L")
check("chat water 4x4 2L", p and p["ok"] and p["tent"] == "4x4" and W.parse_volume(p["volume"]) == 2000, p)
p = W.parse_chat("feed 2x2 500ml nutrients Jack's 3-2-1 pH 6.2 EC 1200 notes week 3")
check("chat feed with fields", p and p["ok"] and p["kind"] == "feed" and p["ph_in"] == "6.2" and "Jack" in p["nutrients"], p)
p = W.parse_chat("water 4x4")
check("chat missing volume", p and not p["ok"] and "volume" in (p.get("error") or "").lower(), p)
p = W.parse_chat("last watering")
check("chat list", p and p["name"] == "water_list", p)
check("chat ignores status", W.parse_chat("status 4x4") is None)
check("fmt 2000ml as 2 L", W.fmt_volume(2000) == "2 L", W.fmt_volume(2000))
check("did not write live log", log.resolve() != W.LOG.resolve())

print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
