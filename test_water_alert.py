#!/usr/bin/env python3
"""Unit tests for tools/water_alert.py (no HA, no ntfy, no device writes)."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent
SRC = ROOT / "water_alert.py"
if not SRC.exists():
    SRC = Path.home() / "tentai/tools/water_alert.py"

spec = importlib.util.spec_from_file_location("water_alert", SRC)
wa = importlib.util.module_from_spec(spec)
sys.modules["water_alert"] = wa
spec.loader.exec_module(wa)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def ent(state, age_s=10, at=None):
    if at is None:
        at = datetime.now(ET) - timedelta(seconds=age_s)
    return {"state": state, "last_updated": iso(at), "last_changed": iso(at)}


PROBES = [
    {
        "id": "plant_a",
        "plant": "Plant A",
        "tent": "4x4",
        "moisture": "sensor.soil_probe_1_soil_moisture",
        "temperature": "sensor.soil_probe_1_temperature",
        "battery": "sensor.soil_probe_1_battery",
        "water_now_pct": 30,
        "recover_pct": 36,
    }
]

CFG = {
    "ha_urls": ["http://example.invalid"],
    "token_file": "/dev/null",
    "ntfy_topic": "test-topic",
    "stale_sec": 7200,
    "remind_sec": 6 * 3600,
    "spike_pct": 8,
    "spike_window_min": 45,
    "arm_pct": 8,
    "arm_checks": 3,
    "stage_water_now_delta": {"veg": 0, "flower_1_4": 0, "flower_5_7": -2},
    "probes": PROBES,
}


class WaterAlertTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, 19, 30, tzinfo=ET)
        self._stage = wa.STAGE_PATH
        self._log = wa.WATER_LOG
        self._logpath = wa.LOG_PATH
        self._statedir = wa.STATE_DIR
        # point stage/log at missing files so tests don't use the live tent
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        wa.STAGE_PATH = tmp / "stage_state.json"
        wa.WATER_LOG = tmp / "watering_log.csv"
        wa.LOG_PATH = tmp / "water_alert.log"
        wa.STATE_DIR = tmp

    def tearDown(self):
        wa.STAGE_PATH = self._stage
        wa.WATER_LOG = self._log
        wa.LOG_PATH = self._logpath
        wa.STATE_DIR = self._statedir
        self.tmp.cleanup()

    def ev(self, rec, moist, age_s=10, temp=72, batt=100, now=None, stage="flower_1_4"):
        now = now or self.now
        reading = wa.reading_from_entity(ent(moist, age_s=age_s, at=now - timedelta(seconds=age_s)), now, 7200)
        return wa.evaluate_probe(CFG, PROBES[0], rec, reading, temp, batt, now, stage, "Flower weeks 1-4")

    def test_empty_config_no_actions(self):
        st = {"probes": {}}
        out = wa.collect({"probes": []}, st, token=None, now=self.now, getters=lambda c, e: None)
        self.assertEqual(out, [])

    def test_arming_requires_three_wet_reads(self):
        rec = {}
        for i in range(2):
            now = self.now + timedelta(minutes=5 * i)
            out = self.ev(rec, 28.3, now=now)
            self.assertEqual(out, [], msg=f"cycle {i}")
            self.assertFalse(rec.get("armed"))
        now = self.now + timedelta(minutes=10)
        out = self.ev(rec, 28.3, now=now)
        self.assertTrue(rec["armed"])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["kind"], "water")
        self.assertIn("28.3%", out[0]["body"])
        self.assertIn("Water Plant A (4x4)", out[0]["title"])
        self.assertIn("no watering recorded yet", out[0]["body"].lower())

    def test_zero_percent_does_not_arm(self):
        rec = {}
        for i in range(3):
            self.ev(rec, 0.0, now=self.now + timedelta(minutes=i))
        self.assertFalse(rec.get("armed"))
        self.assertEqual(rec.get("arm_hits"), 0)

    def test_no_repeat_within_six_hours(self):
        rec = {"armed": True, "arm_hits": 3}
        out = self.ev(rec, 28.0)
        self.assertEqual(out[0]["kind"], "water")
        later = self.now + timedelta(hours=3)
        out2 = self.ev(rec, 27.5, now=later)
        self.assertEqual(out2, [])
        reminder_at = self.now + timedelta(hours=6, minutes=1)
        out3 = self.ev(rec, 27.0, now=reminder_at)
        self.assertEqual(len(out3), 1)
        self.assertEqual(out3[0]["kind"], "water_remind")
        self.assertTrue(out3[0]["title"].startswith("Reminder:"))

    def test_spike_resets_dry_alert(self):
        rec = {"armed": True, "arm_hits": 3}
        self.ev(rec, 28.0, now=self.now)
        self.assertTrue(rec["dry_alerted"])
        later = self.now + timedelta(minutes=10)
        out = self.ev(rec, 42.0, now=later)
        self.assertEqual(out, [])
        self.assertFalse(rec["dry_alerted"])
        self.assertIsNotNone(rec.get("last_watered_ts"))
        # still above water_now, no new alert
        later2 = later + timedelta(minutes=5)
        out2 = self.ev(rec, 41.5, now=later2)
        self.assertEqual(out2, [])
        # dryback again should alert, and mention the spike
        later3 = later2 + timedelta(hours=1)
        out3 = self.ev(rec, 29.0, now=later3)
        self.assertEqual(out3[0]["kind"], "water")
        self.assertIn("last watered", out3[0]["body"].lower())
        self.assertIn("probe spike", out3[0]["body"])

    def test_recover_clears_without_spike(self):
        rec = {"armed": True, "arm_hits": 3}
        self.ev(rec, 28.0, now=self.now)
        self.assertTrue(rec["dry_alerted"])
        # climb slowly so the 45-min spike window never sees an 8-point rise
        self.ev(rec, 33.0, now=self.now + timedelta(minutes=10))
        out = self.ev(rec, 37.0, now=self.now + timedelta(minutes=60))
        self.assertEqual(out, [])
        self.assertFalse(rec["dry_alerted"])
        self.assertEqual(rec.get("last_reset"), "recover")
        self.assertIsNone(rec.get("last_watered_ts"))

    def test_insertion_from_zero_is_not_a_spike(self):
        rec = {"armed": True, "arm_hits": 3}
        self.ev(rec, 0.0, now=self.now)
        out = self.ev(rec, 28.8, now=self.now + timedelta(minutes=5))
        # 28.8 is below water_now 30, would alert, but must not set last_watered
        self.assertIsNone(rec.get("last_watered_ts"))
        self.assertTrue(any(a["kind"] == "water" for a in out) or rec.get("dry_alerted"))

    def test_stale_sends_one_offline_and_skips_dry(self):
        rec = {"armed": True, "arm_hits": 3, "last_moisture": 28.0}
        rec["last_seen_ts"] = (self.now - timedelta(hours=3)).timestamp()
        reading = wa.reading_from_entity(ent("unavailable", age_s=3 * 3600, at=self.now - timedelta(hours=3)), self.now, 7200)
        out = wa.evaluate_probe(CFG, PROBES[0], rec, reading, None, None, self.now, "flower_1_4", "Flower weeks 1-4")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["kind"], "offline")
        self.assertIn("offline", out[0]["title"].lower())
        out2 = wa.evaluate_probe(CFG, PROBES[0], rec, reading, None, None, self.now + timedelta(minutes=5), "flower_1_4", "Flower weeks 1-4")
        self.assertEqual(out2, [])

    def test_missing_entity_waits_then_offline(self):
        rec = {}
        reading = wa.reading_from_entity(None, self.now, 7200)
        out = wa.evaluate_probe(CFG, PROBES[0], rec, reading, None, None, self.now, None, None)
        self.assertEqual(out, [])
        later = self.now + timedelta(seconds=7201)
        out2 = wa.evaluate_probe(CFG, PROBES[0], rec, reading, None, None, later, None, None)
        self.assertEqual(out2[0]["kind"], "offline")

    def test_stage_delta_lowers_late_flower_threshold(self):
        w, r = wa.effective_thresholds(CFG, PROBES[0], "flower_1_4")
        self.assertEqual((w, r), (30, 36))
        w2, r2 = wa.effective_thresholds(CFG, PROBES[0], "flower_5_7")
        self.assertEqual((w2, r2), (28, 34))

    def test_hours_phrase(self):
        self.assertEqual(wa.hours_phrase(90), "2 min")
        self.assertEqual(wa.hours_phrase(3600), "1.0 h")
        self.assertEqual(wa.hours_phrase(3 * 86400), "3.0 days")


if __name__ == "__main__":
    raise SystemExit(unittest.main(verbosity=2))
