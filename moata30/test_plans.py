import unittest
from . import test_roads
from .plans import Router, background, map_rows, make_pair
from .demand import load_settings


class PlansTest(unittest.TestCase):
    def setUp(self):
        test = test_roads.RoadsTest()
        self.addCleanup(test.doCleanups)
        self.graph, s = test.fixture()
        self.settings = {
            **load_settings(),
            **s,
            "taxi_range_m": [0, 10],
            "distance_bands": {"near": [0, 10, 1]},
            "background_vph": {"normal": 10},
            "end_s": 3600,
        }
        self.curbs = self.graph.curbs(self.settings)
        self.router = Router(self.graph, self.curbs)

    def test_predecessors_preserve_directed_legs_and_partial_approach(self):
        self.assertEqual(self.router.route(0, "A", 2), [0, 1, 2])
        self.assertGreater(self.router.approach(0, "A"), 6)
        self.assertLess(self.router.approach(0, "A"), 12)

    def test_pair_uses_same_connected_edges_and_trip_inputs(self):
        src = dict(taxi_id="t", lon=129, lat=0)
        request = dict(
            request_id="r",
            taxi_id="t",
            lon=129,
            lat=0,
            walk_A_s=120,
            request_s=1800,
            band="near",
            gate="A",
        )
        pair = make_pair(self.router, self.settings, [request], [src])
        for group in pair.values():
            self.assertEqual(group[0]["route"], ["a", "b", "c"])
            self.assertEqual(group[0]["origin_edge"], "a")
            self.assertEqual(group[0]["destination_edge"], "c")
        self.assertNotIn("route", request)

    def test_background_reproducible_and_obeys_direction(self):
        rows = background(self.graph, self.settings, 11, "normal")
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows, background(self.graph, self.settings, 11, "normal"))
        self.assertTrue(all(a["depart"] <= b["depart"] for a, b in zip(rows, rows[1:])))
        for row in rows:
            self.assertGreaterEqual(len(row["route"]), 2)
            for a, b in zip(row["route"], row["route"][1:]):
                self.assertIn((a, b), [("a", "b"), ("b", "c"), ("c", "a")])

    def test_no_destination_in_band_fails_without_switching_band(self):
        self.settings["distance_bands"] = {"near": [140, 500, 1]}
        with self.assertRaisesRegex(ValueError, "near"):
            map_rows(
                self.router, self.settings, [dict(request_id="r", band="near", lat=0, lon=129)], []
            )
