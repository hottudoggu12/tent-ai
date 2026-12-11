"""Phone page backend (/m). Reads existing dash data; writes only to the corrections
log, the existing pause/resume state, and the tentalert relay. No device writes."""
from __future__ import annotations

import json, subprocess, time
from pathlib import Path

import dash_cmd as D
import corrections as C

APP = Path.home() / "tentai"
W = "grow_controller_4x4_"
STEPIN_GAP_S = 300
STEPIN_FILE = APP / ".phone_stepin_last"
QUICK = {
    "too_humid": "Feels too humid (RH too high).",
    "too_dry": "Feels too dry (RH too low).",
    "too_cold": "Feels too cold (temp too low).",
    "too_hot": "Feels too hot (temp too high).",
}



def _soil_water_now(plant):
    """Per-plant water-now % from water_alert_config.json; flower default 38, veg 50."""
    try:
        import json
        from pathlib import Path
        cfg = json.loads((APP / "water_alert_config.json").read_text())
        for p in cfg.get("probes") or []:
            if p.get("plant") == plant and p.get("water_now_pct") is not None:
                return float(p["water_now_pct"])
    except Exception:
        pass
    return 38.0 if plant == "Plant A" else 50.0


def _f(states, e, nd=None):
    v = (states.get(e) or {}).get("state")
    try:
        x = float(v)
        return round(x, nd) if nd is not None else x
    except Exception:
        return None


def _targets(stage_state, tent):
    cl = (((stage_state.get("tents") or {}).get(tent) or {}).get("climate")) or {}
    out = {k: cl.get(k) for k in ("temp_day", "temp_night", "rh", "vpd", "rh_cap")}
    if tent == "4x4":
        # 2026-12-08 mite treatment: show the effective targets (self-expiring config override; stage_state is untouched)
        try:
            import stages as _stages
            eff, ov = _stages.effective_climate("4x4", dict(cl), D._load_json(APP / "tentai_config.json", {}))
            if ov is not None:
                out = {k: eff.get(k) for k in ("temp_day", "temp_night", "rh", "vpd", "rh_cap")}
                out["override"] = eff.get("treatment_override")
                out["override_expires"] = eff.get("treatment_override_expires")
                out["vpd_day"], out["vpd_night"] = eff.get("vpd_day"), eff.get("vpd_night")
        except Exception:
            pass
    return out


def _decision(path, tent):
    try:
        r = (D._last_csv_rows(path, 1) or [None])[0]
    except Exception:
        r = None
    if not r:
        return None
    if tent == "4x4":
        act = f"exhaust {r.get('p2_suggest')}, canopy {r.get('p5_suggest')}"
        extra = r.get("limit_notes") or ""
    else:
        act = f"fan {r.get('action')}, humidifier {r.get('hum_action')}"
        extra = r.get("hum_note") or r.get("limit_notes") or ""
    return {"ts": r.get("ts_local"), "action": act, "applied": r.get("applied"),
            "reason": (r.get("reason") or "")[:400], "note": extra[:240]}


