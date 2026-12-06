#!/usr/bin/env python3
"""Watering and feeding log for both tents.

Append-only CSV at ~/tentai/history/watering_log.csv.
Never writes tent ports, never talks to HA, never prints secrets.
CLI: tentwater (see --help). Also used by the dashboard and chat.
"""
from __future__ import annotations

import argparse
import csv
import fcntl
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path(os.path.expanduser("~/tentai"))
LOG = DIR / "history" / "watering_log.csv"
TZ = ZoneInfo("America/New_York")
UTC = __import__("datetime").timezone.utc

COLS = [
    "ts_utc", "ts_local_et", "tent", "kind", "volume_ml",
    "nutrients", "dose", "ph_in", "ec_ppm_in",
    "runoff_ml", "runoff_ph", "runoff_ec_ppm",
    "notes", "source",
]
KINDS = ("water", "feed")
TENTS = ("4x4", "2x2")


def now_et():
    return datetime.now(TZ)


def iso_utc(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_et(dt):
    return dt.astimezone(TZ).isoformat(timespec="seconds")


def parse_when(s, default=None):
    if s is None or str(s).strip() == "" or str(s).strip().lower() in ("now", "just now"):
        return default or now_et()
    s = str(s).strip()
    s = s.replace("Z", "+00:00")
    # datetime-local: 2026-11-30T16:30
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=TZ)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt
    except ValueError:
        pass
    # 4:15pm / 16:15
    m = re.search(r"\b(\d{1,2}):(\d{2})\s*(am|pm)?\b", s, re.I)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        ap = (m.group(3) or "").lower()
        if ap == "pm" and h < 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
        d = (default or now_et()).astimezone(TZ)
        return d.replace(hour=h, minute=mi, second=0, microsecond=0)
    raise ValueError(f"I couldn't parse the time {s!r}. Use 'now' or YYYY-MM-DD HH:MM.")


def parse_volume(s):
    """Return milliliters. Accepts 500, 500ml, 500 mL, 2L, 1.5 l, 2 liters."""
    if s is None or str(s).strip() == "":
        raise ValueError("Volume is required, for example 500ml or 2L.")
    t = str(s).strip().lower().replace("liters", "l").replace("liter", "l").replace("litres", "l").replace("litre", "l")
    t = t.replace("milliliters", "ml").replace("millilitres", "ml").replace("milliliter", "ml")
    t = t.replace(" ", "")
    m = re.fullmatch(r"([0-9]*\.?[0-9]+)(ml|l)?", t)
    if not m:
        raise ValueError(f"I couldn't parse the volume {s!r}. Try 500ml or 2L.")
    v = float(m.group(1))
    unit = m.group(2) or "ml"
    ml = v * 1000.0 if unit == "l" else v
    if ml <= 0 or ml > 200_000:
        raise ValueError("Volume looks out of range. Use milliliters or liters (max 200 L).")
    return int(round(ml)) if abs(ml - round(ml)) < 1e-6 else round(ml, 1)


def parse_num(s, lo, hi, name):
    if s is None or str(s).strip() == "":
        return ""
    try:
        v = float(str(s).strip())
    except ValueError:
        raise ValueError(f"{name} must be a number.")
    if v < lo or v > hi:
        raise ValueError(f"{name} looks out of range ({lo}–{hi}).")
    return v


def _norm_kind(s):
    t = (s or "").strip().lower()
    if t in ("water", "plain", "plain water", "h2o"):
        return "water"
    if t in ("feed", "nutrient", "nutrients", "feeding"):
        return "feed"
    raise ValueError("Kind must be water or feed.")


def _norm_tent(s):
    t = (s or "").strip().lower().replace(" ", "")
    if t in ("4x4", "4X4".lower(), "flower"):
        return "4x4"
    if t in ("2x2", "veg", "mother"):
        return "2x2"
    raise ValueError("Tent must be 4x4 or 2x2.")


def _cell(v):
    if v is None:
        return ""
    return v


