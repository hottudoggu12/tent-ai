#!/usr/bin/env python3
"""Local tent dashboard web service (LAN + Tailscale).

Serves live stats, AI decision/shadow/guard streams, and the allowlist chat.
Never prints the HA token. Never writes 4x4 ports 1, 3, 4, or 6.
Fan device writes are only queued for the existing writer loops.
"""
from __future__ import annotations

import json, os, sys, threading, time, traceback
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
APP = ROOT.parent
sys.path.insert(0, str(APP))
os.chdir(str(APP))

import dash_cmd as D  # noqa: E402
sys.path.insert(0, str(ROOT))
import failover as dash_failover  # noqa: E402
sys.path.insert(0, str(APP / 'tools'))
import watering_log as WL  # noqa: E402
import phone as PH  # noqa: E402

HOST = os.environ.get("TENTAI_DASH_HOST", "0.0.0.0")
PORT = int(os.environ.get("TENTAI_DASH_PORT", "8787"))
STATIC = ROOT / "static"
INDEX = STATIC / "index.html"

# entities used by /api/status snapshot
W = "grow_controller_4x4_"
WATCH = [
    f"sensor.{W}probe_sensor_probe_temperature",
    f"sensor.{W}probe_sensor_probe_humidity",
    f"sensor.{W}probe_sensor_probe_vpd",
    f"sensor.{W}co2_light_sensor_co2",
    f"sensor.{W}co2_light_sensor_light_level",
    f"sensor.{W}port_2_current_power",
    f"sensor.{W}port_5_current_power",
    f"sensor.{W}port_6_current_power",
    f"sensor.{W}port_1_current_power",
    f"binary_sensor.{W}port_3_state",
    f"sensor.{W}port_3_current_power",
    f"binary_sensor.{W}port_4_state",
    f"sensor.{W}controller_temperature",
    f"sensor.{W}controller_humidity",
    "sensor.tent_2x2_temperature",
    "sensor.tent_2x2_humidity",
    "sensor.tent_2x2_vpd",
    "sensor.tent_2x2_fan_level",
    "number.tent_2x2_fan_level_setting",
    "sensor.tent_2x2_fan_mode",
    "sensor.tent_2x2_bluetooth_signal",
    "humidifier.aerostream_h05_humidifier",
    "number.aerostream_h05_mist_level",
    "sensor.aerostream_h05_water_level",
    "binary_sensor.aerostream_h05_connected",
    "sensor.aerostream_h05_probe_temperature",
    "sensor.aerostream_h05_probe_humidity",
    "input_text.tentai_active_host",
    "input_datetime.tentai_last_cycle",
    "sensor.tent2x2_ai_heartbeat",
    "sensor.tent_4x4_stage",
    "sensor.tent_4x4_days_in_stage",
    "sensor.tent_2x2_stage",
    "sensor.tent_2x2_days_in_stage",
    "input_text.tent_ai_chat",
    "sensor.soil_probe_1_soil_moisture",
    "sensor.soil_probe_1_temperature",
    "sensor.soil_probe_1_battery",
    "sensor.soil_probe_2_soil_moisture",
    "sensor.soil_probe_2_temperature",
    "sensor.soil_probe_2_battery",
    "sensor.soil_probe_3_soil_moisture",
    "sensor.soil_probe_3_temperature",
    "sensor.soil_probe_3_battery",
    "select.grow_controller_4x4_port_2_active_mode",
    "select.grow_controller_4x4_port_2_auto_settings_mode",
    "number.grow_controller_4x4_port_2_on_power",
    "number.grow_controller_4x4_port_2_humidity_high_trigger",
    "number.grow_controller_4x4_port_2_temperature_high_trigger",
    "switch.grow_controller_4x4_port_2_temperature_high_trigger_enabled",
    "switch.grow_controller_4x4_port_2_humidity_high_trigger_enabled",
    "select.grow_controller_4x4_port_5_active_mode",
    "number.grow_controller_4x4_port_5_on_power",
]


def _ha_states():
    import loop as L
    return {s["entity_id"]: s for s in L.ha_get("/api/states")}


