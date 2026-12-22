import unittest
from .demand import load_settings
from .run import cases, options, web_trip, folder_key
from . import test_roads


class RunnerTest(unittest.TestCase):
    def test_combinations_and_holdout(self):
        s = load_settings()
        self.assertEqual(cases(s, options(["--generate-only"])), [(11, "concentrated")])
        self.assertEqual(cases(s, options(["--seed", "101"])), [(101, "concentrated")])
        pilot = cases(s, options(["--pilot"]))
        self.assertEqual(len(pilot), 8)
        self.assertEqual({seed for seed, _ in pilot}, {11, 22, 33, 44})
        self.assertEqual({name for _, name in pilot}, {"concentrated", "uniform"})
        self.assertEqual(len(set(pilot)), 8)

    def test_repeated_inputs_keep_distinct_runs(self):
        self.assertNotEqual(folder_key(11, "uniform"), folder_key(11, "uniform"))

    def test_web_path_follows_each_named_edge_and_uses_actual_endpoints(self):
        t = test_roads.RoadsTest()
        self.addCleanup(t.doCleanups)
        g, s = t.fixture()
        row = dict(
            route=["a", "b", "c"],
            request_id="r",
            gate="B",
            zone="A",
            walk_s=120,
            request_s=1800,
            depart_s=1850,
            reserved_s=1920,
            destination_m=0,
            taxi_id="cab",
        )
        trip = web_trip(g, row)
        self.assertEqual(trip["origin"], [0, 0])
        self.assertEqual(trip["destination"], [0, 0])
        self.assertIn([120, 0], trip["path"])
        self.assertEqual(trip["pickup"], 1920)

    def test_preview_uses_intersection_curve_and_rejects_broken_turn(self):
        t = test_roads.RoadsTest()
        self.addCleanup(t.doCleanups)
        g, s = t.fixture()
        g.turn_shapes = {g.index["a"] * len(g.roads) + g.index["b"]: "60,0 61,2 62,3"}
        row = dict(
            route=["a", "b"],
            request_id="r",
            gate="B",
            zone="A",
            walk_s=120,
            request_s=1800,
            depart_s=1850,
            reserved_s=1920,
            destination_m=0,
            taxi_id="cab",
        )
        trip = web_trip(g, row)
        self.assertIn([61, 2], trip["path"])
        row["route"] = ["b", "a"]
        with self.assertRaises(ValueError):
            web_trip(g, row)

    def test_local_detail_only_contains_connected_intersections_within_taxi_area(self):
        from .run import local_turns

        case = test_roads.RoadsTest()
        self.addCleanup(case.doCleanups)
        g, _ = case.fixture()
        g.turn_shapes = {
            g.index["a"] * len(g.roads) + g.index["b"]: "60,0 61,2 62,3",
            g.index["a"] * len(g.roads) + g.index["dead"]: "60,0 90,1",
        }
        self.assertEqual(list(local_turns(g, 50)), [])
        self.assertEqual(list(local_turns(g, 80)), [[3, 60, 0, 61, 2, 62, 3, 60, 0]])
