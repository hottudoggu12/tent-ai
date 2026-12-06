#!/usr/bin/env python3
"""Live console for the tent AI. Run via watch.sh or the `tentwatch` command."""
import json, os, sys, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path.home() / "tentai"
LIVE = DIR / "live.log"
STATE = DIR / "state.json"
DECISIONS = DIR / "decisions.csv"
TZ = ZoneInfo("America/New_York")
RST, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
RED, GRN, YEL, MAG, CYN, WHT = "\033[31m", "\033[32m", "\033[33m", "\033[35m", "\033[36m", "\033[37m"

KEYS = (
    ("EXPIRED", RED), ("ERROR", RED), ("OVERRIDE", RED), ("rejected", RED), ("FAILED", RED),
    ("APPROVED", GRN), ("applied", GRN), ("(ok)", GRN), (" in range", GRN),
    ("(low)", YEL), ("(high)", RED),
    ("IGNORE", YEL), ("snoozed", YEL),
    ("AI thinking:", MAG), ("AI ANSWER", MAG), ("REASON", MAG),
    ("PUSH", CYN), ("REPLY", CYN), ("LISTENER", CYN),
    ("CYCLE", BOLD), ("RULE", WHT), ("DECISION", BOLD), ("LIMIT", YEL),
    ("PHONE", CYN),
)


def colorize(line):
    out = line
    for key, col in KEYS:
        if key in out:
            out = out.replace(key, f"{col}{key}{RST}")
    if len(line) >= 8 and line[2] == ":" and line[5] == ":":
        out = f"{DIM}{out[:8]}{RST}{out[8:]}"
    return out


def load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


def last_lines(n=40):
    if not LIVE.exists():
        return ["(no live.log yet, waiting for the next cycle)"]
    # efficient-ish tail
    data = [x for x in LIVE.read_text(encoding="utf-8", errors="replace").splitlines() if "  T2x2  " not in x]  # 4x4 view only (2x2 has tentwatch2)
    return data[-n:] if data else ["(live.log is empty)"]


def last_cycle(lines):
    for line in reversed(lines):
        if "  CYCLE  " in line or line[8:].lstrip().startswith("CYCLE"):
            return line
    return ""


def header():
    st = load_state()
    now = datetime.now(TZ).strftime("%a %I:%M:%S %p ET")
    cols = os.get_terminal_size().columns if sys.stdout.isatty() else 100
    pend = st.get("pending")
    if pend:
        ch = pend.get("changes") or {}
        bits = ", ".join(f"p{p} {v.get('action')} {v.get('from'):g}->{v.get('to'):g}" for p, v in ch.items())
        try:
            created = datetime.fromisoformat(pend["created"])
            left = 20 * 60 - (datetime.now(TZ) - created).total_seconds()
            age = f"{max(0, int(left//60))}m left" if left > 0 else "expired"
        except Exception:
            age = ""
        pstat = f"{RED}PENDING {pend.get('id')} {bits}  {age}{RST}"
    else:
        pstat = f"{GRN}no pending suggestion{RST}"
    mode = "apply (auto micro adjust)" if "TENTAI_MODE=apply" in (Path.home()/".config/systemd/user/tentai.service").read_text() else "suggest"
    pu = st.get("paused_until")
    try:
        if pu and datetime.now(TZ) < datetime.fromisoformat(pu):
            pstat += f"  {RED}AI PAUSED until {pu[11:16]}{RST}"
    except Exception:
        pass
    snooze = st.get("snooze_until")
    if snooze:
        try:
            if datetime.now(TZ) < datetime.fromisoformat(snooze):
                pstat += f"  {YEL}snoozed until {snooze[11:16]}{RST}"
        except Exception:
            pass
    lines = last_lines(80)
    cycle = last_cycle(lines)
    cycle_s = colorize(cycle) if cycle else f"{DIM}no cycle logged yet{RST}"
    bar = "─" * max(20, min(cols, 120))
    return "\n".join([
        f"{BOLD}Tent AI console{RST}   mode={CYN}{mode}{RST}   {now}",
        f"Last cycle: {cycle_s}",
        f"Pending:    {pstat}",
        f"Logs: {DIR}/decisions.csv    data: ~/tentlog/data    this view: {LIVE}",
        f"{DIM}Ctrl-C to close. The loop itself keeps running.{RST}",
        bar,
    ])


def main():
    LIVE.touch()
    print("\033[2J", end="")
    last = None
    try:
        while True:
            stamp = (LIVE.stat().st_mtime if LIVE.exists() else 0, STATE.stat().st_mtime if STATE.exists() else 0)
            if stamp != last:
                last = stamp
                rows = last_lines(max(12, (os.get_terminal_size().lines if sys.stdout.isatty() else 30) - 8))
                sys.stdout.write("\033[H\033[J")
                sys.stdout.write(header() + "\n")
                sys.stdout.write("\n".join(colorize(x) for x in rows) + "\n")
                sys.stdout.flush()
            time.sleep(0.4)
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
