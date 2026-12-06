#!/usr/bin/env python3
"""AC Infinity Controller 69 (BLE) <-> MQTT/Home Assistant bridge for the 2x2 tent.

Sensors come from passive BLE advertisements (never connects).
Control is limited to PORT 1 (inline fan) and only two parameters: work mode (tag 16) and
on-level (tag 18). It connects briefly, writes, reads back, and disconnects.
The light port (2) and everything else are never written. Level writes are hard bounded to 0..10."""
import asyncio, json, os, signal, sys, time
import paho.mqtt.client as mqtt
from bleak import BleakScanner
from ac_infinity_ble import ACInfinityController, parse_manufacturer_data, ControllerMode

MID = 0x902
NAME_PREFIX = "ACI"
PUBLISH_EVERY = 30
STALE_AFTER = 120
RESTART_AFTER = 300
FAN_PORT = 1                    # the ONLY port this service will ever write
LEVEL_MIN, LEVEL_MAX = 0, 10    # hard bounds for level writes (AI may use 0; stale/pause must not leave it off)
READ_EVERY = 1800               # periodic brief read of mode/level setting
MIN_WRITE_GAP = 20              # seconds between writes (flood guard)
LOCAL_DIR = "/var/lib/tentai-pi/ble-cmd"   # Pi autopilot fallback: request.json -> result.json (fan level 1..10 only)
BASE = "tent2x2"
AVAIL, STATE = f"{BASE}/availability", f"{BASE}/state"
T_SET, T_SETSTATE, T_MODE = f"{BASE}/fan/set", f"{BASE}/fan/level_set", f"{BASE}/fan/mode"
T_CMD, T_RESULT = f"{BASE}/fan/cmd", f"{BASE}/fan/result"
ORIG = os.path.expanduser("~/tent2x2/original_port1.json")
DEV = {"identifiers": ["tent2x2_ac_infinity_c69"], "name": "Tent 2x2", "manufacturer": "AC Infinity",
       "model": "Controller 69 (Bluetooth)"}
MODE_NAMES = {m.value: m.name.lower() for m in ControllerMode}

def load_env(p):
    d = {}
    for line in open(p):
        if "=" in line:
            k, v = line.rstrip("\n").split("=", 1); d[k] = v
    return d

def log(*a): print(*a, flush=True)

env = load_env(os.path.expanduser("~/tent2x2/mqtt.env"))
cl = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="tent2x2-ble")
cl.username_pw_set(env["MQTT_USER"], env["MQTT_PASS"])
cl.will_set(AVAIL, "offline", retain=True)
cl.reconnect_delay_set(2, 60)

SENSORS = [
    ("temperature", "Temperature", "temperature", "°C", "{{ value_json.temp_c }}", STATE),
    ("humidity", "Humidity", "humidity", "%", "{{ value_json.rh }}", STATE),
    ("vpd", "VPD", None, "kPa", "{{ value_json.vpd }}", STATE),
    ("fan_level", "Fan Level", None, None, "{{ value_json.fan }}", STATE),
    ("rssi", "Bluetooth Signal", "signal_strength", "dBm", "{{ value_json.rssi }}", STATE),
    ("fan_mode", "Fan Mode", None, None, "{{ value }}", T_MODE),
]
CMDQ: asyncio.Queue = None
LOOP = None

