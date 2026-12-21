import json
import unittest
from pathlib import Path
from unittest.mock import patch

from micro import batch


class BatchTest(unittest.TestCase):
    @staticmethod
    def live_runs():
        # B is deliberately faster than C+ here. Its result must not affect
        # the criterion for a change relative to the existing C policy.
        levels = {"A": 50, "B": 5, "C": 20, "stress": 30, "live": 15, "liveStress": 25}
        return {
            key: [
                dict(
                    seed=i,
                    valid=True,
                    pickup_s=i + level,
                    person_wait_s=level,
                    north_people=level,
                    time_loss_s=100 - level,
                )
                for i in range(1, 31)
            ]
            for key, level in levels.items()
        }

    def test_live_comparisons_preserve_baselines_and_pair_by_seed(self):
        self.assertEqual(batch.SCENARIOS["live"], ("live", 1.0))
        self.assertEqual(batch.SCENARIOS["liveStress"], ("live", 1.5))
        runs = self.live_runs()
        runs["liveStress"].reverse()
        result = batch.summarize(runs)
        for key, expected in {
            "liveC": -5,
            "liveStressStress": -5,
            "liveStressLive": 10,
            "liveB": 10,
            "stressC": 10,
        }.items():
            delta = result["valid_differences"][key]["pickup_s"]
            self.assertEqual(delta, dict(n=30, mean=expected, low=expected, high=expected))
        self.assertTrue(result["live_benefit"]["passed"])
        self.assertEqual(result["live_benefit"]["minimum_pairs"], 30)
        self.assertEqual(
            result["valid_wins"]["liveB"]["pickup_s"], dict(n=30, wins=0, ties=0, losses=30)
        )
        self.assertEqual(
            result["valid_wins"]["liveC"]["time_loss_s"], dict(n=30, wins=0, ties=0, losses=30)
        )

    def test_live_benefit_needs_both_conditions_and_excludes_invalid_pairs(self):
        runs = self.live_runs()
        runs["live"][0]["pickup_s"] = runs["C"][0]["pickup_s"]
        runs["live"][1]["pickup_s"] = 1000
        runs["live"][2]["valid"] = False
        runs["C"][3]["valid"] = False
        runs["C"][4]["north_people"] = None
        result = batch.summarize(runs)
        wins = result["valid_wins"]["liveC"]
        self.assertEqual(wins["pickup_s"], dict(n=28, wins=26, ties=1, losses=1))
        self.assertEqual(wins["north_people"], dict(n=27, wins=27, ties=0, losses=0))
        self.assertFalse(result["live_benefit"]["passed"])
        self.assertTrue(result["live_benefit"]["conditions"]["liveStressStress"]["passed"])
        self.assertFalse(result["live_benefit"]["conditions"]["liveC"]["passed"])
        self.assertEqual(result["differences"]["liveC"]["pickup_s"]["n"], 30)

    def test_a_negative_average_alone_does_not_pass_the_live_benefit_check(self):
        for field in ("person_wait_s", "north_people", "pickup_s"):
            with self.subTest(field=field):
                runs = self.live_runs()
                runs["liveStress"][0][field] += 140
                result = batch.summarize(runs)
                delta = result["valid_differences"]["liveStressStress"][field]
                self.assertLess(delta["mean"], 0)
                self.assertGreater(delta["high"], 0)
                self.assertFalse(result["live_benefit"]["passed"])
                condition = result["live_benefit"]["conditions"]["liveStressStress"]
                self.assertFalse(condition["metrics"][field])

    def test_missing_evidence_and_ties_are_not_benefits(self):
        runs = self.live_runs()
        for row in runs["liveStress"]:
            row["valid"] = False
        for row in runs["live"]:
            row["north_people"] = 20
        result = batch.summarize(runs)
        conditions = result["live_benefit"]["conditions"]
        self.assertFalse(conditions["liveC"]["metrics"]["north_people"])
        self.assertFalse(conditions["liveStressStress"]["passed"])
        self.assertEqual(result["valid_wins"]["liveStressStress"]["pickup_s"]["n"], 0)
        self.assertFalse(result["live_benefit"]["passed"])

    def test_intervals_use_independent_seed_count_and_sample_variance(self):
        estimate = batch.interval(list(range(1, 31)))
        half = 2.045229642 * (77.5 / 30) ** 0.5
        self.assertEqual(estimate["n"], 30)
        self.assertAlmostEqual(estimate["mean"], 15.5)
        self.assertAlmostEqual(estimate["low"], 15.5 - half, places=6)
        self.assertAlmostEqual(estimate["high"], 15.5 + half, places=6)
        self.assertEqual(batch.interval([3] * 30), {"n": 30, "mean": 3, "low": 3, "high": 3})
        self.assertIsNone(batch.interval([3] * 29)["low"])
        self.assertIsNone(batch.interval([])["mean"])

    def test_paired_deltas_join_by_seed_and_keep_failed_observations_separate(self):
        runs = {
            key: [
                dict(seed=i, valid=True, pickup_s=i + offset, waiting_s=10 * i, person_stop_s=None)
                for i in range(1, 32)
            ]
            for key, offset in zip(batch.SCENARIOS, (10, 9, 4, 7, 3, 5))
        }
        runs["C"].reverse()
        runs["C"][0].update(
            valid=False, teleports=3, collisions=2, unfinished=4, unfinished_persons=5
        )
        runs["stress"][0] = dict(seed=1, valid=False, error="SUMO job failed")
        result = batch.summarize(runs)
        self.assertEqual(
            result["differences"]["CA"]["pickup_s"], dict(n=31, mean=-6, low=-6, high=-6)
        )
        self.assertEqual(result["valid_differences"]["CA"]["pickup_s"]["n"], 30)
        self.assertEqual(result["valid_differences"]["stressC"]["pickup_s"]["n"], 29)
        self.assertEqual(result["differences"]["stressC"]["pickup_s"]["mean"], 3)
        self.assertEqual(result["summary"]["C"]["metrics"]["person_stop_s"]["n"], 0)
        self.assertEqual(result["summary"]["C"]["valid"], 30)
        self.assertEqual(result["summary"]["C"]["teleports"], 3)
        self.assertEqual(result["summary"]["C"]["unfinished_persons"], 5)
        self.assertEqual(result["summary"]["stress"]["failed"], 1)
        runs["B"].append(runs["B"][0])
        with self.assertRaises(ValueError):
            batch.summarize(runs)

    def test_workers_have_isolated_directories_and_clean_up_even_on_failure(self):
        dirs = set()

        def simulate(folder, seed, people, policy, scale):
            dirs.add(folder)
            (folder / "seed").write_text(str(seed))
            if policy == "A" and seed == 2:
                raise RuntimeError(f"{folder}: bad run")
            self.assertIn(scale, (1, 1.5))
            return [dict(size=2, side="N", parties=[0, 1])]

        def analyze(folder):
            seed = int((Path(folder) / "seed").read_text())
            return dict(
                persons=2,
                persons_arrived=2,
                teleports=0,
                person_teleports=0,
                collisions=0,
                person_collision_warnings=int(seed == 2),
                vehicle_person_warnings=0,
                unfinished=0,
                not_departed=0,
                pickup_s=seed,
                end_s=6000,
                inbound=123,
                outbound=456,
            )

        with (
            patch.object(batch.run, "simulate", side_effect=simulate) as runner,
            patch.object(batch.stats, "analyze", side_effect=analyze),
            patch.object(batch.subprocess, "check_output", return_value="SUMO test\n"),
            patch.object(batch, "input_digests", return_value={}),
            patch("builtins.print"),
        ):
            result = batch.batch(seeds=2, workers=4, people=2)
        self.assertEqual(runner.call_count, 12)
        self.assertEqual(len(dirs), 12)
        self.assertFalse(any(d.exists() for d in dirs))
        self.assertEqual([r["seed"] for r in result["runs"]["C"]], [1, 2])
        self.assertEqual(result["runs"]["C"][0]["pooled_people"], 2)
        self.assertEqual(result["runs"]["C"][0]["north_people"], 2)
        self.assertTrue(result["runs"]["C"][0]["valid"])
        self.assertEqual(result["runs"]["C"][1]["reasons"], ["person_collision_warnings"])
        self.assertEqual(result["summary"]["A"]["failed"], 1)
        self.assertEqual(result["runs"]["A"][1]["reasons"], ["execution_error"])
        self.assertEqual(result["summary"]["A"]["metrics"]["pickup_s"]["n"], 1)
        self.assertCountEqual(
            [c.kwargs["policy"] for c in runner.call_args_list if c.kwargs["scale"] == 1.5],
            ["C", "C", "live", "live"],
        )
        json.dumps(result, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
