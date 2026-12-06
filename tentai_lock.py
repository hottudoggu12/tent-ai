#!/usr/bin/env python3
"""Single-writer lock for Tent AI, using two Home Assistant helpers.

Helpers (create later; this module never creates them):
  input_text.tentai_active_host
  input_datetime.tentai_last_cycle

Rules:
  - TENTAI_DRYRUN=1 never claims or touches the lock and is never a writer.
  - A host may write only if it already holds the lock, or the lock is empty /
    stale (last cycle older than 12 minutes).
  - After a claim, re-read; if another host won the race, back off.
  - If the helpers are missing, no host may write or run --safe (do not fight
    an unknown primary).
  - Never prints the HA token. Never writes 4x4 ports 1, 3, 4, or 6.
"""
from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/New_York")
HOST_ENTITY = "input_text.tentai_active_host"
CYCLE_ENTITY = "input_datetime.tentai_last_cycle"
STALE_SEC = 12 * 60
UNKNOWN = {"", "unknown", "unavailable", "none", "null"}


def this_host() -> str:
    return os.environ.get("TENTAI_HOST") or socket.gethostname()


def is_dryrun() -> bool:
    return os.environ.get("TENTAI_DRYRUN", "0") == "1"


def _norm_host(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    if s.lower() in UNKNOWN:
        return None
    return s


def parse_cycle(value: Optional[str]) -> Optional[datetime]:
    if value is None:
        return None
    s = str(value).strip()
    if s.lower() in UNKNOWN:
        return None
    s = s.replace("Z", "+00:00")
    # HA input_datetime often uses "YYYY-MM-DD HH:MM:SS"
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S%z"):
        try:
            if fmt is None:
                dt = datetime.fromisoformat(s)
            else:
                dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=TZ)
            return dt
        except ValueError:
            continue
    return None


def format_cycle(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class LockStatus:
    host: Optional[str]
    last_cycle: Optional[datetime]
    helpers_exist: bool
    stale: bool
    is_holder: bool
    can_take: bool
    reason: str

    def allow_writes(self, dryrun: Optional[bool] = None) -> bool:
        if is_dryrun() if dryrun is None else dryrun:
            return False
        return self.can_take or self.is_holder


def read_lock(ha_get: Callable, now: Optional[datetime] = None) -> LockStatus:
    """Read the two helpers. ha_get(path) should return a state dict or raise."""
    now = now or datetime.now(TZ)
    missing = []
    host_raw = cycle_raw = None
    for path, label in (
        (f"/api/states/{HOST_ENTITY}", "host"),
        (f"/api/states/{CYCLE_ENTITY}", "cycle"),
    ):
        try:
            st = ha_get(path)
            if label == "host":
                host_raw = (st or {}).get("state")
            else:
                cycle_raw = (st or {}).get("state")
        except Exception as e:
            # HTTP 404 and connection errors both mean we cannot safely write
            missing.append(f"{label}:{type(e).__name__}")
    if missing:
        return LockStatus(None, None, False, True, False, False,
                          "helpers missing or unreadable (" + ", ".join(missing) + ")")
    host = _norm_host(host_raw)
    last = parse_cycle(cycle_raw)
    stale = last is None or (now - last) > timedelta(seconds=STALE_SEC)
    me = this_host()
    is_holder = host is not None and host.lower() == me.lower() and not stale
    # Holder with a fresh timestamp keeps the lock. Empty or stale can be taken.
    can_take = host is None or stale or (host.lower() == me.lower())
    if is_holder:
        reason = f"this host holds the lock (last cycle {last.isoformat() if last else 'none'})"
    elif host is None:
        reason = "lock is empty"
        can_take = True
    elif stale:
        reason = f"lock stale (held by {host}, last cycle {last.isoformat() if last else 'none'})"
        can_take = True
    else:
        reason = f"standby: {host} is active (last cycle {last.isoformat()})"
        can_take = False
    return LockStatus(host, last, True, stale, is_holder, can_take, reason)


def _set_helpers(ha_post: Callable, host: str, when: datetime) -> None:
    ha_post("/api/services/input_text/set_value",
            {"entity_id": HOST_ENTITY, "value": host})
    ha_post("/api/services/input_datetime/set_datetime",
            {"entity_id": CYCLE_ENTITY, "datetime": format_cycle(when)})


def claim_lock(ha_get: Callable, ha_post: Callable, dryrun: Optional[bool] = None) -> tuple[bool, str]:
    """Try to become the active writer. Never posts when dry-run is on."""
    dry = is_dryrun() if dryrun is None else dryrun
    if dry:
        return False, "dryrun: never claim the lock"
    st = read_lock(ha_get)
    if not st.helpers_exist:
        return False, st.reason
    me = this_host()
    if st.is_holder:
        return True, st.reason
    if not st.can_take:
        return False, st.reason
    when = datetime.now(TZ)
    _set_helpers(ha_post, me, when)
    again = read_lock(ha_get)
    if again.is_holder or (again.host and again.host.lower() == me.lower()):
        return True, f"claimed lock (was: {st.reason})"
    return False, f"claim lost on re-read: {again.reason}"


def touch_lock(ha_get: Callable, ha_post: Callable, dryrun: Optional[bool] = None) -> tuple[bool, str]:
    """Update last_cycle after a successful apply cycle, only if we hold the lock."""
    dry = is_dryrun() if dryrun is None else dryrun
    if dry:
        return False, "dryrun: never touch the lock"
    st = read_lock(ha_get)
    if not st.helpers_exist:
        return False, st.reason
    me = this_host()
    if not (st.host and st.host.lower() == me.lower()):
        return False, f"not the holder; skip touch ({st.reason})"
    when = datetime.now(TZ)
    _set_helpers(ha_post, me, when)
    return True, f"touched last_cycle at {format_cycle(when)}"


def allow_safe(ha_get: Callable, dryrun: Optional[bool] = None, now: Optional[datetime] = None) -> tuple[bool, str]:
    """Whether this host may run tent2x2.py --safe."""
    dry = is_dryrun() if dryrun is None else dryrun
    if dry:
        return False, "dryrun: skip --safe (no device writes)"
    st = read_lock(ha_get, now=now)
    if not st.helpers_exist:
        return False, "helpers missing: skip --safe so we do not fight an unknown primary"
    if st.is_holder or st.can_take:
        return True, st.reason
    return False, st.reason