def snapshot():
    out = {"ok": True, "ts": D.now_et().isoformat(timespec="seconds"), "entities": {}, "local": {}}
    try:
        states = _ha_states()
        for e in WATCH:
            s = states.get(e) or {}
            attrs = s.get("attributes") or {}
            rec = {
                "state": s.get("state"),
                "last_updated": s.get("last_updated"),
                "unit": attrs.get("unit_of_measurement"),
            }
            if e == "humidifier.aerostream_h05_humidifier":
                rec["water_warning"] = bool(attrs.get("water_warning"))
                rec["target"] = attrs.get("humidity")
                rec["mode"] = attrs.get("mode")
                rec["current_humidity"] = attrs.get("current_humidity")
            out["entities"][e] = rec
    except Exception as e:
        out["ok"] = False
        out["ha_error"] = type(e).__name__
    st4 = D._load_json(D.DIR / "state.json", {})
    st2 = D._load_json(D.DIR / "state2x2.json", {})
    out["local"] = {
        "paused_4x4": st4.get("paused_until"),
        "paused_2x2": st2.get("paused_until"),
        "paused_2x2_hum": st2.get("paused_until_h"),
        "dash_hum_target": st2.get("dash_hum_target"),
        "dash_hum_until": st2.get("dash_hum_until"),
        "queue": D.peek_queue(),
        "units": D.unit_status(),
        "last_ai_4x4": st4.get("last_ai"),
        "last_ai_2x2": st2.get("last_ai"),
    }
    out["failover"] = dash_failover.snapshot()
    return out


def _short(s, n=255):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def publish_ha_sensors():
    """Mirror last decisions, shadow error, guard, and chat reply into HA (state + attributes)."""
    import loop as L
    try:
        last4 = (D._last_csv_rows(D.DECISIONS, 1) or [None])[0]
        last2 = (D._last_csv_rows(D.DECISIONS2, 1) or [None])[0]
        if last4:
            L.ha_post("/api/states/sensor.tentai_last_decision_4x4", {
                "state": _short(f"{last4.get('p2_suggest')}/{last4.get('p5_suggest')} applied={last4.get('applied')}"),
                "attributes": {
                    "friendly_name": "4x4 last AI decision",
                    "ts": last4.get("ts_local"),
                    "reason": last4.get("reason"),
                    "limit_notes": last4.get("limit_notes"),
                    "temp_f": last4.get("temp_f"),
                    "rh": last4.get("rh"),
                    "vpd": last4.get("vpd"),
                    "applied": last4.get("applied"),
                    "p2_suggest": last4.get("p2_suggest"),
                    "p5_suggest": last4.get("p5_suggest"),
                },
            })
        if last2:
            L.ha_post("/api/states/sensor.tentai_last_decision_2x2", {
                "state": _short(f"fan {last2.get('action')} hum {last2.get('hum_action')} applied={last2.get('applied')}"),
                "attributes": {
                    "friendly_name": "2x2 last AI decision",
                    "ts": last2.get("ts_local"),
                    "reason": last2.get("reason"),
                    "hum_note": last2.get("hum_note"),
                    "temp_f": last2.get("temp_f"),
                    "rh": last2.get("rh"),
                    "vpd": last2.get("vpd"),
                    "applied": last2.get("applied"),
                },
            })
        # latest shadow row that has an actual
        shadows = D.shadow_with_actual(n=40)
        for tent, key in (("4x4", "sensor.tentai_shadow_4x4"), ("2x2", "sensor.tentai_shadow_2x2")):
            rows = [r for r in shadows if r.get("tent") == tent and r.get("err_t") is not None]
            row = rows[-1] if rows else (next((r for r in reversed(shadows) if r.get("tent") == tent), None))
            if not row:
                continue
            state = "pending"
            if row.get("err_t") is not None:
                state = f"err T {row['err_t']:+.2f}F RH {row.get('err_rh') or 0:+.1f}"
            L.ha_post(f"/api/states/{key}", {
                "state": _short(state),
                "attributes": {
                    "friendly_name": f"{tent} shadow vs actual",
                    "ts": row.get("ts"),
                    "pred_t": row.get("pred_t"),
                    "pred_rh": row.get("pred_rh"),
                    "pred_vpd": row.get("pred_vpd"),
                    "actual_t": row.get("actual_t"),
                    "actual_rh": row.get("actual_rh"),
                    "actual_vpd": row.get("actual_vpd"),
                    "err_t": row.get("err_t"),
                    "err_rh": row.get("err_rh"),
                    "err_vpd": row.get("err_vpd"),
                    "why": row.get("why"),
                },
            })
        ge = D.guard_events(n=5)
        last_g = ge[-1] if ge else None
        L.ha_post("/api/states/sensor.tentai_guard_last", {
            "state": _short((last_g or {}).get("reason") or (last_g or {}).get("action") or "none"),
            "attributes": {"friendly_name": "Last 2x2 guard event", "event": last_g or {}},
        })
        host = "unknown"
        try:
            st = L.ha_get("/api/states/input_text.tentai_active_host")
            host = st.get("state")
        except Exception:
            pass
        L.ha_post("/api/states/sensor.tentai_dash_ok", {
            "state": D.now_et().isoformat(timespec="seconds"),
            "attributes": {"friendly_name": "Tent dashboard service", "active_host": host, "url": "http://growrig.example.lan:8787/"},
        })
    except Exception as e:
        try:
            import loop as L
            L.live(f"DASH  sensor publish failed ({type(e).__name__})")
        except Exception:
            pass


