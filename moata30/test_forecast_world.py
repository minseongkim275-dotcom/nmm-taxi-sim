"""Scenario settings, seeds and synthetic people. No SUMO and no road network."""

import json
from pathlib import Path
import tempfile
import unittest

from .forecast_lab import behavior, config, world

ROADS = dict(
    waits=[dict(edge=f"w{i}", radius_m=1500.0) for i in range(50)],
    drops={
        band: [dict(edge=f"{band}{i}", lane=0, pos=20.0, distance_m=d) for i in range(30)]
        for band, d in (("near", 2000.0), ("mid", 3000.0), ("far", 4500.0))
    },
)


def people(**change):
    return world.people(config.scenario(**change), ROADS)


class ConfigTest(unittest.TestCase):
    def test_times_reach_from_30_minutes_before_to_90_minutes_after(self):
        c = config.scenario()
        self.assertEqual((c["plan_end_s"], c["end_s"]), (1800, 7200))
        self.assertEqual(config.scored_minutes(c), list(range(900, 4500, 60)))

    def test_every_value_names_its_origin(self):
        c = config.scenario(taxis=40)
        table = config.origins(c)
        self.assertEqual(set(table), set(config.DEFAULTS))
        self.assertTrue(set(table.values()) <= {"measured", "derived", "assumed", "stress"})

    def test_bad_settings_are_refused(self):
        for change in (
            dict(end_s=10860), dict(end_s=5000), dict(party_mix={"1": 0.5, "2": 0.6}),
            dict(unknown=1), dict(party_mix={"4": 1.0}), dict(exit_pattern="none"), dict(attendance=-1),
            dict(closures=[dict(zone_id="D", from_s=0, until_s=60)]), dict(traffic_scale=0),
            dict(closures=[dict(zone_id="A", from_s=60, until_s=60)]),
        ):  # fmt: skip
            with self.subTest(change), self.assertRaises(ValueError):
                config.scenario(**change)

    def test_existing_results_cannot_become_the_output_root(self):
        runs = config.RUNS
        for path in (runs / "concert5", runs / "concert5/x", runs, runs.parent / "data/live", Path("/")):
            with self.subTest(str(path)), self.assertRaises(ValueError):
                config.output_root(path)
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "link"
            link.symlink_to(runs / "concert5")
            with self.assertRaises(ValueError):
                config.output_root(link)
            self.assertEqual(config.output_root(Path(tmp) / "ok"), (Path(tmp) / "ok").resolve())


class SeedTest(unittest.TestCase):
    def test_streams_are_fixed_integers(self):
        a = config.seeds(101)
        self.assertEqual(a, config.seeds(101))
        self.assertEqual(len(set(a.values())), len(a))
        self.assertNotEqual(a["calls"], config.seeds(102)["calls"])

    def test_reactions_do_not_depend_on_the_order_of_questions(self):
        first, second = behavior.Fate("P1"), behavior.Fate("P1")
        a = first.draw("V1", "offer", 0)
        for i in range(5):
            second.draw("V2", "offer", i)
        self.assertEqual(second.draw("V1", "offer", 0), a)
        self.assertNotEqual(behavior.Fate("P2").draw("V1", "offer", 0), a)

    def test_acceptance_share_follows_the_probability(self):
        fate = behavior.Fate("P")
        got = sum(fate.yes(0.3, f"V{i}", "offer", 0) for i in range(4000)) / 4000
        self.assertAlmostEqual(got, 0.3, delta=0.03)
        self.assertFalse(any(fate.yes(0.0, f"V{i}", "x", 0) for i in range(100)))
        self.assertTrue(all(fate.yes(1.0, f"V{i}", "x", 0) for i in range(100)))


class PeopleTest(unittest.TestCase):
    def test_same_settings_give_the_same_world(self):
        self.assertEqual(json.dumps(people(seed=5)), json.dumps(people(seed=5)))
        self.assertNotEqual(people(seed=5)["calls"], people(seed=6)["calls"])

    def test_supply_traffic_and_recommendation_settings_leave_demand_alone(self):
        base = people(seed=5)
        for change in (dict(taxis=120), dict(traffic_scale=0.5), dict(recommend_accept=0.0)):
            got = people(seed=5, **change)
            self.assertEqual(got["calls"], base["calls"])
            self.assertEqual(got["demand_group_id"], base["demand_group_id"])

    def test_zero_usage_is_a_real_zero(self):
        got = people(usage_rate=0.0)
        self.assertEqual(got["calls"], [])
        self.assertGreater(got["show"]["attended"], 0)

    def test_parties_stay_whole_and_fit_one_taxi(self):
        got = people(seed=5, attendance=20000)
        self.assertTrue(all(1 <= c["headcount"] <= 3 for c in got["calls"]))
        self.assertEqual(sum(c["headcount"] for c in got["calls"]), got["show"]["service_people"])
        self.assertTrue(all(c["request_s"] <= c["wait_limit_s"] - 300 for c in got["calls"]))
        self.assertEqual(len({c["call_id"] for c in got["calls"]}), len(got["calls"]))

    def test_identifiers_do_not_reveal_the_order_of_requests(self):
        calls = people(seed=5, attendance=20000)["calls"]
        ids = [c["call_id"] for c in calls]
        self.assertNotEqual(ids, sorted(ids))
        self.assertEqual([c["request_s"] for c in calls], sorted(c["request_s"] for c in calls))

    def test_patterns_have_their_shape(self):
        def median(pattern):
            rows = sorted(c["exit_s"] for c in people(seed=5, attendance=20000, exit_pattern=pattern)["calls"])
            return rows[len(rows) // 2]

        self.assertLess(median("concentrated"), median("dispersed"))
        skew = people(seed=5, attendance=20000, exit_pattern="skewed")["calls"]
        self.assertGreater(sum(c["gate_id"] == "A" for c in skew) / len(skew), 0.7)
        late = lambda p: sum(
            c["exit_s"] > 1800 + 900 for c in people(seed=5, attendance=20000, exit_pattern=p)["calls"]
        )
        self.assertGreater(late("second_wave"), late("concentrated"))

    def test_some_calls_come_before_the_planned_end(self):
        calls = people(seed=5, attendance=20000)["calls"]
        self.assertTrue(any(c["request_s"] < 1800 for c in calls))

    def test_gate_queue_carries_people_over_without_losing_any(self):
        passed, left = world.gate_flow([100, 300, 0, 0, 0], 120)
        self.assertEqual(passed, [100, 120, 120, 60, 0])
        self.assertEqual(left, 0)
        self.assertEqual(world.gate_flow([100, 300], 120), ([100, 120], 180))

    def test_calls_outside_the_window_are_reported_not_dropped_silently(self):
        got = people(seed=5, attendance=20000, actual_end_offset_s=3600)
        self.assertGreater(got["show"]["people_after_intake"], 0)
        self.assertEqual(
            got["show"]["service_people"],
            got["show"]["people_after_intake"] + sum(c["headcount"] for c in got["calls"]),
        )


if __name__ == "__main__":
    unittest.main()
