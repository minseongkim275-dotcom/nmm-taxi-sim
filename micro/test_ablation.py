import json
import unittest
from hashlib import sha256
from statistics import fmean
from unittest.mock import patch

from . import ablation, batch
from .run import ROOT


def trials():
    return {
        arm: [
            dict(seed=seed, valid=True, **{k: seed + offset for k in ablation.FIELDS})
            for seed in range(1, 31)
        ]
        for arm, offset in (("history", 12), ("queue", 5), ("live", 7))
    }


class AblationTest(unittest.TestCase):
    def test_pair_by_seed_for_each_metric_and_report_direction(self):
        rows = trials()
        rows["queue"].reverse()
        result = ablation.summarize(rows)
        for key, delta in (("liveHistory", -5), ("liveQueue", 2), ("queueHistory", -7)):
            for field in ablation.FIELDS:
                self.assertEqual(
                    result["valid_differences"][key][field],
                    {"n": 30, "mean": delta, "low": delta, "high": delta},
                )
                self.assertEqual(
                    result["valid_wins"][key][field],
                    {
                        "n": 30,
                        "wins": 30 if delta < 0 else 0,
                        "ties": 0,
                        "losses": 30 if delta > 0 else 0,
                    },
                )
        rows["history"].append(rows["history"][0])
        with self.assertRaises(ValueError):
            ablation.summarize(rows)

    def test_failed_and_missing_measurements_only_remove_affected_pairs(self):
        rows = trials()
        rows["history"][0] = {"seed": 1, "valid": False, "error": "simulation failed"}
        rows["queue"][1]["valid"] = False
        rows["live"][2]["pickup_s"] = None
        rows["live"][3]["pickup_s"] = rows["queue"][3]["pickup_s"]
        report = ablation.summarize(rows)
        self.assertEqual(report["summary"]["history"]["failed"], 1)
        self.assertEqual(report["summary"]["queue"]["invalid"], 1)
        self.assertEqual(
            report["summary"]["live"]["valid_metrics"]["pickup_s"]["n"], 29
        )
        delta = report["valid_differences"]
        self.assertEqual(delta["liveHistory"]["walk_s"]["n"], 29)
        self.assertEqual(delta["queueHistory"]["walk_s"]["n"], 28)
        self.assertIsNone(delta["liveQueue"]["pickup_s"]["high"])
        self.assertEqual(
            report["valid_wins"]["liveQueue"]["pickup_s"],
            {"n": 28, "wins": 0, "ties": 1, "losses": 27},
        )

    def test_all_three_arms_are_rerun_without_changing_primary_scenarios(self):
        jobs = []
        primary = batch.SCENARIOS.copy()

        def one(job, scenarios):
            arm, seed, people = job
            jobs.append((arm, seed, people, scenarios[arm]))
            return arm, {"seed": seed, "valid": True, "pickup_s": seed}

        with (
            patch.object(batch, "_one", side_effect=one),
            patch.object(
                ablation.subprocess, "check_output", return_value="SUMO mock\n"
            ),
            patch("builtins.print"),
        ):
            report = ablation.study(seeds=2, workers=2, people=50)
        self.assertCountEqual(
            jobs,
            [
                (a, s, 50, (a, 1.0))
                for a in ("history", "queue", "live")
                for s in (1, 2)
            ],
        )
        self.assertEqual(batch.SCENARIOS, primary)
        self.assertEqual(
            report["inputs"]["micro/ablation.py"],
            sha256((ROOT / "micro/ablation.py").read_bytes()).hexdigest(),
        )
        self.assertEqual([r["seed"] for r in report["runs"]["live"]], [1, 2])
        json.dumps(report, allow_nan=False)

    def test_changing_inputs_during_a_run_prevents_publishing(self):
        with (
            patch.object(
                ablation, "input_digests", side_effect=[{"x": "a"}, {"x": "b"}]
            ),
            patch.object(
                ablation.subprocess, "check_output", return_value="SUMO mock\n"
            ),
            patch.object(
                batch, "_one", side_effect=lambda job, scenarios: (job[0], {})
            ),
            patch("builtins.print"),
            self.assertRaisesRegex(RuntimeError, "inputs changed"),
        ):
            ablation.study(seeds=1, workers=1)


class PublishedAblationTest(unittest.TestCase):
    def test_published_pairs_and_repeated_live_arm(self):
        report = json.loads((ROOT / "street/ablation.json").read_bytes())
        main = json.loads((ROOT / "street/results.json").read_bytes())
        self.assertEqual(report["inputs"], ablation.input_digests())
        self.assertEqual(report["people"], main["people"])
        self.assertEqual(report["sumo_version"], main["sumo_version"])
        self.assertGreaterEqual(report["seeds"], batch.MIN_PAIRS)
        self.assertEqual(set(report["runs"]), {"history", "queue", "live"})
        self.assertEqual(report["runs"]["live"], main["runs"]["live"])
        for arm, rows in report["runs"].items():
            self.assertEqual(
                report["assumptions"]["policy_traffic_scale"][arm], [arm, 1.0]
            )
            self.assertEqual(
                [r["seed"] for r in rows], list(range(1, report["seeds"] + 1))
            )
            self.assertEqual(
                report["summary"][arm]["valid"], sum(r["valid"] for r in rows)
            )
            for row, live in zip(rows, report["runs"]["live"]):
                self.assertTrue(row["valid"], (arm, row["seed"], row["reasons"]))
                for key in (
                    "taxi_trips",
                    "pooled_people",
                    "early_people",
                    "persons_arrived",
                ):
                    self.assertEqual(row[key], live[key])
                self.assertAlmostEqual(
                    row["pickup_s"], row["walk_s"] + row["person_wait_s"]
                )
        for key, (x, y) in ablation.CONTRASTS.items():
            self.assertEqual(report["assumptions"]["contrasts"][key], [x, y])
            for field in ablation.FIELDS:
                left, right = report["runs"][x], report["runs"][y]
                values = [a[field] - b[field] for a, b in zip(left, right)]
                actual = report["valid_differences"][key][field]
                self.assertEqual(actual["n"], len(values))
                self.assertAlmostEqual(actual["mean"], fmean(values))
                ci = batch.interval(values)
                for bound in ("low", "high"):
                    self.assertAlmostEqual(actual[bound], ci[bound])
                wins = report["valid_wins"][key][field]
                self.assertEqual(wins["n"], len(values))
                self.assertEqual(wins["wins"], sum(v < 0 for v in values))
                self.assertEqual(wins["ties"], values.count(0))
                self.assertEqual(wins["losses"], sum(v > 0 for v in values))
