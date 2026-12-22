"""Small in-memory roads for the district's directional length statistics."""

import unittest
from sumolib.net import Net

from .coverage import coverage


class CoverageTest(unittest.TestCase):
    def setUp(self):
        self.net = Net()

    def road(self, key, kind, length, allow="passenger", function=""):
        edge = self.net.addEdge(key, "a", "b", 1, function, "", "highway." + kind)
        self.net.addLane(edge, 10, length, 3, allow=allow)
        return edge

    def test_union_counts_shared_edges_once_and_weights_length_not_lanes(self):
        road = self.road("east", "primary", 600)
        self.net.addLane(road, 10, 600, 3, allow="passenger")
        self.road("west", "primary", 600)
        self.road("ramp", "trunk_link", 200)
        self.road("home", "residential", 100)
        result = coverage(self.net, {"east"}, {"east", "ramp"}, {"ramp", "home"})
        self.assertEqual(result["all"]["total"], {"edges": 4, "km": 1.5, "pct": 100.0})
        self.assertEqual(result["all"]["observed"], {"edges": 1, "km": 0.6, "pct": 40.0})
        self.assertEqual(result["all"]["supplemental"], {"edges": 2, "km": 0.8, "pct": 53.33})
        self.assertEqual(result["all"]["taxi"], {"edges": 2, "km": 0.3, "pct": 20.0})
        self.assertEqual(result["all"]["union"], {"edges": 3, "km": 0.9, "pct": 60.0})
        self.assertEqual(result["arterial"]["union"], {"edges": 2, "km": 0.8, "pct": 57.14})
        self.assertEqual(result["local"]["union"]["pct"], 100.0)

    def test_only_passenger_permitted_ordinary_edges_enter_the_denominator(self):
        self.road(":j_0", "primary", 20, function="internal")
        self.road("walk", "footway", 40, allow="pedestrian")
        self.road("restricted", "service", 30, allow="pedestrian delivery bicycle")
        self.road("public", "service", 10)
        self.road("link", "tertiary_link", 90)
        result = coverage(self.net, {":j_0", "walk"}, {"restricted", "public"}, set())
        self.assertEqual(result["all"]["total"]["edges"], 2)
        self.assertEqual(result["all"]["union"], {"edges": 1, "km": 0.01, "pct": 10.0})
        self.assertEqual(result["service"]["union"]["pct"], 100.0)
        self.assertEqual(result["local"]["union"]["pct"], 0.0)
        self.assertEqual(result["arterial"]["total"], {"edges": 0, "km": 0.0, "pct": 0.0})

    def test_ratio_uses_full_precision_before_rounding_to_km(self):
        self.road("first", "living_street", 10.49)
        self.road("second", "unclassified", 9.51)
        row = coverage(self.net, set(), {"first"}, set())["local"]
        self.assertEqual(row["union"], {"edges": 1, "km": 0.01, "pct": 52.45})
