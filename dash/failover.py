"""Read-only failover status for the tent dashboard (loop / main-rig step-in / Pi)."""
from __future__ import annotations

import json, subprocess, threading, time
from pathlib import Path

import dash_cmd as D

_LOCK = threading.Lock()
_SNAP = {
    "ts": None,
    "loop": {"ok": None, "label": "…", "tone": "", "detail": "not probed yet"},
    "stepin": {"ok": None, "label": "…", "tone": "", "detail": "not probed yet"},
    "autopilot": {"ok": None, "label": "…", "tone": "", "detail": "not probed yet"},
}


def _iso_age_s(iso):
    if not iso:
        return None
    try:
        from datetime import datetime
        s = str(iso).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            from zoneinfo import ZoneInfo
            dt = dt.replace(tzinfo=ZoneInfo("America/New_York"))
        now = datetime.now(dt.tzinfo)
        return (now - dt).total_seconds()
    except Exception:
        return None


def _peer_ssh_targets(name):
    cfg = Path.home() / ".config" / "tentalert" / "config.json"
    try:
        peers = (json.loads(cfg.read_text()) or {}).get("peers") or []
        for p in peers:
            if p.get("name") == name:
                return list(p.get("ssh") or [])
    except Exception:
        pass
    return []


def _ssh_health(targets, timeout=8):
    """Read-only tentalert health probe. Sends only the word 'health'. Never writes."""
    cfg = Path.home() / ".config" / "tentalert"
    key = cfg / "id_tentalert"
    kh = cfg / "known_hosts"
    if not key.exists() or not targets:
        return None, "no ssh"
    last = "no ssh targets"
    for tgt in targets:
        try:
            r = subprocess.run(
                ["ssh", "-i", str(key), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                 "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
                 "-o", f"UserKnownHostsFile={kh}", tgt, "health"],
                capture_output=True, text=True, timeout=timeout,
            )
            if r.returncode == 0:
                out = (r.stdout or "").strip()
                try:
                    return json.loads(out), f"ssh {tgt} ok"
                except Exception:
                    return None, f"ssh {tgt} non-json"
            last = f"ssh {tgt} rc={r.returncode}"
        except Exception as e:
            last = f"ssh {tgt} {type(e).__name__}"
    return None, last


def _tier(mode, active, age_s, stale_after=360, reason=""):
    mode_s = str(mode or "").upper() or "—"
    if age_s is not None and age_s > stale_after:
        return False, "STALE", "warn", f"{mode_s} · last status {int(age_s)}s ago. {reason}".strip()
    if active:
        return True, "ACTIVE", "active", f"{mode_s} · stepping in. {reason}".strip()
    if mode_s in ("DRY-RUN", "DRYRUN", "WATCH", "LOG"):
        return True, "DRY-RUN", "warn", f"{mode_s} · watching, not writing. {reason}".strip()
    if mode_s == "LIVE":
        return True, "WATCHING", "ok", f"{mode_s} · watching. {reason}".strip()
    return True, mode_s, "", f"{mode_s}. {reason}".strip()


