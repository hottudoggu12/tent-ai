#!/usr/bin/env python3
"""Climate out-of-band alerts to Grok Bot (tentalert responder webhook only, no phone push).

2026-12-07: HA's own tent automations (VPD out of range, RH high, day temp high) push straight
to Owner's phone, and the Pi tentalert range check only uses a wide safety envelope
(4x4 RH 35-70, temp 69-82, no VPD). Nothing told Grok when a tent sat outside its stage
targets. This read-only checker closes that gap.

- Reads HA sensors and the current stage targets (stage_state.json). Never writes devices.
- A tent is out of band when RH or VPD is outside its stage band (plus a small margin) or temp
  is outside the day/night temp band, for sustain_min minutes.
- Alert = tentalert deliver(sev="warn", channels=("webhook",)) -> Grok only.
  Reminder at most every remind_hours while still out. Recovery is log only.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = Path(os.path.expanduser("~"))
DIR = HOME / "tentai"
STATE_DIR = HOME / ".local/state/tentai"
STATE_PATH = STATE_DIR / "climate_alert.json"
LOG_PATH = STATE_DIR / "climate_alert.log"
STAGE_PATH = DIR / "stage_state.json"
TOKEN_PATH = HOME / ".config/tent/ha_token.txt"
HA_URLS = ["http://ha.example.lan", "http://ha-ts.example.lan"]
ET = ZoneInfo("America/New_York")

SUSTAIN_MIN = 15
REMIND_HOURS = 3
STALE_MIN = 15
MARGIN = {"rh": 2.0, "vpd": 0.05, "temp": 1.0}

TENTS = {
    "4x4": {
        "temp": "sensor.grow_controller_4x4_probe_sensor_probe_temperature",
        "rh": "sensor.grow_controller_4x4_probe_sensor_probe_humidity",
        "vpd": "sensor.grow_controller_4x4_probe_sensor_probe_vpd",
        "temp_offset_f": 0.0,
        "light": "binary_sensor.grow_controller_4x4_port_1_state",
        "actuators": {"exhaust p2": "number.grow_controller_4x4_port_2_on_power"},
    },
    "2x2": {
        "temp": "sensor.tent_2x2_temperature",
        "rh": "sensor.tent_2x2_humidity",
        "vpd": "sensor.tent_2x2_vpd",
        "temp_offset_f": -1.5,
        "light": None,
        "actuators": {"fan": "sensor.tent_2x2_fan_level"},
    },
}
FALLBACK = {
    "4x4": {"rh": [55, 65], "vpd": [1.1, 1.3], "temp_day": [76, 80], "temp_night": [70, 72]},
    "2x2": {"rh": [62, 70], "vpd": [0.9, 1.1], "temp_day": [75, 80], "temp_night": [70, 74]},
}


def ts() -> str:
    return datetime.now(ET).strftime("%Y-%m-%d %H:%M:%S EST")


def log(msg: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a") as f:
        f.write(f"{ts()} {msg}\n")


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def save_json(p: Path, d) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1))
    tmp.replace(p)


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def ha_states() -> dict:
    tok = TOKEN_PATH.read_text(encoding="utf-8-sig").strip()
    for base in HA_URLS:
        try:
            req = urllib.request.Request(base + "/api/states", headers={"Authorization": "Bearer " + tok})
            with urllib.request.urlopen(req, timeout=10) as r:
                return {e["entity_id"]: e for e in json.loads(r.read())}
        except Exception:
            continue
    raise RuntimeError("HA unreachable")


def age_min(ent: dict | None) -> float | None:
    if not ent:
        return None
    raw = ent.get("last_reported") or ent.get("last_updated")
    try:
        dt = datetime.fromisoformat(raw)
    except Exception:
        return None
    return (datetime.now(ET) - dt.astimezone(ET)).total_seconds() / 60


def vpd_kpa(tf: float, rh: float) -> float:
    tc = (tf - 32) * 5 / 9
    svp = 0.6108 * pow(2.718281828, 17.27 * tc / (tc + 237.3))
    return svp * (1 - rh / 100)


def stage_targets(tent: str) -> dict:
    st = load_json(STAGE_PATH, {})
    cl = ((st.get("tents") or {}).get(tent) or {}).get("climate") or {}
    out = dict(FALLBACK[tent])
    for k in ("rh", "vpd", "temp_day", "temp_night"):
        if isinstance(cl.get(k), list) and len(cl[k]) == 2:
            out[k] = cl[k]
    out["stage"] = ((st.get("tents") or {}).get(tent) or {}).get("stage")
    if tent == "4x4":
        # 2026-12-08 mite treatment: same effective targets as the loop (self-expiring config override; stage_state untouched)
        try:
            sys.path.insert(0, str(DIR))
            import stages as _stages
            eff, ov = _stages.effective_climate("4x4", out, load_json(DIR / "tentai_config.json", {}))
            if ov is not None:
                out = dict(eff, override=ov.get("name") or "treatment override")
                out["spike_grace_min"] = float(ov.get("spray_spike_grace_min") or 0)
        except Exception:
            pass
        mi = manual_mode_info()
        if mi and mi["active"] and mi["mode"] in ("spray", "release"):
            out["manual_mode"] = mi          # spray / release mode: no spike grace, shorter sustain, urgent RH alert
            out["spike_grace_min"] = 0.0
    return out


def manual_mode_info() -> dict | None:
    """2026-12-09: the active dash-started mode (state.json['manual_mode']) as {mode, cfg, expires, phase, expired_min}, or None. Read-only."""
    try:
        sys.path.insert(0, str(DIR))
        import manual_modes as MM
        ms = (load_json(DIR / "state.json", {}) or {}).get("manual_mode")
        if not ms:
            return None
        exp = MM.parse(ms.get("expires"))
        now = datetime.now(ET)
        return {"mode": ms.get("mode"), "phase": ms.get("phase"), "expires": ms.get("expires"), "id": ms.get("id"),
                "active": MM.is_active(ms, now), "overdue_min": ((now - exp).total_seconds() / 60) if exp else 0.0,
                "cfg": MM.cfg(load_json(DIR / "tentai_config.json", {}), ms.get("mode"))}
    except Exception:
        return None


def lights_on_2x2() -> bool:
    h = datetime.now(ET).hour
    return 5 <= h < 23


def evaluate(tent: str, states: dict, now_lights_on: bool | None) -> dict:
    cfg = TENTS[tent]
    tgt = stage_targets(tent)
    t_ent, h_ent, v_ent = states.get(cfg["temp"]), states.get(cfg["rh"]), states.get(cfg["vpd"])
    t = num(t_ent and t_ent.get("state"))
    rh = num(h_ent and h_ent.get("state"))
    if t is not None:
        t += cfg["temp_offset_f"]
    ages = [a for a in (age_min(t_ent), age_min(h_ent)) if a is not None]
    stale = t is None or rh is None or (ages and min(ages) > STALE_MIN)
    vpd = vpd_kpa(t, rh) if (t is not None and rh is not None) else num(v_ent and v_ent.get("state"))
    period = "day" if now_lights_on else "night"
    tb = tgt["temp_day"] if period == "day" else tgt["temp_night"]
    vb = tgt.get("vpd_day" if period == "day" else "vpd_night") or tgt["vpd"]
    why = []
    rh_high = False
    if not stale:
        if rh < tgt["rh"][0] - MARGIN["rh"]:
            why.append(f"RH {rh:.1f}% low (band {tgt['rh'][0]}-{tgt['rh'][1]})")
        elif rh > tgt["rh"][1] + MARGIN["rh"]:
            why.append(f"RH {rh:.1f}% high (band {tgt['rh'][0]}-{tgt['rh'][1]})")
            rh_high = True
        if vpd is not None and vpd > vb[1] + MARGIN["vpd"]:
            why.append(f"VPD {vpd:.2f} high (band {vb[0]}-{vb[1]})")
        elif vpd is not None and vpd < vb[0] - MARGIN["vpd"]:
            why.append(f"VPD {vpd:.2f} low (band {vb[0]}-{vb[1]})")
        if t < tb[0] - MARGIN["temp"]:
            why.append(f"temp {t:.1f}F low ({period} band {tb[0]}-{tb[1]})")
        elif t > tb[1] + MARGIN["temp"]:
            why.append(f"temp {t:.1f}F high ({period} band {tb[0]}-{tb[1]})")
    acts = []
    for name, eid in cfg["actuators"].items():
        e = states.get(eid)
        if e is not None:
            acts.append(f"{name}={e.get('state')}")
    # post-spray RH spike (treatment override, lights off): RH-high-only gets a longer grace before it is reported
    grace = 0.0
    if tgt.get("spike_grace_min") and period == "night" and rh_high and rh is not None and rh <= 74 \
            and all(w.startswith("RH") or (w.startswith("VPD") and " low" in w) for w in why):
        grace = float(tgt["spike_grace_min"])
    return {"stale": bool(stale), "why": why, "t": t, "rh": rh, "vpd": vpd, "stage": tgt.get("stage"),
            "period": period, "acts": acts, "grace_min": grace, "manual": tgt.get("manual_mode")}


def lights_on_4x4(states: dict) -> bool:
    e = states.get("binary_sensor.grow_controller_4x4_port_1_state")
    if e is not None and e.get("state") in ("on", "off"):
        return e.get("state") == "on"
    h = datetime.now(ET).hour
    return h >= 17 or h < 5


def send_urgent(short: str, body: str, key: str) -> str:
    """Urgent via the existing tentalert routing (webhook to Grok + ntfy phone push prio 5)."""
    from importlib.machinery import SourceFileLoader
    ta_path = HOME / ".local/bin/tentalert"
    if not ta_path.exists():
        ta_path = DIR / "tentalert-src/tentalert"
    ta = SourceFileLoader("tentalert_for_climate", str(ta_path)).load_module()
    ok = ta.deliver(ta.cfg(), "urgent", short, body, key=key)
    return "ok" if ok else "queued/failed"


def send_webhook(short: str, body: str, key: str, test: bool = False) -> str:
    from importlib.machinery import SourceFileLoader
    ta_path = HOME / ".local/bin/tentalert"
    if not ta_path.exists():
        ta_path = DIR / "tentalert-src/tentalert"
    ta = SourceFileLoader("tentalert_for_climate", str(ta_path)).load_module()
    ok = ta.deliver(ta.cfg(), "warn", short, body, key=key, channels=("webhook",), test=test)
    return "ok" if ok else "queued/failed"


def main(argv: list[str]) -> int:
    dry = "dry" in argv
    test = "test" in argv
    states = ha_states()
    st = load_json(STATE_PATH, {"tents": {}})
    now = time.time()
    lon = lights_on_4x4(states)
    report = []
    for tent in TENTS:
        ev = evaluate(tent, states, lon if tent == "4x4" else lights_on_2x2())
        rec = st["tents"].setdefault(tent, {"out_since": None, "alerted": False, "last_alert": 0})
        line = (f"{tent} ({ev['stage']}, {ev['period']}): T={ev['t'] if ev['t'] is None else round(ev['t'],1)}F "
                f"RH={ev['rh']}% VPD={ev['vpd'] if ev['vpd'] is None else round(ev['vpd'],2)} "
                f"{' '.join(ev['acts'])} -> {'stale' if ev['stale'] else ('; '.join(ev['why']) or 'in band')}")
        report.append(line)
        if ev["stale"]:
            continue
        man = ev.get("manual")
        if man and ev["rh"] is not None and ev["rh"] >= float(man["cfg"].get("urgent_rh", 64)):
            remind = float(man["cfg"].get("urgent_remind_min", 20)) * 60
            if now - rec.get("urgent_last", 0) >= remind:
                short = f"4x4 RH {ev['rh']:.0f}% during {man['mode']} mode"
                body = (f"4x4 RH {ev['rh']:.1f}% is at or over {man['cfg'].get('urgent_rh', 64)}% during {man['mode'].upper()} mode "
                        f"(T {ev['t']}F). Mode ends {man['expires']}. The loop is venting; check the tent.")
                if dry:
                    print("DRY would urgent:", short)
                else:
                    res = send_urgent(short, body, key=f"mode-rh-{tent}")
                    log(f"urgent {res}: {short}")
                    rec["urgent_last"] = now
        if tent == "4x4":
            mi = manual_mode_info()
            if mi and not mi["active"] and mi["overdue_min"] >= 10 and now - st.setdefault("mode_overdue", {}).get("last", 0) >= 3600:
                short = f"4x4 {mi['mode']} mode did not restore {mi['overdue_min']:.0f} min after expiry"
                body = (f"state.json still holds manual_mode {mi['mode']} phase {mi['phase']} (expired {mi['expires']}). "
                        "The loop should have restored the light/fans. Check tentai.service and the 4x4 light level.")
                if dry:
                    print("DRY would urgent:", short)
                else:
                    res = send_urgent(short, body, key="mode-overdue")
                    log(f"urgent {res}: {short}")
                    st["mode_overdue"]["last"] = now
        if ev["why"]:
            if not rec.get("out_since"):
                rec["out_since"] = now
            mins = (now - rec["out_since"]) / 60
            sustain = float(((ev.get("manual") or {}).get("cfg") or {}).get("alert_sustain_min", SUSTAIN_MIN)) if ev.get("manual") else SUSTAIN_MIN
            due = mins >= max(sustain, ev.get("grace_min") or 0) and (
                not rec.get("alerted") or now - rec.get("last_alert", 0) >= REMIND_HOURS * 3600)
            if due:
                short = f"{tent} climate out of band {mins:.0f} min"
                body = (f"{line}\nout of band since {datetime.fromtimestamp(rec['out_since'], ET):%H:%M} ET.\n"
                        "Routed to Grok only (no phone push). Check whether the AI loop is correcting it.")
                if dry:
                    print("DRY would webhook:", short)
                else:
                    res = send_webhook(short, body, key=f"climate-{tent}")
                    log(f"webhook {res}: {short}")
                    rec["alerted"] = True
                    rec["last_alert"] = now
        else:
            if rec.get("alerted"):
                log(f"{tent} climate back in band (recovery, log only)")
            rec["out_since"] = None
            rec["alerted"] = False
    if test and not dry:
        res = send_webhook("TEST climate alert path (ignore)",
                           "TEST from climate_alert.py on the grow rig. No action needed.\n" + "\n".join(report),
                           key="climate-test", test=True)
        print("test webhook:", res)
    if not dry:
        st["last_check"] = ts()
        save_json(STATE_PATH, st)
    print("\n".join(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
