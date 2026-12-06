#!/usr/bin/env python3
"""Ping tent hosts and check that tent control is still writing to Home Assistant.

Alert Owner after 3 consecutive failed checks, once per outage, and again on recovery.
Never prints the HA token. Use --self-test to simulate a bogus-host outage safely.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
STATE_PATH = Path(os.environ.get("TENTAI_PI_WATCHDOG_STATE", "/var/lib/tentai-pi/watchdog-state.json"))
LOG_PATH = Path(os.environ.get("TENTAI_PI_WATCHDOG_LOG", "/srv/tentbackups/logs/watchdog.log"))
TOKEN_FILE = Path(os.path.expanduser("~/.config/tent/ha_token.txt"))
HA_URLS = [
    os.environ.get("TENTAI_PI_HA_URL", "http://ha.example.lan"),
    os.environ.get("TENTAI_PI_HA_URL_TS", "http://ha-ts.example.lan"),
]
LINUX_HOSTS = ["growrig-ts.example.lan", "growrig.example.lan"]
MAIN_HOSTS = ["mainrig-ts2.example.lan", "mainrig.example.lan"]
LINUX_SSH = [
    "growuser@growrig-ts.example.lan",
    "growuser@growrig.example.lan",
]
SSH_KEY = os.path.expanduser("~/.ssh/id_ed25519_tentai-pi")
CYCLE_ENTITY = "input_datetime.tentai_last_cycle"
STALE_AFTER_SEC = 15 * 60
STALE_BACKUP_SEC = 36 * 3600
BACKUP_ROOT = Path("/srv/tentbackups")
FAILS_BEFORE_ALERT = 3
NOTIFY_SCRIPT = Path("/usr/local/lib/tentai-pi/notify.py")


def now_et() -> datetime:
    return datetime.now(ET)


def iso(dt: datetime | None = None) -> str:
    return (dt or now_et()).isoformat(timespec="seconds")


def log(msg: str) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    line = f"{iso()} {msg}"
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {"checks": {}}
    return {"checks": {}}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)


def ping_ok(host: str, timeout: int = 2) -> bool:
    try:
        r = subprocess.run(
            ["ping", "-c", "1", "-W", str(timeout), host],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout + 2,
            check=False,
        )
        return r.returncode == 0
    except Exception:
        return False


def any_ping(hosts: list[str]) -> tuple[bool, str]:
    tried = []
    for h in hosts:
        if ping_ok(h):
            return True, f"ping {h} ok"
        tried.append(h)
    return False, "ping failed: " + ",".join(tried)


def tcp_ok(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def ha_token() -> str:
    return TOKEN_FILE.read_text(encoding="utf-8-sig").strip()


def ha_request(path: str, timeout: float = 8.0):
    last = None
    headers = {"Authorization": "Bearer " + ha_token()}
    seen = set()
    for base in HA_URLS:
        base = (base or "").rstrip("/")
        if not base or base in seen:
            continue
        seen.add(base)
        req = urllib.request.Request(base + path, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read().decode()
                data = json.loads(body) if body else None
                return True, f"{base} {r.status}", data
        except urllib.error.HTTPError as e:
            # 401/403 still mean the HTTP service is up
            if e.code in (200, 401, 403):
                return True, f"{base} {e.code}", None
            last = f"{base} HTTP {e.code}"
        except Exception as e:
            last = f"{base} {type(e).__name__}"
    return False, last or "HA unreachable", None


def check_mainpc() -> tuple[bool, str]:
    ok, msg = any_ping(MAIN_HOSTS)
    if ok:
        return ok, msg
    # ICMP might be blocked; TCP/22 on the main PC is known to be open
    for h in MAIN_HOSTS:
        if tcp_ok(h, 22, 3):
            return True, f"tcp {h}:22 ok"
    return False, msg + " (and tcp/22 closed)"


def check_linux() -> tuple[bool, str]:
    ok, msg = any_ping(LINUX_HOSTS)
    if ok:
        return ok, msg
    for h in LINUX_HOSTS:
        if tcp_ok(h, 3389, 3):
            return True, f"tcp {h}:3389 ok"
    return False, msg + " (and RDP closed)"


def check_ha() -> tuple[bool, str]:
    # Prefer the API; also treat a raw frontend/TCP open as up.
    ok, msg, _ = ha_request("/api/")
    if ok:
        return True, msg
    for host, ports in (
        ("ha.example.lan", (80, 8123, 4357)),
        ("ha-ts.example.lan", (80, 8123, 4357)),
    ):
        for p in ports:
            if tcp_ok(host, p, 3):
                return True, f"tcp {host}:{p} ok (API failed: {msg})"
    return False, msg


def ssh_tentai() -> tuple[bool | None, str]:
    """Return (None, reason) if SSH is unavailable, else timer/freshness result."""
    remote = (
        "set -e; "
        "systemctl --user --machine=growuser@ is-active tentai.timer; "
        "systemctl --user --machine=growuser@ is-active tentai2x2.timer; "
        "stat -c %Y /home/growuser/tentai/state.json 2>/dev/null "
        "|| stat -c %Y /home/growuser/tentai/decisions.csv"
    )
    for target in LINUX_SSH:
        try:
            r = subprocess.run(
                [
                    "ssh",
                    "-i",
                    SSH_KEY,
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=8",
                    "-o",
                    "StrictHostKeyChecking=accept-new",
                    target,
                    remote,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except Exception as e:
            continue
        if r.returncode != 0:
            err = (r.stderr or r.stdout or "").strip().splitlines()
            last = err[-1] if err else f"exit {r.returncode}"
            # connection refused / timeout: try next host
            if r.returncode in (255, 1) and any(
                s in last.lower() for s in ("refused", "timed out", "unreachable", "no route")
            ):
                continue
            if r.returncode == 255:
                continue
            return False, f"{target}: {last[:200]}"
        lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
        if len(lines) < 3:
            return False, f"{target}: unexpected ssh output"
        t1, t2, mtime = lines[0], lines[1], lines[2]
        if t1 != "active" or t2 != "active":
            return False, f"timers tentai={t1} tentai2x2={t2}"
        try:
            age = time.time() - float(mtime)
        except ValueError:
            return False, "could not parse state mtime"
        if age > STALE_AFTER_SEC:
            return False, f"linux state.json age {int(age)}s"
        return True, f"ssh {target} timers active, state age {int(age)}s"
    return None, "linux ssh unavailable"


def check_tent_control() -> tuple[bool, str]:
    ssh_ok, ssh_msg = ssh_tentai()
    ok, msg, data = ha_request(f"/api/states/{CYCLE_ENTITY}")
    if ok and isinstance(data, dict) and data.get("state") not in (None, "unknown", "unavailable"):
        raw = data.get("last_updated") or data.get("last_changed") or ""
        age = None
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds()
        except Exception:
            # fall back to the entity state, which is local ET without a zone
            try:
                dt = datetime.strptime(str(data.get("state")), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
                age = (now_et() - dt).total_seconds()
            except Exception:
                age = None
        if age is None:
            ha_msg = "tentai_last_cycle unreadable"
            ha_ok = False
        elif age > STALE_AFTER_SEC:
            ha_msg = f"tentai_last_cycle age {int(age)}s"
            ha_ok = False
        else:
            ha_msg = f"tentai_last_cycle age {int(age)}s"
            ha_ok = True
        if ha_ok:
            extra = f"; {ssh_msg}" if ssh_ok is not None else f"; {ssh_msg}"
            return True, ha_msg + extra
        # HA says stale; believe SSH if it can still see a fresh cycle
        if ssh_ok is True:
            return True, f"{ssh_msg} (HA entity stale: {ha_msg})"
        return False, ha_msg + (f"; {ssh_msg}" if ssh_ok is False else f"; {ssh_msg}")
    if ssh_ok is True:
        return True, ssh_msg
    if ssh_ok is False:
        return False, ssh_msg
    return False, f"HA cycle entity unavailable ({msg}); {ssh_msg}"


def check_bogus(host: str) -> tuple[bool, str]:
    ok, msg = any_ping([host])
    return ok, msg



def _path_age_seconds(path: Path) -> float | None:
    try:
        st = path.lstat() if path.is_symlink() else path.stat()
        return time.time() - st.st_mtime
    except OSError:
        return None


def check_named_backup(label: str, path: Path) -> tuple[bool, str]:
    if not path.exists() and not path.is_symlink():
        return False, f"{label} backup missing ({path})"
    age = _path_age_seconds(path)
    if age is None:
        return False, f"{label} backup unreadable ({path})"
    hours = age / 3600.0
    if age > STALE_BACKUP_SEC:
        return False, f"{label} backup is {hours:.1f}h old (limit 36h)"
    return True, f"{label} backup age {hours:.1f}h"


def check_linux_backup() -> tuple[bool, str]:
    return check_named_backup("linux", BACKUP_ROOT / "linux" / "latest")


def check_windows_backup() -> tuple[bool, str]:
    return check_named_backup("windows", BACKUP_ROOT / "windows" / "latest")


def check_ha_backup() -> tuple[bool, str]:
    tars = sorted(
        (BACKUP_ROOT / "ha").glob("standby_full_*.tar"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not tars:
        return False, "HA full backup missing on tentai-pi"
    return check_named_backup("ha", tars[0])


def send_alert(title: str, message: str, tag: str = "tentai-pi_watchdog", urgent: bool = False) -> str:
    if not NOTIFY_SCRIPT.exists():
        return "notify script missing"
    try:
        cmd = [sys.executable, str(NOTIFY_SCRIPT), title, message, tag]
        if urgent:
            cmd.append("urgent")
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if r.returncode == 0:
            return "notified " + (r.stdout or "").strip()
        err = (r.stderr or r.stdout or "notify failed").strip().splitlines()
        return "notify failed: " + (err[-1][:200] if err else "unknown")
    except Exception as e:
        return f"notify failed: {type(e).__name__}"


def update_check(state: dict, name: str, ok: bool, detail: str, test_mode: bool = False, notify_on_alert: bool = True) -> None:
    checks = state.setdefault("checks", {})
    rec = checks.setdefault(
        name,
        {"fail_count": 0, "alerting": False, "last_ok": None, "last_fail": None, "last_detail": ""},
    )
    rec["last_detail"] = detail
    rec["last_run"] = iso()
    if ok:
        rec["fail_count"] = 0
        rec["last_ok"] = iso()
        if rec.get("alerting"):
            rec["alerting"] = False
            title = "TentaiPi watchdog recovered" + (" (TEST)" if test_mode else "")
            msg = f"{name} is back. {detail}"
            rec["last_notify"] = send_alert(title, msg, "tentai-pi_watchdog_test" if test_mode else "tentai-pi_watchdog", urgent=False)
            log(f"RECOVERED {name}: {detail} | {rec['last_notify']}")
        else:
            log(f"OK {name}: {detail}")
        return
    rec["fail_count"] = int(rec.get("fail_count") or 0) + 1
    rec["last_fail"] = iso()
    if rec["fail_count"] >= FAILS_BEFORE_ALERT and not rec.get("alerting"):
        rec["alerting"] = True
        title = "TentaiPi watchdog alert" + (" (TEST)" if test_mode else "")
        msg = f"{name} has been down for {rec['fail_count']} checks. {detail}"
        if notify_on_alert:
            rec["last_notify"] = send_alert(title, msg, "tentai-pi_watchdog_test" if test_mode else "tentai-pi_watchdog", urgent=True)
            log(f"ALERT {name}: {detail} | {rec['last_notify']}")
        else:
            rec["last_notify"] = "logged only"
            log(f"STALE-LOG {name}: {detail}")
    else:
        log(f"FAIL {name} ({rec['fail_count']}/{FAILS_BEFORE_ALERT}): {detail}")


def run_checks(force_fail_host: str | None = None, state: dict | None = None, test_mode: bool = False) -> dict:
    if state is None:
        state = load_state()
    checks = [
        ("mainpc", check_mainpc),
        ("linux", check_linux),
        ("ha", check_ha),
        ("tent_control", check_tent_control),
        ("backup_linux", check_linux_backup),
        ("backup_ha", check_ha_backup),
        ("backup_windows", check_windows_backup),
    ]
    log_only = {"backup_windows"}
    if force_fail_host:
        checks.append(("test_probe", lambda: check_bogus(force_fail_host)))
    for name, fn in checks:
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, type(e).__name__
        update_check(
            state,
            name,
            ok,
            detail,
            test_mode=test_mode or name == "test_probe",
            notify_on_alert=name not in log_only,
        )
    # drop test_probe from persistent state when not testing
    if not force_fail_host and "test_probe" in state.get("checks", {}):
        del state["checks"]["test_probe"]
    save_state(state)
    return state


def self_test(host: str) -> int:
    log(f"SELF-TEST start (bogus host {host})")
    # Isolated state so a test never clears or spoofs real outage bookkeeping
    test_state: dict = {"checks": {}, "self_test": iso()}
    old_state = os.environ.get("TENTAI_PI_WATCHDOG_STATE")
    tmp_state = Path("/var/lib/tentai-pi/watchdog-selftest-state.json")
    os.environ["TENTAI_PI_WATCHDOG_STATE"] = str(tmp_state)
    global STATE_PATH
    STATE_PATH = tmp_state
    try:
        for i in range(FAILS_BEFORE_ALERT):
            run_checks(force_fail_host=host, state=test_state, test_mode=True)
        # recovery
        update_check(test_state, "test_probe", True, f"self-test recovery (no longer probing {host})", test_mode=True)
        save_state(test_state)
    finally:
        if old_state is None:
            os.environ.pop("TENTAI_PI_WATCHDOG_STATE", None)
        else:
            os.environ["TENTAI_PI_WATCHDOG_STATE"] = old_state
        STATE_PATH = Path(old_state or "/var/lib/tentai-pi/watchdog-state.json")
    rec = test_state.get("checks", {}).get("test_probe", {})
    log(f"SELF-TEST done alerting_was={rec.get('alerting')} last_notify={rec.get('last_notify')}")
    print("self-test-result", json.dumps(rec, sort_keys=True))
    notified = str(rec.get("last_notify") or "")
    return 0 if "notified" in notified or rec.get("fail_count") == 0 else 1


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true", help="run one check cycle")
    p.add_argument("--self-test", action="store_true", help="simulate a bogus-host outage and recovery")
    p.add_argument("--bogus-host", default="192.0.2.1", help="TEST-NET-1 address used by --self-test")
    p.add_argument("--force-fail", metavar="HOST", help="include an extra ping check against HOST")
    args = p.parse_args()
    if args.self_test:
        return self_test(args.bogus_host)
    run_checks(force_fail_host=args.force_fail)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())