def status(snap):
    """snap = server.snapshot() output."""
    E = {k: (v or {}).get("state") for k, v in (snap.get("entities") or {}).items()}
    st = {k: {"state": v} for k, v in E.items()}
    ss = D._load_json(APP / "stage_state.json", {})
    loc = snap.get("local") or {}
    try:
        off = float((D._load_json(APP / "tent2x2_config.json", {}).get("sensor_offsets") or {}).get("tent_temp_f", 0))
    except Exception:
        off = 0.0
    t2 = _f(st, "sensor.tent_2x2_temperature")
    t4 = {
        "temp": _f(st, f"sensor.{W}probe_sensor_probe_temperature", 1),
        "rh": _f(st, f"sensor.{W}probe_sensor_probe_humidity", 1),
        "vpd": _f(st, f"sensor.{W}probe_sensor_probe_vpd", 2),
        "exhaust_power": _f(st, f"sensor.{W}port_2_current_power"),
        "canopy_fan_power": _f(st, f"sensor.{W}port_5_current_power"),
        "heater": "ON" if E.get(f"binary_sensor.{W}port_3_state") == "on" else "off",
        "heater_power": _f(st, f"sensor.{W}port_3_current_power"),
        "stage": E.get("sensor.tent_4x4_stage"), "days": E.get("sensor.tent_4x4_days_in_stage"),
        "targets": _targets(ss, "4x4"), "paused_until": loc.get("paused_4x4"),
        "decision": _decision(D.DECISIONS, "4x4"),
        "soil": [{"id": 1, "plant": "Plant A", "moist": _f(st, "sensor.soil_probe_1_soil_moisture"),
                  "batt": _f(st, "sensor.soil_probe_1_battery")}],
    }
    t2d = {
        "temp": round(t2 + off, 1) if t2 is not None else None,
        "rh": _f(st, "sensor.tent_2x2_humidity", 1),
        "vpd": None,
        "fan_level": _f(st, "sensor.tent_2x2_fan_level"),
        "humidifier": E.get("humidifier.aerostream_h05_humidifier"),
        "mist_level": _f(st, "number.aerostream_h05_mist_level"),
        "water": E.get("sensor.aerostream_h05_water_level"),
        "stage": E.get("sensor.tent_2x2_stage"), "days": E.get("sensor.tent_2x2_days_in_stage"),
        "targets": _targets(ss, "2x2"),
        "paused_until": loc.get("paused_2x2"), "paused_hum_until": loc.get("paused_2x2_hum"),
        "decision": _decision(D.DECISIONS2, "2x2"),
        "soil": [{"id": 2, "plant": "Plant B", "moist": _f(st, "sensor.soil_probe_2_soil_moisture"),
                  "batt": _f(st, "sensor.soil_probe_2_battery")},
                 {"id": 3, "plant": "Plant C", "moist": _f(st, "sensor.soil_probe_3_soil_moisture"),
                  "batt": _f(st, "sensor.soil_probe_3_battery")}],
    }
    # corrected 2x2 VPD (same Magnus-Tetens the loop uses); fall back to last decision
    try:
        import math
        T = (t2d["temp"] - 32) / 1.8
        svp = 0.6108 * math.exp(17.27 * T / (T + 237.3))
        t2d["vpd"] = round(svp * (1 - t2d["rh"] / 100), 2)
    except Exception:
        pass
    hr = D.now_et().hour
    t4["night"] = 5 <= hr < 17      # 4x4 lights on 17:00-05:00
    t2d["night"] = hr >= 23 or hr < 5  # 2x2 lights on 05:00-23:00
    alerts = []
    fo = snap.get("failover") or {}
    for k in ("loop", "stepin", "autopilot"):
        v = fo.get(k) or {}
        if v.get("ok") is False or v.get("tone") in ("bad", "warn"):
            alerts.append(f"{k}: {v.get('label')} {v.get('detail') or ''}".strip()[:160])
    if (snap.get("entities") or {}).get("humidifier.aerostream_h05_humidifier", {}).get("water_warning"):
        alerts.append("2x2 humidifier water low")
    for t, d in (("4x4", t4), ("2x2", t2d)):
        for s in d["soil"]:
            thresh = _soil_water_now(s.get("plant"))
            if s["moist"] is None:
                alerts.append(f"{t} soil probe {s['id']} ({s['plant']}) unavailable")
            elif s["moist"] <= thresh:
                alerts.append(f"{t} soil probe {s['id']} ({s['plant']}) dry: {s['moist']:g}% (water at {thresh:g}%)")
            if s["batt"] is not None and s["batt"] < 20:
                alerts.append(f"soil probe {s['id']} battery {s['batt']:g}%")
    if not snap.get("ok", True):
        alerts.append("Home Assistant unreachable from dash")
    cyc = E.get("input_datetime.tentai_last_cycle")
    age = None
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(cyc.replace(" ", "T")).replace(tzinfo=D.now_et().tzinfo)
        age = round((D.now_et() - dt).total_seconds() / 60, 1)
    except Exception:
        pass
    last = (C.tail(1) or [None])[0]
    return {"ok": snap.get("ok"), "ts": snap.get("ts"), "t4": t4, "t2": t2d, "alerts": alerts,
            "last_cycle": cyc, "last_cycle_age_min": age, "writer_host": E.get("input_text.tentai_active_host"),
            "corrections": C.tail(8)[::-1], "stepin_wait_s": stepin_wait(), "last_correction": last,
            "mode": D.mode_status()}


def stepin_wait():
    try:
        return max(0, int(STEPIN_GAP_S - (time.time() - float(STEPIN_FILE.read_text()))))
    except Exception:
        return 0


def _tent(x):
    return x if x in ("4x4", "2x2", "both") else "both"


