#!/usr/bin/env python3
"""tentpause [hours] | tentresume | tentstatus | tentstage [4x4|2x2] [name]"""
import json, os, sys
from datetime import datetime, timedelta
sys.path.insert(0, os.path.expanduser("~/tentai"))
import loop as L
import stages
import tent2x2 as T

def _ha_states():
    try:
        return {s["entity_id"]: s for s in L.ha_get("/api/states")}
    except Exception:
        return None

def _set_ha(tent, stage):
    """If the input_select helper exists, update it. Never creates entities by default."""
    ent = stages.HA_ENTITIES[tent]
    states = _ha_states()
    if not states or ent not in states:
        return "no HA helper"
    try:
        L.ha_post("/api/services/input_select/select_option", {"entity_id": ent, "option": stage})
        return "HA helper updated"
    except Exception as e:
        return f"HA helper not updated ({type(e).__name__})"

def show_stage(tent):
    if tent == "4x4":
        cfg = L.load_ai_config()
        name = stages.resolve_name("4x4", cfg_stage=cfg.get("stage"), ha_states=_ha_states())
        cl = L._climate_from_stage(name)
    else:
        c = T.cfg()
        name = stages.resolve_name("2x2", cfg_stage=c.get("stage"), ha_states=_ha_states())
        cl = T.climate({**c, "stage": name})
    print(f"{tent} stage: {name}  ({cl.get('label', '')})")
    print(f"  day {cl['temp_day'][0]:g}-{cl['temp_day'][1]:g}F  night {cl['temp_night'][0]:g}-{cl['temp_night'][1]:g}F  "
          f"RH {cl['rh'][0]:g}-{cl['rh'][1]:g}  VPD {cl['vpd'][0]:g}-{cl['vpd'][1]:g}")
    return name

def set_stage(tent, name, started_on=None):
    import stage_io
    key = stages.normalize(name)
    if not key:
        print("unknown stage", name)
        print("options:", ", ".join(stages.names()))
        return 1
    if tent == "2x2":
        err = stage_io.blocked_2x2_stage(key)
        if err:
            print("2x2 not changed:", err)
            show_stage("2x2")
            return 1
        key = "veg"
        stg = T.save_stage(key)
        cl = T.climate(T.cfg())
        T.live(f"STAGE  2x2 stays veg / mother ({cl.get('label','')})")
        stage_io.set_stage("2x2", "veg", started_on, "user", T.cfg())
        stage_io.tick("2x2", T.cfg(), ha_post=L.ha_post, notify=None)
        ha = "HA sensors updated"
        print(f"2x2 is a permanent veg / mother tent. Stage stays veg. {ha}.")
        show_stage(tent)
        return 0
    stg, cl = L.apply_stage(key, persist=True)
    L.live(f"STAGE  4x4 set to {stg} ({cl['label']})")
    stage_io.set_stage("4x4", stg, started_on, "user", L.load_ai_config())
    stage_io.tick("4x4", L.load_ai_config(), ha_post=L.ha_post, notify=L.notify)
    ha = _set_ha(tent, stg)
    print(f"{tent} stage set to {stg}. {ha}.")
    show_stage(tent)
    return 0

cmd = os.path.basename(sys.argv[0])
args = sys.argv[1:]
# allow `python3 ctl.py stage ...` and the tentstage symlink/alias
if cmd == "ctl.py" and args and args[0] in ("pause", "resume", "status", "stage", "stages"):
    sub, args = args[0], args[1:]
    if sub in ("stage", "stages"):
        cmd = "tentstage"
    elif sub == "resume":
        cmd = "tentresume"
    elif sub == "pause":
        cmd = "tentpause"
    else:
        cmd = "tentstatus"

if "stage" in cmd:
    if args and args[0] in ("-h", "--help", "list"):
        for n in stages.names():
            if n == "current":
                print(f"{n:14} saved bands (legacy alias; 2x2 is permanent veg)")
            else:
                p = stages.profile(n)
                print(f"{p['name']:14} {p['label']}: day {p['temp_day'][0]:g}-{p['temp_day'][1]:g}F  "
                      f"night {p['temp_night'][0]:g}-{p['temp_night'][1]:g}F  RH {p['rh'][0]:g}-{p['rh'][1]:g}  "
                      f"VPD {p['vpd'][0]:g}-{p['vpd'][1]:g}")
        print("usage: tentstage              # show both tents")
        print("       tentstage 4x4 veg      # set the 4x4 stage")
        print("       tentstage 4x4 flower_1_4 2026-11-10  # set stage and start date")
        print("       tentstage 4x4 started 2026-11-10")
        print("       tentstage 2x2          # 2x2 is a permanent veg/mother tent")
        raise SystemExit(0)
    if not args:
        show_stage("4x4"); show_stage("2x2"); raise SystemExit(0)
    tent = args[0].lower()
    if tent in ("4x4", "2x2"):
        if len(args) == 1:
            show_stage(tent); raise SystemExit(0)
        if args[1] in ("started", "start", "from"):
            if len(args) < 3:
                print("usage: tentstage", tent, "started YYYY-MM-DD"); raise SystemExit(1)
            import stage_io
            try:
                stage_io.set_started_on(tent, args[2], "user", L.load_ai_config() if tent == "4x4" else T.cfg())
                stage_io.tick(tent, L.load_ai_config() if tent == "4x4" else T.cfg(), ha_post=L.ha_post, notify=None)
            except Exception as e:
                print("start date not set:", e); raise SystemExit(1)
            print(tent, "start date set to", args[2], "(source user)")
            show_stage(tent); raise SystemExit(0)
        started = args[2] if len(args) >= 3 else None
        raise SystemExit(set_stage(tent, args[1], started))
    print("usage: tentstage [4x4|2x2] [stage] [YYYY-MM-DD]"); raise SystemExit(1)
elif "resume" in cmd or (args and args[0] == "resume"):
    st, now = L.load_state(), datetime.now(L.TZ)
    st.pop("paused_until", None); L.save_state(st); L.live("RESUMED  AI resumed from terminal"); print("AI resumed")
elif "pause" in cmd or (args and args[0] == "pause"):
    st, now = L.load_state(), datetime.now(L.TZ)
    h = float(args[1] if args and args[0] == "pause" and len(args) > 1 else (args[0] if args and args[0] != "pause" else 1))
    # when invoked as tentpause 2, args[0] is 2 if we already stripped; handle both
    try:
        h = float(sys.argv[-1]) if sys.argv[-1].replace(".", "", 1).isdigit() else 1
        if "pause" not in cmd and not (args and args[0] == "pause"):
            h = 1
        if args and args[0] == "pause" and len(args) > 1:
            h = float(args[1])
        elif "pause" in cmd and args and args[0].replace(".", "", 1).isdigit():
            h = float(args[0])
    except Exception:
        h = 1
    st["paused_until"] = (now + timedelta(hours=h)).isoformat(); L.save_state(st)
    L.live(f"PAUSED  AI paused for {h:g}h from terminal"); print(f"AI paused until {st['paused_until'][11:16]}")
else:
    st, now = L.load_state(), datetime.now(L.TZ)
    p = st.get("paused_until"); print("mode", L.MODE, "| paused until", p if p and now < datetime.fromisoformat(p) else "no")
    print("4x4 stage", stages.resolve_name("4x4", cfg_stage=L.load_ai_config().get("stage")))
    print("2x2 stage", stages.resolve_name("2x2", cfg_stage=T.cfg().get("stage")))
