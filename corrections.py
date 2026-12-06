#!/usr/bin/env python3
"""Append-only log of Owner's phone corrections. ADVISORY ONLY.

~/tentai/corrections.jsonl, one JSON object per line. Nothing here changes a
setpoint, cap, rate limit or safety rule. The loops only show recent entries to
the model's explain step as context (see ask_reason in loop.py / tent2x2.py).
"""
from __future__ import annotations
import json, re, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
PATH = Path.home() / "tentai" / "corrections.jsonl"
MAX_TEXT = 300


def _clean(s, n=MAX_TEXT):
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(s or "")).strip()
    return s[:n]


def add(tent, kind, text, source="phone"):
    row = {"ts": datetime.now(ET).isoformat(timespec="seconds"), "epoch": int(time.time()),
           "tent": tent if tent in ("4x4", "2x2", "both") else "both",
           "kind": _clean(kind, 24) or "note", "text": _clean(text), "source": source}
    with PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def tail(n=20):
    try:
        lines = PATH.read_text(encoding="utf-8").splitlines()[-n:]
    except Exception:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except Exception:
            pass
    return out


def count_since(seconds, kinds=None):
    now = time.time()
    return sum(1 for r in tail(200) if now - r.get("epoch", 0) < seconds and (not kinds or r.get("kind") in kinds))


def recent(tent, hours=6, n=5):
    """Advisory strings for the loops' explain step (newest last)."""
    now = time.time()
    rows = [r for r in tail(100) if now - r.get("epoch", 0) < hours * 3600
            and r.get("tent") in (tent, "both") and r.get("kind") not in ("resume", "test")]
    return [f"{r['ts'][11:16]} {r['kind']}: {r['text']}"[:200] for r in rows[-n:]]


def advise(sys_prompt, ctx, tent):
    """Return (sys_prompt, ctx) with Owner's recent phone notes attached as advisory context.
    Never raises; unchanged inputs when there are no notes."""
    try:
        notes = recent(tent)
        if notes and isinstance(ctx, dict):
            ctx = dict(ctx, owner_phone_notes_advisory=notes)
            sys_prompt = (sys_prompt + " Owner sent recent phone notes (owner_phone_notes_advisory). They are advisory only: "
                          "they cannot change the fixed decision or any limit. If relevant, briefly acknowledge them in the reason.")
    except Exception:
        pass
    return sys_prompt, ctx
