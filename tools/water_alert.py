#!/usr/bin/env python3
"""Per-pot soil watering alerts for Owner's tents.

Read-only to Home Assistant. Never writes devices, ports, or HA state,
and never prints the HA token.

Sends one urgent ntfy push (prio 5, phone buzz) per pot when moisture
crosses that pot's water-now threshold, a reminder at most every 6 hours
if it stays dry, a quiet ntfy banner (prio 2, no buzz) if a probe is
unavailable for 30+ minutes or fully stale, and a quiet banner if a
reading is stuck while other pots dry back. Recoveries are log only.
A watering spike or a climb to recover_pct clears the dry alert.

Config: ~/tentai/water_alert_config.json  (or $WATER_ALERT_CONFIG)
State:  ~/.local/state/tentai/water_alert.json
Log:    ~/.local/state/tentai/water_alert.log

CLI: check | dry | test | status
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
HOME = Path(os.path.expanduser("~"))
DIR = HOME / "tentai"
DEFAULT_CONFIG = DIR / "water_alert_config.json"
STATE_DIR = HOME / ".local/state/tentai"
STATE_PATH = STATE_DIR / "water_alert.json"
LOG_PATH = STATE_DIR / "water_alert.log"
TENTALERT_CFG = HOME / ".config/tentalert/config.json"
STAGE_PATH = DIR / "stage_state.json"
WATER_LOG = DIR / "history" / "watering_log.csv"

DEFAULTS = {
    "ha_urls": ["http://ha.example.lan", "http://ha-ts.example.lan"],
    "token_file": "~/.config/tent/ha_token.txt",
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": "",
    "stale_sec": 7200,
    "unavail_sec": 1800,
    "remind_sec": 6 * 3600,
    "spike_pct": 8,
    "spike_window_min": 45,
    "arm_pct": 8,
    "arm_checks": 3,
    "dry_confirm_checks": 2,
    "dry_prio": 5,
    "offline_prio": 2,
    "history_keep_min": 2880,
    "stuck_hours": 48,
    "stuck_range_pct": 2.5,
    "stuck_remind_sec": 12 * 3600,
    "stage_water_now_delta": {
        "veg": 0,
        "flower_1_4": 0,
        "flower_5_7": -2,
        "flower_8_plus": -4,
    },
    "probes": [],
}


def now_et() -> datetime:
    return datetime.now(ET)


def ts(dt: datetime | None = None) -> str:
    return (dt or now_et()).strftime("%Y-%m-%d %H:%M:%S %Z")


def log(msg: str) -> None:
    line = f"{ts()} {msg}"
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, file=sys.stderr)


def num(v):
    if v is None:
        return None
    s = str(v).strip()
    if s.lower() in ("", "unknown", "unavailable", "none", "nan"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def load_config() -> dict:
    path = Path(os.environ.get("WATER_ALERT_CONFIG") or DEFAULT_CONFIG)
    c = dict(DEFAULTS)
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        probes = raw.get("probes")
        c.update(raw)
        if probes is not None:
            c["probes"] = probes
    topic = (c.get("ntfy_topic") or "").strip()
    if not topic:
        ta = load_json(TENTALERT_CFG, {})
        c["ntfy_topic"] = (ta.get("ntfy_topic") or "").strip()
        if not c.get("ntfy_server"):
            c["ntfy_server"] = ta.get("ntfy_server") or DEFAULTS["ntfy_server"]
    c["_config_path"] = str(path)
    return c


def load_state() -> dict:
    st = load_json(STATE_PATH, {})
    if not isinstance(st, dict):
        st = {}
    st.setdefault("probes", {})
    return st


def save_state(st: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)


def load_token(c: dict) -> str:
    path = Path(os.path.expanduser(c.get("token_file") or DEFAULTS["token_file"]))
    if not path.exists():
        raise RuntimeError(f"HA token file missing: {path}")
    tok = path.read_text(encoding="utf-8").strip()
    if not tok:
        raise RuntimeError("HA token file is empty")
    return tok


def ha_get(c: dict, token: str, eid: str) -> dict | None:
    if not eid:
        return None
    last = None
    for base in c.get("ha_urls") or []:
        url = f"{str(base).rstrip('/')}/api/states/{eid}"
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=12) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last = type(e).__name__
            continue
    if last:
        log(f"ha_get {eid} failed ({last})")
    return None


def parse_ts(raw) -> datetime | None:
    if raw is None or raw == "":
        return None
    try:
        if isinstance(raw, (int, float)):
            return datetime.fromtimestamp(float(raw), tz=ET)
        s = str(raw).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ET)
        return dt.astimezone(ET)
    except Exception:
        return None


def load_stages() -> dict:
    data = load_json(STAGE_PATH, {})
    tents = data.get("tents") or {}
    out = {}
    for key, rec in tents.items():
        if isinstance(rec, dict):
            out[key] = {
                "stage": rec.get("stage"),
                "label": rec.get("label") or rec.get("stage") or key,
            }
    return out


def last_water_log(tent: str) -> datetime | None:
    if not WATER_LOG.exists():
        return None
    latest = None
    try:
        import csv
        with WATER_LOG.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if (row.get("tent") or "").strip() != tent:
                    continue
                raw = row.get("ts_local_et") or row.get("ts_utc")
                dt = parse_ts(raw)
                if dt and (latest is None or dt > latest):
                    latest = dt
    except Exception:
        return latest
    return latest


def hours_phrase(seconds) -> str:
    if seconds is None or seconds < 0:
        return "unknown"
    h = seconds / 3600.0
    if h < 1:
        mins = int(round(seconds / 60.0))
        return f"{mins} min"
    if h < 48:
        return f"{h:.1f} h"
    return f"{h / 24.0:.1f} days"


def watered_phrase(rec: dict, tent: str, now: datetime) -> str:
    ts_spike = rec.get("last_watered_ts")
    source = "probe spike"
    dt = None
    if ts_spike:
        dt = datetime.fromtimestamp(float(ts_spike), tz=ET)
    log_dt = last_water_log(tent) if tent else None
    if log_dt and (dt is None or log_dt > dt):
        dt = log_dt
        source = "watering log (tent-level)"
    if dt is None:
        return "no watering recorded yet for this pot"
    age = (now - dt).total_seconds()
    return f"last watered {hours_phrase(age)} ago ({source})"


def effective_thresholds(c: dict, probe: dict, stage: str | None) -> tuple[float, float]:
    water = float(probe["water_now_pct"])
    recover = float(probe["recover_pct"])
    deltas = c.get("stage_water_now_delta") or {}
    if stage and stage in deltas:
        try:
            delta = float(deltas[stage])
        except (TypeError, ValueError):
            delta = 0.0
        water += delta
        recover += delta
    if recover < water + 3:
        recover = water + 6
    return water, recover


def _post(url: str, data: bytes, headers: dict, timeout: int = 20) -> int:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def send_ntfy(c: dict, title: str, msg: str, prio: int = 3, tags: str = "droplet") -> int:
    topic = c.get("ntfy_topic")
    if not topic:
        raise RuntimeError("no ntfy_topic (set it in water_alert_config.json or tentalert config)")
    server = (c.get("ntfy_server") or "https://ntfy.sh").rstrip("/")
    # Title header must be latin-1-safe for http.client
    hdr_title = title.encode("ascii", "replace").decode()
    code = _post(
        f"{server}/{topic}",
        msg[:3500].encode(),
        {"Title": hdr_title, "Priority": str(prio), "Tags": tags},
    )
    if not 200 <= code < 300:
        raise RuntimeError(f"ntfy HTTP {code}")
    return code


def reading_from_entity(ent: dict | None, now: datetime, stale_sec: int) -> dict:
    state = None if ent is None else ent.get("state")
    mv = num(state)
    lu = None
    if ent:
        lu = parse_ts(ent.get("last_updated") or ent.get("last_changed"))
    age = None if lu is None else (now - lu).total_seconds()
    available = (
        ent is not None
        and state not in (None, "unavailable", "unknown")
        and mv is not None
        and (age is None or age <= stale_sec)
    )
    return {
        "entity": ent,
        "state": state if ent is not None else "no response",
        "moisture": mv if available or (mv is not None and ent is not None) else None,
        "last_updated": lu,
        "age_sec": age,
        "available": available,
        "stale": (not available),
    }


def trim_history(hist: list, now_ts: float, keep_min: int) -> list:
    cutoff = now_ts - keep_min * 60
    out = [[t, v] for t, v in hist if t >= cutoff]
    return out[-240:]


def detect_spike(hist: list, now_ts: float, moisture: float, spike_pct: float,
                 window_min: int, arm_pct: float) -> bool:
    """True when moisture has risen by spike_pct over the window, from a real (armed-range) floor."""
    if moisture is None:
        return False
    cutoff = now_ts - window_min * 60
    # Exclude the just-appended current sample (same or nearly-same timestamp).
    prior = [(t, v) for t, v in hist if t >= cutoff and t < now_ts - 1 and v is not None]
    if not prior:
        return False
    floor = min(v for _, v in prior)
    if floor < arm_pct:
        return False
    return (moisture - floor) >= spike_pct


def _entity_bad(reading: dict | None) -> bool:
    if not reading:
        return True
    st = reading.get("state")
    return st in (None, "unavailable", "unknown", "no response")


def _fresh_age(reading: dict | None) -> float | None:
    """Age in seconds of a still-valid (not unavailable) entity reading."""
    if not reading or _entity_bad(reading):
        return None
    age = reading.get("age_sec")
    return float(age) if age is not None else 0.0


def evaluate_probe(c: dict, probe: dict, rec: dict, moist_reading: dict,
                   temp_v, batt_v, now: datetime, stage: str | None,
                   stage_label: str | None, temp_reading: dict | None = None,
                   batt_reading: dict | None = None) -> list[dict]:
    """Return 0 or 1 actions. Updates rec in place."""
    actions: list[dict] = []
    now_ts = now.timestamp()
    plant = probe.get("plant") or probe.get("name") or probe.get("id") or "pot"
    tent = probe.get("tent") or ""
    where = f"{plant} ({tent})" if tent else plant
    stale_sec = int(c.get("stale_sec", 7200))
    unavail_sec = int(c.get("unavail_sec", 1800))
    arm_pct = float(c.get("arm_pct", 8))
    arm_n = int(c.get("arm_checks", 3))
    confirm_n = int(c.get("dry_confirm_checks", 2))
    dry_prio = int(c.get("dry_prio", 5))
    offline_prio = int(c.get("offline_prio", 2))
    water, recover = effective_thresholds(c, probe, stage)
    rec.setdefault("armed", False)
    rec.setdefault("arm_hits", 0)
    rec.setdefault("dry_hits", 0)
    rec.setdefault("dry_alerted", False)
    rec.setdefault("offline_alerted", False)
    rec.setdefault("stuck_alerted", False)
    rec.setdefault("history", [])

    ages = [a for a in (_fresh_age(moist_reading), _fresh_age(temp_reading), _fresh_age(batt_reading)) if a is not None]
    newest_age = min(ages) if ages else None
    probe_reports_fresh = newest_age is not None and newest_age <= stale_sec
    moist_unavail = _entity_bad(moist_reading)
    moist_usable = (
        moist_reading.get("moisture") is not None
        and not moist_unavail
        and (moist_reading.get("age_sec") is None or moist_reading["age_sec"] <= stale_sec)
    )

    def offline_action(missed_for: float, state) -> dict:
        age_h = hours_phrase(missed_for)
        last_m = rec.get("last_moisture")
        last_s = f" Last moisture was {last_m:.1f}%." if last_m is not None else ""
        body = (
            f"{where}: no valid soil moisture for {age_h} "
            f"(state={state}). "
            f"Watering alerts paused until the probe comes back.{last_s}"
        )
        return {
            "kind": "offline",
            "title": f"Soil probe offline: {where}",
            "body": body,
            "prio": offline_prio,
        }

    if moist_usable:
        rec["last_seen_ts"] = now_ts
        rec["last_report_ts"] = now_ts
        rec["last_moisture"] = moist_reading["moisture"]
        rec.pop("first_miss_ts", None)
        rec.pop("first_unavail_ts", None)
        rec["history"] = trim_history(
            list(rec.get("history") or []) + [[now_ts, moist_reading["moisture"]]],
            now_ts,
            int(c.get("history_keep_min", 2880)),
        )
        # Spike / recover reset before deciding on a dry alert
        if detect_spike(
            rec["history"], now_ts, moist_reading["moisture"],
            float(c.get("spike_pct", 8)), int(c.get("spike_window_min", 45)),
            arm_pct,
        ):
            rec["last_watered_ts"] = now_ts
            if rec.get("dry_alerted"):
                log(f"{where}: watering spike to {moist_reading['moisture']:.1f}%, clearing dry alert")
            rec["dry_alerted"] = False
            rec["dry_hits"] = 0
            rec["last_reset"] = "spike"
        elif moist_reading["moisture"] >= recover:
            if rec.get("dry_alerted"):
                log(f"{where}: moisture {moist_reading['moisture']:.1f}% reached recover {recover:.0f}%")
            rec["dry_alerted"] = False
            rec["dry_hits"] = 0
            rec["last_reset"] = "recover"

        if rec.get("offline_alerted"):
            log(f"{where}: probe back online at {moist_reading['moisture']:.1f}%")
        rec["offline_alerted"] = False

        if not rec.get("armed"):
            if moist_reading["moisture"] >= arm_pct:
                rec["arm_hits"] = int(rec.get("arm_hits") or 0) + 1
                if rec["arm_hits"] >= arm_n:
                    rec["armed"] = True
                    log(f"{where}: armed at {moist_reading['moisture']:.1f}%")
            else:
                rec["arm_hits"] = 0
        # Dry alert only when armed, after confirm_n consecutive dry checks
        if rec.get("armed") and moist_reading["moisture"] <= water:
            rec["dry_hits"] = int(rec.get("dry_hits") or 0) + 1
            due = rec["dry_hits"] >= confirm_n and (
                (not rec.get("dry_alerted")) or (
                    now_ts - float(rec.get("last_alert_ts") or 0) >= float(c.get("remind_sec", 21600))
                )
            )
            if due:
                kind = "water_remind" if rec.get("dry_alerted") else "water"
                extra = []
                if temp_v is not None:
                    extra.append(f"soil temp {temp_v:.1f}F")
                if batt_v is not None:
                    extra.append(f"battery {batt_v:.0f}%")
                extra_s = f" {'; '.join(extra)}." if extra else ""
                stage_s = f" Stage: {stage_label or stage}." if (stage_label or stage) else ""
                title = (
                    f"Reminder: water {where}" if kind == "water_remind"
                    else f"Water {where}"
                )
                body = (
                    f"Soil moisture is {moist_reading['moisture']:.1f}% "
                    f"(water at {water:.0f}%, clear at {recover:.0f}%). "
                    f"{watered_phrase(rec, tent, now).capitalize()}.{extra_s}{stage_s} "
                    f"Read-only alert; nothing was changed on the tent."
                )
                actions.append({"kind": kind, "title": title, "body": body, "prio": dry_prio})
                rec["dry_alerted"] = True
                rec["last_alert_ts"] = now_ts
                rec["last_alert_kind"] = kind
        else:
            rec["dry_hits"] = 0

        # Stuck reading: almost no dryback over stuck_hours, well above water_now
        stuck_hours = float(c.get("stuck_hours", 48))
        stuck_range = float(c.get("stuck_range_pct", 2.5))
        stuck_remind = float(c.get("stuck_remind_sec", 12 * 3600))
        hist = rec.get("history") or []
        if (
            rec.get("armed")
            and not rec.get("dry_alerted")
            and len(hist) >= 8
        ):
            span = float(hist[-1][0]) - float(hist[0][0])
            vals = [float(v) for _, v in hist]
            spread = max(vals) - min(vals)
            if span >= stuck_hours * 3600 * 0.75 and spread <= stuck_range and moist_reading["moisture"] > water + 5:
                due = (not rec.get("stuck_alerted")) or (
                    now_ts - float(rec.get("last_stuck_ts") or 0) >= stuck_remind
                )
                if due:
                    body = (
                        f"{where}: soil moisture has stayed near {moist_reading['moisture']:.1f}% "
                        f"for {hours_phrase(span)} (range {spread:.1f} points, water-now is {water:.0f}%). "
                        f"The probe may be unseated, in a wet pocket, or not tracking dryback. "
                        f"Please check and reseat it. Quiet banner only; nothing was changed on the tent."
                    )
                    actions.append({
                        "kind": "stuck",
                        "title": f"Soil probe stuck: {where}",
                        "body": body,
                        "prio": offline_prio,
                    })
                    rec["stuck_alerted"] = True
                    rec["last_stuck_ts"] = now_ts
            elif rec.get("stuck_alerted") and spread > stuck_range:
                log(f"{where}: probe reading moving again (range {spread:.1f}%), clearing stuck note")
                rec["stuck_alerted"] = False
        return actions

    # Moisture unusable: explicit unavailable vs all-sensors stale
    if moist_unavail:
        if rec.get("first_unavail_ts") is None:
            age = moist_reading.get("age_sec")
            lu = moist_reading.get("last_updated")
            if age is not None:
                rec["first_unavail_ts"] = now_ts - float(age)
            elif lu is not None and hasattr(lu, "timestamp"):
                rec["first_unavail_ts"] = lu.timestamp()
            else:
                rec["first_unavail_ts"] = now_ts
        missed_for = now_ts - float(rec["first_unavail_ts"])
        if missed_for >= unavail_sec:
            if not rec.get("offline_alerted"):
                actions.append(offline_action(missed_for, moist_reading.get("state")))
                rec["offline_alerted"] = True
                rec["last_offline_ts"] = now_ts
            elif now_ts - float(rec.get("last_offline_ts") or 0) >= float(c.get("stuck_remind_sec", 12 * 3600)):
                actions.append(offline_action(missed_for, moist_reading.get("state")))
                rec["last_offline_ts"] = now_ts
        return actions

    rec.pop("first_unavail_ts", None)
    if probe_reports_fresh:
        rec["last_report_ts"] = now_ts
        # Probe is still talking (temp or battery); moisture is just a slow numeric update.
        return actions

    # No fresh reports from any sensor
    if newest_age is not None:
        missed_for = newest_age
    elif rec.get("last_report_ts") is not None:
        missed_for = now_ts - float(rec["last_report_ts"])
    elif rec.get("last_seen_ts") is not None:
        missed_for = now_ts - float(rec["last_seen_ts"])
    else:
        rec.setdefault("first_miss_ts", now_ts)
        missed_for = now_ts - float(rec["first_miss_ts"])
    if missed_for <= stale_sec:
        return actions
    if not rec.get("offline_alerted"):
        actions.append(offline_action(missed_for, moist_reading.get("state")))
        rec["offline_alerted"] = True
        rec["last_offline_ts"] = now_ts
    elif now_ts - float(rec.get("last_offline_ts") or 0) >= float(c.get("stuck_remind_sec", 12 * 3600)):
        actions.append(offline_action(missed_for, moist_reading.get("state")))
        rec["last_offline_ts"] = now_ts
    return actions




def backfill_history(c: dict, token: str | None, probe: dict, rec: dict, now_ts: float) -> None:
    """Seed probe history from HA (read-only) when local history is shorter than stuck_hours."""
    if not token:
        return
    hours = float(c.get("stuck_hours", 48))
    hist = list(rec.get("history") or [])
    if hist and now_ts - float(hist[0][0]) >= hours * 3600 * 0.75:
        return
    mid = probe.get("moisture") or ""
    if not mid:
        return
    try:
        from datetime import datetime, timedelta, timezone
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        start_s = start.isoformat().replace("+00:00", "Z")
        end_s = end.isoformat().replace("+00:00", "Z")
        q = f"filter_entity_id={mid}&end_time={end_s}&significant_changes_only=false"
        data = None
        last = None
        for base in c.get("ha_urls") or []:
            url = f"{str(base).rstrip('/')}/api/history/period/{start_s}?{q}"
            try:
                req = urllib.request.Request(
                    url,
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = json.loads(r.read().decode())
                    break
            except Exception as e:
                last = type(e).__name__
                continue
        if not data:
            if last:
                log(f"history backfill {mid} failed ({last})")
            return
        series = data[0] if data else []
        pts = []
        for rec_e in series:
            st = rec_e.get("state")
            v = num(st)
            if v is None:
                continue
            lu = parse_ts(rec_e.get("last_changed") or rec_e.get("last_updated"))
            if lu is None:
                continue
            pts.append([lu.timestamp(), v])
        if not pts:
            return
        merged = pts + hist
        merged.sort(key=lambda x: x[0])
        rec["history"] = trim_history(merged, now_ts, int(c.get("history_keep_min", 2880)))
    except Exception as e:
        log(f"history backfill skipped ({type(e).__name__})")


def collect(c: dict, st: dict, token: str | None, *, now: datetime | None = None,
            getters=None) -> list[dict]:
    """Run all probes. getters(c, eid) may replace ha_get for tests."""
    now = now or now_et()
    stages = load_stages()
    get = getters or (lambda cc, eid: ha_get(cc, token or "", eid))
    sent = []
    for probe in c.get("probes") or []:
        pid = str(probe.get("id") or probe.get("plant") or "")
        if not pid:
            continue
        rec = st.setdefault("probes", {}).setdefault(pid, {})
        tent = probe.get("tent") or ""
        if token and not (c.get("_no_backfill")):
            backfill_history(c, token, probe, rec, (now or now_et()).timestamp())
        stage_info = stages.get(tent) or {}
        mid = probe.get("moisture") or ""
        M = get(c, mid) if mid else None
        T = get(c, probe["temperature"]) if probe.get("temperature") else None
        B = get(c, probe["battery"]) if probe.get("battery") else None
        stale_sec = int(c.get("stale_sec", 7200))
        moist = reading_from_entity(M, now, stale_sec)
        temp_reading = reading_from_entity(T, now, stale_sec) if T else None
        batt_reading = reading_from_entity(B, now, stale_sec) if B else None
        actions = evaluate_probe(
            c, probe, rec, moist,
            num(T.get("state")) if T else None,
            num(B.get("state")) if B else None,
            now,
            stage_info.get("stage"),
            stage_info.get("label"),
            temp_reading=temp_reading,
            batt_reading=batt_reading,
        )
        for a in actions:
            a["id"] = pid
            sent.append(a)
    st["last_check"] = ts(now)
    st["last_check_epoch"] = now.timestamp()
    return sent


def format_status(c: dict, st: dict) -> str:
    lines = [f"config: {c.get('_config_path')}", f"last check: {st.get('last_check') or 'never'}"]
    by_id = {str(p.get("id") or p.get("plant")): p for p in (c.get("probes") or [])}
    stages = load_stages()
    for pid, rec in (st.get("probes") or {}).items():
        p = by_id.get(pid) or {}
        plant = p.get("plant") or pid
        tent = p.get("tent") or ""
        stage = (stages.get(tent) or {}).get("stage")
        water, recover = effective_thresholds(c, p, stage) if p.get("water_now_pct") is not None else ("?", "?")
        mv = rec.get("last_moisture")
        mv_s = f"{mv:.1f}%" if isinstance(mv, (int, float)) else "n/a"
        flags = []
        if rec.get("armed"):
            flags.append("armed")
        else:
            flags.append(f"arming {rec.get('arm_hits') or 0}/{c.get('arm_checks', 3)}")
        if rec.get("dry_alerted"):
            flags.append("dry-alerted")
        if rec.get("offline_alerted"):
            flags.append("offline")
        if rec.get("stuck_alerted"):
            flags.append("stuck")
        lines.append(
            f"  {plant} ({tent}): {mv_s}  water_now={water} recover={recover}  "
            + ", ".join(flags)
        )
    if not (st.get("probes") or {}):
        lines.append("  (no probe state yet)")
    return "\n".join(lines)



def webhook_soil(c: dict, action: dict) -> None:
    """Notify the tentalert webhook only (no second ntfy) for an urgent dry plant."""
    try:
        from importlib.machinery import SourceFileLoader
        ta_path = HOME / ".local/bin/tentalert"
        if not ta_path.exists():
            ta_path = DIR / "tentalert-src/tentalert"
        if not ta_path.exists():
            return
        ta = SourceFileLoader("tentalert_for_soil", str(ta_path)).load_module()
        cfg = ta.cfg()
        pid = action.get("id") or "pot"
        ta.deliver(
            cfg,
            "urgent",
            action["title"],
            action["body"],
            key=f"soil-{pid}-water",
            channels=("webhook",),
        )
    except Exception as e:
        log(f"tentalert webhook skip ({type(e).__name__})")


def run_check(c: dict, *, dry: bool = False) -> int:
    st = load_state()
    token = None if dry and os.environ.get("WATER_ALERT_NO_HA") else load_token(c)
    try:
        actions = collect(c, st, token)
    except Exception as e:
        log(f"check failed ({type(e).__name__})")
        print(f"check failed: {type(e).__name__}: {e}")
        return 1
    if dry:
        if not actions:
            print("dry-run: no alerts would be sent")
        for a in actions:
            print(f"dry-run would send [{a['kind']}] {a['title']}\n  {a['body']}")
        print(format_status(c, st))
        return 0
    save_state(st)
    rc = 0
    for a in actions:
        try:
            tags = "droplet" if a["kind"] in ("water", "water_remind") else "warning"
            default_prio = 5 if a["kind"] in ("water", "water_remind") else 2
            code = send_ntfy(c, a["title"], a["body"], a.get("prio") or default_prio, tags=tags)
            log(f"sent ntfy HTTP {code}: {a['kind']} prio={a.get('prio') or default_prio} {a['title']}")
            print(f"sent [{a['kind']}] {a['title']} (HTTP {code})")
            # First dry alert also goes to the tentalert webhook (Grok), ntfy already sent.
            if a["kind"] == "water":
                webhook_soil(c, a)
        except Exception as e:
            rc = 1
            log(f"ntfy failed ({type(e).__name__}): {a['title']}")
            print(f"ntfy failed: {type(e).__name__}: {e}")
    if not actions:
        print("no alerts")
    return rc


def run_test(c: dict) -> int:
    """Send one TEST push. Does not record a real dry alert."""
    # Snapshot current readings for a useful test body, but do not save dry state.
    st = {}
    body_bits = []
    try:
        token = load_token(c)
        tmp = {"probes": {}}
        collect(c, tmp, token)
        stages = load_stages()
        for p in c.get("probes") or []:
            pid = str(p.get("id") or "")
            rec = (tmp.get("probes") or {}).get(pid) or {}
            mv = rec.get("last_moisture")
            tent = p.get("tent") or ""
            stage = (stages.get(tent) or {}).get("stage")
            water, recover = effective_thresholds(c, p, stage)
            plant = p.get("plant") or pid
            if rec.get("offline_alerted") or mv is None:
                body_bits.append(f"{plant} ({tent}): no reading / offline (threshold {water:.0f}%)")
            else:
                body_bits.append(
                    f"{plant} ({tent}): {mv:.1f}% now, water at {water:.0f}%, clear at {recover:.0f}%"
                )
    except Exception as e:
        body_bits.append(f"(could not preview live readings: {type(e).__name__})")
    detail = "; ".join(body_bits) if body_bits else "no probes configured"
    title = "TEST water alert"
    body = (
        f"TEST: this is not a real watering alert. The soil watering checker "
        f"is on the small rig ({socket.gethostname()}) at {ts()}. {detail}."
    )
    try:
        code = send_ntfy(c, title, body, 2, tags="white_check_mark")
        log(f"sent TEST ntfy HTTP {code}")
        print(f"TEST push sent (HTTP {code})")
        print(body)
        return 0
    except Exception as e:
        log(f"TEST ntfy failed ({type(e).__name__})")
        print(f"TEST push failed: {type(e).__name__}: {e}")
        return 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "check"
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        print("Usage: water_alert.py [check|dry|test|status]")
        return 0
    c = load_config()
    if cmd == "dry":
        return run_check(c, dry=True)
    if cmd == "test":
        return run_test(c)
    if cmd == "status":
        print(format_status(c, load_state()))
        return 0
    if cmd == "check":
        return run_check(c, dry=False)
    print(f"unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