def on_connect(c, u, flags, rc, props=None):
    for key, name, dc, unit, tpl, topic in SENSORS:
        cfg = {"name": name, "unique_id": f"tent2x2_{key}", "state_topic": topic, "value_template": tpl,
               "availability_topic": AVAIL, "device": DEV}
        if key != "fan_mode": cfg["state_class"] = "measurement"
        if dc: cfg["device_class"] = dc
        if unit: cfg["unit_of_measurement"] = unit
        if key == "rssi": cfg["entity_category"] = "diagnostic"
        cfg["icon"] = {"fan_level": "mdi:fan", "vpd": "mdi:water-percent", "fan_mode": "mdi:fan-auto"}.get(key, cfg.get("icon"))
        if cfg["icon"] is None: del cfg["icon"]
        c.publish(f"homeassistant/sensor/tent2x2/{key}/config", json.dumps(cfg), retain=True)
    num = {"name": "Fan Level Setting", "unique_id": "tent2x2_fan_level_setting", "command_topic": T_SET,
           "state_topic": T_SETSTATE, "availability_topic": AVAIL, "min": LEVEL_MIN, "max": LEVEL_MAX, "step": 1,
           "mode": "box", "icon": "mdi:fan-speed-1", "device": DEV}
    c.publish("homeassistant/number/tent2x2/fan_level_setting/config", json.dumps(num), retain=True)
    c.subscribe([(T_SET, 0), (T_CMD, 0)])
    # After a reconnect the broker has often already published our LWT
    # "offline". set_avail() would skip a new "online" if avail_state is
    # still "online" in memory, so reset it and let the main loop republish.
    # force set_avail to republish after MQTT reconnect
    global avail_state
    avail_state = None
    log("mqtt connected rc=", rc, "(avail_state reset)")

def on_message(c, u, msg):
    try:
        LOOP.call_soon_threadsafe(CMDQ.put_nowait, (msg.topic, msg.payload.decode().strip()))
    except Exception as e:
        log("enqueue failed", e)

cl.on_connect = on_connect
cl.on_message = on_message
cl.connect_async(env["MQTT_HOST"], int(env.get("MQTT_PORT", 1883)), 60)

latest = {}
last_adv = 0.0
avail_state = None
cur_dev = None   # (BLEDevice, AdvertisementData)
port1_is_fan = False
last_write = 0.0

def set_avail(s):
    global avail_state
    if s != avail_state:
        cl.publish(AVAIL, s, retain=True); avail_state = s; log("availability", s)

def cb(dev, adv):
    global last_adv, cur_dev
    if MID in adv.manufacturer_data and (dev.name or adv.local_name or "").startswith(NAME_PREFIX):
        try:
            s = parse_manufacturer_data(adv.manufacturer_data[MID])
        except Exception:
            return
        if s.tmp is None or s.hum is None:
            return
        cur_dev = (dev, adv)
        latest.update(temp_c=round(s.tmp, 2), rh=round(s.hum, 1),
                      vpd=None if s.vpd is None else round(s.vpd, 2), fan=s.fan, rssi=adv.rssi)
        last_adv = time.time()

def result(ok, msg, **kw):
    log("RESULT", ok, msg, kw)
    cl.publish(T_RESULT, json.dumps({"ok": ok, "msg": msg, "ts": time.time(), **kw}), retain=False)

def publish_port1(st):
    cl.publish(T_MODE, MODE_NAMES.get(st.mode, str(st.mode)), retain=True)
    if st.level_on is not None:
        cl.publish(T_SETSTATE, str(st.level_on), retain=True)

async def session(do):
    """Brief connection: run do(controller), always disconnect. Scanner is paused by the caller."""
    dev, adv = cur_dev
    c = ACInfinityController(dev, advertisement_data=adv)
    try:
        async with asyncio.timeout(40):
            return await do(c)
    finally:
        try:
            async with asyncio.timeout(10):
                await c.stop()
        except Exception as e:
            log("stop error", type(e).__name__)

async def read_port1(c):
    global port1_is_fan
    if not port1_is_fan:
        await c.refresh_telemetry()
        p = c.state.ports.get(FAN_PORT)
        if p is None or p.kind != "fan" or not p.connected:
            raise RuntimeError(f"port {FAN_PORT} is not a connected fan: {p}")
        port1_is_fan = True
    await c.update(FAN_PORT)
    return c.state.ports[FAN_PORT]

