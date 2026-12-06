#!/usr/bin/env python3
"""Read a DHT11 on GPIO4 (physical pin 7) as the 2x2 room/ambient sensor.

Quiet if the sensor is missing or not wired yet. Logs successful reads to
/srv/tentbackups/logs/dht11_room2x2.csv and publishes to Home Assistant
via the REST API (no HA restart). Never prints the HA token. Does not
touch BLE, autopilot env, or tent backups.
"""
from __future__ import annotations

import os as _os
_os.environ.setdefault("HOME", _os.path.expanduser("~piuser") or "/home/piuser")

import csv
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# BCM GPIO4 = physical pin 7. Chip 0 is pinctrl-bcm2835 on this Pi.
GPIO_CHIP = int(os.environ.get("DHT11_GPIOCHIP", "0"))
GPIO_PIN = int(os.environ.get("DHT11_GPIO", "4"))
TZ = ZoneInfo("America/New_York")
UTC = timezone.utc
LOG = Path(os.environ.get("DHT11_LOG", "/srv/tentbackups/logs/dht11_room2x2.csv"))
STATUS = Path(os.environ.get("DHT11_STATUS", "/srv/tentbackups/logs/dht11_room2x2.status"))
TOKEN_FILE = Path(os.path.expanduser("~/.config/tent/ha_token.txt"))
HA_URLS = [
    os.environ.get("TENTAI_PI_HA_URL", "http://ha.example.lan"),
    os.environ.get("TENTAI_PI_HA_URL_TS", "http://ha-ts.example.lan"),
]
COLS = ["ts_utc", "ts_local_et", "temp_c", "temp_f", "rh_pct", "vpd_kpa", "gpio", "status"]
RETRIES = 4


def _c_to_f(c):
    return round(c * 9.0 / 5.0 + 32.0, 1)


def _vpd_kpa(temp_f, rh):
    t_c = (temp_f - 32.0) * 5.0 / 9.0
    svp = 0.6108 * math.exp((17.27 * t_c) / (t_c + 237.3))
    return round(svp * (1.0 - rh / 100.0), 2)


def _now():
    return datetime.now(TZ)


def read_dht11(chip=GPIO_CHIP, pin=GPIO_PIN, retries=RETRIES):
    """Bit-bang a DHT11 using lgpio. Return (temp_c, rh) or None if absent/failed."""
    try:
        import lgpio
    except ImportError:
        _set_status("no_lgpio")
        return None
    last_err = "no_response"
    for attempt in range(retries):
        h = None
        try:
            h = lgpio.gpiochip_open(chip)
            # Start signal: line low >= 18 ms, then release.
            lgpio.gpio_claim_output(h, pin, 1)
            time.sleep(0.05)
            lgpio.gpio_write(h, pin, 0)
            time.sleep(0.020)
            lgpio.gpio_write(h, pin, 1)
            time.sleep(0.00003)
            lgpio.gpio_free(h, pin)
            lgpio.gpio_claim_input(h, pin, lgpio.SET_PULL_UP)
            bits = _sample_bits(h, pin, lgpio)
            if bits is not None:
                return bits
        except Exception as e:
            last_err = type(e).__name__
        finally:
            if h is not None:
                try:
                    lgpio.gpio_free(h, pin)
                except Exception:
                    pass
                try:
                    lgpio.gpiochip_close(h)
                except Exception:
                    pass
        time.sleep(0.4 + 0.2 * attempt)
    _set_status("waiting" if last_err in ("no_response", "Timeout") else last_err)
    return None


