#!/usr/bin/env python3
"""Build/refresh the 'Grow Tents' HA dashboard (read-only display, new dashboard only).
Re-run any time (e.g. after stage sensors appear): python3 ~/tentai/tools/build_dashboard.py"""
import asyncio, json, os, re, sys, urllib.request, websockets
TOKEN = open(os.path.expanduser("~/.config/tent/ha_token.txt")).read().strip()
BASE = os.environ.get("TENTAI_HA_URL", "http://ha.example.lan")
URL_CANDIDATES = ["tents", "grow-tents"]   # HA requires a hyphen in url_path, so 'tents' is tried first, then fallback
TITLE = "Grow Tents"
req = urllib.request.Request(BASE + "/api/states", headers={"Authorization": "Bearer " + TOKEN})
STATES = {s["entity_id"]: s for s in json.load(urllib.request.urlopen(req))}
has = lambda e: e in STATES
W = "grow_controller_4x4_"

def row(e, name=None, icon=None):
    d = {"type": "simple-entity", "entity": e}   # simple-entity = read-only display, no toggles/sliders
    if name: d["name"] = name
    if icon: d["icon"] = icon
    return d

def gauge(e, name, mn, mx, segs, unit=None):
    g = {"type": "gauge", "entity": e, "name": name, "min": mn, "max": mx, "needle": True, "segments": segs}
    if unit: g["unit"] = unit
    return g

def seg(*pairs):  # (from, color)
    c = {"r": "var(--error-color)", "y": "var(--warning-color)", "g": "var(--success-color)"}
    return [{"from": f, "color": c[k]} for f, k in pairs]

TEMP = seg((50, "r"), (68, "y"), (72, "g"), (80, "y"), (84, "r"))
RH = seg((0, "r"), (35, "y"), (45, "g"), (62, "y"), (70, "r"))
VPD = seg((0, "r"), (0.6, "y"), (0.8, "g"), (1.4, "y"), (1.7, "r"))
CO2 = seg((0, "y"), (400, "g"), (1500, "y"), (1800, "r"))

def hist(title, ents, hours=24):
    return {"type": "history-graph", "title": title, "hours_to_show": hours, "entities": [{"entity": e["entity"], "name": e["name"]} for e in ents if has(e["entity"])]}

def md_hb(entity, label):
    return {"type": "markdown", "title": label, "content":
        "{% set s = states('" + entity + "') %}\n{% if s in ['unknown','unavailable'] %}**No data**\n{% else %}\n"
        "{% set age = (now() - as_datetime(s)).total_seconds() %}\n"
        "{% if age < 480 %}🟢 **Alive**{% elif age < 900 %}🟡 **Slow**{% else %}🔴 **Stale**{% endif %} "
        "last beat {{ relative_time(as_datetime(s)) }} ago\n{% endif %}"}