async def do_read():
    st = await session(read_port1)
    publish_port1(st)
    if not os.path.exists(ORIG):
        json.dump({"mode": st.mode, "level_on": st.level_on, "level_off": st.level_off,
                   "saved": time.strftime("%Y-%m-%d %H:%M:%S")}, open(ORIG, "w"))
        os.chmod(ORIG, 0o600)
    return st

async def do_write(level=None, mode=None):
    """Write only tag 16 (mode) and/or tag 18 (level) on port 1, verify by readback."""
    global last_write
    if level is not None and not (LEVEL_MIN <= level <= LEVEL_MAX):
        raise ValueError(f"level {level} outside {LEVEL_MIN}..{LEVEL_MAX}")
    if mode is not None and mode not in (ControllerMode.ON, ControllerMode.AUTO):
        raise ValueError("mode must be ON or AUTO")
    async def go(c):
        before = await read_port1(c)
        values = {}
        if mode is not None and before.mode != mode: values[16] = bytes([int(mode)])
        if level is not None and before.level_on != level: values[18] = bytes([level])
        if not values:
            return before, before, "no change needed"
        cmd = c._protocol.set_parameters(c.state, FAN_PORT, values, c.sequence)
        data = await c._send_command(cmd)
        c._protocol.validate_ack(data, c.state, FAN_PORT, set(values))
        await asyncio.sleep(1.0)
        after = await read_port1(c)
        return before, after, "written"
    last_err = None
    for attempt in range(1, 4):
        try:
            before, after, note = await session(go)
            if level is not None and after.level_on != level or (mode is not None and after.mode != mode):
                raise RuntimeError(f"readback mismatch: mode {after.mode} level_on {after.level_on}")
            last_write = time.time()
            publish_port1(after)
            return before, after, note
        except Exception as e:
            last_err = e
            log(f"write attempt {attempt} failed: {type(e).__name__}: {e}")
            await asyncio.sleep(3)
    raise last_err

async def handle(scanner, topic, payload):
    global last_write
    if cur_dev is None:
        return result(False, "controller not seen yet")
    if topic == T_SET:
        try:
            lv = int(float(payload))
        except ValueError:
            return result(False, f"bad level {payload!r}")
        if not (LEVEL_MIN <= lv <= LEVEL_MAX):
            cl.publish(T_SETSTATE, str(lv_cache.get("level")), retain=True) if lv_cache.get("level") else None
            return result(False, f"level {lv} rejected (allowed {LEVEL_MIN}..{LEVEL_MAX})")
        if time.time() - last_write < MIN_WRITE_GAP:
            return result(False, "write rate limited")
    await scanner.stop()
    try:
        if topic == T_SET:
            b, a, note = await do_write(level=lv)
            lv_cache["level"] = a.level_on
            result(True, f"{note}: level_on {b.level_on}->{a.level_on}, mode {MODE_NAMES.get(a.mode)}", level=a.level_on, mode=MODE_NAMES.get(a.mode))
        else:  # T_CMD json or word
            cmd = payload.lower()
            if cmd == "read":
                st = await do_read(); result(True, "read", mode=MODE_NAMES.get(st.mode), level_on=st.level_on, level_off=st.level_off)
            elif cmd == "mode_on":
                b, a, note = await do_write(mode=ControllerMode.ON); result(True, f"{note}: mode {MODE_NAMES.get(b.mode)}->{MODE_NAMES.get(a.mode)}")
            elif cmd == "mode_auto":
                b, a, note = await do_write(mode=ControllerMode.AUTO); result(True, f"{note}: mode {MODE_NAMES.get(b.mode)}->{MODE_NAMES.get(a.mode)}")
            elif cmd.startswith("level_on_cap:"):
                lv2 = int(cmd.split(":")[1]); b, a, note = await do_write(level=lv2); result(True, f"{note}: level_on {b.level_on}->{a.level_on}")
            else:
                result(False, f"unknown cmd {cmd}")
    except Exception as e:
        result(False, f"{type(e).__name__}: {e}")
    finally:
        try:
            await scanner.start()
        except Exception as e:
            log("scanner restart failed", e); sys.exit(1)

