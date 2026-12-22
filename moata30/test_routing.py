"""Synthetic directed graph tests; no map service or SUMO installation required."""
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build_map
from routing import Roads, _Edge


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {"center": [0, 0], "radius_m": 30000, "curb_edge_overrides": {},
                    "zones": {"A": {"lat": 0, "lon": 150, "slots": 2}}}
        self.links = {"pickup": ["fast", "slow"], "fast": ["dest"], "slow": ["dest"],
                      "taxi": ["pickup"], "dest": ["taxi"], "island": ["pickup"]}
        self.edges = {}
        for name, x in [("island", 101), ("taxi", 1500), ("pickup", 110),
                        ("fast", 2000), ("slow", 3000), ("dest", 22000)]:
            self.edges[name] = _Edge(name + "_0", 100, 5 if name == "slow" else 10,
                                      (x, 0, x), (x + 100, 0, x + 100), (x + 50, 0), False)

    def load(self):
        with patch("routing._read", return_value=(self.edges, self.links, lambda lat, lon: (lon, lat))):
            return Roads(None, self.cfg)

    def test_turns_capacity_and_time(self):
        roads = self.load()
        self.assertEqual(roads.curbs["A"]["edge"], "pickup")
        self.assertEqual(roads.curbs["A"]["start"], 40)
        self.assertEqual(roads.curbs["A"]["end"], 60)
        self.assertEqual(roads.leg("taxi", "pickup"), (["taxi", "pickup"], 15))
        self.assertEqual(roads.leg("pickup", "dest"), (["pickup", "fast", "dest"], 25))
        self.links["pickup"].remove("fast")
        self.assertEqual(self.load().leg("pickup", "dest"), (["pickup", "slow", "dest"], 35))

    def test_geographic_matching_and_access(self):
        roads = self.load()
        self.assertEqual(roads.match(0, 150, 1000, 3000, "taxi"), "taxi")
        self.assertEqual(roads.match(0, 15001, 15000, 30000, "dest"), "dest")
        with self.assertRaises(ValueError):
            roads.match(0, 22000, 5000, 15000, "dest")
        self.cfg["curb_edge_overrides"]["A"] = "island"
        with self.assertRaises(ValueError):
            self.load()

    def test_background(self):
        roads = self.load()
        rng = random.Random(42)
        for _ in range(25):
            route = roads.background(rng, True)
            self.assertLessEqual(self.edges[route[0]].start[2], 3000)
            self.assertGreaterEqual(len(route), 2)
            for a, b in zip(route, route[1:]):
                self.assertIn(b, self.links[a])

    def test_map_cache_is_content_based(self):
        def convert(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"converted")
            return build_map.subprocess.CompletedProcess(cmd, 0)

        with tempfile.TemporaryDirectory() as tmp, patch("build_map.extract", return_value={}) as extract, \
                patch("build_map.subprocess.check_output", return_value="netconvert 1.27"), \
                patch("build_map.subprocess.run", side_effect=convert):
            root = Path(tmp)
            (root / "map").mkdir()
            pbf = root / "map" / build_map.PBF
            pbf.write_bytes(b"a")
            net = build_map.ensure_map(root, self.cfg)
            build_map.ensure_map(root, self.cfg)
            self.assertEqual(extract.call_count, 1)
            pbf.write_bytes(b"b")
            build_map.ensure_map(root, self.cfg)
            net.write_bytes(b"changed")
            build_map.ensure_map(root, self.cfg)
            self.cfg["radius_m"] = 15000
            build_map.ensure_map(root, self.cfg)
            self.assertEqual(extract.call_count, 4)


if __name__ == "__main__":
    unittest.main()
