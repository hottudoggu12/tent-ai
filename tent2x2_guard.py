#!/usr/bin/env python3
"""Windows 2x2 dead-man guard. Obeys TENTAI_DRYRUN and the writer lock.

If this host is allowed to write and the 2x2 loop has not completed a cycle
in 12 minutes, run tent2x2.py --safe. Never fights a fresh primary.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
if ROOT.name.lower() == "windows":
    APP = ROOT.parent
else:
    APP = ROOT
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP / "windows"))

import tentai_lock as LK  # noqa: E402
import loop as L  # noqa: E402

TZ = ZoneInfo("America/New_York")
STALE = timedelta(minutes=12)
STATE2 = APP / "state2x2.json"
PYBIN = APP / "venv" / "Scripts" / "python.exe"
SAFE = [str(PYBIN if PYBIN.exists() else sys.executable), str(APP / "tent2x2.py"), "--safe"]


def last_cycle_time():
    import json
    if not STATE2.exists():
        return None
    try:
        st = json.loads(STATE2.read_text(encoding="utf-8"))
    except Exception:
        return None
    times = []
    for key in ("last_ai", "last_change", "last_change_h", "last_pulse_ts"):
        v = st.get(key)
        if isinstance(v, dict):
            v = v.get("ts")
        dt = LK.parse_cycle(v) if v else None
        if dt:
            times.append(dt)
    return max(times) if times else None


def decide(now=None, ha_get=None, last=None, dryrun=None):
    """Pure decision used by tests. Returns (action, reason)."""
    now = now or datetime.now(TZ)
    dry = LK.is_dryrun() if dryrun is None else dryrun
    allowed, why = LK.allow_safe(ha_get or L.ha_get, dryrun=dry, now=now)
    if not allowed:
        return "skip", why
    last = last if last is not None else last_cycle_time()
    if last is not None and (now - last) < STALE:
        return "ok", f"2x2 cycle is fresh ({last.isoformat()})"
    age = "no local cycle stamp" if last is None else f"last cycle {last.isoformat()} is older than 12 min"
    return "safe", f"{age}; {why}"


def main():
    action, why = decide()
    line = f"GUARD  {action}: {why}"
    try:
        L.live(line)
    except Exception:
        print(line, flush=True)
    try:
        import dash_cmd as _dash
        _dash.log_guard_event(action, why)
    except Exception:
        pass
    if action != "safe":
        return 0
    p = subprocess.run(SAFE, cwd=str(APP), timeout=90)
    return p.returncode


if __name__ == "__main__":
    raise SystemExit(main())
