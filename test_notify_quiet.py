#!/usr/bin/env python3
"""Unit tests for silent-banner vs buzzing Home Assistant notify routing.

Mocks loop.ha_post so this never contacts Home Assistant or changes devices.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / "tentai"))
import loop as L

posts = []


def fake_ha_post(path, body):
    posts.append((path, body))
    return b""


def last():
    assert posts, "no notify posted"
    return posts[-1]


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  {detail}" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


L.ha_post = fake_ha_post

posts.clear()
L.notify("Tent AI adjusted", "humidifier pulse 45s")
path, body = last()
d = body["data"]
check("routine goes to notify.mobile_app_phone", path.endswith("/notify/mobile_app_phone"))
check("routine uses tent_ai_quiet", d.get("channel") == "tent_ai_quiet")
check("routine importance low", d.get("importance") == "low")
check("routine priority low", d.get("priority") == "low")
check("routine has no ttl 0", "ttl" not in d)

posts.clear()
L.notify("Tent AI URGENT", "temp high", {"tag": "tentai_alert"}, urgent=True)
d = last()[1]["data"]
check("urgent=True uses tent_ai_urgent", d.get("channel") == "tent_ai_urgent")
check("urgent importance high", d.get("importance") == "high")
check("urgent priority high", d.get("priority") == "high")
check("urgent ttl 0", d.get("ttl") == 0)
check("urgent keeps tag", d.get("tag") == "tentai_alert")

posts.clear()
# Legacy high+ttl payload (old watchdog calls) still buzzes even without urgent=
L.notify("Tent 2x2 URGENT", "hot", {"tag": "tent2x2_alert", "importance": "high", "priority": "high", "ttl": 0})
d = last()[1]["data"]
check("legacy high+ttl treated as urgent", d.get("channel") == "tent_ai_urgent" and d.get("importance") == "high")

posts.clear()
# Caller importance high without ttl/priority must not steal the quiet channel
L.notify("Tent 2x2 AI", "stale hold", {"tag": "tent2x2_alert", "importance": "high"})
d = last()[1]["data"]
check("importance high alone stays quiet", d.get("channel") == "tent_ai_quiet" and d.get("importance") == "low")
check("actions/tag survive quiet remap", d.get("tag") == "tent2x2_alert")

posts.clear()
L.notify("x", "y", {"tag": "t", "channel": "tent_ai", "importance": "high", "urgent": True})
d = last()[1]["data"]
check("data.urgent=True works", d.get("channel") == "tent_ai_urgent")
check("caller cannot force old tent_ai channel", d.get("channel") != "tent_ai")

print("all notify quiet/urgent tests passed")