# ---------- 4x4 ----------
p4t, p4h, p4v = [f"sensor.{W}probe_sensor_probe_{k}" for k in ("temperature", "humidity", "vpd")]
c4 = f"sensor.{W}co2_light_sensor_co2"
t4 = [
    {"type": "markdown", "content": "## 🌿 4x4 Tent\nCanopy probe readings. Lights 5PM to 5AM. Heater, lights and light fan are read-only here."},
    {"type": "grid", "columns": 2, "square": False, "cards": [
        gauge(p4t, "Temp", 55, 95, TEMP, "°F"), gauge(p4h, "RH", 0, 100, RH, "%"),
        gauge(p4v, "VPD", 0, 2.5, VPD, "kPa"), gauge(c4, "CO2", 300, 2000, CO2, "ppm"),
        gauge(f"sensor.{W}co2_light_sensor_light_level", "Light", 0, 10, seg((0, "y"), (1, "g")), "/10")]},
    hist("4x4 Temp (24h)", [{"entity": p4t, "name": "Canopy probe"}, {"entity": f"sensor.{W}controller_temperature", "name": "Controller"}]),
    hist("4x4 RH (24h)", [{"entity": p4h, "name": "Canopy probe"}, {"entity": f"sensor.{W}controller_humidity", "name": "Controller"}]),
    hist("4x4 VPD (24h)", [{"entity": p4v, "name": "Canopy probe"}, {"entity": f"sensor.{W}controller_vpd", "name": "Controller"}]),
    hist("4x4 CO2 (24h)", [{"entity": c4, "name": "CO2"}]),
    {"type": "entities", "title": "4x4 Fans, port levels (read-only)", "entities": [
        row(f"sensor.{W}port_2_current_power", "Exhaust fan (port 2) level", "mdi:fan"),
        row(f"select.{W}port_2_active_mode", "Exhaust mode"),
        row(f"sensor.{W}port_5_current_power", "Canopy fan (port 5) level", "mdi:fan"),
        row(f"select.{W}port_5_active_mode", "Canopy fan mode"),
        row(f"sensor.{W}port_6_current_power", "Light fan (port 6) level, AI locked", "mdi:fan-clock"),
        row(f"sensor.{W}port_1_current_power", "Light (port 1) level, AI locked", "mdi:led-strip-variant")]},
    hist("4x4 fan levels (24h)", [{"entity": f"sensor.{W}port_2_current_power", "name": "Exhaust"}, {"entity": f"sensor.{W}port_5_current_power", "name": "Canopy fan"}, {"entity": f"sensor.{W}port_6_current_power", "name": "Light fan"}]),
    {"type": "entities", "title": "4x4 Heater (port 3, READ-ONLY, AI locked)", "entities": [
        row(f"binary_sensor.{W}port_3_state", "Heater running", "mdi:radiator"),
        row(f"sensor.{W}port_3_current_power", "Heater level"),
        row(f"select.{W}port_3_active_mode", "Heater mode"),
        row(f"binary_sensor.{W}port_4_state", "Dehumidifier (port 4, out for warranty)", "mdi:air-humidifier-off")]},
]
# ---------- 2x2 ----------
t2 = [
    {"type": "markdown", "content": "## 🌱 2x2 Tent\nController 69 (Bluetooth via Pi bridge). Lights 5AM to 11PM. No CO2 sensor on this tent."},
    {"type": "grid", "columns": 2, "square": False, "cards": [
        gauge("sensor.tent_2x2_temperature", "Temp", 55, 95, TEMP, "°F"), gauge("sensor.tent_2x2_humidity", "RH", 0, 100, seg((0, "r"), (45, "y"), (58, "g"), (72, "y"), (80, "r")), "%"),
        gauge("sensor.tent_2x2_vpd", "VPD", 0, 2.5, VPD, "kPa"),
        gauge("sensor.aerostream_h05_water_level", "H05 Water", 0, 100, seg((0, "r"), (15, "y"), (30, "g")), "%")]},
    hist("2x2 Temp (24h)", [{"entity": "sensor.tent_2x2_temperature", "name": "Controller"}, {"entity": "sensor.aerostream_h05_probe_temperature", "name": "H05 probe"}]),
    hist("2x2 RH (24h)", [{"entity": "sensor.tent_2x2_humidity", "name": "Controller"}, {"entity": "sensor.aerostream_h05_probe_humidity", "name": "H05 probe"}]),
    hist("2x2 VPD (24h)", [{"entity": "sensor.tent_2x2_vpd", "name": "Controller"}, {"entity": "sensor.aerostream_h05_probe_vpd", "name": "H05 probe"}]),
    {"type": "entities", "title": "2x2 Fan (port 1, read-only)", "entities": [
        row("sensor.tent_2x2_fan_level", "Fan level now", "mdi:fan"),
        row("number.tent_2x2_fan_level_setting", "Fan level setting (AI writes this)"),
        row("sensor.tent_2x2_fan_mode", "Fan mode")]},
    hist("2x2 fan level (24h)", [{"entity": "sensor.tent_2x2_fan_level", "name": "Fan level"}]),
    {"type": "entities", "title": "💧 AeroStream H05 Humidifier (read-only)", "entities": [
        row("humidifier.aerostream_h05_humidifier", "Humidifier", "mdi:air-humidifier"),
        row("number.aerostream_h05_mist_level", "Mist level", "mdi:water-percent"),
        row("sensor.aerostream_h05_water_level", "Water level", "mdi:water"),
        row("binary_sensor.aerostream_h05_connected", "Connected"),
        row("sensor.aerostream_h05_probe_temperature", "Probe temp"),
        row("sensor.aerostream_h05_probe_humidity", "Probe RH"),
        row("sensor.aerostream_h05_probe_vpd", "Probe VPD")]},
    hist("Humidifier mist (24h)", [{"entity": "number.aerostream_h05_mist_level", "name": "Mist level"}, {"entity": "humidifier.aerostream_h05_humidifier", "name": "Humidifier"}]),
]
# ---------- AI / system ----------
ai = [
    {"type": "markdown", "content": "## 🤖 AI and System\nWriter lock, heartbeats, and last decisions. Full decision / shadow / guard / chat panels are on the other tabs, or at http://growrig.example.lan:8787/ (Tailscale: http://growrig-ts.example.lan:8787/)."},
    md_hb("sensor.tent2x2_ai_heartbeat", "2x2 AI heartbeat"),
    md_hb("sensor.tentai_dash_ok", "Dashboard service"),
    {"type": "entities", "title": "Writer lock and heartbeats", "entities": [
        row("input_text.tentai_active_host", "Active writer host", "mdi:desktop-tower"),
        row("input_datetime.tentai_last_cycle", "Last AI cycle", "mdi:timer-sync"),
        row("sensor.tent2x2_ai_heartbeat", "2x2 AI heartbeat (raw)", "mdi:heart-pulse"),
        row("sensor.tentai_dash_ok", "Dashboard service beat", "mdi:web"),
        row("sensor.tent_2x2_bluetooth_signal", "Pi bridge BLE RSSI", "mdi:bluetooth-connect")]},
    {"type": "entities", "title": "Last decisions and shadow", "entities": [
        row(e, n) for e, n in (
            ("sensor.tentai_last_decision_4x4", "4x4 last decision"),
            ("sensor.tentai_last_decision_2x2", "2x2 last decision"),
            ("sensor.tentai_shadow_4x4", "4x4 shadow vs actual"),
            ("sensor.tentai_shadow_2x2", "2x2 shadow vs actual"),
            ("sensor.tentai_guard_last", "Last guard event"),
        ) if has(e)] or [row("sensor.tent2x2_ai_heartbeat", "Waiting for dashboard sensors")]},
    hist("Pi bridge RSSI (24h)", [{"entity": "sensor.tent_2x2_bluetooth_signal", "name": "RSSI dBm"}]),
]
ai_ents = [e for e in STATES if re.match(r"sensor\.tent(_|2x2_|4x4_).*(ai_|decision|log|action|reason)", e) and e != "sensor.tent2x2_ai_heartbeat"]
if ai_ents:
    ai.append({"type": "entities", "title": "AI decision / log sensors", "entities": [row(e) for e in sorted(ai_ents)]})