def _sample_bits(h, pin, lgpio, timeout_s=0.1):
    """Read the 40-bit DHT frame after the start pulse. Timing-sensitive."""
    deadline = time.monotonic() + timeout_s

    def wait_level(want, max_us=200):
        t0 = time.monotonic_ns()
        while True:
            try:
                v = lgpio.gpio_read(h, pin)
            except Exception:
                return None
            if v == want:
                return (time.monotonic_ns() - t0) / 1000.0
            if (time.monotonic_ns() - t0) / 1000.0 > max_us:
                return None
            if time.monotonic() > deadline:
                return None

    # Sensor pulls low ~80us, high ~80us, then data bits.
    if wait_level(0, 200) is None:
        return None
    if wait_level(1, 200) is None:
        return None
    if wait_level(0, 200) is None:
        return None
    data = []
    for _ in range(40):
        if wait_level(1, 200) is None:
            return None
        # High pulse width: ~26us = 0, ~70us = 1
        high_us = wait_level(0, 200)
        if high_us is None:
            return None
        data.append(1 if high_us > 45 else 0)
    if len(data) != 40:
        return None
    b = [0, 0, 0, 0, 0]
    for i, bit in enumerate(data):
        b[i // 8] = (b[i // 8] << 1) | bit
    if ((b[0] + b[1] + b[2] + b[3]) & 0xFF) != b[4]:
        return None
    rh = b[0] + b[1] / 10.0  # DHT11 usually integer RH in b[0]; keep tolerant
    if b[1] == 0:
        rh = float(b[0])
    temp = b[2] + b[3] / 10.0
    if b[3] == 0:
        temp = float(b[2])
    if rh < 0 or rh > 100 or temp < 0 or temp > 60:
        return None
    return (temp, rh)


def _set_status(s):
    try:
        prev = STATUS.read_text(encoding="utf-8").strip() if STATUS.exists() else ""
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        STATUS.write_text(s + "\n", encoding="utf-8")
        # Journal only on change, so a missing sensor stays quiet after the first note.
        if prev != s:
            if s == "ok":
                print(f"dht11: sensor reading on GPIO{GPIO_PIN}", flush=True)
            elif s == "waiting":
                print(f"dht11: waiting for sensor on GPIO{GPIO_PIN} (physical pin 7); will retry quietly", flush=True)
    except OSError:
        pass


def _append(row):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    new = not LOG.exists() or LOG.stat().st_size == 0
    with LOG.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        if new:
            w.writeheader()
        w.writerow(row)


def _ha_post(entity, state, attrs):
    """Publish a state via HA REST API. Swallow errors. Never print the token."""
    if not TOKEN_FILE.exists():
        return False
    try:
        token = TOKEN_FILE.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return False
    if not token:
        return False
    body = json.dumps({"state": state, "attributes": attrs}).encode()
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    for base in HA_URLS:
        base = (base or "").rstrip("/")
        if not base:
            continue
        req = urllib.request.Request(
            f"{base}/api/states/{entity}", data=body, headers=headers, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                r.read()
                return True
        except Exception:
            continue
    return False


def publish_ha(temp_f, rh, vpd):
    common = {"source": "dht11", "gpio": f"GPIO{GPIO_PIN}", "icon": "mdi:thermometer"}
    _ha_post("sensor.tent_2x2_room_temperature", f"{temp_f:.1f}", {
        **common, "friendly_name": "2x2 room temperature (DHT11)",
        "unit_of_measurement": "°F", "device_class": "temperature", "state_class": "measurement",
    })
    _ha_post("sensor.tent_2x2_room_humidity", f"{rh:.0f}", {
        **common, "friendly_name": "2x2 room humidity (DHT11)",
        "unit_of_measurement": "%", "device_class": "humidity", "state_class": "measurement", "icon": "mdi:water-percent",
    })
    _ha_post("sensor.tent_2x2_room_vpd", f"{vpd:.2f}", {
        **common, "friendly_name": "2x2 room VPD (DHT11)",
        "unit_of_measurement": "kPa", "state_class": "measurement", "icon": "mdi:molecule",
    })


def run():
    reading = read_dht11()
    now = _now()
    if not reading:
        # Stay quiet; status file already updated on change.
        return 0
    temp_c, rh = reading
    temp_f = _c_to_f(temp_c)
    vpd = _vpd_kpa(temp_f, rh)
    _set_status("ok")
    _append({
        "ts_utc": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ts_local_et": now.isoformat(timespec="seconds"),
        "temp_c": temp_c, "temp_f": temp_f, "rh_pct": rh, "vpd_kpa": vpd,
        "gpio": GPIO_PIN, "status": "ok",
    })
    try:
        publish_ha(temp_f, rh, vpd)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception:
        # Never crash the timer; stay quiet if unwired or the bus is busy.
        _set_status("error")
        sys.exit(0)
