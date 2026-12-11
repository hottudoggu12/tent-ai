#!/usr/bin/env python3
"""Allowlist command handler and queue for the tent dashboard chat.

Pause/resume and humidifier RH targets are stored in the existing state
files. Fan level changes are queued and applied only by the running
tentai / tentai2x2 loops after they claim the writer lock.

This module never writes 4x4 ports 1, 3, 4, or 6, and never touches the
heater. It never prints the HA token.
"""
from __future__ import annotations

import json, os, re, sys, tempfile, uuid
from datetime import datetime, timedelta
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

DIR = Path(os.path.expanduser("~/tentai"))
QUEUE = DIR / "dash_queue.json"
QUEUE_LOCK = DIR / "dash_queue.lock"
CHAT = DIR / "chat.csv"
PRED = DIR / "predictions.csv"
DECISIONS = DIR / "decisions.csv"
DECISIONS2 = DIR / "decisions2x2.csv"
GUARD_LOG = DIR / "guard_events.csv"
SAMPLES = DIR / "history" / "samples"
TZ_NAME = "America/New_York"

sys.path.insert(0, str(DIR / "tools"))
import watering_log as W  # noqa: E402

# Safe clamps. 4x4 fan ports only 2 (exhaust) and 5 (canopy).
FAN_CLAMP = {
    ("4x4", 2): (0, 8),
    ("4x4", 5): (0, 6),
    ("2x2", 1): (0, 10),
}
HUM_TARGET_MIN = 50.0
HUM_TARGET_MAX = 62.0  # never above the 2x2 mist-stop cap
PAUSE_MIN_DEFAULT = 60
PAUSE_MIN_MAX = 12 * 60
QUEUE_EXPIRE_MIN = 30
FAN_NAMES = {
    (2,): "4x4 exhaust (port 2)",
    (5,): "4x4 canopy fan (port 5)",
}

COMMANDS_HELP = """Commands I can run:
• status — live readings, writer host, pauses, last cycle
• explain [4x4|2x2] — last AI decision and why
• pause [4x4|2x2|both] [N] min — pause the AI loop (default 60 min)
• resume [4x4|2x2|both] — resume the AI loop
• set 2x2 fan N — queue a 2x2 fan level (0–10) for the writer loop
• set 4x4 exhaust N — queue exhaust (port 2, 0–8) for the writer loop
• set 4x4 canopy N — queue canopy fan (port 5, 0–6) for the writer loop
• set 2x2 humidifier target N — aim for RH N% (clamped 50–62); pulses still follow existing safety rules
• stop 2x2 mist — no humidifier pulses until you set a new target or say resume 2x2 hum
• clear 2x2 humidifier target — back to the normal pulse policy
• water 4x4 2L — log a watering (also: feed 2x2 500ml pH 6.2 …)
• last watering — show recent watering and feeding entries
• help — this list

I will not touch the heater, lights, light fan, or dehumidifier (4x4 ports 1, 3, 4, 6).
Fan and humidifier device writes go through the existing sole writer loop, not a second writer."""


def now_et():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(TZ_NAME))


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _parse_dt(s):
    if not s:
        return None
    try:
        from tentai_lock import parse_cycle
        return parse_cycle(s)
    except Exception:
        try:
            s = str(s).replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                from zoneinfo import ZoneInfo
                dt = dt.replace(tzinfo=ZoneInfo(TZ_NAME))
            return dt
        except Exception:
            return None


def _clamp(val, lo, hi):
    return lo if val < lo else hi if val > hi else val


def _with_lock(fn):
    QUEUE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(QUEUE_LOCK, "a+") as lf:
        if fcntl is not None:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            return fn()
        finally:
            if fcntl is not None:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def load_queue():
    try:
        return json.loads(QUEUE.read_text())
    except Exception:
        return {"items": []}


