#!/usr/bin/env python3
"""Notify Owner's phone via Home Assistant. Never prints or logs the token.

Routine notices use channel tent_ai_quiet (Android importance low: banner,
no sound or vibration). Urgent notices use tent_ai_urgent and may buzz.
New channel names are required because an older high-importance channel
would not be downgraded by Android.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

HA_URLS = [
    os.environ.get("TENTAI_PI_HA_URL", "http://ha.example.lan"),
    os.environ.get("TENTAI_PI_HA_URL_TS", "http://ha-ts.example.lan"),
]
TOKEN_FILE = os.path.expanduser("~/.config/tent/ha_token.txt")
NOTIFY = "mobile_app_phone"
NOTIFY_QUIET = {"channel": "tent_ai_quiet", "importance": "low", "priority": "low"}
NOTIFY_URGENT = {"channel": "tent_ai_urgent", "importance": "high", "priority": "high", "ttl": 0}
_OVERRIDE = ("channel", "importance", "priority", "ttl")


def _token() -> str:
    return open(TOKEN_FILE, encoding="utf-8-sig").read().strip()


def notify(title: str, message: str, data: dict | None = None, urgent: bool = False) -> str:
    incoming = dict(data or {})
    if incoming.pop("urgent", False):
        urgent = True
    if (
        not urgent
        and str(incoming.get("priority", "")).lower() == "high"
        and incoming.get("ttl") == 0
    ):
        urgent = True
    for k in _OVERRIDE:
        incoming.pop(k, None)
    payload = dict(NOTIFY_URGENT if urgent else NOTIFY_QUIET)
    payload.update(incoming)
    body = {"title": title, "message": message, "data": payload}
    payload_bytes = json.dumps(body).encode()
    headers = {
        "Authorization": "Bearer " + _token(),
        "Content-Type": "application/json",
    }
    last = None
    seen = set()
    for base in HA_URLS:
        base = (base or "").rstrip("/")
        if not base or base in seen:
            continue
        seen.add(base)
        req = urllib.request.Request(
            f"{base}/api/services/notify/{NOTIFY}",
            data=payload_bytes,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return f"{base} {r.status}"
        except Exception as e:
            last = e
    name = type(last).__name__ if last else "Error"
    raise SystemExit(f"notify failed: {name}")


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--urgent"]
    urgent = "--urgent" in sys.argv[1:] or (args[-1].lower() == "urgent" if args else False)
    if args and args[-1].lower() in ("urgent", "quiet"):
        urgent = args[-1].lower() == "urgent"
        args = args[:-1]
    title = args[0] if len(args) > 0 else "TentaiPi"
    message = args[1] if len(args) > 1 else "test"
    tag = args[2] if len(args) > 2 else "tentai-pi_watchdog"
    print(notify(title, message, {"tag": tag}, urgent=urgent))


if __name__ == "__main__":
    main()
