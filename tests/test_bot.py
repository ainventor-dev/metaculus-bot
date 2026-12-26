"""Unit tests for parsing, aggregation and the numeric CDF. No network and no model calls.

Run: python3 -m pytest tests     (or: python3 -m unittest discover tests)
"""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402

BAD = (bot.BotError, KeyError, ValueError, TypeError)
BINARY = {"type": "binary", "title": "Will X happen?"}
CHOICE = {"type": "multiple_choice", "title": "Who wins?", "options": ["Alpha", "Beta", "Gamma"]}
PCTS = {1: 2, 5: 5, 10: 8, 20: 12, 30: 15, 40: 18, 50: 20, 60: 23, 70: 27, 80: 32, 90: 40, 95: 48, 99: 70}


def numeric(open_low=False, open_high=False, zero=None, low=0, high=100):
    return {"type": "numeric", "scaling": {"range_min": low, "range_max": high, "zero_point": zero},
            "open_lower_bound": open_low, "open_upper_bound": open_high}


class ParseBinary(unittest.TestCase):
    def test_last_line_json(self):
        self.assertEqual(bot.parse(BINARY, 'Base rate 20%.\n{"probability": 0.23}'), 0.23)

    def test_last_matching_object_wins(self):
        text = 'Earlier draft {"probability": 0.9} then a note {"other": 1}\nFinal:\n{"probability": 0.3}'
        self.assertEqual(bot.parse(BINARY, text), 0.3)

    def test_ignores_trailing_non_forecast_object(self):
        self.assertEqual(bot.parse(BINARY, '{"probability": 0.4} {"note": "x"}'), 0.4)

    def test_clipped_to_tournament_bounds(self):
        self.assertEqual(bot.parse(BINARY, '{"probability": 1.0}'), 0.99)
        self.assertEqual(bot.parse(BINARY, '{"probability": 0}'), 0.01)

    def test_numeric_string_accepted(self):
        self.assertEqual(bot.parse(BINARY, '{"probability": "0.35"}'), 0.35)

    def test_out_of_range_rejected(self):
        with self.assertRaises(bot.BotError):
            bot.parse(BINARY, '{"probability": 1.5}')
        with self.assertRaises(bot.BotError):
            bot.parse(BINARY, '{"probability": -0.1}')

    def test_malformed(self):
        for text in ("", None, "I think about 30%.", '{"probability": 0.3', '{"probability": "high"}',
                     '{"probability": null}', '{"probabilities": {"Yes": 0.3}}', "{not json}"):
            with self.subTest(text=text), self.assertRaises(BAD):
                bot.parse(BINARY, text)

    def test_rationale_drops_final_json(self):
        self.assertEqual(bot._rationale('Reasoning here.\n{"probability": 0.3}'), "Reasoning here.")


class ParseMultipleChoice(unittest.TestCase):
    def test_normalised_and_ordered(self):
        out = bot.parse(CHOICE, 'x\n{"probabilities": {"Gamma": 0.2, "Alpha": 0.5, "Beta": 0.5}}')
        self.assertEqual(list(out), ["Alpha", "Beta", "Gamma"])
        self.assertAlmostEqual(sum(out.values()), 1.0)
        self.assertAlmostEqual(out["Alpha"], 0.5 / 1.2)

    def test_floor_on_zero_option(self):
        out = bot.parse(CHOICE, '{"probabilities": {"Alpha": 0.7, "Beta": 0.3, "Gamma": 0}}')
        self.assertAlmostEqual(out["Gamma"], 0.005 / 1.005)
        self.assertAlmostEqual(sum(out.values()), 1.0)

    def test_labels_are_stripped(self):
        out = bot.parse(CHOICE, '{"probabilities": {" Alpha ": 0.4, "Beta": 0.4, "Gamma": 0.2}}')
        self.assertAlmostEqual(out["Alpha"], 0.4)

    def test_missing_or_extra_option_rejected(self):
        with self.assertRaises(bot.BotError):
            bot.parse(CHOICE, '{"probabilities": {"Alpha": 0.6, "Beta": 0.4}}')
        with self.assertRaises(bot.BotError):
            bot.parse(CHOICE, '{"probabilities": {"Alpha": 0.4, "Beta": 0.3, "Gamma": 0.2, "Delta": 0.1}}')

    def test_malformed(self):
        for text in ('{"probabilities": {"Alpha": "x", "Beta": 0.4, "Gamma": 0.2}}', '{"probabilities": null}',
                     '{"probability": 0.5}', "no json at all"):
            with self.subTest(text=text), self.assertRaises(BAD):
                bot.parse(CHOICE, text)