def save_queue(data):
    QUEUE.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(QUEUE.parent), prefix=".dash_queue.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(raw)
        os.replace(tmp, QUEUE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def enqueue(item):
    def _():
        q = load_queue()
        items = [i for i in q.get("items") or [] if not _same_slot(i, item)]
        items.append(item)
        q["items"] = items
        save_queue(q)
        return item
    return _with_lock(_)


def _same_slot(a, b):
    if a.get("cmd") == "mode_request" or b.get("cmd") == "mode_request":
        return False   # every button press is kept (a quick start then cancel must both reach the loop)
    return a.get("cmd") == b.get("cmd") and a.get("tent") == b.get("tent") and a.get("port") == b.get("port")


def take_due(tent, now=None, only_modes=False):
    """Return and remove unexpired commands for this tent. Called only by the writer loop.
    mode_request items (dash mode buttons) are taken only with only_modes=True (take_mode_requests); other callers leave them queued."""
    now = now or now_et()

    def _():
        q = load_queue()
        due, keep = [], []
        for i in q.get("items") or []:
            if i.get("tent") != tent:
                keep.append(i)
                continue
            exp = _parse_dt(i.get("expires"))
            if exp is not None and now > exp:
                continue   # expired: dropped
            is_mode = i.get("cmd") == "mode_request"
            if is_mode != bool(only_modes):
                keep.append(i)
                continue
            due.append(i)
        q["items"] = keep
        save_queue(q)
        return due
    return _with_lock(_)


def take_mode_requests(now=None):
    """Writer loop only: remove and return unexpired 4x4 mode button requests (start/cancel)."""
    return take_due("4x4", now, only_modes=True)


MODE_NAMES = ("spray", "release", "work")


def request_mode(mode, action, source="dash"):
    """Dash button -> queue a mode request for the loop (the only writer), then ask systemd to run the loop now.
    The loop validates mutual exclusion and writes the result to state.json['manual_mode_msg']. Never writes a device itself."""
    if action not in ("start", "cancel") or (action == "start" and mode not in MODE_NAMES):
        return {"ok": False, "reply": "bad mode request"}
    now = now_et()
    item = {"cmd": "mode_request", "tent": "4x4", "mode": mode if action == "start" else (mode or ""), "action": action,
            "id": uuid.uuid4().hex[:8], "requested": _iso(now), "expires": _iso(now + timedelta(minutes=10)), "source": source}
    enqueue(item)
    try:
        with open(DIR / "modes.log", "a") as f:
            f.write(f"{_iso(now)},press,{item['mode']},{item['id']},{action} from {source}\n")
    except Exception:
        pass
    _kick_loop(item["id"])
    return {"ok": True, "reply": f"{action} {mode or ''} requested; the loop applies it within seconds", "id": item["id"]}


def _kick_loop(req_id, tries=9):
    """Start tentai.service now (no-block) so the press does not wait for the 5 min timer; retry while a run is in flight."""
    import subprocess, threading, time

    def run():
        for _ in range(tries):
            if not any(i.get("id") == req_id for i in load_queue().get("items") or []):
                return
            try:
                subprocess.run(["systemctl", "--user", "start", "--no-block", "tentai.service"], timeout=10,
                               capture_output=True)
            except Exception:
                pass
            time.sleep(10)
    threading.Thread(target=run, name="mode-kick", daemon=True).start()


def mode_status():
    """Read-only view for the dash: active mode and countdown from state.json, plus pending (queued) requests."""
    now = now_et()
    st = _load_json(DIR / "state.json", {}) or {}
    ms = st.get("manual_mode") or None
    out = {"active": None, "pending": [], "last": st.get("manual_mode_last"), "msg": st.get("manual_mode_msg")}
    if ms:
        exp = _parse_dt(ms.get("expires"))
        out["active"] = {"mode": ms.get("mode"), "phase": ms.get("phase"), "id": ms.get("id"), "started": ms.get("started"),
                         "expires": ms.get("expires"), "remaining_s": max(0, int((exp - now).total_seconds())) if exp else 0,
                         "tripped": bool(ms.get("tripped")), "end_reason": ms.get("end_reason")}
    out["pending"] = [{"mode": i.get("mode"), "action": i.get("action"), "id": i.get("id")}
                      for i in peek_queue() if i.get("cmd") == "mode_request"]
    out["server_ts"] = _iso(now)
    return out


def peek_queue():
    now = now_et()
    out = []
    for i in load_queue().get("items") or []:
        exp = _parse_dt(i.get("expires"))
        if exp is None or now <= exp:
            out.append(i)
    return out


# ---------- parser ----------

_FORBIDDEN = re.compile(
    r"\b(heater|port\s*[1346]\b|dehumid|light\s*fan|port\s*1\b|port\s*3\b|port\s*4\b|port\s*6\b|"
    r"reboot|shutdown|snapshot|factory\s*reset)\b",
    re.I,
)

def _tent_in(text, default=None):
    t = text.lower()
    if "both" in t or "all tents" in t:
        return "both"
    if "4x4" in t or "4 x 4" in t or "flower tent" in t:
        return "4x4"
    if "2x2" in t or "2 x 2" in t or "veg tent" in t or "mother" in t:
        return "2x2"
    return default


def _minutes(text, default=PAUSE_MIN_DEFAULT):
    t = text.lower().replace("minutes", "min").replace("minute", "min").replace("hours", "hour")
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(min|hour|hr|h)\b", t)
    if m:
        v = float(m.group(1))
        if m.group(2) in ("hour", "hr", "h"):
            v *= 60
        return int(_clamp(v, 1, PAUSE_MIN_MAX))
    m = re.search(r"\b(?:pause|for)\s+(\d+(?:\.\d+)?)\b", t)
    if m:
        return int(_clamp(float(m.group(1)), 1, PAUSE_MIN_MAX))
    return default


def parse_command(text):
    """Parse a chat line into an allowlisted command dict, or an error."""
    raw = (text or "").strip()
    if not raw:
        return {"ok": False, "error": "Empty command. Type help for the list."}
    if len(raw) > 500:
        return {"ok": False, "error": "That message is too long."}
    low = raw.lower().strip()

    water = W.parse_chat(raw)
    if water is not None:
        return water

    if _FORBIDDEN.search(low) and not re.search(r"\b(status|explain|help)\b", low):
        return {"ok": False, "error": "I can't do that. The heater, lights, light fan, and dehumidifier are locked. Type help for what I can do."}

    if low in ("help", "?", "commands", "what can you do"):
        return {"ok": True, "name": "help"}

    if re.match(r"^(status|how(?:'s| is| are)?(?: it| the tents?)?|readings?)\b", low) or low in ("stat", "now"):
        return {"ok": True, "name": "status", "tent": _tent_in(low, "both")}

    if re.match(r"^(explain|why|last decision|what happened)\b", low) or "explain" in low:
        return {"ok": True, "name": "explain", "tent": _tent_in(low, "both")}

    if re.match(r"^(resume|unpause|continue)\b", low) or re.search(r"\bresume\b", low):
        tent = _tent_in(low, "both")
        who = "both"
        if re.search(r"\bhum|\bmist", low):
            who = "hum"
        elif re.search(r"\bfan\b", low):
            who = "fan"
        return {"ok": True, "name": "resume", "tent": tent, "who": who}

    if re.match(r"^pause\b", low) or re.search(r"\bpause\b", low):
        tent = _tent_in(low, "both")
        who = "both"
        if re.search(r"\bhum|\bmist", low):
            who = "hum"
        elif re.search(r"\bfan\b", low):
            who = "fan"
        return {"ok": True, "name": "pause", "tent": tent, "who": who, "minutes": _minutes(low)}

    if re.search(r"\b(clear|reset|remove)\b.*\b(hum|mist|target)", low):
        return {"ok": True, "name": "clear_hum_target"}

    if re.search(r"\b(stop|no)\b.*\b(mist|humid)", low) or low in ("hum off", "mist off", "stop mist"):
        return {"ok": True, "name": "set_hum_target", "rh": 0.0, "stop": True}

    m = re.search(
        r"(?:set|aim|target)?\s*(?:the\s+)?(?:2x2\s+)?(?:humidifier|hum|mist)\s+(?:rh\s+)?(?:target\s+)?(?:to\s+)?(\d+(?:\.\d+)?)\s*%?",
        low,
    )
    if m and re.search(r"hum|mist", low):
        rh = float(m.group(1))
        clamped = _clamp(rh, HUM_TARGET_MIN, HUM_TARGET_MAX)
        return {"ok": True, "name": "set_hum_target", "rh": clamped, "requested": rh, "clamped": clamped != rh}

    # fan set
    port = None
    tent = _tent_in(low)
    if re.search(r"\b(exhaust|inline|port\s*2)\b", low):
        tent = tent or "4x4"
        port = 2
    elif re.search(r"\b(canopy|circ|port\s*5)\b", low):
        tent = tent or "4x4"
        port = 5
    elif tent == "2x2" and re.search(r"\bfan\b", low):
        port = 1
    elif tent == "4x4" and re.search(r"\bfan\b", low):
        return {"ok": False, "error": "Say which 4x4 fan: exhaust (port 2) or canopy (port 5)."}

    m = re.search(r"\b(?:fan|exhaust|inline|canopy|level)\s+(?:to\s+|at\s+|level\s+)?(\d+(?:\.\d+)?)\b", low)
    if not m:
        m = re.search(r"\b(?:set|put|move)\b.*\b(?:to\s+)?(\d+(?:\.\d+)?)\b", low)
    if m and (port is not None or tent == "2x2"):
        if tent == "2x2":
            port = 1
        if tent is None or port is None:
            return {"ok": False, "error": "Say which tent and fan, for example: set 2x2 fan 3, or set 4x4 exhaust 6."}
        if tent == "4x4" and port not in (2, 5):
            return {"ok": False, "error": "I can only set 4x4 exhaust (port 2) or canopy (port 5)."}
        lo, hi = FAN_CLAMP[(tent, port)]
        req = float(m.group(1))
        level = int(round(_clamp(req, lo, hi)))
        return {"ok": True, "name": "set_fan", "tent": tent, "port": port, "level": level,
                "requested": req, "clamped": level != req, "lo": lo, "hi": hi}

    return {"ok": False, "error": "I didn't recognize that. Type help for the command list."}


def try_ollama_parse(text, timeout=12):
    """Map natural language to an allowlist command via local Ollama. Validated again in code."""
    import urllib.request
    schema = (
        'Return JSON only: {"cmd":"status|explain|help|pause|resume|set_fan|set_hum_target|clear_hum_target|stop_mist|water|water_list|reject",'
        '"tent":"4x4|2x2|both","who":"fan|hum|both","minutes":60,"fan":"exhaust|canopy|2x2","level":null,"rh":null}.'
        " reject if they ask to change the heater, lights, light fan, dehumidifier, ports 1/3/4/6, or anything else not on this list."
        " set_fan needs tent+fan+level. set_hum_target is 2x2 RH 50-62."
    )
    body = json.dumps({
        "model": "qwen3:8b",
        "stream": False,
        "format": "json",
        "options": {"temperature": 0, "num_predict": 200},
        "messages": [
            {"role": "system", "content": "You convert Owner's grow-tent chat into a strict allowlist command. " + schema},
            {"role": "user", "content": text},
        ],
    }).encode()
    req = urllib.request.Request("http://127.0.0.1:11434/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode())
    msg = (data.get("message") or {}).get("content") or data.get("response") or "{}"
    # strip thinking if present
    if "</think>" in msg:
        msg = msg.split("</think>", 1)[-1]
    d = json.loads(msg)
    cmd = str(d.get("cmd") or "reject").strip()
    if cmd == "reject":
        return {"ok": False, "error": "I can't do that. Type help for the command list."}
    # rebuild a phrase and re-parse with the regex allowlist
    tent = d.get("tent") or "both"
    if cmd == "status":
        return parse_command(f"status {tent}")
    if cmd == "explain":
        return parse_command(f"explain {tent}")
    if cmd == "help":
        return parse_command("help")
    if cmd == "water_list":
        return parse_command("last watering")
    if cmd == "water":
        tent = d.get("tent") or "4x4"
        vol = d.get("volume") or d.get("volume_ml") or ""
        kind = d.get("kind") or "water"
        return parse_command(f"{kind} {tent} {vol}")
    if cmd == "pause":
        mins = d.get("minutes") or PAUSE_MIN_DEFAULT
        who = d.get("who") or "both"
        return parse_command(f"pause {tent} {who} {mins} min")
    if cmd == "resume":
        who = d.get("who") or "both"
        return parse_command(f"resume {tent} {who}")
    if cmd == "clear_hum_target":
        return parse_command("clear 2x2 humidifier target")
    if cmd == "stop_mist":
        return parse_command("stop 2x2 mist")
    if cmd == "set_hum_target":
        rh = d.get("rh")
        if rh is None:
            return {"ok": False, "error": "Need an RH target, for example: set 2x2 humidifier target 55."}
        return parse_command(f"set 2x2 humidifier target {rh}")
    if cmd == "set_fan":
        fan = (d.get("fan") or "").lower()
        level = d.get("level")
        if level is None:
            return {"ok": False, "error": "Need a fan level."}
        if fan in ("2x2", "fan") or tent == "2x2":
            return parse_command(f"set 2x2 fan {level}")
        if fan in ("exhaust", "inline", "port2", "port 2"):
            return parse_command(f"set 4x4 exhaust {level}")
        if fan in ("canopy", "circ", "port5", "port 5"):
            return parse_command(f"set 4x4 canopy {level}")
        return {"ok": False, "error": "Say which fan: 2x2, 4x4 exhaust, or 4x4 canopy."}
    return {"ok": False, "error": "I didn't recognize that. Type help for the command list."}


def resolve_command(text, use_ollama=True):
    parsed = parse_command(text)
    if parsed.get("ok"):
        return parsed
    # only try the model when it looks like a sentence, not a typo of a known verb
    if use_ollama and len((text or "").split()) >= 3:
        try:
            return try_ollama_parse(text)
        except Exception:
            return parsed
    return parsed


# ---------- actions ----------

def log_chat(who, text, pid="dash"):
    import csv
    from zoneinfo import ZoneInfo
    new = not CHAT.exists()
    with open(CHAT, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts_local", "who", "pending_id", "text"])
        w.writerow([now_et().isoformat(timespec="seconds"), who, pid, text])


def _load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default if default is not None else {}


def _save_json(path, data):
    p = Path(path)
    raw = json.dumps(data)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix="." + p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(raw)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _pause_until(minutes):
    return now_et() + timedelta(minutes=int(minutes))


def do_pause(tent="both", who="both", minutes=PAUSE_MIN_DEFAULT):
    until = _pause_until(minutes)
    iso = until.isoformat()
    changed = []
    if tent in ("4x4", "both"):
        st = _load_json(DIR / "state.json", {})
        st["paused_until"] = iso
        _save_json(DIR / "state.json", st)
        changed.append("4x4")
        try:
            import loop as L
            L.live(f"PAUSED  4x4 AI paused {minutes:g} min from dashboard until {until.strftime('%H:%M')}")
        except Exception:
            pass
    if tent in ("2x2", "both"):
        st = _load_json(DIR / "state2x2.json", {})
        if who in ("fan", "both"):
            st["paused_until"] = iso
            changed.append("2x2 fan")
        if who in ("hum", "both"):
            st["paused_until_h"] = iso
            changed.append("2x2 humidifier")
        _save_json(DIR / "state2x2.json", st)
        try:
            import loop as L
            L.live(f"PAUSED  2x2 {who} AI paused {minutes:g} min from dashboard until {until.strftime('%H:%M')}")
        except Exception:
            pass
    return f"Paused {', '.join(changed)} until {until.strftime('%I:%M %p')} ET ({minutes:g} min). The loops will hold; no second writer was started."


def do_resume(tent="both", who="both"):
    changed = []
    if tent in ("4x4", "both"):
        st = _load_json(DIR / "state.json", {})
        if st.pop("paused_until", None) is not None:
            changed.append("4x4")
        _save_json(DIR / "state.json", st)
        try:
            import loop as L
            L.live("RESUMED  4x4 AI resumed from dashboard")
        except Exception:
            pass
    if tent in ("2x2", "both"):
        st = _load_json(DIR / "state2x2.json", {})
        if who in ("fan", "both") and st.pop("paused_until", None) is not None:
            changed.append("2x2 fan")
        if who in ("hum", "both") and st.pop("paused_until_h", None) is not None:
            changed.append("2x2 humidifier")
        _save_json(DIR / "state2x2.json", st)
        try:
            import loop as L
            L.live("RESUMED  2x2 AI resumed from dashboard")
        except Exception:
            pass
    if not changed:
        return "Nothing was paused."
    return "Resumed " + ", ".join(changed) + ". The next loop cycle will start deciding again."


def do_set_hum_target(rh, stop=False, requested=None, clamped=False):
    st = _load_json(DIR / "state2x2.json", {})
    if stop:
        st["dash_hum_target"] = 0.0
        st["dash_hum_until"] = (now_et() + timedelta(hours=12)).isoformat()
        _save_json(DIR / "state2x2.json", st)
        return "2x2 humidifier will not pulse until you set a new target or clear it. Existing safety rules still apply; the writer loop carries this out."
    st["dash_hum_target"] = float(rh)
    st["dash_hum_until"] = (now_et() + timedelta(hours=6)).isoformat()
    _save_json(DIR / "state2x2.json", st)
    note = f"2x2 humidifier target set to {rh:g}% RH"
    if clamped and requested is not None:
        note += f" (requested {requested:g}, clamped to the safe 50–62 range)"
    note += ". Pulses still follow the existing settle, rise-block, lights-off, and mist-stop rules. Effective pulse ceiling will not exceed the current safety cap (about 57%)."
    return note


def do_clear_hum_target():
    st = _load_json(DIR / "state2x2.json", {})
    st.pop("dash_hum_target", None)
    st.pop("dash_hum_until", None)
    _save_json(DIR / "state2x2.json", st)
    return "Cleared the dashboard humidifier target. The 2x2 loop is back to its normal pulse policy."


def do_set_fan(tent, port, level, requested=None, clamped=False, lo=None, hi=None):
    item = {
        "id": uuid.uuid4().hex[:8],
        "ts": _iso(now_et()),
        "expires": _iso(now_et() + timedelta(minutes=QUEUE_EXPIRE_MIN)),
        "cmd": "set_fan",
        "tent": tent,
        "port": int(port),
        "level": int(level),
        "source": "dashboard",
    }
    enqueue(item)
    if tent == "2x2":
        label = "2x2 fan"
    elif port == 2:
        label = "4x4 exhaust (port 2)"
    else:
        label = "4x4 canopy fan (port 5)"
    note = f"Queued {label} to level {int(level)}"
    if clamped and requested is not None:
        note += f" (requested {requested:g}, clamped to {lo:g}–{hi:g})"
    note += f". The sole writer loop will apply it on the next cycle (usually within 5 minutes). The command expires in {QUEUE_EXPIRE_MIN} minutes if it cannot be applied."
    return note


def _last_csv_rows(path, n=1):
    import csv
    p = Path(path)
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return rows[-n:]


def explain_last(tent="both"):
    parts = []
    if tent in ("4x4", "both"):
        rows = _last_csv_rows(DECISIONS, 1)
        if not rows:
            parts.append("No 4x4 decisions logged yet.")
        else:
            r = rows[0]
            parts.append(
                f"4x4 last decision at {r.get('ts_local')}: exhaust {r.get('p2_suggest')} "
                f"(would {r.get('p2_would_apply')}), canopy {r.get('p5_suggest')} "
                f"(would {r.get('p5_would_apply')}). Applied: {r.get('applied') or 'no'}. "
                f"Readings {r.get('temp_f')}F, RH {r.get('rh')}%, VPD {r.get('vpd')}, CO2 {r.get('co2')}. "
                f"Reason: {r.get('reason') or '(none)'}"
                + (f" Limits: {r.get('limit_notes')}" if r.get("limit_notes") else "")
            )
    if tent in ("2x2", "both"):
        rows = _last_csv_rows(DECISIONS2, 1)
        if not rows:
            parts.append("No 2x2 decisions logged yet.")
        else:
            r = rows[0]
            parts.append(
                f"2x2 last decision at {r.get('ts_local')}: fan {r.get('action')} "
                f"(setting {r.get('fan_setting')}, actual {r.get('fan_actual')}), "
                f"humidifier {r.get('hum_action')} (mist {r.get('hum_level')}"
                + (f", pulse {r.get('pulse_s')}s" if r.get("pulse_s") else "")
                + f"). Applied: {r.get('applied') or 'no'}. "
                f"Corrected {r.get('temp_f')}F, RH {r.get('rh')}%, VPD {r.get('vpd')}. "
                f"Reason: {r.get('reason') or '(none)'}"
                + (f" Hum: {r.get('hum_note')}" if r.get("hum_note") else "")
                + (f" Limits: {r.get('limit_notes')}" if r.get("limit_notes") else "")
            )
    return " ".join(parts) if parts else "No decisions found."


def _state(entity, states, default="unknown"):
    s = states.get(entity) or {}
    return s.get("state", default)


def _num(entity, states):
    try:
        return float((states.get(entity) or {}).get("state"))
    except (TypeError, ValueError):
        return None


def build_status(tent="both"):
    """Read-only status from HA plus local state. Never prints the token."""
    states = {}
    ha_ok = True
    try:
        import loop as L
        states = {s["entity_id"]: s for s in L.ha_get("/api/states")}
    except Exception as e:
        ha_ok = False
        err = type(e).__name__
    W = "grow_controller_4x4_"
    bits = []
    host = _state("input_text.tentai_active_host", states)
    cycle = _state("input_datetime.tentai_last_cycle", states)
    bits.append(f"Writer host: {host}. Last cycle: {cycle} ET.")
    st4 = _load_json(DIR / "state.json", {})
    st2 = _load_json(DIR / "state2x2.json", {})
    now = now_et()
    p4 = st4.get("paused_until")
    if p4 and _parse_dt(p4) and now < _parse_dt(p4):
        bits.append(f"4x4 AI is paused until {_parse_dt(p4).strftime('%I:%M %p')} ET.")
    p2 = st2.get("paused_until")
    ph = st2.get("paused_until_h")
    if p2 and _parse_dt(p2) and now < _parse_dt(p2):
        bits.append(f"2x2 fan AI is paused until {_parse_dt(p2).strftime('%I:%M %p')} ET.")
    if ph and _parse_dt(ph) and now < _parse_dt(ph):
        bits.append(f"2x2 humidifier AI is paused until {_parse_dt(ph).strftime('%I:%M %p')} ET.")
    if not ha_ok:
        bits.append(f"Home Assistant is unreachable right now ({err}). Using local logs only.")
        return " ".join(bits)

    if tent in ("4x4", "both"):
        t = _num(f"sensor.{W}probe_sensor_probe_temperature", states)
        rh = _num(f"sensor.{W}probe_sensor_probe_humidity", states)
        vpd = _num(f"sensor.{W}probe_sensor_probe_vpd", states)
        co2 = _num(f"sensor.{W}co2_light_sensor_co2", states)
        light = _num(f"sensor.{W}co2_light_sensor_light_level", states)
        p2l = _state(f"sensor.{W}port_2_current_power", states)
        p5l = _state(f"sensor.{W}port_5_current_power", states)
        heat = _state(f"binary_sensor.{W}port_3_state", states)
        stage = _state("sensor.tent_4x4_stage", states)
        days = _state("sensor.tent_4x4_days_in_stage", states)
        bits.append(
            f"4x4 ({stage}, day {days}): "
            f"{t:.1f}F, RH {rh:.0f}%, VPD {vpd:.2f}, CO2 {co2:.0f} ppm, light {light:g}/10, "
            f"exhaust {p2l}, canopy {p5l}, heater {'on' if heat=='on' else 'off'} (read-only)."
            if t is not None and rh is not None else
            f"4x4 ({stage}): probe unavailable."
        )
    if tent in ("2x2", "both"):
        t = _num("sensor.tent_2x2_temperature", states)
        rh = _num("sensor.tent_2x2_humidity", states)
        vpd = _num("sensor.tent_2x2_vpd", states)
        fan = _state("sensor.tent_2x2_fan_level", states)
        mist = _state("number.aerostream_h05_mist_level", states)
        conn = _state("binary_sensor.aerostream_h05_connected", states)
        water_warn = bool(((states.get("humidifier.aerostream_h05_humidifier") or {}).get("attributes") or {}).get("water_warning"))
        hb = _state("sensor.tent2x2_ai_heartbeat", states)
        stage = _state("sensor.tent_2x2_stage", states)
        # show corrected temp the AI uses
        off = -1.5
        try:
            off = float((_load_json(DIR / "tent2x2_config.json", {}) or {}).get("sensor_offsets", {}).get("tent_temp_f", -1.5) or 0)
        except Exception:
            pass
        tcorr = None if t is None else t + off
        water_s = ", water warning on" if water_warn else ""
        tgt = st2.get("dash_hum_target")
        tgt_s = f" Dashboard hum target {tgt:g}%." if tgt is not None else ""
        if t is not None and rh is not None:
            bits.append(
                f"2x2 ({stage}): probe {t:.1f}F (AI uses {tcorr:.1f}F), RH {rh:.0f}%, VPD {vpd:.2f}, "
                f"fan {fan}, mist {mist}, humidifier {'connected' if conn=='on' else 'not connected'}"
                f"{water_s}. Heartbeat {hb}.{tgt_s}"
            )
        else:
            bits.append(f"2x2 ({stage}): probe unavailable.{tgt_s}")
    q = peek_queue()
    if q:
        bits.append(f"{len(q)} dashboard command(s) waiting for the writer loop.")
    return " ".join(bits)


def handle_chat(text, use_ollama=True):
    """Parse, execute allowlisted action, log, return {ok, reply, command}."""
    log_chat("owner", text, "dash")
    parsed = resolve_command(text, use_ollama=use_ollama)
    if not parsed.get("ok"):
        reply = parsed.get("error") or "I didn't understand that."
        log_chat("ai", reply, "dash")
        return {"ok": False, "reply": reply, "command": None}
    name = parsed["name"]
    if name == "water":
        try:
            row = W.add_entry(
                tent=parsed.get("tent"), volume=parsed.get("volume"),
                kind=parsed.get("kind") or "water", when=parsed.get("when"),
                nutrients=parsed.get("nutrients") or "", dose=parsed.get("dose") or "",
                ph_in=parsed.get("ph_in") or "", ec_ppm_in=parsed.get("ec_ppm_in") or "",
                runoff_ml=parsed.get("runoff_ml") or "", runoff_ph=parsed.get("runoff_ph") or "",
                runoff_ec_ppm=parsed.get("runoff_ec_ppm") or "",
                notes=parsed.get("notes") or "", source="chat",
            )
            reply = W.format_reply(row)
        except ValueError as e:
            reply = str(e)
            log_chat("ai", reply, "dash")
            return {"ok": False, "reply": reply, "command": parsed}
    elif name == "water_list":
        reply = W.format_list(W.list_entries(parsed.get("n") or 10, parsed.get("tent")))
    elif name == "help":
        reply = COMMANDS_HELP
    elif name == "status":
        reply = build_status(parsed.get("tent") or "both")
    elif name == "explain":
        reply = explain_last(parsed.get("tent") or "both")
    elif name == "pause":
        reply = do_pause(parsed.get("tent") or "both", parsed.get("who") or "both", parsed.get("minutes") or PAUSE_MIN_DEFAULT)
    elif name == "resume":
        reply = do_resume(parsed.get("tent") or "both", parsed.get("who") or "both")
    elif name == "set_hum_target":
        reply = do_set_hum_target(parsed.get("rh", 0), stop=bool(parsed.get("stop")),
                                  requested=parsed.get("requested"), clamped=bool(parsed.get("clamped")))
    elif name == "clear_hum_target":
        reply = do_clear_hum_target()
    elif name == "set_fan":
        reply = do_set_fan(parsed["tent"], parsed["port"], parsed["level"],
                           requested=parsed.get("requested"), clamped=bool(parsed.get("clamped")),
                           lo=parsed.get("lo"), hi=parsed.get("hi"))
    else:
        reply = "I didn't recognize that. Type help for the command list."
        log_chat("ai", reply, "dash")
        return {"ok": False, "reply": reply, "command": parsed}
    log_chat("ai", reply, "dash")
    return {"ok": True, "reply": reply, "command": {k: v for k, v in parsed.items() if k != "ok"}}


# ---------- hooks used by the writer loops ----------

def attach_hum_target(st, now, c):
    """Copy a live dashboard RH target onto the in-memory 2x2 config. Never loosens safety caps."""
    tgt = st.get("dash_hum_target")
    until = _parse_dt(st.get("dash_hum_until"))
    if tgt is None or (until is not None and now > until):
        if tgt is not None and until is not None and now > until:
            st.pop("dash_hum_target", None)
            st.pop("dash_hum_until", None)
        c.pop("dash_hum_target", None)
        return None
    try:
        c["dash_hum_target"] = float(tgt)
        return c["dash_hum_target"]
    except (TypeError, ValueError):
        c.pop("dash_hum_target", None)
        return None


def apply_4x4_commands(st, r, now, can_apply=False, paused=False):
    """Apply queued 4x4 fan sets through loop.apply_change. Returns set of ports written."""
    import loop as L
    applied = set()
    if not can_apply:
        return applied
    due = take_due("4x4", now)
    for item in due:
        if item.get("cmd") != "set_fan":
            continue
        port = int(item.get("port") or 0)
        if port not in (2, 5) or port in getattr(L, "FORBIDDEN_PORTS", {1, 3, 4, 6}):
            L.live(f"DASH  rejected 4x4 port {port} (forbidden or unknown)")
            continue
        lo, hi = FAN_CLAMP[("4x4", port)]
        level = int(_clamp(int(item["level"]), lo, hi))
        cur = (r.get("ctl") or {}).get(port, {}).get("on_power")
        if cur is not None and abs(cur - level) < 0.01:
            L.live(f"DASH  4x4 port {port} already at {level:g}")
            applied.add(port)
            continue
        try:
            L.apply_change(port, level)
            try:
                L.verify_value(port, level)
            except Exception:
                pass
            st[f"last_change_p{port}"] = now.isoformat()
            applied.add(port)
            L.live(f"DASH  APPLIED 4x4 port {port} {cur} -> {level}")
            L.log_decision(ts_local=now.isoformat(timespec="seconds"), mode="dash-command",
                           period=r.get("period"), temp_f=r.get("t"), rh=r.get("rh"), vpd=r.get("vpd"),
                           co2=r.get("co2"), p2_suggest="hold" if port != 2 else "set",
                           p5_suggest="hold" if port != 5 else "set",
                           reason=f"dashboard set port {port} to {level}",
                           applied="yes", approved_by="dashboard")
        except Exception as e:
            L.live(f"DASH  4x4 port {port} write failed ({type(e).__name__})")
            # re-queue once
            item["expires"] = _iso(now + timedelta(minutes=10))
            enqueue(item)
    return applied


def apply_2x2_commands(st, r, now, c, can_apply=False, paused=False):
    """Apply queued 2x2 fan sets through tent2x2.apply_level. Returns True if a fan write happened or was already at target."""
    import tent2x2 as T
    import loop as L
    if not can_apply:
        return False
    due = take_due("2x2", now)
    did = False
    for item in due:
        if item.get("cmd") != "set_fan":
            continue
        lo, hi = c.get("level_min", 0), c.get("level_max", 10)
        lo, hi = int(lo), int(hi)
        level = int(_clamp(int(item["level"]), lo, hi))
        cur = r.get("setting")
        if cur is not None and abs(cur - level) < 0.01:
            T.live(f"DASH  2x2 fan already at {level:g}")
            did = True
            continue
        try:
            ok = bool(T.apply_level(level, c))
            try:
                ok = ok and T.verify_level(level)
            except Exception:
                pass
            if ok:
                T.record_change(st, "up" if (cur is None or level > cur) else "down", cur, level, now, "dashboard")
                T.live(f"DASH  APPLIED 2x2 fan {cur} -> {level}")
                did = True
            else:
                T.live("DASH  2x2 fan write not confirmed; will not retry this command")
        except Exception as e:
            T.live(f"DASH  2x2 fan write failed ({type(e).__name__})")
    return did


# ---------- read helpers for the web panel ----------

def read_csv_tail(path, n=150):
    import csv
    p = Path(path)
    if not p.exists():
        return [], []
    with p.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
        fields = list(rows[0].keys()) if rows else (f.fieldnames or [])
    return fields, rows[-n:]


def live_tail(n=120):
    p = DIR / "live.log"
    if not p.exists():
        return []
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []
    return lines[-n:]


def guard_events(n=80):
    import csv
    rows = []
    if GUARD_LOG.exists():
        try:
            with GUARD_LOG.open(newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
        except Exception:
            rows = []
    # also harvest GUARD lines from live.log
    for line in live_tail(400):
        if "GUARD" in line:
            rows.append({"ts_local": "", "source": "live.log", "action": "", "reason": line})
    return rows[-n:]


def log_guard_event(action, reason):
    import csv
    new = not GUARD_LOG.exists()
    with open(GUARD_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts_local", "action", "reason"])
        w.writerow([_iso(now_et()), action, reason])


def shadow_with_actual(n=200, horizon_min=25):
    """Join shadow predictions with later sampler actuals."""
    import csv
    fields, preds = read_csv_tail(PRED, n=max(n, 400))
    # load recent sample days
    samples = []
    if SAMPLES.exists():
        days = sorted(SAMPLES.glob("*.csv"))[-4:]
        for dp in days:
            try:
                with dp.open(newline="", encoding="utf-8") as f:
                    samples.extend(csv.DictReader(f))
            except Exception:
                continue
    def _sdt(row):
        return _parse_dt(row.get("ts_local_et") or row.get("ts_local") or row.get("ts"))
    # index samples by minute
    idx = {}
    for s in samples:
        dt = _sdt(s)
        if dt:
            idx[dt.replace(second=0, microsecond=0)] = s
    out = []
    for p in preds[-n:]:
        dt = _parse_dt(p.get("ts"))
        rec = dict(p)
        rec["actual_t"] = rec["actual_rh"] = rec["actual_vpd"] = None
        rec["err_t"] = rec["err_rh"] = rec["err_vpd"] = None
        rec["horizon_min"] = horizon_min
        if dt is not None:
            target = (dt + timedelta(minutes=horizon_min)).replace(second=0, microsecond=0)
            # nearest sample within 3 minutes
            hit = None
            for off in range(0, 4):
                for sign in (1, -1) if off else (1,):
                    hit = idx.get(target + timedelta(minutes=sign * off) if off else target)
                    if hit:
                        break
                if hit:
                    break
            tent = p.get("tent")
            if hit:
                if tent == "4x4":
                    at, arh, av = hit.get("t4_tent_temp_f"), hit.get("t4_tent_rh_pct"), hit.get("t4_tent_vpd_kpa")
                else:
                    at, arh, av = hit.get("t2_tent_temp_f"), hit.get("t2_tent_rh_pct"), hit.get("t2_tent_vpd_kpa")
                def f(x):
                    try:
                        return float(x)
                    except (TypeError, ValueError):
                        return None
                rec["actual_t"], rec["actual_rh"], rec["actual_vpd"] = f(at), f(arh), f(av)
                pt, pr, pv = f(p.get("pred_t")), f(p.get("pred_rh")), f(p.get("pred_vpd"))
                if rec["actual_t"] is not None and pt is not None:
                    rec["err_t"] = round(pt - rec["actual_t"], 3)
                if rec["actual_rh"] is not None and pr is not None:
                    rec["err_rh"] = round(pr - rec["actual_rh"], 3)
                if rec["actual_vpd"] is not None and pv is not None:
                    rec["err_vpd"] = round(pv - rec["actual_vpd"], 3)
        out.append(rec)
    return out


def chat_history(n=80):
    fields, rows = read_csv_tail(CHAT, n)
    return rows


def unit_status():
    import subprocess
    units = [
        "tentai.timer", "tentai.service",
        "tentai2x2.timer", "tentai2x2.service",
        "tentai2x2-guard.service",
        "tentai-listener.service",
        "tentai-sample.timer",
        "tentai-dash.service",
    ]
    out = []
    try:
        r = subprocess.run(
            ["systemctl", "--user", "show", "-p", "Id", "-p", "ActiveState", "-p", "SubState",
             "-p", "LastTriggerUSec", "-p", "Result", "--value", *units],
            capture_output=True, text=True, timeout=5,
        )
        # show without listed properties in a block is messy; use list-units instead
    except Exception:
        pass
    try:
        r = subprocess.run(
            ["systemctl", "--user", "is-active", *units],
            capture_output=True, text=True, timeout=5,
        )
        states = (r.stdout or "").splitlines()
        for u, s in zip(units, states + ["unknown"] * len(units)):
            out.append({"unit": u, "active": s})
    except Exception as e:
        out.append({"unit": "systemctl", "active": "error", "error": type(e).__name__})
    return out
