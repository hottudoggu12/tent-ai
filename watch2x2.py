#!/usr/bin/env python3
"""Live console for the 2x2 starting tent (fan + humidifier AI). Run via watch2x2.sh or the `tentwatch2` command."""
import json, os, sys, time, urllib.request
from datetime import datetime
from pathlib import Path
import watch as W

STATE2 = W.DIR / "state2x2.json"
HA = os.environ.get("TENTAI_HA_URL", "http://ha.example.lan")
W.KEYS += (("T2x2", W.CYN), ("WATCHDOG", W.RED), ("SAFE", W.YEL), ("TAKEOVER", W.GRN), ("PAUSED", W.RED), ("STALE", W.RED), ("HUMIDIFIER", W.YEL), ("VERIFY", W.GRN), ("ACTION", W.GRN))


def ha(path):
    tok = (Path.home() / ".config/tent/ha_token.txt").read_text().strip()
    r = urllib.request.Request(HA + path, headers={"Authorization": "Bearer " + tok})
    return json.load(urllib.request.urlopen(r, timeout=5))


def lines2(n=40):
    if not W.LIVE.exists(): return ["(no live.log yet)"]
    d = [x for x in W.LIVE.read_text(encoding="utf-8", errors="replace").splitlines() if "  T2x2  " in x]
    return d[-n:] if d else ["(no 2x2 lines yet, waiting for the next cycle)"]


def band(v, lo, hi, fmt="{:.1f}"):
    if v is None: return f"{W.DIM}n/a{W.RST}"
    col = W.GRN if lo <= v <= hi else (W.YEL if (lo - 3 <= v <= hi + 3) else W.RED)
    return f"{col}{fmt.format(v)}{W.RST}"


def status():
    try:
        g = lambda e: ha("/api/states/" + e)
        num = lambda s: None if s["state"] in ("unavailable", "unknown") else float(s["state"])
        t, rh, vpd = num(g("sensor.tent_2x2_temperature")), num(g("sensor.tent_2x2_humidity")), num(g("sensor.tent_2x2_vpd"))
        fan_set, fan_now = g("number.tent_2x2_fan_level_setting")["state"], g("sensor.tent_2x2_fan_level")["state"]
        h = g("humidifier.aerostream_h05_humidifier"); mist = g("number.aerostream_h05_mist_level")["state"]
        own = g("sensor.aerostream_h05_probe_humidity")["state"]
        conn = g("binary_sensor.aerostream_h05_connected")["state"]
        water_warn = bool((h.get("attributes") or {}).get("water_warning"))
        hb = ha("/api/states/sensor.tent2x2_ai_heartbeat")["state"]
        age = (datetime.now(W.TZ) - datetime.fromisoformat(hb)).total_seconds() / 60
        hbs = f"{W.GRN if age < 8 else W.RED}{age:.0f}m ago{W.RST}"
    except Exception as e:
        return [f"{W.RED}live status unavailable: {type(e).__name__}{W.RST}"]
    day = 5 <= datetime.now(W.TZ).hour < 23
    tlo, thi = (75, 80) if day else (70, 74)
    hs = f"{h['state'].upper()} {h['attributes'].get('mode')}  mist {mist}  {'water warning ON  ' if water_warn else ''}cloud {'ok' if conn == 'on' else W.RED + 'OFFLINE' + W.RST}"
    return [f"Temp {band(t, tlo, thi)}F   RH {band(rh, 60, 70)}% (AC probe, the truth)   VPD {band(vpd, 0.8, 1.1, '{:.2f}')} kPa   [{'lights ON' if day else 'lights OFF'}]",
            f"Fan setting {fan_set}  actual {fan_now}   |   Humidifier {hs}   (its own RH {own}% ignored)",
            f"AI heartbeat {hbs}"]


def header():
    st = {}
    try: st = json.loads(STATE2.read_text())
    except Exception: pass
    now = datetime.now(W.TZ)
    paused = []
    for k, who in (("paused_until", "FAN"), ("paused_until_h", "HUMIDIFIER")):
        v = st.get(k)
        try:
            if v and now < datetime.fromisoformat(v): paused.append(f"{who} AI PAUSED until {v[11:16]}")
        except Exception: pass
    ps = f"{W.RED}{'; '.join(paused)}{W.RST}" if paused else f"{W.GRN}AI running (fan + humidifier){W.RST}"
    cols = os.get_terminal_size().columns if sys.stdout.isatty() else 100
    return "\n".join([f"{W.BOLD}Tent 2x2 console (starting tent){W.RST}   {now.strftime('%a %I:%M:%S %p ET')}   {ps}", *status(),
                      f"{W.DIM}Hard limits: mist off at RH>=70 (lights on) / 72, urgent push >75. Pause: python3 ~/tentai/tent2x2.py --pause 1   Resume: --resume  | Ctrl-C closes this view only{W.RST}",
                      "─" * max(20, min(cols, 120))])


def main():
    W.LIVE.touch(); print("\033[2J", end="")
    try:
        while True:
            rows = lines2(max(10, (os.get_terminal_size().lines if sys.stdout.isatty() else 30) - 9))
            sys.stdout.write("\033[H\033[J" + header() + "\n" + "\n".join(W.colorize(x) for x in rows) + "\n"); sys.stdout.flush()
            time.sleep(5)
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