def add_entry(tent, volume, kind="water", when=None, nutrients="", dose="",
              ph_in="", ec_ppm_in="", runoff_ml="", runoff_ph="", runoff_ec_ppm="",
              notes="", source="cli", log_path=None):
    tent = _norm_tent(tent)
    kind = _norm_kind(kind)
    volume_ml = parse_volume(volume)
    dt = parse_when(when, now_et()) if not isinstance(when, datetime) else when
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    ph = parse_num(ph_in, 0, 14, "pH in")
    ec = parse_num(ec_ppm_in, 0, 10000, "EC/PPM in")
    rml = parse_volume(runoff_ml) if str(runoff_ml or "").strip() else ""
    rph = parse_num(runoff_ph, 0, 14, "runoff pH")
    rec = parse_num(runoff_ec_ppm, 0, 10000, "runoff EC/PPM")
    notes = " ".join(str(notes or "").split())
    if len(notes) > 500:
        notes = notes[:500]
    nutrients = " ".join(str(nutrients or "").split())[:200]
    dose = " ".join(str(dose or "").split())[:200]
    row = {
        "ts_utc": iso_utc(dt),
        "ts_local_et": iso_et(dt),
        "tent": tent,
        "kind": kind,
        "volume_ml": volume_ml,
        "nutrients": nutrients,
        "dose": dose,
        "ph_in": ph,
        "ec_ppm_in": ec,
        "runoff_ml": rml,
        "runoff_ph": rph,
        "runoff_ec_ppm": rec,
        "notes": notes,
        "source": source or "cli",
    }
    path = Path(log_path) if log_path else LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {c: _cell(row.get(c, "")) for c in COLS}
    with open(path, "a", newline="", encoding="utf-8") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        new = f.tell() == 0 or path.stat().st_size == 0
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(line)
    return line


def load_entries(log_path=None):
    path = Path(log_path) if log_path else LOG
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        return list(csv.DictReader(f))


def list_entries(n=20, tent=None, log_path=None):
    rows = load_entries(log_path)
    if tent:
        tent = _norm_tent(tent)
        rows = [r for r in rows if r.get("tent") == tent]
    return rows[-n:]


def fmt_volume(ml):
    try:
        v = float(ml)
    except (TypeError, ValueError):
        return str(ml or "")
    if v >= 1000:
        q = v / 1000.0
        if abs(q - int(q)) < 1e-9:
            return f"{int(q)} L"
        return f"{q:g} L"
    if abs(v - int(v)) < 1e-9:
        return f"{int(v)} mL"
    return f"{v:g} mL"


def format_reply(row):
    kind = "feed" if row.get("kind") == "feed" else "plain water"
    bits = [f"Logged {fmt_volume(row.get('volume_ml'))} of {kind} on the {row.get('tent')} at {row.get('ts_local_et')}."]
    extra = []
    if row.get("nutrients"):
        extra.append(f"nutrients {row['nutrients']}")
    if row.get("dose"):
        extra.append(f"dose {row['dose']}")
    if row.get("ph_in") not in ("", None):
        extra.append(f"pH in {row['ph_in']}")
    if row.get("ec_ppm_in") not in ("", None):
        extra.append(f"EC/PPM in {row['ec_ppm_in']}")
    if row.get("runoff_ml") not in ("", None):
        extra.append(f"runoff {fmt_volume(row['runoff_ml'])}")
    if row.get("runoff_ph") not in ("", None):
        extra.append(f"runoff pH {row['runoff_ph']}")
    if row.get("runoff_ec_ppm") not in ("", None):
        extra.append(f"runoff EC {row['runoff_ec_ppm']}")
    if extra:
        bits.append(", ".join(extra) + ".")
    if row.get("notes"):
        bits.append("Note: " + row["notes"])
    return " ".join(bits)


def format_list(rows):
    if not rows:
        return "No watering or feeding entries yet."
    lines = []
    for r in rows:
        kind = r.get("kind") or "water"
        line = f"{r.get('ts_local_et')}  {r.get('tent')}  {kind}  {fmt_volume(r.get('volume_ml'))}"
        if r.get("nutrients"):
            line += f"  {r['nutrients']}"
        if r.get("notes"):
            line += f"  — {r['notes']}"
        lines.append(line)
    return "Recent watering / feeding:\n" + "\n".join(lines)