else:
    ai.append({"type": "markdown", "title": "AI decisions / logs", "content": "No AI decision or log sensors exist in HA yet. Decisions are logged on the Linux PC in `~/tentai/decisions.csv` and `decisions2x2.csv`. This card becomes a live list when such sensors are added (re-run `build_dashboard.py`)."})
ai.append({"type": "logbook", "title": "Tent automation activity (24h)", "hours_to_show": 24,
           "entities": sorted(e for e in STATES if e.startswith("automation.tent")) + ["humidifier.aerostream_h05_humidifier"]})
# ---------- stages ----------
def stage_card(tent, ent, days, title, permanent):
    if not has(ent):
        return {"type": "markdown", "title": title, "content": f"⏳ `{ent}` not available yet."}
    lbl = f"{{{{ state_attr('{ent}','label') or states('{ent}') }}}}"
    c = f"## {lbl}\n"
    if permanent:
        c += "♾️ **Permanent veg / mother tent.** No flip planned.\n\n"
    c += (f"{{% set d = states('{days}') %}}{{% set st = state_attr('{ent}','started_on') %}}\n"
          f"{{% if d not in ['unknown','unavailable','none',''] %}}📆 **Day {{{{ d }}}}** in stage"
          f"{{% set pl = state_attr('{ent}','planned_days') %}}{{% if pl %}} of about {{{{ pl }}}}{{% endif %}}, started {{{{ st }}}}\n"
          f"{{% elif not {str(permanent).lower()} %}}❓ Start date unknown, tell Grok the start date.\n{{% endif %}}\n"
          f"{{% set ns = state_attr('{ent}','next_stage') %}}{{% if ns and ns != 'none' %}}\n➡️ Next: {{{{ ns }}}}\n{{% endif %}}\n"
          f"{{% set ps = state_attr('{ent}','proposal_status') %}}{{% if ps == 'pending' %}}\n🔔 **Pending proposal:** {{{{ state_attr('{ent}','proposal_to') }}}} (approve on phone)\n{{% endif %}}")
    return {"type": "markdown", "title": title, "content": c}