def correct(body):
    """body: {tent, quick|text}. Advisory log entry only."""
    tent = _tent(body.get("tent"))
    q = body.get("quick")
    if q:
        if q not in QUICK:
            return {"ok": False, "error": "unknown quick correction"}, 400
        kind, text = q, QUICK[q]
    else:
        text = C._clean(body.get("text"))
        if not text:
            return {"ok": False, "error": "empty"}, 400
        kind = "test" if text.startswith("TEST") else "note"
    if C.count_since(3600) >= 30:
        return {"ok": False, "error": "too many corrections this hour (30 max)"}, 429
    row = C.add(tent, kind, text)
    return {"ok": True, "row": row, "reply": f"Logged for {tent}. Advisory only: safety limits, caps and rate limits still decide."}, 200


def pause(body):
    tent = _tent(body.get("tent"))
    msg = D.do_pause(tent, "both", 60)
    C.add(tent, "pause", "Pause AI 1h (phone)")
    return {"ok": True, "reply": msg}, 200


def resume(body):
    tent = _tent(body.get("tent"))
    msg = D.do_resume(tent, "both")
    C.add(tent, "resume", "Resume AI (phone)")
    return {"ok": True, "reply": msg}, 200


def mode(body):
    """body: {action: start|cancel, mode: spray|release|work}. Queues a request for the tent AI loop (the only writer); never writes a device here."""
    action, m = body.get("action"), body.get("mode")
    if action not in ("start", "cancel"):
        return {"ok": False, "error": "unknown action"}, 400
    if action == "start" and m not in D.MODE_NAMES:
        return {"ok": False, "error": "unknown mode"}, 400
    cur = D.mode_status()
    if action == "start":
        if cur.get("active"):
            return {"ok": False, "error": f"{cur['active']['mode']} mode is already {cur['active']['phase']}; cancel it first"}, 409
        if any(q.get("action") == "start" for q in cur.get("pending") or []):
            return {"ok": False, "error": "another mode request is already waiting for the loop"}, 409
    elif not cur.get("active") and not cur.get("pending"):
        return {"ok": False, "error": "no mode is active"}, 409
    res = D.request_mode(m, action, source="dash")
    return {"ok": res.get("ok", False), "reply": res.get("reply"), "id": res.get("id")}, 200


def stepin(body, snap_summary=""):
    wait = stepin_wait()
    if wait > 0:
        return {"ok": False, "error": f"Already sent. Try again in {wait // 60}m {wait % 60}s.", "wait_s": wait}, 429
    note = C._clean(body.get("note"), 300)
    test = bool(body.get("test"))
    t = int(time.time())
    STEPIN_FILE.write_text(str(t))
    short = "Owner pressed step-in" + (": " + note[:60] if note else "")
    recent = [f"{r['ts'][11:16]} {r['tent']} {r['kind']}: {r['text']}" for r in C.tail(3)]
    lines = ["Owner pressed step-in on the phone page." + (f" Note: {note}" if note else ""), ""]
    if test:
        lines = ["TEST from phone page, no action needed.", ""]
    if snap_summary:
        lines += ["Live: " + snap_summary]
    if recent and not test:
        lines += ["Recent phone corrections (advisory): " + " | ".join(recent)]
    key = f"phone-stepin-{t}"
    short = "TEST from phone page, no action needed" if test else short
    before = _log_size()
    try:
        subprocess.run([str(Path.home() / ".local/bin/tentalert"), "send", "--key", key, "--sev", "warn",
                        "--short", short, "--body", "\n".join(lines)], capture_output=True, timeout=45)
    except Exception as e:
        return {"ok": False, "error": f"relay failed ({type(e).__name__})"}, 502
    res = _log_result(before, key)
    C.add("both", "stepin", ("TEST " if test else "") + (note or "(no note)") + f" -> {res}", source="phone")
    ok = res.startswith("sent")
    return {"ok": ok, "reply": ("Grok was notified (" + res + ")." if ok else "Relay did not confirm (" + res + "). It may be queued and will retry."),
            "result": res}, (200 if ok else 502)


_LOG = Path.home() / ".local/state/tentalert/tentalert.log"


def _log_size():
    try:
        return _LOG.stat().st_size
    except Exception:
        return 0


def _log_result(before, key):
    try:
        with _LOG.open("rb") as f:
            f.seek(before)
            new = f.read().decode(errors="replace")
        for ln in new.splitlines():
            if "sent webhook" in ln:
                return "sent webhook " + ln.split("sent webhook", 1)[1].split(":")[0].strip()
            if "webhook failed" in ln:
                return "webhook failed, queued"
            if "dedupe" in ln:
                return "deduped"
    except Exception:
        pass
    return "unknown"
