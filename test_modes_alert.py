#!/usr/bin/env python3
"""climate_alert + manual modes: grace 0, 5 min sustain, urgent at RH >= 64 in spray/release mode, overdue-restore alert. Nothing is sent (dry)."""
import io, json, os, sys, tempfile, contextlib
from datetime import datetime, timedelta
from pathlib import Path
sys.path.insert(0, os.path.expanduser("~/tentai")); sys.path.insert(0, os.path.expanduser("~/tentai/tools"))
import climate_alert as CA
import manual_modes as MM
fails = 0
def check(n, c, d=""):
    global fails
    print(("OK  " if c else "FAIL"), n, d if not c else ""); fails += not c
T = Path(tempfile.mkdtemp(prefix="ca_sim_"))
CA.DIR = T; CA.STATE_PATH = T / "ca.json"; CA.LOG_PATH = T / "ca.log"; CA.STATE_DIR = T
json.dump(json.load(open(os.path.expanduser("~/tentai/tentai_config.json"))), open(T / "tentai_config.json", "w"))
(T / "stage_state.json").write_text((Path(os.path.expanduser("~/tentai/stage_state.json"))).read_text()); CA.STAGE_PATH = T / "stage_state.json"
now = datetime.now(MM.ET)
def set_mode(mode, minutes_left, phase="active"):
    json.dump({"manual_mode": {"id": "x", "mode": mode, "phase": phase, "started": now.isoformat(), "expires": (now + timedelta(minutes=minutes_left)).isoformat(), "saved": {}}}, open(T / "state.json", "w"))
def fake_states(rh, t=69.0, lights="off"):
    ts = now.isoformat()
    P = "grow_controller_4x4_"
    return {f"sensor.{P}probe_sensor_probe_temperature": {"state": str(t), "last_reported": ts}, f"sensor.{P}probe_sensor_probe_humidity": {"state": str(rh), "last_reported": ts},
            f"sensor.{P}probe_sensor_probe_vpd": {"state": "0.9", "last_reported": ts}, f"binary_sensor.{P}port_1_state": {"state": lights},
            "sensor.tent_2x2_temperature": {"state": "75", "last_reported": ts}, "sensor.tent_2x2_humidity": {"state": "65", "last_reported": ts}, "sensor.tent_2x2_vpd": {"state": "1.0", "last_reported": ts}}
def run(rh, **kw):
    CA.ha_states = lambda: fake_states(rh, **kw); CA.STATE_PATH.unlink(missing_ok=True)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        CA.main(["dry"])
    return buf.getvalue()
set_mode("spray", 60); o = run(65.0)
check("spray mode RH 65: urgent alert (dry) fires", "DRY would urgent: 4x4 RH 65% during spray mode" in o, o)
set_mode("release", 60); o = run(64.0)
check("release mode RH 64: urgent fires (>= 64)", "DRY would urgent" in o and "release" in o, o)
set_mode("spray", 60); o = run(63.0)
check("spray mode RH 63: no urgent (under 64)", "DRY would urgent" not in o, o)
set_mode("work", 20); o = run(66.0)
check("work mode: no spray urgent path", "DRY would urgent" not in o, o)
(T / "state.json").write_text("{}"); o = run(66.0)
check("no mode: no urgent from this path", "DRY would urgent" not in o, o)
set_mode("work", -15, "restoring"); o = run(58.0)
check("work mode 15 min past expiry and still not restored: urgent 'did not restore' alert", "did not restore" in o, o)
set_mode("work", -3, "restoring"); o = run(58.0)
check("3 min past expiry: not yet", "did not restore" not in o, o)
set_mode("spray", 60); st = CA.stage_targets("4x4")
check("stage_targets: spray mode sets grace 0 and carries the mode", st.get("spike_grace_min") == 0 and st.get("manual_mode", {}).get("mode") == "spray", st.get("manual_mode"))
print("FAILS:", fails); sys.exit(1 if fails else 0)