stage = [{"type": "markdown", "content": "## 📅 Stages"},
         stage_card("4x4", "sensor.tent_4x4_stage", "sensor.tent_4x4_days_in_stage", "4x4 stage", False),
         stage_card("2x2", "sensor.tent_2x2_stage", "sensor.tent_2x2_days_in_stage", "2x2 stage (permanent veg)", True)]
# optional shadow response-model forecast card, only if such a sensor exists
shadow = sorted(e for e in STATES if re.match(r"sensor\..*(shadow|response_model|forecast)", e) and "weather" not in e and not e.startswith("sensor.sun"))
if shadow:
    stage.append({"type": "entities", "title": "Shadow response-model forecast", "entities": [row(e) for e in shadow]})

def vstack(cards): return {"type": "vertical-stack", "cards": cards}

DASH = "http://growrig.example.lan:8787"
DASH_TS = "http://growrig-ts.example.lan:8787"

def iframe_view(title, path, icon, blurb):
    url = f"{DASH}/{path}"
    slug = "decisions" if "decisions" in path else "shadow" if "shadow" in path else "guard" if "guard" in path else "panel"
    return {"title": title, "path": slug, "icon": icon, "type": "masonry", "cards": [
        {"type": "markdown", "content": f"## {title}\n{blurb}\n\nIf the panel below is blank, open [{DASH}{path if path.startswith('?') or path.startswith('/') else '/' + path}]({url}) on this PC, or [via Tailscale]({DASH_TS}/{path})."},
        {"type": "iframe", "url": url, "allow_open_in_fullscreen": True, "aspect_ratio": "100%"},
    ]}

now = [
    {"type": "markdown", "content": "## Grow tents now\nLive stats from Home Assistant. Chat and AI streams are in the tabs, or at http://growrig.example.lan:8787/ (Tailscale http://growrig-ts.example.lan:8787/)."},
    {"type": "entities", "title": "Writer and heartbeats", "entities": [
        row("input_text.tentai_active_host", "Active writer host", "mdi:desktop-tower"),
        row("input_datetime.tentai_last_cycle", "Last AI cycle", "mdi:timer-sync"),
        row("sensor.tent2x2_ai_heartbeat", "2x2 AI heartbeat", "mdi:heart-pulse"),
        row("sensor.tent_4x4_stage", "4x4 stage"),
        row("sensor.tent_4x4_days_in_stage", "4x4 days in stage"),
        row("sensor.tent_2x2_stage", "2x2 stage"),
    ]},
    {"type": "grid", "columns": 2, "square": False, "cards": [
        gauge(p4t, "4x4 Temp", 55, 95, TEMP, "°F"), gauge(p4h, "4x4 RH", 0, 100, RH, "%"),
        gauge(p4v, "4x4 VPD", 0, 2.5, VPD, "kPa"), gauge(c4, "4x4 CO2", 300, 2000, CO2, "ppm"),
        gauge("sensor.tent_2x2_temperature", "2x2 Temp", 55, 95, TEMP, "°F"),
        gauge("sensor.tent_2x2_humidity", "2x2 RH", 0, 100, seg((0, "r"), (45, "y"), (58, "g"), (72, "y"), (80, "r")), "%"),
        gauge("sensor.tent_2x2_vpd", "2x2 VPD", 0, 2.5, VPD, "kPa"),
        gauge("sensor.aerostream_h05_water_level", "H05 Water", 0, 100, seg((0, "r"), (15, "y"), (30, "g")), "%")]},
    {"type": "entities", "title": "Fans, light, humidifier (read-only here)", "entities": [
        row(f"sensor.{W}port_2_current_power", "4x4 exhaust", "mdi:fan"),
        row(f"sensor.{W}port_5_current_power", "4x4 canopy fan", "mdi:fan"),
        row(f"sensor.{W}co2_light_sensor_light_level", "4x4 light level", "mdi:brightness-5"),
        row(f"binary_sensor.{W}port_3_state", "4x4 heater (read-only)", "mdi:radiator"),
        row("sensor.tent_2x2_fan_level", "2x2 fan", "mdi:fan"),
        row("number.aerostream_h05_mist_level", "2x2 mist level", "mdi:water-percent"),
        row("binary_sensor.aerostream_h05_connected", "AeroStream connected")]},
]
chat_ents = [row(e, n) for e, n in (
    ("input_text.tent_ai_chat", "Type a command, then wait a couple of seconds"),
    ("sensor.tentai_chat_reply", "Last reply"),
) if has(e)]
chat_cards = [
    {"type": "markdown", "content": "## Chat with the tent AI\nTry `status` first. Commands are allowlisted. Fan changes are queued for the writer loop. The heater and 4x4 ports 1, 3, 4 and 6 cannot be changed.\n\nFull chat UI: [open the panel](" + DASH + "/#chat)."},
]
if chat_ents:
    chat_cards.append({"type": "entities", "title": "Command box", "entities": chat_ents})
    chat_cards.append({"type": "markdown", "title": "Last reply", "content":
        "{% set s = states('sensor.tentai_chat_reply') %}\n{% if s in ['unknown','unavailable','none',''] %}No reply yet. Type **status** in the box above.\n{% else %}**{{ s }}**\n\n{{ state_attr('sensor.tentai_chat_reply','answer') or '' }}\n{% endif %}"})
