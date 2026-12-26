"""The publishable live-daemon modules, checked without network or a model."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402
import burst  # noqa: E402
import dates  # noqa: E402
import nonnegative  # noqa: E402


class LiveSampleRule(unittest.TestCase):
    def test_daemon_does_not_use_three_samples(self):
        self.assertEqual(burst.decide(2, 0, 10)["samples_used"], 2)
        self.assertEqual(bot.decide(2, 0, 10)["samples_used"], 3)

    def test_daemon_caps_and_downshifts(self):
        quiet = burst.decide(4, 0, 10)
        self.assertEqual(quiet["samples_used"], 2)
        self.assertFalse(quiet["burst_downshift"])
        busy = burst.decide(2, 40, 10)
        self.assertEqual(busy["samples_used"], 1)
        self.assertTrue(busy["burst_downshift"])
        hot = burst.decide(2, 1, 70)
        self.assertEqual(hot["samples_used"], 1)


class NonNegative(unittest.TestCase):
    def test_count_floor(self):
        question = {"type": "numeric", "title": "How many widgets?",
                    "scaling": {"range_min": 0, "range_max": 100}}
        self.assertEqual(nonnegative.clamp(question, {10: -3, 50: 4}), {10: 0.0, 50: 4.0})

    def test_signed_passes_through(self):
        question = {"type": "numeric", "title": "Temperature change",
                    "scaling": {"range_min": -20, "range_max": 40}}
        raw = {10: -3, 50: 4}
        self.assertEqual(nonnegative.clamp(question, raw), raw)


class DatesStayOffTheLivePath(unittest.TestCase):
    def test_round_trip_and_core_types(self):
        self.assertEqual(dates.iso(dates.to_timestamp("2027-01-25")), "2027-01-25")
        self.assertNotIn("date", bot.TYPES)
        self.assertIn("date", dates.TYPES)


if __name__ == "__main__":
    unittest.main()
