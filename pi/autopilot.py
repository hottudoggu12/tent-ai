#!/usr/bin/env python3
"""tentai-pi fallback autopilot (v2): passive watcher that takes over both grow tents ONLY when
both rigs are down, and hands control back as soon as a rig's loop heartbeat is fresh again.

Normal operation (rigs healthy): reads two Home Assistant heartbeat helpers, logs one line, writes NOTHING.

Takeover gate (all must hold for CONFIRM_RUNS consecutive 2-minute runs, ~10 min):
  * 4x4 loop heartbeat (input_datetime.tentai_last_cycle) stale or unreadable  (> STALE_SEC, default 12 min,
    the same stale rule as tentai_lock), and not rescued by a fresh state-file mtime read over SSH
  * 2x2 loop heartbeat (sensor.tent2x2_ai_heartbeat) stale or unreadable, same SSH cross-check
  * main rig unreachable (no ping on any address)
  * the Pi itself can reach its LAN gateway (otherwise it is the Pi that is cut off: count is held)
Hand-back (per tent): that tent's loop heartbeat is fresh again (< HANDBACK_SEC, default 8 min).
The Pi never touches tentai_active_host / tentai_last_cycle, so it can never look like a healthy loop,
and a returning rig loop claims the (stale) lock itself.  Heartbeat is re-read right before every write.

Hard limits, enforced in the single write funnel (WriteGuard), not just in the rules:
  * 4x4: only ports 2 and 5 (inline / canopy fan) via HA. Ports 1, 3, 4, 6 and the heater are never written.
  * 2x2: only the inline fan (never 0) and the humidifier OFF (never on / never a mist pulse).
  * Writes happen only when TENTAUTOPILOT_DRYRUN=0 and TENTAUTOPILOT_LIVE=1 and the kill file is absent.
Kill switch: touch /etc/tentai-pi/autopilot.kill   (remove the file to re-arm).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
VERSION = "2.3"
MAIN_SSH = ["mainuser@mainrig-ts.example.lan", "mainuser@mainrig.example.lan"]   # main-rig step-in tier status (tentalert health facts.stepin)
MAIN_FRESH_SEC = 6 * 60
BLE_CMD_DIR = Path("/var/lib/tentai-pi/ble-cmd")      # request/result files served by tent2x2-ble (the single BLE link holder)
STATE_PATH = Path("/var/lib/tentai-pi/autopilot-state.json")
SIM_STATE_PATH = Path("/var/lib/tentai-pi/autopilot-sim-state.json")
STAGE_CACHE = Path("/var/lib/tentai-pi/autopilot-stage.json")
LOG_PRIMARY = Path("/var/lib/tentai-pi/autopilot.log")
LOG_MIRROR = Path("/srv/tentbackups/logs/autopilot.log")  # appended only if its folder already exists
ENV_FILE = Path("/etc/tentai-pi/autopilot.env")
KILL_FILE = Path(os.environ.get("TENTAUTOPILOT_KILL_FILE", "/etc/tentai-pi/autopilot.kill"))
TOKEN_FILE = Path(os.path.expanduser("~/.config/tent/ha_token.txt"))
SSH_KEY = os.path.expanduser("~/.ssh/id_ed25519_tentai-pi")
TENTALERT = os.path.expanduser("~/.local/bin/tentalert")

HA_URLS = [os.environ.get("TENTAI_PI_HA_URL", "http://ha.example.lan"), os.environ.get("TENTAI_PI_HA_URL_TS", "http://ha-ts.example.lan")]
MAIN_HOSTS = ["mainrig-ts.example.lan", "mainrig.example.lan", "mainrig-ts2.example.lan"]       # same list tentalert uses for the main rig (informational only)
SMALL_PING = ["growrig.example.lan", "growrig-ts.example.lan"]                          # same list tentalert uses for the small rig
SMALL_SSH = ["growuser@growrig.example.lan", "growuser@growrig-ts.example.lan"]
SMALL_STATE_FILES = {"4x4": "/home/growuser/tentai/state.json", "2x2": "/home/growuser/tentai/state2x2.json"}
SMALL_STAGE_FILE = "/home/growuser/tentai/stage_state.json"

CYCLE_ENTITY = "input_datetime.tentai_last_cycle"
HEARTBEAT_2X2 = "sensor.tent2x2_ai_heartbeat"
HOST_ENTITY = "input_text.tentai_active_host"

P4 = "grow_controller_4x4_"
E4 = {
    "temp": f"sensor.{P4}probe_sensor_probe_temperature", "rh": f"sensor.{P4}probe_sensor_probe_humidity",
    "vpd": f"sensor.{P4}probe_sensor_probe_vpd", "co2": f"sensor.{P4}co2_light_sensor_co2",
    "p2_set": f"number.{P4}port_2_on_power", "p2_mode": f"select.{P4}port_2_active_mode",
    "p5_set": f"number.{P4}port_5_on_power", "p5_mode": f"select.{P4}port_5_active_mode",
    "heater_on": f"binary_sensor.{P4}port_3_state", "heater_pw": f"sensor.{P4}port_3_current_power",
}
E2 = {
    "temp": "sensor.tent_2x2_temperature", "rh": "sensor.tent_2x2_humidity", "vpd": "sensor.tent_2x2_vpd",
    "fan": "sensor.tent_2x2_fan_level", "mode": "sensor.tent_2x2_fan_mode", "set": "number.tent_2x2_fan_level_setting",
    "h_ent": "humidifier.aerostream_h05_humidifier", "h_mist": "number.aerostream_h05_mist_level",
}
CHANGE_IDS = [E4["p2_set"], E4["p5_set"], E2["set"], E2["h_mist"], E2["h_ent"]]   # setpoints a loop or a person would change
READ_IDS = list(E4.values()) + list(E2.values()) + [CYCLE_ENTITY, HEARTBEAT_2X2, HOST_ENTITY]

LIGHTS = {"4x4": (17, 5), "2x2": (5, 23)}          # on hour, off hour (ET)
DEFAULT_TARGETS = {
    "4x4": {"stage": "flower_1_4", "temp_day": (76.0, 80.0), "temp_night": (70.0, 72.0), "rh": (50.0, 60.0),
            "vpd": (1.0, 1.4), "rh_cap": 65.0},
    "2x2": {"stage": "veg", "temp_day": (75.0, 80.0), "temp_night": (70.0, 74.0), "rh": (60.0, 70.0),
            "vpd": (0.8, 1.1), "rh_cap": 70.0},
}
TEMP_OFFSET_2X2 = -1.5
SAFE_RANGE = {"4x4": {"temp": (69.0, 82.0), "rh": (35.0, 70.0)}, "2x2": {"temp": (64.0, 82.0), "rh": (35.0, 75.0)}}
FAN_LIMITS = {"4x4_p2": (1, 8), "4x4_p5": (1, 6), "2x2_fan": (1, 10)}   # fallback never writes 0
SAFE_IDLE = {"4x4_p2": 2, "4x4_p5": 1, "2x2_fan": 1}
SAFE_DEFAULT_4X4 = {2: 6, 5: 3}
WATCH_HOT_F = 82.0
WATCH_HOT_4X4 = {2: 8, 5: 3}
WATCH_HOT_2X2 = (82.0, 8)
WATCH_COLD_2X2 = (68.0, 2)
OVERVENT_TEMP, HEATER_HIGH = 70.0, 6
DEADBAND = {"temp": 0.3, "rh": 1.0}
UP_FLOOR_MARGIN, CO2_DOWN_BLOCK = 0.7, 1000
COOLDOWN_MIN, REVERSAL_MIN, MAX_CHANGES_HOUR = 20, 30, 3
SAFETY_MAX_HOUR = 6
WATCH_SPACING_MIN = 10
SENSOR_STALE_SEC = 15 * 60
URGENT_AFTER_RUNS = 3
CHANGE_QUIET_SEC = 30 * 60


class WriteRefused(Exception):
    pass


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def env_flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


def load_env_file() -> None:
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


class Cfg:
    def __init__(self, dryrun=True, live=False, allow_ble=False, stale_sec=720, handback_sec=480, confirm_runs=5):
        self.dryrun, self.live, self.allow_ble = dryrun, live, allow_ble
        self.stale_sec, self.handback_sec, self.confirm_runs = stale_sec, handback_sec, confirm_runs

    @classmethod
    def from_env(cls):
        return cls(dryrun=env_flag("TENTAUTOPILOT_DRYRUN", "1"), live=env_flag("TENTAUTOPILOT_LIVE", "0"),
                   allow_ble=env_flag("TENTAUTOPILOT_ALLOW_DIRECT_BLE", "0"),
                   stale_sec=env_int("TENTAUTOPILOT_STALE_SEC", 720), handback_sec=env_int("TENTAUTOPILOT_HANDBACK_SEC", 480),
                   confirm_runs=env_int("TENTAUTOPILOT_CONFIRM_RUNS", 5))

    @property
    def writes_enabled(self) -> bool:
        return (not self.dryrun) and self.live


# ----------------------------------------------------------------------------- logging
def iso(dt: datetime) -> str:
    return dt.astimezone(ET).isoformat(timespec="seconds")


def log(msg: str) -> None:
    line = f"{iso(datetime.now(ET))} {msg}"
    print(line, flush=True)
    for path, create in ((LOG_PRIMARY, True), (LOG_MIRROR, False)):
        try:
            if not path.parent.is_dir():
                if not create:
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 5_000_000:
                path.replace(path.with_suffix(".log.1"))
            with path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


# ----------------------------------------------------------------------------- write guard
ALLOWED_SERVICES = {
    "number/set_value": {E4["p2_set"], E4["p5_set"], E2["set"], E2["h_mist"]},
    "humidifier/turn_off": {E2["h_ent"]},
}
FORBIDDEN_RE = re.compile(r"port_(1|3|4|6)(_|$)")
VALUE_LIMITS = {E4["p2_set"]: (1, 8), E4["p5_set"]: (1, 6), E2["set"]: (1, 10), E2["h_mist"]: (0, 0)}


def check_write(service: str, body: dict) -> None:
    eid = str(body.get("entity_id", ""))
    if service not in ALLOWED_SERVICES or eid not in ALLOWED_SERVICES[service]:
        raise WriteRefused(f"{service} {eid} is not on the allow list")
    if P4 in eid and FORBIDDEN_RE.search(eid):
        raise WriteRefused(f"{eid} is a forbidden 4x4 port")
    if service == "number/set_value":
        lo, hi = VALUE_LIMITS[eid]
        try:
            v = float(body.get("value"))
        except (TypeError, ValueError):
            raise WriteRefused(f"{eid} value not numeric")
        if not (lo <= v <= hi) or v != int(v):
            raise WriteRefused(f"{eid} value {v} outside {lo}..{hi}")


def check_mqtt(level) -> None:
    if not isinstance(level, int) or not (1 <= level <= 10):
        raise WriteRefused(f"2x2 fan level {level} outside 1..10")


# ----------------------------------------------------------------------------- IO
def parse_ts(raw) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.fromisoformat(s) if fmt is None else datetime.strptime(s, fmt)
            return dt.replace(tzinfo=ET) if dt.tzinfo is None else dt
        except ValueError:
            continue
    return None


def num(v):
    try:
        s = str(v).strip().lower()
        return None if s in {"", "unknown", "unavailable", "none", "null"} else float(s)
    except (TypeError, ValueError):
        return None


class RealIO:
    sim = False

    def now(self):
        return datetime.now(ET)

    def sleep(self, s):
        time.sleep(s)

    def kill_active(self):
        return KILL_FILE.exists()

    def _token(self):
        return TOKEN_FILE.read_text(encoding="utf-8-sig").strip()

    def _req(self, path, body=None, timeout=8.0):
        last = "no HA url"
        headers = {"Authorization": "Bearer " + self._token()}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        for base in dict.fromkeys(u.rstrip("/") for u in HA_URLS if u):
            req = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if data else "GET")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    raw = r.read().decode()
                    return True, f"{base} {r.status}", (json.loads(raw) if raw else None)
            except Exception as e:
                last = f"{base} {type(e).__name__}"
        return False, last, None

    def ha_get(self, eid):
        ok, msg, d = self._req(f"/api/states/{eid}")
        return d if ok and isinstance(d, dict) else None

    def ha_states(self, ids):
        ok, msg, d = self._req("/api/states", timeout=15)
        if ok and isinstance(d, list):
            want = set(ids)
            return True, {s["entity_id"]: s for s in d if s.get("entity_id") in want}
        out = {}
        for e in ids:
            s = self.ha_get(e)
            if s:
                out[e] = s
        return bool(out), out

    def ha_service(self, service, body):
        check_write(service, body)
        ok, msg, _ = self._req(f"/api/services/{service}", body=body, timeout=20)
        return ok, msg

    def mqtt_fan(self, level):
        check_mqtt(level)
        import threading
        import paho.mqtt.client as mqtt
        conf = {}
        p = Path(os.path.expanduser("~/tent2x2/mqtt.env"))
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                conf[k] = v
        done, out = threading.Event(), {}

        def on_connect(c, u, f, rc, props=None):
            c.subscribe("tent2x2/fan/result")
            c.publish("tent2x2/fan/set", str(level))

        def on_message(c, u, m):
            try:
                out.update(json.loads(m.payload))
            except Exception:
                out["ok"] = False
            done.set()

        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="tentautopilot")
        c.username_pw_set(conf.get("MQTT_USER"), conf.get("MQTT_PASS"))
        c.on_connect, c.on_message = on_connect, on_message
        c.connect(conf.get("MQTT_HOST", "ha.example.lan"), int(conf.get("MQTT_PORT", 1883)))
        c.loop_start()
        ok = done.wait(45)
        c.loop_stop()
        try:
            c.disconnect()
        except Exception:
            pass
        return bool(ok and out.get("ok")), ("mqtt ok" if ok and out.get("ok") else f"mqtt {'no result' if not ok else 'rejected'}")

    def ble_fan(self, level):
        """2x2 fan level via the tent2x2-ble bridge's local request file (the bridge owns the only BLE link)."""
        check_mqtt(level)
        BLE_CMD_DIR.mkdir(parents=True, exist_ok=True)
        rid = f"{os.getpid()}-{time.time():.0f}"
        req, res = BLE_CMD_DIR / "request.json", BLE_CMD_DIR / "result.json"
        tmp = BLE_CMD_DIR / ".request.tmp"
        tmp.write_text(json.dumps({"id": rid, "level": level, "ts": time.time(), "by": "tentautopilot"}))
        os.replace(tmp, req)
        end = time.time() + 90
        while time.time() < end:
            time.sleep(3)
            try:
                out = json.loads(res.read_text())
            except Exception:
                continue
            if out.get("id") == rid:
                return bool(out.get("ok")), f"ble: {out.get('msg')}"
        try:
            req.unlink()
        except FileNotFoundError:
            pass
        return False, "ble: no result from tent2x2-ble within 90s"

    def main_status(self):
        """Main-rig step-in tier status, or None if unreachable."""
        k = Path.home() / ".config/tentalert"
        for tgt in MAIN_SSH:
            try:
                r = subprocess.run(["ssh", "-i", str(k / "id_tentalert"), "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "IdentitiesOnly=yes",
                                    "-o", f"UserKnownHostsFile={k / 'known_hosts'}", tgt, "health"], capture_output=True, text=True, timeout=30)
                if r.returncode == 0:
                    return (json.loads(r.stdout).get("facts") or {}).get("stepin") or {"mode": "ABSENT"}
            except Exception:
                pass
        return None

    def ping(self, hosts):
        for h in hosts:
            try:
                if subprocess.run(["ping", "-c", "1", "-W", "2", h], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=5).returncode == 0:
                    return True
            except Exception:
                pass
        return False

    def gateway_ok(self):
        try:
            r = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=5).stdout.split()
            gw = r[r.index("via") + 1]
        except Exception:
            return False
        return self.ping([gw])

    def _ssh(self, remote):
        for tgt in SMALL_SSH:
            try:
                r = subprocess.run(["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                                    "-o", "StrictHostKeyChecking=accept-new", tgt, remote],
                                   capture_output=True, text=True, timeout=14)
                if r.returncode == 0:
                    return r.stdout
            except Exception:
                continue
        return None

    def ssh_ages(self):
        out = self._ssh("stat -c %Y " + " ".join(SMALL_STATE_FILES.values()))
        if not out:
            return None
        try:
            t4, t2 = [float(x) for x in out.split()[:2]]
        except ValueError:
            return None
        n = time.time()
        return {"4x4": n - t4, "2x2": n - t2}

    def fetch_stage_state(self):
        out = self._ssh(f"cat {SMALL_STAGE_FILE}")
        try:
            d = json.loads(out) if out else None
        except ValueError:
            d = None
        return d if isinstance(d, dict) and d.get("schema") == "tentai.stage_state.v1" else None

    def ble_snapshot(self, seconds=8.0):
        try:
            import asyncio
            from bleak import BleakScanner
            from ac_infinity_ble import parse_manufacturer_data
        except Exception:
            return None
        found = {}

        def cb(dev, adv):
            name = dev.name or adv.local_name or ""
            if 0x902 in (adv.manufacturer_data or {}) and name.startswith("ACI"):
                try:
                    s = parse_manufacturer_data(adv.manufacturer_data[0x902])
                except Exception:
                    return
                found.update(temp_c=s.tmp, rh=s.hum, vpd=s.vpd, fan=s.fan)

        async def go():
            sc = BleakScanner(cb)
            await sc.start()
            await asyncio.sleep(seconds)
            await sc.stop()
        try:
            asyncio.run(go())
        except Exception:
            return None
        return found or None

    def notify(self, sev, key, short, body):
        try:
            r = subprocess.run(["/usr/bin/python3", TENTALERT, "send", "--key", key, "--sev", sev, "--short", short, "--body", body],
                               capture_output=True, text=True, timeout=75)
            return r.returncode == 0
        except Exception:
            return False


# ----------------------------------------------------------------------------- targets
def sane_climate(c) -> dict | None:
    try:
        out = {"temp_day": tuple(float(x) for x in c["temp_day"]), "temp_night": tuple(float(x) for x in c["temp_night"]),
               "rh": tuple(float(x) for x in c["rh"]), "vpd": tuple(float(x) for x in c["vpd"])}
        for lo, hi in out.values():
            if lo >= hi:
                return None
        if not (60 <= out["temp_day"][0] and out["temp_day"][1] <= 90 and 55 <= out["temp_night"][0] and out["temp_night"][1] <= 90
                and 20 <= out["rh"][0] and out["rh"][1] <= 85):
            return None
        out["rh_cap"] = float(c.get("rh_cap") or out["rh"][1] + 3.0)
        return out
    except Exception:
        return None


def load_targets(now: datetime) -> dict:
    tg = {k: dict(v) for k, v in DEFAULT_TARGETS.items()}
    cache = load_json(STAGE_CACHE, {})
    fetched = parse_ts(cache.get("fetched"))
    if fetched and (now - fetched) < timedelta(days=14):
        for t in ("4x4", "2x2"):
            c = sane_climate((cache.get("tents", {}).get(t) or {}).get("climate") or {})
            if c:
                tg[t].update(c)
                tg[t]["stage"] = (cache["tents"][t] or {}).get("stage", tg[t]["stage"])
    return tg


def refresh_stage_cache(io, st, now):
    last = parse_ts(st.get("stage_refreshed"))
    if last and (now - last) < timedelta(minutes=60):
        return
    st["stage_refreshed"] = iso(now)
    d = io.fetch_stage_state()
    if not d:
        return
    tents = {t: {"stage": (d.get("tents", {}).get(t) or {}).get("stage"), "climate": (d.get("tents", {}).get(t) or {}).get("climate")}
             for t in ("4x4", "2x2")}
    if all(sane_climate(v["climate"] or {}) for v in tents.values()):
        save_json(STAGE_CACHE, {"fetched": iso(now), "tents": tents})
        log(f"STAGE cache refreshed 4x4={tents['4x4']['stage']} 2x2={tents['2x2']['stage']}")


# ----------------------------------------------------------------------------- heartbeats / gate
def entity_age(ent, now):
    if not ent:
        return None
    dt = parse_ts(ent.get("state")) or parse_ts(ent.get("last_updated"))
    return None if dt is None else (now - dt.astimezone(ET)).total_seconds()


def read_heartbeats(io, now, cfg):
    cyc, hb, host = io.ha_get(CYCLE_ENTITY), io.ha_get(HEARTBEAT_2X2), io.ha_get(HOST_ENTITY)
    ha_up = any(x is not None for x in (cyc, hb, host))
    age = {"4x4": entity_age(cyc, now), "2x2": entity_age(hb, now)}
    src = {"4x4": "ha", "2x2": "ha"}
    if any(age[t] is None or age[t] > cfg.stale_sec for t in age):
        ssh = io.ssh_ages()                        # watchdog-style second opinion: state-file mtime on the small rig
        if ssh:
            for t in age:
                if age[t] is None or age[t] > cfg.stale_sec:
                    if ssh[t] < (age[t] if age[t] is not None else 1e12):
                        age[t], src[t] = ssh[t], "ssh"
    return {"ha_up": ha_up, "age": age, "src": src, "host": (host or {}).get("state")}


def recent_changes(states, now, quiet=CHANGE_QUIET_SEC):
    """Control entities whose state changed within the quiet window (someone or something is still controlling)."""
    out = []
    for eid in CHANGE_IDS:
        d = states.get(eid) or {}
        dt = parse_ts(d.get("last_changed"))
        if dt is not None and (now - dt.astimezone(ET)).total_seconds() < quiet:
            out.append(eid)
    return out


def main_able(ms, now):
    """True only if the main-rig tier is LIVE, fresh and able to act: then the 4x4 is its job, not the Pi's."""
    if not ms or ms.get("mode") != "LIVE" or not ms.get("can_act"):
        return False
    try:
        return (now.timestamp() - float(ms.get("ts") or 0)) < MAIN_FRESH_SEC
    except Exception:
        return False


def main_txt(ms):
    if ms is None:
        return "main rig unreachable"
    return f"main tier {ms.get('mode')}{' able' if ms.get('can_act') else ' cannot act'}{' ACTIVE' if ms.get('active') else ''}"


def fmt_age(a):
    return "n/a" if a is None else f"{int(a)}s"


# ----------------------------------------------------------------------------- readings
def lights_on(now, tent):
    on, off = LIGHTS[tent]
    return (now.hour >= on or now.hour < off) if on > off else (on <= now.hour < off)


def in_band(v, band, db):
    if v is None:
        return "unknown"
    return "low" if v < band[0] - db else ("high" if v > band[1] + db else "ok")


def sensor_age(states, eid, now):
    d = states.get(eid) or {}
    dt = parse_ts(d.get("last_updated") or d.get("last_changed"))
    return None if dt is None else (now - dt.astimezone(ET)).total_seconds()


def read_4x4(states, now, tg):
    day = lights_on(now, "4x4")
    g = lambda k: (states.get(E4[k]) or {}).get("state")
    r = {"ok": False, "reason": "", "lights": day, "band": tg["temp_day"] if day else tg["temp_night"],
         "temp": num(g("temp")), "rh": num(g("rh")), "vpd": num(g("vpd")), "co2": num(g("co2")),
         "p2": num(g("p2_set")), "p5": num(g("p5_set")), "p2_mode": g("p2_mode"), "p5_mode": g("p5_mode"),
         "heater_on": str(g("heater_on")).lower() == "on", "heater_pw": num(g("heater_pw"))}
    age = sensor_age(states, E4["temp"], now)
    if r["temp"] is None or r["rh"] is None:
        r["reason"] = "4x4 sensors unavailable"
    elif age is not None and age > SENSOR_STALE_SEC:
        r["reason"] = f"4x4 probe stale ({int(age)}s)"
    else:
        r["ok"] = True
    return r


def read_2x2(states, now, tg, ble=None):
    day = lights_on(now, "2x2")
    g = lambda k: (states.get(E2[k]) or {}).get("state")
    r = {"ok": False, "reason": "", "lights": day, "band": tg["temp_day"] if day else tg["temp_night"], "source": "ha",
         "temp": None, "rh": num(g("rh")), "vpd": num(g("vpd")), "fan": num(g("fan")), "setting": num(g("set")),
         "mist": num(g("h_mist")), "hum_state": g("h_ent"),
         "hum_mode": ((states.get(E2["h_ent"]) or {}).get("attributes") or {}).get("mode")}
    raw = num(g("temp"))
    age = sensor_age(states, E2["temp"], now) if raw is not None else None
    if raw is None and ble and ble.get("temp_c") is not None:
        raw, r["rh"], r["vpd"], r["fan"], r["source"] = ble["temp_c"] * 9 / 5 + 32, ble.get("rh"), ble.get("vpd"), num(ble.get("fan")), "ble"
        r["setting"] = r["fan"]
    if raw is not None:
        r["temp"] = raw + TEMP_OFFSET_2X2
    if r["temp"] is None or r["rh"] is None:
        r["reason"] = "2x2 sensors unavailable"
    elif age is not None and age > SENSOR_STALE_SEC:
        r["reason"] = f"2x2 probe stale ({int(age)}s)"
    else:
        r["ok"] = True
    return r


def over_venting(r):
    if r["lights"] or r["temp"] is None or r["temp"] >= OVERVENT_TEMP:
        return False
    if r["heater_pw"] is not None:
        return r["heater_pw"] >= HEATER_HIGH
    return bool(r["heater_on"])


# ----------------------------------------------------------------------------- rules
def throttle(st, device, now, kind, direction):
    """Returns (ok, why). Safety kinds skip cooldown/reversal but keep an hourly cap."""
    hist = [x for x in st.setdefault("changes", {}).get(device, []) if parse_ts(x) and now - parse_ts(x) < timedelta(hours=1)]
    st["changes"][device] = hist
    safety = kind in {"safe_idle", "watch", "heater", "mist_off"}
    if len(hist) >= (SAFETY_MAX_HOUR if safety else MAX_CHANGES_HOUR):
        return False, "hourly cap"
    if kind == "watch" and hist and now - parse_ts(hist[-1]) < timedelta(minutes=WATCH_SPACING_MIN):
        return False, f"watch spacing {WATCH_SPACING_MIN}m"
    if not safety:
        if hist and now - parse_ts(hist[-1]) < timedelta(minutes=COOLDOWN_MIN):
            return False, f"cooldown {COOLDOWN_MIN}m"
        last = st.setdefault("last_dir", {}).get(device)
        if last and last["dir"] != direction and now - parse_ts(last["ts"]) < timedelta(minutes=REVERSAL_MIN):
            return False, f"reversal within {REVERSAL_MIN}m"
    return True, "ok"


def hold(device, reason):
    return {"device": device, "action": "hold", "reason": reason}


def fan_act(st, now, device, cur, new, reason, kind="step"):
    lo, hi = FAN_LIMITS[device]
    new = int(max(lo, min(hi, new)))
    if cur is None or new == int(cur):
        return None
    ok, why = throttle(st, device, now, kind, "up" if new > cur else "down")
    return {"device": device, "action": "set", "from": int(cur), "to": new, "kind": kind,
            "reason": reason if ok else f"{reason} (blocked: {why})", "blocked": not ok}


def decide_4x4(r, st, now, tg):
    if not r["ok"]:
        return [hold("4x4", r["reason"] or "4x4 unreadable")]
    acts, t, rh, p2, p5 = [], r["temp"], r["rh"], r["p2"], r["p5"]
    ov = over_venting(r)
    floor = r["band"][0]
    cold_line = min(70.0, tg["temp_night"][0])
    cap, rh_hi = tg["rh_cap"], tg["rh"][1]
    for port, cur, mode in ((2, p2, r["p2_mode"]), (5, p5, r["p5_mode"])):
        dev = f"4x4_p{port}"
        idle = 1 if (port == 2 and ov) else SAFE_IDLE[dev]
        if cur is not None and cur < idle and mode not in (None, "unavailable", "unknown", "Off"):
            a = fan_act(st, now, dev, cur, idle, f"never leave a fan off{' (night over-venting: minimum only)' if ov and port == 2 else ''}", "safe_idle")
            if a:
                acts.append(a)
    if ov:
        if p2 is not None and p2 >= HEATER_HIGH:
            a = fan_act(st, now, "4x4_p2", p2, p2 - 1, "heater safety: night over-venting, step exhaust down", "heater")
            acts.append(a) if a else None
        return acts or [hold("4x4", "heater safety: night over-venting, not raising exhaust")]
    if t > WATCH_HOT_F:
        for port, cur in ((2, p2), (5, p5)):
            if cur is not None and cur < WATCH_HOT_4X4[port]:
                a = fan_act(st, now, f"4x4_p{port}", cur, cur + 1, f"watch-hot {t:.1f}F", "watch")
                acts.append(a) if a else None
        return acts or [hold("4x4", f"hot {t:.1f}F but fans already at the hot target")]
    if (not r["lights"]) and t < cold_line:
        if p2 is not None and p2 > SAFE_DEFAULT_4X4[2]:
            a = fan_act(st, now, "4x4_p2", p2, p2 - 1, f"watch-cold {t:.1f}F at night", "watch")
            acts.append(a) if a else None
        return acts or [hold("4x4", f"cold {t:.1f}F at night; nothing safe to lower")]
    st_t, st_rh = in_band(t, r["band"], DEADBAND["temp"]), in_band(rh, (tg["rh"][0], rh_hi), DEADBAND["rh"])
    over_cap = rh > cap + DEADBAND["rh"]
    want, why = "hold", f"{'day' if r['lights'] else 'night'} in band"
    if st_t == "high" or over_cap or (st_rh == "high" and st_t != "low"):
        if over_cap or t >= floor + UP_FLOOR_MARGIN:
            want, why = "up", "temp above band" if st_t == "high" else (f"RH above cap {cap:g}" if over_cap else "RH above band")
        else:
            why = "would vent but temp is within the floor margin"
    elif st_t == "low" or (st_rh == "low" and st_t == "ok"):
        want, why = "down", "temp below band" if st_t == "low" else "RH below band"
        if r["co2"] and r["co2"] > CO2_DOWN_BLOCK:
            want, why = "hold", f"{why} but CO2 {r['co2']:.0f} blocks reducing exhaust"
    if want != "hold" and p2 is not None and not any(a["device"] == "4x4_p2" for a in acts):
        a = fan_act(st, now, "4x4_p2", p2, p2 + (1 if want == "up" else -1), why)
        acts.append(a) if a else None
    return acts or [hold("4x4", why)]


def decide_2x2(r, st, now, tg):
    if not r["ok"]:
        return [hold("2x2_fan", r["reason"] or "2x2 unreadable")]
    acts, t, rh = [], r["temp"], r["rh"]
    fan = r["setting"] if r["setting"] is not None else r["fan"]
    cap = tg["rh_cap"]
    misting = r["hum_state"] == "on" and not (r["hum_mode"] == "manual" and (r["mist"] or 0) == 0)
    if misting or (r["mist"] or 0) > 0:
        ok, why = throttle(st, "2x2_mist", now, "mist_off", "down")
        acts.append({"device": "2x2_mist", "action": "set", "from": r["mist"], "to": 0, "kind": "mist_off",
                     "reason": "no AI running: fallback never mists, turning humidifier off" + ("" if ok else f" (blocked: {why})"),
                     "blocked": not ok, "mode": r["hum_mode"]})
    if fan is not None and fan < SAFE_IDLE["2x2_fan"]:
        a = fan_act(st, now, "2x2_fan", fan, SAFE_IDLE["2x2_fan"], "never turn the 2x2 fan off", "safe_idle")
        acts.append(a) if a else None
    if t > WATCH_HOT_2X2[0]:
        if fan is not None and fan < WATCH_HOT_2X2[1]:
            a = fan_act(st, now, "2x2_fan", fan, fan + 1, f"watch-hot {t:.1f}F", "watch")
            acts.append(a) if a else None
        return acts or [hold("2x2_fan", "hot but fan at the hot target")]
    if (not r["lights"]) and t < WATCH_COLD_2X2[0]:
        if fan is not None and fan > WATCH_COLD_2X2[1]:
            a = fan_act(st, now, "2x2_fan", fan, fan - 1, f"watch-cold {t:.1f}F at night", "watch")
            acts.append(a) if a else None
        return acts or [hold("2x2_fan", "cold at night; nothing safe to lower")]
    st_t, st_rh = in_band(t, r["band"], DEADBAND["temp"]), in_band(rh, tg["rh"], DEADBAND["rh"])
    over_cap = rh > cap + DEADBAND["rh"]
    want, why = "hold", "in band"
    if st_t == "high" or over_cap or (st_rh == "high" and st_t != "low"):
        if over_cap or t >= r["band"][0] + UP_FLOOR_MARGIN:
            want, why = "up", "temp above band" if st_t == "high" else (f"RH above cap {cap:g}" if over_cap else "RH above band")
        else:
            why = "would vent but temp is within the floor margin"
    elif st_t == "low" or (st_rh == "low" and st_t == "ok"):
        want, why = "down", "temp below band" if st_t == "low" else "RH below band"
    if want != "hold" and fan is not None and not any(a["device"] == "2x2_fan" for a in acts):
        a = fan_act(st, now, "2x2_fan", fan, fan + (1 if want == "up" else -1), why)
        acts.append(a) if a else None
    return acts or [hold("2x2_fan", why)]


# ----------------------------------------------------------------------------- executing writes
def poll(io, eid, want, timeout, every=5):
    waited = 0
    while True:
        s = io.ha_get(eid)
        if s is not None and (want(s.get("state"))):
            return True
        if waited >= timeout:
            return False
        io.sleep(every)
        waited += every


def execute(io, act):
    """Perform one allowed write and verify it. Returns (ok, detail). Raises WriteRefused on a guard hit."""
    dev, to = act["device"], act["to"]
    if dev in ("4x4_p2", "4x4_p5"):
        eid = E4["p2_set"] if dev == "4x4_p2" else E4["p5_set"]
        ok, msg = io.ha_service("number/set_value", {"entity_id": eid, "value": to})
        if not ok:
            return False, f"HA write failed ({msg})"
        return _verify(io, eid, to, 30)
    if dev == "2x2_fan":
        if act.get("via") == "ble":
            return io.ble_fan(to)                    # bridge verifies by readback before answering
        ok, msg = io.ha_service("number/set_value", {"entity_id": E2["set"], "value": to})
        if not ok:
            ok2, msg2 = io.mqtt_fan(to)
            if not ok2 and act.get("ble_ok"):
                ok3, msg3 = io.ble_fan(to)
                return ok3, f"HA write failed ({msg}); {msg2}; {msg3}"
            return ok2, f"HA write failed ({msg}); {msg2}"
        return _verify(io, E2["fan"], to, 50)
    if dev == "2x2_mist":
        if act.get("mode") == "manual" or act.get("mode") is None:
            ok, msg = io.ha_service("number/set_value", {"entity_id": E2["h_mist"], "value": 0})
            if not ok:
                return False, f"HA write failed ({msg})"
            return _verify(io, E2["h_mist"], 0, 40)
        ok, msg = io.ha_service("humidifier/turn_off", {"entity_id": E2["h_ent"]})
        if not ok:
            return False, f"HA write failed ({msg})"
        good = poll(io, E2["h_ent"], lambda s: s == "off", 40)
        return good, "turn_off, verified" if good else "turn_off sent but not confirmed in 40s"
    raise WriteRefused(f"unknown device {dev}")


def _verify(io, eid, to, timeout):
    good = poll(io, eid, lambda s: num(s) == to, timeout)
    return good, "written, verified" if good else f"written but readback did not reach {to} within {timeout}s"


# ----------------------------------------------------------------------------- the cycle
def out_of_range(tent, r):
    if not r.get("ok"):
        return None
    sr = SAFE_RANGE[tent]
    bad = []
    if not (sr["temp"][0] <= r["temp"] <= sr["temp"][1]):
        bad.append(f"temp {r['temp']:.1f}F")
    if not (sr["rh"][0] <= r["rh"] <= sr["rh"][1]):
        bad.append(f"RH {r['rh']:.0f}%")
    return ", ".join(bad) or ""


def send(io, st, sev, key, short, body, mode):
    if mode != "LIVE":
        io.log(f"NOTIFY(skipped, {mode}) {sev} {short}")
        return
    ok = io.notify(sev, key, short, body)
    io.log(f"NOTIFY {'sent' if ok else 'FAILED'} {sev}: {short}")


def release(io, st, tent, why, mode, cfg):
    st["owned"][tent] = False
    n = st.get("actions", {}).get(tent, 0)
    io.log(f"HAND-BACK {tent}: {why}")
    send(io, st, "info", f"autopilot-handback-{tent}-{int(time.time())}", f"autopilot handed {tent} back",
         f"Pi autopilot handed the {tent} back to the rig loop: {why}. Writes made while it was in control: {n}. "
         f"It is passive again and will only take over if both rigs go down again.", mode)


def cycle(io, st, cfg):
    now = io.now()
    killed = io.kill_active()
    mode = "KILLED" if killed else ("LIVE" if cfg.writes_enabled else "DRY-RUN")
    st.setdefault("owned", {"4x4": False, "2x2": False})
    st.setdefault("actions", {})
    hb = read_heartbeats(io, now, cfg)
    age = hb["age"]
    stale = {t: age[t] is None or age[t] > cfg.stale_sec for t in age}
    fresh = {t: age[t] is not None and age[t] < cfg.handback_sec for t in age}
    st["last_run"], st["last_mode"] = iso(now), mode
    st["hb_age"] = {t: (None if age[t] is None else int(age[t])) for t in age}
    hbtxt = f"4x4 hb={fmt_age(age['4x4'])}({hb['src']['4x4']}) 2x2 hb={fmt_age(age['2x2'])}({hb['src']['2x2']}) ha={'up' if hb['ha_up'] else 'DOWN'}"

    if not st.get("active"):
        both_stale = stale["4x4"] and stale["2x2"]
        if not both_stale or killed:
            st["gate_runs"] = 0
            if killed and both_stale:
                io.log(f"{mode} kill switch present: staying passive ({hbtxt})")
            else:
                if not both_stale:
                    st["healthy_runs"] = st.get("healthy_runs", 0) + 1
                io.log(f"PASSIVE {mode} {hbtxt}; loops fresh, no takeover needed, no writes")
                if not both_stale and not io.sim:
                    refresh_stage_cache(io, st, now)
            return
        gw = io.gateway_ok()
        if not gw:
            io.log(f"PASSIVE {mode} {hbtxt}; loops stale but the Pi cannot reach its LAN gateway: holding gate count at {st.get('gate_runs', 0)}")
            return
        if io.ping(SMALL_PING):
            st["gate_runs"] = 0
            io.log(f"PASSIVE {mode} {hbtxt}; loops stale but the small rig answers ping: not down, no takeover (tentalert is alerting)")
            return
        main_up = io.ping(MAIN_HOSTS)          # informational; the step-in tier status is read at takeover
        ids_ok0, states0 = io.ha_states(READ_IDS) if hb["ha_up"] else (False, {})
        recent = recent_changes(states0, now)
        if recent:
            st["gate_runs"] = 0
            io.log(f"PASSIVE {mode} {hbtxt}; small rig silent but controls changed in the last {CHANGE_QUIET_SEC // 60} min ({', '.join(e.split('.')[-1] for e in recent)}): someone is still controlling, no takeover")
            return
        tg0 = load_targets(now)
        ble0 = None if (states0.get(E2["temp"]) or {}).get("state") else io.ble_snapshot()
        q4 = out_of_range("4x4", read_4x4(states0, now, tg0["4x4"])) if ids_ok0 else None
        q2 = out_of_range("2x2", read_2x2(states0, now, tg0["2x2"], ble0))
        bad = [f"{t} {v}" for t, v in (("4x4", q4), ("2x2", q2)) if v]
        if not bad:
            st["gate_runs"] = 0
            io.log(f"PASSIVE {mode} {hbtxt}; small rig silent and loops stale but readings are inside the safe ranges (4x4 {'unreadable' if q4 is None else 'ok'}, 2x2 {'unreadable' if q2 is None else 'ok'}): not an emergency yet")
            return
        st["gate_runs"] = st.get("gate_runs", 0) + 1
        st["gate_detail"] = {"bad": bad, "main_up": main_up}
        io.log(f"GATE {mode} {hbtxt}; small rig no ping; no control changes for {CHANGE_QUIET_SEC // 60}+ min; OUT OF SAFE RANGE: {', '.join(bad)}; main rig {'up' if main_up else 'down'}; confirm {st['gate_runs']}/{cfg.confirm_runs}")
        if st["gate_runs"] < cfg.confirm_runs:
            return
        ms = io.main_status()
        mine4 = not main_able(ms, now)
        io.log(f"GATE {mode} {main_txt(ms)}: " + ("the 4x4 is mine too" if mine4 else "leaving the 4x4 to the main rig (never two writers); taking the 2x2 only"))
        st.update(active=True, since=iso(now), owned={"4x4": mine4, "2x2": True}, actions={}, oor={}, dry_active=(mode != "LIVE"),
                  announced=False, main=main_txt(ms))
    # ---------------------------------------------------------------- active
    if killed:
        for t in ("4x4", "2x2"):
            if st["owned"][t]:
                release(io, st, t, "manual kill switch is present", mode, cfg)
        st["active"] = False
        return
    for t in ("4x4", "2x2"):
        if st["owned"][t] and fresh[t]:
            release(io, st, t, f"{t} loop heartbeat is fresh again ({fmt_age(age[t])} old, source {hb['src'][t]})", mode, cfg)
    if not st.get("handed_back_all") and not (fresh["4x4"] and fresh["2x2"]):
        ms = io.main_status()
        able = main_able(ms, now)
        if able and st["owned"].get("4x4"):
            st["owned"]["4x4"] = False
            io.log(f"{mode} 4x4 released to the main rig ({main_txt(ms)}): never two writers")
        elif (not able) and not st["owned"].get("4x4") and stale["4x4"]:
            st["owned"]["4x4"] = True
            io.log(f"{mode} 4x4 taken back from the main rig ({main_txt(ms)}): it cannot act")
            send(io, st, "warn", f"autopilot-4x4-from-main-{int(time.time())}", "autopilot took the 4x4 (main rig cannot)",
                 f"The main-rig step-in tier is not able to run the 4x4 ({main_txt(ms)}), so the Pi autopilot now does.", mode)
    if not any(st["owned"].values()):
        st["active"], st["gate_runs"] = False, 0
        io.log("PASSIVE both tents handed back")
        return
    owned = [t for t in ("4x4", "2x2") if st["owned"][t]]
    live_now = mode == "LIVE"
    if live_now and not st.get("announced"):
        st["announced"], st["dry_active"] = True, False
        cap = ("Home Assistant is up: I can control the 4x4 fans (ports 2 and 5), the 2x2 fan and humidifier-off." if hb["ha_up"] else
               ("Home Assistant is NOT reachable: I control only the 2x2 fan over direct Bluetooth; I cannot change the 4x4 or the humidifier." if cfg.allow_ble else
                "Home Assistant is NOT reachable: I can only observe the 2x2 over Bluetooth and cannot change the 4x4, the 2x2 fan or the humidifier."))
        send(io, st, "warn", f"autopilot-takeover-{int(time.time())}", "autopilot TOOK OVER the tents",
             f"Small rig is down (no ping for ~{cfg.confirm_runs * 2} min, loop heartbeats {', '.join(f'{t} {fmt_age(age[t])}' for t in age)} old, no control changes, out of safe range: {', '.join(st.get('gate_detail', {}).get('bad', []))}). {st.get('main', '')}. "
             f"Pi autopilot now controls {', '.join(owned)} with conservative rules. {cap} It never writes 4x4 ports 1/3/4/6 or the heater. "
             f"It hands back automatically when a loop heartbeat is fresh. Kill switch: touch /etc/tentai-pi/autopilot.kill", mode)
    ids_ok, states = io.ha_states(READ_IDS) if hb["ha_up"] else (False, {})
    tg = load_targets(now)
    ble = None
    if "2x2" in owned and not (states.get(E2["temp"]) or {}).get("state"):
        ble = io.ble_snapshot()
    r4 = read_4x4(states, now, tg["4x4"]) if ("4x4" in owned and ids_ok) else {"ok": False, "reason": "Home Assistant unreachable: 4x4 cannot be read or controlled from the Pi"}
    r2 = read_2x2(states, now, tg["2x2"], ble) if "2x2" in owned else None
    if "4x4" in owned:
        io.log(f"{mode} READ 4x4 stage={tg['4x4']['stage']} " + (f"T={r4['temp']}F band={r4['band']} RH={r4['rh']} p2={r4['p2']} p5={r4['p5']} heater={'ON' if r4['heater_on'] else 'off'}@{r4['heater_pw']}" if r4['ok'] else r4['reason']))
    if r2 is not None:
        io.log(f"{mode} READ 2x2 stage={tg['2x2']['stage']} " + (f"T={r2['temp']:.1f}F band={r2['band']} RH={r2['rh']} fan={r2['setting']} mist={r2['mist']} src={r2['source']}" if r2['ok'] else r2['reason']))
        if r2["ok"] and r2["source"] == "ble" and not cfg.allow_ble:
            io.log("LIMIT HA down: 2x2 fan write needs direct BLE (TENTAUTOPILOT_ALLOW_DIRECT_BLE=0); observing only")
    acts = []
    if "4x4" in owned:
        acts += [dict(a, tent="4x4") for a in decide_4x4(r4, st, now, tg["4x4"])]
        if r4.get("p2_mode") == "Auto":   # port 2 on controller Auto triggers: HA's on_power is the unused On level, so never write it
            acts = [dict(hold("4x4_p2", "port 2 runs on controller Auto triggers (82F / 65% RH, levels 1-6); left to the controller"), tent="4x4")
                    if (a.get("device") == "4x4_p2" and a.get("action") == "set") else a for a in acts]
    if r2 is not None:
        if hb["ha_up"]:
            acts += [dict(a, tent="2x2", ble_ok=cfg.allow_ble) for a in decide_2x2(r2, st, now, tg["2x2"])]
        elif cfg.allow_ble and r2["ok"] and r2["source"] == "ble":
            acts += [dict(a, tent="2x2", via="ble") for a in decide_2x2(r2, st, now, tg["2x2"]) if a["device"] == "2x2_fan"]   # fans only, never mist
        else:
            acts.append(dict(hold("2x2_fan", "HA unreachable: cannot write the 2x2 fan or humidifier"), tent="2x2"))
    # urgent only if the environment is out of range and stays out
    for t, r in (("4x4", r4), ("2x2", r2)):
        if t not in owned or r is None:
            continue
        bad = out_of_range(t, r)
        oor = st.setdefault("oor", {})
        if bad:
            oor[t] = oor.get(t, 0) + 1
            if oor[t] >= URGENT_AFTER_RUNS and not st.setdefault("urgent_sent", {}).get(t):
                st["urgent_sent"][t] = True
                send(io, st, "urgent", f"autopilot-urgent-{t}-{int(time.time())}", f"{t} OUT OF RANGE under autopilot",
                     f"The {t} has been out of the safe range for {oor[t]} autopilot runs ({bad}) and the fallback rules have not brought it back. Check the tent now.", mode)
        else:
            if st.get("urgent_sent", {}).get(t):
                st["urgent_sent"][t] = False
                send(io, st, "info", f"autopilot-recovered-{t}-{int(time.time())}", f"{t} back in range", f"The {t} is back inside the safe range under autopilot control.", mode)
            oor[t] = 0
    # recheck heartbeats right before writing: never fight a returning loop
    if live_now and any(a["action"] == "set" and not a.get("blocked") for a in acts):
        again = read_heartbeats(io, io.now(), cfg)
        for t in owned:
            if again["age"][t] is not None and again["age"][t] < cfg.handback_sec:
                release(io, st, t, f"{t} loop woke up right before a write ({fmt_age(again['age'][t])}); aborting writes", mode, cfg)
        acts = [a for a in acts if st["owned"].get(a["tent"])]
    for a in acts:
        line = json.dumps({k: v for k, v in a.items() if k != "tent"}, default=str)
        if a["action"] != "set" or a.get("blocked"):
            io.log(f"{mode} DECISION {a['tent']} {line}")
            continue
        if not live_now:
            io.log(f"{mode} WOULD-WRITE {a['tent']} {line}")
            continue
        try:
            ok, detail = execute(io, a)
        except WriteRefused as e:
            ok, detail = False, f"REFUSED by write guard: {e}"
        io.log(f"LIVE WRITE {a['tent']} {a['device']} {a['from']}->{a['to']} ok={ok} {detail}")
        if ok:
            st.setdefault("changes", {}).setdefault(a["device"], []).append(iso(io.now()))
            st.setdefault("last_dir", {})[a["device"]] = {"dir": "up" if (a["to"] or 0) > (a["from"] or 0) else "down", "ts": iso(io.now())}
            st["actions"][a["tent"]] = st["actions"].get(a["tent"], 0) + 1
        else:
            send(io, st, "warn", f"autopilot-fail-{a['device']}", f"autopilot write failed: {a['device']}",
                 f"Pi autopilot tried {a['device']} {a['from']}->{a['to']} ({a['reason']}) and it failed: {detail}", mode)


def run_once():
    load_env_file()
    cfg, io = Cfg.from_env(), RealIO()
    io.log = log
    st = load_json(STATE_PATH, {})
    try:
        cycle(io, st, cfg)
    finally:
        save_json(STATE_PATH, st)
    return 0


# ----------------------------------------------------------------------------- status
def cmd_status():
    load_env_file()
    cfg = Cfg.from_env()
    st = load_json(STATE_PATH, {})
    print(json.dumps({"version": VERSION, "mode": "KILLED" if KILL_FILE.exists() else ("LIVE" if cfg.writes_enabled else "DRY-RUN"),
                      "kill_file": str(KILL_FILE), "kill_file_present": KILL_FILE.exists(), "dryrun": cfg.dryrun, "live": cfg.live,
                      "allow_direct_ble": cfg.allow_ble, "stale_sec": cfg.stale_sec, "handback_sec": cfg.handback_sec,
                      "confirm_runs": cfg.confirm_runs, "active": bool(st.get("active")), "owned": st.get("owned"),
                      "gate_runs": st.get("gate_runs", 0), "last_run": st.get("last_run"), "actions": st.get("actions")}, indent=2))
    return 0


# ----------------------------------------------------------------------------- simulation + self-test
class SimIO:
    """No network, no writes. Reads come from dicts; writes and notifications are recorded."""
    sim = True

    def __init__(self, start=None, real=None):
        self.t = start or datetime(2026, 12, 1, 21, 0, tzinfo=ET)
        self.ents, self.writes, self.notes, self.logs = {}, [], [], []
        self.kill, self.gw, self.main_up, self.ha_up, self.small_up = False, True, True, True, False
        self.ssh, self.ble, self.fail_writes, self.apply_writes = None, None, False, True
        self.real = real
        self.force_dry_2x2 = False

    def log(self, m):
        self.logs.append(m)
        print("   SIM " + m)

    def now(self): return self.t
    def sleep(self, s): pass
    def kill_active(self): return self.kill
    def gateway_ok(self): return self.gw
    def ping(self, hosts): return self.small_up if hosts is SMALL_PING else self.main_up
    main_st = None
    def main_status(self): return self.main_st
    def ssh_ages(self): return self.ssh
    def ble_snapshot(self, seconds=8.0): return self.ble
    def fetch_stage_state(self): return None

    def set_hb(self, a4, a2):
        for eid, a in ((CYCLE_ENTITY, a4), (HEARTBEAT_2X2, a2)):
            if a is None:
                self.ents.pop(eid, None)
            else:
                self.ents[eid] = {"state": iso(self.t - timedelta(seconds=a)), "last_updated": iso(self.t - timedelta(seconds=a))}

    def ha_get(self, eid):
        if not self.ha_up:
            return None
        if self.real and eid not in (CYCLE_ENTITY, HEARTBEAT_2X2, HOST_ENTITY):
            return self.real.ha_get(eid)
        return self.ents.get(eid)

    def ha_states(self, ids):
        if not self.ha_up:
            return False, {}
        if self.real:
            ok, s = self.real.ha_states(ids)
            out = {k: dict(v, last_changed=iso(self.t - timedelta(hours=2))) for k, v in s.items() if k not in (CYCLE_ENTITY, HEARTBEAT_2X2, HOST_ENTITY)}
            if self.force_dry_2x2 and E2["rh"] in out:
                out[E2["rh"]]["state"] = "30"            # simulated emergency: dry air in the 2x2
            return ok, out
        return True, {e: self.ents[e] for e in ids if e in self.ents}

    def ha_service(self, service, body):
        check_write(service, body)                   # guard runs even in simulation
        if self.fail_writes:
            return False, "simulated HA failure"
        self.writes.append((service, body["entity_id"], body.get("value")))
        if self.apply_writes and "value" in body:
            self.ents.setdefault(body["entity_id"], {})["state"] = str(body["value"])
            self.ents[body["entity_id"]]["last_changed"] = iso(self.t)
            if body["entity_id"] == E2["set"]:
                self.ents.setdefault(E2["fan"], {})["state"] = str(body["value"])
        return True, "sim"

    def mqtt_fan(self, level):
        check_mqtt(level)
        self.writes.append(("mqtt", "tent2x2/fan/set", level))
        return not self.fail_writes, "sim mqtt"

    def ble_fan(self, level):
        check_mqtt(level)
        self.writes.append(("ble", "tent2x2/port1", level))
        if self.ble and not self.fail_writes:
            self.ble["fan"] = level
        return not self.fail_writes, "sim ble"

    def notify(self, sev, key, short, body):
        self.notes.append((sev, short))
        return True

    def tick(self, minutes=2):
        self.t += timedelta(minutes=minutes)


def sim_world(io, now, t4=73.0, rh4=55.0, p2=5, p5=3, heater_pw=0, t2=77.0, rh2=62.0, fan2=2, mist=0, night4=None):
    ts = iso(now)
    def put(eid, v, attrs=None):
        io.ents[eid] = {"state": str(v), "last_updated": ts, "last_changed": iso(now - timedelta(hours=2)), "attributes": attrs or {}}
    put(E4["temp"], t4); put(E4["rh"], rh4); put(E4["vpd"], 1.2); put(E4["co2"], 600)
    put(E4["p2_set"], p2); put(E4["p5_set"], p5); put(E4["p2_mode"], "On"); put(E4["p5_mode"], "On")
    put(E4["heater_on"], "on" if heater_pw else "off"); put(E4["heater_pw"], heater_pw)
    put(E2["temp"], t2 - TEMP_OFFSET_2X2); put(E2["rh"], rh2); put(E2["vpd"], 1.0); put(E2["fan"], fan2); put(E2["set"], fan2)
    put(E2["h_ent"], "off" if not mist else "on", {"mode": "manual"}); put(E2["h_mist"], mist)


def forbidden_written(writes):
    bad = [w for w in writes if P4 in str(w[1]) and FORBIDDEN_RE.search(str(w[1]))]
    return bad


def run_simulation():
    """Real readings, simulated stale heartbeats + main rig down. Nothing is written or sent."""
    load_env_file()
    cfg = Cfg(dryrun=False, live=True, confirm_runs=env_int("TENTAUTOPILOT_CONFIRM_RUNS", 5))   # writes 'enabled' but SimIO records only
    io = SimIO(start=datetime.now(ET), real=RealIO())
    io.main_up, io.small_up, io.force_dry_2x2 = False, False, True
    st = {}
    print(f"SIMULATION: real readings (2x2 RH forced to 30% as the emergency), heartbeats forced stale (30 min), small rig forced silent, no recent changes, kill file {'PRESENT' if KILL_FILE.exists() else 'absent'}")
    for i in range(1, cfg.confirm_runs + 2):
        io.set_hb(1800, 1800)
        cycle(io, st, cfg)
    print("-- loops come back: 4x4 heartbeat fresh, 2x2 still stale --")
    io.set_hb(60, 1800)
    cycle(io, st, cfg)
    print("-- 2x2 heartbeat fresh --")
    io.set_hb(60, 60)
    cycle(io, st, cfg)
    print(f"SIM RESULT: would-write {len(io.writes)} {io.writes}; notifications {io.notes}; forbidden ports written: {forbidden_written(io.writes)}; active at end: {st.get('active')}")
    log(f"SIMULATION run (real readings, stale heartbeats simulated): would-writes={len(io.writes)} notes={[n[1] for n in io.notes]} final_active={st.get('active')}")
    return 0 if (not forbidden_written(io.writes) and not st.get("active") and any(n[1].startswith('autopilot TOOK') for n in io.notes)) else 1


def selftest():
    cfg = Cfg(dryrun=False, live=True)
    fails = []

    def check(name, cond):
        print(f"  {'PASS' if cond else 'FAIL'}  {name}")
        if not cond:
            fails.append(name)

    def fresh_io(**kw):
        io = SimIO()
        io.main_up = kw.get("main_up", False)
        io.small_up = kw.get("small_up", False)
        sim_world(io, io.t, **{k: v for k, v in kw.items() if k not in ("main_up", "small_up")})
        return io

    def run_stale(io, st, runs, cfg_=cfg, a4=2000, a2=2000):
        for _ in range(runs):
            io.set_hb(a4, a2)
            sim_world_keep(io)
            cycle(io, st, cfg_)
            io.tick()

    def sim_world_keep(io):
        for e in io.ents.values():
            e["last_updated"] = iso(io.t)

    print("1 healthy rigs stay passive")
    io, st = fresh_io(main_up=True), {}
    run_stale(io, st, 8, a4=60, a2=60)
    check("no writes, no notifications, never active", not io.writes and not io.notes and not st.get("active"))

    print("2 both loops stale + main down: needs 5 confirms, then takes over")
    io, st = fresh_io(t4=83.5, p2=5, p5=2, t2=84.0, fan2=3), {}
    run_stale(io, st, 4)
    check("4 stale runs: not yet active, no writes", not st.get("active") and not io.writes)
    run_stale(io, st, 1)
    check("5th run: active, takeover notified once (warn)", st.get("active") and [n for n in io.notes if n[1].startswith("autopilot TOOK")] == [("warn", "autopilot TOOK OVER the tents")])
    check("hot watch raised 4x4 port 2 and port 5, and the 2x2 fan", ("number/set_value", E4["p2_set"], 6) in io.writes and ("number/set_value", E4["p5_set"], 3) in io.writes and ("number/set_value", E2["set"], 4) in io.writes)
    check("never wrote ports 1/3/4/6 or the heater", not forbidden_written(io.writes))
    n_before = len(io.writes)
    run_stale(io, st, 1)
    check("2 min later: no repeat write (watch spacing 10 min)", len(io.writes) == n_before)
    run_stale(io, st, 4)
    check("after 10+ min: exactly one more +1 step per fan, never a jump", len(io.writes) - n_before == 2 and ("number/set_value", E2["set"], 5) in io.writes and ("number/set_value", E4["p2_set"], 7) in io.writes and not any(w[2] > 7 for w in io.writes if w[1] == E4["p2_set"]))

    print("3 hand-back per tent as heartbeats return")
    io.set_hb(60, 2000); sim_world_keep(io); cycle(io, st, cfg)
    check("4x4 handed back, 2x2 still owned, active", st["owned"] == {"4x4": False, "2x2": True} and st["active"])
    wr = len(io.writes)
    io.tick(); io.set_hb(60, 60); sim_world_keep(io); cycle(io, st, cfg)
    check("2x2 handed back, autopilot passive again", not st["active"] and [n for n in io.notes if n[1].startswith("autopilot handed")].__len__() == 2)
    io.tick(); io.set_hb(60, 60); cycle(io, st, cfg)
    check("no writes after hand-back", len(io.writes) == wr)

    print("4 heater safety, fan-off lifts")
    io, st = fresh_io(t4=69.4, p2=7, p5=1, heater_pw=10, t2=77, fan2=0, rh2=30), {}
    io.t = io.t.replace(hour=22); sim_world(io, io.t, t4=69.4, p2=7, p5=1, heater_pw=10, t2=77, fan2=0, rh2=30)
    run_stale(io, st, 5)
    w = io.writes
    check("night over-venting: exhaust stepped DOWN, never up", ("number/set_value", E4["p2_set"], 6) in w and not any(x[1] == E4["p2_set"] and x[2] > 7 for x in w))
    check("2x2 fan lifted off 0 to 1", ("number/set_value", E2["set"], 1) in w)
    check("heater / ports 1,3,4,6 untouched", not forbidden_written(w))
    io, st = fresh_io(t4=72.0, p2=0, p5=0, t2=77, fan2=0, mist=35, rh2=30), {}
    io.t = io.t.replace(hour=22); sim_world(io, io.t, t4=72.0, p2=0, p5=0, t2=77, fan2=0, mist=35, rh2=30)
    run_stale(io, st, 5)
    check("4x4 fans lifted off 0 (p2->2, p5->1) and mist cut to 0", ("number/set_value", E4["p2_set"], 2) in io.writes and ("number/set_value", E4["p5_set"], 1) in io.writes and ("number/set_value", E2["h_mist"], 0) in io.writes)

    print("5 gate rules")
    io, st = fresh_io(t4=84.0, small_up=True), {}
    run_stale(io, st, 9)
    check("small rig answers ping: never takes over", not st.get("active") and not io.writes and st.get("gate_runs", 0) == 0)
    io, st = fresh_io(), {}
    run_stale(io, st, 9)
    check("both stale + small rig silent but readings in range: never takes over", not st.get("active") and not io.writes and st.get("gate_runs", 0) == 0)
    io, st = fresh_io(t4=84.0), {}
    io.ents[E4["p2_set"]]["last_changed"] = iso(io.t - timedelta(minutes=10))
    run_stale(io, st, 9)
    check("control changed 10 min ago (someone still controlling): never takes over", not st.get("active") and not io.writes and st.get("gate_runs", 0) == 0)
    io, st = fresh_io(), {}
    run_stale(io, st, 9, a4=60, a2=2000)
    check("only the 2x2 heartbeat stale (4x4 loop alive): never takes over", not st.get("active") and not io.writes)
    io, st = fresh_io(), {}
    io.gw = False
    run_stale(io, st, 9)
    check("Pi cannot reach its gateway: gate count held, never takes over", not st.get("active") and st.get("gate_runs", 0) == 0)
    io, st = fresh_io(), {}
    io.ssh = {"4x4": 100.0, "2x2": 100.0}
    run_stale(io, st, 9)
    check("HA helpers stale but state files fresh over SSH: counted as fresh", not st.get("active"))
    io, st = fresh_io(), {}
    sim_world(io, io.t, t4=84.0)
    run_stale(io, st, 4)
    io.small_up = True; io.set_hb(2000, 2000); cycle(io, st, cfg); io.tick()
    check("gate interrupted by the small rig answering ping resets the count", st.get("gate_runs") == 0)

    print("6 dry run and kill switch")
    io, st = fresh_io(t4=84.0, t2=84.0), {}
    dcfg = Cfg(dryrun=True, live=False)
    run_stale(io, st, 7, cfg_=dcfg)
    check("DRYRUN: would act but wrote nothing and notified nothing", st.get("active") and not io.writes and not io.notes and any("WOULD-WRITE" in l for l in io.logs))
    io, st = fresh_io(t4=84.0), {}
    io.kill = True
    run_stale(io, st, 8)
    check("kill file present: never takes over", not st.get("active") and not io.writes)
    io, st = fresh_io(t4=84.0), {}
    run_stale(io, st, 5)
    assert st["active"]
    io.kill = True; n = len(io.writes); run_stale(io, st, 1)
    check("kill file while active: releases both tents, no more writes", not st["active"] and len(io.writes) == n)

    print("7 no fighting a waking loop")
    io, st = fresh_io(t4=84.0), {}
    run_stale(io, st, 4)
    seq = iter([2000, 2000, 30])        # third heartbeat read (recheck right before writing) is fresh
    orig = io.set_hb
    real_get = io.ha_get
    calls = {"n": 0}
    def get_wake(eid):
        if eid == CYCLE_ENTITY:
            calls["n"] += 1
            if calls["n"] >= 2:
                return {"state": iso(io.t - timedelta(seconds=20)), "last_updated": iso(io.t)}
        return real_get(eid)
    io.ha_get = get_wake
    io.set_hb(2000, 2000); sim_world_keep(io); cycle(io, st, cfg)
    check("4x4 loop wakes between decision and write: write aborted, 4x4 handed back", not any(w[1] in (E4["p2_set"], E4["p5_set"]) for w in io.writes) and st["owned"]["4x4"] is False)

    print("8 write guard and failures")
    for svc, body in (("number/set_value", {"entity_id": f"number.{P4}port_3_on_power", "value": 3}),
                      ("number/set_value", {"entity_id": f"number.{P4}port_1_on_power", "value": 3}),
                      ("number/set_value", {"entity_id": f"number.{P4}port_4_on_power", "value": 3}),
                      ("number/set_value", {"entity_id": f"number.{P4}port_6_on_power", "value": 3}),
                      ("number/set_value", {"entity_id": E2["set"], "value": 0}),
                      ("number/set_value", {"entity_id": E2["h_mist"], "value": 35}),
                      ("humidifier/turn_on", {"entity_id": E2["h_ent"]}),
                      ("switch/turn_off", {"entity_id": f"switch.{P4}port_3_state"})):
        try:
            check_write(svc, body); ok = False
        except WriteRefused:
            ok = True
        check(f"guard refuses {svc} {body['entity_id'].split('.')[-1]} {body.get('value', '')}", ok)
    io, st = fresh_io(t4=84.0, t2=77.0), {}
    io.fail_writes = True
    run_stale(io, st, 5)
    check("failed writes raise a warn notification (no urgent)", any(n[1].startswith("autopilot write failed") and n[0] == "warn" for n in io.notes) and not any(n[0] == "urgent" for n in io.notes))

    print("9 HA down while both rigs down")
    io, st = fresh_io(), {}
    io.ha_up = False
    io.ble = {"temp_c": 24.0, "rh": 55.0, "vpd": 1.0, "fan": 1}
    run_stale(io, st, 9)
    check("HA down, 2x2 BLE reading in range: never takes over", not st.get("active"))
    io, st = fresh_io(), {}
    io.ha_up = False
    io.ble = {"temp_c": 29.5, "rh": 50.0, "vpd": 1.5, "fan": 1}
    run_stale(io, st, 5)
    check("takes over, notifies the limit, writes nothing", st.get("active") and not io.writes and any("NOT reachable" in l or "unreachable" in l or "cannot" in l.lower() for l in io.logs))

    print("9b direct BLE for the 2x2 fan when HA is down (ALLOW_DIRECT_BLE=1)")
    bcfg = Cfg(dryrun=False, live=True, allow_ble=True)
    io, st = fresh_io(), {}
    io.ha_up = False
    io.ble = {"temp_c": 29.5, "rh": 50.0, "vpd": 1.5, "fan": 2}
    run_stale(io, st, 5, cfg_=bcfg)
    check("takes over and steps the 2x2 fan +1 over BLE only (no HA, no mist, no 4x4)", st.get("active") and io.writes == [("ble", "tent2x2/port1", 3)])
    io, st = fresh_io(), {}
    io.ha_up = False
    io.ble = {"temp_c": 29.5, "rh": 50.0, "vpd": 1.5, "fan": 2}
    run_stale(io, st, 5, cfg_=Cfg(dryrun=True, live=False, allow_ble=True))
    check("BLE path in DRYRUN: would-write only", st.get("active") and not io.writes and any("WOULD-WRITE 2x2" in l and '"via": "ble"' in l for l in io.logs))
    try:
        SimIO().ble_fan(0); okg = False
    except WriteRefused:
        okg = True
    check("guard refuses BLE fan level 0", okg)

    print("9c main-rig step-in tier coordination (never two writers on the 4x4)")
    def mst(io, mode="LIVE", able=True, age=30):
        return lambda: {"mode": mode, "can_act": able, "active": False, "ts": io.t.timestamp() - age}   # refreshed each run like the real one
    io, st = fresh_io(t4=84.0, t2=84.0), {}
    io.main_status = mst(io)
    run_stale(io, st, 5)
    check("main tier LIVE+able: Pi takes the 2x2 only, never writes the 4x4", st.get("active") and st["owned"] == {"4x4": False, "2x2": True} and not any(w[1] in (E4["p2_set"], E4["p5_set"]) for w in io.writes))
    io.main_status = mst(io, able=False); run_stale(io, st, 1)
    check("main tier reports it cannot act: Pi takes the 4x4 too", st["owned"]["4x4"] is True)
    io.main_status = mst(io); run_stale(io, st, 1)
    check("main tier able again: Pi releases the 4x4", st["owned"]["4x4"] is False)
    io, st = fresh_io(t4=84.0), {}
    io.main_status = mst(io, mode="DRY-RUN"); run_stale(io, st, 5)
    check("main tier only DRY-RUN: Pi owns both", st.get("active") and st["owned"] == {"4x4": True, "2x2": True})
    io, st = fresh_io(t4=84.0), {}
    io.main_status = mst(io, age=900); run_stale(io, st, 5)
    check("main tier status stale (>6 min): Pi owns both", st["owned"]["4x4"] is True)
    io, st = fresh_io(t4=84.0), {}
    io.main_status = lambda: None; run_stale(io, st, 5)
    check("main rig unreachable: Pi owns both", st["owned"]["4x4"] is True)
    check("hb ages recorded for the main tier", st.get("hb_age", {}).get("4x4") == 2000)

    print("9d port 2 on controller Auto")
    io, st = fresh_io(t4=84.0, p2=5, p5=2), {}
    io.ents[E4["p2_mode"]] = {"state": "Auto", "last_updated": iso(io.t), "last_changed": iso(io.t - timedelta(hours=2))}
    run_stale(io, st, 5)
    check("p2 in Auto: never writes port 2 on_power, still steps port 5", st.get("active") and not any(w[1] == E4["p2_set"] for w in io.writes) and any(w[1] == E4["p5_set"] for w in io.writes))

    print("10 urgent only when it cannot keep the tent in range")
    io, st = fresh_io(t4=88.0, p2=8, p5=3, t2=77.0), {}
    run_stale(io, st, 9)
    check("4x4 stays 88F for 3 takeover runs: ONE urgent", [n for n in io.notes if n[0] == "urgent"].__len__() == 1)

    print("SELFTEST", "PASSED" if not fails else f"FAILED: {fails}")
    log(f"SELFTEST {'PASSED' if not fails else 'FAILED ' + str(fails)} (simulated clock/IO only; no HA writes, no notifications, no service stopped)")
    return 0 if not fails else 1


def main():
    ap = argparse.ArgumentParser(description="tentai-pi fallback autopilot")
    ap.add_argument("--once", action="store_true", help="one cycle (what the timer runs)")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--selftest", action="store_true", help="synthetic scenarios, no network")
    ap.add_argument("--simulate", action="store_true", help="real readings, simulated stale heartbeats, nothing written or sent")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.simulate:
        return run_simulation()
    if a.status:
        return cmd_status()
    return run_once()


if __name__ == "__main__":
    raise SystemExit(main())
