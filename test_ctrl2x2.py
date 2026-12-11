import unittest
import sys
import os
from datetime import datetime, timedelta
import zoneinfo
import ctrl2x2 as CX

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TZ = zoneinfo.ZoneInfo("America/New_York")

class TestCtrl2x2(unittest.TestCase):

    def test_smooth_rh(self):
        now = datetime(2026, 12, 7, 12, 0, tzinfo=TZ)
        old = now - timedelta(minutes=6)
        pts = [(old, 55), (now - timedelta(minutes=4), 62), (now - timedelta(minutes=2), 64)]
        self.assertEqual(CX.smooth_rh(pts, now, minutes=5.0), 63.0)
        self.assertIsNone(CX.smooth_rh([], now))
        self.assertEqual(CX.smooth_rh([], now, current=70), 70.0)

    def test_apply_smoothing(self):
        now = datetime(2026, 12, 7, 12, 0, tzinfo=TZ)
        r = {
            "rh": 69.0,
            "t": 76.0,
            "bands": {"rh": [62, 70], "vpd": [0.9, 1.1]},
            "status": {"rh": "ok"},
        }
        rh_points_raw = [
            (now - timedelta(minutes=4), 63),
            (now - timedelta(minutes=3), 64),
            (now - timedelta(minutes=2), 62),
            (now - timedelta(minutes=1), 63),
        ]
        c = {
            "deadband": {"temp": 0.3, "rh": 1.0, "vpd": 0.03},
            "rh": [62, 70],
            "vpd": [0.9, 1.1],
            "rh_smooth_min": 5,
            "sensor_offsets": {"tent_rh": 0.0},
        }
        out = CX.apply_smoothing(r.copy(), rh_points_raw, now, c)
        self.assertEqual(out["rh_now"], 69.0)
        self.assertEqual(out["rh"], 63.0)
        self.assertAlmostEqual(out["vpd"], CX.svp_kpa(76.0) * (1 - 0.63), places=5)
        self.assertEqual(out["status"]["rh"], "ok")

    def test_apply_smoothing_noop(self):
        now = datetime(2026, 12, 7, 12, 0, tzinfo=TZ)
        r = {"rh": 65.0, "t": 75.0}
        c = {"rh_smooth_min": 0, "deadband": {"rh": 1.0, "vpd": 0.03}, "rh": [62, 70], "vpd": [0.9, 1.1]}
        out = CX.apply_smoothing(r.copy(), [], now, c)
        self.assertEqual(out["rh"], 65.0)

    def test_floor_return(self):
        now = datetime(2026, 12, 7, 12, 0, tzinfo=TZ)
        c = {
            "deadband": {"temp": 0.3, "rh": 1.0, "vpd": 0.03},
            "rh": [62, 70],
            "vpd": [0.9, 1.1],
            "exhaust_floor": 1,
            "max_changes_per_hour": 3,
            "rh_smooth_min": 5,
            "sensor_offsets": {"tent_rh": 0.0},
            "floor_return": {
                "enabled": True,
                "rh": 68,
                "pred_rh": 72,
                "max_dwell_min": 25,
                "ahead_min": 5,
                "watch_min": 3.5,
                "watch_rh": 68,
            },
        }
        st_base = {"hist": []}

        # RH 68.5 -> True
        r = {"setting": 0, "ctl_mode": "on", "rh": 68.5}
        self.assertTrue(CX.floor_return(r, {}, st_base, c, now)[0])

        # predicted 73.3 -> True
        tr = {"rh": 40.0}
        r = {"setting": 0, "ctl_mode": "on", "rh": 60.0}
        self.assertTrue(CX.floor_return(r, tr, st_base, c, now)[0])

        # dwell 26 min -> True
        hist = [{"dir": "down", "to": 0, "ts": (now - timedelta(minutes=26)).isoformat()}]
        st = {"hist": hist, "last_change": (now - timedelta(minutes=26)).isoformat()}
        r = {"setting": 0, "ctl_mode": "on", "rh": 60.0}
        self.assertTrue(CX.floor_return(r, {}, st, c, now)[0])

        # dwell 5 min -> False
        hist = [{"dir": "down", "to": 0, "ts": (now - timedelta(minutes=5)).isoformat()}]
        st = {"hist": hist, "last_change": (now - timedelta(minutes=5)).isoformat()}
        r = {"setting": 0, "ctl_mode": "on", "rh": 60.0}
        self.assertFalse(CX.floor_return(r, {}, st, c, now)[0])

        # setting 1 -> False
        r = {"setting": 1, "ctl_mode": "on", "rh": 60.0}
        self.assertFalse(CX.floor_return(r, {}, st_base, c, now)[0])

        # enabled False -> False
        c2 = c.copy()
        c2["floor_return"] = {"enabled": False}
        r = {"setting": 0, "ctl_mode": "on", "rh": 68.5}
        self.assertFalse(CX.floor_return(r, {}, st_base, c2, now)[0])

    def test_floor_entry_budget_ok(self):
        c = {"max_changes_per_hour": 3, "floor_return": {"enabled": True}}
        self.assertTrue(CX.floor_entry_budget_ok([{}], c))
        self.assertFalse(CX.floor_entry_budget_ok([{}, {}], c))

    def test_night_rh_guard_up(self):
        c = {
            "night_rh_guard": {
                "enabled": True,
                "margin": 2,
                "temp_slack_f": 1.5,
                "max_level": 2,
                "release_below": 4,
            }
        }
        cap = 70
        now = datetime(2026, 12, 7, 22, 0, tzinfo=TZ)

        # base case -> True
        r = {"lights_on": False, "rh": 68.5, "t": 69.0, "setting": 1, "tgt": (70, 74)}
        self.assertTrue(CX.night_rh_guard_up(r, c, cap)[0])

        # temp too low -> False
        r = {"lights_on": False, "rh": 68.5, "t": 68.0, "setting": 1, "tgt": (70, 74)}
        self.assertFalse(CX.night_rh_guard_up(r, c, cap)[0])

        # setting 2 -> False
        r = {"lights_on": False, "rh": 68.5, "t": 69.0, "setting": 2, "tgt": (70, 74)}
        self.assertFalse(CX.night_rh_guard_up(r, c, cap)[0])

        # lights on -> False
        r = {"lights_on": True, "rh": 68.5, "t": 69.0, "setting": 1, "tgt": (70, 74)}
        self.assertFalse(CX.night_rh_guard_up(r, c, cap)[0])

        # rh too low -> False
        r = {"lights_on": False, "rh": 67.0, "t": 69.0, "setting": 1, "tgt": (70, 74)}
        self.assertFalse(CX.night_rh_guard_up(r, c, cap)[0])

    def test_night_rh_guard_blocks_down(self):
        c = {
            "night_rh_guard": {
                "enabled": True,
                "margin": 2,
                "temp_slack_f": 1.5,
                "max_level": 2,
                "release_below": 4,
            },
            "exhaust_floor": 1,
        }
        cap = 70

        # blocks -> True
        r = {"lights_on": False, "rh": 66.0, "setting": 2}
        self.assertTrue(CX.night_rh_guard_blocks_down(r, c, cap))

        # below release -> False
        r = {"lights_on": False, "rh": 63.5, "setting": 2}
        self.assertFalse(CX.night_rh_guard_blocks_down(r, c, cap))

        # setting 1 -> False
        r = {"lights_on": False, "rh": 66.0, "setting": 1}
        self.assertFalse(CX.night_rh_guard_blocks_down(r, c, cap))

    def test_pulse_len(self):
        hc = {
            "pulse_s": 45,
            "pulse_s_max": 45,
            "pulse_adaptive": {
                "enabled": True,
                "gain_floor": 0.12,
                "pulse_s_min": 10,
            },
        }
        self.assertEqual(CX.pulse_len(58, None, hc, 66), 45)
        self.assertEqual(CX.pulse_len(63, None, hc, 66), 25)
        self.assertEqual(CX.pulse_len(65.5, None, hc, 66), 10)
        self.assertEqual(CX.pulse_len(60, 0.3, hc, 66), 20)
        self.assertEqual(CX.pulse_len(63, 0.01, hc, 66), 25)

        hc2 = hc.copy()
        hc2["pulse_adaptive"]["enabled"] = False
        self.assertEqual(CX.pulse_len(60, 0.3, hc2, 66), 45)

    def test_gain_observe(self):
        now = datetime(2026, 12, 7, 12, 0, tzinfo=TZ)
        st = {
            "gain_pending": {
                "ts": (now - timedelta(minutes=5)).isoformat(),
                "secs": 45,
                "rh0": 60.0,
                "fan": 1,
            },
        }
        r = {"rh": 62.7, "setting": 1}
        hc = {"pulse_adaptive": {"enabled": True, "ema": 0.3, "measure_min": 4.5, "measure_max_min": 9.0, "noresp_gain": 0.02}}
        note = CX.gain_observe(st, r, now, hc)
        self.assertAlmostEqual(st["hum_gain"], 0.06, places=4)
        self.assertIn("obs", note)
        self.assertEqual(st.get("hum_noresp_run"), 0)
        self.assertNotIn("gain_pending", st)

        # second obs
        st["gain_pending"] = {
            "ts": (now - timedelta(minutes=5)).isoformat(),
            "secs": 45,
            "rh0": 60.0,
            "fan": 1,
        }
        r = {"rh": 60.2, "setting": 1}
        note = CX.gain_observe(st, r, now, hc)
        self.assertAlmostEqual(st["hum_gain"], 0.0433, places=4)
        self.assertEqual(st.get("hum_noresp_run"), 1)

        # fan changed
        st["gain_pending"] = {
            "ts": (now - timedelta(minutes=5)).isoformat(),
            "secs": 45,
            "rh0": 60.0,
            "fan": 2,
        }
        r = {"rh": 62.7, "setting": 1}
        note = CX.gain_observe(st, r, now, hc)
        self.assertIn("fan changed", note)

        # too young
        st["gain_pending"] = {
            "ts": (now - timedelta(minutes=3)).isoformat(),
            "secs": 45,
            "rh0": 60.0,
            "fan": 1,
        }
        r = {"rh": 62.7, "setting": 1}
        note = CX.gain_observe(st, r, now, hc)
        self.assertEqual(note, "")
        self.assertIn("gain_pending", st)

    def test_hum_noresp_alert_due(self):
        st = {"hum_noresp_run": 12}
        now = datetime(2026, 12, 7, 12, 0, tzinfo=TZ)
        hc = {"pulse_adaptive": {"enabled": True, "noresp_pulses": 12, "noresp_alert_hours": 12}}
        self.assertTrue(CX.hum_noresp_alert_due(st, now, hc))
        st["hum_noresp_run"] = 11
        self.assertFalse(CX.hum_noresp_alert_due(st, now, hc))
        st["hum_noresp_run"] = 12
        st["hum_noresp_push"] = (now - timedelta(hours=1)).isoformat()
        self.assertFalse(CX.hum_noresp_alert_due(st, now, hc))

    def test_pre_dark_block(self):
        r = {
            "lights_on": True,
            "now": datetime(2026, 12, 7, 22, 40, tzinfo=TZ),
            "next_flip": datetime(2026, 12, 7, 23, 0, tzinfo=TZ),
        }
        hc = {"no_pulse_before_dark_min": 30}
        self.assertTrue(CX.pre_dark_block(r, hc)[0])

        r["now"] = datetime(2026, 12, 7, 22, 20, tzinfo=TZ)
        self.assertFalse(CX.pre_dark_block(r, hc)[0])

    def test_updates_since(self):
        now = datetime(2026, 12, 7, 12, 0, tzinfo=TZ)
        pts = [(now - timedelta(minutes=10), 60), (now - timedelta(minutes=4), 62)]
        self.assertEqual(CX.updates_since(pts, (now - timedelta(minutes=6)).isoformat()), 1)
        self.assertEqual(CX.updates_since(pts, None), 0)

    def test_watch_should_return(self):
        c = {"floor_return": {"watch_min": 3.5, "watch_rh": 68, "enabled": True}}
        self.assertTrue(CX.watch_should_return([66, 68.5, 69], c)[0])
        self.assertFalse(CX.watch_should_return([69, 66, 67], c)[0])
        self.assertFalse(CX.watch_should_return([67], c)[0])

    def test_watch_should_release(self):
        c = {"exhaust_floor": 1, "floor_release": {"enabled": True, "rh": 64.0, "watch": True, "watch_rh": 64.0}}
        self.assertTrue(CX.watch_should_release([66, 63.5, 63], c)[0])
        self.assertFalse(CX.watch_should_release([66, 65, 63], c)[0])
        self.assertFalse(CX.watch_should_release([62], c)[0])
        self.assertFalse(CX.watch_should_release([63, 62, 61], dict(c, floor_release={"enabled": True, "rh": 64.0}))[0])
        self.assertFalse(CX.watch_should_release([63, 62, 61], dict(c, floor_release={"enabled": False, "rh": 64.0, "watch": True}))[0])


