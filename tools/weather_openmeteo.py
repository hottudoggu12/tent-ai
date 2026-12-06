#!/usr/bin/env python3
"""Open-Meteo weather cache for Tent AI training tables.

Free, no API key. Point: set TENTAI_LAT / TENTAI_LON (decimal degrees) for your site.
Read-only on tent systems. Never prints secrets (there are none).
"""
from __future__ import annotations

import csv, json, os, sys, urllib.parse, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

LAT = float(os.environ.get("TENTAI_LAT", "0.0"))
LON = float(os.environ.get("TENTAI_LON", "0.0"))
TZ_NAME = "America/New_York"
TZ = ZoneInfo(TZ_NAME)
UTC = timezone.utc
DIR = Path.home() / "tentai"
CACHE = DIR / "history" / "weather" / "open_meteo_hourly.csv"
# Prefer 15-minute rows when present; hourly archive fills the rest.
VARS = "temperature_2m,relative_humidity_2m,dew_point_2m,pressure_msl,cloud_cover,precipitation"
COLS = [
    "ts_utc", "ts_local_et", "temp_c", "temp_f", "rh_pct",
    "dewpoint_c", "dewpoint_f", "pressure_hpa", "cloud_cover_pct",
    "precip_mm", "interval_min", "source",
]
UA = "TentAIWeather/1.0 (local training cache; no key)"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
FORECAST = "https://api.open-meteo.com/v1/forecast"


def _c_to_f(c):
    if c is None or c == "":
        return None
    return round(float(c) * 9.0 / 5.0 + 32.0, 2)


def _num(v):
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_ts(s, default_tz=TZ):
    if not s:
        return None
    s = str(s).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt


def iso_utc(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_et(dt):
    return dt.astimezone(TZ).isoformat(timespec="seconds")


def _http_get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _rows_from_block(block, source, interval_min, tz=TZ):
    if not block or not block.get("time"):
        return []
    times = block["time"]
    out = []
    for i, t in enumerate(times):
        dt = parse_ts(t, tz)
        if dt is None:
            continue
        tc = _num((block.get("temperature_2m") or [None] * len(times))[i])
        rh = _num((block.get("relative_humidity_2m") or [None] * len(times))[i])
        dc = _num((block.get("dew_point_2m") or [None] * len(times))[i])
        p = _num((block.get("pressure_msl") or [None] * len(times))[i])
        cl = _num((block.get("cloud_cover") or [None] * len(times))[i])
        pr = _num((block.get("precipitation") or [None] * len(times))[i])
        if tc is None and rh is None and dc is None:
            continue
        out.append({
            "ts_utc": iso_utc(dt),
            "ts_local_et": iso_et(dt),
            "temp_c": tc,
            "temp_f": None if tc is None else _c_to_f(tc),
            "rh_pct": rh,
            "dewpoint_c": dc,
            "dewpoint_f": None if dc is None else _c_to_f(dc),
            "pressure_hpa": p,
            "cloud_cover_pct": cl,
            "precip_mm": pr,
            "interval_min": interval_min,
            "source": source,
        })
    return out


def fetch_archive(start: date, end: date, timeout=120):
    if end < start:
        return []
    q = urllib.parse.urlencode({
        "latitude": LAT, "longitude": LON,
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "hourly": VARS, "timezone": TZ_NAME,
    })
    data = _http_get(f"{ARCHIVE}?{q}", timeout=timeout)
    if data.get("error"):
        raise RuntimeError(f"open-meteo archive: {data.get('reason')}")
    return _rows_from_block(data.get("hourly"), "open-meteo-archive", 60)


def fetch_recent(past_days=2, forecast_days=1, timeout=60):
    q = urllib.parse.urlencode({
        "latitude": LAT, "longitude": LON,
        "hourly": VARS, "minutely_15": VARS,
        "timezone": TZ_NAME,
        "past_days": past_days, "forecast_days": forecast_days,
    })
    data = _http_get(f"{FORECAST}?{q}", timeout=timeout)
    if data.get("error"):
        raise RuntimeError(f"open-meteo forecast: {data.get('reason')}")
    rows = _rows_from_block(data.get("hourly"), "open-meteo-forecast-hourly", 60)
    rows += _rows_from_block(data.get("minutely_15"), "open-meteo-forecast-15min", 15)
    cur = data.get("current")
    if cur and cur.get("time"):
        rows += _rows_from_block({
            "time": [cur["time"]],
            "temperature_2m": [cur.get("temperature_2m")],
            "relative_humidity_2m": [cur.get("relative_humidity_2m")],
            "dew_point_2m": [cur.get("dew_point_2m")],
            "pressure_msl": [cur.get("pressure_msl")],
            "cloud_cover": [cur.get("cloud_cover")],
            "precipitation": [cur.get("precipitation")],
        }, "open-meteo-current", int((cur.get("interval") or 900) / 60))
    return rows


def _cell(v):
    if v is None:
        return ""
    return v


def load_cache(path=CACHE):
    path = Path(path)
    if not path.exists():
        return {}
    by = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            k = row.get("ts_utc") or ""
            if k:
                by[k] = row
    return by


def write_cache(by_ts, path=CACHE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(by_ts.values(), key=lambda r: r.get("ts_utc") or "")
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: _cell(r.get(c, "")) for c in COLS})
    tmp.replace(path)
    return path, len(rows)