def parse_chat(text):
    """Parse a chat line. Returns a command dict or None if this is not a watering command."""
    raw = (text or "").strip()
    if not raw:
        return None
    low = raw.lower().strip()
    if re.match(r"^(last\s+)?(watering|feeding|water\s+log|feed\s+log)s?\s*$", low) or low in (
        "watering log", "feed log", "last watering", "last feed",
    ):
        tent = None
        if "4x4" in low:
            tent = "4x4"
        elif "2x2" in low:
            tent = "2x2"
        return {"ok": True, "name": "water_list", "tent": tent, "n": 10}
    if not re.match(r"^(?:log\s+)?(?:water|feed|watering|feeding)\b", low):
        return None
    kind = "feed" if re.match(r"^(?:log\s+)?(?:feed|feeding)\b", low) else "water"
    try:
        tent = None
        if re.search(r"\b4\s*x\s*4\b", low) or "flower tent" in low:
            tent = "4x4"
        elif re.search(r"\b2\s*x\s*2\b", low) or "veg tent" in low or "mother" in low:
            tent = "2x2"
        if not tent:
            return {"ok": False, "name": "water", "error": "Which tent? Try: water 4x4 2L"}
        vol_m = re.search(r"\b(\d+(?:\.\d+)?)\s*(ml|milliliters?|l|liters?|litres?)?\b", low)
        # Prefer a number next to ml/L; otherwise the first number after water/feed that isn't pH/EC
        if not vol_m or (vol_m and vol_m.group(2) is None and re.search(r"\bph\b|\bec\b|\bppm\b", low[vol_m.start():vol_m.start()+12])):
            vol_m = re.search(r"\b(\d+(?:\.\d+)?)\s*(ml|milliliters?|l|liters?|litres?)\b", low)
        if not vol_m:
            return {"ok": False, "name": "water", "error": "Tell me the volume, for example: water 4x4 2L or feed 2x2 500ml"}
        volume = vol_m.group(1) + (vol_m.group(2) or "ml")
        def after(label):
            m = re.search(rf"{label}\s+([^,;]+?)(?=\s+(?:pH|ph|EC|ec|PPM|ppm|runoff|notes?|dose|nutrients?|at)\b|$)", raw, re.I)
            return m.group(1).strip() if m else ""
        nutrients = after(r"nutrients?")
        dose = after(r"dose")
        notes = after(r"notes?")
        ph_in = ""
        m = re.search(r"\bpH(?:\s*in)?\s+(\d+(?:\.\d+)?)", raw, re.I)
        if m:
            ph_in = m.group(1)
        ec_in = ""
        m = re.search(r"\b(?:EC|PPM)(?:\s*in)?\s+(\d+(?:\.\d+)?)", raw, re.I)
        if m:
            ec_in = m.group(1)
        runoff_ml = ""
        m = re.search(r"\brunoff(?:\s+vol(?:ume)?)?\s+(\d+(?:\.\d+)?\s*(?:ml|l|liters?|litres?)?)", raw, re.I)
        if m:
            runoff_ml = m.group(1)
        runoff_ph = ""
        m = re.search(r"\brunoff\s+pH\s+(\d+(?:\.\d+)?)", raw, re.I)
        if m:
            runoff_ph = m.group(1)
        runoff_ec = ""
        m = re.search(r"\brunoff\s+(?:EC|PPM)\s+(\d+(?:\.\d+)?)", raw, re.I)
        if m:
            runoff_ec = m.group(1)
        when = None
        m = re.search(r"\bat\s+(.+)$", raw, re.I)
        if m and not re.search(r"\bnotes?\s+", m.group(1), re.I):
            try:
                when = parse_when(m.group(1))
            except ValueError:
                when = None
        return {
            "ok": True, "name": "water", "tent": tent, "kind": kind, "volume": volume,
            "when": when, "nutrients": nutrients, "dose": dose, "ph_in": ph_in,
            "ec_ppm_in": ec_in, "runoff_ml": runoff_ml, "runoff_ph": runoff_ph,
            "runoff_ec_ppm": runoff_ec, "notes": notes,
        }
    except ValueError as e:
        return {"ok": False, "name": "water", "error": str(e)}


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="tentwater",
        description="Log a watering or feeding for the 4x4 or 2x2. Appends history/watering_log.csv.",
    )
    ap.add_argument("--tent", "-t", help="4x4 or 2x2")
    ap.add_argument("--volume", "-v", help="Volume, e.g. 500ml or 2L")
    ap.add_argument("--kind", "-k", default="water", help="water or feed (default water)")
    ap.add_argument("--when", "-w", default="now", help="Time, default now. ET.")
    ap.add_argument("--nutrients", default="", help="Nutrient mix, free text")
    ap.add_argument("--dose", default="", help="Dose, free text")
    ap.add_argument("--ph-in", default="", dest="ph_in")
    ap.add_argument("--ec-in", default="", dest="ec_ppm_in", help="EC or PPM in")
    ap.add_argument("--runoff-ml", default="", dest="runoff_ml")
    ap.add_argument("--runoff-ph", default="", dest="runoff_ph")
    ap.add_argument("--runoff-ec", default="", dest="runoff_ec_ppm")
    ap.add_argument("--notes", "-n", default="")
    ap.add_argument("--list", "-l", action="store_true", help="Show recent entries")
    ap.add_argument("--count", type=int, default=20)
    args = ap.parse_args(argv)
    try:
        if args.list or not args.tent:
            if args.list or (not args.tent and not args.volume):
                tent = args.tent if args.tent else None
                print(format_list(list_entries(args.count, tent)))
                return 0
        row = add_entry(
            tent=args.tent, volume=args.volume, kind=args.kind, when=args.when,
            nutrients=args.nutrients, dose=args.dose, ph_in=args.ph_in,
            ec_ppm_in=args.ec_ppm_in, runoff_ml=args.runoff_ml, runoff_ph=args.runoff_ph,
            runoff_ec_ppm=args.runoff_ec_ppm, notes=args.notes, source="cli",
        )
        print(format_reply(row))
        return 0
    except (ValueError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
