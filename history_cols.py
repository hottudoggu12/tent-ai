#!/usr/bin/env python3
"""Decode the AC Infinity cloud 4x4 history columns into real units.

The cloud export stores each sensor channel x0.1 of the real value (value * 10 = real).
Sensor channels (verified against HA entities and lights/heater/fan responses):
  s4_p7 / s6_p7 / s7_p7  = controller BUILT-IN sensor (temp F, RH %, VPD kPa). This sits OUTSIDE the
                           tent (room air). The headline temperature_f / humidity_pct / vpd_kpa
                           columns are an exact copy of these three.
  s0_p2 / s2_p2 / s3_p2  = IN-TENT probe on sensor port 2 (temp F, RH %, VPD kPa), until 2026-10-11 12:48 ET.
  s0_p1 / s2_p1 / s3_p1  = IN-TENT probe on sensor port 1, from 2026-10-11 12:59 ET (what Home Assistant
                           calls sensor.grow_controller_4x4_probe_sensor_probe_*). The probe was moved
                           from port 2 to port 1 on Oct 11 and the CO2 + light sensor went the other way.
  s11_p1 / s11_p2        = CO2 ppm (x10), s12_p1 / s12_p2 = light level 0-10 (CO2 sensor on port 1 until
                           Oct 11 12:47 ET, then on port 2).
"""
from __future__ import annotations


def _f(x):
    if x in ("", None):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _x10(row, key):
    v = _f(row.get(key))
    return None if v is None else round(v * 10.0, 3)


def tent_probe(row):
    """In-tent probe (temp_f, rh, vpd, port) for one cloud row. Missing => (None, None, None, None)."""
    for port in ("p2", "p1"):
        t = _x10(row, f"s0_{port}")
        rh = _x10(row, f"s2_{port}")
        if t is not None and rh is not None:
            return t, rh, _x10(row, f"s3_{port}"), port
    return None, None, None, None


def room(row):
    """Controller built-in sensor = room air OUTSIDE the tent (temp_f, rh, vpd)."""
    t, rh, v = _x10(row, "s4_p7"), _x10(row, "s6_p7"), _x10(row, "s7_p7")
    if t is None:  # fall back to headline columns, which are the same sensor
        t, rh, v = _f(row.get("temperature_f")), _f(row.get("humidity_pct")), _f(row.get("vpd_kpa"))
    return t, rh, v


def co2_light(row):
    for port in ("p2", "p1"):
        c = _x10(row, f"s11_{port}")
        if c is not None:
            return c, _f(row.get(f"s12_{port}")), port
    return None, None, None