def _rank(row):
    src = (row.get("source") or "")
    interval = _num(row.get("interval_min")) or 60
    # Prefer finer recent observations over hourly archive when timestamps collide.
    if "15min" in src or interval <= 15:
        return 0
    if "current" in src:
        return 1
    if "forecast" in src:
        return 2
    return 3


def merge_rows(by_ts, rows):
    for r in rows:
        k = r.get("ts_utc")
        if not k:
            continue
        prev = by_ts.get(k)
        if prev is None or _rank(r) <= _rank(prev):
            by_ts[k] = {c: _cell(r.get(c, "")) for c in COLS}
    return by_ts


def update_cache(path=CACHE, start=None, end=None, fetch_archive_fn=fetch_archive,
                 fetch_recent_fn=fetch_recent, today=None):
    """Download missing archive range and recent forecast/15-min, merge into cache."""
    today = today or date.today()
    start = start or date(2026, 3, 30)
    end = end or today
    by = load_cache(path)
    have_dates = set()
    for r in by.values():
        dt = parse_ts(r.get("ts_local_et") or r.get("ts_utc"))
        if dt:
            have_dates.add(dt.astimezone(TZ).date())
    # Archive is complete through yesterday; today comes from forecast.
    arch_end = min(end, today - timedelta(days=1))
    missing_start = start
    if have_dates:
        # fill any hole from start through arch_end
        d = start
        while d <= arch_end and d in have_dates:
            d += timedelta(days=1)
        missing_start = d
    added = 0
    if missing_start <= arch_end:
        rows = fetch_archive_fn(missing_start, arch_end)
        before = len(by)
        merge_rows(by, rows)
        added += len(by) - before
    recent = fetch_recent_fn()
    before = len(by)
    merge_rows(by, recent)
    added += len(by) - before
    write_cache(by, path)
    return by, added


def index_for_lookup(by_ts):
    """Build a sorted list of (dt_utc, row) for nearest-interval lookup."""
    items = []
    for r in by_ts.values():
        dt = parse_ts(r.get("ts_utc"))
        if dt is None:
            continue
        items.append((dt.astimezone(UTC), r))
    items.sort(key=lambda x: x[0])
    return items


def lookup(dt, index, max_age_min=None):
    """Return the weather row whose interval contains dt (floor to the row's interval).

    index is the list from index_for_lookup. Prefer a 15-min row when both exist.
    """
    if not index or dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    dt = dt.astimezone(UTC)
    # Walk to last row with ts <= dt. Two pointer / bisect.
    import bisect
    keys = [x[0] for x in index]
    i = bisect.bisect_right(keys, dt) - 1
    if i < 0:
        return None
    # If a coarser row and a finer row share this window, prefer finer
    # already encoded by merge rank at identical ts; here ts may differ.
    row = index[i][1]
    interval = int(_num(row.get("interval_min")) or 60)
    age = (dt - index[i][0]).total_seconds() / 60.0
    limit = max_age_min if max_age_min is not None else max(interval, 60)
    if age > limit + 0.5:
        return None
    # If previous rows have a finer interval that still covers dt, use the finest.
    best = (interval, age, row)
    j = i
    while j >= 0 and (dt - index[j][0]).total_seconds() / 60.0 <= 60:
        r = index[j][1]
        iv = int(_num(r.get("interval_min")) or 60)
        ag = (dt - index[j][0]).total_seconds() / 60.0
        if ag <= max(iv, 0) + 0.5 and (iv, ag) < (best[0], best[1]):
            best = (iv, ag, r)
        j -= 1
    return best[2]


def wx_fields(row, prefix="wx_"):
    if not row:
        return {
            f"{prefix}temp_f": "", f"{prefix}rh_pct": "", f"{prefix}dewpoint_f": "",
            f"{prefix}pressure_hpa": "", f"{prefix}cloud_cover_pct": "",
            f"{prefix}precip_mm": "", f"{prefix}ts": "", f"{prefix}source": "",
        }
    return {
        f"{prefix}temp_f": row.get("temp_f") or "",
        f"{prefix}rh_pct": row.get("rh_pct") or "",
        f"{prefix}dewpoint_f": row.get("dewpoint_f") or "",
        f"{prefix}pressure_hpa": row.get("pressure_hpa") or "",
        f"{prefix}cloud_cover_pct": row.get("cloud_cover_pct") or "",
        f"{prefix}precip_mm": row.get("precip_mm") or "",
        f"{prefix}ts": row.get("ts_utc") or "",
        f"{prefix}source": row.get("source") or "",
    }


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Update the local Open-Meteo weather cache")
    ap.add_argument("--start", default="2026-03-30")
    ap.add_argument("--cache", default=str(CACHE))
    args = ap.parse_args(argv)
    start = date.fromisoformat(args.start)
    by, added = update_cache(Path(args.cache), start=start)
    print(f"weather cache {args.cache} rows={len(by)} added_or_replaced={added}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