class ParseNumeric(unittest.TestCase):
    def test_percentiles(self):
        text = "Median near 20.\n" + json.dumps({"percentiles": {str(k): v for k, v in PCTS.items()}})
        self.assertEqual(bot.parse(numeric(), text), {k: float(v) for k, v in PCTS.items()})

    def test_too_few_percentiles(self):
        with self.assertRaises(bot.BotError):
            bot.parse(numeric(), '{"percentiles": {"10": 1, "50": 2, "90": 3}}')

    def test_malformed(self):
        for text in ('{"percentiles": {"ten": 1, "20": 2, "50": 3, "80": 4, "90": 5}}',
                     '{"percentiles": {"10": "a", "20": 2, "50": 3, "80": 4, "90": 5}}',
                     '{"percentiles": []}', "median 20"):
            with self.subTest(text=text), self.assertRaises(BAD):
                bot.parse(numeric(), text)

    def test_discrete_uses_same_parser(self):
        q = dict(numeric(), type="discrete")
        self.assertEqual(bot.parse(q, '{"percentiles": {"10": 1, "30": 2, "50": 3, "70": 4, "90": 5}}')[50], 3.0)


class Aggregate(unittest.TestCase):
    def test_binary_median_of_two_is_mean(self):
        self.assertAlmostEqual(bot.aggregate(BINARY, [0.2, 0.4]), 0.3)

    def test_choice_mean_then_normalised(self):
        a = {"Alpha": 0.6, "Beta": 0.3, "Gamma": 0.1}
        b = {"Alpha": 0.2, "Beta": 0.5, "Gamma": 0.3}
        out = bot.aggregate(CHOICE, [a, b])
        self.assertAlmostEqual(out["Alpha"], 0.4)
        self.assertAlmostEqual(sum(out.values()), 1.0)

    def test_numeric_mean_on_shared_keys(self):
        out = bot.aggregate(numeric(), [{10: 1.0, 50: 5.0, 90: 9.0}, {10: 3.0, 50: 7.0, 99: 20.0}])
        self.assertEqual(out, {10: 2.0, 50: 6.0})

    def test_forecast_question_survives_one_bad_run(self):
        answers = iter(["garbage", 'ok\n{"probability": 0.42}'])
        forecast, rationales = bot.forecast_question(BINARY, samples=2, ask=lambda _: next(answers))
        self.assertEqual(forecast, 0.42)
        self.assertEqual(rationales, ["ok"])

    def test_forecast_question_all_bad_raises(self):
        with self.assertRaises(bot.BotError):
            bot.forecast_question(BINARY, samples=2, ask=lambda _: "no json")


class NumericCdf(unittest.TestCase):
    def check(self, question, percentiles):
        cdf = bot.numeric_cdf(question, percentiles)
        size = 201 if question["type"] == "numeric" else question["scaling"]["inbound_outcome_count"] + 1
        self.assertEqual(len(cdf), size)
        steps = [b - a for a, b in zip(cdf, cdf[1:])]
        # strictly increasing, with Metaculus's minimum slope, and no single step above the pmf cap
        self.assertGreaterEqual(min(steps), 0.01 / (size - 1) - 1e-9)
        self.assertLessEqual(max(steps), bot.max_pmf(size, wiggle=False) + 1e-9)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in cdf))
        if question["open_lower_bound"]:
            self.assertGreaterEqual(cdf[0], 0.001)
        else:
            self.assertEqual(cdf[0], 0.0)
        if question["open_upper_bound"]:
            self.assertLessEqual(cdf[-1], 0.999)
        else:
            self.assertAlmostEqual(cdf[-1], 1.0, places=9)
        return cdf

    def test_all_bound_and_scale_combinations(self):
        for open_low in (False, True):
            for open_high in (False, True):
                for zero in (None, -1.0):
                    with self.subTest(open_low=open_low, open_high=open_high, zero=zero):
                        self.check(numeric(open_low, open_high, zero), PCTS)

    def test_median_lands_near_50_percent(self):
        cdf = self.check(numeric(), PCTS)
        # value 20 sits at index 40 on a 0..100 linear scale
        self.assertAlmostEqual(cdf[40], 0.5, delta=0.02)

    def test_non_monotone_and_out_of_range_input(self):
        messy = {1: 50, 5: 40, 10: -30, 50: 60, 90: 500, 95: 400, 99: 1e6}
        for open_low in (False, True):
            for open_high in (False, True):
                with self.subTest(open_low=open_low, open_high=open_high):
                    self.check(numeric(open_low, open_high), messy)

    def test_all_percentiles_equal_spike_is_capped(self):
        self.check(numeric(), {p: 50 for p in (1, 5, 10, 50, 90, 95, 99)})

    def test_negative_range(self):
        self.check(numeric(True, True, low=-50, high=-10), {10: -40, 50: -30, 90: -20, 20: -38, 80: -22})

    def test_discrete(self):
        q = {"type": "discrete", "scaling": {"range_min": -0.5, "range_max": 10.5, "inbound_outcome_count": 11},
             "open_lower_bound": False, "open_upper_bound": True}
        self.check(q, {10: 1, 30: 2, 50: 3, 70: 4, 90: 6})

    def test_payload_shapes(self):
        self.assertEqual(bot.payload(BINARY, 0.3)["probability_yes"], 0.3)
        self.assertIsNone(bot.payload(BINARY, 0.3)["continuous_cdf"])
        self.assertEqual(len(bot.payload(numeric(), PCTS)["continuous_cdf"]), 201)