def _unit_run_age_s(unit):
    """Seconds since a systemd --user oneshot last exited, or None."""
    try:
        out = subprocess.run(["systemctl", "--user", "show", unit, "-p", "ExecMainExitTimestampMonotonic"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        us = int(out.split("=", 1)[1] or 0)
        if us <= 0:
            return None
        return max(0.0, time.monotonic() - us / 1e6)
    except Exception:
        return None


def _loop_status():
    st4 = D._load_json(D.DIR / "state.json", {})
    st2 = D._load_json(D.DIR / "state2x2.json", {})
    # Age = time since each loop service last finished a run (any cycle, hold or act).
    # last_ai only moves when the LLM is consulted, so calm stretches looked STALE.
    age4 = _unit_run_age_s("tentai.service")
    age2 = _unit_run_age_s("tentai2x2.service")
    if age4 is None:
        age4 = _iso_age_s(st4.get("last_ai"))
    if age2 is None:
        age2 = _iso_age_s(st2.get("last_ai"))
    ages = [a for a in (age4, age2) if a is not None]
    newest = min(ages) if ages else None
    try:
        units = {u["unit"]: u["active"] for u in D.unit_status()}
    except Exception:
        units = {}
    timers_ok = units.get("tentai.timer") == "active" and units.get("tentai2x2.timer") == "active"
    detail_bits = []
    if age4 is not None:
        detail_bits.append(f"4x4 last run {int(age4)}s ago")
    if age2 is not None:
        detail_bits.append(f"2x2 last run {int(age2)}s ago")
    if not timers_ok:
        detail_bits.append("a loop timer is not active")
    detail = "; ".join(detail_bits) or "no loop timestamps"
    if newest is None or not timers_ok or newest > 600:
        ok = False
        label = "STALE" if timers_ok else "DOWN"
        tone = "warn" if timers_ok else "bad"
    else:
        ok, label, tone = True, "WATCHING", "ok"
    return {
        "ok": ok, "label": label, "tone": tone, "detail": detail,
        "last_ai_4x4": st4.get("last_ai"), "last_ai_2x2": st2.get("last_ai"),
    }


def refresh():
    """Background, read-only. Never writes tent devices or HA."""
    rec = {
        "ts": D.now_et().isoformat(timespec="seconds"),
        "loop": _loop_status(),
        "stepin": {"ok": None, "label": "NO DATA", "tone": "warn", "detail": "probe failed"},
        "autopilot": {"ok": None, "label": "NO DATA", "tone": "warn", "detail": "probe failed"},
    }
    try:
        health, how = _ssh_health(_peer_ssh_targets("mainrig"))
        if health:
            st = (health.get("facts") or {}).get("stepin") or {}
            age = _iso_age_s(st.get("iso"))
            if age is None and st.get("ts"):
                try:
                    age = time.time() - float(st["ts"])
                except Exception:
                    age = None
            ok, label, tone, detail = _tier(st.get("mode"), st.get("active"), age, 360, st.get("reason") or "")
            covers = st.get("covers") or []
            if covers:
                detail = (detail + " · covers " + ", ".join(map(str, covers))).strip()
            rec["stepin"] = {
                "ok": ok, "label": label, "tone": tone, "detail": detail,
                "mode": st.get("mode"), "active": st.get("active"),
                "can_act": st.get("can_act"),
                "age_s": None if age is None else int(age),
            }
        else:
            rec["stepin"] = {"ok": None, "label": "NO DATA", "tone": "warn", "detail": how}
    except Exception as e:
        rec["stepin"] = {"ok": None, "label": "NO DATA", "tone": "warn", "detail": type(e).__name__}
    try:
        health, how = _ssh_health(_peer_ssh_targets("pi"))
        if health:
            st = (health.get("facts") or {}).get("autopilot") or {}
            age = _iso_age_s(st.get("last_run"))
            owned = st.get("owned") or {}
            reason = st.get("reason") or ""
            if owned and any(owned.values()):
                reason = (reason + " owned=" + ",".join(k for k, v in owned.items() if v)).strip()
            ok, label, tone, detail = _tier(st.get("mode"), st.get("active"), age, 360, reason)
            rec["autopilot"] = {
                "ok": ok, "label": label, "tone": tone, "detail": detail,
                "mode": st.get("mode"), "active": st.get("active"),
                "age_s": None if age is None else int(age), "owned": owned,
            }
        else:
            rec["autopilot"] = {"ok": None, "label": "NO DATA", "tone": "warn", "detail": how}
    except Exception as e:
        rec["autopilot"] = {"ok": None, "label": "NO DATA", "tone": "warn", "detail": type(e).__name__}
    _debounce(rec)
    with _LOCK:
        _SNAP.clear()
        _SNAP.update(rec)


# Debounce + push (2026-12-02): a bad status (STALE/DOWN/NO DATA) must persist
# BAD_SHOW_S before the dash shows it, and BAD_PUSH_S before one ntfy push.
BAD_SHOW_S = 90      # ~3 refreshes at 30s
BAD_PUSH_S = 600     # 10 min continuous
_BAD = {}            # key -> {"since": t, "pushed": bool, "last_good": rec}
_BAD_LABELS = ("STALE", "DOWN", "NO DATA")


def _ntfy(title, msg, prio=4, key="dash", recovered=False):
    """Route through tentalert: warn -> Grok webhook first (Grok escalates to phone).
    Recoveries are log only."""
    if recovered:
        return
    try:
        subprocess.run([str(Path.home() / ".local/bin/tentalert"), "send", "--key", "dash-" + key,
                        "--sev", "warn", "--short", title, "--body", msg],
                       capture_output=True, timeout=40)
    except Exception:
        pass


def _debounce(rec):
    now = time.time()
    names = {"loop": "Tent AI loop", "stepin": "Main rig step-in", "autopilot": "Pi autopilot"}
    for k in ("loop", "stepin", "autopilot"):
        cur = rec.get(k) or {}
        b = _BAD.setdefault(k, {"since": None, "pushed": False, "last_good": None})
        if cur.get("label") in _BAD_LABELS:
            if b["since"] is None:
                b["since"] = now
            dur = now - b["since"]
            if dur < BAD_SHOW_S and b["last_good"] is not None:
                keep = dict(b["last_good"])
                keep["detail"] = (str(keep.get("detail", "")) + f" · (1 check missed, rechecking)").strip()
                rec[k] = keep
            if dur >= BAD_PUSH_S and not b["pushed"]:
                b["pushed"] = True
                _ntfy(f"{names[k]} {cur.get('label')}", f"{names[k]} has shown {cur.get('label')} for {int(dur//60)} min. {cur.get('detail','')}", key=k)
        else:
            if b["pushed"]:
                _ntfy(f"{names[k]} recovered", f"{names[k]} is back to {cur.get('label')}.", prio=3, recovered=True)
            b.update(since=None, pushed=False, last_good=dict(cur))


def snapshot():
    with _LOCK:
        return json.loads(json.dumps(_SNAP))
