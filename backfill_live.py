#!/usr/bin/env python3
"""Backfill live.log from the last ~10 rows of decisions.csv if live.log is new/empty of history."""
import csv, os
from pathlib import Path

DIR = Path.home() / "tentai"
DEC, LIVE = DIR / "decisions.csv", DIR / "live.log"

def fmt(r):
    ts = (r.get("ts_local") or "")[11:19]
    bits = [f"{ts}  HISTORY  {r.get('mode')} {r.get('period')}  "
            f"T={r.get('temp_f')}F  RH={r.get('rh')}  VPD={r.get('vpd')}  "
            f"p2 {r.get('p2_mode')} set={r.get('p2_on_power')} now={r.get('p2_cur_power')}  "
            f"p5 {r.get('p5_mode')} set={r.get('p5_on_power')} now={r.get('p5_cur_power')}"]
    bits.append(f"{ts}  HISTORY  suggest p2={r.get('p2_suggest')} p5={r.get('p5_suggest')}  "
                f"would p2={r.get('p2_would_apply')} p5={r.get('p5_would_apply')}  "
                f"reason: {r.get('reason')}")
    notes = r.get("limit_notes") or ""
    if notes:
        bits.append(f"{ts}  HISTORY  notes: {notes}")
    if r.get("applied") == "yes":
        bits.append(f"{ts}  HISTORY  APPLIED approved_by={r.get('approved_by')}")
    return bits

def main():
    if not DEC.exists():
        return
    rows = list(csv.DictReader(DEC.open()))
    take = rows[-10:]
    existing = LIVE.read_text() if LIVE.exists() else ""
    if "HISTORY" in existing:
        print("live.log already has history, not backfilling")
        return
    block = [f"-------- backfill of last {len(take)} decisions --------"]
    for r in take:
        block.extend(fmt(r))
    block.append("-------- end backfill --------")
    text = "\n".join(block) + "\n"
    if existing:
        LIVE.write_text(text + existing)
    else:
        LIVE.write_text(text)
    print(f"backfilled {len(take)} decisions")

if __name__ == "__main__":
    main()