if __name__ == "__main__":
    unittest.main()


class TestFloorRelease(unittest.TestCase):
    """2026-12-07 floor release: fan at floor (1) drops to 0 when smoothed RH < 64 (lights on)."""

    def setUp(self):
        self.c = {
            "exhaust_floor": 1,
            "floor_return": {"enabled": True, "rh": 68, "watch_rh": 68},
            "floor_release": {"enabled": True, "rh": 64.0, "dance_hourly_cap": 12, "min_gap_min": 3.0},
        }

    def test_release_conditions(self):
        r = {"setting": 1, "ctl_mode": "on", "rh": 60.0, "lights_on": True}
        self.assertTrue(CX.floor_release(r, self.c)[0])
        self.assertFalse(CX.floor_release(dict(r, rh=64.0), self.c)[0])
        self.assertFalse(CX.floor_release(dict(r, rh=66.0), self.c)[0])
        self.assertFalse(CX.floor_release(dict(r, setting=0), self.c)[0])
        self.assertFalse(CX.floor_release(dict(r, setting=2), self.c)[0])
        self.assertFalse(CX.floor_release(dict(r, lights_on=False), self.c)[0])
        cn = dict(self.c, floor_release=dict(self.c["floor_release"], night=True))
        self.assertTrue(CX.floor_release(dict(r, lights_on=False), cn)[0])
        self.assertFalse(CX.floor_release(dict(r, lights_on=False, rh=64.0), cn)[0])
        c2 = dict(self.c, floor_release={"enabled": False, "rh": 64.0})
        self.assertFalse(CX.floor_release(r, c2)[0])

    def test_release_rh_override(self):
        # 2026-12-09 12:18 tune: the release watch passes release_rh (watch_rh 66)
        r = {"setting": 1, "ctl_mode": "on", "rh": 65.0, "lights_on": True}
        self.assertFalse(CX.floor_release(r, self.c)[0])
        self.assertTrue(CX.floor_release(dict(r, release_rh=66.0), self.c)[0])
        self.assertFalse(CX.floor_release(dict(r, rh=66.0, release_rh=66.0), self.c)[0])
        self.assertFalse(CX.floor_release(dict(r, setting=0, release_rh=66.0), self.c)[0])

    def test_is_dance(self):
        self.assertTrue(CX.is_dance({"from": 1, "to": 0}, 1))
        self.assertTrue(CX.is_dance({"from": 0.0, "to": 1}, 1))
        self.assertFalse(CX.is_dance({"from": 2, "to": 1}, 1))
        self.assertFalse(CX.is_dance({"from": 1, "to": 1}, 1))
        d, o = CX.split_hist([{"from": 1, "to": 0}, {"from": 2, "to": 1}, {"from": 0, "to": 1}], 1)
        self.assertEqual((len(d), len(o)), (2, 1))

    def test_return_thresholds_unchanged(self):
        fr = self.c["floor_return"]
        self.assertEqual((fr["rh"], fr["watch_rh"]), (68, 68))