lv_cache = {}

def local_result(rid, ok, msg, **kw):
    log("LOCAL RESULT", rid, ok, msg, kw)
    tmp = os.path.join(LOCAL_DIR, ".result.tmp")
    with open(tmp, "w") as f:
        json.dump({"id": rid, "ok": ok, "msg": msg, "ts": time.time(), **kw}, f)
    os.replace(tmp, os.path.join(LOCAL_DIR, "result.json"))

async def handle_local(scanner):
    """Local fallback channel for the Pi autopilot when the MQTT broker (on HA) is down.
    Same single BLE link, same write/readback path, but only fan levels 1..10 (never off, never mode/mist)."""
    global last_write
    path = os.path.join(LOCAL_DIR, "request.json")
    try:
        with open(path) as f:
            req = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        log("bad local request", type(e).__name__)
        try: os.remove(path)
        except Exception: pass
        return
    try: os.remove(path)
    except Exception: pass
    rid, lv = req.get("id"), req.get("level")
    if time.time() - float(req.get("ts") or 0) > 90:
        return local_result(rid, False, "request too old")
    if not isinstance(lv, int) or not (1 <= lv <= LEVEL_MAX):
        return local_result(rid, False, f"level {lv!r} rejected (local channel allows 1..{LEVEL_MAX})")
    if cur_dev is None:
        return local_result(rid, False, "controller not seen yet")
    if time.time() - last_write < MIN_WRITE_GAP:
        return local_result(rid, False, "write rate limited")
    await scanner.stop()
    try:
        b, a, note = await do_write(level=lv)
        lv_cache["level"] = a.level_on
        local_result(rid, True, f"{note}: level_on {b.level_on}->{a.level_on}, mode {MODE_NAMES.get(a.mode)}", level=a.level_on, before=b.level_on, mode=MODE_NAMES.get(a.mode))
    except Exception as e:
        local_result(rid, False, f"{type(e).__name__}: {e}")
    finally:
        try:
            await scanner.start()
        except Exception as e:
            log("scanner restart failed", e); sys.exit(1)

async def main():
    global CMDQ, LOOP
    LOOP = asyncio.get_running_loop(); CMDQ = asyncio.Queue()
    cl.loop_start()
    stop = asyncio.Event()
    for sg in (signal.SIGTERM, signal.SIGINT):
        LOOP.add_signal_handler(sg, stop.set)
    t0 = time.time(); last_pub = 0.0; last_read = 0.0
    scanner = BleakScanner(cb)
    await scanner.start()
    try:
        while not stop.is_set():
            try:
                topic, payload = await asyncio.wait_for(CMDQ.get(), 5)
                await handle(scanner, topic, payload)
            except asyncio.TimeoutError:
                pass
            await handle_local(scanner)
            now = time.time()
            if now - (last_adv or t0) > RESTART_AFTER:
                log("no adverts, exiting for restart"); set_avail("offline"); await asyncio.sleep(1); sys.exit(1)
            if now - last_pub >= PUBLISH_EVERY:
                last_pub = now
                if last_adv and now - last_adv <= STALE_AFTER:
                    set_avail("online")
                    cl.publish(STATE, json.dumps(latest), retain=True)
                    log("pub", latest)
                else:
                    set_avail("offline")
            if cur_dev and now - last_read >= READ_EVERY and now - t0 > 20:
                last_read = now
                await scanner.stop()
                try:
                    st = await do_read(); lv_cache["level"] = st.level_on
                    log("read port1 mode", MODE_NAMES.get(st.mode), "level_on", st.level_on, "level_off", st.level_off)
                except Exception as e:
                    log("periodic read failed", type(e).__name__, e)
                finally:
                    await scanner.start()
    finally:
        set_avail("offline"); await asyncio.sleep(0.5)
        try: await scanner.stop()
        except Exception: pass
        cl.loop_stop(); cl.disconnect()

asyncio.run(main())