class Prompt(unittest.TestCase):
    def test_prompt_asks_for_right_json(self):
        self.assertIn('"probability"', bot.prompt(BINARY, today="2026-11-28"))
        self.assertIn('"Alpha"', bot.prompt(CHOICE, today="2026-11-28"))
        text = bot.prompt(numeric(open_high=True), today="2026-11-28")
        self.assertIn('"99": <value>', text)
        self.assertIn("upper bound is open", text)


class BurstSampling(unittest.TestCase):
    def test_sampling_boundaries(self):
        cases = [
            # configured, queued, usage, recent, expected samples
            (2, 4, 39.9, 1, 3),
            (1, 5, 0, 0, 3),
            (2, 5, 40, 0, 2),
            (2, 5, 0, 1, 2),
            (2, 5, None, 0, 2),
            (2, 32, None, 1, 2),
            (2, 32, None, 2, 1),
            (2, 7, 69.9, 0, 2),
            (2, 7, 70, 0, 1),
            (1, 40, 99, 0, 1),
        ]
        for configured, queued, pct, recent, expected in cases:
            with self.subTest(configured=configured, queued=queued, pct=pct, recent=recent):
                result = bot.decide(configured, queued, pct, recent_forecasts=recent)
                self.assertEqual(result["samples_used"], expected)
                self.assertEqual(result["burst_downshift"], configured > 1 and expected == 1)

    def test_cli_applies_sampling_to_full_queue_and_limits_globally(self):
        later = (101, dict(BINARY, id=1, scheduled_close_time="2026-12-01T03:00:00Z"))
        earlier = (102, dict(BINARY, id=2, scheduled_close_time="2026-12-01T02:00:00Z"))
        existing = (103, dict(BINARY, id=3, scheduled_close_time="2026-12-01T01:00:00Z"))
        for recent, expected in ((3, 3), (4, 2)):
            argv = ["--tournament", "one", "--tournament", "2", "--limit", "1",
                    "--claude-5h-pct", "39", "--recent-forecasts", str(recent)]
            with self.subTest(recent=recent):
                self.check_cli(argv, later, earlier, existing, expected)

    def check_cli(self, argv, later, earlier, existing, expected):
        with patch.object(bot, "_token", return_value="configured"), \
             patch.object(bot, "open_questions", side_effect=[[later, earlier], [existing, earlier]]) as fetch, \
             patch.object(bot, "already_forecast", side_effect=lambda post: post == 103) as check, \
             patch.object(bot, "ask_llm", return_value='{"probability": 0.4}') as ask, \
             patch.object(bot, "_api") as api:
            bot.main(argv)
            self.assertEqual([call.args for call in fetch.call_args_list], [("one",), (2,)])
            self.assertEqual([call.args for call in check.call_args_list], [(103,), (102,), (101,)])
            self.assertEqual(ask.call_count, expected)
            api.assert_not_called()


class DryRun(unittest.TestCase):
    def test_dry_run_never_posts(self):
        calls = []
        question = dict(BINARY, id=7, status="open", scheduled_close_time="2026-12-01T00:00:00Z")

        def fake_api(method, path, params=None, body=None, **_):
            calls.append((method, path))
            if path == "/posts/":
                return {"results": [{"id": 70, "question": question}]}
            return {"question": {"my_forecasts": {"latest": None}}}

        original_api, original_ask = bot._api, bot.ask_llm
        bot._api, bot.ask_llm = fake_api, lambda *a, **k: 'r\n{"probability": 0.2}'
        try:
            bot.run("bot-testing-area", submit=False)
        finally:
            bot._api, bot.ask_llm = original_api, original_ask
        self.assertEqual([m for m, _ in calls], ["GET", "GET"])


if __name__ == "__main__":
    unittest.main()