chat_cards.append({"type": "iframe", "url": DASH + "/?embed=1#chat", "allow_open_in_fullscreen": True, "aspect_ratio": "100%"})

config = {"title": TITLE, "views": [
    {"title": "Now", "path": "now", "icon": "mdi:view-dashboard", "type": "masonry", "cards": now},
    {"title": "4x4", "path": "tent-4x4", "icon": "mdi:cannabis", "type": "masonry", "cards": t4},
    {"title": "2x2", "path": "tent-2x2", "icon": "mdi:sprout", "type": "masonry", "cards": t2},
    {"title": "AI", "path": "ai", "icon": "mdi:robot", "type": "masonry", "cards": ai + stage},
    iframe_view("Decisions", "?embed=1#decisions", "mdi:script-text", "Latest tent AI decisions for both tents, from the logs on the Linux PC."),
    iframe_view("Shadow", "?embed=1#shadow", "mdi:chart-timeline-variant", "Shadow-model predictions versus actual readings about 25 minutes later."),
    iframe_view("Guard", "?embed=1#guard", "mdi:shield-heart", "Writer host, loop heartbeat, systemd units, and 2x2 dead-stop guard events."),
    {"title": "Chat", "path": "chat", "icon": "mdi:chat", "type": "masonry", "cards": chat_cards},
]}

async def main():
    async with websockets.connect("ws://ha.example.lan/api/websocket", max_size=None) as ws:
        await ws.recv(); await ws.send(json.dumps({"type": "auth", "access_token": TOKEN}))
        assert json.loads(await ws.recv())["type"] == "auth_ok"
        n = 0
        async def call(m):
            nonlocal n; n += 1; m["id"] = n
            await ws.send(json.dumps(m))
            while True:
                r = json.loads(await ws.recv())
                if r.get("id") == n: return r
        lst = await call({"type": "lovelace/dashboards/list"})
        existing = {d["url_path"]: d for d in lst["result"]}
        print("existing dashboards:", list(existing))
        url = next((u for u in URL_CANDIDATES if u in existing and existing[u].get("title") == TITLE), None)
        if not url:
            for u in URL_CANDIDATES:
                if u in existing: continue   # never touch someone else's dashboard
                r = await call({"type": "lovelace/dashboards/create", "url_path": u, "title": TITLE, "icon": "mdi:cannabis", "show_in_sidebar": True, "require_admin": False, "mode": "storage"})
                print("create", u, "->", r.get("success"), r.get("error"))
                if r.get("success"): url = u; break
        if not url: sys.exit("could not create dashboard")
        r = await call({"type": "lovelace/config/save", "url_path": url, "config": config})
        print("save ->", r.get("success"), r.get("error"))
        r = await call({"type": "lovelace/config", "url_path": url, "force": True})
        print("verify views:", [v["title"] + ":" + str(len(v["cards"])) for v in r["result"]["views"]])
        print("DASHBOARD PATH: /" + url)
asyncio.run(main())
