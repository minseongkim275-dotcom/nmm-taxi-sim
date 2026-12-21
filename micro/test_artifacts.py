"""Offline validation of the published SUMO experiment and its input provenance."""

import json
import unittest

from .batch import SCENARIOS, input_digests, summarize
from .run import ROOT


class ExperimentTest(unittest.TestCase):
    def assert_aggregate(self, expected, actual, path):
        """Allow differences in the last ulp, but require the same counts and flags."""
        if isinstance(expected, dict):
            self.assertEqual(set(expected), set(actual), path)
            for key, value in expected.items():
                self.assert_aggregate(value, actual[key], f"{path}.{key}")
        elif isinstance(expected, float):
            self.assertAlmostEqual(expected, actual, places=7, msg=path)
        else:
            self.assertEqual(expected, actual, path)

    def test_complete_and_current_study(self):
        report = json.loads((ROOT / "street/results.json").read_bytes())
        self.assertGreaterEqual(report["seeds"], 30)
        self.assertEqual(set(report["runs"]), set(SCENARIOS))
        self.assertIn("micro/live.py", report["inputs"])
        self.assertEqual(report["inputs"], input_digests())
        self.assertEqual(
            report["assumptions"]["policy_traffic_scale"],
            {key: list(value) for key, value in SCENARIOS.items()},
        )
        for key, rows in report["runs"].items():
            self.assertEqual([r["seed"] for r in rows], list(range(1, 1 + report["seeds"])))
            for row in rows:
                self.assertTrue(row["valid"], (key, row["seed"], row["reasons"]))
                self.assertEqual(row["arrived"], row["departed"])
                self.assertEqual(row["persons_arrived"], report["people"])
                self.assertEqual(row["north_people"] + row["south_people"], report["people"])
        for section, aggregate in summarize(report["runs"]).items():
            self.assert_aggregate(aggregate, report[section], section)
        self.assertLess(report["valid_differences"]["stressC"]["speed_kmh"]["high"], 0)
        self.assertGreater(report["valid_differences"]["stressC"]["time_loss_s"]["low"], 0)
        # The report must describe what happened. Do not force a favorable policy ranking.
        conditions = report["live_benefit"]["conditions"]
        self.assertEqual(set(conditions), {"liveC", "liveStressStress"})
        for key, condition in conditions.items():
            diffs = report["valid_differences"][key]
            for field in ("north_people", "person_wait_s", "pickup_s"):
                self.assertGreaterEqual(diffs[field]["n"], 30)
                self.assertEqual(condition["metrics"][field], diffs[field]["high"] < 0)
            self.assertEqual(condition["passed"], all(condition["metrics"].values()))
        self.assertEqual(
            report["live_benefit"]["passed"], all(c["passed"] for c in conditions.values())
        )

    def test_pairing_keeps_pool_requests_and_trip_counts(self):
        report = json.loads((ROOT / "street/results.json").read_bytes())
        for key in ("C", "stress", "live", "liveStress"):
            for before, after in zip(report["runs"]["B"], report["runs"][key]):
                for field in ("seed", "taxi_trips", "pooled_people", "early_people", "persons"):
                    self.assertEqual(before[field], after[field], (field, key, after["seed"]))
                self.assertLessEqual(after["early_north_people"], after["early_people"])
                self.assertAlmostEqual(after["pickup_s"], after["walk_s"] + after["person_wait_s"])
        for key in ("live", "liveStress"):
            for sensor in ("road_switches", "queue_switches"):
                self.assertGreater(sum(r[sensor] for r in report["runs"][key]), 0)