def _ensure_chat_helper():
    """Create input_text.tent_ai_chat if possible (no HA restart)."""
    import asyncio, websockets, loop as L
    try:
        L.ha_get("/api/states/input_text.tent_ai_chat")
        return True
    except Exception:
        pass
    async def go():
        async with websockets.connect("ws://ha.example.lan/api/websocket", max_size=None) as ws:
            await ws.recv()
            await ws.send(json.dumps({"type": "auth", "access_token": L.token()}))
            if json.loads(await ws.recv()).get("type") != "auth_ok":
                return False
            await ws.send(json.dumps({"id": 1, "type": "input_text/list"}))
            while True:
                r = json.loads(await ws.recv())
                if r.get("id") == 1:
                    break
            names = []
            if r.get("success"):
                names = [x.get("name") or x.get("id") or "" for x in (r.get("result") or [])]
                # list may be entity ids
                ids = [x.get("entity_id") or x.get("id") or "" for x in (r.get("result") or [])]
                if "tentai_chat" in ids or "input_text.tent_ai_chat" in ids or any("tentai_chat" in str(x) for x in ids+names):
                    return True
            await ws.send(json.dumps({
                "id": 2, "type": "input_text/create",
                "name": "Tent AI chat",
                "icon": "mdi:chat",
                "min": 0, "max": 255, "mode": "text", "initial": "",
            }))
            while True:
                r = json.loads(await ws.recv())
                if r.get("id") == 2:
                    return bool(r.get("success"))
    try:
        return asyncio.run(go())
    except Exception:
        return False


_last_chat_seen = {"value": None}


def poll_ha_chat():
    """If someone typed in input_text.tent_ai_chat, handle it and publish the reply."""
    import loop as L
    try:
        s = L.ha_get("/api/states/input_text.tent_ai_chat")
    except Exception:
        return
    val = (s.get("state") or "").strip()
    if not val or val in ("unknown", "unavailable", _last_chat_seen["value"]):
        return
    _last_chat_seen["value"] = val
    try:
        result = D.handle_chat(val, use_ollama=True)
    except Exception as e:
        result = {"ok": False, "reply": f"Handler error ({type(e).__name__}). Nothing was changed."}
    reply = result.get("reply") or ""
    try:
        L.ha_post("/api/states/sensor.tentai_chat_reply", {
            "state": _short(reply, 255),
            "attributes": {"friendly_name": "Tent AI chat reply", "answer": reply, "ok": result.get("ok"),
                           "command": val, "ts": D.now_et().isoformat(timespec="seconds")},
        })
        L.ha_post("/api/services/input_text/set_value", {"entity_id": "input_text.tent_ai_chat", "value": " "})
    except Exception:
        pass


