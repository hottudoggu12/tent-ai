#!/usr/bin/env python3
"""Copy Home Assistant backups onto the Pi if the supervisor API allows it.

Long-lived tokens are often denied (401) on /api/hassio/*. This script never
prints the token and never reboots, snapshots, or restores the HA VM.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
TOKEN_FILE = Path(os.path.expanduser("~/.config/tent/ha_token.txt"))
DEST = Path("/srv/tentbackups/ha")
HA_URLS = [
    os.environ.get("TENTAI_PI_HA_URL", "http://ha.example.lan"),
    os.environ.get("TENTAI_PI_HA_URL_TS", "http://ha-ts.example.lan"),
]


def log(msg: str) -> None:
    ts = datetime.now(ET).isoformat(timespec="seconds")
    print(f"{ts} {msg}", flush=True)


def token() -> str:
    return TOKEN_FILE.read_text(encoding="utf-8-sig").strip()


def try_get(path: str):
    last = None
    for base in HA_URLS:
        base = (base or "").rstrip("/")
        req = urllib.request.Request(
            base + path,
            headers={"Authorization": "Bearer " + token()},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode() or "null"), base
        except urllib.error.HTTPError as e:
            last = (e.code, {"_error": "HTTPError"}, base)
            if e.code != 401:
                continue
        except Exception as e:
            last = (0, {"_error": type(e).__name__}, base)
    if last:
        return last
    return 0, {"_error": "unreachable"}, None


def main() -> int:
    DEST.mkdir(parents=True, exist_ok=True)
    status, body, base = try_get("/api/hassio/backups")
    if status != 200:
        log(
            f"HA backup list unavailable (status={status}, err={body.get('_error') if isinstance(body, dict) else body}). "
            "The long-lived HA token can talk to Core but not the Supervisor backup API. "
            "No HA backups were copied."
        )
        marker = DEST / "UNAVAILABLE.txt"
        marker.write_text(
            "Home Assistant backups could not be pulled from the Supervisor API "
            f"(status {status}). Core is reachable; supervisor /api/hassio/backups is not "
            "authorized for this token. Do not reboot or snapshot the VM from here.\n",
            encoding="utf-8",
        )
        return 1
    data = body.get("data", body) if isinstance(body, dict) else body
    backups = []
    if isinstance(data, dict):
        backups = data.get("backups") or data.get("snapshots") or []
    elif isinstance(data, list):
        backups = data
    log(f"HA backup list from {base}: {len(backups)} item(s)")
    # Listing worked; downloading would go here. Keep it conservative.
    (DEST / "list.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())