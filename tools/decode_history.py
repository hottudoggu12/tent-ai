#!/usr/bin/env python3
"""Write history/cloud_4x4_decoded.csv: in-tent vs room values in real units. Read-only on inputs."""
import csv, sys
from pathlib import Path
sys.path.insert(0, str(Path.home() / "tentai"))
import history_cols as H

SRC = Path.home() / "tentai/history/cloud_Grow_Controller_4x4.csv"
OUT = Path.home() / "tentai/history/cloud_4x4_decoded.csv"
cols = ["ts_utc", "ts_local_et",
        "tent_temp_f", "tent_rh_pct", "tent_vpd_kpa", "tent_probe_sensor_port",
        "room_temp_f", "room_rh_pct", "room_vpd_kpa",
        "co2_ppm", "light_sensor_level_0_10", "co2_sensor_port",
        "out1_light_speed", "out2_exhaust_speed", "out3_heater_speed", "out4_dehum_speed",
        "out5_canopy_fan_speed", "out6_light_fan_speed", "out7_speed", "out8_speed",
        "out2_exhaust_auto", "out5_canopy_auto"]
n = 0
with open(SRC, newline="") as f, open(OUT, "w", newline="") as o:
    w = csv.writer(o); w.writerow(cols)
    for r in csv.DictReader(f):
        t, rh, v, port = H.tent_probe(r)
        rt, rrh, rv = H.room(r)
        c, lt, cport = H.co2_light(r)
        w.writerow([r["ts_utc"], r["ts_local_et"], t, rh, v, port or "", rt, rrh, rv,
                    c if c is not None else "", lt if lt is not None else "", cport or "",
                    r["port1_speed"], r["port2_speed"], r["port3_speed"], r["port4_speed"],
                    r["port5_speed"], r["port6_speed"], r["port7_speed"], r["port8_speed"],
                    r["port2_auto"], r["port5_auto"]])
        n += 1
print("wrote", OUT, n, "rows")
