#!/usr/bin/env python3
"""Unit tests for the dashboard allowlist parser and clamps. No HA, no device writes."""
import os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, os.path.expanduser("~/tentai"))
import dash_cmd as D
import loop as L  # 2026-12-08: do_pause/do_resume log via L.live -> L.LIVE (the real live.log); tests redirect it


class ParseTests(unittest.TestCase):
    def test_status(self):
        p = D.parse_command("status")
        self.assertTrue(p["ok"])
        self.assertEqual(p["name"], "status")
        self.assertEqual(p["tent"], "both")
        p = D.parse_command("status 2x2")
        self.assertEqual(p["tent"], "2x2")

    def test_help(self):
        self.assertEqual(D.parse_command("help")["name"], "help")

    def test_explain(self):
        p = D.parse_command("explain last decision 4x4")
        self.assertTrue(p["ok"])
        self.assertEqual(p["name"], "explain")
        self.assertEqual(p["tent"], "4x4")

    def test_pause_minutes(self):
        p = D.parse_command("pause 20 min")
        self.assertEqual(p["name"], "pause")
        self.assertEqual(p["minutes"], 20)
        self.assertEqual(p["tent"], "both")
        p = D.parse_command("pause 2x2 2 hours")
        self.assertEqual(p["tent"], "2x2")
        self.assertEqual(p["minutes"], 120)

    def test_resume(self):
        p = D.parse_command("resume 4x4")
        self.assertEqual(p["name"], "resume")
        self.assertEqual(p["tent"], "4x4")

    def test_set_2x2_fan(self):
        p = D.parse_command("set 2x2 fan 3")
        self.assertTrue(p["ok"])
        self.assertEqual((p["tent"], p["port"], p["level"]), ("2x2", 1, 3))

    def test_set_2x2_fan_clamp(self):
        p = D.parse_command("set 2x2 fan 99")
        self.assertEqual(p["level"], 10)
        self.assertTrue(p["clamped"])

    def test_set_exhaust(self):
        p = D.parse_command("set 4x4 exhaust 7")
        self.assertEqual((p["tent"], p["port"], p["level"]), ("4x4", 2, 7))
        p = D.parse_command("set 4x4 exhaust 20")
        self.assertEqual(p["level"], 8)
        self.assertTrue(p["clamped"])

    def test_set_canopy_clamp(self):
        p = D.parse_command("set 4x4 canopy 9")
        self.assertEqual((p["port"], p["level"]), (5, 6))

    def test_4x4_fan_needs_which(self):
        p = D.parse_command("set 4x4 fan 3")
        self.assertFalse(p["ok"])

    def test_hum_target(self):
        p = D.parse_command("set 2x2 humidifier target 55")
        self.assertEqual(p["name"], "set_hum_target")
        self.assertEqual(p["rh"], 55)
        p = D.parse_command("set 2x2 humidifier target 80")
        self.assertEqual(p["rh"], 62)
        self.assertTrue(p["clamped"])
        p = D.parse_command("set 2x2 humidifier target 10")
        self.assertEqual(p["rh"], 50)

    def test_stop_mist(self):
        p = D.parse_command("stop 2x2 mist")
        self.assertTrue(p.get("stop"))
        self.assertEqual(p["rh"], 0)

    def test_clear_hum(self):
        self.assertEqual(D.parse_command("clear 2x2 humidifier target")["name"], "clear_hum_target")

    def test_forbidden_heater(self):
        p = D.parse_command("turn the heater up")
        self.assertFalse(p["ok"])
        p = D.parse_command("set port 3 to 5")
        self.assertFalse(p["ok"])
        p = D.parse_command("set port 1 to 8")
        self.assertFalse(p["ok"])
        p = D.parse_command("set port 6 to 2")
        self.assertFalse(p["ok"])

    def test_empty(self):
        self.assertFalse(D.parse_command("")["ok"])

    def test_unknown(self):
        p = D.parse_command("xyzzy")
        self.assertFalse(p["ok"])


class QueueAndStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        D.DIR = Path(self.tmp.name)
        D.QUEUE = D.DIR / "dash_queue.json"
        D.QUEUE_LOCK = D.DIR / "dash_queue.lock"
        D.CHAT = D.DIR / "chat.csv"
        # keep test PAUSED/RESUMED lines out of the real live.log (they looked like dashboard pauses)
        self._orig_live = L.LIVE
        L.LIVE = str(D.DIR / "live.log")
        self.addCleanup(self._restore_live)
        # state files
        self._orig_dir = None

    def _restore_live(self):
        L.LIVE = self._orig_live

    def test_enqueue_and_take(self):
        D.enqueue({"cmd": "set_fan", "tent": "2x2", "port": 1, "level": 3, "expires": "2099-01-01T00:00:00-05:00"})
        D.enqueue({"cmd": "set_fan", "tent": "4x4", "port": 2, "level": 5, "expires": "2099-01-01T00:00:00-05:00"})
        due = D.take_due("2x2")
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["level"], 3)
        self.assertEqual(len(D.take_due("2x2")), 0)
        self.assertEqual(D.take_due("4x4")[0]["port"], 2)

    def test_same_slot_replaced(self):
        D.enqueue({"cmd": "set_fan", "tent": "2x2", "port": 1, "level": 1, "expires": "2099-01-01T00:00:00-05:00"})
        D.enqueue({"cmd": "set_fan", "tent": "2x2", "port": 1, "level": 4, "expires": "2099-01-01T00:00:00-05:00"})
        due = D.take_due("2x2")
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["level"], 4)

    def test_expired_dropped(self):
        D.enqueue({"cmd": "set_fan", "tent": "2x2", "port": 1, "level": 3, "expires": "2020-01-01T00:00:00-05:00"})
        self.assertEqual(D.take_due("2x2"), [])

    def test_hum_target_clamp_path(self):
        # write into temp state dir
        import dash_cmd as D2
        # reuse module DIR already pointed at tmp from setUp of queue; also redirect state via D.DIR
        reply = D.do_set_hum_target(55)
        st = D._load_json(D.DIR / "state2x2.json", {})
        self.assertEqual(st["dash_hum_target"], 55)
        self.assertIn("55", reply)
        D.do_clear_hum_target()
        st = D._load_json(D.DIR / "state2x2.json", {})
        self.assertNotIn("dash_hum_target", st)

    def test_attach_hum_expires(self):
        st = {"dash_hum_target": 52, "dash_hum_until": "2020-01-01T00:00:00-05:00"}
        c = {}
        self.assertIsNone(D.attach_hum_target(st, D.now_et(), c))
        self.assertNotIn("dash_hum_target", st)
        st = {"dash_hum_target": 52, "dash_hum_until": "2099-01-01T00:00:00-05:00"}
        c = {}
        self.assertEqual(D.attach_hum_target(st, D.now_et(), c), 52)
        self.assertEqual(c["dash_hum_target"], 52)

    def test_pause_resume_state(self):
        D.do_pause("4x4", "both", 15)
        st = D._load_json(D.DIR / "state.json", {})
        self.assertIn("paused_until", st)
        D.do_resume("4x4")
        st = D._load_json(D.DIR / "state.json", {})
        self.assertNotIn("paused_until", st)
        # the PAUSED/RESUMED lines must go to the temp live.log, and L.LIVE must point there during the test
        self.assertEqual(Path(L.LIVE).resolve().parent, Path(self.tmp.name).resolve())
        log = (D.DIR / "live.log").read_text()
        self.assertIn("PAUSED", log)
        self.assertIn("RESUMED", log)


    def test_water_chat(self):
        p = D.parse_command("water 4x4 2L")
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["name"], "water")
        self.assertEqual(p["tent"], "4x4")
        p = D.parse_command("last watering")
        self.assertEqual(p["name"], "water_list")

    def test_water_does_not_block_status(self):
        p = D.parse_command("status")
        self.assertEqual(p["name"], "status")


if __name__ == "__main__":
    unittest.main()