def background():
    # first publish a bit later so HA is ready
    time.sleep(2)
    _ensure_chat_helper()
    n = 0
    while True:
        try:
            poll_ha_chat()
            if n % 15 == 0:  # ~30s if we sleep 2s
                publish_ha_sensors()
            if n % 15 == 1 or n == 0:
                dash_failover.refresh()
        except Exception:
            pass
        n += 1
        time.sleep(2)


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, obj, code=200):
        raw = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(raw)

    def _bytes(self, raw, ctype, code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        n = int((qs.get("n") or ["120"])[0] or 120)
        n = max(1, min(n, 500))
        tent = (qs.get("tent") or ["all"])[0]
        try:
            if path in ("/", "/decisions", "/shadow", "/guard", "/chat", "/water", "/index.html"):
                self._bytes(INDEX.read_bytes(), "text/html; charset=utf-8")
                return
            if path in ("/m", "/m/"):
                self._bytes((STATIC / "m.html").read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/manifest.webmanifest":
                self._bytes((STATIC / "manifest.webmanifest").read_bytes(), "application/manifest+json")
                return
            if path == "/api/m/status":
                self._json(PH.status(snapshot()))
                return
            if path.startswith("/static/"):
                fp = STATIC / path.split("/static/", 1)[1]
                if fp.resolve().is_relative_to(STATIC.resolve()) and fp.is_file():
                    MIME = {
                        ".css": "text/css",
                        ".js": "application/javascript; charset=utf-8",
                        ".html": "text/html; charset=utf-8",
                        ".png": "image/png",
                        ".svg": "image/svg+xml",
                        ".ico": "image/x-icon",
                        ".ttf": "font/ttf",
                        ".woff": "font/woff",
                        ".woff2": "font/woff2",
                        ".json": "application/json",
                    }
                    ctype = MIME.get(fp.suffix.lower(), "application/octet-stream")
                    self._bytes(fp.read_bytes(), ctype)
                    return
                self._json({"error": "not found"}, 404)
                return
            if path == "/health":
                self._json({"ok": True, "ts": D.now_et().isoformat(timespec="seconds")})
                return
            if path == "/api/status":
                self._json(snapshot())
                return
            if path in ("/api/mode", "/api/m/mode"):
                self._json(D.mode_status())
                return
            if path == "/api/decisions":
                if tent in ("2x2", "t2"):
                    fields, rows = D.read_csv_tail(D.DECISIONS2, n)
                    self._json({"tent": "2x2", "fields": fields, "rows": rows})
                elif tent in ("4x4", "t4"):
                    fields, rows = D.read_csv_tail(D.DECISIONS, n)
                    self._json({"tent": "4x4", "fields": fields, "rows": rows})
                else:
                    f4, r4 = D.read_csv_tail(D.DECISIONS, n)
                    f2, r2 = D.read_csv_tail(D.DECISIONS2, n)
                    self._json({"4x4": {"fields": f4, "rows": r4}, "2x2": {"fields": f2, "rows": r2}})
                return
            if path == "/api/shadow":
                rows = D.shadow_with_actual(n=n)
                if tent in ("4x4", "2x2"):
                    rows = [r for r in rows if r.get("tent") == tent]
                self._json({"rows": rows, "horizon_min": 25})
                return
            if path == "/api/guard":
                self._json({"events": D.guard_events(n), "units": D.unit_status(), "live": [ln for ln in D.live_tail(200) if "GUARD" in ln or "HEARTBEAT" in ln or "LOCK" in ln]})
                return
            if path == "/api/live":
                self._json({"lines": D.live_tail(n)})
                return
            if path == "/api/chat":
                self._json({"rows": D.chat_history(n)})
                return
            if path == "/api/water":
                tent = (qs.get("tent") or [None])[0]
                try:
                    wn = int((qs.get("n") or ["20"])[0] or 20)
                except ValueError:
                    wn = 20
                wn = max(1, min(wn, 200))
                if tent not in ("4x4", "2x2"):
                    tent = None
                self._json({"rows": WL.list_entries(wn, tent)})
                return
            if path == "/api/help":
                self._json({"help": D.COMMANDS_HELP})
                return
            self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": type(e).__name__, "detail": str(e)}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path.startswith("/api/m/"):
            # phone page: custom header blocks cross-site form posts (CORS preflight is not allowed for it)
            if self.headers.get("X-Tent-Phone") != "1":
                self._json({"ok": False, "error": "forbidden"}, 403)
                return
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 4000)
                body = json.loads((self.rfile.read(length) if length else b"{}").decode() or "{}")
                if not isinstance(body, dict):
                    raise ValueError
            except Exception:
                self._json({"ok": False, "error": "Bad JSON"}, 400)
                return
            try:
                name = u.path.rsplit("/", 1)[1]
                if name == "stepin":
                    try:
                        m = PH.status(snapshot())
                        a, b = m["t4"], m["t2"]
                        summ = (f"4x4 {a['temp']}F {a['rh']}% VPD {a['vpd']}; 2x2 {b['temp']}F {b['rh']}% VPD {b['vpd']}; "
                                f"alerts: {'; '.join(m['alerts']) or 'none'}")
                    except Exception:
                        summ = ""
                    res, code = PH.stepin(body, summ)
                elif name in ("correct", "pause", "resume", "mode"):
                    res, code = getattr(PH, name)(body)
                else:
                    res, code = {"ok": False, "error": "not found"}, 404
            except Exception as e:
                res, code = {"ok": False, "error": type(e).__name__}, 500
            self._json(res, code)
            return
        if u.path == "/api/water":
            length = int(self.headers.get("Content-Length") or 0)
            length = min(length, 8000)
            try:
                body = json.loads((self.rfile.read(length) if length else b"{}").decode() or "{}")
            except Exception:
                self._json({"ok": False, "error": "Bad JSON"}, 400)
                return
            try:
                row = WL.add_entry(
                    tent=body.get("tent"), volume=body.get("volume") or body.get("volume_ml"),
                    kind=body.get("kind") or "water", when=body.get("when") or body.get("ts_local"),
                    nutrients=body.get("nutrients") or "", dose=body.get("dose") or "",
                    ph_in=body.get("ph_in") or "", ec_ppm_in=body.get("ec_ppm_in") or body.get("ec_in") or "",
                    runoff_ml=body.get("runoff_ml") or "", runoff_ph=body.get("runoff_ph") or "",
                    runoff_ec_ppm=body.get("runoff_ec_ppm") or body.get("runoff_ec") or "",
                    notes=body.get("notes") or "", source="dash",
                )
                self._json({"ok": True, "row": row, "reply": WL.format_reply(row)})
            except ValueError as e:
                self._json({"ok": False, "error": str(e)}, 400)
            except Exception as e:
                self._json({"ok": False, "error": type(e).__name__}, 500)
            return
        if u.path != "/api/chat":
            self._json({"error": "not found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            length = min(length, 8000)
            body = self.rfile.read(length) if length else b"{}"
            data = json.loads(body.decode() or "{}")
            text = str(data.get("text") or data.get("command") or "").strip()
            if not text:
                self._json({"ok": False, "reply": "Empty command. Type help for the list."}, 400)
                return
            use_ollama = bool(data.get("ollama", True))
            result = D.handle_chat(text, use_ollama=use_ollama)
            # also publish reply sensor
            try:
                import loop as L
                L.ha_post("/api/states/sensor.tentai_chat_reply", {
                    "state": _short(result.get("reply") or "", 255),
                    "attributes": {"friendly_name": "Tent AI chat reply", "answer": result.get("reply"),
                                   "ok": result.get("ok"), "command": text,
                                   "ts": D.now_et().isoformat(timespec="seconds")},
                })
            except Exception:
                pass
            self._json(result)
        except Exception as e:
            self._json({"ok": False, "reply": f"Handler error ({type(e).__name__}). Nothing was changed.", "error": type(e).__name__}, 500)


def main():
    if not INDEX.exists():
        sys.exit(f"missing {INDEX}")
    threading.Thread(target=background, name="tentai-dash-bg", daemon=True).start()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"tentai-dash listening on http://{HOST}:{PORT}/", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
